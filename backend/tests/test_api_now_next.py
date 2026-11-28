"""F2 지금·다음 API + 평가 보내기 (설계/평가_지금다음_설계.md 5·7절, 결정 D62).

- GET  /api/schedules/{id}/now?at=가상시각  → 저장된 하루표에서 now·next·upcoming(최대 2) 꺼내기만 (다시 안 짬)
- POST /api/schedules/{id}/feedback {program_id, action, at, watched_min?}
  accept → how_started=plan / later → feedback=next·skipped + skip_today / no → feedback=help·help_cancel /
  like·dislike → feedback 값. 그다음 make_schedule(now=at) → 지금 칸·지난 칸은 그대로
- 그날 기록은 그날 하루표 취향에 안 들어감 (기존 규칙: 기록은 그 전날까지). 그래서 좋아요·싫어요는 다음 날부터,
  '다음에'(skip_today)는 바로 반영
판정은 응답·DB 를 직접 비교 (엔진 함수 재사용 X).
"""

from datetime import datetime, timedelta
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import UserRule, WatchLog

DAY = "2026-12-01"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "nn.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def session_of(db):
    return next(open_session(db))


def schedule(client):
    return client.get("/api/schedules/s1", params={"date": DAY}).json()["items"]


def mid(item) -> str:
    a, b = datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"])
    return (a + (b - a) / 2).isoformat()


def now_next(client, at, sid="s1"):
    return client.get(f"/api/schedules/{sid}/now", params={"at": at})


# 1
def test_middle_of_slot_gives_now_and_next(client):
    items = schedule(client)
    k = len(items) // 2
    body = now_next(client, mid(items[k])).json()
    assert body["senior_id"] == "s1"
    assert body["now"]["program_id"] == items[k]["program_id"]
    assert body["next"]["program_id"] == items[k + 1]["program_id"]
    assert [u["program_id"] for u in body["upcoming"]] == [i["program_id"] for i in items[k + 2 : k + 4]]


# 2
def test_gap_between_slots_now_is_null(client):
    items = schedule(client)
    gaps = [
        (a, b)
        for a, b in pairwise(items)
        if datetime.fromisoformat(b["start"]) > datetime.fromisoformat(a["end"])
    ]
    assert gaps, "샘플 s1 하루표에 빈 시간이 하나는 있어야 함"
    a, b = gaps[0]
    body = now_next(client, a["end"]).json()
    assert body["now"] is None
    assert body["next"]["program_id"] == b["program_id"]


# 3
def test_after_last_slot_all_null(client):
    items = schedule(client)
    at = (datetime.fromisoformat(items[-1]["end"]) + timedelta(minutes=1)).isoformat()
    body = now_next(client, at).json()
    assert body["now"] is None and body["next"] is None and body["upcoming"] == []


def test_at_is_required_and_unknown_senior_404(client):
    assert client.get("/api/schedules/s1/now").status_code == 422
    assert now_next(client, f"{DAY}T10:00:00", sid="s9").status_code == 404


def test_now_without_saved_schedule_makes_one(client):
    """그날 저장본이 없으면 한 번 짜서 저장 → 그 뒤 GET 하루표와 같은 칸."""
    body = now_next(client, f"{DAY}T00:00:00").json()
    items = schedule(client)
    assert body["next"]["program_id"] == items[0]["program_id"]


def test_now_does_not_replan(client, db):
    """지금·다음 조회는 꺼내기만: plan_versions 줄 수가 안 늘어남."""
    from app.models.db import PlanVersion

    items = schedule(client)
    s = session_of(db)
    before = len(list(s.scalars(select(PlanVersion))))
    now_next(client, mid(items[2]))
    now_next(client, mid(items[3]))
    s.expire_all()
    assert len(list(s.scalars(select(PlanVersion)))) == before


def post(client, program_id, action, at, **extra):
    return client.post(
        "/api/schedules/s1/feedback", json={"program_id": program_id, "action": action, "at": at, **extra}
    )


# 4
def test_dislike_keeps_current_and_past_slots(client, db):
    items = schedule(client)
    k = len(items) // 2
    at = mid(items[k])
    r = post(client, items[k]["program_id"], "dislike", at)
    assert r.status_code == 200
    after = r.json()["items"]
    t = datetime.fromisoformat(at)
    keep = lambda xs: [(i["program_id"], i["start"]) for i in xs if datetime.fromisoformat(i["start"]) <= t]
    assert keep(after) == keep(items)
    log = session_of(db).scalars(select(WatchLog).order_by(WatchLog.id.desc())).first()
    assert (log.feedback, log.series_key != "") == ("dislike", True)


# 5
def test_later_adds_skip_today_and_removes_that_slot(client, db):
    items = schedule(client)
    k = len(items) // 2
    target = next(i for i in items[k + 1 :] if i["kind"] == "pick")
    r = post(client, target["program_id"], "later", mid(items[k]))
    assert r.status_code == 200
    assert target["program_id"] not in {i["program_id"] for i in r.json()["items"]}
    s = session_of(db)
    rule = s.scalars(select(UserRule).order_by(UserRule.id.desc())).first()
    assert (rule.kind, rule.date) == ("skip_today", DAY)
    log = s.scalars(select(WatchLog).order_by(WatchLog.id.desc())).first()
    assert (log.feedback, log.end_reason) == ("next", "skipped")


@pytest.mark.parametrize(
    ("action", "want"),
    [
        ("accept", ("none", "plan", "completed")),
        ("no", ("help", "plan", "help_cancel")),
        ("like", ("like", "plan", "completed")),
    ],
)
def test_actions_write_one_log(client, db, action, want):
    items = schedule(client)
    s = session_of(db)
    n = len(list(s.scalars(select(WatchLog))))
    r = post(client, items[3]["program_id"], action, mid(items[3]), watched_min=12)
    assert r.status_code == 200
    s.expire_all()
    logs = list(s.scalars(select(WatchLog).order_by(WatchLog.id)))
    assert len(logs) == n + 1
    assert (logs[-1].feedback, logs[-1].how_started, logs[-1].end_reason) == want
    assert logs[-1].watched_min == 12


def test_unknown_program_and_bad_action(client):
    schedule(client)
    assert post(client, "없는방송", "like", f"{DAY}T10:00:00").status_code == 404
    assert post(client, "x", "hate", f"{DAY}T10:00:00").status_code == 422


# 7
def test_plain_get_unchanged(client):
    assert schedule(client) == schedule(client)
