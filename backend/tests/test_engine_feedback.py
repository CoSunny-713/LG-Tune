"""F1 평가 점수 반영 (설계/평가_지금다음_설계.md 1~3·7절, 결정 D59). 엔진만, 공용 파일 변경 없음.

- 좋아요(feedback=like) = 시리즈 합에 +1.0 × 반감기, 싫어요(dislike) = −1.0 × 반감기. 시리즈 합이 0 미만이면 0
  → 그다음 기존 정규화. 출연자·장르엔 안 넣음 (한 번으로 취향 확정 X)
- 평가는 5분 필터 밖에서 따로 셈 (2분 보고 싫어요도 반영). 취소·60일 넘음만 뺌. 반감기는 weigh_logs 와 같은 본 날 순위
- '다음에'(feedback=next) 기록은 시리즈 합에서 뺌 → 점수 변화 0
- 쉬어가기: 거절을 무게 합으로 셈. next 0.5 · help 1.0 · dislike 1.0, feedback 없으면 skipped·help_cancel 1.0 (기존)
- 평가 생략(none)은 아무 영향 없음
판정은 손으로 정한 숫자와 비교 (엔진 계산 재사용 X).
"""

from datetime import date, datetime, timedelta

from app.engine import config
from app.engine.planner import build_plan
from app.engine.preference import build_profile
from app.engine.rules import RuleSet
from app.models.db import Program, Senior, WatchLog

DAY = date(2026, 12, 1)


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


def log(key, days_ago, minutes=60.0, feedback="none", end_reason="completed", how="chosen", hhmm="20:00"):
    h, m = map(int, hhmm.split(":"))
    return WatchLog(
        senior_id="t",
        channel_id="KBS1",
        series_key=key,
        genre="교양",
        genres=["교양"],
        cast=["가수"],
        started_at=datetime(DAY.year, DAY.month, DAY.day, h, m) - timedelta(days=days_ago),
        watched_min=minutes,
        feedback=feedback,
        how_started=how,
        cancelled=False,
        end_reason=end_reason,
    )


def base_logs():
    """a·b 를 똑같이 3번씩 봄 (점수 같음)."""
    return [log(k, d) for k in ("a", "b") for d in (1, 2, 3)]


def series(logs):
    return build_profile(logs, senior(), DAY).series


def test_config_values():
    assert config.RATING_WEIGHT == {"like": 1.0, "dislike": -1.0}
    assert config.REJECT_FEEDBACK_WEIGHT == {"next": 0.5, "help": 1.0, "dislike": 1.0}


# 1
def test_like_raises_series():
    before = series(base_logs())
    after = series([*base_logs(), log("a", 1, feedback="like")])
    assert before["a"] == before["b"]
    assert after["a"] > after["b"]


# 2
def test_dislike_after_two_minutes_still_counts():
    after = series([*base_logs(), log("a", 1, minutes=2.0, feedback="dislike")])
    assert after["a"] < after["b"]


# 3
def test_dislike_only_series_is_zero_not_negative():
    after = series([*base_logs(), log("c", 1, minutes=2.0, feedback="dislike")])
    assert after.get("c", 0.0) == 0.0


# 4
def test_none_feedback_changes_nothing():
    logs = base_logs()
    rated_none = [*logs, log("c", 1, minutes=2.0, feedback="none")]
    assert series(rated_none) == series(logs)
    prog = Program(
        id="pa",
        channel_id="KBS1",
        title="pa",
        series_key="a",
        genre="교양",
        genres=["교양"],
        start=datetime(2026, 12, 1, 20),
        end=datetime(2026, 12, 1, 21),
        cast=["가수"],
        cast_roles={},
        episode=None,
        is_new=False,
        is_live=False,
    )
    shape = lambda ls: [
        (e.program_id, e.start, e.reason)
        for e in build_plan(
            [prog], [], senior(), build_profile(ls, senior(), DAY), RuleSet([], DAY), DAY
        ).entries
    ]
    assert shape(rated_none) == shape(logs)


# 5
def test_next_time_does_not_change_series_score():
    after = series([*base_logs(), log("a", 1, minutes=30.0, feedback="next", end_reason="skipped")])
    assert after["a"] == after["b"]


# 6
def test_next_time_counts_half_for_pause():
    nexts = lambda n: [
        log("a", d, minutes=3.0, feedback="next", end_reason="skipped") for d in range(1, n + 1)
    ]
    paused = lambda logs: build_profile([*base_logs(), *logs], senior(), DAY).paused
    assert "a" not in paused(nexts(3))  # 1.5 < 3
    assert "a" in paused(nexts(6))  # 3.0
    helps = [log("a", d, minutes=3.0, feedback="help", end_reason="help_cancel") for d in (1, 2, 3)]
    assert "a" in paused(helps)


# 7
def test_three_dislikes_pause():
    dislikes = [log("a", d, minutes=10.0, feedback="dislike") for d in (1, 2, 3)]  # end_reason 상관없이 셈
    assert "a" in build_profile([*base_logs(), *dislikes], senior(), DAY).paused


# 8
def test_old_like_has_quarter_effect():
    """반감기 14 본 날: 본 날 28번째 전 좋아요는 1/4.  a·b 각 1번(1.0) 본 상태에서 비교."""
    days = list(range(1, 30))  # 매일 다른 시리즈 z 를 봐서 본 날 순위를 만듦
    filler = [log("z", d) for d in days]
    seen = [log("a", 1), log("b", 1)]
    fresh = series([*filler, *seen, log("a", 1, feedback="like")])
    old = series([*filler, *seen, log("a", 29, feedback="like")])
    gain_fresh = fresh["a"] - fresh["b"]
    gain_old = old["a"] - old["b"]
    assert gain_old > 0
    assert abs(gain_old / gain_fresh - 0.5 ** (28 / config.HALF_LIFE_VIEW_DAYS)) < 0.05


def test_rating_does_not_touch_cast_or_genre():
    before = build_profile(base_logs(), senior(), DAY)
    after = build_profile([*base_logs(), log("a", 1, minutes=2.0, feedback="like")], senior(), DAY)
    assert (after.cast, after.genre) == (before.cast, before.genre)


def test_cancelled_rating_ignored():
    lg = log("a", 1, feedback="like")
    lg.cancelled = True
    assert series([*base_logs(), lg]) == series(base_logs())
