"""개인화 원인 진단 (E-eval2b 후속, 엔진 동작 그대로): 엔진이 ①평소 채널(같은 칸 수)에 지는 이유를 숫자로 가른다.

엔진 파일은 읽기만 한다 (build_profile·score_program 을 그대로 부름). 여기서 만드는 '대체 순위'는 평가 안에서만 쓰는
가설 확인용이고, 하루표 규칙(장르 비율 상한·다양성·빈 시간 등)은 빼고 점수 순으로만 고른다 (시간 겹침만 피함).

가설
- H-A 시간대 습관: ①은 "그분이 실제로 TV 앞에 있는 시각"에서만 고른다. 엔진 점수의 시간대 항목(가중치 0.15)이 약해서
  안 보는 시각의 좋은 방송을 고르는가? → 엔진 점수 × 그 시각 켜짐 비율(on_ratio)로 다시 순위
- H-B 장르 노출 편향: 장르 추정이 '본 횟수'라 편성에 많이 나오는 장르가 부풀려지는가?
  → 본 횟수 ÷ 기대 횟수(그 시각에 나오던 방송 중 그 장르 비율의 합) = 노출 보정 장르 추정

대체 순위 (날마다 엔진 하루표의 방송 칸 수 N 만큼, 시간 겹치지 않게 점수 높은 순)
- S  엔진 점수만 (하루표 규칙 없이)       - S×on  엔진 점수 × 켜짐 비율 (H-A)
- Sx×on  노출 보정 장르로 다시 점수 × 켜짐 비율 (H-A + H-B)
- 본 시리즈: 기록에서 직접 고른 무게가 큰 시리즈부터 (시각 무시)

실행: cd backend && uv run python -m app.engine.offline_diag [--n 200] [--seed 0] [--workers 4]
"""

import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date

from ..models.db import Program, WatchLog
from .genres import genres_of
from .offline_eval import (
    EVAL_DAYS,
    MAIN_HISTORY,
    _mean,
    _table,
    build_db,
    history,
    num,
    pct,
    people,
    spearman,
    top2_overlap,
    usual_channel_ranked,
    watched_programs,
)
from .planner import build_plan
from .preference import Profile, _blend, _normalize, weigh_logs
from .scoring import score_program
from .service import load_inputs
from .sim import TYPES, make_schedule, make_senior, standard_genres

RANKERS = ("engine", "usual_trunc", "S", "S_on", "Sx_on", "series")
LABEL = {
    "engine": "엔진 하루표",
    "usual_trunc": "①자른 것",
    "S": "S 엔진 점수만",
    "S_on": "S×켜짐 (H-A)",
    "Sx_on": "노출보정 S×켜짐 (H-A+B)",
    "series": "본 시리즈 순",
}


# ───────── 장르 추정: 원래 vs 노출 보정 ─────────


def exposure_corrected_genre(
    logs: list[WatchLog], progs_by_day: dict[date, list[Program]], today: date
) -> dict:
    """본 횟수(엔진과 같은 반감기·신호 무게) ÷ 기대 횟수. 기대 = 그 기록 시각에 방송 중이던 것들 중 그 장르 비율.
    직접 고른(chosen) 기록만 (고를 때의 선택지가 의미 있음). 0~1 로 맞춤."""
    seen, expected = defaultdict(float), defaultdict(float)
    for w in weigh_logs(logs, today):
        if w.log.how_started != "chosen":
            continue
        airing = [
            p for p in progs_by_day.get(w.log.started_at.date(), []) if p.start <= w.log.started_at < p.end
        ]
        if not airing:
            continue
        for g in genres_of(w.log):
            seen[g] += w.weight
        for p in airing:
            for g in genres_of(p):
                expected[g] += w.weight / len(airing)
    return _normalize({g: seen[g] / expected[g] for g in seen if expected[g] > 0})


def raw_genre(logs: list[WatchLog], today: date) -> dict:
    """엔진 build_profile 의 장르 추정에서 첫날 관심사 섞기 전 부분 (본 횟수 × 무게)."""
    out = defaultdict(float)
    for w in weigh_logs(logs, today):
        for g in genres_of(w.log):
            out[g] += w.weight
    return _normalize(out)


# ───────── 대체 순위 ─────────


def pick_top(progs: list[Program], score, n: int) -> set[str]:
    """점수 높은 순으로 n 개, 시간이 겹치면 건너뜀 (같으면 이른 방송 → ID)."""
    chosen: list[Program] = []
    for p in sorted(progs, key=lambda p: (-score(p), p.start, p.id)):
        if len(chosen) >= n:
            break
        if score(p) <= 0 or any(p.start < c.end and c.start < p.end for c in chosen):
            continue
        chosen.append(p)
    return {p.id for p in chosen}


def series_weight(logs: list[WatchLog], today: date) -> dict[str, float]:
    out = defaultdict(float)
    for w in weigh_logs(logs, today):
        if w.log.how_started == "chosen":
            out[w.log.series_key] += w.weight
    return out


# ───────── 평가 ─────────


def _evaluate_chunk(chunk: list[tuple[str, int]]) -> list[dict]:
    schedule = make_schedule()
    by_day: dict[date, list[Program]] = defaultdict(list)
    for p in schedule:
        by_day[p.start.date()].append(p)
    sims = [make_senior(kind, s, schedule) for kind, s in chunk]
    session = build_db(sims, schedule, (MAIN_HISTORY,))
    genres = standard_genres()
    out = []
    for sim in sims:
        logs = history(sim, MAIN_HISTORY)
        truth = sim.taste.genres_on(22)
        today0 = EVAL_DAYS[0]
        raw, fixed = raw_genre(logs, today0), exposure_corrected_genre(logs, by_day, today0)
        row = {
            "kind": sim.kind,
            "raw_top2": top2_overlap(raw, truth),
            "fix_top2": top2_overlap(fixed, truth),
            "raw_corr": spearman(raw, truth, genres),
            "fix_corr": spearman(fixed, truth, genres),
            "hit": defaultdict(int),
            "planned": defaultdict(int),
            "actual": 0,
            "engine_in_on": [],  # 칸 중 켜짐 '중간' 이상 시각 비중
            "usual_trunc_in_on": [],
            "engine_on": [],  # 칸 시각의 평균 켜짐 비율
            "usual_trunc_on": [],
        }
        series = series_weight(logs, today0)
        for day in EVAL_DAYS:
            i = load_inputs(session, f"{sim.senior.id}@{MAIN_HISTORY}", day)
            plan = build_plan(
                i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels
            )
            engine = {e.program_id for e in plan.entries if isinstance(e.source, Program)}
            prof: Profile = i.profile
            seed_genres = {g: 1.0 for g in (sim.senior.seed_prefs or {}).get("genres") or []}
            # 엔진과 같은 비율로 첫날 관심사와 섞음 (장르 항목만 노출 보정으로 바꿈)
            fixed_prof = replace(prof, genre=_blend(fixed, seed_genres, prof.history_share))
            progs = by_day[day]
            plans = _plans(progs, prof, fixed_prof, series, logs, engine)
            actual = watched_programs(sim, by_day, day)
            row["actual"] += len(actual)
            for name, planned in plans.items():
                row["hit"][name] += len(planned & actual)
                row["planned"][name] += len(planned)
            ids = {p.id: p for p in progs}
            for name in ("engine", "usual_trunc"):
                if plans[name] and prof.on_ratio:
                    hours = [ids[pid].start.hour for pid in plans[name]]
                    row[f"{name}_in_on"].append(sum(prof.tier(h) != "낮음" for h in hours) / len(hours))
                    row[f"{name}_on"].append(sum(prof.on_ratio.get(h, 0.0) for h in hours) / len(hours))
        out.append(row)
    session.close()
    return out


def _plans(progs, prof, fixed_prof, series, logs, engine) -> dict[str, set[str]]:
    n = len(engine)

    def on(p: Program) -> float:
        return prof.on_ratio.get(p.start.hour, 0.0) if prof.on_ratio else 1.0

    return {
        "engine": engine,
        "usual_trunc": set(usual_channel_ranked(logs, progs)[:n]),
        "S": pick_top(progs, lambda p: score_program(p, prof, []).score, n),
        "S_on": pick_top(progs, lambda p: score_program(p, prof, []).score * on(p), n),
        "Sx_on": pick_top(progs, lambda p: score_program(p, fixed_prof, []).score * on(p), n),
        "series": pick_top(progs, lambda p: series.get(p.series_key, 0.0), n),
    }


def run(n: int, seed: int, workers: int | None) -> list[dict]:
    who = people(n, seed)
    workers = max(1, min(workers or os.cpu_count() or 1, len(who)))
    chunks = [who[i::workers] for i in range(workers)]
    if workers == 1:
        return _evaluate_chunk(who)
    with ProcessPoolExecutor(workers) as pool:
        return [r for part in pool.map(_evaluate_chunk, chunks) for r in part]


def summarize(rows: list[dict]) -> dict[str, dict]:
    groups = defaultdict(list)
    for r in rows:
        groups[r["kind"]].append(r)
        groups["전체"].append(r)
    order = [*TYPES, "전체"]
    out = {}
    for kind in order:
        rs = groups[kind]
        s = {"n": len(rs)}
        for name in RANKERS:
            s[f"hit_{name}"] = _mean(r["hit"][name] / r["actual"] if r["actual"] else None for r in rs)
            s[f"prec_{name}"] = _mean(
                r["hit"][name] / r["planned"][name] if r["planned"][name] else None for r in rs
            )
        for key in ("raw_top2", "fix_top2", "raw_corr", "fix_corr"):
            s[key] = _mean(r[key] for r in rs)
        for key in ("engine_in_on", "usual_trunc_in_on", "engine_on", "usual_trunc_on"):
            s[key] = _mean(_mean(r[key]) for r in rs)
        out[kind] = s
    return out


def report(summary: dict) -> list[str]:
    rows = [
        [k, *(f"{pct(s[f'hit_{r}'])} / {pct(s[f'prec_{r}'])}" for r in RANKERS)] for k, s in summary.items()
    ]
    lines = ["### 같은 칸 수 대체 순위 (적중 / 정밀)", *_table(["유형", *(LABEL[r] for r in RANKERS)], rows)]
    keys = ("engine_in_on", "usual_trunc_in_on", "engine_on", "usual_trunc_on")
    rows = [[k, *(pct(s[key]) for key in keys)] for k, s in summary.items()]
    header = [
        "유형",
        "엔진: 켜짐 중간 이상 비중",
        "①자른 것: 중간 이상",
        "엔진: 평균 켜짐 비율",
        "①자른 것: 평균 켜짐",
    ]
    lines += ["", "### H-A: 칸 시각의 TV 켜짐", *_table(header, rows)]
    rows = [
        [k, pct(s["raw_top2"]), pct(s["fix_top2"]), num(s["raw_corr"]), num(s["fix_corr"])]
        for k, s in summary.items()
    ]
    lines += [
        "",
        "### H-B: 장르 추정 (첫날 관심사 섞기 전, 기록만)",
        *_table(["유형", "원래 상위2", "노출보정 상위2", "원래 순위상관", "노출보정 순위상관"], rows),
    ]
    return lines


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]

    def value(name: str, default: str) -> str:
        return args[args.index(name) + 1] if name in args else default

    n, seed = int(value("--n", "200")), int(value("--seed", "0"))
    workers = int(value("--workers", "0")) or None
    print(f"가상 어르신 {n}명 (seed {seed}, 충성도 높음), 기록 21일 → 22~28일")
    print("\n".join(report(summarize(run(n, seed, workers)))))


if __name__ == "__main__":
    main()
