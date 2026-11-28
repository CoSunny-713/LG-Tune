"""E5: 기준표 S6 (켜짐 '높음'이 처음 시작되면 30분 안에 칸).

- '그만 볼래' 뒤에 첫 '높음'이 오면 S6 해당 없음 (결정 D52)
- '높음' 배경 채우기는 남은 하루 시간만큼 잘라서 넣음, 15분 미만 남으면 안 넣음 (결정 D53)
- '중간' 끝에서 자른 방송은 다음 '높음' 구간에서 같은 칸을 늘려 이어 붙임 (결정 D54)
판정 확인은 엔진 배치 함수를 쓰지 않고 칸 목록을 직접 본다.
"""

from datetime import date, datetime, timedelta

from app.engine.planner import build_plan
from app.engine.preference import Profile
from app.engine.quality import check_plan
from app.engine.rules import RuleSet
from app.models.db import Program, Senior, UserRule
from tests.test_engine_quality import persona_plan

DAY = date(2026, 12, 1)
OFF = {h: 0.0 for h in range(24)}


def at(hhmm: str, d: date = DAY) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day) + timedelta(hours=h, minutes=m)


def prog(pid, start, end, ch="KBS1", genre="교양", cast=("x",), d: date = DAY):
    s, e = at(start, d), at(end, d)
    if e <= s:
        e += timedelta(days=1)
    return Program(
        id=pid,
        channel_id=ch,
        title=pid,
        series_key=pid,
        genre=genre,
        genres=[genre],
        start=s,
        end=e,
        cast=list(cast),
        cast_roles={},
        episode=None,
        is_new=False,
        is_live=False,
    )


def senior(wake="06:00", sleep="22:00"):
    return Senior(
        id="t",
        name="테스트",
        age=75,
        wake_time=wake,
        sleep_time=sleep,
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": []},
        family_picks=[],
        fixed_breaks=[],
    )


def profile(on, usual=None, series=None, budget=600.0, focus=None, genre=None):
    return Profile(
        series=series or {},
        cast={},
        genre=genre or {},
        timeslot={},
        history_share=0.0,
        n_logs=0,
        daily_budget_min=budget,
        focus_budget_min=focus,
        on_ratio=on,
        usual_channel=usual or {},
        genre_seen_share={g: 1.0 for g in ("교양", "다큐", "건강", "요리", "드라마", "사극", "뉴스")},
    )


def rest_day(from_time: str) -> UserRule:
    return UserRule(
        senior_id="t",
        kind="rest_day",
        target_type="none",
        target="",
        date=DAY.isoformat(),
        from_time=from_time,
        active=True,
    )


def total_minutes(entries) -> float:
    return sum((e.end - e.start).total_seconds() / 60 for e in entries)


def covers(entries, moment: datetime, within_min: int = 30) -> bool:
    limit = moment + timedelta(minutes=within_min)
    return any(e.start <= limit and e.end > moment for e in entries)


def test_first_high_after_rest_day_is_not_applicable():
    """'그만 볼래' 11:30 → 첫 '높음' 13:00 은 엔진이 칸을 못 넣는 시각 → S6 해당 없음 (실패 아님)."""
    on = OFF | {10: 0.4, 13: 1.0, 14: 1.0}
    progs = [prog("a", "10:00", "11:00"), prog("b", "13:00", "14:00", ch="MBC")]
    _, report = check_plan(progs, [], senior(), profile(on), RuleSet([rest_day("11:30")], DAY), DAY)
    assert report.goals["S6"].ok is None, report.goals["S6"].detail
    assert "그만 볼래" in report.goals["S6"].detail


def test_high_background_fill_is_cut_to_the_day_time_left():
    """남은 하루 50분, 첫 '높음' 13:00 평소 채널에 120분 방송 → 13:00~13:50 칸 (하루 시간 상한 지킴)."""
    on = OFF | {13: 1.0, 14: 1.0}
    progs = [prog("long", "13:00", "15:00", ch="MBC")]
    prof = profile(on, usual={13: "MBC", 14: "MBC"}, budget=50)
    plan, report = check_plan(progs, [], senior(), prof, RuleSet([], DAY), DAY)
    assert [(e.program_id, e.start, e.end) for e in plan.entries] == [("long", at("13:00"), at("13:50"))]
    assert total_minutes(plan.entries) <= 50
    assert report.goals["S6"].ok is True, report.goals["S6"].detail


def test_fill_is_not_cut_when_less_than_15_minutes_left():
    on = OFF | {13: 1.0, 14: 1.0}
    progs = [prog("long", "13:00", "15:00", ch="MBC")]
    prof = profile(on, usual={13: "MBC", 14: "MBC"}, budget=10)
    plan = build_plan(progs, [], senior(), prof, RuleSet([], DAY), DAY)
    assert plan.entries == []


def test_show_cut_at_end_of_mid_hour_continues_into_high_hour_as_one_slot():
    """07:50~10:40 방송, 7시 '중간'·8시 '높음' → 07:50 부터 한 칸으로 이어짐 (같은 회차 1번, M4)."""
    on = OFF | {6: 0.4, 7: 0.4, 8: 1.0, 9: 1.0, 10: 1.0}
    progs = [
        prog("first", "06:30", "07:50", ch="KBS1"),
        prog("long", "07:50", "10:40", ch="KBS1"),
    ]
    # 집중 시청 상한 80분 → 'long' 은 방송 칸(pick)이 못 되고 빈 시간 채우기로만 들어옴
    prof = profile(
        on,
        usual={8: "KBS1", 9: "KBS1", 10: "KBS1"},
        series={"first": 1.0, "long": 1.0},
        genre={"교양": 1.0},
        focus=80,
    )
    plan, report = check_plan(progs, [], senior(), prof, RuleSet([], DAY), DAY)
    longs = [e for e in plan.entries if e.program_id == "long"]
    assert len(longs) == 1, [(e.program_id, e.start, e.end) for e in plan.entries]
    assert longs[0].start == at("07:50") and longs[0].end == at("10:40")
    assert report.goals["S6"].ok is True and report.must["M4"].ok


def test_first_high_after_midnight_with_sleep_at_1am():
    """취침 01:00(다음 날)인 분: 23시가 첫 '높음' → 평소 채널 방송으로 칸, 자정 넘어 이어져도 됨."""
    on = OFF | {23: 1.0, 0: 1.0}
    nxt = DAY + timedelta(days=1)
    progs = [prog("late", "23:00", "00:40", ch="SBS"), prog("after", "00:40", "01:30", ch="SBS", d=nxt)]
    prof = profile(on, usual={23: "SBS", 0: "SBS"})
    plan, report = check_plan(progs, [], senior(sleep="01:00"), prof, RuleSet([], DAY), DAY)
    assert covers(plan.entries, at("23:00")), [(e.program_id, e.start) for e in plan.entries]
    assert report.goals["S6"].ok is True, report.goals["S6"].detail
    assert all(e.start < at("01:00", nxt) for e in plan.entries)


def test_persona_one_genre_only_gets_a_slot_at_first_high():
    _, report = persona_plan("한 장르만")
    assert report.goals["S6"].ok is True, report.goals["S6"].detail
