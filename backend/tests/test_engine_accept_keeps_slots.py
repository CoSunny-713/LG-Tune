"""수락 뒤 칸이 사라지던 버그 (D80).

증상: s1 12/1 11:00 칸을 수락하면 뒤 칸 11:40·12:30·13:00 이 하루표에서 사라짐.
원인: 지금 칸 고정(D60) 뒤 다시 짤 때 빈 시간 채우기가 고정 시각에 걸친 구간(첫 시청 시각~첫 방송)을
'그만 볼래'처럼 통째로 건너뜀 + 고정 전 칸이 빠진 채 다시 짜서 하루표 모양이 달라짐.
고침: 걸친 구간은 고정 끝부터 채움. 그리고 하루 전체를 지금 입력으로 짠 결과의 고정 전 칸이 고정 칸과 같으면
그 하루표의 뒤를 그대로 씀 (수락·좋아요·싫어요·'됐다'는 그날 입력을 안 바꾸므로 뒤 칸이 그대로여야 함).
판정은 처음 하루표와 반응 뒤 하루표를 직접 비교 (엔진 계산 재사용 X).
"""

from datetime import date, datetime

import pytest

from app.api.schedules import open_session
from app.contracts.rest import FeedbackRequest
from app.engine.gaps import fill_gaps
from app.engine.planner import build_plan
from app.engine.preference import build_profile
from app.engine.rules import RuleSet
from app.engine.service import DayInputs, make_schedule, record_feedback, replan_locked, schedule_for_day
from app.models.db import Program
from tests.test_engine_feedback import log, senior
from tests.test_engine_random import DAY as RANDOM_DAY
from tests.test_engine_random import NUMBERED, make_rules, on_random_days

DAY = date(2026, 12, 1)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "accept.db"
    gen = open_session(path)  # 빈 DB 면 샘플이 자동으로 들어감
    s = next(gen)
    s.close()
    return path


def session_of(path):
    return next(open_session(path))


def shape(items):
    return [(i.program_id, i.kind, i.start, i.end) for i in items]


def at(hh, mm=0):
    return datetime(2026, 12, 1, hh, mm)


def test_s1_accept_at_11_keeps_later_slots(db, monkeypatch):
    """보고된 증상 그대로: 11:00 칸 수락 뒤에도 11:40·12:30·13:00 칸이 남아 있음."""
    from app.engine import config

    monkeypatch.setattr(
        config, "CHANNEL_WEIGHT", 0.0
    )  # 보고 당시 하루표(칸 시각)를 그대로 재현하려고 채널 항목(D96)은 끔
    s = session_of(db)
    before = make_schedule(s, "s1", DAY).items
    first = next(i for i in before if i.start == at(11))
    after = record_feedback(s, "s1", FeedbackRequest(program_id=first.program_id, action="accept", at=at(11)))
    starts = {i.start for i in after.items}
    assert {at(11, 40), at(12, 30), at(13)} <= starts
    assert shape(after.items) == shape(before)


@pytest.mark.parametrize("action", ["accept", "like", "dislike", "no"])
@pytest.mark.parametrize("senior", ["s1", "s2", "s3"])
def test_same_day_reaction_never_changes_the_rest(db, tmp_path, senior, action):
    """그날 입력을 안 바꾸는 반응은 어느 칸에서 하든 하루표 전체가 그대로."""
    s = session_of(db)
    before = make_schedule(s, senior, DAY).items
    s.close()
    for n, slot in enumerate(before):
        p = tmp_path / f"{senior}-{action}-{n}.db"
        p.write_bytes(db.read_bytes())
        s = session_of(p)
        make_schedule(s, senior, DAY)
        after = record_feedback(
            s, senior, FeedbackRequest(program_id=slot.program_id, action=action, at=slot.start)
        )
        assert shape(after.items) == shape(before), f"{senior} {slot.start:%H:%M} {action}"
        again = schedule_for_day(s, senior, DAY)  # 하루표 GET 도 그대로
        assert shape(again.items) == shape(before)
        s.close()


def test_later_does_not_lose_more_than_the_freed_slot(db, tmp_path):
    """'다음에'는 그 칸만 빠짐: 고정 끝 뒤 시간이 빠진 칸 길이보다 더 줄지 않음 (s1 하루 전체)."""
    s = session_of(db)
    before = make_schedule(s, "s1", DAY).items
    s.close()
    mins = lambda items, t: sum((i.end - i.start).total_seconds() / 60 for i in items if i.start >= t)
    for n in range(len(before) - 1):
        now, nxt = before[n], before[n + 1]
        p = tmp_path / f"later-{n}.db"
        p.write_bytes(db.read_bytes())
        s = session_of(p)
        make_schedule(s, "s1", DAY)
        after = record_feedback(
            s, "s1", FeedbackRequest(program_id=nxt.program_id, action="later", at=now.start)
        ).items
        s.close()
        freed = (nxt.end - nxt.start).total_seconds() / 60
        assert nxt.program_id not in {i.program_id for i in after}
        assert mins(after, now.end) >= mins(before, now.end) - freed, f"{now.start:%H:%M}"


def test_gap_across_lock_is_filled_from_lock_end():
    """고정 시각(11:40)에 걸친 빈 시간(첫 시청 11:00~)은 고정 끝부터 채움. 전에는 구간 전체를 건너뛰어 비었음.
    켜짐 '높음' 11~14시, 11·12·13시 KBS1 방송 → 11:00 방송은 고정 전 시작이라 빠지고 12:00·13:00 은 들어감."""
    logs = [log("x", d, minutes=240, hhmm="11:00") for d in range(1, 8)]
    profile = build_profile(logs, senior(), DAY)
    assert [profile.tier(h) for h in (11, 12, 13, 14)] == ["높음"] * 4
    usable = [prog("a", 11, 12), prog("b", 12, 13), prog("c", 13, 14)]
    rules = RuleSet([], DAY, "06:00", not_before=at(11, 40))
    out = fill_gaps([], usable, [], profile, rules, at(11), 0.0, [], at(15))
    assert [(e.program_id, e.start) for e in out.entries] == [("b", at(12)), ("c", at(13))]


def prog(pid, h1, h2):
    return Program(
        id=pid,
        channel_id="KBS1",
        title=pid,
        start=at(h1),
        end=at(h2),
        genre="교양",
        genres=["교양"],
        series_key=pid,
        cast=[],
        is_new=True,
        is_live=False,
    )


@on_random_days
def test_random_days_accept_keeps_tail(case):
    """무작위 하루 200개 × 모든 칸: 그 칸 시작에 수락(=입력 그대로)하면 고정 끝 뒤 칸이 처음 하루표와 같음."""
    rules, sen = case["rules"], case["senior"]
    profile = build_profile(case["logs"], sen, RANDOM_DAY, rules)
    rs = make_rules(rules, sen)
    plan = build_plan(case["programs"], case["lgs"], sen, profile, rs, RANDOM_DAY, set(NUMBERED))
    i = DayInputs(sen, case["programs"], case["lgs"], profile, rs, RANDOM_DAY, set(NUMBERED))
    for e in plan.entries:
        locked = [x for x in plan.entries if x.start <= e.start]
        lock_end = max([e.start, *(x.end for x in locked)])
        again = replan_locked(i, locked, lock_end)
        new = [(x.program_id, x.kind, x.start, x.end) for x in again.entries if x.start >= lock_end]
        old = [(x.program_id, x.kind, x.start, x.end) for x in plan.entries if x.start >= lock_end]
        assert new == old
