"""'다음에'로 빠진 칸 자리 대신 채우기 (결정 D66, 11/29 사용자).

'다음에'로 칸이 빠졌는데 하루 상한(S3)이 조금 모자라 대신할 방송을 못 넣으면 오후가 통째로 빔.
→ 빠진 칸 시간과 겹치는 방송 1편에 한해 하루 상한을 REPLACE_OVER_CAP_MIN(30분)까지 넘겨도 넣는다.
샘플 s1: 13:10 에 16:30 '어르신 노래교실' 다음에 → 대신 1위 TVC 16:30 '별의 노래 (재)' 90분 (남은 상한 80분).
"""

from datetime import date, datetime
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine import config, service
from app.main import app

DAY = "2026-12-01"
AT = "2026-12-01T13:10"
DECLINED = "KBS1-20261201-1630"
REPLACEMENT = "TVC-20261201-1630"


@pytest.fixture(autouse=True)
def _channel_term_off(monkeypatch):
    """이 파일의 사례는 샘플 편성에서 '어느 방송이 뽑히는지'까지 정해 둔 것 — 다른 규칙을 보는 테스트라 채널 항목(D96)은 끄고 본다."""
    monkeypatch.setattr(config, "CHANNEL_WEIGHT", 0.0)


@pytest.fixture
def db(tmp_path):
    return tmp_path / "later.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def minutes(item) -> float:
    return (datetime.fromisoformat(item["end"]) - datetime.fromisoformat(item["start"])).total_seconds() / 60


def later(client, program_id=DECLINED, at=AT):
    client.get("/api/schedules/s1", params={"date": DAY})
    r = client.post(
        "/api/schedules/s1/feedback", json={"program_id": program_id, "action": "later", "at": at}
    )
    assert r.status_code == 200
    return r.json()["items"]


def test_declined_slot_gets_replacement(client):
    items = later(client)
    ids = [i["program_id"] for i in items]
    assert DECLINED not in ids
    rep = next(i for i in items if i["program_id"] == REPLACEMENT)
    assert rep["kind"] == "pick"
    assert rep["start"] == "2026-12-01T16:30:00" and rep["end"] == "2026-12-01T18:00:00"
    assert rep["reason"]


def test_over_cap_is_at_most_limit(client, db):
    items = later(client)
    session = next(open_session(db))
    cap = service.load_inputs(session, "s1", date(2026, 12, 1)).profile.daily_budget_min
    total = sum(minutes(i) for i in items)
    assert total > cap  # 이 사례는 상한을 넘겨야만 대신할 수 있음
    assert total <= cap + config.REPLACE_OVER_CAP_MIN


def test_no_overlap_and_time_order(client):
    items = later(client)
    for a, b in pairwise(items):
        assert a["start"] < b["start"]
        assert a["end"] <= b["start"]


def test_locked_slots_unchanged(client):
    before = client.get("/api/schedules/s1", params={"date": DAY}).json()["items"]
    items = later(client)
    locked = [i for i in before if i["start"] <= "2026-12-01T13:10:00"]
    assert [i for i in items if i["start"] <= "2026-12-01T13:10:00"] == locked


def test_zero_limit_keeps_old_behavior(client, monkeypatch):
    monkeypatch.setattr(config, "REPLACE_OVER_CAP_MIN", 0)
    items = later(client)
    assert REPLACEMENT not in [i["program_id"] for i in items]
