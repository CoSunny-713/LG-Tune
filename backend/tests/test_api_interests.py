"""관심사 저장 API: 자녀 폰에서 고른 관심사 → seniors.seed_prefs → 다음 하루표 계산에 반영.

- GET/PUT /api/schedules/{id}/interests
- 아무것도 안 고르면 기본 장르 없이 빈 값 (pref_source=none)
- 언제든 통째로 바꿀 수 있고, 바꾼 뒤 하루표가 실제로 달라진다
판정은 응답·DB 를 직접 본다.
"""

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import Senior

DAY = "2026-12-01"
URL = "/api/schedules/{}/interests"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "i.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def seed_in_db(db, sid):
    for s in open_session(db):
        senior = s.get(Senior, sid)
        return senior.seed_prefs, senior.pref_source


def plan_of(client, sid):
    items = client.get(f"/api/schedules/{sid}", params={"date": DAY}).json()["items"]
    return [(i["start"], i["program_id"]) for i in items]


def test_get_returns_sample_and_choices(client):
    body = client.get(URL.format("s1")).json()
    assert body["genres"] == ["트로트", "드라마"]
    assert body["pref_source"] == "child"
    assert "트로트" in body["genre_choices"] and body["genre_choices"] == sorted(body["genre_choices"])


def test_put_saves_to_seed_prefs(client, db):
    r = client.put(URL.format("s1"), json={"genres": [" 요리 ", "요리", ""], "cast": ["송미란"]})
    assert r.status_code == 200
    assert r.json()["genres"] == ["요리"] and r.json()["series"] == []
    seed, source = seed_in_db(db, "s1")
    assert seed == {"series": [], "cast": ["송미란"], "genres": ["요리"]}
    assert source == "child"


def test_empty_means_no_default(client, db):
    r = client.put(URL.format("s3"), json={})
    assert r.status_code == 200
    body = r.json()
    assert body["genres"] == [] and body["series"] == [] and body["cast"] == []
    assert body["pref_source"] == "none"
    assert seed_in_db(db, "s3") == ({"series": [], "cast": [], "genres": []}, "none")
    assert client.get("/api/schedules/s3", params={"date": DAY}).status_code == 200


def test_change_reaches_schedule(client):
    before = plan_of(client, "s3")  # s3: 기록 적음 → 관심사 영향 큼
    client.put(URL.format("s3"), json={"genres": ["뉴스", "시사"]})
    after = plan_of(client, "s3")
    assert before != after
    client.put(URL.format("s3"), json={"genres": ["건강", "교양", "요리"]})
    assert plan_of(client, "s3") == before  # 되돌리면 그대로 (같은 입력 → 같은 하루표)


def test_limits_and_unknown(client):
    assert client.put(URL.format("s1"), json={"genres": ["x" * 41]}).status_code == 422
    assert client.put(URL.format("s1"), json={"cast": [str(i) for i in range(21)]}).status_code == 422
    assert client.put(URL.format("nobody"), json={}).status_code == 404
    assert client.get(URL.format("nobody")).status_code == 404
