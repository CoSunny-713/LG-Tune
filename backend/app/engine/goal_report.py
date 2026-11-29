"""이 파일이 하는 일: 무작위 검사(tests.test_engine_random)와 같은 예시로 하루표를 짜서, 목표 S5(새로 추천)·S6(켜짐 '높음'
첫 30분 안에 칸)이 왜 안 지켜졌는지 입력과 하루표만 보고 갈래(A~F 등)로 나눠 표로 보여 준다. 같은 예시는 한 번만 센다.
실행: `cd backend && uv run python -m app.engine.goal_report --n 2000 [--list C]`
"""

import sys
import time as clock
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from tests.test_engine_random import DAY, NUMBERED, make_rules, on_random_days

from . import config
from .breaks import after_breaks, in_break, parse_breaks
from .diversity import genre_cap, genre_minutes_share, streak_exempt
from .gaps import first_high_moment
from .genres import genres_of, same_episode
from .plan import REPRESENTATIVE, RULED, Entry, Plan
from .planner import wake_and_sleep
from .preference import Profile, build_profile
from .quality import check_plan
from .rules import rest_moment
from .scoring import score_lg

S6_KINDS = {
    "A": "'그만 볼래' 시각 뒤에 첫 '높음'",
    "B": "하루 시간 다 씀",
    "C": "앞 칸·평소 채널에 방송 있는데 못 넣음",
    "D": "LG 있는데 S10(LG칸 < 방송칸)으로 막힘",
    "E": "다른 채널에만 방송 있음",
    "F": "방송·LG 둘 다 없음 (F2 제외)",
    "F2": "방송 없음 + LG 는 취향 점수 미달뿐",
}
S5_KINDS = {
    "none": "새 장르 콘텐츠(방송·LG) 없음",
    "long": "새 장르 콘텐츠가 남은 자리·하루 시간보다 김",
    "div": "다양성(장르 비율·3연속) 때문에 못 넣음",
    "etc": "그 밖",
}


def canonical(case: dict) -> str:
    """입력을 DB 열 값으로 풀어 쓴 문자열 (같은 예시 = 같은 문자열)."""
    row = lambda o: tuple((c.key, repr(getattr(o, c.key))) for c in o.__table__.columns)
    return repr({k: [row(o) for o in v] if isinstance(v, list) else row(v) for k, v in sorted(case.items())})


def collect_cases(n: int) -> list[dict]:
    cases: list[dict] = []

    def keep(case):
        cases.append(case)

    on_random_days(keep, n)()
    return cases


def minutes(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60


def rest_from(case: dict, wake: datetime) -> datetime | None:
    day = case.get("day", DAY)  # 실제 편성표 점검(real_check)은 날짜·번호표를 case 에 넣어 줌
    times = [
        r.from_time for r in case["rules"] if r.active and r.kind == "rest_day" and r.date == day.isoformat()
    ]
    moments = [
        m for m in (rest_moment(day, t, case["senior"].wake_time) for t in times if t) if m is not None
    ]
    return min(moments, default=None)


def budget_left(plan: Plan) -> float:
    return plan.budget_min - sum(e.minutes for e in plan.entries)


def joinable(p, t: datetime) -> bool:
    if p.start >= t:
        return True
    left = minutes(t, p.end)
    return left >= config.JOIN_MIN_LEFT_MIN and left >= config.JOIN_MIN_LEFT_RATIO * minutes(p.start, p.end)


def free_programs(case, plan, rules, t0, t1, rest, sleep, breaks):
    """t0~t1 사이에 시작하거나 이어 볼 수 있는 방송 (규칙·번호·비움·같은 회차 확인) → [(방송, 시작 시각)]."""
    used = [e.source for e in plan.entries if e.kind != "lg"]
    numbered = case.get("numbered", NUMBERED)
    out = []
    for p in case["programs"]:
        t = after_breaks(max(p.start, t0), breaks)  # 고정 비움 안이면 끝난 뒤에 이어 보기
        if not (t <= t1 and t < p.end and t < sleep and joinable(p, t)):
            continue
        if p.channel_id not in numbered or rules.blocks(p.series_key, genres_of(p)) or in_break(t, breaks):
            continue
        if (rest and t >= rest) or any(same_episode(p, u) for u in used):
            continue
        out.append((p, t))
    return out


def lg_ok(c, plan: Plan, rules, profile: Profile, t: datetime) -> bool:
    floor = plan.floor * config.LG_SCORE_RATIO - 1e-9
    return not rules.blocks(c.id, [c.genre]) and score_lg(c, profile, t).score >= floor


def classify_s6(case, plan, profile, rules, wake, sleep) -> str:
    moment = first_high_moment(wake, sleep, profile)
    limit = moment + timedelta(minutes=config.FIRST_SLOT_WITHIN_MIN)
    rest = rest_from(case, wake)
    if rest is not None and rest <= moment:
        return "A"
    breaks = parse_breaks(case["senior"])
    nxt = min((e.start for e in plan.entries if e.start > moment), default=sleep)
    left = budget_left(plan)
    progs = free_programs(case, plan, rules, moment, limit, rest, sleep, breaks)
    lg_used = {e.program_id for e in plan.entries if e.kind == "lg"}
    lgs = [c for c in case["lgs"] if c.id not in lg_used and lg_ok(c, plan, rules, profile, moment)]
    need = [minutes(t, min(p.end, nxt)) for p, t in progs]
    need += [c.duration_min for c in lgs if c.duration_min <= minutes(moment, nxt)]
    if need and min(need) > left + 1e-9:
        return "B"
    before = [e for e in plan.entries if e.end <= moment and e.kind != "lg"]
    near = {profile.usual_channel.get(h) for h in {moment.hour, limit.hour}}
    if before:
        near.add(max(before, key=lambda e: e.end).channel_id)
    fits = lambda p, t: minutes(t, min(p.end, nxt)) <= left + 1e-9
    if any(p.channel_id in near and fits(p, t) for p, t in progs):
        return "C"
    if any(c.duration_min <= min(left, minutes(moment, nxt)) for c in lgs):
        n_lg = sum(1 for e in plan.entries if e.kind == "lg")
        if n_lg + 1 >= len(plan.picks()):
            return "D"
    if progs:
        return "E"
    weak = [c for c in case["lgs"] if c.id not in lg_used and not rules.blocks(c.id, [c.genre])]
    return "F2" if any(c.duration_min <= min(left, minutes(moment, nxt)) for c in weak) else "F"


def novelty_genres(profile: Profile, rules) -> list[str]:
    fav = profile.favorite_genre()
    near = config.NEAR_GENRES.get(fav or "", [])
    seen = profile.genre_seen_share
    return [
        g for g in near if seen.get(g, 0.0) < config.NOVELTY_MAX_SEEN_SHARE and not rules.blocks(None, [g])
    ]


def breaks_diversity(plan: Plan, profile: Profile, p) -> bool:
    """방송 p 를 넣으면 장르 3연속이 생기거나 장르 비율 상한을 넘는가."""
    e = Entry(p.id, p.channel_id, p.title, p.start, p.end, 0.0, "pick", source=p)
    picks = sorted([*plan.picks(), e], key=lambda x: x.start)
    genres = [x.source.genre for x in picks]
    k = config.STREAK_MAX + 1
    if any(
        len(set(genres[i : i + k])) == 1 and not streak_exempt(genres[i], profile)
        for i in range(len(genres) - k + 1)
    ):
        return True
    counted = [x for x in picks if x.role not in (REPRESENTATIVE, *RULED)]
    if sum(1 for x in counted if x is not e and x.role != "novelty") < config.GENRE_SHARE_MIN_COUNT:  # D72
        own = genre_minutes_share(counted).get(p.genre, 0.0) > genre_cap(p.genre, profile) + 1e-9
        return len(counted) >= config.GENRE_SHARE_MIN_COUNT and own
    return any(s > genre_cap(g, profile) + 1e-9 for g, s in genre_minutes_share(counted).items())


def classify_s5(case, plan, profile, rules, wake, sleep) -> str:
    genres = novelty_genres(profile, rules)
    rest = rest_from(case, wake)
    breaks = parse_breaks(case["senior"])
    progs = [
        p
        for p, t in free_programs(case, plan, rules, wake, sleep, rest, sleep, breaks)
        if p.genre in genres and t == p.start and p.start.hour in plan.hours
    ]
    lgs = [c for c in case["lgs"] if c.genre in genres and not rules.blocks(c.id, [c.genre])]
    if not (progs or lgs):
        return "none"
    left = budget_left(plan)
    taken = sorted(plan.entries, key=lambda e: e.start)
    free_prog = [
        p
        for p in progs
        if minutes(p.start, p.end) <= left + 1e-9
        and not any(e.start < p.end and p.start < e.end for e in taken)
    ]
    edges = [wake, *(x for e in taken for x in (e.start, e.end)), sleep]
    holes = [minutes(a, b) for a, b in zip(edges[::2], edges[1::2], strict=False) if b > a]
    free_lg = [c for c in lgs if c.duration_min <= min(left, max(holes, default=0))]
    if not (free_prog or free_lg):
        return "long"
    if free_prog and not free_lg and all(breaks_diversity(plan, profile, p) for p in free_prog):
        return "div"
    return "etc"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    argv = sys.argv
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 200
    show = argv[argv.index("--list") + 1] if "--list" in argv else None
    began = clock.monotonic()
    cases = collect_cases(n)
    distinct = list({canonical(c): c for c in cases}.values())
    s6, s5 = Counter(), Counter()
    kinds6, kinds5 = Counter(), Counter()
    members: dict[str, list[int]] = defaultdict(list)
    for i, case in enumerate(distinct):
        rules = make_rules(case["rules"], case["senior"])
        profile = build_profile(case["logs"], case["senior"], DAY, case["rules"])
        plan, report = check_plan(
            case["programs"], case["lgs"], case["senior"], profile, rules, DAY, set(NUMBERED)
        )
        wake, sleep = wake_and_sleep(case["senior"], DAY)
        for code, tally in (("S6", s6), ("S5", s5)):
            ok = report.goals[code].ok
            tally["해당 없음" if ok is None else "✔" if ok else "✘"] += 1
        if report.goals["S6"].ok is False:
            k = classify_s6(case, plan, profile, rules, wake, sleep)
            kinds6[k] += 1
            members[k].append(i)
        if report.goals["S5"].ok is False:
            k = classify_s5(case, plan, profile, rules, wake, sleep)
            kinds5[k] += 1
            members[k].append(i)
    total = len(distinct)
    pct = lambda x: f"{x} ({x / total:.1%})" if total else str(x)
    print(f"무작위 {n}개 → 서로 다른 예시 {total}개 ({clock.monotonic() - began:.0f}초)\n")
    print("| 목표 | ✔ | ✘ | 해당 없음 |\n|---|---|---|---|")
    for code, tally in (("S6", s6), ("S5", s5)):
        print(f"| {code} | {tally['✔']} | {tally['✘']} | {tally['해당 없음']} |")
    print("\n| S6 실패 갈래 | 개수 |\n|---|---|")
    for k, label in S6_KINDS.items():
        print(f"| {k} {label} | {kinds6[k]} |")
    print("\n| S5 실패 갈래 | 개수 |\n|---|---|")
    for k, label in S5_KINDS.items():
        print(f"| {label} ({k}) | {kinds5[k]} |")
    real6 = kinds6["C"] + kinds6["E"] + kinds6["F"] + kinds6["F2"]
    real5 = kinds5["div"] + kinds5["etc"]
    print(f"\n진짜 실패율: S6 (C+E+F) {pct(real6)} / S5 (다양성+그 밖) {pct(real5)} — 분모 {total}")
    if show:
        print(f"\n{show} 예시 번호(서로 다른 예시 기준): {members.get(show, [])}")


if __name__ == "__main__":
    main()
