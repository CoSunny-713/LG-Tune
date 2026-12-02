"""선택 모형 학습·기대 시청 (D78). 기본은 꺼져 있음 — 켰을 때의 동작과 안전장치만 확인."""

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.engine import choice_model, config
from app.engine.expect import expected_picks
from app.engine.preference import Profile


def _prog(i, genre, start, series=None):
    return SimpleNamespace(
        id=f"p{i}",
        channel_id=f"c{i}",
        series_key=series or f"s{i}",
        genre=genre,
        genres=[genre],
        cast=[],
        cast_roles={},
        is_new=False,
        is_live=False,
        start=start,
        end=start + timedelta(minutes=60),
    )


def _events(n, liked="트로트"):
    t0 = datetime(2026, 12, 1, 9)
    genres = ("뉴스", "트로트", "다큐")
    out = []
    for k in range(n):
        t = t0 + timedelta(days=k % 20)
        progs = [_prog(i, g, t) for i, g in enumerate(genres)]
        xs = [choice_model.features(p, t, {}, genres) for p in progs]
        pick = genres.index(liked) if k % 4 else k % 3  # 4번 중 3번은 좋아하는 장르
        out.append((pick, xs))
    return out, genres


def test_fit_learns_liked_genre():
    events, genres = _events(60)
    m = choice_model.fit(events, genres, {})
    assert m is not None
    b = dict(zip(genres, m.beta[len(choice_model.BASE) :], strict=True))
    assert b["트로트"] > b["뉴스"] and b["트로트"] > b["다큐"]


def test_too_few_events_falls_back_to_hand_rules():
    events, genres = _events(config.CHOICE_MIN_EVENTS - 1)
    assert choice_model.fit(events, genres, {}) is None


def test_expected_picks_empty_without_pick_rate():
    profile = Profile(series={}, cast={}, genre={}, timeslot={}, history_share=0.0, n_logs=0)
    p = _prog(0, "뉴스", datetime(2026, 12, 1, 9))
    score = SimpleNamespace(score=0.5, parts={"timeslot": 0.1})
    assert expected_picks([(p, score)], profile) == {}


def test_expected_picks_split_by_share():
    profile = Profile(
        series={}, cast={}, genre={}, timeslot={}, history_share=1.0, n_logs=10, pick_rate={9: 1 / 60}
    )
    t = datetime(2026, 12, 1, 9)
    a, b = _prog(0, "뉴스", t), _prog(1, "트로트", t)
    hi, lo = SimpleNamespace(score=0.8, parts={}), SimpleNamespace(score=0.4, parts={})
    got = expected_picks([(a, hi), (b, lo)], profile)
    assert got["p0"] > got["p1"] > 0
    assert abs(got["p0"] + got["p1"] - 1.0) < 1e-9  # 9시 한 시간에 한 번 고름 → 기대 합 1
