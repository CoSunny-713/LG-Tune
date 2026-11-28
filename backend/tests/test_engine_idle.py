"""E6b 빈칸 이유 (결정 D61, 관리자 확인 화면용): 켜짐 '높음·중간' 시각에 20분 이상 비는 곳은 Plan.idle 에
(시작, 끝, 이유)로 남긴다. 화면(자녀·부모님)엔 안 띄움 — 확인 화면(/view)만.

이유 종류: 고정 비움 시간 / '중간'은 앞 방송에 이어 20분까지만 / 하루 시간 상한 다 씀 /
이어 볼 방송·맞는 LG 없음 / LG 조건(비율·칸 수)
판정은 칸·쉬는 시간·idle 을 직접 합쳐 본다 (엔진 채우기 함수 재사용 X).
"""

from datetime import date, datetime, timedelta

from app.engine import config
from app.engine.planner import build_plan, wake_and_sleep
from app.engine.preference import Profile, build_profile
from app.engine.rules import RuleSet
from app.models.db import Program, Senior
from tests import test_engine_quality as Q
from tests import test_engine_random as R

DAY = date(2026, 12, 1)
GAP = timedelta(minutes=config.SHORT_GAP_MIN)


def at(hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(DAY.year, DAY.month, DAY.day) + timedelta(hours=h, minutes=m)


def uncovered(plan, profile, senior, rules) -> list[tuple[datetime, datetime]]:
    """켜짐 '높음·중간'(on_ratio ≥ ON_MID, 패턴 모르면 전부) 시각 중 칸·쉬는 시간·idle 어디에도 안 덮인 20분 이상 구간.
    '오늘은 그만 볼래' 뒤와 첫 시청 시각 전은 뺌."""
    wake, sleep = wake_and_sleep(senior, DAY)
    covered = [(e.start, e.end) for e in plan.entries] + list(plan.rests) + [(a, b) for a, b, _ in plan.idle]
    on = profile.on_ratio
    viewing = lambda t: not on or on.get(t.hour, 0.0) >= config.ON_MID
    out, run = [], None
    t = wake
    while t < sleep:
        free = viewing(t) and rules.allows_start(t) and not any(a <= t < b for a, b in covered)
        if free and run is None:
            run = t
        if not free and run is not None:
            out.append((run, t))
            run = None
        t += timedelta(minutes=5)
    if run is not None:
        out.append((run, sleep))
    first = next((e.start for e in sorted(plan.entries, key=lambda e: e.start)), None)
    return [(a, b) for a, b in out if b - a >= GAP and (first is None or a >= first or b > first)]


def senior(breaks=()):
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


def prog(pid, start, end, ch="KBS1", genre="교양"):
    return Program(
        id=pid,
        channel_id=ch,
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


def profile(on, budget=600.0, series=None):
    return Profile(
        series=series or {"a": 1.0, "b": 1.0},
        cast={},
        genre={"교양": 1.0},
        timeslot={},
        history_share=0.0,
        n_logs=0,
        daily_budget_min=budget,
        on_ratio=on,
        genre_seen_share={g: 1.0 for g in config.NEAR_GENRES},
    )


def reasons(plan):
    return [(a.strftime("%H:%M"), b.strftime("%H:%M"), why) for a, b, why in plan.idle]


def test_mid_tier_gap_has_reason():
    """10~13시 '중간', 10시·13시 방송 사이 2시간 → 20분까지만 채우고 나머지는 '중간 20분' 이유."""
    on = {h: (0.4 if 10 <= h < 14 else 0.0) for h in range(24)}
    progs = [prog("a", "10:00", "11:00"), prog("b", "13:00", "14:00")]
    plan = build_plan(progs, [], senior(), profile(on), RuleSet([], DAY), DAY)
    assert any("20분" in why for _, _, why in plan.idle), reasons(plan)


def test_high_tier_no_program_has_reason():
    """10~14시 '높음'인데 11~13시엔 방송·LG 없음 → '이어 볼 방송·맞는 LG 없음'."""
    on = {h: (0.9 if 10 <= h < 14 else 0.0) for h in range(24)}
    progs = [prog("a", "10:00", "11:00"), prog("b", "13:00", "14:00")]
    plan = build_plan(progs, [], senior(), profile(on), RuleSet([], DAY), DAY)
    assert any("없음" in why for _, _, why in plan.idle), reasons(plan)


def test_break_gap_has_reason():
    on = {h: (0.9 if 10 <= h < 14 else 0.0) for h in range(24)}
    progs = [prog("a", "10:00", "11:00"), prog("b", "13:00", "14:00")]
    plan = build_plan(progs, [], senior(breaks=["11:00-12:00"]), profile(on), RuleSet([], DAY), DAY)
    assert any("고정 비움" in why for _, _, why in plan.idle), reasons(plan)


def test_budget_used_up_has_reason():
    """하루 상한 120분을 방송 2개로 다 씀 → 사이 '높음' 빈 시간은 '하루 시간 상한'."""
    on = {h: (0.9 if 10 <= h < 14 else 0.0) for h in range(24)}
    progs = [prog("a", "10:00", "11:00"), prog("x", "11:00", "13:00", ch="MBC"), prog("b", "13:00", "14:00")]
    plan = build_plan(progs, [], senior(), profile(on, budget=120.0), RuleSet([], DAY), DAY)
    assert any("상한" in why for _, _, why in plan.idle), reasons(plan)


def test_idle_does_not_change_entries():
    """idle 은 기록만 — 칸은 그대로 (같은 입력이면 idle 을 빼고 봐도 같은 칸)."""
    on = {h: (0.9 if 10 <= h < 14 else 0.0) for h in range(24)}
    progs = [prog("a", "10:00", "11:00"), prog("b", "13:00", "14:00")]
    p1 = build_plan(progs, [], senior(), profile(on), RuleSet([], DAY), DAY)
    p2 = build_plan(list(reversed(progs)), [], senior(), profile(on), RuleSet([], DAY), DAY)
    assert [(e.program_id, e.start) for e in p1.entries] == [(e.program_id, e.start) for e in p2.entries]
    assert p1.idle == p2.idle


def test_personas_and_samples_every_gap_explained():
    for name, p in Q.PERSONAS.items():
        prof = build_profile(p["logs"], p["s"], DAY)
        rules = RuleSet(p["rules"], DAY, p["s"].wake_time)
        plan = build_plan(
            p.get("programs") or Q.sample_programs(),
            p["lgs"] if "lgs" in p else Q.sample_lg(),
            p["s"],
            prof,
            rules,
            DAY,
            Q.sample_numbers(),
        )
        assert not uncovered(plan, prof, p["s"], rules), (name, uncovered(plan, prof, p["s"], rules))


def test_random_every_gap_explained():
    bad = []

    def check(case):
        prof = build_profile(case["logs"], case["senior"], DAY, case["rules"])
        rules = R.make_rules(case["rules"], case["senior"])
        plan = build_plan(case["programs"], case["lgs"], case["senior"], prof, rules, DAY, set(R.NUMBERED))
        gaps = uncovered(plan, prof, case["senior"], rules)
        if gaps:
            bad.append(gaps)

    R.on_random_days(check, n=50)()  # 50개 (무작위 M 검사 200개와 같은 시드의 앞부분, 시간 아끼기)
    assert not bad, (len(bad), bad[:3])
