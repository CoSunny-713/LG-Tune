"""ZONE 이 취향을 따라가나 (가상 어르신 평가, 12/8 사용자 "시니어 취향이 변함에 따라 ZONE 도 맞게 바뀌는지 체크").

하루표 평가(offline_eval)와 같은 시뮬레이터(sim.simulate_logs: 숨긴 진짜 취향 → 시청 기록)와 같은 엔진 경로
(service.load_inputs → zone.build_zone_plan, 화면 API 와 같은 함수)를 쓴다. 엔진은 진짜 취향을 모르고, n일째 아침에
그 전날까지의 기록 + 첫날 관심사(처음 취향 상위 2개)만 받는다.

사람: ZONE 안 세부 취향이 뚜렷한 시나리오 7가지 (클래식·트로트 애호, 배구·농구 팬, 요리·여행, 그리고 15일째에
취향이 바뀌는 클래식→트로트·배구→농구). sim 의 기본 유형(TYPES)은 장르가 표준 장르로만 있어 ZONE 안 세부(트로트 vs 클래식)를
가를 수 없어서 따로 둠. 같은 시나리오를 seed 만 바꿔 여러 명 (습관·하루 시청량·우연 시청이 다름).

재는 것:
- ZONE 안 비율: 그분이 그날 가장 좋아하는 세부 장르(예: 음악 ZONE 의 클래식)가 ZONE 편성 분에서 차지하는 비율,
  괄호는 그 ZONE 에 들 수 있던 오늘 방송 전체에서의 비율 (= 취향을 안 볼 때 기대값)
- 1위 적중: '나의 ZONE' 자동 순서(고른 칸 점수의 분 가중 평균, zone_shelf.fill_of 와 같은 계산) 1위가
  진짜 취향 무게 합이 가장 큰 ZONE 인가
- 따라가기: 바뀌는 사람은 15일째부터 정답이 새 취향. 18·22·28일째에 ZONE 안 비율이 새 취향 쪽으로 옮겨 가나

편성: 기본은 실제 편성표 스냅샷(U+ 21채널 4일 돌려 씀) — 샘플 편성은 음악이 트로트뿐이라 세부를 못 가름.
실행: cd backend && uv run python -m app.engine.zone_eval [--n 5] [--seed 0] [--epg real|sample]
"""

import argparse
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sqlalchemy.orm import Session

from ..models.db import Program, Senior
from . import config
from .offline_eval import _copy_log, _copy_senior, _engine, pct
from .service import load_inputs
from .sim import (
    FIRST_DAY,
    HABITS,
    SHIFT_DAY,
    WAKE_SLEEP,
    Behavior,
    SimSenior,
    TrueTaste,
    day_no,
    schedule_for,
    simulate_logs,
)
from .zone import ZoneTopic, build_zone_plan, category_topic, usable_programs

EVAL_DAYS = (8, 14, 15, 18, 22, 28)  # 몇째 날 아침에 재나 (그 전날까지 기록)

# (이름, 처음 취향, 15일째부터 취향 또는 None). 장르 이름은 편성표 장르 그대로 (트로트·클래식·배구 …)
SCENARIOS: list[tuple[str, dict[str, float], dict[str, float] | None]] = [
    ("클래식 애호", {"클래식": 0.35, "오페라": 0.15, "다큐": 0.25, "뉴스": 0.25}, None),
    ("트로트 애호", {"트로트": 0.45, "가요": 0.2, "뉴스": 0.2, "드라마": 0.15}, None),
    ("배구 팬", {"배구": 0.45, "뉴스": 0.3, "드라마": 0.25}, None),
    ("농구 팬", {"농구": 0.45, "뉴스": 0.3, "예능": 0.25}, None),
    ("요리·여행", {"요리": 0.35, "여행": 0.35, "다큐": 0.3}, None),
    (
        "클래식→트로트",
        {"클래식": 0.35, "오페라": 0.15, "다큐": 0.25, "뉴스": 0.25},
        {"트로트": 0.45, "가요": 0.2, "뉴스": 0.2, "드라마": 0.15},
    ),
    ("배구→농구", {"배구": 0.45, "뉴스": 0.3, "드라마": 0.25}, {"농구": 0.45, "뉴스": 0.3, "예능": 0.25}),
]


def make_person(name: str, first: dict, later: dict | None, seed: int, schedule: list[Program]) -> SimSenior:
    """시나리오 한 명 (seed 고정 → 항상 같음). 첫날 관심사 = 처음 취향 상위 2개 (온보딩에서 가족이 고른 것)."""
    rng = random.Random(f"zone-{name}-{seed}")
    habit = rng.choice(list(HABITS))
    wake, sleep = WAKE_SLEEP[habit]
    seeds = [g for g, _ in sorted(first.items(), key=lambda kv: -kv[1])[:2]]
    senior = Senior(
        id=f"zone-{name}-{seed}",
        name=f"가상 {name} {seed}",
        age=rng.randint(65, 85),
        wake_time=wake,
        sleep_time=sleep,
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": seeds},
        family_picks=[],
        fixed_breaks=[],
    )
    behavior = Behavior(
        habit=habit, daily_minutes=rng.uniform(180, 320), stickiness=0.55, noise=0.08, early_exit=0.25
    )
    sim = SimSenior(name, senior, TrueTaste(dict(first), [], [], dict(later) if later else None), behavior)
    sim.logs = simulate_logs(sim, schedule, rng)
    return sim


def eval_topics() -> list[tuple[str, ZoneTopic]]:
    """장르로 채우는 기본 ZONE 만 (정답을 낼 수 있는 것). 추억처럼 표시로만 채우는 ZONE 은 뺌."""
    return [(c["key"], category_topic(c)) for c in config.CATEGORY_ZONES if c["genres"]]


def _genres(p) -> list[str]:
    return list(p.genres or [p.genre])


def zone_truth(topic: ZoneTopic, truth: dict[str, float]) -> float:
    return sum(truth.get(g, 0.0) for g in topic.genres)


def target_of(truth: dict[str, float]) -> tuple[str, str] | None:
    """그날 가장 좋아하는 세부 장르와 그게 든 ZONE (ZONE 장르에 든 것 가운데 무게가 가장 큰 것)."""
    best = None
    for key, topic in eval_topics():
        for g in topic.genres:
            w = truth.get(g, 0.0)
            if w > 0 and (best is None or w > best[0]):
                best = (w, g, key)
    return (best[1], best[2]) if best else None


@dataclass
class DayScore:
    name: str
    day: int
    target: str | None  # 그날 정답 세부 장르
    zone_share: float | None  # ZONE 편성 분 중 그 장르 비율
    pool_share: float | None  # 그 ZONE 에 들 수 있던 오늘 방송 분 중 그 장르 비율
    top1: bool | None


def _weighted(items: list[tuple[float, float]]) -> float | None:
    total = sum(m for _, m in items)
    return sum(w * m for w, m in items) / total if total else None


def score_day(session: Session, sid: str, sim: SimSenior, n: int) -> DayScore:
    day = FIRST_DAY + timedelta(days=n - 1)
    i = load_inputs(session, sid, day)
    at = datetime.combine(day, time(6, 0))
    truth = sim.taste.genres_on(n)
    target = target_of(truth)
    engine_rank: dict[str, float] = {}
    truth_rank: dict[str, float] = {}
    zone_share = pool_share = None
    for key, topic in eval_topics():
        plan = build_zone_plan(i, topic, at)
        picked = [e for e in plan.entries if isinstance(e.source, Program)]
        if not picked:
            continue
        engine_rank[key] = _weighted([(e.score, e.minutes) for e in picked]) or 0.0
        truth_rank[key] = zone_truth(topic, truth)
        if target and key == target[1]:
            g = target[0]
            scored, _, _ = usable_programs(i, [p for p in i.programs if topic.matches(p)], at)
            pool = [
                (1.0 if g in _genres(p) else 0.0, (p.end - p.start).total_seconds() / 60)
                for p, _ in scored.values()
            ]
            zone_share = _weighted([(1.0 if g in _genres(e.source) else 0.0, e.minutes) for e in picked])
            pool_share = _weighted(pool)
    top1 = None
    if engine_rank and max(truth_rank.values()) > 0:
        best = max(engine_rank, key=lambda k: (truth_rank[k], k))
        top1 = max(engine_rank, key=lambda k: (engine_rank[k], k)) == best
    return DayScore(sim.kind, n, target[0] if target else None, zone_share, pool_share, top1)


def build(
    sims: list[SimSenior], schedule: list[Program], days: tuple[int, ...], epg: str = "sample"
) -> Session:
    """메모리 DB (offline_eval.build_db 와 같은 채널 규칙): 편성 + 어르신마다 날짜별 사본 (그 전날까지 기록)."""
    from json import loads

    from ..models.db import Channel, LgContent, make_session_factory
    from ..models.sample import SAMPLE_DIR

    session = make_session_factory(_engine())()
    read = lambda name: loads((SAMPLE_DIR / name).read_text(encoding="utf-8"))
    channels, lgs = read("channels.json"), read("lg_contents.json")
    if epg == "real":
        from .epg_snapshot import read_snapshot

        snap = read_snapshot()
        channels = snap["channels"]
        lgs = [c for c in lgs if c.get("source") != "LG채널"] + snap["lg_contents"]
    session.add_all(Channel(**c) for c in channels)
    session.add_all(LgContent(**c) for c in lgs)
    session.add_all(schedule)
    for sim in sims:
        for n in days:
            sid = f"{sim.senior.id}@{n}"
            session.add(_copy_senior(sim.senior, sid))
            session.add_all(_copy_log(w, sid) for w in sim.logs if day_no(w.started_at.date()) < n)
    session.commit()
    return session


def run(n: int = 5, seed: int = 0, epg: str = "real", days: tuple[int, ...] = EVAL_DAYS) -> list[DayScore]:
    schedule = schedule_for(epg)
    sims = [make_person(name, a, b, seed + k, schedule) for name, a, b in SCENARIOS for k in range(n)]
    session = build(sims, schedule, days, epg)
    return [score_day(session, f"{sim.senior.id}@{d}", sim, d) for sim in sims for d in days]


def summarize(rows: list[DayScore]) -> dict[tuple[str, int], dict]:
    groups: dict[tuple[str, int], list[DayScore]] = defaultdict(list)
    for r in rows:
        groups[(r.name, r.day)].append(r)
    out = {}
    for key, rs in groups.items():
        z = [r.zone_share for r in rs if r.zone_share is not None]
        p = [r.pool_share for r in rs if r.pool_share is not None]
        tops = [r.top1 for r in rs if r.top1 is not None]
        out[key] = {
            "target": rs[0].target,
            "zone": sum(z) / len(z) if z else None,
            "pool": sum(p) / len(p) if p else None,
            "top1": sum(tops) / len(tops) if tops else None,
            "people": len(rs),
        }
    return out


def report(rows: list[DayScore], days: tuple[int, ...] = EVAL_DAYS) -> str:
    s = summarize(rows)
    head = "| 시나리오 | " + " | ".join(f"{d}일째" for d in days) + " |"
    lines = [head, "|" + " --- |" * (len(days) + 1)]
    for name, _, later in SCENARIOS:
        cells = []
        for d in days:
            v = s.get((name, d))
            if v is None:
                cells.append("-")
                continue
            mark = "→" if later and d >= SHIFT_DAY else ""
            cells.append(f"{mark}{v['target']} {pct(v['zone'])} ({pct(v['pool'])}) · 1위 {pct(v['top1'])}")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append(
        "칸: 그날 정답 세부 장르, ZONE 편성 분 중 그 장르 비율 (그 ZONE 에 들 수 있던 오늘 방송 전체의 비율) · '나의 ZONE' 1위 적중"
    )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--epg", default="real", choices=["sample", "real"])
    a = ap.parse_args()
    print(report(run(a.n, a.seed, a.epg)))


if __name__ == "__main__":
    main()
