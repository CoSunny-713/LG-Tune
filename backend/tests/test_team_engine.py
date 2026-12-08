"""팀 DB 엔진 연결(실험 브랜치): 네트워크 없이 막는 규칙만 확인."""

import pytest

from app.data.team_sync import SyncError
from app.models.db import make_engine, refuse_public_write
from app.settings import settings


def test_tests_never_see_team_db_url():
    assert settings.team_db_url == ""
    assert settings.engine_db_schema == ""


def test_team_engine_refused_without_url():
    with pytest.raises(SyncError, match="TEAM_DB_URL"):
        make_engine("team:a_dev")


@pytest.mark.parametrize("schema", ["public", "", "A-dev", "a_dev;drop"])
def test_team_engine_needs_private_schema(schema):
    with pytest.raises(ValueError):
        make_engine(f"team:{schema}")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO public.programs (id) VALUES (%s)",
        'insert into "public".seniors values (1)',
        "UPDATE public.channels SET name = 'x'",
        "delete from public.watch_logs",
        "TRUNCATE TABLE public.programs",
        "drop table if exists public.zones",
        "ALTER TABLE public.programs ADD COLUMN x int",
        "create table if not exists public.t (id int)",
    ],
)
def test_public_writes_refused(sql):
    with pytest.raises(PermissionError):
        refuse_public_write(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM public.programs",
        "INSERT INTO a_dev.programs (id) SELECT id FROM public.programs",
        "insert into programs (id) values (%s)",
        "delete from a_dev.plan_items where senior_id = %s",
    ],
)
def test_reads_and_private_writes_allowed(sql):
    refuse_public_write(sql)
