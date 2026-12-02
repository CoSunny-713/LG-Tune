"""데이터 보강용 LLM 어댑터: 진짜(Gemini)·가짜(테스트)를 같은 모양으로 갈아 끼운다. 나중에 Claude 도 같은 모양으로.

모양 (LLMAdapter)
- ask_json(prompt, schema): 검색 없이 판단. 정해진 JSON 형식(schema)으로만 답하게 하고 문자열로 돌려준다
- search(prompt): 구글 검색을 써서 답한 글 + 근거(출처 URL·제목, 어느 문장이 어느 출처에 근거하는지)
  Gemini 2.5 는 검색과 JSON 형식을 같이 못 써서 "search → ask_json 으로 정리" 2단계로 쓴다 (judge.py)

보내는 내용: 공개 편성 정보(프로그램 제목·채널·방송일·TMDB 후보)만. 시청자 정보는 보내지 않는다
(무료 등급은 입력이 구글 제품 개선에 쓰임 — 명세 7장).
키: settings.gemini_api_key (backend/.env GEMINI_API_KEY) 로만 읽고, 머리글로만 보내며 로그·저장에 남기지 않는다.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.settings import settings

from ..sources import SourceError
from ..sources.http import PoliteClient

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_INTERVAL_S = 6.5  # 무료 등급 분당 요청 한도(약 10회) 안쪽


@dataclass
class Source:
    uri: str
    title: str = ""


@dataclass
class SearchResult:
    text: str  # 검색을 바탕으로 쓴 답
    sources: list[Source] = field(default_factory=list)  # 근거 웹 출처
    supports: list[tuple[str, list[int]]] = field(default_factory=list)  # (답 속 문장, 근거 출처 번호들)
    queries: list[str] = field(default_factory=list)  # 실제로 쓴 검색어

    def evidence_for(self, name: str) -> list[Source]:
        """이름이 들어 있는 '근거 있는 문장'의 출처들. 없으면 [] → 그 이름은 버린다."""
        idx = {i for text, ids in self.supports if name and name in text for i in ids}
        return [self.sources[i] for i in sorted(idx) if 0 <= i < len(self.sources)]


class LLMAdapter(Protocol):
    name: str  # 기록용 (llm_judgments.model)

    def ask_json(self, prompt: str, schema: dict[str, Any] | None = None) -> str: ...

    def search(self, prompt: str) -> SearchResult: ...


class GeminiAdapter:
    """Gemini REST (generateContent). 새 패키지 없이 PoliteClient.post_json 으로."""

    def __init__(
        self,
        judge_model: str | None = None,
        search_model: str | None = None,
        client: PoliteClient | None = None,
        key: str | None = None,
    ):
        self.judge_model = judge_model or settings.gemini_judge_model
        self.search_model = search_model or settings.gemini_search_model
        self.client = client or PoliteClient(interval_s=GEMINI_INTERVAL_S, timeout_s=60.0, retries=2)
        self._key = key if key is not None else settings.gemini_api_key.get_secret_value()
        self.name = f"gemini:{self.judge_model}"

    def _call(self, model: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._key:
            raise SourceError("GEMINI_API_KEY 가 비어 있음 (backend/.env)")
        return self.client.post_json(
            f"{GEMINI_BASE}/{model}:generateContent", payload, headers={"x-goog-api-key": self._key}
        )

    @staticmethod
    def _text(data: dict[str, Any]) -> str:
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        return "".join(p.get("text", "") for p in parts if isinstance(p, dict))

    def ask_json(self, prompt: str, schema: dict[str, Any] | None = None) -> str:
        config: dict[str, Any] = {"temperature": 0, "responseMimeType": "application/json"}
        if schema:
            config["responseSchema"] = schema
        data = self._call(
            self.judge_model,
            {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config},
        )
        return self._text(data)

    def search(self, prompt: str) -> SearchResult:
        data = self._call(
            self.search_model,
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"temperature": 0},
            },
        )
        meta = ((data.get("candidates") or [{}])[0]).get("groundingMetadata") or {}
        sources = [
            Source(uri=(c.get("web") or {}).get("uri", ""), title=(c.get("web") or {}).get("title", ""))
            for c in meta.get("groundingChunks") or []
        ]
        supports = [
            ((s.get("segment") or {}).get("text", ""), list(s.get("groundingChunkIndices") or []))
            for s in meta.get("groundingSupports") or []
        ]
        return SearchResult(self._text(data), sources, supports, list(meta.get("webSearchQueries") or []))


class FakeLLM:
    """가짜 LLM (테스트). 정해 둔 답을 돌려주고, 부른 횟수를 센다. 네트워크 없음."""

    name = "fake"

    def __init__(
        self,
        answers: dict[str, str] | None = None,
        searches: dict[str, SearchResult] | None = None,
        default: str = '{"value": "모름", "confidence": 0}',
    ):
        self.answers = answers or {}  # 질문에 들어 있는 말 → JSON 답
        self.searches = searches or {}  # 검색 질문에 들어 있는 말 → 검색 결과
        self.default = default
        self.calls = 0
        self.search_calls = 0
        self.prompts: list[str] = []

    def ask_json(self, prompt: str, schema: dict[str, Any] | None = None) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        return next((a for k, a in self.answers.items() if k in prompt), self.default)

    def search(self, prompt: str) -> SearchResult:
        self.search_calls += 1
        self.prompts.append(prompt)
        return next((r for k, r in self.searches.items() if k in prompt), SearchResult(text="", sources=[]))


def make_llm() -> LLMAdapter:
    """설정에 맞는 어댑터. test 프로필이면 늘 가짜 (네트워크 금지)."""
    if settings.profile == "test" or settings.data_llm_provider == "fake":
        return FakeLLM()
    if settings.data_llm_provider == "gemini":
        return GeminiAdapter()
    raise NotImplementedError(
        f"아직 없는 LLM 어댑터: {settings.data_llm_provider} (claude 는 같은 모양으로 추가)"
    )


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
