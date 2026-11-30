"""AI 시청 도우미 · 소리 설정 · 편성 변경 안내 API (D81, engine/assistant.py). schedules 라우터에 붙여 main.py 를 안 고침.

- GET  /api/schedules/{senior_id}/assistant                 도우미 설정 (켜짐·개입 수준) — 피그마 16
- PUT  /api/schedules/{senior_id}/assistant                 설정 저장 {enabled?, level?}
- GET  /api/schedules/{senior_id}/assistant/questions?at=&program_id=   지금 방송에서 물어볼 만한 질문 — 피그마 17
- GET  /api/schedules/{senior_id}/sound                     소리 설정 상태 (되돌리기 버튼을 보여 줄지)
- POST /api/schedules/{senior_id}/sound/undo                '이전 설정으로 되돌리기' 버튼 — 피그마 21
- GET  /api/schedules/{senior_id}/change-prompt?at=         '편성 변경' 버튼 → 안내 문장·말 보기

질문·소리 말 자체는 POST /api/commands (실행 그래프의 질문·소리 갈래). 답은 CommandResponse.answer·sound.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..contracts.rest import (
    AssistantQuestions,
    AssistantSettings,
    AssistantSettingsUpdate,
    ChangePrompt,
    SoundState,
    SoundUndoResponse,
)
from ..engine import assistant as A
from ..models.db import Senior
from .schedules import check_at, get_session  # schedules 맨 아래에서 이 파일을 import (그 전에 정의됨)

router = APIRouter()
Db = Annotated[Session, Depends(get_session)]


def _senior(db: Session, senior_id: str) -> Senior:
    senior = db.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    return senior


@router.get("/{senior_id}/assistant", response_model=AssistantSettings)
def get_assistant(senior_id: str, db: Db) -> AssistantSettings:
    _senior(db, senior_id)
    return A.settings_of(db, senior_id)


@router.put("/{senior_id}/assistant", response_model=AssistantSettings)
def put_assistant(senior_id: str, body: AssistantSettingsUpdate, db: Db) -> AssistantSettings:
    _senior(db, senior_id)
    return A.save_settings(db, senior_id, body.enabled, body.level)


@router.get("/{senior_id}/assistant/questions", response_model=AssistantQuestions)
def get_questions(senior_id: str, at: datetime, db: Db, program_id: str | None = None) -> AssistantQuestions:
    return A.questions(db, _senior(db, senior_id), check_at(at), program_id)


@router.get("/{senior_id}/sound", response_model=SoundState)
def get_sound(senior_id: str, db: Db) -> SoundState:
    _senior(db, senior_id)
    return A.sound_state(db, senior_id)


@router.post("/{senior_id}/sound/undo", response_model=SoundUndoResponse)
def undo_sound(senior_id: str, db: Db) -> SoundUndoResponse:
    _senior(db, senior_id)
    reply, cmd, _ = A.sound_apply(db, senior_id, "restore")
    db.commit()
    return SoundUndoResponse(reply=reply, sound=cmd)


@router.get("/{senior_id}/change-prompt", response_model=ChangePrompt)
def get_change_prompt(senior_id: str, at: datetime, db: Db) -> ChangePrompt:
    return A.change_prompt(db, _senior(db, senior_id), check_at(at))
