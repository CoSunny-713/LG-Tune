"""어색한 칸 막기 (D94): 팀 수집 편성표(216채널)를 넣자 기준표는 통과하는데 눈으로 보면 어색한 칸이 나왔다.

- 1~5분짜리 방송이 칸으로 들어가 하루에 채널을 38번 바꿈 → MIN_SLOT_MIN(20분)보다 짧은 방송은 방송 칸으로 안 고름
- 외국어·학습 채널(BBC News, EBS English …)이 어르신 하루표에 들어감 → 기본 후보에서 뺌.
  지운 게 아니라 숨긴 것: 그 채널을 직접 골라 보신 기록이 있거나 '챙겨 줘'로 넣으면 다시 나옴
- 3연속을 못 피한 사유가 방송이 5천 개여도 "후보가 부족함"이라고 적힘 → 다시 배치 횟수 한도라고 바로 적음
"""

from datetime import datetime, timedelta

from app.engine import config, planner
from app.engine.preference import build_profile
from app.engine.quality import check_plan
from app.engine.rules import RuleSet
from app.engine.sim import FIRST_DAY
from app.models.db import Program, Senior, UserRule, WatchLog

DAY = FIRST_DAY
HIDDEN = "BBC News"
assert HIDDEN in config.HIDDEN_CHANNELS


def senior(genres=("뉴스", "교양")):
    return Senior(
        id="p",
        name="시험",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": list(genres), "set_on": DAY.isoformat()},
        family_picks=[],
        fixed_breaks=[],
    )


def show(channel, hhmm, minutes, title, genre="뉴스", new=True):
    start = datetime.combine(DAY, datetime.strptime(hhmm, "%H:%M").time())
    return Program(
        id=f"{channel}-{start:%Y%m%d-%H%M}",
        channel_id=channel,
        title=title,
        series_key=f"title:{title}",
        genre=genre,
        genres=[genre],
        start=start,
        end=start + timedelta(minutes=minutes),
        cast=[],
        cast_roles={},
        episode=None,
        is_new=new,
        is_live=False,
    )


def watched(p, days_ago=1):
    return WatchLog(
        senior_id="p",
        channel_id=p.channel_id,
        series_key=p.series_key,
        genre=p.genre,
        genres=[p.genre],
        cast=[],
        started_at=p.start - timedelta(days=days_ago),
        watched_min=30,
        how_started="chosen",
        end_reason="completed",
    )


def rule(kind, target_type, target, **kw):
    return UserRule(
        senior_id="p",
        kind=kind,
        target_type=target_type,
        target=target,
        active=True,
        created_at=datetime.combine(DAY, datetime.min.time()) - timedelta(days=1),
        **kw,
    )


def plan_for(programs, logs=(), rules=()):
    s = senior()
    profile = build_profile(list(logs), s, DAY, list(rules))
    plan, report = check_plan(programs, [], s, profile, RuleSet(list(rules), DAY, s.wake_time), DAY)
    bad = {k: c.detail for k, c in report.must.items() if not c.ok and k != "M8"}  # M8: 채널 번호표 없이 돌림
    assert not bad, bad
    return plan


def lineup():
    """하루를 채울 보통 방송(1시간짜리, 두 장르 번갈아)과 그 사이사이의 짧은 방송·숨긴 채널 방송."""
    out = []
    for h in range(6, 22):
        out.append(show("KBS1", f"{h:02d}:00", 60, f"보통 방송 {h}", "뉴스" if h % 2 else "교양"))
        out.append(show("YTN", f"{h:02d}:00", 5, f"짧은 소식 {h}", "뉴스"))
        out.append(show("MBC", f"{h:02d}:05", 19, f"19분 방송 {h}", "교양"))
        out.append(show(HIDDEN, f"{h:02d}:00", 60, f"외국어 뉴스 {h}", "뉴스"))
    return out


# ───────── 최소 길이 ─────────


def test_short_programs_are_not_picked():
    plan = plan_for(lineup())
    short = [e for e in plan.entries if e.kind != "lg" and (e.source.end - e.source.start).seconds < 20 * 60]
    assert plan.entries and short == [], [(e.title, e.minutes) for e in short]


def test_short_program_drop_reason_is_recorded():
    programs = lineup()
    plan = plan_for(programs)
    five = next(p for p in programs if p.title.startswith("짧은 소식"))
    assert plan.dropped[five.id] == planner.TOO_SHORT


def test_exactly_min_length_is_allowed():
    programs = [show("KBS1", f"{h:02d}:00", config.MIN_SLOT_MIN, f"딱 맞는 방송 {h}") for h in range(6, 22)]
    assert plan_for(programs).picks()


def test_pinned_short_program_is_kept():
    programs = lineup()
    five = next(p for p in programs if p.title == "짧은 소식 9")
    plan = plan_for(programs, rules=[rule("pin", "series", five.series_key)])
    assert five.id in {e.program_id for e in plan.entries}


def test_only_short_programs_still_fills_the_first_week():
    """짧은 방송뿐인 편성: 방송 칸(pick)으로는 안 고르지만, 첫 주 고루 채우기는 다른 게 없으니 넣는다 (빈 하루보다 낫다)."""
    programs = [
        show("YTN", f"{h:02d}:{m:02d}", 10, f"짧은 소식 {h}-{m}")
        for h in range(6, 22)
        for m in range(0, 60, 10)
    ]
    plan = plan_for(programs)  # plan_for 가 M 전부 통과를 확인
    assert not plan.picks() and plan.entries


def test_small_gap_between_slots_keeps_channel_instead_of_short_show():
    """칸 사이 10분 틈: 딴 채널의 10분짜리를 끼우지 않는다 (채널 그대로이거나 비움)."""
    programs = [show("KBS1", "06:00", 50, "첫 방송", "교양"), show("KBS1", "07:00", 60, "둘째 방송", "뉴스")]
    programs += [
        show("KBS1", f"{h:02d}:00", 60, f"보통 방송 {h}", "교양" if h % 2 else "뉴스") for h in range(8, 22)
    ]
    programs.append(show("YTN", "06:50", 10, "짧은 소식", "뉴스"))
    plan = plan_for(programs)
    assert "짧은 소식" not in [e.title for e in plan.entries]


# ───────── 숨긴 채널 ─────────


def test_hidden_channel_is_left_out_by_default():
    plan = plan_for(lineup())
    assert plan.entries and not [e for e in plan.entries if e.channel_id in config.HIDDEN_CHANNELS]


def test_hidden_channel_drop_reason_is_recorded():
    programs = lineup()
    plan = plan_for(programs)
    hidden = next(p for p in programs if p.channel_id == HIDDEN)
    assert plan.dropped[hidden.id] == planner.HIDDEN_CHANNEL


def test_hidden_channel_comes_back_after_chosen_watching():
    """그 채널을 직접 골라 보신 분에게는 다시 후보가 된다 (보통 채널과 똑같이 점수로 겨룸)."""
    programs = [p for p in lineup() if p.channel_id == HIDDEN]
    assert not plan_for(programs).entries  # 기록이 없으면 숨긴 채널뿐이라 빈 하루표
    plan = plan_for(programs, logs=[watched(programs[3])])
    assert plan.entries and {e.channel_id for e in plan.entries} == {HIDDEN}


def test_left_on_watching_does_not_unhide():
    """채널을 넘기다 잠깐 걸린 것·틀어만 둔 것은 '요청'이 아니다."""
    programs = [p for p in lineup() if p.channel_id == HIDDEN]
    log = watched(programs[3])
    log.how_started = "continued"
    assert not plan_for(programs, logs=[log]).entries


def test_pinned_series_on_hidden_channel_is_kept():
    programs = lineup()
    target = next(p for p in programs if p.title == "외국어 뉴스 10")
    plan = plan_for(programs, rules=[rule("pin", "series", target.series_key)])
    assert target.id in {e.program_id for e in plan.entries}
    assert [e.channel_id for e in plan.entries].count(HIDDEN) == 1  # 챙겨 달라고 한 그 방송만


# ───────── 사유 문구 ─────────


def test_streak_failure_note_does_not_claim_few_candidates():
    """한 장르 방송만 수십 개 → 3연속을 못 피함. 사유에 '후보가 부족'이라고 적지 않는다."""
    programs = [show(f"CH{c}", f"{h:02d}:00", 60, f"뉴스 {c}-{h}") for h in range(6, 22) for c in range(4)]
    s = senior(genres=("뉴스",))
    profile = build_profile([], s, DAY)
    plan, report = check_plan(programs, [], s, profile, RuleSet([], DAY, s.wake_time), DAY)
    notes = " ".join(plan.notes.values()) + " ".join(c.detail for c in report.goals.values())
    assert "후보가 부족" not in notes
