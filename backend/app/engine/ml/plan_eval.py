"""모델 점수를 하루표에 꽂았을 때 (D95): 순위를 잘 맞히는 것이 '하루표 적중'으로 이어지는지 잰다.

같은 어르신·같은 날을 두 번 짠다: ① 지금 엔진 그대로 ② 모델 순서로 점수를 다시 나눔 (ml/hook.py).
기준표의 필수 규칙·다양성 규칙·시간 상한은 두 경우 모두 그대로 적용된다 (엔진 build_plan 을 그대로 부름).
적중 = 11~14일째에 실제로 직접 골라 본 방송 중 하루표에 있던 비율 (offline_eval 과 같은 뜻, 고루 채우기 칸은 뺌).
"""

from __future__ import annotations

import multiprocessing as mp

import numpy as np

from ...models.db import Channel, Program, init_db, make_engine, make_session_factory
from .. import config
from ..planner import build_plan
from ..service import load_inputs
from . import features as F
from .rank import engine_scorer
from .split import TEST_CUTOFF, TEST_DAYS
from .split import G as _G
from .world import keep_prob, picks, static_weight, watch_logs

_S: dict = {}
VARIANTS = ("engine", "channel", "model")  # 지금 엔진 · 엔진 + 자주 보는 채널 · 모델 순서로


def _session():
    """프로세스마다 메모리 DB 하나: 채널 + 14일 편성 (어르신·기록은 차례가 올 때 넣음)."""
    if "session" not in _S:
        world = _G["world"]
        engine = make_engine(":memory:")
        init_db(engine)
        s = make_session_factory(engine)()
        s.add_all(Channel(id=c, number=i + 1, name=c) for i, c in enumerate(world.channels))
        s.add_all(
            Program(
                id=p.id,
                channel_id=p.channel_id,
                title=p.title,
                series_key=p.series_key,
                genre=p.genre,
                genres=list(p.genres),
                start=p.start,
                end=p.end,
                cast=list(p.cast),
                cast_roles={},
                episode=None,
                is_new=False,
                is_live=False,
            )
            for p in world.programs
        )
        s.commit()
        _S["session"] = s
    return _S["session"]


CHANNEL_WEIGHT = 0.2  # 하루표에 넣어 볼 '자주 보는 채널' 무게 (미리 정한 값, 시험 결과로 고르지 않음)


def _planned(i, ml_scores: dict[str, float] | None = None, channel_weight: float = 0.0) -> set[str]:
    i.profile.ml_scores = ml_scores or {}
    config.ML_SCORE_MODE = "rank" if ml_scores else "off"
    was, config.CHANNEL_WEIGHT = config.CHANNEL_WEIGHT, channel_weight
    try:
        plan = build_plan(i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels)
    finally:
        config.ML_SCORE_MODE, config.CHANNEL_WEIGHT = "off", was
    return {e.program_id for e in plan.entries if isinstance(e.source, Program) and e.fill_why != "explore"}


def _features(uid: int) -> list:
    """그날 모든 방송을 '시작 시각에 고른다'고 보고 만든 특징 (날마다 한 장). 점수 매기기는 부모 프로세스가 한다."""
    world, ps, lg = _G["world"], _G["personas"][uid], _G["logs"][uid]
    crowd = _G["crowd"][TEST_CUTOFF]
    st = F.make_state(world, lg, TEST_CUTOFF)
    cf, (eng, _) = F.crowd_taste(st, crowd), engine_scorer(world, ps, TEST_CUTOFF)
    return [
        F.rows(
            world,
            st,
            crowd,
            cf,
            world.by_day[d],
            world.start[world.by_day[d]].astype(float),
            d,
            eng(world.by_day[d]),
        )
        for d in TEST_DAYS
    ]


def _one(uid: int) -> dict:
    world, ps = _G["world"], _G["personas"][uid]
    s = _session()
    sid = ps.senior.id
    sen = ps.senior
    s.add(
        type(sen)(
            id=sid,
            name=sen.name,
            age=sen.age,
            wake_time=sen.wake_time,
            sleep_time=sen.sleep_time,
            pref_source=sen.pref_source,
            seed_prefs=dict(sen.seed_prefs),
            family_picks=[],
            fixed_breaks=[],
        )
    )
    s.add_all(watch_logs(world, ps, TEST_CUTOFF))
    s.commit()
    base_w = static_weight(world, ps)
    index = _G["pid"]
    out = {"actual": 0, "same": 0, **{f"{v}_{k}": 0.0 for v in VARIANTS for k in ("hit", "n", "keep")}}
    for k, d in enumerate(TEST_DAYS):
        actual = {world.programs[e.p].id for e in picks(ps, range(d, d + 1))}
        ml = dict(
            zip([world.programs[i].id for i in world.by_day[d]], _G["ml"][uid][k].tolist(), strict=True)
        )
        i = load_inputs(s, sid, world.days[d])
        plans = {
            "engine": _planned(i),
            "channel": _planned(i, channel_weight=CHANNEL_WEIGHT),
            "model": _planned(i, ml),
        }
        out["actual"] += len(actual)
        out["same"] += len(plans["engine"] & plans["model"])
        for v, slots in plans.items():
            out[f"{v}_hit"] += len(slots & actual)
            out[f"{v}_n"] += len(slots)
            out[f"{v}_keep"] += sum(keep_prob(world, ps, base_w, index[pid]) for pid in slots)
    return out


def run(world, personas, model, keep, n: int, n_seen: int, log=print) -> dict:
    """n 명 (학습에 쓴 분·처음 보는 분 반반)."""
    _G["pid"] = {p.id: i for i, p in enumerate(world.programs)}
    half = n // 2
    uids = [*range(half), *range(n_seen, min(len(personas), n_seen + n - half))]
    # 두 번에 나눔: 나눈 프로세스 안에서 LightGBM 을 부르면 멈출 수 있어서(fork 뒤 OpenMP), 점수는 부모가 매긴다
    with mp.get_context("fork").Pool(4) as pool:
        feats = pool.map(_features, uids, chunksize=4)
    _G["ml"] = {u: [model.predict(x[:, keep]) for x in xs] for u, xs in zip(uids, feats, strict=True)}
    del feats
    with mp.get_context("fork").Pool(4) as pool:
        parts = pool.map(_one, uids, chunksize=2)
    tot = {k: float(np.sum([p[k] for p in parts])) for k in parts[0]}
    rate = lambda a, b: round(a / b, 4) if b else None
    res = {"seniors": len(uids), "days": len(TEST_DAYS), "actual_picks": int(tot["actual"])}
    for v in VARIANTS:
        res[v] = {
            "hit_rate": rate(tot[f"{v}_hit"], tot["actual"]),
            "precision": rate(tot[f"{v}_hit"], tot[f"{v}_n"]),
            "keep": rate(tot[f"{v}_keep"], tot[f"{v}_n"]),  # 자동으로 넘어갔을 때 그대로 볼 확률 (평균)
            "slots_per_day": round(tot[f"{v}_n"] / len(uids) / len(TEST_DAYS), 1),
        }
    res["same_slots"] = rate(tot["same"], tot["engine_n"])
    log(f"하루표: { {v: res[v] for v in VARIANTS} }")
    return res
