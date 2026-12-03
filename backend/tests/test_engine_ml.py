"""추천 모델 학습 시험 (D95). 기본은 꺼져 있음 — 꽂는 자리의 안전장치 + (도구가 깔려 있을 때만) 가상 세계·특징·채점 확인.

numpy·lightgbm 은 서버 의존성이 아니라서, 없으면 그 테스트는 건너뛴다 (`uv sync --group ml` 뒤에는 전부 돈다).
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.engine import config
from app.engine.ml.hook import remap
from app.engine.scoring import Scored


def _scored(scores):
    t = datetime(2026, 12, 1, 9)
    return [
        (SimpleNamespace(id=f"p{i}", start=t, end=t + timedelta(minutes=60)), Scored(s, {"genre": s}, None))
        for i, s in enumerate(scores)
    ]


def test_hook_is_off_by_default():
    assert config.ML_SCORE_MODE == "off"


def test_remap_keeps_score_values_and_follows_model_order():
    scored = _scored([0.9, 0.5, 0.1])
    out = remap(scored, {"p0": -1.0, "p1": 0.0, "p2": 5.0})  # 모델은 p2 > p1 > p0
    assert [s.score for _, s in out] == [0.1, 0.5, 0.9]  # 점수 값은 그대로, 주인만 바뀜
    assert sorted(s.score for _, s in out) == sorted(s.score for _, s in scored)
    assert out[0][1].parts == scored[0][1].parts  # 이유 만들 때 쓰는 내역은 안 건드림


def test_remap_leaves_programs_without_model_score():
    scored = _scored([0.9, 0.5, 0.1])
    out = remap(scored, {"p1": 1.0, "p2": 2.0})
    assert out[0][1].score == 0.9 and [out[1][1].score, out[2][1].score] == [0.1, 0.5]
    assert remap(scored, {}) == scored and remap(scored, {"p0": 1.0}) == scored


# ───────── 아래는 numpy 가 있을 때만 ─────────


@pytest.fixture(scope="module")
def small_world():
    pytest.importorskip("numpy")
    from app.engine.ml.world import build_world, make_personas, rows_from_snapshot

    rows, numbers = rows_from_snapshot()
    world = build_world(rows, numbers)
    return world, make_personas(world, 12, seed=3)


def test_world_is_14_days_matched_by_weekday(small_world):
    from app.engine.ml.world import _source_day

    world, _ = small_world
    assert len(world.days) == 14 and world.days[0].weekday() == 1  # 12/1 = 화요일
    src = sorted({world.days[0] + timedelta(days=n) for n in range(4)})  # 화~금
    assert _source_day(world.days[7], src) == src[0]  # 다음 주 화요일 → 화요일 편성
    assert _source_day(world.days[6], src) == src[1]  # 월요일 → 수요일 편성
    assert all(world.end[i] > world.start[i] for i in range(len(world.programs)))


def test_same_seed_same_people(small_world):
    from app.engine.ml.world import make_personas

    world, people = small_world
    again = make_personas(world, 12, seed=3)
    assert [(e.d, e.t, e.p, e.watched) for e in people[5].events] == [
        (e.d, e.t, e.p, e.watched) for e in again[5].events
    ]
    assert any(p.events for p in people)


def test_features_do_not_see_the_future(small_world):
    """기준일 뒤의 기록을 지워도 특징이 똑같아야 한다 (정답 누수 없음)."""
    import numpy as np

    from app.engine.ml import features as F

    world, people = small_world
    ps = max(people, key=lambda p: len(p.events))
    full = F.Logs.of(ps)
    cut = SimpleNamespace(events=[e for e in ps.events if e.d < 6])
    past = F.Logs.of(cut)
    a, b = F.make_state(world, full, 6), F.make_state(world, past, 6)
    crowd_full = F.make_crowd(world, [F.Logs.of(p) for p in people], 6)
    crowd_past = F.make_crowd(
        world, [F.Logs.of(SimpleNamespace(events=[e for e in p.events if e.d < 6])) for p in people], 6
    )
    idx = world.airing(6, 6 * 1440 + 20 * 60)
    xa = F.rows(world, a, crowd_full, F.crowd_taste(a, crowd_full), idx, 6 * 1440 + 20 * 60.0, 6)
    xb = F.rows(world, b, crowd_past, F.crowd_taste(b, crowd_past), idx, 6 * 1440 + 20 * 60.0, 6)
    assert xa.shape == (len(idx), F.N) and np.array_equal(xa, xb)


def test_hit_table_splits_ties_fairly():
    np = pytest.importorskip("numpy")
    from app.engine.ml.rank import TestSet, ceiling_table, hit_table

    z = np.zeros(1, dtype=np.int32)
    test = TestSet(
        x=np.zeros((4, 1)), cand=np.zeros(4, dtype=np.int32), off=np.array([0, 4]), pos=np.array([2]),
        uid=z, day=z, t=np.zeros(1), true=np.array([[0, 1]]), taste=np.array([[0, 1]]),
    )  # fmt: skip
    assert hit_table(test, np.array([0.0, 0.0, 0.0, 0.0]))["hit1"] == 0.25  # 넷이 같으면 1/4
    assert hit_table(test, np.array([0.0, 0.0, 1.0, 0.0]))["hit1"] == 1.0
    assert hit_table(test, np.array([1.0, 0.0, 0.5, 0.0]))["hit1"] == 0.0
    assert ceiling_table(np.array([[0, 4], [0, 1], [2, 1]]))["hit1"] == (0.25 + 1 + 0) / 3  # 천장도 같은 방식


def test_ranker_learns_and_beats_random(small_world):
    """작은 세계에서 끝까지 한 번: 학습 → 숨긴 4일 채점. 무작위보다는 잘 맞혀야 한다."""
    pytest.importorskip("lightgbm")
    from app.engine.ml import rank
    from app.engine.ml.world import make_personas

    world, _ = small_world
    people = make_personas(world, 40, seed=1)
    seen = set(range(30))
    rank.setup(world, people, seen, seed=1)
    train, val, test = rank.build_dataset(workers=1)
    model, keep = rank.train_lgbm(train, val, seed=1)
    scores = rank.baselines(test, seed=1)
    scores["model"] = model.predict(test.x[:, keep])
    res = rank.evaluate(test, scores, seen)
    assert res["model"]["전체"]["hit5"] > res["무작위"]["전체"]["hit5"]
    assert set(test.uid.tolist()) - seen  # 학습에 안 쓴 분도 시험에 들어 있음
