"""팀 DB 동기화: 계산 부분만 (네트워크·PostgreSQL 없음)."""

import hashlib
from datetime import datetime
from pathlib import Path

import pytest

from app.data import team_sync as ts


@pytest.fixture(autouse=True)
def no_team_db(monkeypatch):
    """pytest 는 실제 backend/.env 로 돈다 → 이 파일에서는 주소를 늘 비워 팀 DB 에 절대 붙지 않게."""
    monkeypatch.setattr(ts.settings, "team_db_url", "")


def row(pid, ch, start, is_new=False, is_live=False):
    return (
        pid,
        ch,
        "제목",
        f"title:{pid}",
        "드라마",
        '["드라마"]',
        start,
        start,
        '["홍길동"]',
        is_new,
        is_live,
    )


def test_plan_splits_unknown_channels_and_existing_ids():
    rows = [
        row("A-20261206-0000", "A", "2026-12-06 00:00:00.000000"),
        row("A-20261207-0000", "A", "2026-12-07 00:00:00.000000"),
        row("B-20261206-0000", "B", "2026-12-06 00:00:00.000000"),  # 팀 DB 에 없는 채널
    ]
    plan = ts.make_plan(rows, team_channels={"A"}, existing_ids={"A-20261207-0000"})
    assert [r[0] for r in plan.rows] == ["A-20261206-0000", "A-20261207-0000"]
    assert plan.new_channels == ["B"]
    assert [r[0] for r in plan.skipped] == ["B-20261206-0000"]
    assert plan.already == 1
    assert plan.expected == {"2026-12-06": 1}  # 이미 있는 id 는 ON CONFLICT 로 안 늘어남


def test_expected_after_adds_only_new_days():
    before = {"2026-12-05": 10}
    assert ts.expected_after(before, {"2026-12-06": 3}) == {"2026-12-05": 10, "2026-12-06": 3}
    assert before == {"2026-12-05": 10}  # 원본은 그대로


def test_insert_params_cast_roles_empty_and_types():
    params = ts.insert_params(
        row("A-1", "A", "2026-12-06 05:30:00.000000", 1, 0), json_wrap=lambda v: ("J", v)
    )
    assert params[5] == ("J", ["드라마"]) and params[8] == ("J", ["홍길동"])
    assert params[9] == ("J", {})  # cast_roles = {}
    assert params[6] == datetime(2026, 12, 6, 5, 30) and params[6].tzinfo is None  # 시간대 없이
    assert params[10:] == (True, False)
    assert ts.INSERT_SQL.count("%s") == len(params)
    assert "NULL" in ts.INSERT_SQL  # episode 는 NULL


def test_sql_is_insert_only():
    assert ts.INSERT_SQL.lstrip().lower().startswith("insert into public.programs")
    assert "on conflict (id) do nothing" in ts.INSERT_SQL
    src = Path(ts.__file__).read_text(encoding="utf-8").lower()
    for word in ("update ", "delete ", "truncate", "drop "):
        assert f'"{word}' not in src and f"'{word}" not in src


def test_check_rows_stops_on_empty_flags():
    with pytest.raises(ts.SyncError):
        ts.check_rows([row("A-1", "A", "2026-12-06 00:00:00", is_new=None)])


def test_table_hash_sorts_by_utf8_bytes_and_blanks_none():
    rows = [("나", 2), ("B", None), ("a", 1)]
    expected = hashlib.md5("B|\na|1\n나|2".encode()).hexdigest()
    assert ts.table_hash(rows) == (3, expected)


@pytest.mark.parametrize(
    ("url", "profile", "local", "msg"),
    [
        ("postgresql://x", "test", "data/mymode.db", "test 프로필"),
        ("", "dev", "data/mymode.db", "TEAM_DB_URL"),
        ("sqlite:///x.db", "dev", "data/mymode.db", "PostgreSQL"),
        ("postgresql://x", "dev", "postgresql://y", "MYMODE_DB_PATH"),
    ],
)
def test_check_target_refuses(url, profile, local, msg):
    with pytest.raises(ts.SyncError, match=msg):
        ts.check_target(url, profile, local)


def test_main_refuses_in_test_profile_without_network(monkeypatch, capsys):
    monkeypatch.setattr(ts.settings, "profile", "test")
    monkeypatch.setattr(ts.settings, "team_db_url", "postgresql://x")  # 주소가 있어도 test 프로필이면 거부
    assert ts.main(["--compare"]) == 1
    assert "test 프로필" in capsys.readouterr().out


def test_main_refuses_without_url(monkeypatch, capsys):
    monkeypatch.setattr(ts.settings, "profile", "dev")
    assert ts.main(["--from", "2026-12-06", "--to", "2026-12-06", "--dry-run"]) == 1
    assert "TEAM_DB_URL" in capsys.readouterr().out
