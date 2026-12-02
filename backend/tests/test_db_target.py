"""DB 위치 고르기: 파일 경로면 SQLite, 주소면 PostgreSQL (D91). 여기 테스트는 PostgreSQL 없이도 돈다.
PostgreSQL 에서 전체 테스트를 돌려 보는 법은 conftest.py 맨 위."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import db
from app.models.db import Channel, Program, Senior, WatchLog, ZoneSetting
from app.models.sample import load_sample

BACKEND = Path(__file__).resolve().parents[1]
SECRET_URL = "postgresql://tune:s3cret-pw@db.example.invalid:5432/tune"


def _copy_db():
    spec = importlib.util.spec_from_file_location("copy_db", BACKEND / "scripts" / "copy_db.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_path_or_address():
    assert not db.is_url("data/mymode.db") and not db.is_url(":memory:") and not db.is_url(Path("C:/x/y.db"))
    assert db.is_url(SECRET_URL)


@pytest.mark.parametrize(
    "given", ["postgres://u:p@h/d", "postgresql://u:p@h/d", "postgresql+psycopg://u:p@h/d"]
)
def test_cloud_style_addresses_use_our_driver(given):
    """Supabase·Neon 이 주는 주소를 그대로 붙여 넣어도 된다."""
    assert db._pg_url(given) == "postgresql+psycopg://u:p@h/d"


def test_describe_hides_password():
    assert "s3cret-pw" not in db.describe(SECRET_URL) and "db.example.invalid" in db.describe(SECRET_URL)
    assert db.describe("data/mymode.db") == "data/mymode.db"


def test_empty_target_is_refused_with_hint():
    with pytest.raises(ValueError, match="MYMODE_DB_PATH"):
        db.make_engine("")


def test_missing_reference_is_refused_on_every_db(tmp_path):
    """없는 채널을 가리키는 방송은 SQLite 에서도 거절 (PostgreSQL 과 같게)."""
    engine = db.make_engine(tmp_path / "fk.db")
    db.init_db(engine)
    with db.make_session_factory(engine)() as session:
        load_sample(session)
        one = session.scalars(select(Program).order_by(Program.id)).first()
        session.add(
            Program(
                id="orphan",
                channel_id="없는채널",
                title="x",
                series_key="x",
                genre="뉴스",
                start=one.start,
                end=one.end,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
    db.close_engine(engine)


def test_sample_loader_refuses_server_db_without_reset():
    """팀 공용 DB 를 실수로 비우지 않게: 주소면 --reset 없이는 아무것도 안 하고 끝남 (접속도 안 함)."""
    r = subprocess.run(
        [sys.executable, "scripts/load_sample.py"],
        cwd=BACKEND,
        check=False,
        env={**os.environ, "MYMODE_DB_PATH": SECRET_URL, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert r.returncode != 0
    assert "--reset" in r.stderr and "s3cret-pw" not in r.stderr + r.stdout


def test_copy_db_moves_everything_and_keeps_numbering(tmp_path):
    copy_db = _copy_db()
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    engine = db.make_engine(src)
    db.init_db(engine)
    with db.make_session_factory(engine)() as session:
        want = load_sample(session)
    db.close_engine(engine)

    got = copy_db.copy(str(src), str(dst))
    assert {k: got[k] for k in want} == want

    engine = db.make_engine(dst)
    with db.make_session_factory(engine)() as session:
        assert session.scalar(select(func.count()).select_from(WatchLog)) == want["watch_logs"]
        top = session.scalar(select(func.max(WatchLog.id)))
        s = session.scalars(select(Senior).order_by(Senior.id)).first()
        log = WatchLog(  # 옮긴 뒤 새로 넣어도 번호가 안 겹침
            senior_id=s.id,
            channel_id="KBS1",
            series_key="x",
            genre="뉴스",
            started_at=session.scalars(select(Program.start)).first(),
            watched_min=10,
        )
        session.add_all([log, ZoneSetting(senior_id=s.id, ref="cat:music")])
        session.commit()
        assert log.id == top + 1
    db.close_engine(engine)

    with pytest.raises(SystemExit, match="--replace"):  # 받는 쪽에 줄이 있으면 멈춤
        copy_db.copy(str(src), str(dst))


def test_copy_db_only_some_tables_with_replace(tmp_path):
    copy_db = _copy_db()
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    for path in (src, dst):
        engine = db.make_engine(path)
        db.init_db(engine)
        with db.make_session_factory(engine)() as session:
            load_sample(session)
        db.close_engine(engine)
    engine = db.make_engine(src)
    with db.make_session_factory(engine)() as session:
        session.add(Channel(id="NEW", number=999, name="새 채널"))
        session.commit()
    db.close_engine(engine)

    with pytest.raises(SystemExit, match="없는 표"):
        copy_db.copy(str(src), str(dst), only=["nope"], replace=True)
    got = copy_db.copy(str(src), str(dst), only=["lg_contents"], replace=True)
    assert list(got) == ["lg_contents"] and got["lg_contents"] > 0
    with pytest.raises(IntegrityError):  # 방송이 가리키는 채널 표는 방송을 두고 혼자 못 지움 → 전부 취소
        copy_db.copy(str(src), str(dst), only=["channels"], replace=True)
    engine = db.make_engine(dst)
    with db.make_session_factory(engine)() as session:
        assert session.get(Channel, "NEW") is None and session.get(Channel, "KBS1") is not None
    db.close_engine(engine)


def test_copy_db_accepts_older_file_without_new_columns_and_tables(tmp_path):
    """팀원이 옛 구조로 만든 SQLite 파일(새 칸·새 표 없음)도 올라간다. 없는 칸은 기본값."""
    import sqlite3

    copy_db = _copy_db()
    src, dst = tmp_path / "old.db", tmp_path / "dst.db"
    con = sqlite3.connect(src)
    con.executescript(
        """
        create table channels (id varchar primary key, number integer, name varchar);
        create table programs (id varchar primary key, channel_id varchar, title varchar, series_key varchar,
            genre varchar, genres json, start datetime, "end" datetime, "cast" json, is_new boolean, is_live boolean);
        create table seniors (id varchar primary key, name varchar, age integer, wake_time varchar,
            sleep_time varchar, pref_source varchar, seed_prefs json, family_picks json);
        insert into channels values ('Asia UHD', 101, 'Asia UHD');
        insert into programs values ('Asia UHD-20261201-0000', 'Asia UHD', '히스토리야', 'title:히스토리야', '교양',
            '["교양"]', '2026-12-01 00:00:00.000000', '2026-12-01 01:00:00.000000', '["나태주"]', 0, 0);
        insert into seniors values ('s1', '김영숙', 75, '06:30', '21:30', 'child', '{}', '[]');
        """
    )
    con.commit()
    con.close()

    got = copy_db.copy(str(src), str(dst))
    assert got["channels"] == 1 and got["programs"] == 1 and got["seniors"] == 1
    assert "zones" not in got  # 보내는 쪽에 없는 표는 건너뜀

    engine = db.make_engine(dst)
    with db.make_session_factory(engine)() as session:
        p = session.get(Program, "Asia UHD-20261201-0000")
        assert p.cast == ["나태주"] and p.episode is None and not p.cast_roles
        assert session.get(Senior, "s1").name == "김영숙"
    db.close_engine(engine)
    from app.api.schedules import missing_columns

    assert not missing_columns(db.make_engine(dst))  # 받는 쪽은 최신 구조
