"""첫 주 하루표 (D87): TV 켜짐 패턴을 아직 모르는 동안(기록 있는 날 7일 미만)은 기상~취침을 꽉 채운다.

- 언제 켜실지 모르니 켜는 순간 볼 게 있게 하루 전체를 채움 (방송 칸은 전처럼 4시간 안, 나머지는 '고루 채우기')
- 고른 관심사 장르는 첫날 눈에 띄게 많이, 기록이 쌓일수록 줄어듦 (취향표의 관심사 비중과 같은 속도)
- 관심사가 없어도 한 장르로 쏠리지 않게 고루
- 패턴을 아는 분(기록 7일 이상)의 하루표는 그대로
"""

import json
from collections import defaultdict
from datetime import datetime, timedelta

import pytest

from app.engine import config
from app.engine.preference import build_profile
from app.engine.quality import check_plan
from app.engine.rules import RuleSet
from app.engine.sim import FIRST_DAY, SAMPLE_DIR, make_schedule, real_schedule
from app.models.db import LgContent, Senior, UserRule, WatchLog

DAY = FIRST_DAY


def senior(genres=(), breaks=(), wake="06:00", sleep="22:00"):
    return Senior(
        id="new",
        name="첫날",
        age=75,
        wake_time=wake,
        sleep_time=sleep,
        pref_source="child" if genres else "none",
        seed_prefs={"series": [], "cast": [], "genres": list(genres), "set_on": DAY.isoformat()}
        if genres
        else {},
        family_picks=[],
        fixed_breaks=list(breaks),
    )


def lgs():
    rows = json.loads((SAMPLE_DIR / "lg_contents.json").read_text(encoding="utf-8"))
    return [LgContent(**r) for r in rows]


def sample_programs(day=DAY):
    return make_schedule(first_day=day, days=1)


def real_programs(day=DAY):
    return [p for p in real_schedule(first_day=day, days=1)]


def log(p, how="chosen", minutes=None):
    return WatchLog(
        senior_id="new",
        channel_id=p.channel_id,
        series_key=p.series_key,
        genre=p.genre,
        genres=list(p.genres or []),
        cast=list(p.cast or []),
        started_at=p.start,
        watched_min=minutes or (p.end - p.start).total_seconds() / 60,
        how_started=how,
        end_reason="completed",
    )


def plan_for(s, programs, logs=(), rules=(), day=DAY):
    profile = build_profile(list(logs), s, day)
    return (*check_plan(programs, lgs(), s, profile, RuleSet(list(rules), day, s.wake_time), day), profile)


def covered_minutes(plan):
    return sum(e.minutes for e in plan.entries)


def genre_minutes(plan):
    out = defaultdict(float)
    for e in plan.entries:
        out[e.source.genre] += e.minutes
    return out


def assert_must(report):
    bad = {k: c.detail for k, c in report.must.items() if c.ok is False}
    assert not bad, bad


@pytest.mark.parametrize("programs", [sample_programs, real_programs], ids=["sample", "real"])
@pytest.mark.parametrize("genres", [(), ("트로트", "건강")], ids=["no-interest", "interest"])
def test_first_day_covers_the_waking_day(programs, genres):
    """첫날: 기상~취침 16시간 중 90% 이상에 칸이 있다 (전에는 240분 = 25%)."""
    plan, report, _ = plan_for(senior(genres), programs())
    assert covered_minutes(plan) >= 0.9 * 16 * 60
    assert_must(report)
    assert report.goals["S3"].ok


def test_first_day_shows_chosen_interests_clearly():
    """관심사를 고르면 첫날 하루표에서 그 장르가 눈에 띈다: 고른 장르 시간이 안 골랐을 때의 2배 이상이고 전체의 1/4 이상."""
    picked = ("트로트", "건강")
    with_seed, _, _ = plan_for(senior(picked), real_programs())
    without, _, _ = plan_for(senior(), real_programs())
    mine = sum(genre_minutes(with_seed)[g] for g in picked)
    base = sum(genre_minutes(without)[g] for g in picked)
    assert mine >= 2 * base
    assert mine >= 0.25 * covered_minutes(with_seed)


def test_first_day_is_not_one_genre():
    """관심사가 있든 없든 한 장르 도배가 아님: 장르 5개 이상, 한 장르가 절반을 넘지 않음."""
    for genres in [(), ("트로트",)]:
        plan, _, _ = plan_for(senior(genres), real_programs())
        minutes = genre_minutes(plan)
        assert len(minutes) >= 5
        assert max(minutes.values()) <= 0.5 * covered_minutes(plan)


def test_explore_fill_has_no_tiny_slots_and_no_kids_shows():
    """고루 채우기 칸: 15분 미만 자투리 없음, 어린이 방송 없음 (어르신 서비스 — 취향 탐색 대상에서 뺌)."""
    plan, _, _ = plan_for(senior(), real_programs())
    explore = [e for e in plan.entries if e.fill_why == "explore"]
    assert explore
    whole = lambda e: e.start == e.source.start and e.end == e.source.end
    assert all(e.minutes >= config.JOIN_MIN_LEFT_MIN or whole(e) for e in explore)
    assert sum(e.minutes < config.JOIN_MIN_LEFT_MIN for e in plan.entries) <= 2
    assert all(e.source.genre not in config.COLD_SKIP_GENRES for e in explore)
    assert all(e.basis.startswith("explore") and e.reason for e in explore)


def test_first_day_keeps_breaks_rules_and_rest():
    """식사·약 시간, '안 볼래', '오늘은 그만 볼래'는 첫날에도 그대로."""
    rules = [
        UserRule(senior_id="new", kind="exclude", target_type="genre", target="뉴스", active=True),
        UserRule(
            senior_id="new",
            kind="rest_day",
            target_type="series",
            target="",
            date=DAY.isoformat(),
            from_time="20:00",
            active=True,
        ),
    ]
    s = senior(("트로트",), breaks=["12:00-13:00"])
    plan, report, _ = plan_for(s, real_programs(), rules=rules)
    assert_must(report)
    noon, one = datetime.combine(DAY, datetime.min.time()) + timedelta(hours=12), None
    one = noon + timedelta(hours=1)
    assert not any(noon <= e.start < one for e in plan.entries)
    assert not any("뉴스" in (e.source.genres or [e.source.genre]) for e in plan.entries)
    assert all(e.start.hour < 20 for e in plan.entries)


def test_interest_share_shrinks_as_history_grows():
    """관심사는 첫날 많이, 기록이 쌓이면 줄어듦: 트로트를 골랐지만 5일 동안 다큐만 직접 골라 본 분은
    6일째 하루표의 트로트 시간이 첫날보다 적고, 다큐 시간은 늘어남."""
    s = senior(("트로트",))
    first, _, _ = plan_for(s, real_programs())
    logs = []
    for n in range(5):
        day = DAY + timedelta(days=n)
        docs = [p for p in real_programs(day) if p.genre == "다큐" and 9 <= p.start.hour < 21]
        logs += [log(p) for p in docs[:: max(1, len(docs) // 4)][:4]]
    day6 = DAY + timedelta(days=5)
    later, report, profile = plan_for(s, real_programs(day6), logs=logs, day=day6)
    assert not profile.pattern_known and profile.cold_fill
    assert_must(report)
    assert genre_minutes(later)["트로트"] < genre_minutes(first)["트로트"]
    assert genre_minutes(later)["다큐"] > genre_minutes(first)["다큐"]


def test_known_pattern_plans_are_untouched(monkeypatch):
    """TV 켜짐 패턴을 아는 분(기록 있는 날 7일 이상)은 첫 주 규칙을 안 탐 — 켜고 끈 결과가 같음."""
    s = senior(("트로트",))
    logs = []
    for n in range(8):
        day = DAY + timedelta(days=n)
        evening = [p for p in sample_programs(day) if 18 <= p.start.hour < 21]
        logs += [log(p) for p in evening[:3]]
    day9 = DAY + timedelta(days=8)
    progs = sample_programs(day9)
    on, _, profile = plan_for(s, progs, logs=logs, day=day9)
    assert profile.pattern_known and not profile.cold_fill
    monkeypatch.setattr(config, "COLD_FILL", False)
    off, _, _ = plan_for(s, progs, logs=logs, day=day9)
    shape = lambda p: [(e.program_id, e.kind, e.start, e.end, e.reason) for e in p.entries]
    assert shape(on) == shape(off)


def test_cold_fill_can_be_switched_off(monkeypatch):
    """끄면 예전 규칙 그대로 (패턴 모름 = 하루 240분, 빈 시간 20분까지만)."""
    monkeypatch.setattr(config, "COLD_FILL", False)
    plan, report, profile = plan_for(senior(), sample_programs())
    assert not profile.cold_fill
    assert covered_minutes(plan) <= config.DEFAULT_BUDGET_MIN
    assert_must(report)
