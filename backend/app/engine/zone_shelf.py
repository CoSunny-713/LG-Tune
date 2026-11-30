"""나의 ZONE 목록 (만들기·추가·관리, 결정 D82). 편성 자체는 zone.build_zone_plan 그대로 — 여기는 그 둘레만.

| 기능 | 규칙 |
| 채워짐(Fill) | ZONE 이 비면 조용히 비우지 않고 이유를 준다: 오늘만 없음(다음 방송 날짜) / 규칙·번호로 전부 빠짐 / 편성표에 아예 없음 |
| 만들기 칩 | 정해 둔 장르 목록이 아니라 '지금 ~ 취침에 실제로 틀 수 있는' 장르·출연자만, 그분 취향 점수 순 |
| 탐색 후보 | 반복해서 본 것(Z1 제안) 먼저 → 취향 점수가 높은데 아직 ZONE 이 없는 것. 오늘 채워지는 것만 |
| 자동 순서 | 즐겨찾기 → 칸 있는 것(평균 취향 점수 높은 순) → 빈 것. 직접 정한 순서가 있으면 그게 먼저 |
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.db import Program
from . import config
from .genres import genres_of
from .plan import Plan
from .planner import starts_in_day, wake_and_sleep
from .rules import RuleSet
from .service import DayInputs, plan_day_of
from .zone import ALL_BLOCKED, NO_TIME, ZoneTopic, build_zone_plan, usable_lg, usable_programs

# 어르신 화면에 그대로 보여 줄 문장 (칸별 이유와 달리 이건 화면용)
SAY_NEXT = "오늘은 방송이 없어요. {m}월 {d}일에 있어요."
SAY_DONE = "오늘 방송은 다 끝났어요."
SAY_BLOCKED = "'안 볼래' 하신 방송이거나 채널 번호가 없어서 틀 수 없어요."
SAY_NONE = "편성표에 이 주제에 맞는 방송이 아직 없어요."


@dataclass(frozen=True)
class Fill:
    status: str  # ok | not_today | blocked | no_content
    item_count: int
    minutes: int
    taste: float
    reason: str | None = None
    next_date: date | None = None


class Lookahead:
    """오늘 못 채운 ZONE 의 '다음에 방송하는 날' 찾기. 앞날 편성은 처음 물을 때 한 번만 읽는다."""

    def __init__(self, session: Session, i: DayInputs) -> None:
        self._session, self._i = session, i
        self._programs: list[Program] | None = None
        self._rules: dict[date, RuleSet] = {}

    def _future(self) -> list[Program]:
        if self._programs is None:
            _, sleep = wake_and_sleep(self._i.senior, self._i.day)
            self._programs = list(
                self._session.scalars(
                    select(Program)
                    .where(
                        Program.start >= sleep,
                        Program.start < sleep + timedelta(days=config.ZONE_LOOKAHEAD_DAYS),
                    )
                    .order_by(Program.start, Program.channel_id, Program.id)
                )
            )
        return self._programs

    def next_day(self, topic: ZoneTopic) -> date | None:
        i = self._i
        for p in self._future():
            if not topic.matches(p) or (
                i.numbered_channels is not None and p.channel_id not in i.numbered_channels
            ):
                continue
            day = plan_day_of(i.senior, p.start)
            if not starts_in_day(p, *wake_and_sleep(i.senior, day)):
                continue
            if day not in self._rules:  # 그날 기준 규칙 ('다른 거'는 오늘만이라 앞날엔 안 막음)
                self._rules[day] = RuleSet(i.rules.rows, day, i.senior.wake_time)
            if not self._rules[day].blocks(p.series_key, genres_of(p)):
                return day
        return None


def fill_of(plan: Plan, topic: ZoneTopic, ahead: Lookahead) -> Fill:
    n = len(plan.entries)
    if n:
        minutes = round(sum(e.minutes for e in plan.entries))
        return Fill("ok", n, minutes, round(sum(e.score for e in plan.entries) / n, 3))
    why = plan.notes.get("ZONE")
    if why == ALL_BLOCKED:
        return Fill("blocked", 0, 0, 0.0, SAY_BLOCKED)
    nxt = ahead.next_day(topic)
    if nxt is not None:
        return Fill("not_today", 0, 0, 0.0, SAY_NEXT.format(m=nxt.month, d=nxt.day), nxt)
    if why == NO_TIME:
        return Fill("not_today", 0, 0, 0.0, SAY_DONE)
    return Fill("no_content", 0, 0, 0.0, SAY_NONE)


def zone_fill(i: DayInputs, topic: ZoneTopic, now: datetime, ahead: Lookahead) -> tuple[Plan, Fill]:
    plan = build_zone_plan(i, topic, now)
    return plan, fill_of(plan, topic, ahead)


@dataclass(frozen=True)
class Chip:
    value: str
    count: int
    taste: float


def chips(i: DayInputs, now: datetime) -> tuple[list[Chip], list[Chip]]:
    """만들기 화면 칩 (장르, 출연자). 칩 하나만 골라도 오늘 ZONE 이 채워지는 것만 낸다."""
    scored, _, _ = usable_programs(i, i.programs, now)
    lgs = usable_lg(i, i.lg_contents)
    out = []
    for kind, values_of, taste in (
        ("genres", genres_of, i.profile.genre),
        ("cast", lambda x: x.cast or [], i.profile.cast),
    ):
        on_air = Counter(v for p, _ in scored.values() for v in dict.fromkeys(values_of(p)))
        on_lg = Counter(v for c in lgs for v in dict.fromkeys(values_of(c)))
        count = Counter()
        for v in sorted(on_air.keys() | on_lg.keys()):
            # LG 콘텐츠만 있는 주제는 남은 시간에 들어가야 칩으로 냄 (취침 직전엔 안 들어감)
            if on_air[v] or build_zone_plan(i, ZoneTopic("", **{kind: (v,)}), now).entries:
                count[v] = on_air[v] + on_lg[v]
        ranked = sorted(count, key=lambda v: (-taste.get(v, 0.0), -count[v], v))
        out.append([Chip(v, count[v], round(taste.get(v, 0.0), 3)) for v in ranked[: config.ZONE_CHIP_MAX]])
    return out[0], out[1]


@dataclass(frozen=True)
class Candidate:
    topic: ZoneTopic
    basis: str  # watched | taste
    fill: Fill


def candidates(
    i: DayInputs,
    now: datetime,
    suggested: list[ZoneTopic],
    have: list[ZoneTopic],
    rejected: dict[tuple[str, str], date],
    ahead: Lookahead,
) -> list[Candidate]:
    """추가할 만한 ZONE. suggested = 반복 시청 제안(zone.suggest_zones), have = 이미 있는 ZONE(기본·만든 것·숨긴 것 전부).
    취향 후보는 그분 취향 점수 순 — 모두에게 같은 목록이 아니다. 오늘 채워지는 것만 낸다."""
    genres_have = {g for z in have for g in z.genres}
    cast_have = {c for z in have for c in z.cast}

    def new(kind: str, v: str) -> bool:
        on = rejected.get((kind, v))
        if on is not None and (i.day - on).days < config.ZONE_REJECT_DAYS:
            return False
        return v not in (genres_have if kind == "genre" else cast_have)

    pool: list[tuple[ZoneTopic, str]] = [(z, "watched") for z in suggested]
    seen = {("genre", g) for z in suggested for g in z.genres} | {
        ("cast", c) for z in suggested for c in z.cast
    }
    tastes = [(s, "genre", v) for v, s in i.profile.genre.items()] + [
        (s, "cast", v) for v, s in i.profile.cast.items()
    ]
    for s, kind, v in sorted(tastes, key=lambda t: (-t[0], t[1], t[2])):
        if s <= 0 or (kind, v) in seen or not new(kind, v):
            continue
        topic = ZoneTopic(f"{v} ZONE", genres=(v,)) if kind == "genre" else ZoneTopic(f"{v} ZONE", cast=(v,))
        pool.append((topic, "taste"))
    out: list[Candidate] = []
    for topic, basis in pool[: config.ZONE_EXPLORE_MAX * 3]:  # 편성을 짜 보는 횟수 상한
        if len(out) >= config.ZONE_EXPLORE_MAX:
            break
        fill = zone_fill(i, topic, now, ahead)[1]
        if fill.item_count >= config.ZONE_EXPLORE_MIN_ITEMS:
            out.append(Candidate(topic, basis, fill))
    return out
