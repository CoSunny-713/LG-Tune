"""ZONE 저장·API (Z2, 결정 D63 · 설계/ZONE_설계.md 3·6·7절).

경로는 /api/schedules/{senior_id}/zones… — schedules 라우터에 붙여서 main.py 를 고치지 않고 등록.
- GET    /zones?date=            목록 (즐겨찾기 먼저) + 오늘의 제안 1개
- POST   /zones                  만들기 (직접 요청 또는 제안 승인)
- PATCH  /zones/{id}             이름·즐겨찾기 바꾸기
- DELETE /zones/{id}             지우기 (active=False, 기록 보존) — 그 주제는 14일 동안 다시 제안 안 함
- POST   /zones/suggestion/reject  제안 거절 → 14일 동안 같은 주제 제안 안 함
- GET    /zones/{id}/schedule?at=  ZONE 편성표 (그때 계산, 하루표 plan_items 안 바뀜)
- GET    /zones/categories?at=   카테고리 기본 ZONE 목록 (취향 순, D67)
- GET    /zones/categories/{key}/schedule?at=  카테고리 ZONE 오늘 편성표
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
    ZoneListResponse,
    ZoneRejectRequest,
    ZoneTopicBody,
    ZoneUpdate,
)
from ..engine import config
from ..engine.service import SeniorNotFound, load_inputs, plan_day_of, to_items
from ..engine.zone import ZoneTopic, build_zone_plan, suggest_zones
from ..models.db import Senior, WatchLog, ZoneRejection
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
    return ZoneTopic(
        name=z.name,
        genres=tuple(z.genres or []),
        series=tuple(z.series or []),
        cast=tuple(z.cast or []),
        keywords=tuple(z.keywords or []),
    )


def _out(z: ZoneRow) -> Zone:
    return Zone(
        id=z.id,
        name=z.name,
        genres=list(z.genres or []),
        series=list(z.series or []),
        cast=list(z.cast or []),
        keywords=list(z.keywords or []),
        origin=z.origin,
        favorite=z.favorite,
    )


def _list(session: Session, senior_id: str, day: date) -> ZoneListResponse:
    rows = list(
        session.scalars(
            select(ZoneRow)
            .where(ZoneRow.senior_id == senior_id, ZoneRow.active)
            .order_by(ZoneRow.favorite.desc(), ZoneRow.id)
        )
    )
    day_start = datetime.combine(day, datetime.min.time())
    logs = list(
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
    rejected: dict[tuple[str, str], date] = {}
    for r in session.scalars(
        select(ZoneRejection).where(ZoneRejection.senior_id == senior_id).order_by(ZoneRejection.id)
    ):
        d = date.fromisoformat(r.date)
        if d <= day:  # 가상 날짜 기준: 그날 뒤의 거절은 아직 없던 일
            rejected[(r.kind, r.value)] = max(d, rejected.get((r.kind, r.value), d))
    sug = suggest_zones(logs, [_topic(z) for z in rows], day, rejected)
    suggestion = (
        ZoneTopicBody(name=sug[0].name, genres=list(sug[0].genres), cast=list(sug[0].cast)) if sug else None
    )
    return ZoneListResponse(senior_id=senior_id, zones=[_out(z) for z in rows], suggestion=suggestion)


@router.get("/{senior_id}/zones", response_model=ZoneListResponse)
def list_zones(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> ZoneListResponse:
    _senior(session, senior_id)
    return _list(session, senior_id, check_day(day or DEMO_DATE))


@router.post("/{senior_id}/zones", response_model=Zone, status_code=201)
def create_zone(senior_id: str, req: ZoneCreate, session: Annotated[Session, Depends(get_session)]) -> Zone:
    _senior(session, senior_id)
    name = _name(req.name)
    topic = {k: _clean(getattr(req, k)) for k in ("genres", "series", "cast", "keywords")}
    if not any(topic.values()):
        raise HTTPException(422, "장르·시리즈·출연자·키워드 중 하나는 있어야 해요")
    z = ZoneRow(senior_id=senior_id, name=name, origin=req.origin, **topic)
    session.add(z)
    session.commit()
    return _out(z)


@router.patch("/{senior_id}/zones/{zone_id}", response_model=Zone)
def update_zone(
    senior_id: str, zone_id: int, req: ZoneUpdate, session: Annotated[Session, Depends(get_session)]
) -> Zone:
    z = _zone(session, senior_id, zone_id)
    if req.name is not None:
        z.name = _name(req.name)
    if req.favorite is not None:
        z.favorite = req.favorite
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
    for kind, values in (("genre", z.genres), ("cast", z.cast)):
        for v in values or []:
            session.add(ZoneRejection(senior_id=senior_id, kind=kind, value=v, date=on))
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
    day = plan_day_of(_senior(session, senior_id), at)
    try:
        inputs = load_inputs(session, senior_id, day)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    plan = build_zone_plan(inputs, _topic(z), at)
    return ScheduleResponse(senior_id=senior_id, date=day.isoformat(), items=to_items(session, plan))


def _category_topic(key: str) -> ZoneTopic:
    c = next((c for c in config.CATEGORY_ZONES if c["key"] == key), None)
    if c is None:
        raise HTTPException(404, f"없는 카테고리예요: {key}")
    return ZoneTopic(name=c["name"], genres=tuple(c["genres"]), keywords=tuple(c["keywords"]))


def _inputs_at(session: Session, senior_id: str, at: datetime):
    check_at(at)
    day = plan_day_of(_senior(session, senior_id), at)
    try:
        return load_inputs(session, senior_id, day)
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
    inputs = _inputs_at(session, senior_id, at)
    plan = build_zone_plan(inputs, topic, at)
    return ScheduleResponse(senior_id=senior_id, date=inputs.day.isoformat(), items=to_items(session, plan))
