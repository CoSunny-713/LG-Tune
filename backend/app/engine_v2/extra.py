"""보강된 칸 읽기 (programs.episode·part·is_rerun·rating, channels.category·is_foreign·is_kids).

이 칸들은 a_dev 에만 있고(public 에는 아직 없음) 엔진 v1 ORM 모델(models/db.py)에도 없다.
그래서 ORM 을 고치지 않고, 칸이 있는지 먼저 확인한 뒤 있을 때만 가벼운 Core 조회로 읽는다.
칸이 없으면 빈 결과 → v2 는 제목·채널 규칙만으로 그대로 동작한다 (public·테스트용 SQLite 호환).
"""

import json
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import column, inspect, select, table
from sqlalchemy.orm import Session

PROGRAM_COLS = ("episode", "part", "is_rerun", "rating", "cast_roles", "description")
CHANNEL_COLS = ("category", "is_foreign", "is_kids", "foreign_share", "foreign_matched")


@dataclass(frozen=True)
class ProgramExtra:
    episode: str | None = None  # 숫자 글자, 모르면 None
    part: int | None = None  # 1부·2부
    is_rerun: bool | None = None
    rating: str | None = None  # 전체·7세·12세·15세·19세
    cast_roles: dict = field(default_factory=dict)  # {이름: host|regular|guest}
    description: str | None = None  # 편성표 설명 (없으면 None)


@dataclass(frozen=True)
class ChannelExtra:
    category: str | None = None  # U+ 채널 장르
    is_foreign: bool = False
    is_kids: bool = False
    foreign_share: float | None = None  # TMDB 로 제작 국가를 아는 시리즈 중 외국 제작 비율
    foreign_matched: int | None = None  # 그 시리즈 수


@dataclass
class Extra:
    programs: dict[str, ProgramExtra] = field(default_factory=dict)
    channels: dict[str, ChannelExtra] = field(default_factory=dict)
    origins: dict[str, str] = field(default_factory=dict)  # series_key → TMDB 제작 국가 (아는 것만)
    tmdb_linked: set[str] = field(default_factory=set)  # TMDB 에 연결된 series_key
    has_tmdb_info: bool = False  # series.tmdb_id 칸이 있는지 (없으면 채움 편성 판정을 안 함)
    links: list[tuple[str, str, str]] = field(
        default_factory=list
    )  # (series_key, 사람 이름, 역할) — 출연자 그래프용

    def program(self, pid: str) -> ProgramExtra:
        return self.programs.get(pid) or ProgramExtra()

    def channel(self, channel_id: str) -> ChannelExtra:
        return self.channels.get(channel_id) or ChannelExtra()


# 표 구조(표 목록·칸 이름)는 DB(엔진)마다 한 번만 읽어 기억한다. 먼 팀 DB 에서 요청마다 다시 읽으면 왕복이 쌓임.
# 서버 실행 중 표 구조를 바꿨으면(칸 추가 등) clear_schema_cache() 를 부르거나 서버를 다시 켠다.
_schema_cache: "weakref.WeakKeyDictionary[object, tuple[set[str], dict[str, set[str]]]]" = (
    weakref.WeakKeyDictionary()
)


def clear_schema_cache() -> None:
    _schema_cache.clear()


def _schema(session: Session) -> tuple[set[str], dict[str, set[str]]]:
    bind = session.get_bind()
    hit = _schema_cache.get(bind)
    if hit is None:
        insp = inspect(session.connection())
        names = set(insp.get_table_names())
        cols = {
            t: {c["name"] for c in insp.get_columns(t)}
            for t in ("programs", "channels", "series")
            if t != "series" or t in names  # programs·channels 가 없으면 예전처럼 오류
        }
        hit = _schema_cache[bind] = (names, cols)
    return hit


def _have(session: Session, name: str, wanted: tuple[str, ...]) -> list[str]:
    cols = _schema(session)[1].get(name, set())
    return [c for c in wanted if c in cols]


def load_extra(session: Session, day_start: datetime) -> Extra:
    out = Extra()
    pcols = _have(session, "programs", PROGRAM_COLS)
    if pcols:
        t = table("programs", column("id"), column("start"), *(column(c) for c in pcols))
        q = select(t.c.id, *(t.c[c] for c in pcols)).where(
            t.c.start >= day_start, t.c.start < day_start + timedelta(days=1)
        )
        for row in session.execute(q):
            vals = dict(zip(pcols, row[1:], strict=True))
            if "cast_roles" in vals:
                roles = vals["cast_roles"]
                vals["cast_roles"] = json.loads(roles) if isinstance(roles, str) else (roles or {})
            out.programs[row[0]] = ProgramExtra(**vals)
    ccols = _have(session, "channels", CHANNEL_COLS)
    if ccols:
        t = table("channels", column("id"), *(column(c) for c in ccols))
        for row in session.execute(select(t.c.id, *(t.c[c] for c in ccols))):
            vals = dict(zip(ccols, row[1:], strict=True))
            for k in ("is_foreign", "is_kids"):
                if k in vals:
                    vals[k] = bool(vals[k])
            out.channels[row[0]] = ChannelExtra(**vals)
    if "series" in _schema(session)[0] and _have(session, "series", ("origin_country",)):
        t = table("series", column("series_key"), column("origin_country"))
        for key, country in session.execute(
            select(t.c.series_key, t.c.origin_country).where(t.c.origin_country.is_not(None))
        ):
            out.origins[key] = country
    names = _schema(session)[0]
    if "series" in names and _have(session, "series", ("tmdb_id",)):
        t = table("series", column("series_key"), column("tmdb_id"))
        out.tmdb_linked = {
            k for (k,) in session.execute(select(t.c.series_key).where(t.c.tmdb_id.is_not(None)))
        }
        out.has_tmdb_info = True
    if {"series_people", "people"} <= names:
        sp = table("series_people", column("series_key"), column("person_id"), column("role"))
        pe = table("people", column("id"), column("name"))
        q = select(sp.c.series_key, pe.c.name, sp.c.role).select_from(sp.join(pe, pe.c.id == sp.c.person_id))
        out.links = [(r[0], r[1], r[2]) for r in session.execute(q)]
    return out
