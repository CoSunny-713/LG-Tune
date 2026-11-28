"""레드팀(11/28, review/엔진_레드팀_1128.md) 재현 입력 → 막혔는지. 결정 D64.

H1 하루표 GET 이 지금 칸 고정을 깨뜨림 → 그날 저장본이 있으면 그대로 돌려줌. /view 는 저장 안 함
H2 공백 이름 ZONE 저장 후 목록 500 → commit 전에 422. 주제 칸 20개·40자 상한
H3 평가 연타·가짜 평가 → 같은 (어르신, 칸, 행동, 하루표 날짜) 1번만 / 그날 하루표 칸만 / at 은 그날 기상~취침 /
   watched_min 은 칸 길이까지
H4 LG 칸에 '다음에'·'안 볼래' → LG 도 id 로 막음, 채점 M2 도 LG 를 id 로 대조
M1 시간대 붙은 시각·극단 날짜·없는 날짜 → 422 (500 아님)
M5 다른 어르신 칸으로 평가 → 422 (그 어르신 하루표 칸만 받음)
판정은 응답·DB 를 직접 본다 (엔진 함수 재사용 X).
"""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import UserRule, WatchLog

DAY = "2026-12-01"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "rt.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.pop(get_session, None)


def day_items(client, sid="s1", day=DAY):
    return client.get(f"/api/schedules/{sid}", params={"date": day}).json()["items"]


def mid(item) -> str:
    a, b = datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"])
    return (a + (b - a) / 2).isoformat()


def post(client, program_id, action, at, sid="s1", **extra):
    return client.post(
        f"/api/schedules/{sid}/feedback", json={"program_id": program_id, "action": action, "at": at, **extra}
    )


def logs(db):
    s = next(open_session(db))
    return list(s.scalars(select(WatchLog).order_by(WatchLog.id)))


def before(items, at):
    return [(i["program_id"], i["start"]) for i in items if i["start"] <= at]


# ── H1 ──
def test_h1_get_after_feedback_keeps_current_and_past(client):
    items = day_items(client)
    picks = [i for i in items if i["kind"] == "pick"]
    x = picks[len(picks) // 2]
    at = mid(x)
    after_fb = post(client, x["program_id"], "later", at).json()["items"]
    again = day_items(client)
    client.get("/api/schedules/s1/view", params={"date": DAY})
    later = day_items(client)
    now = client.get("/api/schedules/s1/now", params={"at": at}).json()["now"]
    assert before(again, at) == before(after_fb, at) == before(later, at)
    assert now["program_id"] == x["program_id"]
    assert again == after_fb == later


def test_h1_first_get_still_plans(client):
    assert day_items(client)


# ── H2 ──
@pytest.mark.parametrize(
    "body",
    [
        {"name": "   ", "genres": ["드라마"]},
        {"name": "x", "genres": ["드라마"] * 21},
        {"name": "x", "keywords": ["가" * 41]},
    ],
)
def test_h2_bad_zone_is_422_and_list_survives(client, body):
    assert client.post("/api/schedules/s1/zones", json=body).status_code == 422
    assert client.get("/api/schedules/s1/zones").status_code == 200


def test_h2_patch_blank_name_is_422(client):
    z = client.post("/api/schedules/s1/zones", json={"name": "요리", "genres": ["요리"]}).json()
    assert client.patch(f"/api/schedules/s1/zones/{z['id']}", json={"name": "  "}).status_code == 422
    assert client.get("/api/schedules/s1/zones").json()["zones"][0]["name"] == "요리"


# ── H3 ──
def test_h3_repeated_no_counts_once(client, db):
    items = day_items(client)
    x = next(i for i in items if i["kind"] == "pick")
    n = len(logs(db))
    t = datetime.fromisoformat(x["start"])
    for k in range(3):
        assert post(client, x["program_id"], "no", (t + timedelta(minutes=k)).isoformat()).status_code == 200
    assert len(logs(db)) == n + 1


def test_h3_past_day_like_spam_rejected(client, db):
    """t5: 전날 시각(그날 하루표 칸 아님)으로 좋아요 30번 → 전부 422, 기록 0."""
    items = day_items(client)
    x = items[0]
    n = len(logs(db))
    codes = {
        post(client, x["program_id"], "like", f"2026-11-30T11:{k:02d}:00").status_code for k in range(30)
    }
    assert codes == {422}
    assert len(logs(db)) == n


def test_h3_program_not_in_plan_is_422(client):
    items = day_items(client)
    planned = {i["program_id"] for i in items}
    other = client.get("/api/schedules/s2", params={"date": DAY}).json()["items"]
    stray = next(i for i in other if i["program_id"] not in planned)
    assert post(client, stray["program_id"], "like", mid(items[2])).status_code == 422


def test_h3_at_outside_day_is_422(client):
    items = day_items(client)
    x = items[0]
    assert post(client, x["program_id"], "like", "2030-01-01T10:00:00").status_code == 422
    assert post(client, x["program_id"], "like", f"{DAY}T03:00:00").status_code == 422  # 기상 전


def test_h3_watched_min_capped(client, db):
    items = day_items(client)
    x = items[1]
    assert post(client, x["program_id"], "accept", mid(x), watched_min=1e12).status_code == 200
    minutes = (datetime.fromisoformat(x["end"]) - datetime.fromisoformat(x["start"])).total_seconds() / 60
    assert logs(db)[-1].watched_min == minutes


# ── H4 ──
def test_h4_later_on_lg_slot_removes_it(client, db):
    items = day_items(client)
    lg = next(i for i in items if i["kind"] == "lg")
    at = (datetime.fromisoformat(lg["start"]) - timedelta(minutes=1)).isoformat()
    r = post(client, lg["program_id"], "later", at)
    assert r.status_code == 200
    assert lg["program_id"] not in {i["program_id"] for i in r.json()["items"]}
    rule = next(open_session(db)).scalars(select(UserRule).order_by(UserRule.id.desc())).first()
    assert (rule.kind, rule.target) == ("skip_today", lg["program_id"])


# ── M1 ──
@pytest.mark.parametrize("at", [f"{DAY}T10:00:00+09:00", "0001-01-01T10:00:00", "9999-12-31T10:00:00"])
def test_m1_bad_at_is_422(client, at):
    items = day_items(client)
    assert client.get("/api/schedules/s1/now", params={"at": at}).status_code == 422
    assert post(client, items[0]["program_id"], "like", at).status_code == 422
    z = client.post("/api/schedules/s1/zones", json={"name": "요리", "genres": ["요리"]}).json()
    assert client.get(f"/api/schedules/s1/zones/{z['id']}/schedule", params={"at": at}).status_code == 422


@pytest.mark.parametrize("day", ["9999-12-31", "0001-01-01"])
def test_m1_extreme_date_is_422(client, day):
    assert client.get("/api/schedules/s1", params={"date": day}).status_code == 422
    assert client.get("/api/schedules/s1/zones", params={"date": day}).status_code == 422


def test_m1_bad_reject_date_is_422(client):
    r = client.post(
        "/api/schedules/s1/zones/suggestion/reject", json={"kind": "cast", "value": "x", "date": "2026-13-45"}
    )
    assert r.status_code == 422


# ── M5 ──
def test_m5_other_seniors_slot_is_422(client):
    mine = day_items(client, "s1")
    theirs = day_items(client, "s3")
    only_mine = next(i for i in mine if i["program_id"] not in {j["program_id"] for j in theirs})
    assert post(client, only_mine["program_id"], "dislike", mid(only_mine), sid="s3").status_code == 422
