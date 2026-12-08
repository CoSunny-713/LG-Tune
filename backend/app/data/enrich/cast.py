"""TMDB 로 출연진 보강: 대상 시리즈 → TMDB 작품 짝짓기 → 출연진(aggregate credits) → people·series_people.

- 대상(target_series): 후보 채널에서 날짜 범위에 MIN_PROGRAMS 편 이상 나온 시리즈 중 장르가 TARGET_GENRES
  (뉴스·시사·스포츠·취미처럼 출연진 의미가 없는 장르, 영화는 이번엔 뺌)
- 짝짓기: enrich/tmdb_match.py. 결과는 series_matches 에 남기고, '확실' 일 때만 series.tmdb_id 와 출연진을 채운다
  ('애매' 는 후보를 남겨 다음 PR 에서 LLM 이 판단)
- 역할(series_people.role, source='tmdb')
  - host: 배역 이름에 진행·MC 같은 말이 있음
  - regular: 출연 회차가 전체 회차의 REGULAR_RATIO 이상
  - guest: 그 밖 (전체 회차를 모르면 unknown)
  - former: 시즌이 여러 개인데 최신 시즌에 없는 예전 진행·고정 (지난 출연)
  - check: 시즌 하나로 계속 방송 중인 오래된 프로그램의 진행·고정 — 지난 진행자일 수 있어 '확인 필요'
    (예: 전국노래자랑 송해·김신영) → 다음 PR 에서 검색으로 확인. 진열대 cast 에는 host·regular 만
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
LONG_RUN_EPISODES = 100  # 시즌 하나로 이만큼 넘게 방송했으면 '오래된' 프로그램
LONG_RUN_YEARS = 3  # 또는 첫 방송이 이만큼 지났으면
FIXED_CAST_GENRES = {
    "드라마",
    "사극",
}  # 출연진이 중간에 바뀌지 않는 장르: 오래 방송 중이어도 고정 출연은 그대로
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
    check_series: set[int] = field(default_factory=set)  # '확인 필요' 출연자가 있는 시리즈
    check_people: int = 0  # '확인 필요' 로 둔 (시리즈, 인물) 연결 수
    former_people: int = 0  # 최신 시즌에 없어 '지난 출연' 으로 둔 연결 수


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
                _save_credits(collect, tmdb, series, m.tmdb_id, stats, genre=genre)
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


def latest_season(tv: dict[str, Any], today: date) -> dict[str, Any] | None:
    """방송된 시즌(특별편 0 제외)이 2개 이상이면 가장 최근 시즌, 아니면 None."""
    aired = [
        s
        for s in tv.get("seasons") or []
        if (s.get("season_number") or 0) > 0 and s.get("air_date") and s["air_date"] <= today.isoformat()
    ]
    return max(aired, key=lambda s: s["season_number"]) if len(aired) >= 2 else None


def ongoing_long_run(tv: dict[str, Any], today: date) -> bool:
    """아직 방송 중이고 오래된(회차 LONG_RUN_EPISODES 이상 또는 첫 방송이 LONG_RUN_YEARS 년 넘음) 프로그램."""
    if not tv.get("in_production"):
        return False
    first = tv.get("first_air_date") or ""
    old = bool(first) and first <= today.replace(year=today.year - LONG_RUN_YEARS).isoformat()
    return (tv.get("number_of_episodes") or 0) >= LONG_RUN_EPISODES or old


def _save_credits(
    collect: Session,
    tmdb: TmdbClient,
    series: Series,
    tv_id: int,
    stats: CastStats,
    genre: str = "",
    today: date | None = None,
) -> None:
    """출연진 저장. 역할은 '지금' 기준으로:

    - 시즌이 여러 개: 최신 시즌 출연진으로 진행·고정을 판단, 최신 시즌에 없는 예전 진행·고정은 former
      (최신 시즌 출연진이 비어 있으면 시즌 하나처럼 판단)
    - 시즌이 하나이고 계속 방송 중인 오래된 프로그램: 진행을 check(확인 필요) — 지난 진행자일 수 있음.
      고정 출연도 check, 단 드라마·사극(FIXED_CAST_GENRES)은 출연진이 안 바뀌므로 그대로
    - 진열대 cast 에는 host·regular 만 들어가므로 former·check 는 빠진다
    """
    today = today or date.today()
    tv = tmdb.tv(tv_id)
    total = tv.get("number_of_episodes")
    cast = (tmdb.aggregate_credits(tv_id).get("cast")) or []
    season = latest_season(tv, today)
    latest: dict[int, dict[str, Any]] = {}
    if season is not None:
        latest = {
            m["id"]: m
            for m in tmdb.season_credits(tv_id, season["season_number"]).get("cast") or []
            if m.get("id") is not None
        }
        if not latest:  # TMDB 에 최신 시즌 항목만 있고 출연진이 아직 없음 → 시즌 하나처럼
            season = None
    long_run = season is None and ongoing_long_run(tv, today)

    def role_of(mbr: dict[str, Any]) -> str:
        overall = classify_role(mbr, total)
        if season is not None:
            if mbr["id"] in latest:
                return classify_role(latest[mbr["id"]], season.get("episode_count"))
            return "former" if overall in ("host", "regular") else overall
        if long_run and (overall == "host" or (overall == "regular" and genre not in FIXED_CAST_GENRES)):
            return "check"
        return overall

    members = sorted(cast, key=lambda c: -(c.get("total_episode_count") or 0))
    detailed = 0
    for mbr in members:
        if mbr.get("id") is None or not mbr.get("name"):
            continue
        role = role_of(mbr)
        if role == "check":
            stats.check_people += 1
            stats.check_series.add(series.id)
        elif role == "former":
            stats.former_people += 1
        fields: dict[str, Any] = {"department": mbr.get("known_for_department") or ""}
        name = mbr["name"]
        if role in ("host", "regular", "check") and detailed < DETAIL_LIMIT:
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
