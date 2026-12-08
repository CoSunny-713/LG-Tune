"""수집 DB (A 내부용 · backend/data/collect.db).

외부에서 받은 배경 데이터를 쌓아 두는 곳. 하루표 엔진은 이 DB를 보지 않고,
공통 DB(models/db.py)의 channels·programs 만 본다.

| 표 | 한 줄 = | 같은 데이터 기준 (덮어쓰기) |
| raw_responses | 받은 원본 응답 하나 | source + kind + key |
| collect_runs | 수집 실행 한 번 | 덮어쓰지 않음 (실행 기록) |
| src_channels | 출처별 채널 | source + src_id |
| src_programs | 출처별 방송 한 편 | source + src_channel_id + start |
| series | 프로그램(회차 묶음) | series_key |
| people | 인물 한 명 | tmdb_id, 없으면 정규화한 이름(name_key) |
| series_people | 프로그램 ↔ 인물 | series_id + person_id |
| series_matches | 시리즈 ↔ 외부 작품(TMDB) 연결 결과 | series_id + source |
| llm_judgments | LLM 판단 하나 | kind + question_key |
"""

import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    select,
    text,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

COLLECT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "collect.db"  # backend/data/collect.db

Source = Literal["uplus", "skylife", "tmdb"]
RunStatus = Literal["running", "ok", "partial", "failed"]
PersonStatus = Literal["name_only", "tmdb_verified", "ambiguous"]
CastRole = Literal[
    "host", "regular", "guest", "unknown", "former", "check"
]  # former=지난 출연, check=확인 필요
CastSource = Literal["schedule", "tmdb", "llm"]


def _now() -> datetime:
    return datetime.now()


class CollectBase(DeclarativeBase):
    """공통 models/db.py 의 Base 와 섞이지 않게 따로 둔다."""

    type_annotation_map: ClassVar = {dict[str, Any]: JSON, list[str]: JSON}


class RawResponse(CollectBase):
    """받은 원본 응답. 같은 출처·종류·키면 최신으로 덮어쓴다."""

    __tablename__ = "raw_responses"
    __table_args__ = (UniqueConstraint("source", "kind", "key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String)  # Source
    kind: Mapped[str] = mapped_column(String)  # schedule | series | credits | person
    key: Mapped[str] = mapped_column(String)  # 날짜(YYYY-MM-DD) 또는 TMDB ID
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)  # 받은 그대로
    run_id: Mapped[int | None] = mapped_column(ForeignKey("collect_runs.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class CollectRun(CollectBase):
    """수집 실행 한 번. 덮어쓰지 않고 쌓는다."""

    __tablename__ = "collect_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[str] = mapped_column(String, index=True)  # 대상 날짜 YYYY-MM-DD
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String, default="running")  # RunStatus
    used: Mapped[str] = mapped_column(String, default="")  # uplus+skylife | uplus | skylife | previous
    counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    error: Mapped[str] = mapped_column(Text, default="")


class SrcChannel(CollectBase):
    """출처별 채널. U+ 는 채널 번호가 있고, 스카이라이프는 없다."""

    __tablename__ = "src_channels"
    __table_args__ = (UniqueConstraint("source", "src_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String)
    src_id: Mapped[str] = mapped_column(String)  # 출처의 채널 ID
    name: Mapped[str] = mapped_column(String)
    number: Mapped[int | None] = mapped_column(Integer, nullable=True)  # U+ 채널 번호 (리모컨 번호)
    genre: Mapped[str] = mapped_column(String, default="")  # 채널 장르 (지상파·종편·드라마 등)
    is_candidate: Mapped[bool] = mapped_column(default=False)  # 하루표 후보 채널인지
    channel_id: Mapped[str | None] = mapped_column(String, nullable=True)  # 공통 channels.id 연결
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class SrcProgram(CollectBase):
    """출처별 방송 한 편. U+ 는 끝 시각이 없다."""

    __tablename__ = "src_programs"
    __table_args__ = (UniqueConstraint("source", "src_channel_id", "start"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String)
    src_channel_id: Mapped[str] = mapped_column(String, index=True)
    start: Mapped[datetime] = mapped_column(DateTime)
    end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    raw_title: Mapped[str] = mapped_column(String)  # 받은 그대로
    title: Mapped[str] = mapped_column(String)  # 정리본 (회차·괄호 표기 뗀 것)
    episode: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 회차
    description: Mapped[str] = mapped_column(Text, default="")
    rating: Mapped[str] = mapped_column(String, default="")  # 시청 등급 (예: "12세")
    genre: Mapped[str] = mapped_column(String, default="")  # 출처의 장르 원문
    cast: Mapped[list[str]] = mapped_column(default=list)  # 출처에 적힌 출연자 이름
    is_live: Mapped[bool | None] = mapped_column(nullable=True)  # 모르면 비움
    is_new: Mapped[bool | None] = mapped_column(nullable=True)
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id"), nullable=True)
    matched_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 짝지어진 다른 출처 방송 id
    extra: Mapped[dict[str, Any]] = mapped_column(default=dict)  # 그 밖의 칸
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Series(CollectBase):
    """프로그램(회차 묶음). series_key 는 공통 programs.series_key 와 같은 값."""

    __tablename__ = "series"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    series_key: Mapped[str] = mapped_column(String, unique=True)
    title: Mapped[str] = mapped_column(String)
    tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    genres: Mapped[list[str]] = mapped_column(default=list)
    keywords: Mapped[list[str]] = mapped_column(default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Person(CollectBase):
    """인물. TMDB 에 없는 이름만 있는 출연자도 저장한다.

    같은 사람 판단: tmdb_id 가 있으면 tmdb_id, 없으면 (tmdb_id 가 빈 사람 중) 정규화한 이름 name_key.
    """

    __tablename__ = "people"
    __table_args__ = (
        Index("uq_people_tmdb", "tmdb_id", unique=True, sqlite_where=text("tmdb_id IS NOT NULL")),
        Index("uq_people_name_only", "name_key", unique=True, sqlite_where=text("tmdb_id IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str] = mapped_column(String)
    name_key: Mapped[str] = mapped_column(String, index=True)  # normalize_name(name)
    aliases: Mapped[list[str]] = mapped_column(default=list)  # 다른 표기 (영문·옛 예명 등)
    status: Mapped[str] = mapped_column(String, default="name_only")  # PersonStatus
    birth: Mapped[str | None] = mapped_column(String, nullable=True)  # YYYY-MM-DD
    known_for: Mapped[list[str]] = mapped_column(default=list)  # 대표작 (동명이인 구분용)
    department: Mapped[str] = mapped_column(String, default="")  # 활동 분야 (TMDB known_for_department)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class SeriesMatch(CollectBase):
    """시리즈 ↔ 외부 작품 연결 결과. 확실할 때만 series.tmdb_id 를 채우고, 애매하면 후보를 남겨 LLM 이 판단."""

    __tablename__ = "series_matches"
    __table_args__ = (UniqueConstraint("series_id", "source"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"))
    source: Mapped[str] = mapped_column(String, default="tmdb")
    status: Mapped[str] = mapped_column(String)  # confident | ambiguous | none
    external_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    query: Mapped[str] = mapped_column(String, default="")  # 실제로 찾은 검색어
    reason: Mapped[str] = mapped_column(String, default="")
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class SeriesPerson(CollectBase):
    """프로그램 ↔ 인물."""

    __tablename__ = "series_people"
    __table_args__ = (UniqueConstraint("series_id", "person_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"))
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"))
    role: Mapped[str] = mapped_column(String, default="unknown")  # CastRole
    source: Mapped[str] = mapped_column(String, default="schedule")  # CastSource: 어디서 알았나
    character: Mapped[str] = mapped_column(String, default="")  # 배역 이름
    episode_count: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 출연 회차 수
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class LlmJudgment(CollectBase):
    """LLM 판단 하나. 같은 질문은 다시 묻지 않는다."""

    __tablename__ = "llm_judgments"
    __table_args__ = (UniqueConstraint("kind", "question_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String)  # series_key | match | genre | person
    question_key: Mapped[str] = mapped_column(String)  # 질문 해시
    question: Mapped[dict[str, Any]] = mapped_column(default=dict)
    answer: Mapped[dict[str, Any]] = mapped_column(default=dict)  # {"value": ..., "confidence": ...}
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    model: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class LlmCall(CollectBase):
    """유료 LLM 호출 1번의 기록 (날짜·작업·모델·토큰·검색 수·금액). --usage-report 가 합계를 보여줌."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    run_mode: Mapped[str] = mapped_column(String, default="adhoc")  # trial | run | adhoc
    task: Mapped[str] = mapped_column(String, default="")
    model: Mapped[str] = mapped_column(String, default="")
    call_kind: Mapped[str] = mapped_column(String, default="")  # judge | search
    items: Mapped[int] = mapped_column(
        Integer, default=0
    )  # 이 호출이 처리한 항목 수 (이어받기·정리 호출은 0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    web_searches: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    stop_reason: Mapped[str] = mapped_column(String, default="")
    request_id: Mapped[str] = mapped_column(String, default="")


# ── DB 열기 ─────────────────────────────────────────────


def make_collect_engine(db_path: str | Path = COLLECT_DB_PATH) -> Engine:
    """수집 DB 엔진. 테스트는 ":memory:" 를 넘긴다."""
    if str(db_path) == ":memory:":
        return create_engine("sqlite://")
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(f"sqlite:///{path}")


# 예전 collect.db 에 나중에 생긴 칸 (create_all 은 있는 표에 칸을 더하지 않음 → 열 때 더함)
ADDED_COLUMNS = {"people": {"department": "VARCHAR DEFAULT ''"}}


def init_collect_db(engine: Engine) -> None:
    CollectBase.metadata.create_all(engine)
    with engine.begin() as conn:
        for table, cols in ADDED_COLUMNS.items():
            have = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            for col, ddl in cols.items():
                if col not in have:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def make_collect_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)


# ── 덮어쓰기(upsert) 도우미 ─────────────────────────────


def upsert(
    session: Session, model: type[CollectBase], rows: Iterable[dict[str, Any]], keys: list[str]
) -> int:
    """keys 가 같은 줄이 있으면 나머지 칸을 덮어쓰고, 없으면 새로 넣는다. 넣은 줄 수를 돌려준다."""
    rows = [{**r, "updated_at": _now()} if hasattr(model, "updated_at") else r for r in rows]
    for row in rows:
        stmt = insert(model).values(**row)
        update_cols = {k: stmt.excluded[k] for k in row if k not in keys and k != "id"}
        stmt = stmt.on_conflict_do_update(index_elements=keys, set_=update_cols)
        session.execute(stmt)
    return len(rows)


def normalize_name(name: str) -> str:
    """같은 사람 판단용 이름: 괄호 안 설명·공백·점 제거, 소문자. 예: '홍 길동(가수)' → '홍길동'."""
    name = re.sub(r"\(.*?\)|\[.*?\]", "", name)
    return re.sub(r"[\s·.]", "", name).lower()


def upsert_person(
    session: Session,
    name: str,
    tmdb_id: int | None = None,
    status: str | None = None,
    **fields: Any,
) -> Person:
    """인물 하나를 저장하고 돌려준다.

    - tmdb_id 가 있으면 그 사람을 찾는다. 없으면 같은 이름의 '이름만 있는' 사람을 TMDB 확인으로 올린다.
    - tmdb_id 가 없으면 tmdb_id 가 빈 사람 중 name_key 가 같은 사람을 찾는다.
    """
    key = normalize_name(name)
    person: Person | None = None
    if tmdb_id is not None:
        person = session.scalar(select(Person).where(Person.tmdb_id == tmdb_id))
        if person is None:
            person = session.scalar(select(Person).where(Person.tmdb_id.is_(None), Person.name_key == key))
    else:
        person = session.scalar(select(Person).where(Person.tmdb_id.is_(None), Person.name_key == key))

    if person is None:
        person = Person(name=name, name_key=key)
        session.add(person)
    if tmdb_id is not None:
        person.tmdb_id = tmdb_id
    person.status = status or (
        "tmdb_verified" if person.tmdb_id is not None else person.status or "name_only"
    )
    if name != person.name and name not in person.aliases:
        person.aliases = [*person.aliases, name]
    for k, v in fields.items():
        setattr(person, k, v)
    person.updated_at = _now()
    session.flush()
    return person
