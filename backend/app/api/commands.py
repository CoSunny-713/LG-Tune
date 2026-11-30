"""음성 명령·기억 API (B, D74). 설계/음성_기억_설계.md

- POST   /api/commands                                  말 한 마디 → CommandResponse (전환 명령·지나간 단계 포함, D79)
- GET    /api/schedules/{id}/switch-prompt?at=          TV 가 1분마다: 지금 읽어 줄 전환 물음 (D79)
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
from sqlalchemy.orm import Session

from ..contracts.rest import (
    CommandRequest,
    CommandResponse,
    Memo,
    MemoEvidence,
    MemoListResponse,
    SwitchPrompt,
)
from ..engine import memo as M
from ..engine.service import SeniorNotFound
from ..engine.voice_graph import handle
from ..engine.voice_switch import switch_prompt
from ..models.db import Senior
from ..settings import settings
from .schedules import DEMO_DATE, check_at, check_day, get_session

router = APIRouter(tags=["commands"])


def _llm():
    """규칙이 잡담으로 본 말만 LLM 에 한 번 더 (fake·test 프로필이면 안 씀 — 네트워크 금지)."""
    if settings.profile == "test" or settings.llm_provider == "fake":
        return None
    from ..llm import make_llm

    return make_llm(settings)


@router.post("/api/commands", response_model=CommandResponse)
def post_command(req: CommandRequest, session: Annotated[Session, Depends(get_session)]) -> CommandResponse:
    check_at(req.at)
    if not req.text.strip():
        raise HTTPException(422, "말씀을 못 들었어요")
    try:
        return handle(session, req, _llm())
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {req.senior_id}") from None


@router.get("/api/schedules/{senior_id}/switch-prompt", response_model=SwitchPrompt)
def get_switch_prompt(
    senior_id: str, at: datetime, session: Annotated[Session, Depends(get_session)]
) -> SwitchPrompt:
    """TV 가 1분마다 부름. text 를 읽어 주고 대답은 POST /api/commands {answer_to: program_id}."""
    check_at(at)
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    return switch_prompt(session, senior, at)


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
