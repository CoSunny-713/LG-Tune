"""'오늘만 빼기'(다음에) 되돌리기 (화면 03 편성표, 12/8 사용자 요청).

뺀 방송의 '오늘만 빼기' 규칙을 끄고 그 반응 기록을 지운 뒤, 같은 가상 시각으로 뒤만 다시 짠다.
입력이 빼기 전과 같아지므로 하루표가 빼기 전 모양으로 돌아와야 한다.
샘플 s1: 13:10 에 16:30 '어르신 노래교실' 빼기 → 되돌리기.
"""

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine import config
from app.main import app
from app.models.db import UserRule, WatchLog

DAY = "2026-12-01"
AT = "2026-12-01T13:10"
DECLINED = "KBS1-20261201-1630"


@pytest.fixture(autouse=True)
def _channel_term_off(monkeypatch):
    monkeypatch.setattr(config, "CHANNEL_WEIGHT", 0.0)


@pytest.fixture
def db(tmp_path):
    return tmp_path / "undo.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def skip(client, at=AT):
    r = client.post("/api/schedules/s1/feedback", json={"program_id": DECLINED, "action": "later", "at": at})
    assert r.status_code == 200
    return r.json()["items"]


def undo(client, at=AT):
    return client.post("/api/schedules/s1/feedback/undo", json={"program_id": DECLINED, "at": at})


def test_undo_brings_back_the_day(client):
    before = client.get("/api/schedules/s1", params={"date": DAY}).json()["items"]
    assert DECLINED not in [i["program_id"] for i in skip(client)]
    r = undo(client)
    assert r.status_code == 200
    assert r.json()["items"] == before


def test_undo_clears_rule_and_log(client, db):
    client.get("/api/schedules/s1", params={"date": DAY})
    session = next(open_session(db))
    count = lambda: (
        session.query(WatchLog).filter_by(senior_id="s1", feedback="next", how_started="plan").count()
    )
    old = count()
    skip(client)
    session.expire_all()
    assert count() == old + 1
    undo(client)
    session.expire_all()
    rules = session.query(UserRule).filter_by(senior_id="s1", kind="skip_today").all()
    assert rules and not any(r.active for r in rules)
    assert count() == old


def test_get_after_undo_keeps_it(client):
    before = client.get("/api/schedules/s1", params={"date": DAY}).json()["items"]
    skip(client)
    undo(client)
    assert client.get("/api/schedules/s1", params={"date": DAY, "at": AT}).json()["items"] == before


def test_nothing_to_undo(client):
    client.get("/api/schedules/s1", params={"date": DAY})
    assert undo(client).status_code == 409


def test_undo_twice(client):
    client.get("/api/schedules/s1", params={"date": DAY})
    skip(client)
    assert undo(client).status_code == 200
    assert undo(client).status_code == 409


def test_can_skip_again_after_undo(client):
    client.get("/api/schedules/s1", params={"date": DAY})
    skip(client)
    undo(client)
    assert DECLINED not in [i["program_id"] for i in skip(client)]
