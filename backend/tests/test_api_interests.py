"""관심사 저장 API: 자녀 폰에서 고른 관심사 → seniors.seed_prefs → 다음 하루표 계산에 반영.

- GET/PUT /api/schedules/{id}/interests
- 아무것도 안 고르면 기본 장르 없이 빈 값 (pref_source=none)
- 언제든 통째로 바꿀 수 있고, 바꾼 뒤 하루표가 실제로 달라진다
- 바꾼 뒤 며칠은 관심사를 더 믿음 (D67): 기록 많은 s1 도 다음 날 하루표에 보임, 어르신(senior)이 가족보다 세고 오래, 기간 지나면 기록 위주
판정은 응답·DB 를 직접 본다.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import Senior

DAY = "2026-12-01"
URL = "/api/schedules/{}/interests"
SAMPLE = Path(__file__).resolve().parents[2] / "data" / "sample" / "programs.json"
GENRES = {p["id"]: p.get("genres") or [p["genre"]] for p in json.loads(SAMPLE.read_text(encoding="utf-8"))}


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
    r = client.put(URL.format("s1"), json={"genres": [" 요리 ", "요리", ""], "cast": ["송미란"], "date": DAY})
    assert r.status_code == 200
    assert r.json()["genres"] == ["요리"] and r.json()["series"] == []
    seed, source = seed_in_db(db, "s1")
    assert seed == {"series": [], "cast": ["송미란"], "genres": ["요리"], "set_on": DAY}
    assert source == "child"


def test_empty_means_no_default(client, db):
    r = client.put(URL.format("s3"), json={"date": DAY})
    assert r.status_code == 200
    body = r.json()
    assert body["genres"] == [] and body["series"] == [] and body["cast"] == []
    assert body["pref_source"] == "none"
    assert seed_in_db(db, "s3") == ({"series": [], "cast": [], "genres": [], "set_on": DAY}, "none")
    assert client.get("/api/schedules/s3", params={"date": DAY}).status_code == 200


def test_change_reaches_schedule(client):
    before = plan_of(client, "s3")  # s3: 기록 적음 → 관심사 영향 큼
    client.put(URL.format("s3"), json={"genres": ["뉴스", "시사"], "date": DAY})
    after = plan_of(client, "s3")
    assert before != after
    client.put(URL.format("s3"), json={"genres": ["건강", "교양", "요리"], "date": DAY})
    assert plan_of(client, "s3") == before  # 되돌리면 그대로 (같은 입력 → 같은 하루표)


def test_limits_and_unknown(client):
    assert client.put(URL.format("s1"), json={"genres": ["x" * 41], "date": DAY}).status_code == 422
    assert (
        client.put(URL.format("s1"), json={"cast": [str(i) for i in range(21)], "date": DAY}).status_code
        == 422
    )
    assert client.put(URL.format("nobody"), json={"date": DAY}).status_code == 404
    assert client.get(URL.format("nobody")).status_code == 404
    assert client.put(URL.format("s1"), json={}).status_code == 422  # 바꾼 날 필수
    assert client.put(URL.format("s1"), json={"date": "2026-13-01"}).status_code == 422
    assert client.put(URL.format("s1"), json={"date": DAY, "by": "robot"}).status_code == 422


def count_genre(client, sid, genre):
    items = client.get(f"/api/schedules/{sid}", params={"date": DAY}).json()["items"]
    return sum(genre in GENRES.get(i["program_id"], []) for i in items if i["kind"] != "lg")


def put(client, sid, genre, by, day):
    r = client.put(URL.format(sid), json={"genres": [genre], "by": by, "date": day})
    assert r.status_code == 200
    return r.json()


def test_who_changed_sets_source(client):
    assert put(client, "s1", "요리", "family", DAY)["pref_source"] == "child"
    assert put(client, "s1", "요리", "senior", DAY)["pref_source"] == "self"
    assert client.put(URL.format("s1"), json={"by": "senior", "date": DAY}).json()["pref_source"] == "none"


@pytest.mark.parametrize("by", ["family", "senior"])
def test_rich_history_still_shows_next_day(client, by):
    """기록 107개 s1: 예전엔 관심사를 바꿔도 하루표 0칸 변화. 이제 바꾼 다음 날 고른 장르가 보임."""
    put(client, "s1", "시사", by, "2026-11-01")  # 30일 전 → 기간 끝, 기록 위주
    assert count_genre(client, "s1", "시사") == 0
    put(client, "s1", "시사", by, "2026-11-30")  # 어제 바꿈
    assert count_genre(client, "s1", "시사") >= 1


def test_senior_lasts_longer_than_family(client):
    """10일 전 바꿈: 가족(10일)은 끝나 기록 위주로 돌아오고, 어르신(21일)은 아직 반영."""
    put(client, "s1", "시사", "family", "2026-11-01")
    expired = count_genre(client, "s1", "시사")
    put(client, "s1", "시사", "family", "2026-11-21")
    assert count_genre(client, "s1", "시사") == expired
    put(client, "s1", "시사", "senior", "2026-11-21")
    assert count_genre(client, "s1", "시사") > expired


def test_interest_cap_curve():
    from datetime import date

    from app.engine.preference import interest_cap

    d = date(2026, 12, 1)
    assert interest_cap("child", None, d) == 1.0  # 바꾼 날 모름 (예전 데이터·시뮬레이션) → 그대로
    assert interest_cap("none", "2026-12-01", d) == 1.0
    assert interest_cap("child", "2026-12-01", d) == 0.2  # 바꾼 날
    assert interest_cap("child", "2026-11-27", d) == 0.2  # 앞 절반 유지
    assert 0.2 < interest_cap("child", "2026-11-24", d) < 1.0  # 뒤 절반 올라감
    assert interest_cap("child", "2026-11-21", d) == 1.0  # 10일 → 끝
    assert interest_cap("self", "2026-11-21", d) == 0.1  # 어르신은 아직 앞 절반
    assert interest_cap("self", "2026-12-02", d) == 1.0  # 미래 날짜 → 무시
