"""천장 재기 (진단): 숨긴 진짜 취향·행동을 다 아는 '정답 엔진'이 같은 지표(같은 칸 수 적중률)에서 몇 % 나오나.

- 정답 엔진: 그날 하루를 시뮬레이터로 M번 다시 돌려(같은 취향·행동, 다른 난수) 방송마다 '직접 골라 5분 이상 볼 확률'을 잼
  → 겹치지 않게 확률 합이 가장 큰 K칸 (K = 그날 엔진 칸 수). 평가는 엔진과 똑같이 실제 그날 시청으로
- '겹침 허용 상한' = 겹쳐도 확률 상위 K개 (하루표로는 불가능한 이론 상한)
- 실행: uv run python -m app.engine.offline_ceiling [--n 60] [--m 200] [--epg real]
"""

import argparse
import os
import random
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from ..models.db import Program
from . import config
from .offline_eval import EVAL_DAYS, build_db, engine_plan, people, watched_programs
from .selection import Candidate, select_best
from .sim import TYPES, make_senior, schedule_for, simulate_logs


def chosen_prob(sim, progs: list[Program], m: int, salt: str) -> dict[str, float]:
    count: dict[str, int] = defaultdict(int)
    for k in range(m):
        rng = random.Random(f"ceil-{salt}-{k}")
        logs = simulate_logs(sim, progs, rng)
        seen = set()
        for log in logs:
            if log.how_started != "chosen" or log.watched_min < config.MIN_WATCH_MIN:
                continue
            p = next(
                (p for p in progs if p.channel_id == log.channel_id and p.start <= log.started_at < p.end),
                None,
            )
            if p is not None:
                seen.add(p.id)
        for pid in seen:
            count[pid] += 1
    return {pid: c / m for pid, c in count.items()}


def _min(p: Program) -> float:
    return (p.end - p.start).total_seconds() / 60


def best_k(progs: list[Program], prob: dict[str, float], k: int) -> set[str]:
    """겹치지 않는 방송 k개로 확률 합 최대 (구간 스케줄링 DP)."""
    cand = sorted((p for p in progs if prob.get(p.id, 0) > 0), key=lambda p: p.end)
    n = len(cand)
    import bisect

    ends = [p.end for p in cand]
    prev = [bisect.bisect_right(ends, cand[i].start) for i in range(n)]  # cand[:prev[i]] 는 i 와 안 겹침
    neg = float("-inf")
    dp = [[0.0] * (k + 1) for _ in range(n + 1)]
    for j in range(1, k + 1):
        dp[0][j] = neg
    for i in range(1, n + 1):
        p = cand[i - 1]
        for j in range(k + 1):
            best = dp[i - 1][j]
            if j and dp[prev[i - 1]][j - 1] != neg:
                best = max(best, dp[prev[i - 1]][j - 1] + prob[p.id])
            dp[i][j] = best
    j = max(range(k + 1), key=lambda x: dp[n][x])
    out, i = set(), n
    while i > 0 and j > 0:
        p = cand[i - 1]
        if dp[i][j] == dp[i - 1][j]:
            i -= 1
        else:
            out.add(p.id)
            i, j = prev[i - 1], j - 1
    return out


def _chunk(who, m, epg):
    schedule = schedule_for(epg)
    sims = [make_senior(kind, s, schedule) for kind, s in who]
    session = build_db(sims, schedule, (21,), epg)
    by_day = defaultdict(list)
    for p in schedule:
        by_day[p.start.date()].append(p)
    rows = []
    for sim in sims:
        acc = defaultdict(lambda: [0, 0, 0])  # 방식 → [hits, actual, planned]
        for day in EVAL_DAYS:
            progs = by_day[day]
            actual = watched_programs(sim, by_day, day)
            planned, _ = engine_plan(session, f"{sim.senior.id}@21", day)
            k = max(1, len(planned))
            byid = {p.id: p for p in progs}
            minutes = sum(_min(byid[x]) for x in planned if x in byid)
            prob = chosen_prob(sim, progs, m, f"{sim.senior.id}-{day}")
            cands = [Candidate(p.id, p.start, p.end, 1.0, expect=prob[p.id]) for p in progs if prob.get(p.id)]
            plans = {
                "엔진": planned,
                "정답엔진(겹침X)": best_k(progs, prob, k),
                "겹침허용 상한": set(sorted(prob, key=lambda x: -prob[x])[:k]),
                "정답엔진(같은 분)": {c.key for c in select_best(cands, minutes)},
            }
            exp_actual = sum(prob.values())
            acc["분/일 엔진"][0] += minutes
            acc["분/일 정답엔진(겹침X)"][0] += sum(_min(byid[x]) for x in plans["정답엔진(겹침X)"])
            for name, plan in plans.items():
                a = acc[name]
                a[0] += len(plan & actual)
                a[1] += len(actual)
                a[2] += len(plan)
            e = acc["기대값(정답엔진)"]
            e[0] += sum(prob[x] for x in plans["정답엔진(겹침X)"])
            e[1] += exp_actual
            e[2] += k
        rows.append((sim.kind, {n: tuple(v) for n, v in acc.items()}))
    session.close()
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--m", type=int, default=200)
    ap.add_argument("--epg", default="real")
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    a = ap.parse_args()
    who = people(a.n, 0)
    chunks = [who[i :: a.workers] for i in range(a.workers)]
    with ProcessPoolExecutor(a.workers) as pool:
        rows = [r for part in pool.map(_chunk, chunks, [a.m] * a.workers, [a.epg] * a.workers) for r in part]
    names = ["엔진", "정답엔진(같은 분)", "정답엔진(겹침X)", "겹침허용 상한", "기대값(정답엔진)"]
    print("| 유형 | " + " | ".join(names) + " | 엔진 분/일 | 정답엔진(겹침X) 분/일 |")
    print("|---" * (len(names) + 3) + "|")
    for kind in [*TYPES, "전체"]:
        rs = [r for k, r in rows if kind in (k, "전체")]
        cells = []
        for n in names:
            vals = [r[n][0] / r[n][1] for r in rs if r[n][1]]
            cells.append(f"{sum(vals) / len(vals):.0%}" if vals else "-")
        mins = [
            sum(r[n][0] for r in rs) / len(rs) / len(EVAL_DAYS)
            for n in ("분/일 엔진", "분/일 정답엔진(겹침X)")
        ]
        print(f"| {kind} | " + " | ".join(cells) + f" | {mins[0]:.0f} | {mins[1]:.0f} |")


if __name__ == "__main__":
    main()
