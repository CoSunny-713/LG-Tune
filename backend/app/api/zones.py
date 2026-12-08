"""ZONE 저장·API (Z2, 결정 D63 · 설계/ZONE_설계.md 3·6·7절).

경로는 /api/schedules/{senior_id}/zones… — schedules 라우터에 붙여서 main.py 를 고치지 않고 등록.
- GET    /zones?date=            목록 (즐겨찾기 먼저) + 오늘의 제안 1개
- POST   /zones                  만들기 (직접 요청 또는 제안 승인)
- PATCH  /zones/{id}             이름·즐겨찾기 바꾸기
- DELETE /zones/{id}             지우기 (active=False, 기록 보존) — 그 주제는 14일 동안 다시 제안 안 함
- POST   /zones/suggestion/reject  제안 거절 → 14일 동안 같은 주제 제안 안 함
- POST   /zones/mix              두 취향을 합친 ZONE 제안 승인 → 만들기 (D105)
- POST   /zones/mix/reject       합친 ZONE 제안 거절 → 14일 동안 같은 짝 제안 안 함
- GET    /zones/{id}/schedule?at=  ZONE 편성표 (그때 계산, 하루표 plan_items 안 바뀜)
- GET    /zones/categories?at=   카테고리 기본 ZONE 목록 (취향 순, D67)
- GET    /zones/categories/{key}/schedule?at=  카테고리 ZONE 오늘 편성표
만들기·추가·관리(D82: 나의 ZONE 목록·숨기기·순서·칩·미리 보기·탐색)는 api/zone_manage.py.
"""

from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import (
    CategoryZone,
    CategoryZoneListResponse,
    ScheduleResponse,
    Zone,
    ZoneCreate,
    ZoneFill,
    ZoneListResponse,
    ZoneMixPreview,
    ZoneMixRequest,
    ZoneMixSuggestion,
    ZoneRejectRequest,
    ZoneTopicBody,
    ZoneUpdate,
)
from ..engine import config, zone_core, zone_mix
from ..engine.planner import wake_and_sleep
from ..engine.service import SeniorNotFound, plan_day_of, to_items
from ..engine.zone import ZoneTopic, build_zone_plan, category_topic, suggest_zones
from ..engine.zone_shelf import Fill, Lookahead, zone_fill
from ..models.db import Senior, WatchLog, ZoneRejection, ZoneSetting
from ..models.db import Zone as ZoneRow
from .schedules import (
    DEMO_DATE,
    check_at,
    check_day,
    get_session,
)  # schedules 맨 아래에서 이 파일을 import (그 전에 정의됨)

router = APIRouter()


TOPIC_MAX_ITEMS, TOPIC_MAX_LEN = 20, 40  # 주제 칸마다 개수·글자 상한 (레드팀 H2·L2)


def _name(text: str) -> str:
    """공백만 있는 이름은 commit 전에 422 (저장 뒤 응답 검사에서 500 나고 목록이 계속 깨지던 것, 레드팀 H2)."""
    name = text.strip()
    if not name:
        raise HTTPException(422, "ZONE 이름을 적어 주세요")
    return name


def _clean(values: list[str]) -> list[str]:
    out = [x.strip() for x in values if x.strip()]
    if len(out) > TOPIC_MAX_ITEMS or any(len(x) > TOPIC_MAX_LEN for x in out):
        raise HTTPException(422, f"주제는 칸마다 {TOPIC_MAX_ITEMS}개·{TOPIC_MAX_LEN}자까지예요")
    return out


TOPIC_KEYS = ("genres", "series", "cast", "keywords")


def clean_topic(req) -> dict[str, list[str]]:
    topic = {k: _clean(getattr(req, k)) for k in TOPIC_KEYS}
    if not any(topic.values()):
        raise HTTPException(422, "장르·시리즈·출연자·키워드 중 하나는 있어야 해요")
    return topic


def _senior(session: Session, senior_id: str) -> Senior:
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    return senior


def _zone(session: Session, senior_id: str, zone_id: int) -> ZoneRow:
    z = session.get(ZoneRow, zone_id)
    if z is None or z.senior_id != senior_id or not z.active:
        raise HTTPException(404, f"없는 ZONE 이에요: {zone_id}")
    return z


def _topic(z: ZoneRow) -> ZoneTopic:
    key = zone_mix.key_of_origin(z.origin)
    if key and zone_mix.pair_of(key):
        return zone_mix.topic_of(key, name=z.name, ref=f"zone:{z.id}")
    return ZoneTopic(
        name=z.name,
        genres=tuple(z.genres or []),
        series=tuple(z.series or []),
        cast=tuple(z.cast or []),
        keywords=tuple(z.keywords or []),
        ref=f"zone:{z.id}",
    )


def fill_out(f: Fill) -> ZoneFill:
    return ZoneFill(
        status=f.status,
        item_count=f.item_count,
        minutes=f.minutes,
        taste=f.taste,
        reason=f.reason,
        next_date=f.next_date.isoformat() if f.next_date else None,
    )


def _out(z: ZoneRow, fill: Fill | None = None) -> Zone:
    return Zone(
        fill=fill_out(fill) if fill else None,
        id=z.id,
        name=z.name,
        genres=list(z.genres or []),
        series=list(z.series or []),
        cast=list(z.cast or []),
        keywords=list(z.keywords or []),
        origin="mix" if zone_mix.key_of_origin(z.origin) else z.origin,
        mix=list(zone_mix.pair_of(zone_mix.key_of_origin(z.origin) or "") or []),
        favorite=z.favorite,
    )


def active_zones(session: Session, senior_id: str) -> list[ZoneRow]:
    return list(
        session.scalars(
            select(ZoneRow)
            .where(ZoneRow.senior_id == senior_id, ZoneRow.active)
            .order_by(ZoneRow.favorite.desc(), ZoneRow.id)
        )
    )


def recent_logs(session: Session, senior_id: str, day: date) -> list[WatchLog]:
    """ZONE 제안이 보는 기록 (그날 전 ZONE_SUGGEST_DAYS 일)."""
    day_start = datetime.combine(day, datetime.min.time())
    return list(
        session.scalars(
            select(WatchLog)
            .where(
                WatchLog.senior_id == senior_id,
                WatchLog.started_at < day_start,
                WatchLog.started_at >= day_start - timedelta(days=config.ZONE_SUGGEST_DAYS + 1),
            )
            .order_by(WatchLog.started_at, WatchLog.id)
        )
    )


def rejected_on(session: Session, senior_id: str, day: date) -> dict[tuple[str, str], date]:
    """{(genre|cast, 값): 마지막 거절 날짜}. 가상 날짜 기준이라 그날 뒤의 거절은 아직 없던 일."""
    rejected: dict[tuple[str, str], date] = {}
    for r in session.scalars(
        select(ZoneRejection).where(ZoneRejection.senior_id == senior_id).order_by(ZoneRejection.id)
    ):
        d = date.fromisoformat(r.date)
        if d <= day:
            rejected[(r.kind, r.value)] = max(d, rejected.get((r.kind, r.value), d))
    return rejected


def _list(session: Session, senior_id: str, day: date) -> ZoneListResponse:
    rows = active_zones(session, senior_id)
    logs = recent_logs(session, senior_id, day)
    sug = suggest_zones(logs, [_topic(z) for z in rows], day, rejected_on(session, senior_id, day))
    suggestion = (
        ZoneTopicBody(name=sug[0].name, genres=list(sug[0].genres), cast=list(sug[0].cast)) if sug else None
    )
    return ZoneListResponse(
        senior_id=senior_id,
        zones=[_out(z) for z in rows],
        suggestion=suggestion,
        mix_suggestion=_mix_suggestion(session, senior_id, day, rows, logs),
    )


def _mix_suggestion(
    session: Session, senior_id: str, day: date, rows: list[ZoneRow], logs
) -> ZoneMixSuggestion | None:
    """두 취향을 합친 ZONE 제안 (D105). 콘텐츠는 그날 아침(기상)부터 취침까지로 확인."""
    if len(rows) >= config.ZONE_MAX_CUSTOM:
        return None
    i = zone_core.load(session, senior_id, day)
    now = wake_and_sleep(i.senior, day)[0]
    have = {k for z in rows if (k := zone_mix.key_of_origin(z.origin))}
    rejected = {v: d for (kind, v), d in rejected_on(session, senior_id, day).items() if kind == "mix"}
    s = zone_mix.suggest(i, logs, have, rejected, now)
    if s is None:
        return None
    names = [zone_mix.category(k)["name"] for k in s.parts]
    topic = zone_mix.topic_of(s.key)
    joined = "·".join(names)
    return ZoneMixSuggestion(
        key=s.key,
        name=s.name,
        parts=list(s.parts),
        part_names=names,
        why=(
            f"‘{s.anchor}’처럼 {joined} 방송을 즐겨 보셔서 하나로 모았어요"
            if s.anchor_from == "watched"
            else f"{joined} 방송을 다 자주 보셔서 하나로 모았어요"
        ),
        anchor=s.anchor,
        anchor_from=s.anchor_from,
        items=s.items,
        bridge=s.bridge,
        preview=[
            ZoneMixPreview(title=e.title, start=e.start, both=zone_mix.part_hits(topic, e.source) >= 2)
            for e in s.preview
        ],
    )


@router.get("/{senior_id}/zones", response_model=ZoneListResponse)
def list_zones(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> ZoneListResponse:
    _senior(session, senior_id)
    return _list(session, senior_id, check_day(day or DEMO_DATE))


@router.post("/{senior_id}/zones", response_model=Zone, status_code=201)
def create_zone(
    senior_id: str,
    req: ZoneCreate,
    session: Annotated[Session, Depends(get_session)],
    at: Annotated[
        datetime | None, Query(description="가상 시각 (선택). 주면 응답 fill 에 채워짐 정보·못 채우는 이유")
    ] = None,
) -> Zone:
    """만들기. 오늘 못 채우는 주제여도 저장은 한다 (편성표는 날마다 바뀜) — 대신 fill 로 이유를 돌려준다 (D82)."""
    _senior(session, senior_id)
    name = _name(req.name)
    topic = clean_topic(req)
    have = active_zones(session, senior_id)
    if any(all(set(getattr(z, k) or []) == set(topic[k]) for k in TOPIC_KEYS) for z in have):
        raise HTTPException(409, "같은 주제의 ZONE 이 이미 있어요")
    if len(have) >= config.ZONE_MAX_CUSTOM:
        raise HTTPException(
            409, f"ZONE 은 {config.ZONE_MAX_CUSTOM}개까지 만들 수 있어요. 안 쓰는 ZONE 을 지워 주세요"
        )
    inputs = _inputs_at(session, senior_id, at) if at else None  # 시각이 틀리면 저장 전에 422
    z = ZoneRow(senior_id=senior_id, name=name, origin=req.origin, **topic)
    session.add(z)
    session.commit()
    fill = zone_fill(inputs, _topic(z), at, Lookahead(session, inputs))[1] if inputs else None
    return _out(z, fill)


@router.patch("/{senior_id}/zones/{zone_id}", response_model=Zone)
def update_zone(
    senior_id: str, zone_id: int, req: ZoneUpdate, session: Annotated[Session, Depends(get_session)]
) -> Zone:
    z = _zone(session, senior_id, zone_id)
    if req.name is not None:
        z.name = _name(req.name)
    if req.favorite is not None:
        z.favorite = req.favorite
    changed = {k: _clean(getattr(req, k)) for k in TOPIC_KEYS if getattr(req, k) is not None}
    if changed:
        if not any({**{k: getattr(z, k) or [] for k in TOPIC_KEYS}, **changed}.values()):
            raise HTTPException(422, "장르·시리즈·출연자·키워드 중 하나는 있어야 해요")
        for k, v in changed.items():
            setattr(z, k, v)
    session.commit()
    return _out(z)


@router.delete("/{senior_id}/zones/{zone_id}", status_code=204)
def delete_zone(
    senior_id: str,
    zone_id: int,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> Response:
    """지우기 = active False. 그 장르·출연자는 거절과 똑같이 14일 동안 다시 제안 안 함 (지운 다음 날 또 제안 X)."""
    z = _zone(session, senior_id, zone_id)
    z.active = False
    on = check_day(day or DEMO_DATE).isoformat()
    mix_key = zone_mix.key_of_origin(z.origin)
    pairs = (("mix", [mix_key]),) if mix_key else (("genre", z.genres), ("cast", z.cast))
    for kind, values in pairs:
        for v in values or []:
            session.add(ZoneRejection(senior_id=senior_id, kind=kind, value=v, date=on))
    for row in session.scalars(
        select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.ref == f"zone:{zone_id}")
    ):
        session.delete(row)  # 숨기기·순서 설정도 같이 지움
    session.commit()
    return Response(status_code=204)


@router.post("/{senior_id}/zones/suggestion/reject", response_model=ZoneListResponse)
def reject_suggestion(
    senior_id: str, req: ZoneRejectRequest, session: Annotated[Session, Depends(get_session)]
) -> ZoneListResponse:
    _senior(session, senior_id)
    try:
        on = check_day(date.fromisoformat(req.date))
    except ValueError:
        raise HTTPException(422, f"없는 날짜예요: {req.date}") from None
    session.add(ZoneRejection(senior_id=senior_id, kind=req.kind, value=req.value, date=on.isoformat()))
    session.commit()
    return _list(session, senior_id, on)


def _mix_key(key: str) -> str:
    parts = zone_mix.parts_of(key)
    if parts is None:
        raise HTTPException(404, f"묶을 수 없는 조합이에요: {key}")
    return zone_mix.mix_key(parts)


def _req_day(s: str) -> date:
    try:
        return check_day(date.fromisoformat(s))
    except ValueError:
        raise HTTPException(422, f"없는 날짜예요: {s}") from None


@router.post("/{senior_id}/zones/mix", response_model=Zone, status_code=201)
def accept_mix(
    senior_id: str, req: ZoneMixRequest, session: Annotated[Session, Depends(get_session)]
) -> Zone:
    """두 취향을 합친 ZONE 제안 승인 → 나의 ZONE 에 생김 (D105). 오늘 제안이 없던 짝이어도 만들 수는 있음 (직접 요청)."""
    _senior(session, senior_id)
    key = _mix_key(req.key)
    on = _req_day(req.date)
    have = active_zones(session, senior_id)
    if any(zone_mix.key_of_origin(z.origin) == key for z in have):
        raise HTTPException(409, "같은 주제의 ZONE 이 이미 있어요")
    if len(have) >= config.ZONE_MAX_CUSTOM:
        raise HTTPException(
            409, f"ZONE 은 {config.ZONE_MAX_CUSTOM}개까지 만들 수 있어요. 안 쓰는 ZONE 을 지워 주세요"
        )
    topic = zone_mix.topic_of(key)
    if req.name:
        name = _name(req.name)
    else:  # 오늘 제안된 조합이면 제안 이름('백반여행 ZONE'), 아니면 기본 이름
        sug = _mix_suggestion(session, senior_id, on, have, recent_logs(session, senior_id, on))
        name = sug.name if sug and sug.key == key else topic.name
    z = ZoneRow(
        senior_id=senior_id,
        name=name,
        origin=zone_mix.origin_of(key),
        genres=list(topic.genres),
        keywords=list(topic.keywords),
    )
    session.add(z)
    session.commit()
    return _out(z)


@router.post("/{senior_id}/zones/mix/reject", response_model=ZoneListResponse)
def reject_mix(
    senior_id: str, req: ZoneMixRequest, session: Annotated[Session, Depends(get_session)]
) -> ZoneListResponse:
    _senior(session, senior_id)
    key, on = _mix_key(req.key), _req_day(req.date)
    session.add(ZoneRejection(senior_id=senior_id, kind="mix", value=key, date=on.isoformat()))
    session.commit()
    return _list(session, senior_id, on)


@router.get("/{senior_id}/zones/{zone_id}/schedule", response_model=ScheduleResponse)
def zone_schedule(
    senior_id: str,
    zone_id: int,
    session: Annotated[Session, Depends(get_session)],
    at: Annotated[datetime, Query(description="가상 시각 (필수). 이때부터 취침까지 짬")],
) -> ScheduleResponse:
    """ZONE 편성표: 들어온 그때 계산해서 보여 줌. 하루표 저장(plan_items)은 안 바뀜."""
    check_at(at)
    z = _zone(session, senior_id, zone_id)
    return topic_schedule(session, _inputs_at(session, senior_id, at), _topic(z), at)


def topic_schedule(session: Session, inputs, topic: ZoneTopic, at: datetime) -> ScheduleResponse:
    """ZONE 편성표 응답. 칸이 없으면 empty_reason 에 이유 (조용히 비우지 않음, D82)."""
    plan, fill = zone_fill(inputs, topic, at, Lookahead(session, inputs))
    return ScheduleResponse(
        senior_id=inputs.senior.id,
        date=inputs.day.isoformat(),
        items=to_items(session, plan),
        empty_reason=fill.reason,
    )


def _category_topic(key: str) -> ZoneTopic:
    c = next((c for c in config.CATEGORY_ZONES if c["key"] == key), None)
    if c is None:
        raise HTTPException(404, f"없는 카테고리예요: {key}")
    return category_topic(c)


def _inputs_at(session: Session, senior_id: str, at: datetime):
    check_at(at)
    day = plan_day_of(_senior(session, senior_id), at)
    try:
        return zone_core.load(session, senior_id, day)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None


@router.get("/{senior_id}/zones/categories", response_model=CategoryZoneListResponse)
def list_category_zones(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    at: Annotated[datetime, Query(description="가상 시각 (필수). 이때부터 취침까지로 칸을 셈")],
) -> CategoryZoneListResponse:
    """카테고리 기본 ZONE 목록 (D67). 순서 = 오늘 편성 칸 평균 취향 점수 높은 순 → 칸 없는 건 맨 뒤 (같으면 config 순)."""
    inputs = _inputs_at(session, senior_id, at)
    out = []
    for c in config.CATEGORY_ZONES:
        plan = build_zone_plan(inputs, _category_topic(c["key"]), at)
        n = len(plan.entries)
        out.append(
            CategoryZone(
                key=c["key"],
                name=c["name"],
                item_count=n,
                minutes=sum(e.minutes for e in plan.entries),
                taste=round(sum(e.score for e in plan.entries) / n, 3) if n else 0.0,
                empty_reason=plan.notes.get("ZONE") if not n else None,
            )
        )
    order = {c["key"]: k for k, c in enumerate(config.CATEGORY_ZONES)}
    out.sort(key=lambda z: (z.item_count == 0, -z.taste, order[z.key]))
    return CategoryZoneListResponse(senior_id=senior_id, at=at, categories=out)


@router.get("/{senior_id}/zones/categories/{key}/schedule", response_model=ScheduleResponse)
def category_zone_schedule(
    senior_id: str,
    key: str,
    session: Annotated[Session, Depends(get_session)],
    at: Annotated[datetime, Query(description="가상 시각 (필수). 이때부터 취침까지 짬")],
) -> ScheduleResponse:
    """카테고리 ZONE 오늘 편성표: 들어온 그때 계산. 하루표 저장(plan_items)은 안 바뀜."""
    topic = _category_topic(key)
    return topic_schedule(session, _inputs_at(session, senior_id, at), topic, at)


# 만들기·추가·관리 (D82): 이 파일의 도우미를 쓰므로 맨 아래에서 등록
from .zone_manage import router as manage_router

router.include_router(manage_router)
