"""ZONE별 AI API (D84, engine/agents/). schedules 라우터에 붙여 main.py 를 안 고침.

- GET    /api/schedules/{senior_id}/agents?at=                       구조도 그대로: 총괄 메인 → 추천 편성표 · ZONE 들 · 기타 연동/확장
- GET    /api/schedules/{senior_id}/zones/my/{ref}/agent?at=&demo=   ZONE 에이전트 한 칸: schedule(편성표 생성) + content(콘텐츠 생성: 취향 제안·질문·찜·다음 ZONE)
- GET    /api/schedules/{senior_id}/zones/nav?at=&from=&dir=          ZONE 이동 (다음·이전, 채널 돌리듯)
- GET    /api/schedules/{senior_id}/saved?zone=                       찜 목록 (zone 을 주면 그 ZONE 것만)
- POST   /api/schedules/{senior_id}/saved                             찜 버튼 {program_id, at, zone?}
- DELETE /api/schedules/{senior_id}/saved/{saved_id}                  찜 빼기
- POST   /api/schedules/{senior_id}/zones/my/{ref}/premium?at=         My Point 고급 AI 기능 (D99): 요리 레시피 정리 · 여행 플래너 · 추억 최애 모음. 이용권 없으면 402 (D102)
- GET    /api/schedules/{senior_id}/premium/pass?at=                    고급 기능 이용권 상태 + 이용 방식 3개 (화면 12, D102)
- POST   /api/schedules/{senior_id}/premium/pass?at=                    이용 방식 고르기 {how: ad|buy|subscribe} — 결제·광고는 가짜 어댑터

ZONE 안에서 하는 말은 POST /api/commands 에 zone 을 실어 보냄 (실행 그래프의 질문·기억 갈래, 필수 규칙 그대로).
demo=true 는 '다음 ZONE' 을 가상 가구로 계산 — 응답에 virtual=true 로 표시 (실제 고객 결과 아님).
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from ..contracts.rest import (
    AgentOverview,
    PassOption,
    PassRequest,
    PremiumPass,
    PremiumRequest,
    SavedItem,
    SavedListResponse,
    SavedPlacesResponse,
    SaveRequest,
    ZoneAgentCard,
    ZoneFavorites,
    ZoneFavoritesRequest,
    ZoneMove,
    ZonePremium,
)
from ..engine import config, premium_pass, zone_core
from ..engine.agents import main_agent, registry, zone_feature, zone_premium, zone_schedule
from ..engine.agents import zone_content as Z
from ..engine.service import plan_day_of
from ..engine.zone_shelf import Lookahead
from ..models.db import LgContent, Program, Senior
from ..settings import settings
from .schedules import check_at, get_session

router = APIRouter()
Db = Annotated[Session, Depends(get_session)]


def _senior(db: Session, senior_id: str) -> Senior:
    senior = db.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    return senior


def _agent(db: Session, senior_id: str, ref: str) -> registry.Agent:
    agent = registry.resolve(db, senior_id, ref)
    if agent is None:
        raise HTTPException(404, f"없는 ZONE 이에요: {ref}")
    return agent


@router.get("/{senior_id}/zones/nav", response_model=ZoneMove)
def get_zone_nav(
    senior_id: str,
    db: Db,
    at: Annotated[datetime, Query(description="가상 시각 (필수)")],
    from_: Annotated[
        str | None, Query(alias="from", description="지금 있는 ZONE 의 ref. 비우면 첫 ZONE")
    ] = None,
    dir: Annotated[Literal["next", "prev"], Query(description="리모컨 ▲▼처럼 한 칸")] = "next",
    current_channel: Annotated[
        str | None,
        Query(description="실제로 틀려 있는 채널 id (D90). 주면 playing 을 채우고 같은 채널로는 안 바꿈"),
    ] = None,
) -> ZoneMove:
    """ZONE 이동 (D85): 나의 ZONE 목록 순서로 다음·이전. 끝에서 돌아옴. 말로 하는 이동('다음 존')과 같은 결과."""
    senior = _senior(db, senior_id)
    if from_ not in (None, main_agent.RECOMMEND):
        _agent(db, senior_id, from_)
    i = zone_core.load(db, senior_id, plan_day_of(senior, check_at(at)))
    move = main_agent.move(db, i, at, from_, dir, current_channel=current_channel)
    if move is None:
        raise HTTPException(404, "보이는 ZONE 이 없어요")
    return move


@router.get("/{senior_id}/zones/my/{ref}/agent", response_model=ZoneAgentCard)
def get_zone_agent(
    senior_id: str,
    ref: str,
    db: Db,
    at: Annotated[datetime, Query(description="가상 시각 (필수). 이때부터 취침까지의 방송에서 고름")],
    demo: Annotated[
        bool, Query(description="다음 ZONE 을 가상 가구로 계산 (시연용, virtual=true 로 표시)")
    ] = False,
) -> ZoneAgentCard:
    senior, agent = _senior(db, senior_id), _agent(db, senior_id, ref)
    i = zone_core.load(db, senior_id, plan_day_of(senior, check_at(at)))
    return ZoneAgentCard(
        senior_id=senior_id,
        at=at,
        ref=agent.ref,
        zone_name=agent.zone_name,
        name=agent.name,
        schedule=zone_schedule.status(i, agent, at, Lookahead(db, i)),
        content=Z.block(db, senior, agent, at, demo),
    )


@router.get("/{senior_id}/agents", response_model=AgentOverview)
def get_agents(
    senior_id: str,
    db: Db,
    at: Annotated[datetime, Query(description="가상 시각 (필수)")],
) -> AgentOverview:
    """에이전트 구조도 그대로: 총괄 메인 → 추천 편성표 · ZONE 들(편성표 생성 + 콘텐츠 생성) · 기타 연동/확장."""
    return main_agent.overview(db, _senior(db, senior_id), check_at(at))


@router.get("/{senior_id}/saved", response_model=SavedListResponse)
def get_saved(senior_id: str, db: Db, zone: str | None = None) -> SavedListResponse:
    _senior(db, senior_id)
    return SavedListResponse(
        senior_id=senior_id, items=[Z.saved_out(m) for m in Z.saved_rows(db, senior_id, zone)]
    )


@router.get("/{senior_id}/saved/places", response_model=SavedPlacesResponse)
def get_saved_places(senior_id: str, db: Db) -> SavedPlacesResponse:
    """찜한 여행지 지도 (D86): 찜을 여행지별로 묶어 이름·좌표로. 지도는 화면이 그림."""
    _senior(db, senior_id)
    return zone_feature.places(senior_id, [Z.saved_out(m) for m in Z.saved_rows(db, senior_id)])


def _favorites(db: Session, senior: Senior, agent: registry.Agent, at: datetime) -> ZoneFavorites:
    if not agent.favorite:
        raise HTTPException(404, f"{agent.zone_label}에는 정할 수 있는 것이 없어요")
    i = zone_core.load(db, senior.id, plan_day_of(senior, at))
    seen = Z.interests(db, senior.id, agent, i.day)
    return zone_feature.favorites(db, i, agent, at, seen, with_options=True)


@router.get("/{senior_id}/zones/my/{ref}/favorites", response_model=ZoneFavorites)
def get_zone_favorites(
    senior_id: str, ref: str, db: Db, at: Annotated[datetime, Query(description="가상 시각 (필수)")]
) -> ZoneFavorites:
    """좋아하는 종목·팀(스포츠) · 가수·장르(음악)와 다음 방송 (D86). options = 고를 수 있는 보기."""
    return _favorites(db, _senior(db, senior_id), _agent(db, senior_id, ref), check_at(at))


@router.put("/{senior_id}/zones/my/{ref}/favorites", response_model=ZoneFavorites)
def put_zone_favorites(
    senior_id: str,
    ref: str,
    body: ZoneFavoritesRequest,
    db: Db,
    at: Annotated[datetime, Query(description="가상 시각 (필수)")],
) -> ZoneFavorites:
    """좋아하는 것 정하기 (통째로 바꿈, 빈 목록 = 지우기). 그 ZONE 편성에 먼저 들어가고 종합 하루표는 안 바뀜."""
    senior, agent = _senior(db, senior_id), _agent(db, senior_id, ref)
    check_at(at)
    if not agent.favorite:
        raise HTTPException(404, f"{agent.zone_label}에는 정할 수 있는 것이 없어요")
    if any(x.kind not in agent.favorite for x in body.items):
        raise HTTPException(422, f"{agent.zone_label}에서 정할 수 있는 건 {'·'.join(agent.favorite)} 예요")
    if len(body.items) > config.ZONE_FAVORITE_MAX:
        raise HTTPException(422, f"{config.ZONE_FAVORITE_MAX}개까지 정할 수 있어요")
    i = zone_core.load(db, senior_id, plan_day_of(senior, at))
    zone_feature.set_favorites(db, i, agent, body.items)
    db.commit()
    return _favorites(db, senior, agent, at)


@router.post("/{senior_id}/saved", response_model=SavedItem, status_code=201)
def post_saved(senior_id: str, body: SaveRequest, db: Db) -> SavedItem:
    _senior(db, senior_id)
    check_at(body.at)
    if body.zone is not None:
        _agent(db, senior_id, body.zone)
    item = db.get(Program, body.program_id) or db.get(LgContent, body.program_id)
    if item is None:
        raise HTTPException(404, f"없는 방송이에요: {body.program_id}")
    memo, _ = Z.save_program(db, senior_id, item, body.at, body.zone)
    db.commit()
    return Z.saved_out(memo)


@router.delete("/{senior_id}/saved/{saved_id}", status_code=204)
def delete_saved(senior_id: str, saved_id: int, db: Db) -> Response:
    _senior(db, senior_id)
    if not Z.unsave(db, senior_id, saved_id):
        raise HTTPException(404, f"없는 찜이에요: {saved_id}")
    return Response(status_code=204)


def _premium_llm():
    """일반 정보(요리법·여행 안내)용 LLM. fake·test 프로필이면 안 씀 (네트워크 금지) → 데이터 부분만 나감."""
    if settings.profile == "test" or settings.llm_provider == "fake":
        return None
    from ..engine.usage import metered
    from ..llm import make_llm

    return metered(make_llm(settings), "zone.premium_llm", provider=settings.llm_provider)


@router.post("/{senior_id}/zones/my/{ref}/premium", response_model=ZonePremium)
def post_zone_premium(
    senior_id: str,
    ref: str,
    body: PremiumRequest,
    db: Db,
    at: Annotated[datetime, Query(description="가상 시각 (필수)")],
) -> ZonePremium:
    """My Point 고급 AI 기능 (D99, 화면 09). 데이터 부분(편성표·찜·시청 기록)은 늘, LLM 일반 정보는 켜져 있고 성공할 때만."""
    senior, agent = _senior(db, senior_id), _agent(db, senior_id, ref)
    check_at(at)
    if (
        body.program_id
        and db.get(Program, body.program_id) is None
        and db.get(LgContent, body.program_id) is None
    ):
        raise HTTPException(404, f"없는 방송이에요: {body.program_id}")
    if not zone_premium.kind_of(agent):  # 이용권 검사보다 먼저 404
        raise HTTPException(404, f"{agent.zone_label}에는 고급 기능이 없어요")
    try:
        premium_pass.check(db, senior_id, at)
    except premium_pass.NoPass:
        raise HTTPException(402, "이용권이 필요해요. 광고를 보거나 이용권을 고르면 쓸 수 있어요.") from None
    try:
        out = zone_premium.run(db, senior, agent, at, body, _premium_llm(), settings.llm_timeout_s)
    except zone_premium.NoPremium:
        raise HTTPException(404, f"{agent.zone_label}에는 고급 기능이 없어요") from None
    st = premium_pass.use(db, senior_id, at, f"{out.kind}:{agent.ref}")  # 결과를 만든 뒤에만 줄임
    return out.model_copy(update={"tickets_left": None if st.subscribed(at) else st.tickets})


def _pass(
    senior_id: str, st: premium_pass.PassState, at: datetime, receipt: str | None = None
) -> PremiumPass:
    return PremiumPass(
        senior_id=senior_id,
        tickets=st.tickets,
        subscribed=st.subscribed(at),
        sub_until=st.sub_until,
        can_use=st.can_use(at),
        options=[
            PassOption(how=k, title=t, line=line, note=n) for k, (t, line, n) in config.PASS_OPTIONS.items()
        ],
        receipt=receipt,
    )


@router.get("/{senior_id}/premium/pass", response_model=PremiumPass)
def get_premium_pass(
    senior_id: str, db: Db, at: Annotated[datetime, Query(description="가상 시각 (필수)")]
) -> PremiumPass:
    """고급 기능 이용권 상태 + 이용 방식 3개 (화면 12, D102)."""
    _senior(db, senior_id)
    check_at(at)
    return _pass(senior_id, premium_pass.state(db, senior_id), at)


@router.post("/{senior_id}/premium/pass", response_model=PremiumPass)
def post_premium_pass(
    senior_id: str,
    body: PassRequest,
    db: Db,
    at: Annotated[datetime, Query(description="가상 시각 (필수)")],
) -> PremiumPass:
    """이용 방식 고르기 (D102). 광고 = 1장, 구매 = 1장, 구독 = ZONE+ 기간. 결제·광고는 가짜 어댑터라 늘 성공."""
    _senior(db, senior_id)
    check_at(at)
    try:
        st, receipt = premium_pass.grant(db, senior_id, body.how, at, premium_pass.make_billing(), body.ad_id)
    except premium_pass.PaymentFailed as e:
        raise HTTPException(402, str(e)) from None
    return _pass(senior_id, st, at, receipt)
