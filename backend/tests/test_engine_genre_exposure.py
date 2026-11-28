"""장르 노출 보정 (D57): 장르 취향 = 본 횟수 ÷ 그 시각 편성 노출 기대 횟수 (직접 고른 기록만).

- 기대 횟수 = 기록 시각에 방송 중이던 방송들 중 그 장르 비율 (기록 무게 그대로)
- 장르 점수 = 본 횟수 ÷ (기대 횟수 + config.GENRE_EXPOSURE_PRIOR) → 0~1 로 맞춤
- 지난 편성(past_programs)이 없거나, 직접 고른 기록 시각에 방송 중이던 게 없으면 지금 방식(본 횟수) 그대로
- S2 장르 비율 상한(genre_watch_share)은 실제 시청 비율 그대로 (보정 안 함)
판정은 엔진 계산을 다시 부르지 않고 손으로 정한 숫자와 비교한다.
"""

from datetime import date, datetime, timedelta

from app.engine.preference import build_profile
from app.models.db import Program, Senior, WatchLog

TODAY = date(2026, 12, 22)


def senior(genres=()):
    return Senior(
        id="t",
        name="테스트",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": list(genres)},
        family_picks=[],
        fixed_breaks=[],
    )


def prog(pid: str, start: datetime, genre: str, ch: str) -> Program:
    return Program(
        id=pid,
        channel_id=ch,
        title=pid,
        series_key=pid,
        genre=genre,
        genres=[genre],
        start=start,
        end=start + timedelta(hours=1),
        cast=[],
        cast_roles={},
        episode=None,
        is_new=False,
        is_live=False,
    )


def log(start: datetime, genre: str, ch: str, how: str = "chosen") -> WatchLog:
    return WatchLog(
        senior_id="t",
        channel_id=ch,
        series_key=f"{genre}-{ch}",
        genre=genre,
        genres=[genre],
        cast=[],
        started_at=start,
        watched_min=50,
        feedback="none",
        how_started=how,
        cancelled=False,
        end_reason="completed",
    )


def news_heavy_week():
    """지난 10일 매일 20시: 채널 10개 중 9개가 뉴스, 1개가 사극.
    뉴스를 6번, 사극을 4번 봄 → 본 횟수는 뉴스가 많지만, 나온 만큼에 비하면 사극을 훨씬 자주 고름."""
    programs, logs = [], []
    for i in range(10):
        t = datetime.combine(TODAY - timedelta(days=i + 1), datetime.min.time()) + timedelta(hours=20)
        for c in range(9):
            programs.append(prog(f"n{i}-{c}", t, "뉴스", f"N{c}"))
        programs.append(prog(f"s{i}", t, "사극", "S"))
        logs.append(log(t, "사극", "S") if i % 5 < 2 else log(t, "뉴스", "N0"))
    return programs, logs


def test_exposure_corrected_genre_beats_raw_count():
    programs, logs = news_heavy_week()
    raw = build_profile(logs, senior(), TODAY)
    fixed = build_profile(logs, senior(), TODAY, past_programs=programs)
    # 보정 전: 본 횟수 그대로 → 뉴스 > 사극
    assert raw.genre["뉴스"] > raw.genre["사극"]
    # 보정 후: 사극이 1위 (사극 4번 / 기대 0.4번, 뉴스 6번 / 기대 9.6번)
    assert fixed.genre["사극"] > fixed.genre["뉴스"]
    assert fixed.favorite_genre() == "사극"


def test_s2_watch_share_is_not_corrected():
    programs, logs = news_heavy_week()
    raw = build_profile(logs, senior(), TODAY)
    fixed = build_profile(logs, senior(), TODAY, past_programs=programs)
    assert fixed.genre_watch_share == raw.genre_watch_share
    assert fixed.genre_watch_share["뉴스"] > fixed.genre_watch_share["사극"]


def test_even_exposure_keeps_same_order():
    """편성이 고르면(뉴스 1 : 사극 1) 보정해도 순서는 그대로 (뉴스 6번 > 사극 4번)."""
    programs, logs = [], []
    for i in range(10):
        t = datetime.combine(TODAY - timedelta(days=i + 1), datetime.min.time()) + timedelta(hours=20)
        programs += [prog(f"n{i}", t, "뉴스", "N0"), prog(f"s{i}", t, "사극", "S")]
        logs.append(log(t, "사극", "S") if i % 5 < 2 else log(t, "뉴스", "N0"))
    raw = build_profile(logs, senior(), TODAY)
    fixed = build_profile(logs, senior(), TODAY, past_programs=programs)
    assert raw.favorite_genre() == fixed.favorite_genre() == "뉴스"
    assert fixed.genre["사극"] < fixed.genre["뉴스"]


def test_without_past_programs_falls_back_to_raw():
    _, logs = news_heavy_week()
    raw = build_profile(logs, senior(), TODAY)
    assert build_profile(logs, senior(), TODAY, past_programs=[]).genre == raw.genre
    # 기록 시각에 방송 중이던 편성이 하나도 없어도 지금 방식
    other_time = [prog("x", datetime(2026, 1, 1, 3), "사극", "S")]
    assert build_profile(logs, senior(), TODAY, past_programs=other_time).genre == raw.genre


def test_one_rare_pick_does_not_dominate():
    """채널 50개 중 1개뿐인 장르를 딱 1번 고른 것이, 매일 고르는 장르를 넘지 않는다 (작은 기대 횟수 보호)."""
    programs, logs = [], []
    for i in range(10):
        t = datetime.combine(TODAY - timedelta(days=i + 1), datetime.min.time()) + timedelta(hours=20)
        for c in range(25):
            programs.append(prog(f"n{i}-{c}", t, "뉴스", f"N{c}"))
        for c in range(24):
            programs.append(prog(f"d{i}-{c}", t, "드라마", f"D{c}"))
        programs.append(prog(f"r{i}", t, "낚시", "R"))
        logs.append(log(t, "낚시", "R") if i == 9 else log(t, "드라마", "D0"))
    fixed = build_profile(logs, senior(), TODAY, past_programs=programs)
    assert fixed.favorite_genre() == "드라마"


def test_only_chosen_logs_are_corrected():
    """이어짐·추천 기록만 있으면 고를 때의 선택지가 없으니 지금 방식."""
    programs, logs = news_heavy_week()
    logs = [log(lg.started_at, lg.genre, lg.channel_id, how="continued") for lg in logs]
    raw = build_profile(logs, senior(), TODAY)
    assert build_profile(logs, senior(), TODAY, past_programs=programs).genre == raw.genre
