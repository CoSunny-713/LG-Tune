"""TMDB 로 출연진 보강: 대상 시리즈 → TMDB 작품 짝짓기 → 출연진(aggregate credits) → people·series_people.

- 대상(target_series): 후보 채널에서 날짜 범위에 MIN_PROGRAMS 편 이상 나온 시리즈 중 장르가 TARGET_GENRES
  (뉴스·시사·스포츠·취미처럼 출연진 의미가 없는 장르, 영화는 이번엔 뺌)
- 짝짓기: enrich/tmdb_match.py. 결과는 series_matches 에 남기고, '확실' 일 때만 series.tmdb_id 와 출연진을 채운다
  ('애매' 는 후보를 남겨 다음 PR 에서 LLM 이 판단)
- 역할(series_people.role, source='tmdb')
  - host: 배역 이름에 진행·MC 같은 말이 있음
  - regular: 출연 회차가 전체 회차의 REGULAR_RATIO 이상
  - guest: 그 밖 (전체 회차를 모르면 unknown)
- 인물(people): TMDB id 로 같은 사람 판단. 진행·고정 출연자는 시리즈당 최대 DETAIL_LIMIT 명까지 인물 상세를 받아
  다른 이름(also_known_as)·생일을 채우고, 한글 이름이 있으면 한글 이름을 대표 이름으로. 게스트는 이름·활동 분야만
- 출연진을 모르면 [] 로 둔다 (엔진이 출연자 항목을 빼고 계산함, 명세 6절 규칙 1)
"""

import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..collect_db import Series, SeriesMatch, SeriesPerson, SrcChannel, SrcProgram, upsert, upsert_person
from ..genres import standard_genre, unify_by_series
from ..sources import SourceError
from ..sources.tmdb import TmdbClient
from ..titles import is_not_on_air
from .tmdb_match import Match, match_series

log = logging.getLogger(__name__)

# ── 고칠 수 있는 값 ────────────────────────────────────

TARGET_GENRES = {"드라마", "사극", "예능", "교양", "트로트", "다큐", "건강", "요리"}
MIN_PROGRAMS = 3  # 날짜 범위에서 이 편수 이상 나온 시리즈만
REGULAR_RATIO = 0.5  # 전체 회차 중 이 비율 이상 나오면 고정 출연
DETAIL_LIMIT = 5  # 시리즈당 인물 상세를 받을 진행·고정 출연자 수
HOST_WORDS = re.compile(r"진행|MC|사회|호스트|host|presenter|내레이션|narrat", re.IGNORECASE)
_HANGUL = re.compile(r"[가-힣]")

# ── 규칙 ──────────────────────────────────────────────


@dataclass
class CastStats:
    targets: int = 0
    by_status: Counter = field(default_factory=Counter)
    by_genre: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    people: int = 0
    links: int = 0
    failed: list[str] = field(default_factory=list)


def target_series(
    collect: Session, first: date, last: date, source: str = "uplus"
) -> list[tuple[Series, str, list[str]]]:
    """(시리즈, 대표 장르, 나온 채널 이름들). 방송 수가 많은 순."""
    cands = {
        c.src_id: c
        for c in collect.scalars(
            select(SrcChannel).where(SrcChannel.source == source, SrcChannel.is_candidate.is_(True))
        )
    }
    lo = datetime.combine(first, datetime.min.time())
    hi = datetime.combine(last + timedelta(days=1), datetime.min.time())
    rows = collect.execute(
        select(
            SrcProgram.series_id,
            SrcProgram.title,
            SrcProgram.raw_title,
            SrcProgram.genre,
            SrcProgram.src_channel_id,
        )
        .where(SrcProgram.source == source, SrcProgram.start >= lo, SrcProgram.start < hi)
        .where(SrcProgram.src_channel_id.in_(cands), SrcProgram.series_id.is_not(None))
    ).all()
    count: Counter = Counter()
    channels: dict[int, set[str]] = defaultdict(set)
    pairs = []
    for sid, title, raw, code, ch in rows:
        if is_not_on_air(raw):
            continue
        count[sid] += 1
        channels[sid].add(cands[ch].name)
        pairs.append((sid, standard_genre(title, code, cands[ch].genre)))
    genre = unify_by_series(pairs)
    keep = [sid for sid, n in count.items() if n >= MIN_PROGRAMS and genre[sid] in TARGET_GENRES]
    series = {s.id: s for s in collect.scalars(select(Series).where(Series.id.in_(keep)))}
    keep.sort(key=lambda sid: (-count[sid], series[sid].series_key))
    return [(series[sid], genre[sid], sorted(channels[sid])) for sid in keep]


def classify_role(member: dict[str, Any], total_episodes: int | None) -> str:
    roles = member.get("roles") or []
    if any(HOST_WORDS.search(r.get("character") or "") for r in roles):
        return "host"
    if not total_episodes:
        return "unknown"
    eps = member.get("total_episode_count") or sum(r.get("episode_count") or 0 for r in roles)
    return "regular" if eps / total_episodes >= REGULAR_RATIO else "guest"


def korean_name(name: str, aliases: list[str]) -> str:
    """대표 이름: 한글이면 그대로, 아니면 다른 이름 중 첫 한글 이름."""
    if _HANGUL.search(name):
        return name
    return next((a for a in aliases if _HANGUL.search(a)), name)


def fill_cast(
    collect: Session,
    tmdb: TmdbClient,
    first: date,
    last: date,
    progress: Callable[[int, int, Series, Match], None] | None = None,
) -> CastStats:
    """대상 시리즈마다 짝짓고, 확실하면 출연진을 채운다. 이미 받은 응답은 캐시라 다시 돌려도 빠르다."""
    targets = target_series(collect, first, last)
    stats = CastStats(targets=len(targets))
    for i, (series, genre, channels) in enumerate(targets, start=1):
        try:
            m = match_series(tmdb, series.title, channels)
            _save_match(collect, series, m)
            if m.status == "confident":
                _save_credits(collect, tmdb, series, m.tmdb_id, stats)
            collect.commit()
        except SourceError as e:  # 한 시리즈가 실패해도 계속 (다음에 다시 돌리면 캐시 덕에 이어서)
            collect.rollback()
            log.warning("TMDB 실패: %s — %s", series.title, e)
            stats.failed.append(series.series_key)
            continue
        stats.by_status[m.status] += 1
        stats.by_genre[genre][m.status] += 1
        if progress:
            progress(i, len(targets), series, m)
    return stats


def _save_match(collect: Session, series: Series, m: Match) -> None:
    upsert(
        collect,
        SeriesMatch,
        [
            {
                "series_id": series.id,
                "source": "tmdb",
                "status": m.status,
                "external_id": m.tmdb_id,
                "query": m.query,
                "reason": m.reason,
                "candidates": m.candidates,
            }
        ],
        keys=["series_id", "source"],
    )
    new_id = m.tmdb_id if m.status == "confident" else None
    if series.tmdb_id != new_id:
        # 연결이 바뀌거나 풀리면 예전 TMDB 출연진을 지움 (다른 작품 출연진이 섞이거나 남지 않게)
        collect.execute(
            delete(SeriesPerson).where(SeriesPerson.series_id == series.id, SeriesPerson.source == "tmdb")
        )
    series.tmdb_id = new_id


def _save_credits(collect: Session, tmdb: TmdbClient, series: Series, tv_id: int, stats: CastStats) -> None:
    total = tmdb.tv(tv_id).get("number_of_episodes")
    cast = (tmdb.aggregate_credits(tv_id).get("cast")) or []
    members = sorted(cast, key=lambda c: -(c.get("total_episode_count") or 0))
    detailed = 0
    for mbr in members:
        if mbr.get("id") is None or not mbr.get("name"):
            continue
        role = classify_role(mbr, total)
        fields: dict[str, Any] = {"department": mbr.get("known_for_department") or ""}
        name = mbr["name"]
        if role in ("host", "regular") and detailed < DETAIL_LIMIT:
            detailed += 1
            info = tmdb.person(mbr["id"])
            aliases = [a for a in info.get("also_known_as") or [] if a]
            name = korean_name(info.get("name") or name, aliases)
            fields |= {"birth": info.get("birthday"), "department": info.get("known_for_department") or ""}
            person = upsert_person(collect, name, tmdb_id=mbr["id"], status="tmdb_verified", **fields)
            originals = {info.get("name") or "", mbr["name"]} - {
                ""
            }  # TMDB 원래 이름(로마자 등)도 다른 이름으로
            person.aliases = sorted({*person.aliases, *aliases, *originals} - {person.name})
        else:
            person = upsert_person(collect, name, tmdb_id=mbr["id"], status="tmdb_verified", **fields)
        stats.people += 1
        roles = mbr.get("roles") or []
        upsert(
            collect,
            SeriesPerson,
            [
                {
                    "series_id": series.id,
                    "person_id": person.id,
                    "role": role,
                    "source": "tmdb",
                    "character": (roles[0].get("character") or "") if roles else "",
                    "episode_count": mbr.get("total_episode_count"),
                }
            ],
            keys=["series_id", "person_id"],
        )
        stats.links += 1


def cast_names(
    collect: Session, roles: tuple[str, ...] = ("host", "regular"), limit: int = 8
) -> dict[int, list[str]]:
    """시리즈 id → 진열대 programs.cast 에 넣을 이름 (진행·고정, 출연 회차 많은 순). 게스트는 회마다 달라 넣지 않음.

    지금 TMDB 와 '확실' 하게 연결된(series.tmdb_id 가 있는) 시리즈만.
    """
    from ..collect_db import Person

    rows = collect.execute(
        select(SeriesPerson.series_id, Person.name, SeriesPerson.episode_count)
        .join(Person, Person.id == SeriesPerson.person_id)
        .join(Series, Series.id == SeriesPerson.series_id)
        .where(SeriesPerson.source == "tmdb", SeriesPerson.role.in_(roles), Series.tmdb_id.is_not(None))
    ).all()
    by: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for sid, name, eps in rows:
        by[sid].append((-(eps or 0), name))
    return {sid: [n for _, n in sorted(v)][:limit] for sid, v in by.items()}
