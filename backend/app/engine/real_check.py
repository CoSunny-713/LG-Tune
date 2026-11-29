"""실제 편성표(U+tv 4일 스냅샷)로 기준표 점검: 반드시(M1~M9)·목표(S) 판정 + S5·S6 실패 갈래.

공통 샘플 92편 대신 실제 편성 하루 600편 안팎에서도 규칙이 지켜지는지 본다 (테스트·compare 는 그대로 샘플).
- 가상 어르신(sim.py, 실제 편성으로 만든 21일 기록) × 22~28일 = 하루표 n×7개. 하루표 API 와 같은 길(service.load_inputs)
- 고정 사례 22명(tests/test_engine_quality.PERSONAS)의 어르신·기록·규칙 × 실제 편성 4일 (사례 전용 편성은 실제 편성으로 바꿈)
- S5·S6 실패는 goal_report 의 갈래로 나눔. 진짜 실패 = S6 C·E·F·F2 / S5 다양성·그 밖
실행: cd backend && uv run python -m app.engine.real_check [--n 300] [--seed 0] [--workers 4]
"""

import os
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta

from .offline_eval import EVAL_DAYS, build_db, people
from .planner import wake_and_sleep
from .preference import build_profile
from .quality import check_plan
from .rules import RuleSet
from .service import load_inputs
from .sim import FIRST_DAY, make_senior, real_schedule

MUST = ["M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9"]
GOALS = ["S1", "S2", "S3", "S9", "S10", "S8", "S4", "S5", "S6"]
REAL6, REAL5 = {"C", "E", "F", "F2"}, {"div", "etc"}
PERSONA_DAYS = [FIRST_DAY + timedelta(days=d) for d in range(4)]  # 스냅샷 4일 한 바퀴


def _tally(out: dict, name: str, case: dict, plan, report, profile, rules, wake, sleep) -> None:
    from .goal_report import classify_s5, classify_s6

    out["n"] += 1
    bad = [c for c in MUST if c in report.must and not report.must[c].ok]
    for c in bad:
        out["must"][c] += 1
    if bad:
        out["must_cases"].append(
            f"{name} {case['day']}: " + ", ".join(f"{c} {report.must[c].detail}" for c in bad)
        )
    for c in GOALS:
        ok = report.goals[c].ok if c in report.goals else None
        out["goals"][(c, "na" if ok is None else "ok" if ok else "fail")] += 1
    if report.goals["S6"].ok is False:
        out["s6"][classify_s6(case, plan, profile, rules, wake, sleep)] += 1
    if report.goals["S5"].ok is False:
        out["s5"][classify_s5(case, plan, profile, rules, wake, sleep)] += 1


def _empty() -> dict:
    return {"n": 0, "must": Counter(), "goals": Counter(), "s6": Counter(), "s5": Counter(), "must_cases": []}


def _sims_chunk(chunk: list[tuple[str, int]]) -> dict:
    schedule = real_schedule()
    sims = [make_senior(kind, s, schedule) for kind, s in chunk]
    session = build_db(sims, schedule, (21,), epg="real")
    out = _empty()
    for sim in sims:
        sid = f"{sim.senior.id}@21"
        for day in EVAL_DAYS:
            i = load_inputs(session, sid, day)
            plan, report = check_plan(
                i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels
            )
            case = {
                "programs": i.programs,
                "lgs": i.lg_contents,
                "senior": i.senior,
                "rules": [],
                "day": day,
                "numbered": i.numbered_channels,
            }
            wake, sleep = wake_and_sleep(i.senior, day)
            _tally(out, sid, case, plan, report, i.profile, i.rules, wake, sleep)
    session.close()
    return out


def _personas() -> dict:
    from tests.test_engine_quality import PERSONAS

    schedule = real_schedule(days=len(PERSONA_DAYS))
    session = build_db([], schedule, (21,), epg="real")
    from sqlalchemy import select

    from ..models.db import Channel, LgContent

    lgs_all = list(session.scalars(select(LgContent).order_by(LgContent.id)))
    numbered = {c.id for c in session.scalars(select(Channel)) if c.number is not None}
    session.close()
    out = _empty()
    for name, p in PERSONAS.items():
        for day in PERSONA_DAYS:
            progs = [x for x in schedule if x.start.date() == day]
            lgs = p.get("lgs", lgs_all)
            profile = build_profile(p["logs"], p["s"], day, p["rules"])
            rules = RuleSet(p["rules"], day, p["s"].wake_time)
            plan, report = check_plan(progs, lgs, p["s"], profile, rules, day, numbered)
            case = {"programs": progs, "lgs": lgs, "senior": p["s"], "rules": p["rules"], "day": day}
            case["numbered"] = numbered
            wake, sleep = wake_and_sleep(p["s"], day)
            _tally(out, name, case, plan, report, profile, rules, wake, sleep)
    return out


def _merge(parts: list[dict]) -> dict:
    out = _empty()
    for part in parts:
        out["n"] += part["n"]
        for key in ("must", "goals", "s6", "s5"):
            out[key].update(part[key])
        out["must_cases"] += part["must_cases"]
    return out


def run(n: int = 300, seed: int = 0, workers: int | None = None) -> dict:
    who = people(n, seed)
    workers = max(1, min(workers or os.cpu_count() or 1, len(who)))
    chunks = [who[i::workers] for i in range(workers)]
    with ProcessPoolExecutor(workers) as pool:
        persona = pool.submit(_personas)
        sims = _merge(list(pool.map(_sims_chunk, chunks)))
        return {"sims": sims, "personas": persona.result()}


def table(name: str, r: dict) -> list[str]:
    n = r["n"]
    pct = lambda k: f"{k} ({k / n:.1%})" if n else str(k)
    must_bad = sum(r["must"].values())
    lines = [f"### {name}: 하루표 {n}개", "", f"반드시(M1~M9) 위반: {must_bad}건"]
    lines += [f"- {c} {k}건" for c, k in r["must"].items() if k]
    lines += [f"  - {x}" for x in r["must_cases"][:10]]
    lines += ["", "| 목표 | ✔ | ✘ | 해당 없음 |", "|---|---|---|---|"]
    for c in GOALS:
        g = r["goals"]
        lines.append(f"| {c} | {g[(c, 'ok')]} | {pct(g[(c, 'fail')])} | {g[(c, 'na')]} |")
    real6 = sum(k for c, k in r["s6"].items() if c in REAL6)
    real5 = sum(k for c, k in r["s5"].items() if c in REAL5)
    lines += [
        "",
        "S6 실패 갈래: " + (", ".join(f"{c} {k}" for c, k in sorted(r["s6"].items())) or "없음"),
        "S5 실패 갈래: " + (", ".join(f"{c} {k}" for c, k in sorted(r["s5"].items())) or "없음"),
        f"진짜 실패율: S6 {pct(real6)} / S5 {pct(real5)}",
    ]
    return lines


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]

    def value(name: str, default: str) -> str:
        return args[args.index(name) + 1] if name in args else default

    res = run(int(value("--n", "300")), int(value("--seed", "0")), int(value("--workers", "0")) or None)
    print("\n".join(["## 실제 편성표 기준표 점검", "", *table("가상 어르신 × 22~28일", res["sims"])]))
    print("\n".join(["", *table("고정 사례 22명 × 실제 편성 4일", res["personas"])]))


if __name__ == "__main__":
    main()
