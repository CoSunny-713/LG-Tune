"""레드팀 H4·M2 (D64): LG 콘텐츠도 id 로 '안 볼래'·'오늘만 빼기'가 먹고, 채점 M2 가 LG 위반을 잡는지.
그리고 평가 뒤 다시 짠 하루표(지금 칸 고정 경로)도 M1·M2·M3·M4·M8 채점.

판정: 채점(quality.evaluate)과 칸 목록 직접 비교. 엔진 배치 함수는 하루표를 만드는 데만 씀.
"""

import random
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.api.schedules import open_session
from app.contracts.rest import FeedbackRequest
from app.engine.quality import evaluate
from app.engine.service import FeedbackRejected, load_inputs, make_schedule, record_feedback, replan_after
from app.models.db import UserRule, WatchLog

DAY = date(2026, 12, 1)


@pytest.fixture
def session(tmp_path):
    gen = open_session(tmp_path / "lg.db")
    s = next(gen)
    yield s
    s.close()


def lg_slot(session, sid):
    return next(i for i in make_schedule(session, sid, DAY).items if i.kind == "lg")


@pytest.mark.parametrize("kind", ["exclude", "skip_today"])
def test_lg_rule_by_id_removes_it(session, kind):
    sid = next(
        s for s in ("s1", "s2", "s3") if any(i.kind == "lg" for i in make_schedule(session, s, DAY).items)
    )
    lg = lg_slot(session, sid)
    session.add(
        UserRule(
            senior_id=sid,
            kind=kind,
            target_type="series",
            target=lg.program_id,
            date=DAY.isoformat() if kind == "skip_today" else None,
        )
    )
    session.commit()
    again = make_schedule(session, sid, DAY)
    assert lg.program_id not in {i.program_id for i in again.items}


def test_m2_catches_lg_violation(session):
    """일부러 깨뜨린 하루표: 막은 LG 를 칸에 그대로 둠 → M2 실패."""
    sid = next(
        s for s in ("s1", "s2", "s3") if any(i.kind == "lg" for i in make_schedule(session, s, DAY).items)
    )
    i = load_inputs(session, sid, DAY)
    plan = replan_after(session, i, datetime.combine(DAY, datetime.min.time()))
    lg = next(e for e in plan.entries if e.kind == "lg")
    session.add(UserRule(senior_id=sid, kind="exclude", target_type="series", target=lg.program_id))
    session.commit()
    i2 = load_inputs(session, sid, DAY)
    report = evaluate(plan, programs=i2.programs, senior=i2.senior, profile=i2.profile, rules=i2.rules)
    assert not report.must["M2"].ok


def grade_after(plan, i, at):
    """'안 볼래'·'그만 볼래'·M3 는 다시 짠 칸(at 뒤 시작)만 (고정 칸은 평가 전 결정), '챙겨 줘'·M1·M4·M8 은 전체."""
    fresh = replace(plan, entries=[e for e in plan.entries if e.start > at])
    rep_new = evaluate(
        fresh,
        programs=i.programs,
        senior=i.senior,
        profile=i.profile,
        rules=i.rules,
        numbered_channels=i.numbered_channels,
    )
    rep_all = evaluate(
        plan,
        programs=i.programs,
        senior=i.senior,
        profile=i.profile,
        rules=i.rules,
        numbered_channels=i.numbered_channels,
    )
    pin_missing = lambda r: not r.must["M2"].ok and r.must["M2"].detail.startswith("'챙겨 줘'")
    bad = ["M2"] if (not rep_new.must["M2"].ok and not pin_missing(rep_new)) or pin_missing(rep_all) else []
    bad += [k for k in ("M3",) if not rep_new.must[k].ok]
    bad += [k for k in ("M1", "M4", "M8") if not rep_all.must[k].ok]
    return bad, rep_new, rep_all


def test_replanned_after_feedback_is_graded(tmp_path):
    """무작위 평가 72번(어르신 3명 × 4회 × 6단계): 다시 짠 하루표 M1·M2·M3·M4·M8 위반 0."""
    rnd = random.Random(1)
    bad = []
    for trial in range(12):
        s = next(open_session(tmp_path / f"r{trial}.db"))
        sid = ("s1", "s2", "s3")[trial % 3]
        items = make_schedule(s, sid, DAY).items
        for _ in range(6):
            if not items:
                break
            x = rnd.choice(items)
            at = x.start + timedelta(minutes=rnd.randint(-30, 30))
            act = rnd.choice(["accept", "later", "no", "like", "dislike"])
            n = s.scalar(select(func.count()).select_from(WatchLog))
            try:
                items = record_feedback(
                    s, sid, FeedbackRequest(program_id=x.program_id, action=act, at=at)
                ).items
            except FeedbackRejected:
                continue
            if s.scalar(select(func.count()).select_from(WatchLog)) == n:
                continue  # 같은 칸·행동 연타 → 다시 안 짬 (저장본 그대로)
            i = load_inputs(s, sid, DAY)
            # '다음에'는 빠진 칸 자리 대신 채우기(D66)까지 record_feedback 과 똑같이 (D80: 뒤 칸을 하루 전체 기준으로 맞춤)
            freed = (x.start, x.end) if act == "later" and x.start > at else None
            plan = replan_after(s, i, at, freed)
            assert [e.program_id for e in plan.entries] == [
                it.program_id for it in items
            ]  # 저장본과 같은 하루표
            found, rep_new, _ = grade_after(plan, i, at)
            if found:
                bad.append((sid, act, at, found, {k: rep_new.must[k].detail for k in ("M2", "M3")}))
        s.close()
    assert not bad, bad[:3]
