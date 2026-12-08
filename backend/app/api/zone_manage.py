"""ZONE 만들기·추가·관리 (결정 D82, 사용자 11/30 · 피그마 UX SCREEN KIT 07 만들기·09 탐색·10 관리).

기본(카테고리) ZONE 은 그대로 자동으로 깔려 있고(D67), 원하는 분만 만들고·숨기고·순서를 바꾼다.
경로는 /api/schedules/{senior_id}/zones… (zones.py 라우터에 붙임 → main.py 안 고침).
- GET   /zones/my?at=&include_hidden=   나의 ZONE: 기본 + 만든 것 한 목록, ZONE 마다 채워짐(fill)
- PATCH /zones/my/{ref}                 숨기기·다시 보이기 (ref = cat:music | zone:3)
- PUT   /zones/my/order                 순서 저장 (빈 목록 = 자동 순서)
- GET   /zones/my/{ref}/schedule?at=    ZONE 편성표 (기본·만든 것 같은 경로)
- GET   /zones/options?at=              만들기 화면 칩 (오늘 틀 수 있는 장르·출연자, 취향 순)
- POST  /zones/preview?at=              저장 전에 채워지는지 미리 보기 (저장 안 함)
- GET   /zones/explore?at=              추가할 만한 ZONE (숨긴 것 + 반복 시청·취향에서 나온 것)
- GET   /zones/my/{ref}/fork?at=        취향 갈림길: 더 깊게 / 새롭게 카드 (D97)
- POST  /zones/my/{ref}/fork?at=        고르기 (deeper | wider | keep) → 바뀐 편성 + 한 줄
- GET   /zones/my/{ref}/change?at=      지금 편성이 고른 방향 때문에 달라진 것 (한 줄·추가됨·되돌리기 여부)
- POST  /zones/my/{ref}/fork/undo?at=   되돌리기 → 원래 편성
만들기·이름/주제 고치기·지우기는 zones.py (POST·PATCH·DELETE /zones…).
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import (
    MyZone,
    MyZoneListResponse,
    ScheduleResponse,
    ZoneCandidate,
    ZoneChange,
    ZoneChangedItem,
    ZoneChip,
    ZoneExploreResponse,
    ZoneFork,
    ZoneForkCard,
    ZoneForkChoice,
    ZoneOptionsResponse,
    ZoneOrder,
    ZonePreview,
    ZoneSettingOut,
    ZoneSettingUpdate,
    ZoneTopicIn,
)
from ..engine import config, zone_fork
from ..engine.agents.registry import shown_categories
from ..engine.service import DayInputs, to_items
from ..engine.zone import ZoneTopic, suggest_zones
from ..engine.zone_shelf import Lookahead, candidates, chips, fill_of, zone_fill
from ..models.db import ZoneSetting
from .schedules import get_session
from .zones import (
    _category_topic,
    _inputs_at,
    _senior,
    _topic,
    active_zones,
    clean_topic,
    fill_out,
    recent_logs,
    rejected_on,
    topic_schedule,
)

router = APIRouter()

At = Annotated[datetime, Query(description="가상 시각 (필수). 이때부터 취침까지로 셈")]
Db = Annotated[Session, Depends(get_session)]


def _shelf(session: Session, senior_id: str) -> list[tuple[str, str, ZoneTopic, bool]]:
    """그분의 ZONE 전부 (ref, kind, 주제, 즐겨찾기) — 자동 순서의 바탕: 기본 ZONE(config 순) → 만든 ZONE(만든 순)."""
    out = [(f"cat:{c['key']}", "basic", _category_topic(c["key"]), False) for c in shown_categories()]
    rows = sorted(active_zones(session, senior_id), key=lambda z: z.id)
    return out + [(f"zone:{z.id}", "custom", _topic(z), z.favorite) for z in rows]


def _settings(session: Session, senior_id: str) -> dict[str, ZoneSetting]:
    rows = session.scalars(
        select(ZoneSetting).where(ZoneSetting.senior_id == senior_id).order_by(ZoneSetting.id)
    )
    return {r.ref: r for r in rows}


def _my_zones(
    session: Session, senior_id: str, inputs: DayInputs, at: datetime, hidden: bool | None
) -> tuple[list[MyZone], bool, int]:
    """나의 ZONE (정렬됨), 직접 정한 순서가 있나, 숨긴 수. hidden: None=전부 / False=보이는 것만 / True=숨긴 것만.
    안 보여 줄 ZONE 은 편성을 짜지 않는다."""
    settings = _settings(session, senior_id)
    ahead = Lookahead(session, inputs)
    shelf = _shelf(session, senior_id)
    is_hidden = lambda ref: ref in settings and settings[ref].hidden
    rows = []
    for base, (ref, kind, topic, favorite) in enumerate(shelf):
        if hidden is not None and is_hidden(ref) != hidden:
            continue
        fill = zone_fill(inputs, topic, at, ahead)[1]
        position = settings[ref].position if ref in settings else None
        auto = (not favorite, fill.item_count == 0, -fill.taste, base)
        zone = MyZone(
            ref=ref,
            kind=kind,
            name=topic.name,
            genres=list(topic.genres),
            series=list(topic.series),
            cast=list(topic.cast),
            keywords=list(topic.keywords),
            hidden=is_hidden(ref),
            favorite=favorite,
            fill=fill_out(fill),
            theme_name=_theme(ref),
            facets=list(topic.tags),
        )
        rows.append(((position is None, position or 0, *auto), zone))
    rows.sort(key=lambda r: r[0])
    known = {ref for ref, *_ in shelf}
    ordered = any(s.position is not None for ref, s in settings.items() if ref in known)
    return [z for _, z in rows], ordered, sum(1 for ref in known if is_hidden(ref))


def _theme(ref: str) -> str | None:
    kind, _, key = ref.partition(":")
    return next((c.get("theme") for c in config.CATEGORY_ZONES if kind == "cat" and c["key"] == key), None)


def _known(session: Session, senior_id: str, ref: str) -> tuple[str, ZoneTopic]:
    for known, _, topic, _ in _shelf(session, senior_id):
        if known == ref:
            return known, topic
    raise HTTPException(404, f"없는 ZONE 이에요: {ref}")


@router.get("/{senior_id}/zones/my", response_model=MyZoneListResponse)
def my_zones(senior_id: str, session: Db, at: At, include_hidden: bool = False) -> MyZoneListResponse:
    inputs = _inputs_at(session, senior_id, at)
    zones, ordered, n_hidden = _my_zones(session, senior_id, inputs, at, None if include_hidden else False)
    return MyZoneListResponse(senior_id=senior_id, at=at, ordered=ordered, hidden_count=n_hidden, zones=zones)


@router.put("/{senior_id}/zones/my/order", response_model=ZoneOrder)
def set_order(senior_id: str, req: ZoneOrder, session: Db) -> ZoneOrder:
    """순서 저장. 목록에 든 것이 그 순서로 앞에 오고, 안 든 것은 자동 순서로 뒤에. 빈 목록이면 전부 자동."""
    _senior(session, senior_id)
    known = {ref for ref, *_ in _shelf(session, senior_id)}
    if len(set(req.refs)) != len(req.refs) or not set(req.refs) <= known:
        raise HTTPException(422, "순서 목록에 없는 ZONE 이 있거나 같은 ZONE 이 두 번 들어 있어요")
    settings = _settings(session, senior_id)
    for row in settings.values():
        row.position = None
    for k, ref in enumerate(req.refs):
        if ref in settings:
            settings[ref].position = k
        else:
            session.add(ZoneSetting(senior_id=senior_id, ref=ref, position=k))
    session.commit()
    return ZoneOrder(refs=req.refs)


@router.patch("/{senior_id}/zones/my/{ref}", response_model=ZoneSettingOut)
def set_hidden(senior_id: str, ref: str, req: ZoneSettingUpdate, session: Db) -> ZoneSettingOut:
    """숨기기·다시 보이기. 기본 ZONE 은 지울 수 없고 숨기기만 됨. 숨겨도 편성표 경로는 그대로 열림."""
    _senior(session, senior_id)
    ref, _ = _known(session, senior_id, ref)
    row = _settings(session, senior_id).get(ref)
    if row is None:
        row = ZoneSetting(senior_id=senior_id, ref=ref)
        session.add(row)
    row.hidden = req.hidden
    session.commit()
    return ZoneSettingOut(ref=ref, hidden=row.hidden)


@router.get("/{senior_id}/zones/my/{ref}/schedule", response_model=ScheduleResponse)
def my_zone_schedule(senior_id: str, ref: str, session: Db, at: At) -> ScheduleResponse:
    """ZONE 편성표: 들어온 그때 계산. 하루표 저장(plan_items)은 안 바뀜. 비면 empty_reason."""
    inputs = _inputs_at(session, senior_id, at)
    return topic_schedule(session, inputs, _known(session, senior_id, ref)[1], at)


@router.get("/{senior_id}/zones/options", response_model=ZoneOptionsResponse)
def zone_options(senior_id: str, session: Db, at: At) -> ZoneOptionsResponse:
    genres, cast = chips(_inputs_at(session, senior_id, at), at)
    out = lambda cs: [ZoneChip(value=c.value, count=c.count, taste=c.taste) for c in cs]
    return ZoneOptionsResponse(senior_id=senior_id, at=at, genres=out(genres), cast=out(cast))


@router.post("/{senior_id}/zones/preview", response_model=ZonePreview)
def preview_zone(senior_id: str, req: ZoneTopicIn, session: Db, at: At) -> ZonePreview:
    inputs = _inputs_at(session, senior_id, at)
    topic = ZoneTopic(name="", **{k: tuple(v) for k, v in clean_topic(req).items()})
    plan, fill = zone_fill(inputs, topic, at, Lookahead(session, inputs))
    return ZonePreview(fill=fill_out(fill), items=to_items(session, plan)[: config.ZONE_PREVIEW_ITEMS])


@router.get("/{senior_id}/zones/explore", response_model=ZoneExploreResponse)
def explore_zones(senior_id: str, session: Db, at: At) -> ZoneExploreResponse:
    inputs = _inputs_at(session, senior_id, at)
    have = [topic for _, _, topic, _ in _shelf(session, senior_id)]
    rejected = rejected_on(session, senior_id, inputs.day)
    suggested = suggest_zones(recent_logs(session, senior_id, inputs.day), have, inputs.day, rejected)
    found = candidates(inputs, at, suggested, have, rejected, Lookahead(session, inputs))
    return ZoneExploreResponse(
        senior_id=senior_id,
        at=at,
        hidden=_my_zones(session, senior_id, inputs, at, True)[0],
        candidates=[
            ZoneCandidate(
                name=c.topic.name,
                genres=list(c.topic.genres),
                cast=list(c.topic.cast),
                basis=c.basis,
                fill=fill_out(c.fill),
            )
            for c in found
        ],
    )


def _card(c: zone_fork.Card | None) -> ZoneForkCard | None:
    if c is None:
        return None
    return ZoneForkCard(
        direction=c.direction,
        title=zone_fork.TITLES[c.direction],
        tag=c.tag,
        label=c.say,
        count=c.count,
        examples=list(c.examples),
    )


def _change(
    session: Session, inputs: DayInputs, ref: str, topic: ZoneTopic, at: datetime, c: zone_fork.Change
) -> ZoneChange:
    item = lambda e: ZoneChangedItem(
        program_id=e.program_id, channel_id=e.channel_id, title=e.title, start=e.start, end=e.end
    )
    sig = c.signal
    return ZoneChange(
        senior_id=inputs.senior.id,
        at=at,
        zone_ref=ref,
        direction=sig.direction if sig else None,
        tag=sig.tag if sig else None,
        label=config.ZONE_FACETS[sig.tag]["say"] if sig else None,
        summary=c.summary,
        changed=c.changed,
        can_undo=sig is not None,
        added=[item(e) for e in c.added],
        removed=[item(e) for e in c.removed],
        schedule=ScheduleResponse(
            senior_id=inputs.senior.id,
            date=inputs.day.isoformat(),
            items=to_items(session, c.plan),
            # 칸이 없을 때만 이유 (ZONE 편성표 경로와 같은 문장)
            empty_reason=fill_of(c.plan, topic, Lookahead(session, inputs)).reason,
        ),
    )


@router.get("/{senior_id}/zones/my/{ref}/fork", response_model=ZoneFork)
def zone_fork_cards(senior_id: str, ref: str, session: Db, at: At, program_id: str | None = None) -> ZoneFork:
    """취향 갈림길 (D97). 매 방송 끝마다 띄우지 말 것 — offer 가 true 일 때나 어르신이 직접 부를 때만."""
    inputs = _inputs_at(session, senior_id, at)
    ref, topic = _known(session, senior_id, ref)
    f = zone_fork.fork(inputs, topic, at, program_id)
    return ZoneFork(
        senior_id=senior_id,
        at=at,
        zone_ref=ref,
        zone_name=topic.name,
        theme_name=_theme(ref),
        question=zone_fork.QUESTION,
        offer=f.offer,
        deeper=_card(f.deeper),
        wider=_card(f.wider),
        keep_label=zone_fork.KEEP_LABEL,
    )


@router.post("/{senior_id}/zones/my/{ref}/fork", response_model=ZoneChange)
def choose_fork(senior_id: str, ref: str, req: ZoneForkChoice, session: Db, at: At) -> ZoneChange:
    """고르기. 그 ZONE 편성만 바뀐다 (종합 하루표·plan_items 는 그대로). keep 은 편성을 안 바꾸고 답만 기록."""
    inputs = _inputs_at(session, senior_id, at)
    ref, topic = _known(session, senior_id, ref)
    try:
        c = zone_fork.choose(session, inputs, topic, at, req.direction, req.tag, req.program_id)
    except zone_fork.NoCard:
        raise HTTPException(409, "지금은 그쪽으로 틀 수 있는 방송이 없어요") from None
    session.commit()
    return _change(session, inputs, ref, topic, at, c)


@router.get("/{senior_id}/zones/my/{ref}/change", response_model=ZoneChange)
def zone_change(senior_id: str, ref: str, session: Db, at: At) -> ZoneChange:
    inputs = _inputs_at(session, senior_id, at)
    ref, topic = _known(session, senior_id, ref)
    return _change(session, inputs, ref, topic, at, zone_fork.change_of(inputs, topic, at))


@router.post("/{senior_id}/zones/my/{ref}/fork/undo", response_model=ZoneChange)
def undo_fork(senior_id: str, ref: str, session: Db, at: At) -> ZoneChange:
    inputs = _inputs_at(session, senior_id, at)
    ref, topic = _known(session, senior_id, ref)
    try:
        c = zone_fork.undo(session, inputs, topic, at)
    except zone_fork.NothingToUndo:
        raise HTTPException(409, "되돌릴 게 없어요") from None
    session.commit()
    return _change(session, inputs, ref, topic, at, c)
