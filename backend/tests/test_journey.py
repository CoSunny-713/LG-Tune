"""써 볼수록 바뀌는 하루표 (engine/journey.py, api/journey.py).

가상 어르신 한 명이 며칠 살면서 반응하면, 실제 엔진이 다음 날 하루표를 다시 짠다. 미리 써 둔 결과가 아님을 확인:
- 같은 입력 → 같은 결과 / 숨긴 취향을 바꾸면 결과도 바뀜
- 1일차는 자녀가 고른 관심사뿐 → 날이 갈수록 숨긴 진짜 취향 쪽으로
- 바뀐 칸마다 이유가 있고, 반응은 화면이 쓰는 것과 같은 기록(watch_logs)으로 남음. 하트 = 기존 좋아요 평가
- 날마다 하루표가 필수 규칙을 지킴
"""

from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.engine import journey, service
from app.engine.compare import MUST
from app.engine.journey import PERSONA, run_journey
from app.main import app
from app.models.db import WatchLog


@pytest.fixture(scope="module")
def result():
    return run_journey()


def test_same_input_same_result(result):
    assert run_journey() == result


def test_first_day_knows_only_childs_interests(result):
    first = result["days"][0]
    assert first["day_no"] == 1 and first["changes"] is None
    assert first["profile"]["n_logs"] == 0 and first["profile"]["history_share"] == 0
    picks = [s for s in first["schedule"] if s["kind"] == "pick"]
    assert picks and {s["genre"] for s in picks} <= set(PERSONA.interests)
    # 첫날부터 하루를 꽉 채움 (D87): 관심사 밖 칸은 여러 장르를 고루 → 진짜 취향이 우연히 조금 섞이지만 아직 낮음
    assert first["taste_match"] < 0.25
    span = lambda s: (
        (int(s["end"][:2]) * 60 + int(s["end"][3:])) - (int(s["start"][:2]) * 60 + int(s["start"][3:]))
    )
    assert sum(span(s) for s in first["schedule"]) >= 0.9 * first["profile"]["daily_budget_min"] >= 0.9 * 900
    shown = sum(span(s) for s in first["schedule"] if s["genre"] in PERSONA.interests)
    assert shown >= 0.25 * sum(span(s) for s in first["schedule"])  # 고른 관심사가 첫날 눈에 띔


def test_schedule_moves_toward_hidden_taste(result):
    first, *_, last = result["days"]
    # 하루 전체(15시간 반)가 분모라 비율은 전보다 천천히 오름. 진짜 취향 '시간'은 2.5배 이상 (첫날 약 150분 → 7일째 약 400분)
    assert last["taste_match"] >= first["taste_match"] + 0.25
    assert last["taste_match"] >= 2.5 * first["taste_match"]
    assert last["profile"]["history_share"] > 0.5  # 기록 비중이 관심사보다 커짐
    news = lambda d: [s for s in d["schedule"] if s["genre"] in PERSONA.dislikes]
    assert news(first) and not news(last)
    by_day = [t["taste_match"] for t in result["timeline"]]
    assert by_day[-1] == max(by_day)


def test_every_change_has_a_reason(result):
    for prev, cur in zip(result["days"], result["days"][1:], strict=False):
        ch = cur["changes"]
        assert ch["since_day"] == prev["day_no"]
        assert ch["added"] or ch["removed"]
        for x in (*ch["added"], *ch["removed"]):
            assert x["because"] and all(x["because"])
        assert all(a["engine_reason"] for a in ch["added"])
        titles = {s["title"] for s in cur["schedule"]}
        assert {a["title"] for a in ch["added"]} | set(ch["kept"]) == titles
        assert {s["title"] for s in cur["schedule"] if s["is_new"]} == {a["title"] for a in ch["added"]}


def test_later_replans_the_rest_of_the_same_day(result):
    """'다음에' 직후 엔진이 남은 구간을 다시 짠 기록(plan_versions)이 그대로 나옴."""
    first = result["days"][0]
    assert any(e["action"] == "later" for e in first["reactions"])
    assert any(r["trigger"] == "평가: later" and r["changes"] for r in first["same_day_replans"])


def test_different_hidden_taste_gives_different_schedule(result):
    """결과를 써 둔 게 아니라 반응으로 계산함: 숨긴 취향만 바꾸면 마지막 날 하루표가 그쪽으로 감."""
    other = replace(
        PERSONA,
        likes=frozenset({"건강", "요리"}),
        dislikes=frozenset({"드라마"}),
        habit_series=("ebs-doctor",),
    )
    out = run_journey(persona=other)
    last = out["days"][-1]
    assert [s["title"] for s in last["schedule"]] != [s["title"] for s in result["days"][-1]["schedule"]]
    assert last["taste_match"] > out["days"][0]["taste_match"]
    assert {s["genre"] for s in last["schedule"]} & other.likes


def test_reactions_are_ordinary_watch_logs_and_heart_is_like():
    with journey.journey_session(3) as s:
        rejected: set[str] = set()
        for n in range(2):
            journey.live_day(s, PERSONA, journey.FIRST_DAY + timedelta(days=n), rejected)
        logs = list(s.scalars(select(WatchLog).where(WatchLog.senior_id == PERSONA.id)))
        assert {lg.how_started for lg in logs} == {"plan", "chosen"}
        hearts = [lg for lg in logs if lg.feedback == "like"]
        assert hearts and all(lg.how_started == "plan" and lg.genre in PERSONA.likes for lg in hearts)
        assert not [lg for lg in logs if lg.genre in PERSONA.dislikes and lg.watched_min > 0]


def test_every_day_passes_must_rules():
    with journey.journey_session(7) as s:
        rejected: set[str] = set()
        for n in range(7):
            day = journey.FIRST_DAY + timedelta(days=n)
            _, report = service.plan_day(s, PERSONA.id, day)
            failed = {c: report.must[c].detail for c in MUST if report.must[c].ok is False}
            assert not failed, f"{n + 1}일차: {failed}"
            journey.live_day(s, PERSONA, day, rejected)


def test_days_out_of_range():
    with pytest.raises(ValueError):
        run_journey(days=journey.MAX_DAYS + 1)


# ───────── API ─────────


def test_api_default(result):
    r = TestClient(app).get("/api/schedules/journey/demo")
    assert r.status_code == 200
    body = r.json()
    assert body == result
    assert body["source"] == "demo" and body["shown"] == [1, 3, 7]
    assert "관리자" in body["audience"] and "action=like" in body["heart"]


def test_api_show_and_days():
    body = TestClient(app).get("/api/schedules/journey/demo", params={"days": 5, "show": "2,5"}).json()
    assert body["shown"] == [1, 2, 5] and len(body["timeline"]) == 5
    assert TestClient(app).get("/api/schedules/journey/demo", params={"days": 4}).json()["shown"] == [1, 3, 4]


@pytest.mark.parametrize("params", [{"days": 99}, {"days": 1}, {"show": "0"}, {"show": "9"}, {"show": "a,b"}])
def test_api_bad_input(params):
    assert TestClient(app).get("/api/schedules/journey/demo", params=params).status_code == 422
