"""하루표 GET 의 선택 파라미터 at (가상 시각, D65): 주면 at 전에 시작한 칸은 고정, 없으면 전과 같음.
판정은 응답·DB 를 직접 본다 (엔진 함수 재사용 X).
"""

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import Senior

DAY = "2026-12-01"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "at.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.pop(get_session, None)


def get(client, **params):
    return client.get("/api/schedules/s3", params={"date": DAY, **params})


def change_interests(db):
    s = next(open_session(db))
    s3 = s.get(Senior, "s3")
    s3.seed_prefs = {"series": [], "cast": [], "genres": ["스포츠", "영화"]}
    s.commit()
    s.close()


def fixed(items, at):
    return [(i["program_id"], i["start"]) for i in items if i["start"] < at]


def test_at_keeps_slots_started_before_it(client, db):
    before = get(client).json()["items"]
    at = before[len(before) // 2]["start"][:11] + "15:00:00"
    change_interests(db)
    after = get(client, at=at).json()["items"]
    assert fixed(after, at) == fixed(before, at)
    assert [i["program_id"] for i in after] != [i["program_id"] for i in before]  # 뒤는 새 관심사로 바뀜


def test_without_at_same_as_before(client, db):
    before = get(client).json()["items"]
    change_interests(db)
    after = get(client).json()["items"]
    assert any("스포츠" in i["reason"] or "영화" in i["reason"] for i in after)
    assert after != before


def test_same_at_twice_same_result(client):
    get(client)
    a = get(client, at=f"{DAY}T12:00:00").json()
    b = get(client, at=f"{DAY}T12:00:00").json()
    assert a == b


def test_at_without_date_uses_its_day(client):
    r = client.get("/api/schedules/s3", params={"at": f"{DAY}T12:00:00"})
    assert r.status_code == 200 and r.json()["date"] == DAY


@pytest.mark.parametrize("at", [f"{DAY}T12:00:00+09:00", "9999-12-31T12:00:00", "2026-12-05T12:00:00"])
def test_bad_at_is_422(client, at):
    assert get(client, at=at).status_code == 422  # 시간대 · 범위 밖 · date 와 다른 날
