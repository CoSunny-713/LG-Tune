"""extra.py 표 구조 기억: 같은 DB 는 칸 목록을 한 번만 읽고, 비우면 다시 읽는다 (SQLite, 네트워크 없음)."""

from datetime import datetime

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.engine_v2.extra import clear_schema_cache, load_extra

DAY = datetime(2026, 12, 4)


def make():
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        c.execute(text("create table programs (id varchar primary key, start datetime, rating varchar)"))
        c.execute(text("create table channels (id varchar primary key)"))
        c.execute(text("insert into programs values ('a', '2026-12-04 09:00:00', '전체')"))
    sql: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda _c, _cur, stmt, *_a: sql.append(stmt))
    return engine, sql


def schema_reads(sql: list[str]) -> int:  # SQLite 는 PRAGMA·sqlite_master 로 표 구조를 읽음
    return sum("PRAGMA" in s or "sqlite_master" in s for s in sql)


def test_schema_read_once_per_db():
    engine, sql = make()
    with Session(engine) as s:
        first = load_extra(s, DAY)
    assert schema_reads(sql) > 0
    sql.clear()
    with Session(engine) as s:
        again = load_extra(s, DAY)
    assert schema_reads(sql) == 0  # 두 번째부터는 표 구조를 안 읽음
    assert again.programs == first.programs and again.program("a").rating == "전체"


def test_clear_cache_sees_new_columns():
    engine, _ = make()
    with Session(engine) as s:
        assert load_extra(s, DAY).program("a").episode is None
    with engine.begin() as c:  # 서버 실행 중 칸 추가(마이그레이션)
        c.execute(text("alter table programs add column episode varchar"))
        c.execute(text("update programs set episode = '7'"))
    with Session(engine) as s:
        assert load_extra(s, DAY).program("a").episode is None  # 기억한 구조를 씀
    clear_schema_cache()
    with Session(engine) as s:
        assert load_extra(s, DAY).program("a").episode == "7"


def test_separate_dbs_do_not_share_cache():
    with_col, _ = make()
    without = create_engine("sqlite://")
    with without.begin() as c:
        c.execute(text("create table programs (id varchar primary key, start datetime)"))
        c.execute(text("create table channels (id varchar primary key)"))
        c.execute(text("insert into programs values ('a', '2026-12-04 09:00:00')"))
    with Session(with_col) as s:
        assert load_extra(s, DAY).program("a").rating == "전체"
    with Session(without) as s:
        assert load_extra(s, DAY).programs == {}
