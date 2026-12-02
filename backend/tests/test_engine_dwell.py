"""머문 시간으로 관심도 재기 (D89, 사용자 12/1): 채널을 훑다가 6분 멈춘 것과 60분 본 것을 같은 크기로 배우지 않는다.
기록 무게 × min(1, 본 시간 ÷ DWELL_FULL_MIN). 5분 미만 무시, 떠난 방송을 싫어함으로 안 배움은 그대로."""

from datetime import date, datetime, timedelta

from app.engine import config
from app.engine.preference import build_profile, paused_series, weigh_logs
from app.models.db import Senior, WatchLog

DAY = date(2026, 12, 1)


def senior():
    return Senior(
        id="s", name="t", age=75, wake_time="06:00", sleep_time="22:00", seed_prefs={}, family_picks=[]
    )


def log(genre, minutes, hour=10, days_ago=1, reason="completed", how="chosen"):
    return WatchLog(
        senior_id="s",
        channel_id="KBS1",
        series_key=f"{genre}-{hour}",
        genre=genre,
        genres=[genre],
        cast=[f"{genre} 진행자"],
        started_at=datetime.combine(DAY - timedelta(days=days_ago), datetime.min.time())
        + timedelta(hours=hour),
        watched_min=minutes,
        how_started=how,
        end_reason=reason,
    )


def test_weight_grows_with_minutes_watched_up_to_the_full_mark():
    w = {
        x.log.watched_min: x.weight
        for x in weigh_logs([log("a", 6), log("b", 15), log("c", 30), log("d", 90)], DAY)
    }
    assert w[6] == 6 / config.DWELL_FULL_MIN and w[15] == 15 / config.DWELL_FULL_MIN
    assert w[30] == w[90] == 1.0  # 충분히 본 뒤로는 더 안 커짐 (긴 영화가 취향을 독차지하지 않게)


def test_a_six_minute_stop_does_not_count_like_an_hour():
    """훑다가 6분 멈춘 장르는 한 시간 본 장르보다 훨씬 약하게 배움 (전에는 둘 다 1위였음)."""
    p = build_profile([log("다큐", 60), log("예능", 6, hour=11, reason="channel_change")], senior(), DAY)
    assert p.genre["예능"] <= 0.25 * p.genre["다큐"]
    assert p.cast["예능 진행자"] <= 0.25 * p.cast["다큐 진행자"]
    assert p.series["예능-11"] < p.series["다큐-10"]


def test_under_five_minutes_is_still_ignored_and_leaving_is_not_dislike():
    logs = [log("예능", 4.9, reason="channel_change")] + [
        log("드라마", 8, hour=12, days_ago=d, reason="channel_change") for d in (1, 2, 3)
    ]
    assert [w.log.genre for w in weigh_logs(logs, DAY)] == ["드라마"] * 3
    assert paused_series(logs, DAY) == {}  # 채널을 돌려 떠난 건 거절로 안 셈
    assert build_profile(logs, senior(), DAY).genre["드라마"] > 0


def test_tv_on_pattern_ignores_dwell_weight():
    """켜짐 패턴(몇 시에 켜 두나)은 그대로 본 분 전부로 셈 — 머문 시간 무게는 취향에만."""
    logs = [log("뉴스", 10, hour=7, days_ago=d) for d in range(1, 9)]
    on = build_profile(logs, senior(), DAY)
    assert round(on.on_ratio[7], 3) == round(10 / 60, 3)


def test_dwell_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(config, "DWELL_FULL_MIN", 0)
    assert {x.weight for x in weigh_logs([log("a", 6), log("b", 60)], DAY)} == {1.0}
