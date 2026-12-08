"""ZONE 흐름 (API 가 부름). 팀 엔진은 reader 로 읽기만, 쓰는 건 ZONE 표뿐."""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, mix, taste
from .contracts import (
    ZoneCard,
    ZoneChange,
    ZoneItem,
    ZoneListResponse,
    ZoneMixSuggestion,
    ZoneScheduleResponse,
    ZoneTasteOption,
)
from .models import Zone, ZoneRejection, ZoneSetting, ZoneSignal
from .planner import Signal, Slot, build
from .reader import DayView, read_day
from .themes import BY_KEY, FACETS, THEMES, Theme, facets_of


class ZoneNotFound(LookupError):
    pass


class BadRequest(ValueError):
    pass


@dataclass
class Ref:
    ref: str
    name: str
    sub: str
    kind: str  # theme | mix
    parts: list[Theme]
    zone: Zone | None = None


# ── 찾기 ──


def resolve(session: Session, senior_id: str, ref: str) -> Ref:
    if ref.startswith("theme:") and ref[6:] in BY_KEY:
        t = BY_KEY[ref[6:]]
        return Ref(ref, t.name, t.sub, "theme", [t])
    if ref.startswith("zone:") and ref[5:].isdigit():
        z = session.get(Zone, int(ref[5:]))
        key = mix.key_of_origin(z.origin) if z else None
        parts = mix.parts_of(key) if key else None
        if z and z.active and z.senior_id == senior_id and parts:
            return Ref(
                ref,
                z.name,
                " + ".join(BY_KEY[k].name.removesuffix(" ZONE") for k in parts),
                "mix",
                mix.themes(parts),
                z,
            )
    raise ZoneNotFound(ref)


def _hidden(session: Session, senior_id: str) -> set[str]:
    rows = session.scalars(select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.hidden))
    return {r.ref for r in rows}


def my_refs(session: Session, senior_id: str) -> list[Ref]:
    hidden = _hidden(session, senior_id)
    out = [resolve(session, senior_id, f"theme:{t.key}") for t in THEMES if f"theme:{t.key}" not in hidden]
    zones = session.scalars(
        select(Zone)
        .where(Zone.senior_id == senior_id, Zone.active)
        .order_by(Zone.created_at.desc(), Zone.id.desc())
    )
    mixes = []
    for z in zones:
        try:
            mixes.append(resolve(session, senior_id, f"zone:{z.id}"))
        except ZoneNotFound:
            continue  # 조합이 아닌 옛 ZONE 행은 아직 안 다룸
    return mixes + out  # 새로 더한 조합 ZONE 이 맨 앞 (12/8 확인 화면 04)


def signals(session: Session, senior_id: str, ref: str, day: date) -> list[Signal]:
    rows = session.scalars(
        select(ZoneSignal)
        .where(ZoneSignal.senior_id == senior_id, ZoneSignal.ref == ref, ZoneSignal.active)
        .order_by(ZoneSignal.id)
    )
    out = []
    for r in rows:
        d = date.fromisoformat(r.date)
        if 0 <= (day - d).days < config.SIGNAL_DAYS:
            out.append(Signal(r.facet, r.direction, d))
    return out


# ── 모양 바꾸기 ──


def item(s: Slot) -> ZoneItem:
    p = s.program
    return ZoneItem(
        program_id=p.id,
        channel_id=p.channel_id,
        channel_number=s.cand.channel_number,
        title=p.title,
        start=p.start,
        end=p.end,
        score=round(s.score, 3),
        reason=s.why,
        kind="pick",
        themes=s.themes,
    )


def _now_next(slots: list[Slot], at: datetime | None) -> tuple[ZoneItem | None, ZoneItem | None]:
    if at is None:
        return None, (item(slots[0]) if slots else None)
    now = next((s for s in slots if s.program.start <= at < s.program.end), None)
    nxt = next((s for s in slots if s.program.start > at), None)
    return (item(now) if now else None), (item(nxt) if nxt else None)


def plan_of(session: Session, view: DayView, r: Ref, at: datetime | None) -> list[Slot]:
    return build(view, r.parts, signals(session, view.senior.id, r.ref, view.day), at)


# ── 목록 · 편성 ──


def rejected_mixes(session: Session, senior_id: str) -> dict[str, date]:
    rows = session.scalars(
        select(ZoneRejection).where(ZoneRejection.senior_id == senior_id, ZoneRejection.kind == "mix")
    )
    out: dict[str, date] = {}
    for r in rows:
        d = date.fromisoformat(r.date)
        out[r.value] = max(d, out.get(r.value, d))
    return out


def suggestion(
    session: Session, view: DayView, refs: list[Ref], at: datetime | None
) -> mix.Suggestion | None:
    have = {mix.mix_key(t.key for t in r.parts) for r in refs if r.kind == "mix"}
    return mix.suggest(view, have, rejected_mixes(session, view.senior.id), at)


def suggestion_out(s: mix.Suggestion) -> ZoneMixSuggestion:
    names = [BY_KEY[k].name.removesuffix(" ZONE") for k in s.parts]
    why = (
        f"즐겨 보신 '{s.anchor}'처럼 {'·'.join(names)}이(가) 이어지는 방송을 모았어요."
        if s.anchor_from == "watched"
        else f"자주 보신 {'·'.join(names)} 방송을 한데 모았어요."
    )
    return ZoneMixSuggestion(
        key=s.key,
        name=s.name,
        parts=list(s.parts),
        part_names=names,
        anchor=s.anchor,
        anchor_from=s.anchor_from,
        why=why,
        count=len(s.slots),
        bridge=s.bridge,
        preview=[item(x) for x in s.slots[:3]],
    )


def ordered(refs: list[Ref], view: DayView) -> list[Ref]:
    """조합 ZONE 은 그대로 맨 앞, 테마 ZONE 은 요즘 많이 본 순 (기록 없으면 화면 순서). 12/8 시험에서 고정 순서라
    '나의 ZONE' 1위가 요리 애호가 말고는 안 맞던 것."""
    w = taste.by_theme(view.logs, view.day)
    mixes = [r for r in refs if r.kind == "mix"]
    themes_ = [r for r in refs if r.kind != "mix"]
    pos = {r.ref: i for i, r in enumerate(themes_)}
    return mixes + sorted(themes_, key=lambda r: (-round(w.get(r.parts[0].key, 0.0), 6), pos[r.ref]))


def zone_list(session: Session, senior_id: str, day: date, at: datetime | None) -> ZoneListResponse:
    view = read_day(session, senior_id, day)
    refs = ordered(my_refs(session, senior_id), view)
    cards = []
    for r in refs:
        slots = plan_of(session, view, r, at)
        now, nxt = _now_next(slots, at)
        cards.append(
            ZoneCard(
                ref=r.ref,
                name=r.name,
                sub=r.sub,
                kind=r.kind,
                parts=[t.key for t in r.parts],
                count=len(slots),
                now=now,
                next=nxt,
            )
        )
    s = suggestion(session, view, refs, at)
    return ZoneListResponse(
        senior_id=senior_id,
        date=day.isoformat(),
        zones=cards,
        mix_suggestion=suggestion_out(s) if s else None,
    )


def schedule_out(
    senior_id: str,
    day: date,
    r: Ref,
    slots: list[Slot],
    at: datetime | None,
    change: ZoneChange | None = None,
) -> ZoneScheduleResponse:
    empty = None
    if not slots:
        empty = (
            "오늘 남은 시간엔 이 ZONE에 맞는 방송이 없어요." if at else "오늘은 이 ZONE에 맞는 방송이 없어요."
        )
    return ZoneScheduleResponse(
        senior_id=senior_id,
        date=day.isoformat(),
        ref=r.ref,
        name=r.name,
        items=[item(s) for s in slots],
        empty_reason=empty,
        change=change,
    )


def zone_schedule(
    session: Session, senior_id: str, ref: str, day: date, at: datetime | None
) -> ZoneScheduleResponse:
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    return schedule_out(senior_id, day, r, plan_of(session, view, r, at), at)


# ── 취향 더하기(더 깊게) · 넓히기(새롭게) ──


def _facet_titles(view: DayView) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c in view.cands:
        for f in facets_of(c.program):
            titles = out.setdefault(f, [])
            if c.program.title not in titles:
                titles.append(c.program.title)
    return out


def taste_options(session: Session, senior_id: str, ref: str, day: date) -> list[ZoneTasteOption]:
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    slots = plan_of(session, view, r, None)
    today = _facet_titles(view)
    enough = {f for f, ts in today.items() if len(ts) >= config.FORK_MIN_ITEMS}
    mins: dict[str, float] = {}
    for s in slots:
        for f in facets_of(s.program):
            mins[f] = mins.get(f, 0.0) + s.minutes
    own = [f for t in r.parts for f in t.facets]
    ranked = sorted((f for f in mins if f in enough), key=lambda f: (-mins[f], f))
    deeper = ranked[0] if ranked else next((f for f in own if f in enough), None)
    if deeper is None:
        return []
    out = [
        ZoneTasteOption(
            direction="deeper", facet=deeper, say=FACETS[deeper]["say"], examples=today[deeper][:3]
        )
    ]
    wider = next((f for f in FACETS[deeper]["wider"] if f in enough and f != deeper), None)
    if wider:
        out.append(
            ZoneTasteOption(
                direction="wider", facet=wider, say=FACETS[wider]["say"], examples=today[wider][:3]
            )
        )
    return out


def choose_taste(
    session: Session, senior_id: str, ref: str, direction: str, day: date, at: datetime | None
) -> ZoneScheduleResponse:
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    before = plan_of(session, view, r, at)
    if direction == "keep":
        return schedule_out(senior_id, day, r, before, at)
    opt = next((o for o in taste_options(session, senior_id, ref, day) if o.direction == direction), None)
    if opt is None:
        raise BadRequest("오늘은 고를 수 있는 방송이 없어요")
    session.add(
        ZoneSignal(senior_id=senior_id, ref=ref, direction=direction, facet=opt.facet, date=day.isoformat())
    )
    session.commit()
    after = plan_of(session, view, r, at)
    old, new = {s.program.id for s in before}, {s.program.id for s in after}
    why = (
        f"'{opt.say}'을(를) 좋아하셔서 비슷한 방송을 더 넣었어요."
        if direction == "deeper"
        else f"'{opt.say}'도 함께 보실 수 있게 넓혔어요."
    )
    change = ZoneChange(
        direction=direction,
        facet=opt.facet,
        say=opt.say,
        why=why,
        added=[s.program.title for s in after if s.program.id not in old],
        removed=[s.program.title for s in before if s.program.id not in new],
    )
    return schedule_out(senior_id, day, r, after, at, change)


def undo_taste(
    session: Session, senior_id: str, ref: str, day: date, at: datetime | None
) -> ZoneScheduleResponse:
    resolve(session, senior_id, ref)
    last = session.scalars(
        select(ZoneSignal)
        .where(ZoneSignal.senior_id == senior_id, ZoneSignal.ref == ref, ZoneSignal.active)
        .order_by(ZoneSignal.id.desc())
    ).first()
    if last is None:
        raise BadRequest("되돌릴 변경이 없어요")
    last.active = False
    session.commit()
    return zone_schedule(session, senior_id, ref, day, at)


# ── 조합 ZONE 더하기 · 거절 · 지우기 ──


def add_mix(session: Session, senior_id: str, key: str, name: str | None, day: date) -> ZoneCard:
    parts = mix.parts_of(key)
    if parts is None:
        raise BadRequest(f"조합할 수 없는 열쇠예요: {key}")
    view = read_day(session, senior_id, day)
    refs = my_refs(session, senior_id)
    key = mix.mix_key(parts)
    if any(r.kind == "mix" and mix.mix_key(t.key for t in r.parts) == key for r in refs):
        raise BadRequest("이미 있는 ZONE이에요")
    if not name:
        s = suggestion(session, view, refs, None)
        name = s.name if s and s.key == key else mix.default_name(parts)
    z = Zone(senior_id=senior_id, name=name, origin=mix.ORIGIN + key)
    session.add(z)
    session.commit()
    r = resolve(session, senior_id, f"zone:{z.id}")
    slots = plan_of(session, view, r, None)
    return ZoneCard(
        ref=r.ref,
        name=r.name,
        sub=r.sub,
        kind="mix",
        parts=list(parts),
        count=len(slots),
        next=item(slots[0]) if slots else None,
    )


def reject_mix(session: Session, senior_id: str, key: str, day: date) -> None:
    parts = mix.parts_of(key)
    if parts is None:
        raise BadRequest(f"조합할 수 없는 열쇠예요: {key}")
    read_day(session, senior_id, day)  # 없는 어르신이면 SeniorNotFound
    session.add(
        ZoneRejection(senior_id=senior_id, kind="mix", value=mix.mix_key(parts), date=day.isoformat())
    )
    session.commit()


def remove(session: Session, senior_id: str, ref: str, day: date) -> None:
    """조합 ZONE = 지움(기록 보존) + 같은 조합 REJECT_DAYS 일 다시 안 권함. 기본 테마 = 목록에서 숨김."""
    r = resolve(session, senior_id, ref)
    if r.zone is not None:
        r.zone.active = False
        key = mix.mix_key(t.key for t in r.parts)
        session.add(ZoneRejection(senior_id=senior_id, kind="mix", value=key, date=day.isoformat()))
    else:
        row = session.scalars(
            select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.ref == ref)
        ).first()
        if row is None:
            session.add(ZoneSetting(senior_id=senior_id, ref=ref, hidden=True))
        else:
            row.hidden = True
    session.commit()
