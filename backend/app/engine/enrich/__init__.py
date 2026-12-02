"""빠진 방송 정보 채우기 (D92) — 싼 것부터: 저장해 둔 값 → 제목 규칙 → 채널 규칙 → (켰을 때만) LLM.

    uv run python -m app.engine.enrich --dry-run          # 숫자만 본다 (DB 그대로, LLM 안 부름)
    uv run python -m app.engine.enrich                    # 규칙·저장해 둔 값만 입힌다 (돈 안 듦)
    uv run python -m app.engine.enrich --llm --max-calls 5 --max-usd 0.05

지키는 것
- 프로그램(series_key) 단위로 한 번만 판단하고 series_info 표에 저장 → 같은 프로그램은 다시 안 묻는다.
- 장르를 아는 방송은 안 바꾼다. '모름'(빈 칸·교양·기타)만 채우고, 못 채운 건 그대로 둔다 (엔진은 그대로 돈다).
- 값이 어디서 왔는지 남긴다: source(출처 있음) > 규칙 > llm(추정). LLM 값은 확신이 기준 이상일 때만 편성표에 입힌다.
- 출연자는 채우지 않는다 (LLM 이 지어내기 쉬움. 출처 있는 출연자는 수집기 쪽 일).
- 하루표 점수 계산에는 AI 를 쓰지 않는다 — 여기는 편성표를 넣은 뒤 한 번 도는 정리 단계다.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...models.db import PlanItem, PlanVersion, Program
from . import llm as llm_step
from .rules import by_channel, by_title, is_unknown
from .store import BASIS_RANK, SeriesInfo

MIN_CONFIDENCE = 0.7  # LLM 확신이 이보다 낮으면 저장만 하고 편성표엔 안 입힘
DAY_START, DAY_END = (
    5,
    23,
)  # LLM 은 이 시각 사이에 시작하는 방송이 있는 프로그램만 묻는다 (어르신이 볼 수 있는 시간)


@dataclass
class Report:
    programs: int = 0
    series: int = 0
    unknown_series: int = 0  # 장르 모름 (채우기 전)
    unknown_minutes_pct: float = 0.0
    filled: dict[str, int] = field(default_factory=dict)  # 단계별로 장르가 채워진 프로그램 수
    left_unknown: int = 0  # 끝까지 모름
    left_not_asked: int = 0  # 그중 LLM 에 아직 안 물은 것 (상한·낮 시간 밖·LLM 꺼짐)
    tagged_series: int = 0  # 태그가 붙은 프로그램 수
    rows_changed: int = 0
    plans_cleared_days: list[str] = field(default_factory=list)
    llm: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False


@dataclass
class _Series:
    key: str
    title: str
    genre: str
    channels: list[str]
    minutes: float
    day_minutes: float
    rows: list[Program]


def _group(session: Session) -> list[_Series]:
    by_key: dict[str, list[Program]] = defaultdict(list)
    for p in session.scalars(select(Program)):
        by_key[p.series_key].append(p)
    out = []
    for key, rows in by_key.items():
        mins = [(p.end - p.start).total_seconds() / 60 for p in rows]
        out.append(
            _Series(
                key=key,
                title=Counter(p.title for p in rows).most_common(1)[0][0],
                genre=Counter(p.genre or "" for p in rows).most_common(1)[0][0],
                channels=[c for c, _ in Counter(p.channel_id for p in rows).most_common()],
                minutes=sum(mins),
                day_minutes=sum(
                    m for p, m in zip(rows, mins, strict=True) if DAY_START <= p.start.hour < DAY_END
                ),
                rows=rows,
            )
        )
    return out


def _usable(info: SeriesInfo | None, min_confidence: float) -> bool:
    if info is None or not info.genre:
        return False
    return info.basis != "llm" or (info.confidence or 0) >= min_confidence


def run(
    session: Session,
    *,
    dry_run: bool = False,
    use_llm: bool = False,
    llm: Any = None,
    max_calls: int = 5,
    max_usd: float | None = 0.05,
    batch: int = llm_step.BATCH,
    min_confidence: float = MIN_CONFIDENCE,
    day_only: bool = True,
    now: datetime | None = None,
) -> Report:
    """편성표(programs)의 빈 장르·태그를 채운다. dry_run 이면 DB 를 안 바꾸고 LLM 도 안 부른다."""
    SeriesInfo.__table__.create(session.get_bind(), checkfirst=True)
    now = now or datetime.now()
    series = _group(session)
    rep = Report(dry_run=dry_run, programs=sum(len(s.rows) for s in series), series=len(series))
    total_min = sum(s.minutes for s in series) or 1.0
    unknown = [s for s in series if is_unknown(s.genre)]
    rep.unknown_series = len(unknown)
    rep.unknown_minutes_pct = round(sum(s.minutes for s in unknown) / total_min * 100, 1)

    cache = {i.series_key: i for i in session.scalars(select(SeriesInfo))}
    info: dict[str, SeriesInfo] = {}

    def put(s: _Series, **kw: Any) -> None:
        old = cache.get(s.key)
        if old is not None and BASIS_RANK.get(old.basis, 0) > BASIS_RANK.get(kw["basis"], 0):
            info[s.key] = old  # 더 믿을 만한 값이 이미 있음
            return
        row = old or SeriesInfo(series_key=s.key)
        for k, v in {"title": s.title, "model": "", "confidence": None, "updated_at": now, **kw}.items():
            setattr(row, k, v)
        if old is None and not dry_run:
            session.add(row)
        info[s.key] = row

    # 1) 규칙 (매번 다시 계산 — 규칙을 고치면 바로 반영, 돈 안 듦)
    for s in series:
        g = by_title(s.title) or (by_channel(s.channels) if is_unknown(s.genre) else None)
        if g:
            put(s, genre=g.genre, tags=list(g.tags), basis=g.basis, detail=g.detail)
        elif s.key in cache:
            info[s.key] = cache[s.key]  # 2) 저장해 둔 값 (source·llm)

    # 3) LLM — 모름이고 아직 한 번도 안 물은 것만, 낮에 많이 나오는 것부터
    pending = [s for s in unknown if s.key not in info and (s.day_minutes > 0 or not day_only)]
    pending.sort(key=lambda s: -s.day_minutes)
    if use_llm and not dry_run and pending:
        lr = llm_step.ask(
            [llm_step.Item(s.key, s.title, s.channels[0]) for s in pending],
            llm or llm_step.make_llm(),
            max_calls=max_calls,
            max_usd=max_usd,
            batch=batch,
        )
        by_key = {s.key: s for s in pending}
        for key, ans in lr.answers.items():
            put(
                by_key[key],
                genre=ans.genre,
                tags=list(ans.tags),
                basis="llm",
                detail="",
                model=lr.model,
                confidence=round(ans.confidence, 2),
            )
        rep.llm = {k: v for k, v in asdict(lr).items() if k != "answers"}
        if lr.cost_usd is not None:
            rep.llm["cost_usd"] = round(lr.cost_usd, 6)
    rep.llm["waiting"] = sum(1 for s in pending if s.key not in info)

    # 4) 편성표에 입히기
    filled: Counter[str] = Counter()
    days: set[str] = set()
    for s in series:
        i = info.get(s.key)
        if i is None:
            continue
        new_genre = i.genre if is_unknown(s.genre) and _usable(i, min_confidence) else None
        tags = list(i.tags or []) if i.basis != "llm" or _usable(i, min_confidence) else []
        if new_genre:  # 판단이 끝난 것 (교양이 맞다고 확인된 것도 포함)
            filled[i.basis] += 1
        rep.tagged_series += bool(tags)
        for p in s.rows:
            genre = new_genre if new_genre and is_unknown(p.genre) else p.genre
            genres = list(dict.fromkeys([genre, *[g for g in (p.genres or []) if g != p.genre], *tags]))
            if genre != p.genre or genres != list(p.genres or [p.genre]):
                rep.rows_changed += 1
                days.add(p.start.date().isoformat())
                if not dry_run:
                    p.genre, p.genres = genre, genres
    rep.filled = dict(filled)
    rep.left_unknown = rep.unknown_series - sum(filled.values())
    rep.left_not_asked = sum(1 for s in unknown if s.key not in info)
    rep.plans_cleared_days = sorted(days)
    if dry_run:
        session.rollback()
    else:
        if (
            days
        ):  # 장르가 바뀐 날의 저장된 하루표는 버린다 (다음에 볼 때 새 장르로 다시 짬 — ingest 와 같은 방식)
            session.execute(delete(PlanItem).where(PlanItem.date.in_(days)))
            session.execute(delete(PlanVersion).where(PlanVersion.date.in_(days)))
        session.commit()
    return rep
