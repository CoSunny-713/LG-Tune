"""관심사 저장 API: 자녀 폰에서 고른 관심사 → seniors.seed_prefs → 다음 하루표 계산에 반영.

- GET/PUT /api/schedules/{id}/interests
- 아무것도 안 고르면 기본 장르 없이 빈 값 (pref_source=none)
- 언제든 통째로 바꿀 수 있고, 바꾼 뒤 하루표가 실제로 달라진다
- 관심사 맛보기 (D73): 취향 비중은 그대로(기록이 늘 큼), 바꾼 뒤 며칠은 새 장르를 '새로 추천' 1칸에 먼저.
  기록 많은 s1 도 다음 날 하루표에 보임, 어르신(14일)이 가족(7일)보다 오래, 기간 지나면 원래대로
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


def test_change_reaches_schedule(client, monkeypatch):
    from app.engine import config

    # 되돌릴 때 '맛보기' 칸이 새로 생기는데, 샘플에서는 그 칸이 원래 방송과 우연히 같아서 "그대로"가 성립함.
    # 채널 항목(D96)을 켜면 맛보기 칸이 다른 방송으로 잡혀 이 비교가 깨지므로 여기서는 끄고 본다.
    monkeypatch.setattr(config, "CHANNEL_WEIGHT", 0.0)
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


def trial_items(client, sid):
    items = client.get(f"/api/schedules/{sid}", params={"date": DAY}).json()["items"]
    return [i for i in items if i["reason"].startswith("관심사로 고르신")]


def put(client, sid, genre, by, day):
    r = client.put(URL.format(sid), json={"genres": [genre], "by": by, "date": day})
    assert r.status_code == 200
    return r.json()


def test_who_changed_sets_source(client):
    assert put(client, "s1", "요리", "family", DAY)["pref_source"] == "child"
    assert put(client, "s1", "요리", "senior", DAY)["pref_source"] == "self"
    assert client.put(URL.format("s1"), json={"by": "senior", "date": DAY}).json()["pref_source"] == "none"


@pytest.mark.parametrize("by", ["family", "senior"])
def test_rich_history_gets_one_trial_slot(client, by):
    """기록 107개 s1: 취향 비중은 기록 위주 그대로라 예전엔 0칸 변화. 이제 다음 날 고른 장르 맛보기 1칸."""
    put(client, "s1", "스포츠", by, "2026-11-01")  # 30일 전 → 맛보기 끝
    assert trial_items(client, "s1") == []
    put(client, "s1", "스포츠", by, "2026-11-30")  # 어제 바꿈
    trial = trial_items(client, "s1")
    assert len(trial) == 1 and "스포츠" in GENRES[trial[0]["program_id"]]


def test_already_watched_genre_no_trial(client):
    """이미 많이 보는 장르(트로트)는 맛보기 안 함 — 하루표에 이미 나옴."""
    put(client, "s1", "트로트", "family", DAY)
    assert trial_items(client, "s1") == []


def test_senior_lasts_longer_than_family(client):
    """10일 전 바꿈: 가족(7일)은 끝났고, 어르신(14일)은 아직 맛보기."""
    put(client, "s1", "스포츠", "family", "2026-11-21")
    assert trial_items(client, "s1") == []
    put(client, "s1", "스포츠", "senior", "2026-11-21")
    assert len(trial_items(client, "s1")) == 1


def test_trial_genres_window():
    from datetime import date

    from app.engine.preference import find_trial_genres

    d, seed = date(2026, 12, 1), {"genres": ["스포츠", "트로트"], "set_on": "2026-12-01"}
    seen = {"트로트": 0.4}
    assert find_trial_genres("child", seed, seen, d) == ("스포츠",)  # 이미 보는 트로트는 빠짐
    assert find_trial_genres("none", seed, seen, d) == ()
    assert find_trial_genres("child", {"genres": ["스포츠"]}, seen, d) == ()  # 바꾼 날 모름 (예전 데이터)
    assert find_trial_genres("child", {**seed, "set_on": "2026-11-24"}, seen, d) == ()  # 가족 7일 끝
    assert find_trial_genres("self", {**seed, "set_on": "2026-11-18"}, seen, d) == (
        "스포츠",
    )  # 어르신 13일째
    assert find_trial_genres("child", {**seed, "set_on": "2026-12-02"}, seen, d) == ()  # 미래 날짜 무시
