"""취향 갈림길 (D97) — ZONE 에서 '더 깊게 / 새롭게 / 그대로' 고르기, 바뀐 편성 한 줄, 되돌리기.

| 단계 | 규칙 |
| 지금 주제 | 방금 본 방송(program_id)의 세부 주제 → 없으면 ZONE 편성의 첫 칸 → 없으면 오늘 방송이 가장 많은 세부 주제 |
| 더 깊게 | 지금 주제 그대로. 오늘 틀 수 있는 방송이 ZONE_FORK_MIN_ITEMS 편 이상일 때만 카드를 냄 |
| 새롭게 | 지금 주제의 이웃(config.ZONE_FACETS wider) 가운데 오늘 방송이 있는 첫 번째. 다른 ZONE 주제여도 됨. 그 방송이 이미 전부 편성에 들어 있으면 건너뜀 |
| 그대로 | 편성 안 바꿈. 답했다는 기록만 (또 먼저 묻지 않으려고) |
| 반영 | 고른 주제를 그 ZONE 편성에서 먼저 넣음 (zone.build_zone_plan). 종합 하루표는 안 바꿈 |
| 바뀐 것 | '고르기 전 편성'과 '지금 편성'을 둘 다 짜서 견줌 → 한 줄 + 추가된 칸 + 빠진 칸. 저장해 두지 않고 볼 때마다 셈 |
| 되돌리기 | 살아 있는 방향을 끔 → 원래 편성 |

카드의 방송 제목은 편성표에 실제로 있는 것만 낸다 (지어내지 않음). LLM 안 씀.
"""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy.orm import Session

from ..models.db import Program
from . import config, zone_signal
from .plan import Entry, Plan
from .service import DayInputs
from .zone import ZoneTopic, build_zone_plan, usable_programs
from .zone_signal import DEEPER, KEEP, WIDER, Signal
from .zone_tags import tags_of

QUESTION = "다음에는 어떤 방송을 볼까요?"
TITLES = {DEEPER: "더 깊게", WIDER: "새롭게"}
KEEP_LABEL = "그대로 볼래요"
SAY_KEEP = "지금 편성 그대로 볼게요."
SAY_UNDONE = "되돌렸어요. 원래 편성이에요."


class NoCard(LookupError):
    """고른 방향으로 오늘 틀 수 있는 방송이 없음."""


class NothingToUndo(LookupError):
    pass


@dataclass(frozen=True)
class Card:
    direction: str
    tag: str
    say: str
    count: int
    examples: tuple[str, ...]


@dataclass(frozen=True)
class Fork:
    offer: bool  # 화면이 먼저 띄워도 되나 (카드가 있고, 최근에 답한 적 없음). 어르신이 직접 부르면 offer 와 상관없이 보여 줌
    deeper: Card | None
    wider: Card | None


@dataclass(frozen=True)
class Change:
    signal: Signal | None
    summary: str | None
    added: list[Entry]
    removed: list[Entry]
    plan: Plan

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


def _pool(i: DayInputs, now: datetime) -> dict[str, list[Program]]:
    """{세부 주제: 지금 ~ 취침에 틀 수 있는 방송 (시작 순)}. ZONE 편성과 같은 규칙(안 볼래·채널 번호·취침·식사)."""
    tagged = [p for p in i.programs if tags_of(p)]
    scored, _, _ = usable_programs(i, tagged, now)
    pool: dict[str, list[Program]] = defaultdict(list)
    for p, _ in sorted(scored.values(), key=lambda ps: (ps[0].start, ps[0].channel_id, ps[0].id)):
        for t in tags_of(p):
            pool[t].append(p)
    return pool


def _card(direction: str, tag: str, pool: dict[str, list[Program]]) -> Card | None:
    rows = pool.get(tag, [])
    if len(rows) < config.ZONE_FORK_MIN_ITEMS:
        return None
    titles = tuple(dict.fromkeys(p.title for p in rows))[: config.ZONE_FORK_EXAMPLES]
    return Card(direction, tag, config.ZONE_FACETS[tag]["say"], len(rows), titles)


def _facets(topic: ZoneTopic, plan: Plan) -> tuple[str, ...]:
    """이 ZONE 의 세부 주제. 기본 ZONE 은 설정대로, 만든 ZONE 은 지금 편성에 든 방송의 주제."""
    if topic.tags:
        return topic.tags
    return tuple(dict.fromkeys(t for e in plan.entries if e.source is not None for t in tags_of(e.source)))


def _current_tag(
    i: DayInputs, facets: tuple[str, ...], plan: Plan, pool: dict[str, list[Program]], program_id: str | None
) -> str | None:
    seen = next((p for p in i.programs if p.id == program_id), None) if program_id else None
    sources = [seen] if seen is not None else [e.source for e in plan.entries if e.source is not None]
    for src in sources:
        hit = next((t for t in tags_of(src) if t in facets), None)
        if hit:
            return hit
    return max(facets, key=lambda t: (len(pool.get(t, [])), -facets.index(t)), default=None)


def fork(i: DayInputs, topic: ZoneTopic, now: datetime, program_id: str | None = None) -> Fork:
    plan = build_zone_plan(i, topic, now)
    pool = _pool(i, now)
    facets = _facets(topic, plan)
    tag = _current_tag(i, facets, plan, pool, program_id)
    deeper = _card(DEEPER, tag, pool) if tag else None
    near = config.ZONE_FACETS[tag]["wider"] if tag else ()
    planned = {e.program_id for e in plan.entries}
    fresh = lambda t: any(
        p.id not in planned for p in pool.get(t, [])
    )  # 이미 다 들어 있는 주제를 '새롭게'라 하지 않음
    wider = next((c for t in near if t != tag and fresh(t) and (c := _card(WIDER, t, pool))), None)
    asked = zone_signal.answered_recently(i.signals, topic.ref, i.day)
    return Fork(bool(deeper or wider) and not asked, deeper, wider)


def change_of(i: DayInputs, topic: ZoneTopic, now: datetime) -> Change:
    """지금 이 ZONE 편성이 고른 방향 때문에 어떻게 달라져 있나."""
    after = build_zone_plan(i, topic, now)
    sig = zone_signal.current(i.signals, topic.ref, i.day)
    if sig is None:
        return Change(None, None, [], [], after)
    without = replace(i, signals=[s for s in i.signals if s.id != sig.id])
    before = build_zone_plan(without, topic, now)
    was, now_ids = {e.program_id for e in before.entries}, {e.program_id for e in after.entries}
    added = [e for e in after.entries if e.program_id not in was]
    removed = [e for e in before.entries if e.program_id not in now_ids]
    say = config.ZONE_FACETS[sig.tag]["say"]
    if not added:
        summary = f"오늘은 더 넣을 {say} 방송이 없어요."
    elif sig.direction == DEEPER:
        summary = f"{say} 방송을 더 넣었어요."
    else:
        summary = f"{say} 방송을 추가했어요."
    return Change(sig, summary, added, removed, after)


def choose(
    session: Session,
    i: DayInputs,
    topic: ZoneTopic,
    now: datetime,
    direction: str,
    tag: str | None = None,
    program_id: str | None = None,
) -> Change:
    """고른 방향을 저장하고 바뀐 편성을 돌려줌. tag = 화면이 보여 준 카드의 주제 (그 사이 편성이 바뀌어도 보여 준 대로)."""
    if direction == KEEP:
        zone_signal.add(session, i.senior.id, topic.ref, KEEP, "", now)
        i.signals = zone_signal.load(session, i.senior.id)
        return replace(change_of(i, topic, now), signal=None, summary=SAY_KEEP, added=[], removed=[])
    if tag is None:
        card = getattr(fork(i, topic, now, program_id), direction)
        tag = card.tag if card else None
    if tag not in config.ZONE_FACETS or not _pool(i, now).get(tag):
        raise NoCard(direction)
    zone_signal.add(session, i.senior.id, topic.ref, direction, tag, now)
    i.signals = zone_signal.load(session, i.senior.id)
    return change_of(i, topic, now)


def undo(session: Session, i: DayInputs, topic: ZoneTopic, now: datetime) -> Change:
    sig = zone_signal.current(i.signals, topic.ref, i.day)
    if sig is None:
        raise NothingToUndo(topic.ref)
    zone_signal.turn_off(session, i.senior.id, sig.id)
    i.signals = zone_signal.load(session, i.senior.id)
    return replace(change_of(i, topic, now), summary=SAY_UNDONE)
