"""LG EXAONE 어댑터 (음성 뜻 파악 비교용, 12/9). 시연은 Claude 그대로.

OpenAI 호환 API 면 어디든 붙는다: FriendliAI 서버리스(기본)·전용 엔드포인트, 또는 내 PC 의 vLLM·Ollama.
backend/.env 에 (팀 settings.py 는 안 건드리고 여기서 따로 읽음)
    EXAONE_API_KEY=...            # FriendliAI 토큰 (FRIENDLI_TOKEN 이라고 적어도 됨)
    EXAONE_MODEL=LGAI-EXAONE/K-EXAONE-236B-A23B
    EXAONE_BASE_URL=https://api.friendli.ai/serverless/v1   # 전용이면 …/dedicated/v1, 로컬이면 http://localhost:8001/v1
test 프로필에서는 만들지 않는다 (네트워크 금지).
"""

import re

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..llm.base import Message

THINK = re.compile(r"<think>.*?</think>|<thought>.*?</thought>", re.DOTALL)


class ExaoneSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    exaone_api_key: str = Field(default="", validation_alias=AliasChoices("EXAONE_API_KEY", "FRIENDLI_TOKEN"))
    exaone_model: str = "LGAI-EXAONE/K-EXAONE-236B-A23B"
    exaone_base_url: str = "https://api.friendli.ai/serverless/v1"


class ExaoneLLM:
    def __init__(self, s: ExaoneSettings | None = None, max_tokens: int = 40) -> None:
        s = s or ExaoneSettings()
        if not s.exaone_api_key and "localhost" not in s.exaone_base_url:
            raise ValueError(
                "EXAONE_API_KEY(또는 FRIENDLI_TOKEN) 가 비어 있어요. backend/.env 에 넣어주세요."
            )
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(
            api_key=s.exaone_api_key or "local", base_url=s.exaone_base_url, max_retries=0
        )
        self.model = s.exaone_model
        self.base_url = s.exaone_base_url
        self.max_tokens = max_tokens

    async def reply(self, system: str, messages: list[Message]) -> str:
        resp = await self._client.chat.completions.create(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=0,
            messages=[
                {"role": "system", "content": system},
                *({"role": m.role, "content": m.text} for m in messages),
            ],
            # 생각하기(추론) 끔: 이름표 한 줄만 받으면 되고 3초 안에 와야 함
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        return clean(resp.choices[0].message.content or "")


def clean(answer: str) -> str:
    """생각 태그를 지우고 첫 줄만."""
    text = THINK.sub("", answer).strip()
    return text.split("\n")[0].strip() if text else ""
