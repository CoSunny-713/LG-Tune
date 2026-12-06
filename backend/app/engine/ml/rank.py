"""순위 모델 학습 + 숨기고 맞히기 (D95).

문제: 어르신이 TV 를 직접 골라 본 순간마다, 그 시각 방송 중이던 것들(채널 200개쯤)을 줄 세워서 실제로 고른 방송이 몇 등인가.
- 학습: 3~9일째 선택 (특징은 그날 전까지 기록만), 10일째로 멈출 때를 정함
- 시험: 11~14일째 선택 (특징은 10일째까지 기록만 — 뒤 4일은 통째로 숨김)
- 어르신도 나눔: 학습에 쓴 분 / 학습 때 한 번도 안 본 분 (새 집에 설치했을 때)
- 비교: 무작위 · 인기 채널 · 평소 채널 · 지금 엔진 점수 · LightGBM · (선택) 순서 모델 · 천장(숨긴 취향을 다 알 때)

실행: uv run --group ml python -m app.engine.ml.rank --db <팀 편성표.db> [--n 800] [--plain] [--deep] [--plan 150]
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import sys
import time
from dataclasses import dataclass

import numpy as np

from .. import config
from ..preference import build_profile
from ..scoring import score_program
from . import features as F
from .split import TEST_CUTOFF, TEST_DAYS, TRAIN_DAYS, VAL_DAY
from .split import G as _G
from .world import (
    Persona,
    World,
    build_world,
    make_personas,
    picks,
    rows_from_db,
    rows_from_snapshot,
    watch_logs,
)

NEG = 40  # 학습 때 한 선택마다 뽑는 '안 고른 방송' 수
KS = (1, 5, 10)
CHANNEL_WEIGHTS = (0.1, 0.2, 0.3)  # 엔진에 넣어 볼 '자주 보는 채널' 무게


@dataclass
class TestSet:
    x: np.ndarray  # (줄, 특징)
    ch_like: np.ndarray  # 줄 → 엔진 취향표의 '그 채널을 골라 본 정도' (Profile.channel, 0~1)
    cand: np.ndarray  # 줄 → 방송 번호
    off: np.ndarray  # 선택 → 줄 시작 (길이 = 선택 수 + 1)
    pos: np.ndarray  # 선택 → 그 안에서 실제 고른 줄
    uid: np.ndarray
    day: np.ndarray
    t: np.ndarray
    true: np.ndarray  # (선택, 2) 숨긴 것을 다 알 때: 더 높은 후보 수, 같은 후보 수
    taste: np.ndarray  # 취향·습관만 알 때


def engine_scorer(world: World, ps: Persona, cutoff: int):
    """지금 엔진 점수: 엔진의 취향 추정(build_profile) + 점수식(score_program) 그대로."""
    past = {
        int(i)
        for e in ps.events
        if e.d < cutoff and e.how == "chosen"
        for i in world.airing(e.d, e.t, 0.01)  # 장르 노출 보정용 (service.past_programs 와 같은 뜻)
    }
    profile = build_profile(
        watch_logs(world, ps, cutoff),
        ps.senior,
        world.days[cutoff],
        None,
        [world.programs[i] for i in sorted(past)],
    )
    cache: dict[int, float] = {}

    def score(idx: np.ndarray) -> np.ndarray:
        out = np.empty(len(idx), dtype=np.float32)
        was, config.CHANNEL_WEIGHT = (
            config.CHANNEL_WEIGHT,
            0.0,
        )  # 비교 기준 = 채널 항목을 끈 엔진 (켠 것은 따로 잼)
        try:
            for j, i in enumerate(idx):
                i = int(i)
                if i not in cache:
                    cache[i] = score_program(world.programs[i], profile, []).score
                out[j] = cache[i]
        finally:
            config.CHANNEL_WEIGHT = was
        return out

    return score, profile


def _user_rows(uid: int) -> dict:
    world, ps, lg = _G["world"], _G["personas"][uid], _G["logs"][uid]
    rng = np.random.default_rng([_G["seed"], 11, uid])
    by_day: dict[int, list] = {}
    for e in picks(ps):
        by_day.setdefault(e.d, []).append(e)
    keys = ("tx", "ty", "tg", "vx", "vy", "vg", "ex", "ec", "en", "ep", "em", "eh")
    out: dict[str, list] = {k: [] for k in keys}
    if uid in _G["seen"]:
        for d in [*TRAIN_DAYS, VAL_DAY]:
            if not by_day.get(d):
                continue
            crowd = _G["crowd"][d]
            st = F.make_state(world, lg, d)
            cf, (eng, _) = F.crowd_taste(st, crowd), engine_scorer(world, ps, d)
            kx, ky, kg = ("vx", "vy", "vg") if d == VAL_DAY else ("tx", "ty", "tg")
            for e in by_day[d]:
                cand = world.airing(d, e.t)
                neg = cand[cand != e.p]
                if len(neg) > NEG:
                    neg = rng.choice(neg, size=NEG, replace=False)
                # 고른 방송을 늘 첫 줄에 두면, 점수가 같을 때 채점이 첫 줄 편을 들어 부풀려짐 → 섞음
                idx = rng.permutation(np.concatenate([[e.p], neg]).astype(np.int32))
                out[kx].append(F.rows(world, st, crowd, cf, idx, e.t, d, eng(idx)))
                out[ky].append((idx == e.p).astype(np.int8))
                out[kg].append(len(idx))
    crowd = _G["crowd"][TEST_CUTOFF]
    st = F.make_state(world, lg, TEST_CUTOFF)
    cf, (eng, profile) = F.crowd_taste(st, crowd), engine_scorer(world, ps, TEST_CUTOFF)
    liked_ch = np.asarray([profile.channel.get(c, 0.0) for c in world.channels], dtype=np.float32)
    for d in TEST_DAYS:
        for e in by_day.get(d, []):
            cand = world.airing(d, e.t)
            out["eh"].append(liked_ch[world.ch[cand]])
            out["ex"].append(F.rows(world, st, crowd, cf, cand, e.t, d, eng(cand)))
            out["ec"].append(cand)
            out["en"].append(len(cand))
            out["ep"].append(int(np.flatnonzero(cand == e.p)[0]))
            out["em"].append((uid, d, e.t, *e.true, *e.taste))
    return out


def setup(world: World, personas: list[Persona], seen: set[int], seed: int) -> None:
    logs = [F.Logs.of(p) for p in personas]
    seen_logs = [logs[u] for u in sorted(seen)]
    _G.update(world=world, personas=personas, logs=logs, seen=seen, seed=seed)
    _G["crowd"] = {d: F.make_crowd(world, seen_logs, d) for d in [*TRAIN_DAYS, VAL_DAY, TEST_CUTOFF]}


def build_dataset(workers: int = 4):
    n = len(_G["personas"])
    if workers > 1:
        with mp.get_context("fork").Pool(workers) as pool:
            parts = pool.map(_user_rows, range(n), chunksize=8)
    else:
        parts = [_user_rows(u) for u in range(n)]
    cat = lambda k: (
        np.concatenate([a for p in parts for a in p[k]]) if any(p[k] for p in parts) else np.zeros(0)
    )
    flat = lambda k: [a for p in parts for a in p[k]]
    train = (cat("tx"), cat("ty"), np.asarray(flat("tg")))
    val = (cat("vx"), cat("vy"), np.asarray(flat("vg")))
    meta = np.asarray(flat("em"), dtype=np.float64)
    test = TestSet(
        x=cat("ex"),
        ch_like=cat("eh").astype(np.float32),
        cand=cat("ec").astype(np.int32),
        off=np.r_[0, np.cumsum(flat("en"))].astype(np.int64),
        pos=np.asarray(flat("ep"), dtype=np.int64),
        uid=meta[:, 0].astype(np.int32),
        day=meta[:, 1].astype(np.int32),
        t=meta[:, 2],
        true=meta[:, 3:5].astype(np.int32),
        taste=meta[:, 5:7].astype(np.int32),
    )
    return train, val, test


def train_lgbm(train, val, seed: int = 0, drop: tuple[int, ...] = ()):
    import lightgbm as lgb

    keep = [i for i in range(F.N) if i not in drop]
    names = [f"f{i}" for i in keep]
    cat = [names[keep.index(F.GENRE)]] if F.GENRE in keep else []
    ds = lambda part: lgb.Dataset(
        part[0][:, keep],
        label=part[1],
        group=part[2],
        feature_name=names,
        categorical_feature=cat,
        free_raw_data=False,
    )
    dtrain = ds(train)
    params = {
        "objective": "lambdarank",
        "metric": "ndcg",
        "ndcg_eval_at": [5],
        "learning_rate": 0.05,
        "num_leaves": 31,
        "min_data_in_leaf": 40,
        "feature_fraction": 0.8,
        "bagging_fraction": 0.8,
        "bagging_freq": 1,
        "lambda_l2": 5.0,
        "seed": seed,
        "num_threads": 4,
        "verbose": -1,
    }
    model = lgb.train(
        params,
        dtrain,
        num_boost_round=800,
        valid_sets=[lgb.Dataset(val[0][:, keep], label=val[1], group=val[2], reference=dtrain)],
        callbacks=[lgb.early_stopping(60, verbose=False)],
    )
    return model, keep


# ───────── 채점 ─────────


def hit_table(test: TestSet, score: np.ndarray, mask: np.ndarray | None = None) -> dict[str, float]:
    """실제 고른 방송이 k 등 안에 든 비율 (점수가 같으면 공평하게 나눔) + 평균 역순위."""
    hits, mrr, n = {k: 0.0 for k in KS}, 0.0, 0
    for e in range(len(test.pos)):
        if mask is not None and not mask[e]:
            continue
        s = score[test.off[e] : test.off[e + 1]]
        sp = s[test.pos[e]]
        higher, ties = int((s > sp).sum()), int((s == sp).sum())
        for k in KS:
            hits[k] += min(max(k - higher, 0), ties) / ties
        mrr += 1.0 / (higher + (ties + 1) / 2)
        n += 1
    return {**{f"hit{k}": hits[k] / max(n, 1) for k in KS}, "mrr": mrr / max(n, 1), "n": n}


def ceiling_table(hi_ties: np.ndarray, mask: np.ndarray | None = None) -> dict[str, float]:
    """천장: 가상 어르신이 실제로 쓴 확률로 줄 세웠을 때 (확률이 같으면 hit_table 처럼 공평하게 나눔)."""
    x = hi_ties if mask is None else hi_ties[mask]
    hi, ties = x[:, 0].astype(float), x[:, 1].astype(float)
    hit = {f"hit{k}": float((np.clip(k - hi, 0, ties) / ties).mean()) for k in KS}
    return {**hit, "mrr": float((1.0 / (hi + (ties + 1) / 2)).mean()), "n": len(x)}


def baselines(test: TestSet, seed: int = 0) -> dict[str, np.ndarray]:
    x = test.x
    return {
        "무작위": np.random.default_rng(seed).random(len(x)).astype(np.float32),
        "인기 채널 (모두 같은 순서)": x[:, 15] + 0.01 * x[:, 14],
        "평소 채널 (그분이 그 시각에 켜던 채널)": x[:, 7] + 0.01 * x[:, 5] + 1e-4 * x[:, 14],
        "엔진 점수 (자주 보는 채널 끔)": x[:, F.ENGINE],
        # 엔진의 '자주 보는 채널' 항목 (D96, config.CHANNEL_WEIGHT): scoring._score 와 같은 식
        **{
            f"엔진 점수 + 자주 보는 채널 (무게 {cw})": (1 - cw) * x[:, F.ENGINE] + cw * test.ch_like
            for cw in CHANNEL_WEIGHTS
        },
    }


def evaluate(test: TestSet, scores: dict[str, np.ndarray], seen: set[int]) -> dict[str, dict]:
    is_seen = np.isin(test.uid, sorted(seen))
    groups = {"학습에 쓴 분": is_seen, "처음 보는 분": ~is_seen, "전체": None}
    out: dict[str, dict] = {}
    for name, s in scores.items():
        out[name] = {g: hit_table(test, s, m) for g, m in groups.items()}
    out["천장 ① 취향·습관을 다 알 때"] = {g: ceiling_table(test.taste, m) for g, m in groups.items()}
    out["천장 ② 그날 기분까지 알 때"] = {g: ceiling_table(test.true, m) for g, m in groups.items()}
    return out


def to_markdown(res: dict[str, dict], group: str) -> str:
    lines = ["| 방식 | 1등으로 맞힘 | 5등 안 | 10등 안 |", "|---|---|---|---|"]
    for name, by in res.items():
        r = by[group]
        lines.append(f"| {name} | {r['hit1']:.1%} | {r['hit5']:.1%} | {r['hit10']:.1%} |")
    return "\n".join(lines)


def run(args) -> dict:
    t0 = time.time()
    log = lambda *a: print(f"[{time.time() - t0:5.0f}s]", *a, file=sys.stderr, flush=True)
    src, numbers = rows_from_db(args.db) if args.db else rows_from_snapshot()
    world = build_world(src, numbers)
    personas = make_personas(world, args.n, args.seed, hidden=not args.plain)
    n_seen = round(args.n * (1 - args.unseen))
    seen = set(range(n_seen))
    log(f"세계: 채널 {len(world.channels)} · 방송 {len(world.programs)} · 어르신 {args.n} (학습 {n_seen})")
    setup(world, personas, seen, args.seed)
    train, val, test = build_dataset(args.workers)
    log(
        f"자료: 학습 {len(train[2])}선택·{len(train[1])}줄, 멈춤 확인 {len(val[2])}선택, 시험 {len(test.pos)}선택·{len(test.x)}줄"
    )
    scores = baselines(test, args.seed)
    model, keep = train_lgbm(train, val, args.seed)
    scores["LightGBM 순위 모델"] = model.predict(test.x[:, keep]).astype(np.float32)
    solo, keep2 = train_lgbm(train, val, args.seed, drop=(F.ENGINE,))
    scores["LightGBM (엔진 점수 빼고)"] = solo.predict(test.x[:, keep2]).astype(np.float32)
    log(f"LightGBM 학습 끝 (나무 {model.best_iteration}개)")
    if args.deep:
        from .sasrec import run as sasrec_run

        scores["순서 모델 (SASRec, 딥러닝)"] = sasrec_run(world, _G["logs"], seen, test, args.seed, log)
    res = evaluate(test, scores, seen)
    gain = model.feature_importance("gain")
    top = sorted(zip(gain / gain.sum(), [F.NAMES[i] for i in keep], strict=True), reverse=True)[:10]
    out = {
        "world": {
            "hidden": not args.plain,
            "channels": len(world.channels),
            "programs": len(world.programs),
            "seniors": args.n,
            "seen": n_seen,
            "candidates_per_pick": float(len(test.x) / max(len(test.pos), 1)),
            "train_picks": len(train[2]),
            "test_picks": len(test.pos),
        },
        "result": res,
        "importance": [(name, round(float(g), 4)) for g, name in top],
        "trees": int(model.best_iteration),
    }
    if args.plan:
        from .plan_eval import run as plan_run

        out["plan"] = plan_run(world, personas, model, keep, args.plan, n_seen, log)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="팀 수집 편성표 SQLite. 없으면 저장소 스냅샷(26채널)")
    ap.add_argument("--n", type=int, default=800)
    ap.add_argument("--unseen", type=float, default=0.25, help="학습에 안 쓰는 어르신 비율")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--plain", action="store_true", help="숨긴 요인 없이 (장르·시리즈·출연자 취향만)")
    ap.add_argument("--deep", action="store_true", help="순서 모델(SASRec)도 비교 (torch 필요)")
    ap.add_argument("--plan", type=int, default=0, help="하루표에 꽂아 보는 어르신 수 (0 = 안 함)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    out = run(args)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    for group in ("학습에 쓴 분", "처음 보는 분"):
        print(f"\n### {group}\n" + to_markdown(out["result"], group))
    print("\n특징 기여 상위:", ", ".join(f"{n} {g:.0%}" for n, g in out["importance"]))
    if "plan" in out:
        print("\n하루표 적중:", json.dumps(out["plan"], ensure_ascii=False))


if __name__ == "__main__":
    main()
