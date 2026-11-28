"""ZONE Z2 저장·API (설계/ZONE_설계.md 3·6·7절, 결정 D63).

- zones 표(주제 4칸·origin·즐겨찾기·active) + zone_rejections 표(제안 거절, 14일 다시 제안 안 함)
- /api/schedules/{id}/zones: 목록(+오늘의 제안 1개) · 만들기 · 이름·즐겨찾기 바꾸기 · 지우기(active False)
- /zones/suggestion/reject: 제안 거절 → 14일 동안 같은 주제 제안 안 함
- /zones/{zone_id}/schedule?at=: ZONE 편성표 (하루표 plan_items 안 바뀜 — MZ3)
샘플 기준 제안: s1 = 송미란(출연자), s2 = 뉴스(장르), s3 = 없음 (Z1 결과).
판정은 응답·DB 를 직접 본다 (엔진 함수 재사용 X).
"""

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.engine.zone import ZoneTopic, suggest_zones
from app.main import app
from app.models.db import PlanItem, WatchLog

DAY = "2026-12-01"
BASE = "/api/schedules/{}/zones"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "z.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def zones(client, sid="s1", day=DAY):
    return client.get(BASE.format(sid), params={"date": day})


def create(client, sid="s1", **body):
    return client.post(BASE.format(sid), json={"name": "요리 ZONE", **body})


def test_empty_list_has_suggestion(client):
    body = zones(client).json()
    assert body["zones"] == []
    assert body["suggestion"]["cast"] == ["송미란"]
    assert zones(client, "s2").json()["suggestion"]["genres"] == ["뉴스"]
    assert zones(client, "s3").json()["suggestion"] is None


def test_create_and_list(client):
    r = create(client, genres=["요리"])
    assert r.status_code == 201
    z = r.json()
    assert (z["name"], z["genres"], z["origin"], z["favorite"]) == ("요리 ZONE", ["요리"], "user", False)
    assert [x["id"] for x in zones(client).json()["zones"]] == [z["id"]]


def test_create_needs_a_topic_and_name(client):
    assert create(client).status_code == 422
    assert client.post(BASE.format("s1"), json={"name": "", "genres": ["요리"]}).status_code == 422
    assert create(client, sid="s9", genres=["요리"]).status_code == 404


def test_accepting_suggestion_removes_it(client):
    sug = zones(client).json()["suggestion"]
    r = create(client, name=sug["name"], cast=sug["cast"], origin="suggested")
    assert r.status_code == 201
    body = zones(client).json()
    assert body["suggestion"] is None or body["suggestion"]["cast"] != ["송미란"]


def test_update_name_and_favorite_sorts_first(client):
    a = create(client, genres=["요리"]).json()
    b = create(client, name="트로트 ZONE", genres=["트로트"]).json()
    r = client.patch(f"{BASE.format('s1')}/{b['id']}", json={"favorite": True, "name": "노래 ZONE"})
    assert r.status_code == 200 and r.json()["name"] == "노래 ZONE"
    assert [x["id"] for x in zones(client).json()["zones"]] == [b["id"], a["id"]]


def test_delete_hides_and_other_senior_cannot_touch(client):
    z = create(client, genres=["요리"]).json()
    assert client.delete(f"{BASE.format('s2')}/{z['id']}").status_code == 404
    assert client.patch(f"{BASE.format('s2')}/{z['id']}", json={"favorite": True}).status_code == 404
    assert client.delete(f"{BASE.format('s1')}/{z['id']}").status_code == 204
    assert zones(client).json()["zones"] == []
    assert client.delete(f"{BASE.format('s1')}/{z['id']}").status_code == 404


def test_reject_suggestion_for_14_days(client):
    r = client.post(
        f"{BASE.format('s1')}/suggestion/reject", json={"kind": "cast", "value": "송미란", "date": DAY}
    )
    assert r.status_code == 200
    assert (r.json()["suggestion"] or {}).get("cast") != ["송미란"]
    assert (zones(client, day="2026-12-14").json()["suggestion"] or {}).get("cast") != ["송미란"]


def test_reject_expires_after_14_days():
    """엔진: 거절 14일 지나면 다시 제안 (14일째까지는 안 함)."""
    logs = [
        WatchLog(
            senior_id="t",
            channel_id="KBS1",
            series_key="k",
            genre="요리",
            genres=["요리"],
            cast=[],
            started_at=datetime(2026, 12, d, 20),
            watched_min=60,
            how_started="chosen",
        )
        for d in (10, 11, 12)
    ]
    rejected = {("genre", "요리"): date(2026, 12, 4)}
    names = lambda today: [z.genres for z in suggest_zones(logs, [], today, rejected)]
    assert names(date(2026, 12, 13)) == []
    assert names(date(2026, 12, 17)) == []  # 13일 뒤
    assert names(date(2026, 12, 18)) == [("요리",)]  # 14일 뒤 (기록도 14일 안)


def test_zone_schedule_does_not_touch_plan(client, db):
    client.get("/api/schedules/s1", params={"date": DAY})
    s = next(open_session(db))
    before = [(x.program_id, x.start) for x in s.scalars(select(PlanItem).order_by(PlanItem.id))]
    z = create(client, genres=["트로트"]).json()
    r = client.get(f"{BASE.format('s1')}/{z['id']}/schedule", params={"at": f"{DAY}T09:00:00"})
    assert r.status_code == 200
    body = r.json()
    assert (body["senior_id"], body["date"]) == ("s1", DAY)
    assert body["items"], "샘플 s1 트로트 ZONE 은 칸이 있어야 함 (Z1: 8칸)"
    assert all(i["start"] >= f"{DAY}T08:" or i["end"] > f"{DAY}T09:00" for i in body["items"])
    s.expire_all()
    assert [(x.program_id, x.start) for x in s.scalars(select(PlanItem).order_by(PlanItem.id))] == before


def test_zone_schedule_unknown_zone_404(client):
    assert (
        client.get(f"{BASE.format('s1')}/999/schedule", params={"at": f"{DAY}T09:00:00"}).status_code == 404
    )


def test_existing_zone_blocks_same_suggestion():
    """엔진: 이미 같은 주제 ZONE 이 있으면 제안 안 함 (Z1 규칙 그대로, 거절 인자 없이도 동작)."""
    assert suggest_zones([], [ZoneTopic(name="x", genres=("요리",))], date(2026, 12, 1)) == []
