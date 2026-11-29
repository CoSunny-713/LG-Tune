"""시간대 장르 규칙 prefer — "아침엔 뉴스" (결정 D70).

- user_rules kind=prefer, target_type=genre, target=장르, from_time~to_time (그 시간대에 **시작**)
- 규칙이라 점수·기준점·시청 시간대와 상관없이, 그 시간대에 그 장르 방송 1편을 넣는다 (챙겨 줘와 같은 방식)
- 고르는 순서: 점수 높은 것 → 이른 시작 → ID (pin_rank 그대로)
- 더 센 규칙이 먼저: 안 볼래(exclude)·오늘만 빼기·그만 볼래·고정 비움·채널 번호 없음·챙겨 줘와 겹침이면 안 넣음
- 이미 그 시간대에 그 장르 칸(챙겨 줘 포함)이 있으면 더 안 넣음
판정은 엔진 함수 재사용 없이 결과를 직접 비교.
"""

from datetime import date, datetime, timedelta

from app.engine import config
from app.engine.planner import build_plan
from app.engine.preference import Profile
from app.engine.quality import check_plan, evaluate
from app.engine.rules import RuleSet
from app.models.db import Program, Senior, UserRule

DAY = date(2026, 12, 1)


def at(hhmm: str, d: date = DAY) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m)


def prog(pid, start, end, key=None, genre="교양", ch="KBS1"):
    return Program(
        id=pid,
        channel_id=ch,
        title=pid,
        series_key=key or pid,
        genre=genre,
        genres=[genre],
        start=at(start),
        end=at(end),
        cast=[],
        is_new=False,
        is_live=False,
    )


def senior(wake="06:00", sleep="22:00", breaks=()):
    return Senior(
        id="s1",
        name="테스트",
        age=75,
        wake_time=wake,
        sleep_time=sleep,
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": []},
        family_picks=[],
        fixed_breaks=list(breaks),
    )


def prefer(genre="뉴스", a="06:00", b="09:00", active=True):
    return UserRule(
        senior_id="s1",
        kind="prefer",
        target_type="genre",
        target=genre,
        from_time=a,
        to_time=b,
        active=active,
    )


def rule(kind, target, target_type="series", d=None, from_time=None):
    return UserRule(
        senior_id="s1",
        kind=kind,
        target_type=target_type,
        target=target,
        date=d,
        from_time=from_time,
        active=True,
    )


def profile(series=None, evening_only=True):
    """저녁(19~21시)에만 TV 를 켜고, 뉴스는 안 좋아하는 분 — 규칙이 없으면 아침 뉴스는 절대 안 들어감."""
    return Profile(
        series=series or {"fav": 1.0},
        cast={},
        genre={"교양": 1.0},
        timeslot={},
        history_share=0.0,
        n_logs=0,
        daily_budget_min=config.DEFAULT_BUDGET_MIN,
        on_ratio={h: (0.9 if 19 <= h <= 21 else 0.0) for h in range(24)} if evening_only else {},
    )


def plan(programs, rules=(), s=None, prof=None):
    return build_plan(
        programs=programs,
        lg_contents=[],
        senior=s or senior(),
        profile=prof or profile(),
        rules=RuleSet(list(rules), DAY),
        day=DAY,
    )


def ids(p):
    return [e.program_id for e in p.entries if e.kind == "pick"]


BASE = [prog("news7", "07:00", "08:00", genre="뉴스"), prog("fav", "19:00", "20:00", key="fav")]


def test_without_rule_morning_news_is_not_planned():
    assert ids(plan(BASE)) == ["fav"]


def test_prefer_puts_genre_in_window_even_off_hours_and_low_score():
    p = plan(BASE, rules=[prefer()])
    assert ids(p) == ["news7", "fav"]
    e = next(e for e in p.entries if e.program_id == "news7")
    assert e.role == "prefer" and "뉴스" in e.reason and e.basis == "prefer:뉴스"


def test_prefer_picks_one_best_scored_then_earliest():
    progs = [
        prog("n1", "06:00", "06:30", key="n1", genre="뉴스"),
        prog("n2", "07:00", "07:30", key="n2", genre="뉴스", ch="MBC"),
        prog("fav", "19:00", "20:00", key="fav"),
    ]
    assert ids(plan(progs, [prefer()], prof=profile(series={"fav": 1.0, "n2": 1.0}))) == ["n2", "fav"]
    assert ids(plan(progs, [prefer()])) == ["n1", "fav"], "점수가 같으면 이른 시작"


def test_prefer_window_is_start_time_only():
    progs = [
        prog("n10", "09:00", "10:00", genre="뉴스"),
        prog("n5", "05:30", "07:00", genre="뉴스", ch="MBC"),
    ]
    assert ids(plan(progs, [prefer()])) == [], "09:00 시작은 창 밖(끝 미포함), 05:30 은 기상 전"


def test_other_genre_in_window_does_not_count():
    progs = [prog("doc", "07:00", "08:00", genre="교양")]
    assert ids(plan(progs, [prefer()])) == []


def test_stronger_rules_win_over_prefer():
    assert ids(plan(BASE, [prefer(), rule("exclude", "news7")])) == ["fav"]
    assert ids(plan(BASE, [prefer(), rule("exclude", "뉴스", target_type="genre")])) == ["fav"]
    assert ids(plan(BASE, [prefer(), rule("skip_today", "news7", d=DAY.isoformat())])) == ["fav"]
    rest = rule("rest_day", "", target_type="none", d=DAY.isoformat(), from_time="06:30")
    assert ids(plan(BASE, [prefer(), rest])) == []
    assert ids(plan(BASE, [prefer()], s=senior(breaks=["07:00-08:00"]))) == ["fav"]


def test_inactive_prefer_is_ignored():
    assert ids(plan(BASE, [prefer(active=False)])) == ["fav"]


def test_prefer_does_not_overlap_pin_and_takes_next_news():
    progs = [
        prog("pinned", "07:00", "08:00", key="pinned"),
        prog("n730", "07:30", "08:00", genre="뉴스", ch="MBC"),
        prog("n8", "08:00", "08:30", genre="뉴스", ch="SBS"),
    ]
    assert ids(plan(progs, [prefer(), rule("pin", "pinned")])) == ["pinned", "n8"]


def test_pinned_news_in_window_already_satisfies_prefer():
    progs = [prog("pn", "06:00", "07:00", key="pn", genre="뉴스"), prog("n8", "08:00", "08:30", genre="뉴스")]
    assert ids(plan(progs, [prefer(), rule("pin", "pn")])) == ["pn"]


def test_two_prefer_rules_each_get_a_slot():
    progs = [
        prog("n7", "07:00", "08:00", genre="뉴스"),
        prog("t20", "20:00", "21:00", genre="트로트", ch="MBC"),
    ]
    got = ids(plan(progs, [prefer(), prefer("트로트", "19:00", "22:00")], prof=profile(series={})))
    assert got == ["n7", "t20"]


def test_window_past_midnight_uses_next_day_end():
    late = Program(
        id="late",
        channel_id="KBS1",
        title="late",
        series_key="late",
        genre="뉴스",
        genres=["뉴스"],
        start=at("23:30"),
        end=at("00:00", DAY + timedelta(days=1)),
        cast=[],
        is_new=False,
        is_live=False,
    )
    assert ids(plan([late], [prefer("뉴스", "23:00", "01:00")], s=senior(sleep="01:00"))) == ["late"]


# ── 기준표: 엔진 함수 없이 규칙 행에서 직접 판정 ──


def test_quality_passes_must_rules_with_prefer():
    p, report = check_plan(BASE, [], senior(), profile(), RuleSet([prefer()], DAY), DAY)
    assert ids(p) == ["news7", "fav"]
    failed = {k: c.detail for k, c in report.must.items() if c.ok is False}
    assert not failed


def test_quality_m2_flags_missing_prefer_slot():
    rules = RuleSet([prefer()], DAY)
    p = plan(BASE, [prefer()])
    p.entries = [e for e in p.entries if e.program_id != "news7"]
    assert evaluate(p, programs=BASE, senior=senior(), profile=profile(), rules=rules).must["M2"].ok is False


def test_quality_m2_ok_when_no_genre_program_in_window():
    progs = [prog("fav", "19:00", "20:00", key="fav")]
    _p, report = check_plan(progs, [], senior(), profile(), RuleSet([prefer()], DAY), DAY)
    assert report.must["M2"].ok


def test_quality_m5_rejects_prefer_reason_without_rule():
    p = plan(BASE, [prefer()])
    no_rule = RuleSet([], DAY)
    assert (
        evaluate(p, programs=BASE, senior=senior(), profile=profile(), rules=no_rule).must["M5"].ok is False
    )


def test_prefer_slot_is_outside_daily_budget_and_does_not_push_out_usual_shows():
    """말로 한 시간대 요청은 더하기: 2시간 뉴스를 넣어도 상한 안의 평소 방송은 그대로 (D70)."""
    progs = [prog("news", "06:00", "08:00", genre="뉴스"), prog("fav", "19:00", "20:00", key="fav")]
    small = profile()
    small.daily_budget_min = 60
    p = plan(progs, [prefer()], prof=small)
    assert ids(p) == ["news", "fav"]
    assert p.budget_min == 60 and "상한 밖" in p.notes.get("S3", "")
