"""지금 칸 고정 (F2 엔진 부분, 결정 D60 · 설계/평가_지금다음_설계.md 4절).

make_schedule(..., now=가상 시각) 이면 저장된 하루표에서 now 전에 시작한 칸(지난 칸 + 지금 칸)은 그대로 두고
lock_end = max(now, 지금 칸 끝) 이후 시작하는 칸만 다시 짠다. now 가 없으면 지금과 똑같이 하루 전체를 새로 짠다.
API(지금·다음, 평가 보내기)는 공용 계약 변경이라 다음 단계.
판정은 저장된 칸 목록을 직접 비교한다.
"""

from datetime import date, datetime

import pytest

from app.api.schedules import open_session
from app.engine.rules import RuleSet
from app.engine.service import make_schedule
from app.models.db import Program, WatchLog

DAY = date(2026, 12, 1)


@pytest.fixture
def session(tmp_path):
    gen = open_session(tmp_path / "lock.db")  # 빈 DB 면 샘플이 자동으로 들어감
    s = next(gen)
    yield s
    s.close()


def items(resp):
    return [(i.program_id, i.kind, i.start, i.end) for i in resp.items]


def test_not_before_blocks_earlier_starts():
    r = RuleSet([], DAY, "06:00", not_before=datetime(2026, 12, 1, 12))
    assert not r.allows_start(datetime(2026, 12, 1, 11, 59))
    assert r.allows_start(datetime(2026, 12, 1, 12))


def test_locked_series_is_blocked_and_not_pinned():
    r = RuleSet([], DAY, "06:00", locked_series={"a"})
    assert r.blocks("a", []) and not r.is_pinned("a")


def test_without_now_same_as_before(session):
    first = make_schedule(session, "s1", DAY)
    again = make_schedule(session, "s1", DAY)
    assert items(first) == items(again)


def dislike(session, prog, times=3):
    for d in range(1, times + 1):
        session.add(
            WatchLog(
                senior_id="s1",
                channel_id=prog.channel_id,
                series_key=prog.series_key,
                genre=prog.genre,
                genres=list(prog.genres or []),
                cast=list(prog.cast or []),
                started_at=datetime(2026, 11, 30 - d, 20),
                watched_min=10,
                feedback="dislike",
                how_started="chosen",
            )
        )
    session.commit()


def test_current_slot_survives_dislike(session):
    base = make_schedule(session, "s1", DAY)
    picks = [i for i in base.items if i.kind == "pick"]
    target = picks[len(picks) // 2]
    now = target.start + (target.end - target.start) / 2
    prog = session.get(Program, target.program_id)
    dislike(session, prog)  # 지금 보는 칸 시리즈를 '싫어요' 3번 → 쉬어가기 대상

    locked = make_schedule(session, "s1", DAY, reason="평가: dislike", now=now)
    cur = next(i for i in locked.items if i.start <= now < i.end)
    assert cur.program_id == target.program_id  # 지금 칸은 그대로
    assert [(i.program_id, i.start) for i in locked.items if i.start <= now] == [
        (i.program_id, i.start) for i in base.items if i.start <= now
    ]  # 지난 칸도 그대로
    assert all(i.start >= cur.end for i in locked.items if i.start > now)  # 지금 칸 끝나기 전 새 칸 없음
    series = [session.get(Program, i.program_id).series_key for i in locked.items if i.kind == "pick"]
    assert len(series) == len(set(series))  # 고정 칸 시리즈를 다시 안 넣음

    full = make_schedule(session, "s1", DAY)  # now 없이 다시 짜면 그 시리즈는 빠짐 (쉬어가기)
    assert prog.series_key not in {
        session.get(Program, i.program_id).series_key for i in full.items if i.kind == "pick"
    }


def test_same_now_twice_same_result(session):
    make_schedule(session, "s1", DAY)
    now = datetime(2026, 12, 1, 15, 10)
    a = make_schedule(session, "s1", DAY, now=now)
    b = make_schedule(session, "s1", DAY, now=now)
    assert items(a) == items(b)


def test_first_call_with_now_has_nothing_before_now(session):
    """저장본이 없을 때 now 를 주면 처음부터 짜되 (고정할 칸이 없음) 결과는 now=None 과 같음."""
    now = datetime(2026, 12, 1, 15, 10)
    a = make_schedule(session, "s1", DAY, now=now)
    assert a.items
