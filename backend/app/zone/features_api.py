"""ZONE 기능 API (/api/zones/{senior_id}/features/…). 경로를 3칸 이상으로 둬서 /api/zones/{senior_id}/{ref} 와 안 겹침.

GET      …/features/who                         화면이 쓸 어르신 id (없는 id 면 DB 첫 어르신 — 시연 화면 demo1)
GET·PUT  …/features/prefs                       응원 팀·좋아하는 가수·식구 수
GET      …/features/where?program_id= | ?title=&theme=   여행 '여기 어디야' · 요리 '방송 음식' (회차 정보, 없으면 "방송 정보에 없어요")
GET      …/features/point?program_id=&title=&video=&theme=   My Point 한 장: 회차 정보 → 제목에 나온 곳·음식(pointbook) → 시연 샘플 (12/11)
GET      …/features/ask?q=&program_id= | ?q=&title=&theme=   화면 속 질문 (누구·노래·동물·줄거리·언제·채널·음식·장소, ask.py)
GET      …/features/culture-note?program_id=   배움 문화 탐방 노트 (방송 속 유적·전시)
GET·POST …/features/places · DELETE …/features/places/{id}   가고 싶은 곳 지도 (+ 내 폰으로 보내기 본문)
GET      …/features/outing?region=              나들이 계획 (담아 둔 곳 → 지역으로 묶어 가까운 순서, 하루 3곳)
POST     …/features/recipe                     인원수별 레시피 '일반 요리법' + 장보기 목록
POST     …/features/hobby                      취미 가이드
GET      …/features/favorites?date=&at=        추억 최애 모음 (기록 없으면 오늘 남은 추억 방송)
GET      …/features/concerts?date=&days=       좋아하는 가수 공연 일정·예매처 (KOPIS)
GET      …/features/fan-calendar?date=&days=&at=  경기 방송만('[팀:팀]')·응원 팀·시작 알림
GET      …/features/exercise?date=&at=         오늘 남은 운동 방송 + 따라 본 기록
GET      …/features/animals?date=&at=          동물: 오늘 남은 동물 방송을 제목의 동물로 묶어 보기 (12/10)
"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from ..api.schedules import DEMO_DATE, get_session
from ..engine.service import SeniorNotFound
from . import features as f
from .contracts import (
    AnimalsResponse,
    ConcertsResponse,
    ExerciseResponse,
    FanCalendarResponse,
    FavoritesResponse,
    FeatureAnswer,
    FeatureEpisode,
    FeaturePrefs,
    FeatureWho,
    HobbyGuide,
    HobbyRequest,
    OutingResponse,
    PlaceSaveRequest,
    PlacesResponse,
    RecipeRequest,
    RecipeResponse,
    SavedPlace,
)

router = APIRouter(prefix="/{senior_id}/features", tags=["zone-features"])
DB = Annotated[Session, Depends(get_session)]
Day = Annotated[date | None, Query(alias="date")]


def _run(fn, *args):
    try:
        return fn(*args)
    except SeniorNotFound:
        raise HTTPException(404, "없는 어르신이에요") from None
    except f.ProgramNotFound as e:
        raise HTTPException(404, f"없는 방송·장소예요: {e}") from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/prefs", response_model=FeaturePrefs)
def get_prefs(senior_id: str, session: DB) -> FeaturePrefs:
    return _run(f.get_prefs, session, senior_id)


@router.put("/prefs", response_model=FeaturePrefs)
def put_prefs(senior_id: str, req: FeaturePrefs, session: DB) -> FeaturePrefs:
    return _run(f.put_prefs, session, senior_id, req)


@router.get("/who", response_model=FeatureWho)
def who(senior_id: str, session: DB) -> FeatureWho:
    return FeatureWho(**_run(f.who, session, senior_id))


Title = Annotated[str | None, Query(description="편성표 id 대신 방송 이름 (확인 화면 예시 방송)")]
Theme = Annotated[
    str, Query(description="이름으로 부를 때 주제 food·travel·culture (편성표에 없을 때 장르로 씀)")
]


def _episode(session, senior_id, program_id, title, theme, day, kinds=None):
    if program_id:
        return _run(f.episode_of, session, senior_id, program_id, kinds)
    if not title:
        raise HTTPException(422, "program_id 나 title 중 하나는 있어야 해요")
    return _run(f.episode_by_title, session, senior_id, title, theme, day or DEMO_DATE, kinds)


@router.get("/where", response_model=FeatureEpisode)
def where(
    senior_id: str,
    session: DB,
    program_id: str | None = None,
    title: Title = None,
    theme: Theme = "",
    day: Day = None,
) -> FeatureEpisode:
    return _episode(session, senior_id, program_id, title, theme, day)


@router.get("/point", response_model=FeatureEpisode)
def point(
    senior_id: str,
    session: DB,
    program_id: str | None = None,
    title: Annotated[str, Query(max_length=300, description="칸 제목 (편성표 밖 칸이면 이것만)")] = "",
    video: Annotated[str, Query(max_length=300, description="지금 나오는 영상 제목 (있으면 먼저 봄)")] = "",
    theme: Theme = "",
) -> FeatureEpisode:
    """My Point 한 장: 회차 정보 → 제목에 나온 곳·음식 → 표시 붙은 시연 샘플 순. 저장 안 함."""
    if not (program_id or title or video):
        raise HTTPException(422, "program_id·title·video 중 하나는 있어야 해요")
    return _run(f.point, session, senior_id, program_id, title, video, theme)


@router.get("/ask", response_model=FeatureAnswer)
def ask(
    senior_id: str,
    session: DB,
    q: Annotated[
        str, Query(min_length=1, max_length=200, description="어르신이 한 질문 (받아쓴 글자 그대로)")
    ],
    program_id: str | None = None,
    title: Title = None,
    theme: Theme = "",
    day: Day = None,
) -> FeatureAnswer:
    """화면 속 질문 하나 (누구·노래·동물·줄거리·언제·채널·음식·장소). 편성표 사실 → 회차 정보 → 회차 웹 검색 순, 못 찾으면 그렇다고 답함."""
    if program_id:
        return _run(f.ask_of, session, senior_id, program_id, q)
    if not title:
        raise HTTPException(422, "program_id 나 title 중 하나는 있어야 해요")
    return _run(f.ask_by_title, session, senior_id, title, theme, day or DEMO_DATE, q)


@router.get("/culture-note", response_model=FeatureEpisode)
def culture_note(
    senior_id: str,
    session: DB,
    program_id: str | None = None,
    title: Title = None,
    theme: Theme = "culture",
    day: Day = None,
) -> FeatureEpisode:
    return _episode(session, senior_id, program_id, title, theme, day, f.CULTURE_KINDS)


@router.get("/places", response_model=PlacesResponse)
def places(senior_id: str, session: DB) -> PlacesResponse:
    return _run(f.places, session, senior_id)


@router.get("/outing", response_model=OutingResponse)
def outing(senior_id: str, session: DB, region: Annotated[str | None, Query()] = None) -> OutingResponse:
    """나들이 계획: 담아 둔 곳을 한 지역으로 묶어 가까운 순서로 3곳까지 (AI 안 씀, 여는 시간은 만들지 않음)."""
    return _run(f.outing, session, senior_id, region)


@router.post("/places", response_model=SavedPlace, status_code=201)
def save_place(senior_id: str, req: PlaceSaveRequest, session: DB) -> SavedPlace:
    return _run(f.save_place, session, senior_id, req)


@router.delete("/places/{place_id}", status_code=204)
def delete_place(senior_id: str, place_id: int, session: DB) -> Response:
    _run(f.delete_place, session, senior_id, place_id)
    return Response(status_code=204)


@router.post("/recipe", response_model=RecipeResponse)
def recipe(senior_id: str, req: RecipeRequest, session: DB) -> RecipeResponse:
    return _run(f.recipe, session, senior_id, req)


@router.post("/hobby", response_model=HobbyGuide)
def hobby(senior_id: str, req: HobbyRequest, session: DB) -> HobbyGuide:
    return _run(f.hobby, session, senior_id, req.topic)


@router.get("/favorites", response_model=FavoritesResponse)
def favorites(senior_id: str, session: DB, day: Day = None, at: datetime | None = None) -> FavoritesResponse:
    return _run(f.favorites, session, senior_id, day or (at.date() if at else DEMO_DATE), at)


@router.get("/concerts", response_model=ConcertsResponse)
def concerts(
    senior_id: str, session: DB, day: Day = None, days: Annotated[int, Query(ge=1, le=31)] = 31
) -> ConcertsResponse:
    return _run(f.concerts, session, senior_id, day or f.concert_today(), days)


@router.get("/fan-calendar", response_model=FanCalendarResponse)
def fan_calendar(
    senior_id: str,
    session: DB,
    day: Day = None,
    days: Annotated[int, Query(ge=1, le=14)] = 7,
    at: datetime | None = None,
) -> FanCalendarResponse:
    """경기 방송만(제목 앞 '[팀:팀]'), at 뒤 것만."""
    return _run(f.fan_calendar, session, senior_id, day or (at.date() if at else DEMO_DATE), days, at)


@router.get("/animals", response_model=AnimalsResponse)
def animals(senior_id: str, session: DB, day: Day = None, at: datetime | None = None) -> AnimalsResponse:
    """동물 ZONE: 오늘 남은 동물 방송을 제목에 적힌 동물로 묶어 보기 (편성표 사실만)."""
    return _run(f.animals, session, senior_id, day or (at.date() if at else DEMO_DATE), at)


@router.get("/exercise", response_model=ExerciseResponse)
def exercise(senior_id: str, session: DB, day: Day = None, at: datetime | None = None) -> ExerciseResponse:
    return _run(f.exercise, session, senior_id, day or (at.date() if at else DEMO_DATE), at)
