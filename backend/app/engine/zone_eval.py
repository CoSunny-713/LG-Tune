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
실행: cd backend && uv run python -m app.engine.zone_eval [--n 5] [--seed 0] [--epg real|sample] [--mix]

--mix (12/8 사용자 "취향 합쳐져서 나오는지"): 두 취향을 같이 가진 사람 (같은 ZONE 안 둘: 트로트+클래식,
다른 ZONE 둘: 트로트+여행 등). 두 세부 장르가 각자 ZONE 편성에서 기대값보다 많이 나오나, 두 ZONE 이 '나의 ZONE'
상위에 같이 오나. 그리고 갈림길 '더 깊게'(D97)를 누르면 그 세부 주제가 ZONE 편성에서 실제로 늘어나나.
엔진은 ENGINE_VERSION(v1|v2)을 따른다 (zone_core).
"""

import argparse
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sqlalchemy.orm import Session

from ..models.db import Program, Senior
from . import config, zone_core
from .offline_eval import _copy_log, _copy_senior, _engine, pct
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

EVAL_DAYS = (8, 14, 15, 16, 17, 18, 22, 28)  # 몇째 날 아침에 재나 (그 전날까지 기록)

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
    i = zone_core.load(session, sid, day)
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


# (이름, 취향, 같이 좋아하는 세부 장르 둘)
MIX_SCENARIOS: list[tuple[str, dict[str, float], tuple[str, str]]] = [
    ("트로트+클래식", {"트로트": 0.3, "클래식": 0.3, "뉴스": 0.2, "드라마": 0.2}, ("트로트", "클래식")),
    ("트로트+여행", {"트로트": 0.35, "여행": 0.35, "뉴스": 0.3}, ("트로트", "여행")),
    ("요리+여행", {"요리": 0.35, "여행": 0.35, "다큐": 0.3}, ("요리", "여행")),
    ("배구+트로트", {"배구": 0.35, "트로트": 0.35, "뉴스": 0.3}, ("배구", "트로트")),
    ("클래식+요리", {"클래식": 0.35, "요리": 0.35, "뉴스": 0.3}, ("클래식", "요리")),
]
MIX_DAYS = (8, 14, 28)


def zone_of(g: str) -> str | None:
    return next((key for key, topic in eval_topics() if g in topic.genres), None)


@dataclass
class MixScore:
    name: str
    day: int
    share: dict[str, tuple[float | None, float | None]]  # 세부 장르 → (ZONE 편성 비율, 기대값)
    top_hit: bool | None  # 두 장르의 ZONE 이 '나의 ZONE' 상위 (ZONE 수만큼) 에 다 듦


def score_mix(session: Session, sid: str, name: str, pair: tuple[str, str], n: int) -> MixScore:
    day = FIRST_DAY + timedelta(days=n - 1)
    i = zone_core.load(session, sid, day)
    at = datetime.combine(day, time(6, 0))
    rank: dict[str, float] = {}
    share: dict[str, tuple[float | None, float | None]] = {}
    for key, topic in eval_topics():
        plan = build_zone_plan(i, topic, at)
        picked = [e for e in plan.entries if isinstance(e.source, Program)]
        if picked:
            rank[key] = _weighted([(e.score, e.minutes) for e in picked]) or 0.0
        for g in pair:
            if zone_of(g) != key:
                continue
            scored, _, _ = usable_programs(i, [p for p in i.programs if topic.matches(p)], at)
            pool = [
                (1.0 if g in _genres(p) else 0.0, (p.end - p.start).total_seconds() / 60)
                for p, _ in scored.values()
            ]
            mine = _weighted([(1.0 if g in _genres(e.source) else 0.0, e.minutes) for e in picked])
            share[g] = (mine, _weighted(pool))
    want = {zone_of(g) for g in pair} - {None}
    top = sorted(rank, key=lambda k: (-rank[k], k))[: len(want)]
    return MixScore(name, n, share, (set(top) == want) if want and rank else None)


@dataclass
class ForkScore:
    name: str
    zone: str
    tag: str
    before: float | None  # 그 세부 주제가 ZONE 편성 분에서 차지하는 비율
    after: float | None  # '더 깊게'를 그날 아침 누른 뒤


def score_fork(session: Session, sid: str, name: str, n: int) -> list[ForkScore]:
    """갈림길 '더 깊게'(D97): 세부 주제마다 눌러 보고, 그 주제 비율이 ZONE 편성에서 느나."""
    from . import zone_signal, zone_tags

    day = FIRST_DAY + timedelta(days=n - 1)
    at = datetime.combine(day, time(6, 0))
    i = zone_core.load(session, sid, day)
    out = []
    for c in config.CATEGORY_ZONES:
        if c["key"] not in ("cooking", "travel", "memory"):
            continue
        topic = category_topic(c)

        def tag_share(plan, tag) -> float | None:
            return _weighted(
                [(1.0 if tag in zone_tags.tags_of(e.source) else 0.0, e.minutes) for e in plan.entries]
            )

        i.signals = []
        base = build_zone_plan(i, topic, at)
        for tag in c.get("facets", ()):
            i.signals = [zone_signal.Signal(1, topic.ref, zone_signal.DEEPER, tag, at)]
            pushed = build_zone_plan(i, topic, at)
            out.append(ForkScore(name, c["key"], tag, tag_share(base, tag), tag_share(pushed, tag)))
        i.signals = []
    return out


def run_mix(n: int = 5, seed: int = 0, epg: str = "real") -> tuple[list[MixScore], list[ForkScore]]:
    schedule = schedule_for(epg)
    sims = [
        (name, pair, make_person(name, taste, None, seed + k, schedule))
        for name, taste, pair in MIX_SCENARIOS
        for k in range(n)
    ]
    session = build([s for _, _, s in sims], schedule, MIX_DAYS, epg)
    mix = [
        score_mix(session, f"{sim.senior.id}@{d}", name, pair, d)
        for name, pair, sim in sims
        for d in MIX_DAYS
    ]
    fork = [f for name, _, sim in sims for f in score_fork(session, f"{sim.senior.id}@14", name, 14)]
    return mix, fork


def report_mix(mix: list[MixScore], fork: list[ForkScore]) -> str:
    def avg(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None

    lines = [
        "| 두 취향 | " + " | ".join(f"{d}일째" for d in MIX_DAYS) + " |",
        "|" + " --- |" * (len(MIX_DAYS) + 1),
    ]
    for name, _, pair in MIX_SCENARIOS:
        cells = []
        for d in MIX_DAYS:
            rs = [r for r in mix if r.name == name and r.day == d]
            parts = [
                f"{g} {pct(avg([r.share.get(g, (None, None))[0] for r in rs]))} ({pct(avg([r.share.get(g, (None, None))[1] for r in rs]))})"
                for g in pair
            ]
            cells.append(" · ".join(parts) + f" · 상위 {pct(avg([r.top_hit for r in rs]))}")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "칸: 세부 장르가 자기 ZONE 편성 분에서 차지하는 비율 (취향 안 볼 때 기대값) · 두 장르의 ZONE 이 '나의 ZONE' 상위에 같이 든 비율",
        "",
    ]
    lines += ["| ZONE | 세부 주제 | 누르기 전 | '더 깊게' 뒤 | 는 사람 |", "| --- | --- | --- | --- | --- |"]
    keys = sorted({(f.zone, f.tag) for f in fork})
    for z, t in keys:
        fs = [f for f in fork if f.zone == z and f.tag == t]
        up = [f for f in fs if f.before is not None and f.after is not None]
        grew = sum(1 for f in up if f.after > f.before + 1e-9)
        lines.append(
            f"| {z} | {t} | {pct(avg([f.before for f in fs]))} | {pct(avg([f.after for f in fs]))} | {grew}/{len(up)} |"
        )
    lines.append("")
    lines.append(
        "갈림길: 14일째 아침 그 세부 주제로 '더 깊게'를 누른 뒤 ZONE 편성 분 중 그 주제 비율 (시나리오 사람 전원 평균)"
    )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--epg", default="real", choices=["sample", "real"])
    ap.add_argument("--mix", action="store_true", help="두 취향 섞인 사람 + 갈림길 '더 깊게' 효과")
    a = ap.parse_args()
    if a.mix:
        print(report_mix(*run_mix(a.n, a.seed, a.epg)))
        return
    print(report(run(a.n, a.seed, a.epg)))


if __name__ == "__main__":
    main()
