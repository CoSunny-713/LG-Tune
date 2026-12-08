"""진열대 넣기: 수집 DB 의 후보 채널 편성 → 공통 DB channels·programs (엔진이 보는 표).

- `--load` 를 줄 때만 부른다. 고른 날짜 범위의 programs 만 바꾸고, seniors·watch_logs 등 다른 표와
  범위 밖 날짜는 그대로 둔다.
  - 지우는 범위: 그 날짜의 'U+ 채널(후보든 아니든) + 가짜 샘플 채널(data/sample/channels.json)' 방송만
    (후보에서 빠진 채널의 옛 편성이 남지 않게. 다른 곳에서 넣은 채널은 건드리지 않음)
  - 후보에서 빠졌고 남은 편성도 없는 U+ 채널은 channels 표에서도 지운다
  - 넣을 방송이 0편인 날짜는 지우지도 않는다 (수집이 비었을 때 진열대가 통째로 비지 않게)
  - 그 날짜 수집이 없거나 실패·불완전했으면 경고(warnings)에 남긴다
- 표 모양은 그대로 (models/db.py). channels.id = U+ 채널 이름 (예: 'KBS1'), 후보 채널만 넣는다.
- programs
  - title = 정리한 제목, series_key = series.py 의 시리즈 키
  - cast = TMDB 로 '확실' 하게 연결된 시리즈의 진행·고정 출연자 이름 (출연 회차 많은 순, 최대 8명). 모르면 []
  - 장르 = genres.py (U+ 코드 → 제목 키워드 → 채널 장르 → 기타), 같은 시리즈는 장르 하나로 통일
  - end = 수집 때 정한 끝과 다음 방송 시작(다음 날 첫 방송까지 봄) 중 이른 쪽 → 둘 다 없으면 시작 + 60분 (추정)
  - is_live = '(생)'·'<생>' 표시가 있을 때만. is_new 는 규칙으로 알 수 없어 False (모름)
  - 안내 항목('방송 시간이 아닙니다' 등)은 넣지 않는다
"""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.db import Channel, Program
from app.models.sample import SAMPLE_DIR

from .collect_db import CollectRun, Series, SrcChannel, SrcProgram
from .enrich.cast import cast_names
from .genres import standard_genre, unify_by_series
from .series import compare_key
from .titles import is_not_on_air

ESTIMATED_MINUTES = 60  # 다음 방송을 모를 때 끝 시각 추정


def sample_channel_ids() -> set[str]:
    """가짜 샘플 채널 id (진열대로 바꿀 때 그날 샘플 편성도 지우려고)."""
    path = SAMPLE_DIR / "channels.json"
    return {c["id"] for c in json.loads(path.read_text(encoding="utf-8"))} if path.exists() else set()


@dataclass
class LoadStats:
    channels: int = 0
    programs_by_day: dict[str, int] = field(default_factory=dict)
    genres: Counter = field(default_factory=Counter)
    estimated_end: int = 0  # 끝 시각을 추정한 방송 수
    with_cast: int = 0  # 출연진이 채워진 방송 수
    skipped_days: list[str] = field(default_factory=list)  # 넣을 방송이 없어 건드리지 않은 날짜
    warnings: list[str] = field(default_factory=list)

    @property
    def programs(self) -> int:
        return sum(self.programs_by_day.values())


def _collect_warnings(collect: Session, days: list[date], cand_ids: set[str]) -> list[str]:
    out = []
    for d in days:
        run = collect.scalars(
            select(CollectRun).where(CollectRun.day == d.isoformat()).order_by(CollectRun.id.desc()).limit(1)
        ).first()
        if run is None:
            out.append(f"{d}: 수집 기록 없음")
            continue
        counts = run.counts or {}
        bad = [c for c in counts.get("failed_channels", []) if c in cand_ids]
        part = [c for c in counts.get("incomplete_channels", []) if c in cand_ids]
        if run.status == "failed":
            out.append(f"{d}: 마지막 수집 실패")
        if bad:
            out.append(f"{d}: 후보 채널 수집 실패 {len(bad)}개 {bad[:5]}")
        if part:
            out.append(f"{d}: 후보 채널 일부 시각 없음 {len(part)}개 {part[:5]}")
    return out


def load_shelf(
    collect: Session, session: Session, first_day: date, last_day: date, source: str = "uplus"
) -> LoadStats:
    """first_day ~ last_day 의 후보 채널 편성을 공통 DB 에 넣는다 (그 날짜 programs 는 바꿔치기)."""
    if last_day < first_day:
        raise ValueError(f"날짜 범위가 거꾸로임: {first_day} ~ {last_day}")
    days = [first_day + timedelta(days=i) for i in range((last_day - first_day).days + 1)]
    lo = datetime.combine(first_day, datetime.min.time())
    hi = datetime.combine(last_day + timedelta(days=1), datetime.min.time())

    cands = list(
        collect.scalars(
            select(SrcChannel).where(SrcChannel.source == source, SrcChannel.is_candidate.is_(True))
        )
    )
    if dup := [n for n, k in Counter(c.name for c in cands).items() if k > 1]:
        raise ValueError(f"후보 채널 이름이 겹쳐 channels.id 로 쓸 수 없음: {dup}")
    by_src = {c.src_id: c for c in cands}
    stats = LoadStats(channels=len(cands), warnings=_collect_warnings(collect, days, set(by_src)))

    # 끝 시각 계산용으로 범위 다음 날까지 읽는다
    rows = collect.scalars(
        select(SrcProgram)
        .where(
            SrcProgram.source == source,
            SrcProgram.src_channel_id.in_(by_src),
            SrcProgram.start >= lo,
            SrcProgram.start < hi + timedelta(days=1),
        )
        .order_by(SrcProgram.src_channel_id, SrcProgram.start)
    ).all()
    series_keys = dict(collect.execute(select(Series.id, Series.series_key)).all())
    casts = cast_names(collect)
    per_channel: dict[str, list[SrcProgram]] = defaultdict(list)
    for p in rows:
        per_channel[p.src_channel_id].append(p)

    drafts = []
    for src_id, plist in per_channel.items():
        ch = by_src[src_id]
        for i, p in enumerate(plist):
            if p.start >= hi:
                break
            if is_not_on_air(p.raw_title):  # 옛 수집분에 남은 안내 줄: 넣지 않고 앞 방송의 끝 경계로만 씀
                continue
            nxt = plist[i + 1].start if i + 1 < len(plist) else None
            # 저장된 끝(안내=공백 시작 등)과 다음 방송 시작 중 이른 쪽: 옛 줄이 남은 경우에도 겹치지 않게
            end = min((t for t in (p.end, nxt) if t is not None), default=None)
            if end is None:
                end = p.start + timedelta(minutes=ESTIMATED_MINUTES)
                stats.estimated_end += 1
            key = series_keys.get(p.series_id) or f"title:{compare_key(p.title)}"
            drafts.append((ch, p, end, key, standard_genre(p.title, p.genre, ch.genre)))
    unified = unify_by_series([(d[3], d[4]) for d in drafts])

    load_days = {p.start.date() for _, p, *_ in drafts}
    stats.skipped_days = [d.isoformat() for d in days if d not in load_days]
    dropped = set(
        collect.scalars(
            select(SrcChannel.name).where(SrcChannel.source == source, SrcChannel.is_candidate.is_not(True))
        )
    ) - {c.name for c in cands}
    owned = {c.name for c in cands} | dropped | sample_channel_ids()
    for d in sorted(load_days):
        d_lo = datetime.combine(d, datetime.min.time())
        session.execute(
            delete(Program).where(
                Program.start >= d_lo, Program.start < d_lo + timedelta(days=1), Program.channel_id.in_(owned)
            )
        )
    for c in cands:
        session.merge(Channel(id=c.name, number=c.number or 0, name=c.name))
    session.flush()
    still_used = set(
        session.scalars(select(Program.channel_id).where(Program.channel_id.in_(dropped)).distinct())
    )
    session.execute(delete(Channel).where(Channel.id.in_(dropped - still_used)))

    ids: set[str] = set()
    for ch, p, end, key, _ in drafts:
        genre = unified[key]
        pid = f"{ch.name}-{p.start:%Y%m%d-%H%M}"
        while pid in ids:  # 같은 분에 두 편 (드묾)
            pid += "+"
        ids.add(pid)
        session.add(
            Program(
                id=pid,
                channel_id=ch.name,
                title=p.title,
                series_key=key,
                genre=genre,
                genres=[genre],
                start=p.start,
                end=end,
                cast=casts.get(p.series_id, []),
                is_new=False,
                is_live="생" in ((p.extra or {}).get("tags") or []),
            )
        )
        day = p.start.date().isoformat()
        stats.programs_by_day[day] = stats.programs_by_day.get(day, 0) + 1
        stats.genres[genre] += 1
        stats.with_cast += bool(casts.get(p.series_id))
    session.commit()
    return stats
