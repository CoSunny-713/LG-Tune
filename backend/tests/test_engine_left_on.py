"""E6a (결정 D41): 그 시각에 TV 를 '틀어만 놓는' 분은 그 시각 빈 시간에 평소 채널을 먼저.

- Profile.continued_share: 시각(0~23) → 최근 14일 그 시각 TV 켜짐 분 중 how_started == "continued" 기록의 비율
- config.LEFT_ON_HOUR_SHARE = 0.5: continued_share[h] >= 0.5 인 시각 = '틀어만 놓는 시각'
- config.LEFT_ON_TASTE_MARGIN = 0.2: 그 시각엔 habit(평소 채널)을 먼저 보고,
  취향 후보(series·cast·genre)는 평소 채널 방송 점수 + 0.2 이상일 때만 이김
- 그 밖의 시각은 지금 순서 그대로 (config.FILL_ORDER: series → cast → genre → habit)

점수 (scoring.py 가중치로 계산, 시간대 습관 0):
- 방송 칸 a·b: 시리즈 1.0 + 출연자 x 1.0 + 교양 1.0 → 0.70 (집중 시청 상한 120분이라 방송 칸은 a·b 둘뿐)
- 평소 채널(MBC) 13시 'usual': 출연자 정보 없음, 시리즈 1.0 → 0.30 / 0.75 = 0.40
- 취향 13시 'taste'(SBS): 출연자 '가수' 1.0 + 시리즈 1.0 → 0.55 (다큐 0.5 를 더하면 0.625)
판정 확인은 엔진 배치 함수를 쓰지 않고 칸 목록(plan.entries)을 직접 본다.
"""

from datetime import date, datetime, timedelta

from app.engine import config
from app.engine.planner import build_plan
from app.engine.preference import Profile, build_profile
from app.engine.rules import RuleSet
from app.models.db import Program, Senior, WatchLog

DAY = date(2026, 12, 1)
ALL_ON = {h: 1.0 for h in range(24)}
SEEN = ("교양", "다큐", "건강", "요리", "드라마", "사극", "영화", "트로트", "예능", "뉴스", "시사")


def at(hhmm: str, d: date = DAY) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day) + timedelta(hours=h, minutes=m)


def prog(pid, start, end, ch, genre="교양", cast=()):
    return Program(
        id=pid,
        channel_id=ch,
        title=pid,
        series_key=pid,
        genre=genre,
        genres=[genre],
        start=at(start),
        end=at(end),
        cast=list(cast),
        cast_roles={},
        episode=None,
        is_new=False,
        is_live=False,
    )


def senior():
    return Senior(
        id="t",
        name="테스트",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": []},
        family_picks=[],
        fixed_breaks=[],
    )


def programs():
    """12~13 a(KBS1) · 14~15 b(KBS1) 가 방송 칸, 13~14 빈 시간에 취향 후보(SBS)와 평소 채널(MBC) 방송."""
    return [
        prog("a", "12:00", "13:00", "KBS1", cast=["x"]),
        prog("b", "14:00", "15:00", "KBS1", cast=["x"]),
        prog("taste", "13:00", "14:00", "SBS", genre="다큐", cast=["가수"]),
        prog("usual", "13:00", "14:00", "MBC", genre="뉴스"),
    ]


def profile(continued_13: float, docu: float = 0.0) -> Profile:
    return Profile(
        series={"a": 1.0, "b": 1.0, "taste": 1.0, "usual": 1.0},
        cast={"x": 1.0, "가수": 1.0},
        genre={"교양": 1.0, "다큐": docu},
        timeslot={},
        history_share=0.0,
        n_logs=0,
        daily_budget_min=600.0,
        focus_budget_min=120.0,  # 방송 칸(pick)은 a·b 로 다 씀 → 13시는 빈 시간 채우기로만
        on_ratio=dict(ALL_ON),
        usual_channel={h: "MBC" for h in range(24)},
        continued_share={h: (continued_13 if h == 13 else 0.0) for h in range(24)},
        genre_seen_share={g: 1.0 for g in SEEN},
    )


def fill_at_13(plan):
    picks = sorted(e.program_id for e in plan.entries if e.kind == "pick")
    assert picks == ["a", "b"], [(e.program_id, e.kind, e.start) for e in plan.entries]
    at13 = [e for e in plan.entries if e.kind == "fill" and e.start == at("13:00")]
    assert len(at13) == 1, [(e.program_id, e.kind, e.start) for e in plan.entries]
    return at13[0]


def test_left_on_config_values():
    assert config.LEFT_ON_HOUR_SHARE == 0.5
    assert config.LEFT_ON_TASTE_MARGIN == 0.2


def test_left_on_hour_prefers_usual_channel_when_taste_gap_is_small():
    """13시 continued 0.8 (틀어만 놓는 시각): 평소 채널 0.40 vs 취향 0.55 (차 0.15 < 0.2) → 평소 채널."""
    plan = build_plan(programs(), [], senior(), profile(continued_13=0.8), RuleSet([], DAY), DAY)
    e = fill_at_13(plan)
    assert (e.program_id, e.fill_why) == ("usual", "habit")


def test_left_on_hour_taste_wins_when_gap_reaches_margin():
    """13시 틀어만 놓는 시각이어도 취향 0.625 ≥ 평소 채널 0.40 + 0.2 → 취향 방송 (출연자 순서)."""
    plan = build_plan(programs(), [], senior(), profile(continued_13=0.8, docu=0.5), RuleSet([], DAY), DAY)
    e = fill_at_13(plan)
    assert (e.program_id, e.fill_why) == ("taste", "cast")


def test_exactly_half_continued_counts_as_left_on():
    """경계값: continued 0.5 (= LEFT_ON_HOUR_SHARE) 도 틀어만 놓는 시각."""
    plan = build_plan(programs(), [], senior(), profile(continued_13=0.5), RuleSet([], DAY), DAY)
    assert fill_at_13(plan).program_id == "usual"


def test_low_continued_share_keeps_taste_first_order():
    """13시 continued 0.4 (< 0.5) → 지금 순서 그대로: 차 0.15 여도 취향(출연자) 먼저."""
    plan = build_plan(programs(), [], senior(), profile(continued_13=0.4), RuleSet([], DAY), DAY)
    e = fill_at_13(plan)
    assert (e.program_id, e.fill_why) == ("taste", "cast")


def _log(d: date, hhmm: str, minutes: float, how: str, ch: str = "MBC") -> WatchLog:
    return WatchLog(
        senior_id="t",
        channel_id=ch,
        series_key=f"{ch}-{hhmm}",
        genre="뉴스",
        genres=["뉴스"],
        cast=[],
        started_at=at(hhmm, d),
        watched_min=minutes,
        feedback="none",
        how_started=how,
        cancelled=False,
        end_reason="completed",
    )


def test_build_profile_computes_continued_share_from_how_started():
    """최근 8일 (패턴 아는 날 수 이상): 13시는 전부 이어짐 → 1.0, 20시는 전부 직접 고름 → 0.0,
    9시는 앞 30분 이어짐 + 뒤 30분 직접 고름 → 0.5 (켜짐 분 기준)."""
    logs = []
    for k in range(1, 9):
        d = DAY - timedelta(days=k)
        logs += [
            _log(d, "13:00", 60, "continued"),
            _log(d, "20:00", 60, "chosen", ch="KBS1"),
            _log(d, "09:00", 30, "continued"),
            _log(d, "09:30", 30, "chosen", ch="KBS1"),
        ]
    prof = build_profile(logs, senior(), DAY)
    assert prof.continued_share[13] == 1.0
    assert prof.continued_share[20] == 0.0
    assert abs(prof.continued_share[9] - 0.5) < 1e-9
    assert prof.continued_share.get(3, 0.0) == 0.0  # 켜짐 기록 없는 시각은 0 (또는 없음)


def test_existing_fill_order_profile_has_no_continued_share():
    """test_engine_fill.py 의 Profile 은 continued_share 를 안 넘김 → 기본값이 빈 사전이어야 기존 순서 테스트가 그대로 유효."""
    prof = Profile(series={}, cast={}, genre={}, timeslot={}, history_share=0.0, n_logs=0)
    assert prof.continued_share == {}


def test_left_on_usual_channel_below_floor_does_not_block_taste_show():
    """틀어 두는 시각이라도 평소 채널 방송이 기준점 미만이면 기준점을 넘는 취향 방송이 들어감 (독립 리뷰)."""
    progs = programs()
    progs[3] = prog("usual", "13:00", "14:00", "MBC", genre="뉴스")
    prof = profile(continued_13=0.8)
    prof.series = {
        "a": 1.0,
        "b": 1.0,
        "taste": 1.0,
    }  # 평소 채널 방송은 시리즈 취향 없음 → 점수 0 (기준점 미만)
    plan = build_plan(progs, [], senior(), prof, RuleSet([], DAY), DAY)
    e = fill_at_13(plan)
    assert (e.program_id, e.fill_why) == ("taste", "cast")
