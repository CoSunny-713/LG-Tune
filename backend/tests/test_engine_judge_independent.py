"""채점 분리 (독립 리뷰 M-d): 기준표 M2·M3·M5·M9 핵심 판정은 엔진 함수(RuleSet·plan.hours·profile.tier·
breaks·wake_and_sleep)를 다시 쓰지 않고 원자료(규칙 행·어르신 정보·켜짐 비율)로 직접 계산한다.

각 테스트는 엔진 함수를 일부러 '고장' 낸 뒤(monkeypatch), 고장 난 엔진이 만들 법한 하루표를 판정기에 넣는다.
판정기가 엔진 함수를 재사용하면 같이 속아서 통과시키고, 따로 계산하면 실패로 잡아낸다.
"""

from datetime import date, datetime, timedelta

import pytest

from app.engine.plan import NORMAL, PIN, Entry, Plan
from app.engine.preference import Profile
from app.engine.quality import evaluate
from app.engine.rules import RuleSet
from app.models.db import Program, Senior, UserRule

DAY = date(2026, 12, 1)


def at(hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(DAY.year, DAY.month, DAY.day) + timedelta(hours=h, minutes=m)


def prog(pid: str, start: str, end: str, genre: str = "교양") -> Program:
    return Program(
        id=pid,
        channel_id="KBS1",
        title=pid,
        series_key=pid,
        genre=genre,
        genres=[genre],
        start=at(start),
        end=at(end),
        cast=[],
        cast_roles={},
        episode=None,
        is_new=False,
        is_live=False,
    )


def senior(breaks=()) -> Senior:
    return Senior(
        id="t",
        name="테스트",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": []},
        family_picks=[],
        fixed_breaks=list(breaks),
    )


def rule(kind: str, target: str = "", target_type: str = "series", from_time=None) -> UserRule:
    return UserRule(
        senior_id="t",
        kind=kind,
        target_type=target_type,
        target=target,
        date=DAY.isoformat(),
        from_time=from_time,
        active=True,
    )


def profile(on_ratio=None) -> Profile:
    return Profile(
        series={"a": 1.0, "b": 1.0, "pinned": 1.0},
        cast={},
        genre={"교양": 1.0},
        timeslot={},
        history_share=0.0,
        n_logs=0,
        daily_budget_min=600.0,
        on_ratio=dict(on_ratio if on_ratio is not None else {h: 0.5 for h in range(24)}),
    )


def entry(p: Program, basis: str = "series", role: str = NORMAL) -> Entry:
    return Entry(
        program_id=p.id,
        channel_id=p.channel_id,
        title=p.title,
        start=p.start,
        end=p.end,
        score=0.7,
        kind="pick",
        source=p,
        role=role,
        reason="좋아하시는 프로그램이에요",
        basis=basis,
    )


def plan_of(*entries: Entry, hours=None) -> Plan:
    return Plan(
        entries=list(entries),
        floor=0.3,
        budget_min=600.0,
        hours=set(range(24)) if hours is None else hours,
        knows_taste=True,
        day=DAY,
    )


@pytest.fixture
def broken_rules(monkeypatch):
    """엔진 규칙 함수를 전부 '아무것도 안 막음'으로 고장 냄."""
    monkeypatch.setattr(RuleSet, "blocks", lambda self, s, g: False)
    monkeypatch.setattr(RuleSet, "is_pinned", lambda self, s: False)
    monkeypatch.setattr(RuleSet, "allows_start", lambda self, t: True)


def judge(plan, programs, rules, prof=None, sen=None):
    return evaluate(
        plan,
        programs=programs,
        senior=sen or senior(),
        profile=prof or profile(),
        rules=RuleSet(rules, DAY, "06:00"),
    )


def test_m2_catches_excluded_show_even_if_engine_rules_are_broken(broken_rules):
    a = prog("a", "10:00", "11:00")
    r = judge(plan_of(entry(a)), [a], [rule("exclude", "a")])
    assert not r.must["M2"].ok


def test_m2_catches_excluded_genre_even_if_engine_rules_are_broken(broken_rules):
    a = prog("a", "10:00", "11:00", genre="뉴스")
    r = judge(plan_of(entry(a)), [a], [rule("skip_today", "뉴스", target_type="genre")])
    assert not r.must["M2"].ok


def test_m2_catches_missing_pin_even_if_engine_rules_are_broken(broken_rules):
    a, pinned = prog("a", "10:00", "11:00"), prog("pinned", "12:00", "13:00")
    r = judge(plan_of(entry(a)), [a, pinned], [rule("pin", "pinned")])
    assert not r.must["M2"].ok


def test_m2_catches_start_after_rest_even_if_engine_rules_are_broken(broken_rules):
    a = prog("a", "20:00", "21:00")
    r = judge(plan_of(entry(a)), [a], [rule("rest_day", from_time="19:00")])
    assert not r.must["M2"].ok


def test_m3_uses_on_ratio_not_plan_hours():
    """엔진이 시청 시간대를 잘못 넓혀도(plan.hours = 0~23시) 켜짐 '낮음'(0.1) 시각 시작은 실패."""
    a = prog("a", "14:00", "15:00")
    prof = profile({h: (0.1 if h == 14 else 0.5) for h in range(24)})
    r = judge(plan_of(entry(a), hours=set(range(24))), [a], [], prof=prof)
    assert not r.must["M3"].ok


def test_m3_catches_break_even_if_engine_breaks_are_broken(monkeypatch):
    for mod in ("app.engine.breaks", "app.engine.quality"):
        monkeypatch.setattr(f"{mod}.in_break", lambda dt, breaks: False, raising=False)
        monkeypatch.setattr(f"{mod}.parse_breaks", lambda s: [], raising=False)
    a = prog("a", "12:10", "13:00")
    r = judge(plan_of(entry(a)), [a], [], sen=senior(breaks=["12:00-12:30"]))
    assert not r.must["M3"].ok


def test_m3_catches_after_sleep_even_if_engine_wake_sleep_is_broken(monkeypatch):
    late = lambda s, d: (at("06:00"), at("23:59"))
    for mod in ("app.engine.planner", "app.engine.quality"):
        monkeypatch.setattr(f"{mod}.wake_and_sleep", late, raising=False)
    a = prog("a", "22:30", "23:30")
    r = judge(plan_of(entry(a)), [a], [])
    assert not r.must["M3"].ok


def test_m5_pin_reason_needs_a_pin_row(monkeypatch):
    monkeypatch.setattr(RuleSet, "is_pinned", lambda self, s: True)
    a = prog("a", "10:00", "11:00")
    r = judge(plan_of(entry(a, basis="pin", role=PIN)), [a], [])
    assert not r.must["M5"].ok


def test_m5_background_reason_needs_high_on_ratio(monkeypatch):
    monkeypatch.setattr(Profile, "tier", lambda self, h: "높음")
    a = prog("a", "10:00", "11:00")
    e = entry(a, basis="background")
    e.kind = "fill"
    r = judge(plan_of(e), [a], [])  # 켜짐 0.5 = '중간'
    assert not r.must["M5"].ok


def test_independent_judge_still_passes_a_correct_plan():
    a, pinned = prog("a", "10:00", "11:00"), prog("pinned", "12:00", "13:00")
    r = judge(
        plan_of(entry(a), entry(pinned, basis="pin", role=PIN)),
        [a, pinned],
        [rule("pin", "pinned"), rule("rest_day", from_time="19:00")],
        sen=senior(breaks=["12:30-13:00"]),
    )
    assert all(r.must[k].ok for k in ("M1", "M2", "M3", "M4", "M5")), {k: c.detail for k, c in r.must.items()}
