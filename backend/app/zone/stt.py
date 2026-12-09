"""말(녹음) → 글 (STT) 어댑터. fake 가 기본, 진짜는 OpenAI gpt-transcribe.

- 키: 팀 설정의 OPENAI_API_KEY (backend/.env) 를 그대로 읽음. 설정 파일은 안 고침
- 켜기: .env 에 STT_PROVIDER=whisper (팀 설정에 이미 있는 값. OpenAI 음성 인식이라는 뜻으로 씀)
- test 프로필에서는 항상 fake (네트워크 호출 금지 규칙)
- 왜 gpt-transcribe: 녹음을 보내면 바로 글이 옴(기다리며 묻는 방식 아님) · 브라우저 녹음(webm·mp4) 그대로 받음
  · 낱말 힌트(keywords)로 "ZONE·자막·레시피" 같은 우리 낱말을 잘 듣게 할 수 있음 · 1분 $0.0045
"""

import io
from typing import Protocol

from ..settings import Settings

MODEL = "gpt-transcribe"
MAX_BYTES = 2_000_000  # 눌러서 말하기 한 번 (몇 초) 이면 충분. 그보다 크면 거절
KEYWORDS = ("ZONE", "존", "자막", "레시피", "편성", "트로트", "여행", "요리", "교양", "추억여행")
CONTEXT = "어르신이 TV 리모컨에 대고 하는 짧은 한국어 명령. 예: 트로트 ZONE 틀어줘. 자막 켜줘. 여기 어디야?"
EXT = {
    "audio/webm": "webm",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}
EXT |= {"audio/ogg": "ogg", "audio/m4a": "m4a", "audio/x-m4a": "m4a", "audio/flac": "flac"}


class SttError(RuntimeError):
    pass


class SttAdapter(Protocol):
    async def transcribe(self, audio: bytes, content_type: str, words: list[str]) -> str:
        """녹음 → 글. words = 이번에 잘 들어야 할 낱말 (그분 ZONE 이름 등)."""
        ...


class FakeStt:
    """가짜: 녹음 내용이 글자면 그 글자를 돌려준다 (테스트·키 없는 개발용)."""

    async def transcribe(self, audio: bytes, content_type: str, words: list[str]) -> str:
        try:
            return audio.decode("utf-8").strip()
        except UnicodeDecodeError:
            return ""


class OpenAIStt:
    def __init__(self, api_key: str, model: str = MODEL, timeout_s: float = 8.0) -> None:
        from openai import AsyncOpenAI

        self.client = AsyncOpenAI(api_key=api_key, timeout=timeout_s, max_retries=1)
        self.model = model

    async def transcribe(self, audio: bytes, content_type: str, words: list[str]) -> str:
        ext = EXT.get(content_type.split(";")[0].strip().lower(), "webm")
        clean = [w for w in dict.fromkeys([*KEYWORDS, *words]) if w and not any(ch in w for ch in "<>\r\n")]
        try:
            out = await self.client.audio.transcriptions.create(
                model=self.model,
                file=(f"say.{ext}", io.BytesIO(audio)),
                prompt=CONTEXT,
                extra_body={"keywords": clean[:40], "languages": ["ko"]},
            )
        except Exception as e:
            raise SttError(f"{type(e).__name__}: {e}") from e
        return (out.text or "").strip()


def make_stt(s: Settings) -> SttAdapter:
    if s.profile == "test" or s.stt_provider == "fake":
        return FakeStt()
    if not s.openai_api_key:
        raise SttError("backend/.env 에 OPENAI_API_KEY 가 없어요")
    return OpenAIStt(s.openai_api_key)
