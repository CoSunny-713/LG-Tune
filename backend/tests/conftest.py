"""테스트 공통 준비.

평소: 테스트마다 임시 SQLite 파일·메모리 DB 를 쓴다 (빠름, 설치할 것 없음).
PostgreSQL 에서도 똑같이 도는지 볼 때만:
    TUNE_TEST_DATABASE_URL=postgresql://아이디:비밀번호@localhost:5432/tune_test uv run pytest -q
→ 테스트가 여는 SQLite 파일·메모리 DB 하나하나가 그 DB 안의 따로 떨어진 방(schema, 이름 tune_t_…)으로 바뀐다.
  반드시 **테스트 전용 DB** 를 줄 것 (시작·끝에 tune_t_ 방을 모두 지움. 다른 방·표는 안 건드림).
"""

import hashlib
import itertools
import os

os.environ["TEAM_DB_URL"] = ""
os.environ["ENGINE_DB_SCHEMA"] = ""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app.engine import usage
from app.models import db
from app.settings import settings

PG_URL = os.environ.get("TUNE_TEST_DATABASE_URL", "")

# 테스트가 팀 공용 DB 를 건드리는 일이 없게: backend/.env 에 PostgreSQL 주소가 있어도 테스트는 임시 SQLite 파일을 쓴다
if db.is_url(settings.mymode_db_path):
    settings.mymode_db_path = ".pytest_tmp/mymode_test.db"
# 기존 테스트는 v1 규칙을 잰다 (모듈 단위 fixture 도 v1 로 돌게 여기서 먼저). v2 는 켜는 테스트만 (D107)
settings.engine_version = "v1"


@pytest.fixture(autouse=True)
def _no_usage_log(monkeypatch):
    """AI 호출 기록(usage_log)은 테스트에서 기본으로 끈다 — 개발 DB 파일에 테스트 기록이 섞이지 않게.
    기록을 보는 테스트(test_usage.py)만 임시 DB 로 다시 켠다."""
    monkeypatch.setattr(usage.cfg, "enabled", False)


@pytest.fixture(autouse=True)
def _engine_v1_unless_asked(monkeypatch):
    """기본 엔진은 v2(D107)지만, 기존 테스트 대부분은 v1 규칙(시청 상한·칸 시각)을 잰다 → 여기선 v1 로 돌린다.
    v2 경로는 v2 를 켜는 테스트(test_engine_v2_route.py 등, monkeypatch 로 다시 켬)가 잰다."""
    monkeypatch.setattr(settings, "engine_version", "v1")


# ───────── PostgreSQL 로 돌려 보기 (TUNE_TEST_DATABASE_URL 을 줬을 때만) ─────────
_PREFIX = "tune_t_"
_memory_ids = itertools.count()


def _admin():
    return create_engine(db._pg_url(PG_URL), poolclass=NullPool, isolation_level="AUTOCOMMIT")


def _drop_test_schemas() -> None:
    admin = _admin()
    with admin.connect() as con:
        names = con.scalars(
            text("select nspname from pg_namespace where nspname like :p"), {"p": _PREFIX + "%"}
        ).all()
        for name in names:
            con.execute(text(f'drop schema "{name}" cascade'))
    admin.dispose()


def _pg_engine_for(path: Path, lock_wait_s: float | None = None):
    """SQLite 파일 경로 하나 = PostgreSQL 방(schema) 하나. ":memory:" 는 부를 때마다 새 방."""
    if str(path) == ":memory:":
        schema = f"{_PREFIX}m{os.getpid()}_{next(_memory_ids)}"
    else:
        if path.is_dir():
            raise OSError(f"폴더는 DB 로 못 열어요: {path}")  # SQLite 와 같은 실패
        schema = _PREFIX + hashlib.md5(str(path.resolve()).encode()).hexdigest()[:20]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()  # "DB 파일이 있나" 를 보는 코드가 그대로 돌게 빈 파일을 둠
    admin = _admin()
    with admin.connect() as con:
        con.execute(text(f'create schema if not exists "{schema}"'))
    admin.dispose()
    return create_engine(
        db._pg_url(PG_URL), poolclass=NullPool, connect_args={"options": f"-csearch_path={schema}"}
    )


def pytest_sessionstart(session):
    if PG_URL:
        _drop_test_schemas()
        db._sqlite_engine = _pg_engine_for


def pytest_sessionfinish(session, exitstatus):
    if PG_URL:
        _drop_test_schemas()


def pytest_report_header(config):
    return f"DB: PostgreSQL ({db.describe(PG_URL)})" if PG_URL else "DB: SQLite (임시 파일·메모리)"


def pytest_collection_modifyitems(config, items):
    """SQLite 파일을 직접 여는 테스트는 PostgreSQL 로 돌릴 때 건너뛴다 (@pytest.mark.sqlite_only)."""
    if PG_URL:
        skip = pytest.mark.skip(reason="SQLite 파일을 직접 다루는 테스트")
        for item in items:
            if "sqlite_only" in item.keywords:
                item.add_marker(skip)


# ───────── 팀원 엔진 v2(d0bc3b6)에서 온 것: 테스트가 팀 DB(Supabase)에 절대 붙지 않게 ─────────
# pytest 는 실제 backend/.env 로 돈다. settings 를 처음 읽기 전에 TEAM_DB_URL·ENGINE_DB_SCHEMA 를 비우고, fixture 가 다시 비운다.


@pytest.fixture(autouse=True)
def _no_team_db(monkeypatch):
    monkeypatch.setattr(settings, "team_db_url", "")
    if hasattr(settings, "engine_db_schema"):
        monkeypatch.setattr(settings, "engine_db_schema", "")
