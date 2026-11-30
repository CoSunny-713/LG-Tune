"""Performance Tracker: 고객경험 지표 (engine/tracker.py, api/tracker.py).

- 수락률 = 수락 / (수락 + 다음에 + 됐다). 좋아요·싫어요는 평가라 분모에 안 넣음
- 직접 찾아 본 시간 비율 = 직접 고른(chosen) 시청 분 / 전체 시청 분 (낮을수록 좋음)
- 끝까지 본 비율 = 수락한 칸 중 본 시간 ≥ 칸 길이 80%
- 좋아요 비율 = 좋아요 / (좋아요 + 싫어요)
- 기록이 5개 미만이면 값 대신 '기록 부족'
엔진 품질(필수 규칙 위반 등)은 여기 안 섞음 → 합격표(report)에서 따로.
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine.tracker import MIN_N, compute_tracker, demo_session
from app.main import app
from app.models.db import ConversationTurn, WatchLog

DAY = "2026-12-01"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "tr.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def items(client, sid="s1"):
    return client.get(f"/api/schedules/{sid}", params={"date": DAY}).json()["items"]


def at_start(item) -> str:
    return item["start"]


def metrics(client, **params):
    r = client.get("/api/schedules/tracker/metrics", params={"from": DAY, "to": DAY, **params})
    assert r.status_code == 200, r.text
    return {m["key"]: m for m in r.json()["metrics"]}, r.json()


def send(client, item, action, watched=None, sid="s1", at=None):
    body = {"program_id": item["program_id"], "action": action, "at": at or at_start(item)}
    if watched is not None:
        body["watched_min"] = watched
    r = client.post(f"/api/schedules/{sid}/feedback", json=body)
    assert r.status_code == 200, r.text


def test_no_records_shows_not_enough(client):
    items(client)
    m, body = metrics(client)
    assert body["source"] == "live"
    for k in ("accept_rate", "self_search_share", "completion_rate", "like_rate"):
        assert m[k]["value"] is None
        assert m[k]["status"] == "기록 부족"


def nth(client, n):
    """반응할 때마다 그 뒤 칸이 다시 짜이므로 매번 새 하루표에서 n번째 칸 (시간 순서대로 반응)."""
    return items(client)[n]


def test_accept_rate_counts_accept_later_no_only(client):
    for n in range(3):
        send(client, nth(client, n), "accept")
    send(client, nth(client, 2), "like")  # 평가는 수락률 분모에 안 들어감
    send(client, nth(client, 3), "later")
    send(client, nth(client, 3), "no")  # '다음에' 칸은 빠지고 다음 칸이 3번째가 됨
    m, _ = metrics(client, senior_id="s1")
    a = m["accept_rate"]
    assert (a["num"], a["den"]) == (3, 5)
    assert a["value"] == pytest.approx(0.6)
    assert a["status"] in ("목표 달성", "목표 미달")


def test_completion_uses_slot_length(client):
    its = items(client)[:MIN_N]
    late = its[-1]["start"]  # 5칸 모두 이 시각 전에 시작 → 반응해도 다시 짜이지 않음
    for n, i in enumerate(its):
        length = (datetime.fromisoformat(i["end"]) - datetime.fromisoformat(i["start"])).total_seconds() / 60
        send(client, i, "accept", watched=length if n < 4 else length * 0.5, at=late)  # 4칸 끝까지, 1칸 절반
    m, _ = metrics(client, senior_id="s1")
    c = m["completion_rate"]
    assert (c["num"], c["den"]) == (4, 5)


def test_self_search_share_and_voice_count(client, db):
    items(client)
    s = next(open_session(db))
    t = datetime(2026, 12, 1, 9, 0)
    s.add(
        WatchLog(
            senior_id="s1",
            channel_id="KBS1",
            series_key="x",
            genre="뉴스",
            started_at=t,
            watched_min=30,
            how_started="chosen",
        )
    )
    s.add(
        WatchLog(
            senior_id="s1",
            channel_id="KBS1",
            series_key="y",
            genre="뉴스",
            started_at=t,
            watched_min=90,
            how_started="plan",
        )
    )
    s.add(ConversationTurn(senior_id="s1", role="user", text="가요무대 틀어 줘", kind="change_channel", at=t))
    s.add(ConversationTurn(senior_id="s1", role="user", text="오늘 날씨", kind="chat", at=t))
    s.commit()
    m, body = metrics(client, senior_id="s1")
    ss = m["self_search_share"]
    assert (ss["num"], ss["den"]) == (30, 120)
    assert ss["better"] == "low"
    assert body["voice_controls"] == 1


def test_bad_range_and_unknown_senior(client):
    assert (
        client.get("/api/schedules/tracker/metrics", params={"from": "2026-12-05", "to": DAY}).status_code
        == 422
    )
    assert client.get("/api/schedules/tracker/metrics", params={"senior_id": "zz"}).status_code == 404


def test_demo_is_labeled_and_separate(client, db):
    r = client.get("/api/schedules/tracker/metrics", params={"demo": "true"}).json()
    assert r["source"] == "demo"
    assert "실제 고객 결과 아님" in r["source_label"]
    assert len(r["daily"]) == 7
    assert all(m["value"] is not None for m in r["metrics"])
    # 시연 데이터는 개발 DB 에 안 들어감
    m, _ = metrics(client)
    assert m["accept_rate"]["den"] == 0


def test_demo_deterministic():
    with demo_session() as a, demo_session() as b:
        ra = compute_tracker(a, None, *_demo_range())
        rb = compute_tracker(b, None, *_demo_range())
    assert ra["metrics"] == rb["metrics"]


def _demo_range():
    from app.engine.tracker import DEMO_FROM, DEMO_TO

    return DEMO_FROM, DEMO_TO


def test_dashboard_html(client):
    r = client.get("/api/schedules/tracker/dashboard", params={"demo": "true"})
    assert r.status_code == 200
    assert "Performance Tracker" in r.text
    assert "__TRACKER_DATA__" not in r.text
