"""모든 테스트 공통: 팀 DB(Supabase)에 절대 붙지 않게 한다.

pytest 는 실제 backend/.env 로 돈다. 환경 변수가 .env 보다 우선이므로, settings 를 처음 읽기 전에
TEAM_DB_URL·ENGINE_DB_SCHEMA 를 빈 값으로 덮는다. 혹시 먼저 읽혔어도 아래 fixture 가 다시 비운다.
"""

import os

os.environ["TEAM_DB_URL"] = ""
os.environ["ENGINE_DB_SCHEMA"] = ""

import pytest

from app.settings import settings


@pytest.fixture(autouse=True)
def _no_team_db(monkeypatch):
    monkeypatch.setattr(settings, "team_db_url", "")
    if hasattr(settings, "engine_db_schema"):
        monkeypatch.setattr(settings, "engine_db_schema", "")
