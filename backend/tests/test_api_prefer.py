"""시간대 장르 규칙 API (결정 D70) — "아침엔 뉴스".

- POST   /api/schedules/{id}/rules/prefer {genre, from_time, to_time, at} → 바뀐 ScheduleResponse
  같은 장르를 다시 보내면 시간대만 바뀜 (옛 규칙은 끔). at 전에 시작한 칸은 그대로 (지금 칸 고정)
- DELETE /api/schedules/{id}/rules/prefer?genre=&at= → 규칙 끄고 다시 짠 ScheduleResponse (기록은 남김)
판정은 응답·DB 를 직접 비교.
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import UserRule

DAY = "2026-12-01"
EARLY = f"{DAY}T05:00:00"  # 기상(06:00) 전 → 하루 전체를 다시 짬
MORNING_NEWS = "KBS1-20261201-0600"  # 샘플: 06:00~08:00 KBS1 아침 뉴스


@pytest.fixture
def db(tmp_path):
    return tmp_path / "prefer.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def rules_in_db(db, kind="prefer"):
    s = next(open_session(db))
    return list(s.scalars(select(UserRule).where(UserRule.senior_id == "s1", UserRule.kind == kind)))


def body(genre="뉴스", a="06:00", b="09:00", at=EARLY):
    return {"genre": genre, "from_time": a, "to_time": b, "at": at}


def news_in_window(items, a="06:00", b="09:00"):
    out = []
    for it in items:
        t = datetime.fromisoformat(it["start"]).strftime("%H:%M")
        if a <= t < b and "뉴스" in it["title"]:
            out.append(it)
    return out


def test_prefer_adds_morning_news_and_saves_rule(client, db):
    before = client.get("/api/schedules/s1", params={"date": DAY}).json()["items"]
    assert MORNING_NEWS not in [i["program_id"] for i in before], "규칙 전엔 아침 뉴스 없음"
    r = client.post("/api/schedules/s1/rules/prefer", json=body())
    assert r.status_code == 200
    items = r.json()["items"]
    got = news_in_window(items)
    assert [i["program_id"] for i in got] == [MORNING_NEWS] and "뉴스" in got[0]["reason"]
    picks = lambda xs: {i["program_id"] for i in xs if i["kind"] == "pick"}
    assert picks(before) <= picks(items), "평소 보던 방송 칸은 그대로 (시간대 칸은 하루 상한 밖, D70)"
    (row,) = rules_in_db(db)
    assert (row.target_type, row.target, row.from_time, row.to_time, row.active) == (
        "genre",
        "뉴스",
        "06:00",
        "09:00",
        True,
    )
    again = client.get("/api/schedules/s1", params={"date": DAY}).json()["items"]
    assert [i["program_id"] for i in again] == [i["program_id"] for i in items], "GET 도 같은 하루표"


def test_same_genre_again_replaces_window(client, db):
    client.post("/api/schedules/s1/rules/prefer", json=body())
    client.post("/api/schedules/s1/rules/prefer", json=body(a="18:00", b="21:00"))
    rows = rules_in_db(db)
    assert [(r.from_time, r.active) for r in rows] == [("06:00", False), ("18:00", True)]


def test_delete_turns_rule_off(client, db):
    client.post("/api/schedules/s1/rules/prefer", json=body())
    r = client.delete("/api/schedules/s1/rules/prefer", params={"genre": "뉴스", "at": EARLY})
    assert r.status_code == 200
    assert [x.active for x in rules_in_db(db)] == [False]
    assert (
        client.delete("/api/schedules/s1/rules/prefer", params={"genre": "뉴스", "at": EARLY}).status_code
        == 404
    )


def test_slots_started_before_at_stay(client):
    first = client.get("/api/schedules/s1", params={"date": DAY, "at": f"{DAY}T12:00:00"}).json()["items"]
    kept = [i for i in first if i["start"] <= f"{DAY}T12:00:00"]
    items = client.post("/api/schedules/s1/rules/prefer", json=body(at=f"{DAY}T12:00:00")).json()["items"]
    assert [i for i in items if i["start"] <= f"{DAY}T12:00:00"] == kept, "지난 칸·지금 칸은 안 바뀜"


@pytest.mark.parametrize(
    "bad",
    [
        body(a="6시", b="09:00"),
        body(a="09:00", b="09:00"),
        body(a="25:00", b="09:00"),
        body(genre=""),
        body(at=f"{DAY}T05:00:00+09:00"),
    ],
)
def test_bad_input_is_422(client, bad):
    assert client.post("/api/schedules/s1/rules/prefer", json=bad).status_code == 422


def test_unknown_senior_is_404(client):
    assert client.post("/api/schedules/nobody/rules/prefer", json=body()).status_code == 404
