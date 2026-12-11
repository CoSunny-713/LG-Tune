"""ZONE API (/api/zones). 팀 하루표 API(/api/schedules)와 따로 — 팀 파일은 안 고침.

GET    /api/zones/{senior_id}?date=&at=                 나의 ZONE 목록(타일) + 취향 조합 ZONE 제안 (04 홈 · 09)
GET    /api/zones/{senior_id}/{ref}?date=&at=           ZONE 편성 (06). ref = theme:food | zone:3
GET    /api/zones/{senior_id}/{ref}/taste?date=         취향 더하기·넓히기 고르기 (07)
GET    /api/zones/{senior_id}/{ref}/taste/ask?program_id=&watched_min=&date=   방송이 끝날 때: 카드를 띄울지 (07)
POST   /api/zones/{senior_id}/{ref}/taste               고름(deeper·wider·keep) 또는 무응답(skip) → 편성 + 바뀐 칸 표시
GET·PUT /api/zones/{senior_id}/settings                 '묻지 않기' 설정
POST   /api/zones/{senior_id}/{ref}/taste/undo          되돌리기 (08)
POST   /api/zones/{senior_id}/mix                       조합 ZONE 더하기 (09 '내 ZONE에 추가')
POST   /api/zones/{senior_id}/mix/reject                조합 ZONE 제안 거절 (09 '나중에')
POST   /api/zones/{senior_id}/{ref}/show?date=          숨긴 ZONE 을 앞에 두기 ('ZONE 더 보기'에서 고름 · 처음 설정 장르)
DELETE /api/zones/{senior_id}/{ref}?date=               조합 ZONE 지우기 · 테마 숨기기
POST   /api/zones/{senior_id}/voice · /voice/audio      음성 명령 뜻 파악 (voice_api.py)
WS     /api/zones/relay?room=&role=tv|remote             폰 리모컨 → TV 확인 화면 예비 중계 (relay.py)
GET    /api/zones/{senior_id}/{ref}/other?at=&program_id=&exclude=   이거 말고 딴 거: 같은 시각 그 ZONE 의 다음 후보 (저장·학습 없음)
GET    /api/zones/demo-videos?zone=                     시연용 대체 영상 목록 (유튜브 공식 채널, 실제 방송 아님 — demo_video.py)
GET    /api/zones/demo-videos/match?title=&genre=&date=&seq=&exclude=   칸 하나(하루표)에 틀 대체 영상 (exclude = 이거 말고 딴 거)
GET    /api/zones/{senior_id}/{ref}/videos?date=&at=    ZONE 편성 칸마다 틀 대체 영상
…      /api/zones/{senior_id}/features/…               ZONE 기능 (features_api.py: 지도·레시피·최애·공연·팬 캘린더·운동)
…      /api/zones/{viewer}/tv/setup · tv/plan           확인 화면 전용: 처음 설정 → 팀 엔진 하루표·ZONE 한 번에 (tvplan.py, 저장 없음)
…      /api/zones/{viewer}/tv/make · tv/search          확인 화면 전용: 말로 새 ZONE 만들기 · 홈 검색 (tvflow.py, 저장 없음)
"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..api.schedules import DEMO_DATE, get_session  # 팀 하루표 API 의 DB 연결 그대로 (읽기만 가져옴)
from ..engine.service import SeniorNotFound
from . import demo_video, pointbook, service
from .contracts import (
    ZoneCard,
    ZoneListResponse,
    ZoneMixRequest,
    ZoneOtherResponse,
    ZoneRejectRequest,
    ZoneScheduleResponse,
    ZoneSettings,
    ZoneTasteAsk,
    ZoneTasteRequest,
    ZoneTasteResponse,
)

router = APIRouter(prefix="/api/zones", tags=["zones"])
DB = Annotated[Session, Depends(get_session)]
Day = Annotated[date | None, Query(alias="date")]


def _day(d: date | str | None) -> date:
    try:
        return d if isinstance(d, date) else (date.fromisoformat(d) if d else DEMO_DATE)
    except ValueError:
        raise HTTPException(422, f"날짜 모양이 아니에요: {d}") from None


def _run(fn, *args):
    try:
        return fn(*args)
    except SeniorNotFound:
        raise HTTPException(404, "없는 어르신이에요") from None
    except service.ZoneNotFound as e:
        raise HTTPException(404, f"없는 ZONE이에요: {e}") from None
    except service.BadRequest as e:
        raise HTTPException(422, str(e)) from None


# ── 시연용 대체 영상 (고정 경로라 /{senior_id} 보다 먼저 둔다) ──
@router.get("/demo-videos", response_model=demo_video.DemoVideoList)
def demo_videos(zone: str | None = None) -> demo_video.DemoVideoList:
    return demo_video.listing(zone)


@router.get("/demo-videos/match", response_model=demo_video.DemoVideo | None)
def demo_video_match(
    title: str,
    genre: Annotated[list[str] | None, Query()] = None,
    day: Day = None,
    seq: Annotated[int, Query(ge=0)] = 0,
    exclude: Annotated[list[str] | None, Query(description="빼고 고를 영상 ID (이거 말고 딴 거)")] = None,
) -> demo_video.DemoVideo | None:
    return demo_video.match(title, genre, _day(day), seq, exclude)


# ── My Point 곳 사진 (실제 사진, 출처 장부 photos/credits.json · 명세 7절). 고정 경로라 /{senior_id} 보다 먼저 ──
# 사진 파일이 photos/ 에 있으면 그 파일, 없으면 장부의 위키미디어 공용 주소로 넘김 (받는 건 화면을 연 브라우저 — 서버는 밖에 안 나감)
@router.get("/photos", include_in_schema=False)
def place_photos() -> HTMLResponse:
    """사람이 한눈에 확인하는 쪽: 곳 이름 · 사진 · 출처. 사진이 그 곳이 맞는지 볼 때."""
    return HTMLResponse(pointbook.gallery_html())


@router.get("/photos/{name}", include_in_schema=False)
def place_photo(name: str) -> Response:
    file = pointbook.PHOTOS / name
    if "/" in name or ".." in name or file.suffix != ".jpg":
        raise HTTPException(404, "없는 사진이에요")
    if file.is_file():
        return FileResponse(file, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
    remote = pointbook.credits().get(name, {}).get("url", "")
    if not remote.startswith("https://"):
        raise HTTPException(404, "없는 사진이에요")
    return RedirectResponse(remote, status_code=307, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/{senior_id}", response_model=ZoneListResponse)
def list_zones(senior_id: str, session: DB, day: Day = None, at: datetime | None = None) -> ZoneListResponse:
    return _run(service.zone_list, session, senior_id, _day(day), at)


@router.post("/{senior_id}/mix", response_model=ZoneCard, status_code=201)
def add_mix(senior_id: str, req: ZoneMixRequest, session: DB) -> ZoneCard:
    return _run(service.add_mix, session, senior_id, req.key, req.name, _day(req.date))


@router.post("/{senior_id}/mix/reject", status_code=204)
def reject_mix(senior_id: str, req: ZoneRejectRequest, session: DB) -> Response:
    _run(service.reject_mix, session, senior_id, req.key, _day(req.date))
    return Response(status_code=204)


@router.get("/{senior_id}/settings", response_model=ZoneSettings)
def get_settings(senior_id: str, session: DB) -> ZoneSettings:
    return _run(service.settings_of, session, senior_id)


@router.put("/{senior_id}/settings", response_model=ZoneSettings)
def put_settings(senior_id: str, req: ZoneSettings, session: DB) -> ZoneSettings:
    return _run(service.save_settings, session, senior_id, req)


@router.get("/{senior_id}/{ref}/taste/ask", response_model=ZoneTasteAsk)
def should_ask(
    senior_id: str,
    ref: str,
    session: DB,
    program_id: str,
    watched_min: Annotated[float, Query(ge=0)],
    day: Day = None,
) -> ZoneTasteAsk:
    return _run(service.should_ask, session, senior_id, ref, program_id, watched_min, _day(day))


@router.get("/{senior_id}/{ref}", response_model=ZoneScheduleResponse)
def zone_schedule(
    senior_id: str, ref: str, session: DB, day: Day = None, at: datetime | None = None
) -> ZoneScheduleResponse:
    return _run(service.zone_schedule, session, senior_id, ref, _day(day), at)


@router.get("/{senior_id}/{ref}/other", response_model=ZoneOtherResponse)
def zone_other(
    senior_id: str,
    ref: str,
    session: DB,
    at: datetime,
    day: Day = None,
    program_id: Annotated[str | None, Query(description="지금 보던 방송 (없으면 그 시각 ZONE 칸)")] = None,
    exclude: Annotated[list[str] | None, Query(description="이미 '딴 거'로 넘긴 방송 id")] = None,
    exclude_video: Annotated[list[str] | None, Query(description="이미 튼 대체 영상 ID")] = None,
) -> ZoneOtherResponse:
    return _run(
        service.other, session, senior_id, ref, _day(day), at, program_id, exclude or [], exclude_video
    )


@router.get("/{senior_id}/{ref}/videos", response_model=demo_video.DemoSlotsResponse)
def zone_videos(
    senior_id: str, ref: str, session: DB, day: Day = None, at: datetime | None = None
) -> demo_video.DemoSlotsResponse:
    return _run(service.zone_videos, session, senior_id, ref, _day(day), at)


@router.get("/{senior_id}/{ref}/taste", response_model=ZoneTasteResponse)
def taste_options(senior_id: str, ref: str, session: DB, day: Day = None) -> ZoneTasteResponse:
    return ZoneTasteResponse(ref=ref, options=_run(service.taste_options, session, senior_id, ref, _day(day)))


@router.post("/{senior_id}/{ref}/taste", response_model=ZoneScheduleResponse)
def choose_taste(senior_id: str, ref: str, req: ZoneTasteRequest, session: DB) -> ZoneScheduleResponse:
    return _run(service.choose_taste, session, senior_id, ref, req.direction, _day(req.date), req.at)


@router.post("/{senior_id}/{ref}/taste/undo", response_model=ZoneScheduleResponse)
def undo_taste(
    senior_id: str, ref: str, session: DB, day: Day = None, at: datetime | None = None
) -> ZoneScheduleResponse:
    return _run(service.undo_taste, session, senior_id, ref, _day(day), at)


@router.post("/{senior_id}/{ref}/show", response_model=ZoneCard)
def show_zone(senior_id: str, ref: str, session: DB, day: Day = None) -> ZoneCard:
    return _run(service.show, session, senior_id, ref, _day(day))


@router.delete("/{senior_id}/{ref}", status_code=204)
def remove_zone(senior_id: str, ref: str, session: DB, day: Day = None) -> Response:
    _run(service.remove, session, senior_id, ref, _day(day))
    return Response(status_code=204)


from .features_api import router as _features_router
from .relay import router as _relay_router
from .tvflow import router as _tvflow_router
from .tvplan import router as _tvplan_router
from .voice_api import router as _voice_router

router.include_router(_relay_router)  # WebSocket /api/zones/relay (폰 리모컨 예비 중계)
router.include_router(_voice_router)
router.include_router(_features_router)
router.include_router(_tvplan_router)  # 확인 화면 전용 (처음 설정 → 하루표·ZONE 한 번에)
router.include_router(_tvflow_router)  # 확인 화면 전용 (말로 새 ZONE 만들기 · 홈 검색)
