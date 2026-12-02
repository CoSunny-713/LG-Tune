"""시간대별 장르 습관 (D88): "아침엔 뉴스, 저녁엔 드라마"처럼 시간대마다 다른 장르를 보는 분은 기록에서 배워
그 시간대의 그 장르 점수를 올린다. 기록이 적은 시간대는 전처럼 전체 장르 취향 그대로."""

from datetime import date, datetime, timedelta

import pytest

from app.engine import config
from app.engine.preference import build_profile
from app.engine.scoring import score_program
from app.models.db import Program, Senior, WatchLog

DAY = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "BAND_GENRE_MIX", 0.5)  # 기본은 끔 — 여기서는 켠 동작을 확인


def senior():
    return Senior(
        id="s", name="t", age=75, wake_time="06:00", sleep_time="23:00", seed_prefs={}, family_picks=[]
    )


def log(genre, hour, days_ago, series=None):
    return WatchLog(
        senior_id="s",
        channel_id="KBS1",
        series_key=series or f"{genre}-{hour}",
        genre=genre,
        genres=[genre],
        cast=[],
        started_at=datetime.combine(DAY - timedelta(days=days_ago), datetime.min.time())
        + timedelta(hours=hour),
        watched_min=50,
        how_started="chosen",
        end_reason="completed",
    )


def prog(genre, hour):
    start = datetime.combine(DAY, datetime.min.time()) + timedelta(hours=hour)
    return Program(
        id=f"{genre}-{hour}",
        channel_id="MBC",
        title=genre,
        series_key=f"new-{genre}-{hour}",
        genre=genre,
        genres=[genre],
        start=start,
        end=start + timedelta(hours=1),
        cast=[],
        cast_roles={},
        is_new=False,
        is_live=False,
    )


def morning_news_evening_drama(days=8):
    return [x for d in range(1, days + 1) for x in (log("뉴스", 7, d), log("드라마", 19, d))]


def test_band_habit_lifts_the_genre_watched_in_that_band():
    """아침엔 뉴스·저녁엔 드라마만 본 분: 아침 뉴스 > 아침 드라마, 저녁 드라마 > 저녁 뉴스 (전에는 둘이 같았음)."""
    p = build_profile(morning_news_evening_drama(), senior(), DAY)
    score = lambda g, h: score_program(prog(g, h), p, []).parts["genre"]
    assert score("뉴스", 7) > score("드라마", 7)
    assert score("드라마", 19) > score("뉴스", 19)
    assert p.genre["뉴스"] == p.genre["드라마"] > 0  # 전체 장르 취향은 그대로


def test_band_without_enough_history_uses_overall_taste():
    """낮(9~17시)엔 기록이 없음 → 낮 방송은 전체 장르 취향 그대로."""
    p = build_profile(morning_news_evening_drama(), senior(), DAY)
    score = lambda g, h: score_program(prog(g, h), p, []).parts["genre"]
    assert score("뉴스", 13) == score("드라마", 13) > 0
    few = build_profile(morning_news_evening_drama(days=1), senior(), DAY)
    assert not few.genre_by_band  # 시간대 기록이 BAND_GENRE_MIN_WEIGHT 보다 적으면 안 씀


def test_band_habit_never_raises_a_genre_above_overall_range_or_from_zero():
    p = build_profile(morning_news_evening_drama(), senior(), DAY)
    for g in ("뉴스", "드라마", "트로트"):
        for h in (7, 13, 19):
            assert 0.0 <= p.genre_at(g, prog(g, h).start) <= 1.0
    assert p.genre_at("트로트", prog("트로트", 7).start) == 0.0  # 본 적 없는 장르는 0 그대로 (이유 근거 M5)


def test_band_habit_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(config, "BAND_GENRE_MIX", 0.0)
    p = build_profile(morning_news_evening_drama(), senior(), DAY)
    score = lambda g, h: score_program(prog(g, h), p, []).parts["genre"]
    assert score("뉴스", 7) == score("드라마", 7)
