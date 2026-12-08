"""보강된 칸 읽기(extra.py): 칸이 있을 때와 없을 때 (SQLite, 네트워크 없음)."""

from datetime import datetime

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.engine_v2.extra import load_extra

DAY = datetime(2026, 12, 4)


def make(extra_cols: bool) -> Session:
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        pcols = ", episode varchar, part integer, is_rerun boolean, rating varchar" if extra_cols else ""
        ccols = ", category varchar, is_foreign boolean, is_kids boolean" if extra_cols else ""
        c.execute(text(f"create table programs (id varchar primary key, start datetime{pcols})"))
        c.execute(text(f"create table channels (id varchar primary key{ccols})"))
        if extra_cols:
            c.execute(text("insert into programs values ('a', '2026-12-04 09:00:00', '12', 1, 0, '19세')"))
            c.execute(text("insert into programs values ('b', '2026-12-05 09:00:00', '3', NULL, 1, '전체')"))
            c.execute(text("insert into channels values ('KIDS', '어린이/교육', 0, 1)"))
        else:
            c.execute(text("insert into programs values ('a', '2026-12-04 09:00:00')"))
            c.execute(text("insert into channels values ('KBS1')"))
    return Session(engine)


def test_reads_extra_columns_for_the_day_only():
    x = load_extra(make(True), DAY)
    assert set(x.programs) == {"a"}  # 12/5 방송은 안 읽음
    a = x.program("a")
    assert (a.episode, a.part, a.is_rerun, a.rating) == ("12", 1, False, "19세")
    k = x.channel("KIDS")
    assert k.category == "어린이/교육" and k.is_kids is True and k.is_foreign is False


def test_missing_columns_give_empty_extra():
    x = load_extra(make(False), DAY)
    assert x.programs == {} and x.channels == {}
    assert x.program("a").episode is None and x.channel("KBS1").is_foreign is False
