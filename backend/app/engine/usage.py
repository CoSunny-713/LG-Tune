"""AI 호출 기록 (D81) — STT·LLM·TTS 를 부를 때마다 usage_log 표에 한 줄. 비용 출력은 engine/usage_cost.py.

쓰는 법 (호출한 바로 뒤에 한 줄):
    from app.engine import usage
    usage.record_stt("모델이름", audio_seconds=3.2, provider="whisper", purpose="voice.stt")
    usage.record_llm("claude-haiku-5-5", input_tokens=210, output_tokens=12, provider="claude", purpose="chat")
    usage.record_tts("모델이름", chars=18, provider="supertonic", purpose="tts.guide")

LLM 어댑터(app/llm)는 글자만 돌려줘서 토큰 수를 알 수 없다 → 어댑터를 감싸면 토큰까지 자동 기록:
    llm = usage.metered(make_llm(settings), "chat", provider=settings.llm_provider)

지키는 것
- 기록이 실패해도 원래 호출은 그대로 끝난다 (모든 오류를 삼키고 False). 하루표 DB 와 따로 연결해서 서로 안 엮임
- 말·문장 원문, API 키, 오류 글은 저장하지 않는다 (글자 수·토큰 수·모델 이름만)
- 시각은 실제 시각(UTC). 가상 시각이 아님 — 요금은 실제로 나가는 것이라

설정은 backend/.env 의 TUNE_USAGE_* (공용 settings.py 를 안 고치려고 따로 읽음, tts.py 와 같은 방식)
  TUNE_USAGE_ENABLED=true     끄려면 false
  TUNE_USAGE_DB_PATH=         비우면 하루표 DB (MYMODE_DB_PATH) 안의 usage_log 표. 파일 경로·PostgreSQL 주소 둘 다 됨
"""

from __future__ import annotations

import asyncio
import contextvars
import io
import logging
import wave
from datetime import UTC, datetime
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import insert

from ..models.db import UsageLog, close_engine, is_shared, make_engine

log = logging.getLogger(__name__)

KINDS = ("stt", "llm", "tts")
LOCK_WAIT_S = 1.0  # DB 가 잠겨 있으면 이만큼만 기다리고 포기 (호출을 붙잡지 않음)


class UsageSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="TUNE_USAGE_", extra="ignore")

    enabled: bool = True
    db_path: str = ""


cfg = UsageSettings()


def _db_path() -> str:
    if cfg.db_path:
        return cfg.db_path
    from ..settings import settings

    return settings.mymode_db_path


_made: set[str] = set()  # usage_log 표를 이미 확인한 서버 DB (호출마다 다시 묻지 않게)


def record(
    kind: str,
    model: str,
    *,
    provider: str = "",
    purpose: str = "",
    audio_seconds: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    chars: int | None = None,
    cached: bool = False,
    status: str = "ok",
) -> bool:
    """한 줄 기록. 성공하면 True. 어떤 오류도 밖으로 안 나감 (False)."""
    if not cfg.enabled:
        return False
    try:
        if kind not in KINDS:
            raise ValueError(f"모르는 종류: {kind}")
        engine = make_engine(_db_path(), lock_wait_s=LOCK_WAIT_S)
        try:
            if str(engine.url) not in _made:
                UsageLog.__table__.create(engine, checkfirst=True)
                if is_shared(engine):
                    _made.add(str(engine.url))
            with engine.begin() as con:
                con.execute(
                    insert(UsageLog).values(
                        at=datetime.now(UTC).replace(tzinfo=None),
                        kind=kind,
                        provider=provider,
                        model=model or "unknown",
                        purpose=purpose,
                        audio_seconds=audio_seconds,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        chars=chars,
                        cached=cached,
                        status=status,
                    )
                )
        finally:
            close_engine(engine)
        return True
    except Exception as e:  # noqa: BLE001 — 기록 때문에 원래 호출이 깨지면 안 됨. 오류 글엔 경로 등이 섞일 수 있어 종류만
        log.warning("AI 호출 기록 실패 (%s %s): %s", kind, model, type(e).__name__)
        return False


def record_stt(model: str, audio_seconds: float, **kw: Any) -> bool:
    """음성 → 글자. audio_seconds = 들은 오디오 길이(초)."""
    return record("stt", model, audio_seconds=audio_seconds, **kw)


def record_llm(model: str, input_tokens: int | None, output_tokens: int | None, **kw: Any) -> bool:
    """LLM 한 번. 토큰은 SDK 응답의 usage 값 (못 받았으면 None — 비용 계산에서 '토큰 모름'으로 따로 셈)."""
    return record("llm", model, input_tokens=input_tokens, output_tokens=output_tokens, **kw)


def record_tts(model: str, chars: int, **kw: Any) -> bool:
    """글자 → 음성. chars = 읽은 글자 수. 캐시에서 꺼냈으면 cached=True (요금 없음)."""
    return record("tts", model, chars=chars, **kw)


def wav_seconds(data: bytes) -> float | None:
    """WAV 바이트의 길이(초). WAV 가 아니면 None."""
    try:
        with wave.open(io.BytesIO(data)) as w:
            return round(w.getnframes() / w.getframerate(), 2)
    except Exception:  # noqa: BLE001
        return None


# ── LLM 어댑터 감싸기 ──

_tokens: contextvars.ContextVar[tuple[int | None, int | None] | None] = contextvars.ContextVar(
    "tune_llm_tokens", default=None
)


def _read_tokens(resp: Any) -> tuple[int | None, int | None] | None:
    """SDK 응답에서 (입력, 출력) 토큰. Anthropic = input/output_tokens (+캐시 읽기·쓰기), OpenAI = prompt/completion_tokens."""
    u = getattr(resp, "usage", None)
    if u is None:
        return None

    def num(name: str) -> int | None:
        v = getattr(u, name, None)
        return v if isinstance(v, int) else None

    if num("input_tokens") is not None:
        # 프롬프트 캐시를 쓰면 캐시 토큰은 단가가 다르지만(지금 어댑터는 안 씀) 보낸 양은 합쳐서 적는다
        extra = (num("cache_creation_input_tokens") or 0) + (num("cache_read_input_tokens") or 0)
        return num("input_tokens") + extra, num("output_tokens")
    if num("prompt_tokens") is not None:
        return num("prompt_tokens"), num("completion_tokens")
    return None


def _hook_client(inner: Any) -> None:
    """어댑터 안 SDK 의 create 를 한 겹 감싸 usage 를 엿본다 (어댑터 파일은 안 고침). 모양이 다르면 그냥 둠."""
    client = getattr(inner, "_client", None)
    for path in (("messages",), ("chat", "completions")):
        obj = client
        for name in path:
            obj = getattr(obj, name, None)
        create = getattr(obj, "create", None)
        if create is None or getattr(create, "_tune_metered", False):
            continue

        async def wrapped(*a: Any, _create: Any = create, **k: Any) -> Any:
            resp = await _create(*a, **k)
            try:
                _tokens.set(_read_tokens(resp))
            except Exception:  # noqa: BLE001, S110 — 엿보기 실패는 무시 (토큰 모름으로 기록됨)
                pass
            return resp

        wrapped._tune_metered = True  # type: ignore[attr-defined]
        try:
            obj.create = wrapped
        except Exception:  # noqa: BLE001 — 못 끼우면 토큰 없이 기록
            log.warning("LLM 토큰 엿보기를 끼우지 못함: %s", type(inner).__name__)


class MeteredLLM:
    """LLMAdapter 와 같은 모양. 답은 그대로 돌려주고, 부를 때마다 usage_log 에 한 줄."""

    def __init__(self, inner: Any, purpose: str, provider: str = "") -> None:
        self.inner, self.purpose, self.provider = inner, purpose, provider
        self.model = getattr(inner, "model", None) or "fake"
        try:
            _hook_client(inner)
        except Exception:  # noqa: BLE001
            log.warning("LLM 토큰 엿보기를 끼우지 못함: %s", type(inner).__name__)

    async def reply(self, system: str, messages: list[Any]) -> str:
        _tokens.set(None)
        sent = len(system) + sum(len(getattr(m, "text", "")) for m in messages)
        out, status = "", "error"
        try:
            out = await self.inner.reply(system, messages)
            status = "ok"
            return out
        except (TimeoutError, asyncio.CancelledError):
            status = "timeout"  # 요청은 이미 나갔을 수 있음 — 한 줄은 남기되 토큰은 모름
            raise
        finally:
            tok = _tokens.get() or (None, None)
            record_llm(
                self.model,
                tok[0],
                tok[1],
                provider=self.provider,
                purpose=self.purpose,
                chars=sent + len(out or ""),
                status=status,
            )


def metered(llm: Any, purpose: str, provider: str = "") -> MeteredLLM:
    """LLM 어댑터를 감싼다. 예: metered(make_llm(settings), "chat", provider=settings.llm_provider)"""
    return MeteredLLM(llm, purpose, provider)
