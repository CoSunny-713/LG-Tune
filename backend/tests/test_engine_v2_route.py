"""D107: 기본 엔진 v2 로 켰을 때 처음 짜기·다시 짜기·저장이 모두 한 길(service)로 가는지.

- 처음 짜기와 '다음에'·'됐다' 뒤 다시 짜기가 모두 v2 로 짬 (예전엔 다시 짤 때만 v1 이 섞였음)
- 저장은 v1 저장 함수 그대로: 칸 시각이 남아 지금 칸 고정·변경 기록이 그대로 돎
- v2 가 아직 안 지키는 어르신 규칙(고정 비움 시간·LG 빼기)은 우리가 한 번 더 거름
"""

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.contracts.rest import FeedbackRequest
from app.engine import zone_core
from app.engine.service import load_inputs, make_schedule, record_feedback
from app.main import app
from app.models.db import PlanItem, Senior, UserRule
from app.settings import settings

DAY = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _v2(monkeypatch):
    monkeypatch.setattr(settings, "engine_version", "v2")


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "v2route.db"
    s = next(open_session(path))  # 빈 DB 면 샘플이 들어감
    s.close()
    return path


@pytest.fixture
def session(db):
    s = next(open_session(db))
    yield s
    s.close()


def ids(items):
    return [i.program_id for i in items]


def test_default_engine_is_v2_and_inputs_carry_v2(session):
    assert zone_core.engine() == "v2"
    assert load_inputs(session, "s1", DAY).v2 is not None


def test_first_plan_is_v2_and_saved_with_times(session):
    from app.engine_v2.planner import build_plan as v2_build
    from app.engine_v2.service import load_inputs as v2_load

    got = make_schedule(session, "s1", DAY).items
    x = v2_load(session, "s1", DAY)
    raw = {e.program_id for e in v2_build(x.programs, x.lg, x.senior, x.profile, x.rules, DAY, x.extra)}
    assert got and set(ids(got)) <= raw  # v2 가 고른 칸만 (우리 규칙 거르기로 빠질 수는 있음)
    saved = session.query(PlanItem).filter_by(senior_id="s1", date=DAY.isoformat()).all()
    assert saved and all(p.start is not None and p.end is not None for p in saved)


@pytest.mark.parametrize("action", ["later", "accept"])
def test_replan_after_feedback_uses_v2_and_keeps_past_slots(session, action):
    before = make_schedule(session, "s1", DAY).items
    at = datetime(2026, 12, 1, 12, 0)
    target = next(i for i in before if i.start >= at and i.kind == "pick")
    after = record_feedback(
        session, "s1", FeedbackRequest(program_id=target.program_id, action=action, at=at)
    ).items
    keep = [(i.program_id, i.start) for i in before if i.start <= at]
    assert [(i.program_id, i.start) for i in after if i.start <= at] == keep  # 지금 칸 고정 (D60)
    if action == "later":  # 다음에 = 오늘만 빼기
        assert target.program_id not in ids(after)
    # 고정 뒤 칸은 v2 하루 전체에서 꺼낸 것 → v2 가 오늘 고를 수 있는 방송만
    from app.engine_v2.planner import build_plan as v2_build
    from app.engine_v2.service import load_inputs as v2_load

    x = v2_load(session, "s1", DAY)
    raw = {e.program_id for e in v2_build(x.programs, x.lg, x.senior, x.profile, x.rules, DAY, x.extra)}
    assert {i.program_id for i in after if i.start > at} <= raw


def test_get_twice_does_not_reshuffle(db):
    def s():
        yield from open_session(db)

    app.dependency_overrides[get_session] = s
    try:
        c = TestClient(app)
        a = c.get("/api/schedules/s1", params={"date": DAY.isoformat()}).json()
        b = c.get("/api/schedules/s1", params={"date": DAY.isoformat()}).json()
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert a["items"] and a["items"] == b["items"]


def test_fixed_break_is_kept_free(session):
    senior = session.get(Senior, "s1")
    senior.fixed_breaks = ["12:00-13:00"]
    session.commit()
    items = make_schedule(session, "s1", DAY).items
    assert not [i for i in items if datetime(2026, 12, 1, 12) <= i.start < datetime(2026, 12, 1, 13)]


def test_excluded_lg_content_stays_out(session):
    sid = next(
        s for s in ("s1", "s2", "s3") if any(i.kind == "lg" for i in make_schedule(session, s, DAY).items)
    )
    lg = next(i for i in make_schedule(session, sid, DAY).items if i.kind == "lg")
    session.add(UserRule(senior_id=sid, kind="exclude", target_type="series", target=lg.program_id))
    session.commit()
    assert lg.program_id not in ids(make_schedule(session, sid, DAY).items)
