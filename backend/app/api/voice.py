"""안내 음성 API (D75, engine/tts.py). schedules 라우터에 붙여서 main.py 를 고치지 않고 등록.

- GET  /api/schedules/{senior_id}/voices        목소리 목록 + 지금 고른 것
- PUT  /api/schedules/{senior_id}/voice         목소리 고르기 {voice_id}
- POST /api/schedules/{senior_id}/tts           {text, voice_id?} → 음성 파일 주소 (같은 문장은 캐시)
- GET  /api/schedules/{senior_id}/tts/{key}.wav 음성 파일
- GET  /api/schedules/{senior_id}/say.wav?text=&voice_id=  만들고 바로 WAV (audio 태그용 — 다른 출처 화면에서도 CORS 없이 재생)
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..contracts.rest import TtsRequest, TtsResponse, VoiceInfo, VoiceListResponse, VoiceSelectRequest
from ..engine.tts import Result, TTSService, VoiceError, get_tts
from ..models.db import Senior
from .schedules import get_session  # schedules 맨 아래에서 이 파일을 import (그 전에 정의됨)

router = APIRouter()

Tts = Annotated[TTSService, Depends(get_tts)]
Db = Annotated[Session, Depends(get_session)]


def _senior(db: Session, senior_id: str) -> None:
    if db.get(Senior, senior_id) is None:
        raise HTTPException(404, f"어르신을 찾을 수 없어요: {senior_id}")


def _list(tts: TTSService, senior_id: str) -> VoiceListResponse:
    cat = tts.load()
    out = []
    for v in cat.voices:
        why = v.problem(tts.engine.name)
        out.append(
            VoiceInfo(
                voice_id=v.voice_id,
                name=v.name,
                kind=v.kind,
                price_won=v.price_won,
                limited=v.limited,
                usable=why is None,
                why=why,
            )
        )
    return VoiceListResponse(senior_id=senior_id, selected=tts.selected_id(senior_id, cat), voices=out)


@router.get("/{senior_id}/voices", response_model=VoiceListResponse)
def list_voices(senior_id: str, db: Db, tts: Tts) -> VoiceListResponse:
    _senior(db, senior_id)
    return _list(tts, senior_id)


@router.put("/{senior_id}/voice", response_model=VoiceListResponse)
def select_voice(senior_id: str, body: VoiceSelectRequest, db: Db, tts: Tts) -> VoiceListResponse:
    _senior(db, senior_id)
    try:
        tts.select(senior_id, body.voice_id)
    except VoiceError as e:
        raise HTTPException(409, str(e)) from e
    return _list(tts, senior_id)


def _speak(tts: TTSService, senior_id: str, text: str, voice_id: str | None) -> Result:
    try:
        return tts.speak(text, voice_id or tts.selected_id(senior_id))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except VoiceError as e:
        raise HTTPException(409, str(e)) from e


@router.post("/{senior_id}/tts", response_model=TtsResponse)
def speak(senior_id: str, body: TtsRequest, db: Db, tts: Tts) -> TtsResponse:
    _senior(db, senior_id)
    r = _speak(tts, senior_id, body.text, body.voice_id)
    return TtsResponse(
        text=" ".join(body.text.split()),
        voice_id=r.voice_id,
        audio_url=f"/api/schedules/{senior_id}/tts/{r.key}.wav",
        cached=r.cached,
    )


@router.get("/{senior_id}/tts/{key}.wav", include_in_schema=False)
def audio(senior_id: str, key: str, tts: Tts) -> FileResponse:
    path = tts.cached_file(key)
    if path is None:
        raise HTTPException(404, "음성 파일이 없어요")
    return FileResponse(path, media_type="audio/wav")


@router.get("/{senior_id}/say.wav", include_in_schema=False)
def say(
    senior_id: str,
    db: Db,
    tts: Tts,
    text: Annotated[str, Query(min_length=1, max_length=200)],
    voice_id: Annotated[str | None, Query(max_length=64)] = None,
) -> FileResponse:
    _senior(db, senior_id)
    return FileResponse(_speak(tts, senior_id, text, voice_id).path, media_type="audio/wav")
