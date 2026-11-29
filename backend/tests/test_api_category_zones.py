"""카테고리 기본 ZONE (결정 D67, 11/29 사용자).

ZONE 은 자녀가 만드는 것만이 아니라, 처음부터 카테고리별 ZONE(음악·여행·운동·요리·자연)이 깔려 있고
들어온 그때(가상 시각 at) 오늘 편성표를 새로 짠다. 카테고리 안 내용은 그분 취향 점수로 고르고(트로트·클래식…),
목록 순서도 취향 순 (오늘 편성 칸 평균 점수 높은 순, 칸 없는 카테고리는 맨 뒤). 기본 장르를 정하지 않음 —
카테고리 목록은 모두에게 같고, 순서와 안 내용만 사람마다 다름.
- GET /api/schedules/{id}/zones/categories?at=            → CategoryZoneListResponse
- GET /api/schedules/{id}/zones/categories/{key}/schedule?at= → ScheduleResponse (하루표 plan_items 안 바뀜)
기존 사용자 ZONE API(/zones, /zones/{id}/schedule)는 그대로.
"""

from itertools import pairwise

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine import config
from app.main import app

AT = "2026-12-01T13:10"


@pytest.fixture
def client(tmp_path):
    db = tmp_path / "cz.db"

    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def cats(client, sid="s1", at=AT):
    r = client.get(f"/api/schedules/{sid}/zones/categories", params={"at": at})
    assert r.status_code == 200, r.text
    return r.json()


def zsched(client, key, sid="s1", at=AT):
    return client.get(f"/api/schedules/{sid}/zones/categories/{key}/schedule", params={"at": at})


def test_all_categories_listed_once(client):
    body = cats(client)
    keys = [c["key"] for c in body["categories"]]
    assert sorted(keys) == sorted(c["key"] for c in config.CATEGORY_ZONES)
    assert body["senior_id"] == "s1"


def test_order_is_by_taste_and_empty_last(client):
    body = cats(client)["categories"]
    full = [c for c in body if c["item_count"] > 0]
    empty = [c for c in body if c["item_count"] == 0]
    assert body == full + empty
    for a, b in pairwise(full):
        assert a["taste"] >= b["taste"]
    for c in empty:
        assert c["empty_reason"]


def test_order_differs_by_person(client):
    s1 = [c["key"] for c in cats(client, "s1")["categories"]]
    s3 = [c["key"] for c in cats(client, "s3")["categories"]]
    assert s1[0] == "music"  # 트로트·송미란 좋아하는 s1
    assert s1 != s3


def test_schedule_matches_list_and_topic(client):
    for c in cats(client)["categories"]:
        r = zsched(client, c["key"])
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == c["item_count"]
        for a, b in pairwise(items):
            assert a["end"] <= b["start"]
        assert all(i["end"] > AT for i in items)


def test_music_follows_taste(client):
    items = zsched(client, "music").json()["items"]
    titles = [i["title"] for i in items]
    assert any("트로트" in t for t in titles)


def test_day_plan_untouched(client):
    before = client.get("/api/schedules/s1", params={"date": "2026-12-01"}).json()
    zsched(client, "travel")
    after = client.get("/api/schedules/s1", params={"date": "2026-12-01"}).json()
    assert before == after


def test_unknown_category_404(client):
    assert zsched(client, "nope").status_code == 404


def test_unknown_senior_404(client):
    r = client.get("/api/schedules/zz/zones/categories", params={"at": AT})
    assert r.status_code == 404


def test_user_zone_api_still_works(client):
    r = client.post("/api/schedules/s1/zones", json={"name": "트로트 ZONE", "genres": ["트로트"]})
    assert r.status_code == 201
    zid = r.json()["id"]
    assert client.get(f"/api/schedules/s1/zones/{zid}/schedule", params={"at": AT}).status_code == 200
    assert client.get("/api/schedules/s1/zones", params={"date": "2026-12-01"}).status_code == 200
