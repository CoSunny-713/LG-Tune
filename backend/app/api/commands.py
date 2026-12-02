"""음성 명령·기억 API (B, D74). 설계/음성_기억_설계.md

- POST   /api/commands                                  말 한 마디 → CommandResponse (전환 명령·지나간 단계 포함, D79)
- GET    /api/schedules/{id}/switch-prompt?at=&power_on=&voice=   TV 가 1분마다: 전환 안내 (글자 띠, D79)
- POST   /api/schedules/{id}/switch-result              TV 가 전환 결과 알림 (보냄·확인됨·실패, D90)
- GET    /api/schedules/{id}/switch-state?at=           지금 전환의 상태 (D90)
- POST   /api/schedules/{id}/manual                     직접 채널 바꿈 알림 → 그 방송 끝난 뒤 다음 칸까지 자동 편성 멈춤
- GET    /api/schedules/{id}/memos                      가족 화면: 기억 목록 (지운 것 빼고, 제안 먼저)
- DELETE /api/schedules/{id}/memos/{memo_id}            하나 지우기 (바로 답하기·제안에서 빠짐)
- DELETE /api/schedules/{id}/memos                      전체 초기화 (메모 + 대화 원문)
- POST   /api/schedules/{id}/memos/consolidate?date=    밤 정리 (하루 1번 — 지금은 개발·시연용으로 직접 부름)
- POST   /api/schedules/{id}/memos/{memo_id}/approve    제안 승인 → 관심사·고정 비움에 반영
- POST   /api/schedules/{id}/memos/{memo_id}/reject     제안 거절
"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import (
    CommandRequest,
    CommandResponse,
    ManualChange,
    Memo,
    MemoEvidence,
    MemoListResponse,
    SwitchPrompt,
    SwitchResult,
    SwitchState,
)
from ..engine import assistant as A
from ..engine import memo as M
from ..engine import switch_state as SS
from ..engine.agents import zone_schedule
from ..engine.agents.main_agent import RECOMMEND
from ..engine.agents.registry import resolve
from ..engine.service import SeniorNotFound, load_inputs, plan_day_of
from ..engine.voice_graph import handle
from ..engine.voice_switch import pause_for_manual, switch_prompt
from ..models.db import Channel, Senior
from ..settings import settings
from .schedules import DEMO_DATE, check_at, check_day, get_session

router = APIRouter(tags=["commands"])


def _llm():
    """규칙이 잡담으로 본 말만 LLM 에 한 번 더 (fake·test 프로필이면 안 씀 — 네트워크 금지)."""
    if settings.profile == "test" or settings.llm_provider == "fake":
        return None
    from ..engine.usage import metered
    from ..llm import make_llm

    # 부를 때마다 usage_log 에 한 줄 (모델·토큰, D81)
    return metered(make_llm(settings), "voice.understand_llm", provider=settings.llm_provider)


@router.post("/api/commands", response_model=CommandResponse)
def post_command(req: CommandRequest, session: Annotated[Session, Depends(get_session)]) -> CommandResponse:
    check_at(req.at)
    if not req.text.strip():
        raise HTTPException(422, "말씀을 못 들었어요")
    if req.zone and session.get(Senior, req.senior_id) and not resolve(session, req.senior_id, req.zone):
        raise HTTPException(404, f"없는 ZONE 이에요: {req.zone}")
    try:
        return handle(session, req, _llm())
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {req.senior_id}") from None


@router.get("/api/schedules/{senior_id}/switch-prompt", response_model=SwitchPrompt)
def get_switch_prompt(
    senior_id: str,
    at: datetime,
    session: Annotated[Session, Depends(get_session)],
    power_on: bool = False,
    voice: bool = False,
    current_channel: Annotated[
        str | None, Query(description="실제로 틀려 있는 채널 id. 목표와 같으면 다시 안 바꿈 (D90)")
    ] = None,
    panel_open: Annotated[
        bool, Query(description="더 보기 카드·질문·편성표가 열려 있음 → 자동 전환을 미룸 (D90)")
    ] = False,
    resume: Annotated[
        bool, Query(description="패널을 닫고 방송 화면으로 돌아옴 → 지금 칸만 한 번 다시 봄 (D90)")
    ] = False,
    zone: Annotated[
        str | None, Query(description="ZONE 화면이면 그 ZONE 의 ref → 그 ZONE 편성표만 봄 (D90)")
    ] = None,
) -> SwitchPrompt:
    """TV 가 1분마다 부름 (켤 때는 power_on=true). 글자 띠를 띄우고, "싫어" 는 POST /api/commands {answer_to: program_id}.
    돌려준 switch.switch_id 는 한 번만 실행하고 결과를 POST switch-result 로 알림."""
    check_at(at)
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    voice = voice or A.settings_of(session, senior_id).announce_next  # 도우미 '보통' 이상이면 소리로도 (D82)
    zone_items = None
    if zone is not None and zone != RECOMMEND:
        agent = resolve(session, senior_id, zone)
        if agent is None:
            raise HTTPException(404, f"없는 ZONE 이에요: {zone}")
        if not panel_open:
            i = load_inputs(session, senior_id, plan_day_of(senior, at))
            zone_items = zone_schedule.schedule(session, i, agent, at).items
    return switch_prompt(
        session,
        senior,
        at,
        power_on=power_on,
        voice=voice,
        current_channel=current_channel,
        panel_open=panel_open,
        resume=resume,
        zone=None if zone == RECOMMEND else zone,
        zone_items=zone_items,
    )


@router.post("/api/schedules/{senior_id}/switch-result", response_model=SwitchState)
def post_switch_result(
    senior_id: str, req: SwitchResult, session: Annotated[Session, Depends(get_session)]
) -> SwitchState:
    """TV 가 전환 결과를 알림 (D90). 받았다는 응답만으로는 confirmed 가 아님 — 실제 채널을 같이 보내야 함."""
    check_at(req.at)
    _senior(session, senior_id)
    out = SS.report(session, senior_id, req.switch_id, req.status, req.at, req.channel_id)
    session.commit()
    return out


@router.get("/api/schedules/{senior_id}/switch-state", response_model=SwitchState)
def get_switch_state(
    senior_id: str, at: datetime, session: Annotated[Session, Depends(get_session)]
) -> SwitchState:
    """지금 전환의 상태 (D90). 보낸 뒤 확인이 없으면 unknown."""
    check_at(at)
    _senior(session, senior_id)
    return SS.state(session, senior_id, at)


@router.post("/api/schedules/{senior_id}/manual", response_model=SwitchPrompt)
def post_manual(
    senior_id: str, req: ManualChange, session: Annotated[Session, Depends(get_session)]
) -> SwitchPrompt:
    """리모컨·가족이 직접 채널을 바꿈 → 자동 편성 멈춤 (싫어함으로 학습 X). 돌려주는 paused_until 까지 안 바꿈."""
    check_at(req.at)
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    ch = None
    if req.channel_number is not None:
        ch = session.scalars(select(Channel).where(Channel.number == req.channel_number)).first()
    elif req.channel_id:
        ch = session.get(Channel, req.channel_id)
    until = pause_for_manual(session, senior, req.at, ch.id if ch else req.channel_id)
    SS.see(session, senior_id, ch.id if ch else req.channel_id, req.at)
    session.commit()
    return SwitchPrompt(senior_id=senior_id, at=req.at, kind="none", paused_until=until, hold="manual")


def _senior(session: Session, senior_id: str) -> None:
    if session.get(Senior, senior_id) is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")


def _list(session: Session, senior_id: str) -> MemoListResponse:
    return MemoListResponse(
        senior_id=senior_id,
        memos=[
            Memo(
                id=m.id,
                kind=m.kind,
                text=m.text,
                slots=dict(m.slots),
                evidence=[MemoEvidence(turn=e["turn"], at=e["at"]) for e in m.evidence],
                status=m.status,
                source=m.source,
                pinned=m.pinned,
                created_at=m.created_at,
            )
            for m in M.list_memos(session, senior_id)
        ],
    )


@router.get("/api/schedules/{senior_id}/memos", response_model=MemoListResponse)
def get_memos(senior_id: str, session: Annotated[Session, Depends(get_session)]) -> MemoListResponse:
    _senior(session, senior_id)
    return _list(session, senior_id)


@router.delete("/api/schedules/{senior_id}/memos/{memo_id}", status_code=204)
def delete_memo(senior_id: str, memo_id: int, session: Annotated[Session, Depends(get_session)]) -> Response:
    _senior(session, senior_id)
    try:
        M.delete_memo(session, senior_id, memo_id)
    except M.MemoNotFound:
        raise HTTPException(404, f"없는 기억이에요: {memo_id}") from None
    return Response(status_code=204)


@router.delete("/api/schedules/{senior_id}/memos", status_code=204)
def clear_memos(senior_id: str, session: Annotated[Session, Depends(get_session)]) -> Response:
    _senior(session, senior_id)
    M.clear_memory(session, senior_id)
    return Response(status_code=204)


@router.post("/api/schedules/{senior_id}/memos/consolidate", response_model=MemoListResponse)
def consolidate(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> MemoListResponse:
    _senior(session, senior_id)
    M.consolidate(session, senior_id, check_day(day or DEMO_DATE))
    return _list(session, senior_id)


def _decide(session: Session, senior_id: str, memo_id: int, fn) -> MemoListResponse:
    _senior(session, senior_id)
    try:
        fn(session, senior_id, memo_id)
    except M.MemoNotFound:
        raise HTTPException(404, f"없는 기억이에요: {memo_id}") from None
    except M.MemoRejected as e:
        raise HTTPException(422, str(e)) from None
    return _list(session, senior_id)


@router.post("/api/schedules/{senior_id}/memos/{memo_id}/approve", response_model=MemoListResponse)
def approve(
    senior_id: str,
    memo_id: int,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> MemoListResponse:
    """date = 승인한 (가상) 날. 관심사 장르 추가면 그날부터 맛보기 (PUT interests 와 같음, D73)."""
    d = check_day(day or DEMO_DATE)
    return _decide(session, senior_id, memo_id, lambda s, sid, mid: M.approve(s, sid, mid, d))


@router.post("/api/schedules/{senior_id}/memos/{memo_id}/reject", response_model=MemoListResponse)
def reject(
    senior_id: str, memo_id: int, session: Annotated[Session, Depends(get_session)]
) -> MemoListResponse:
    return _decide(session, senior_id, memo_id, M.reject)
