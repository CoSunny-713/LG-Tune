"""데이터 보강용 LLM 어댑터: 진짜(Gemini·Claude)·가짜(테스트)를 같은 모양으로 갈아 끼운다. Claude(유료, 문지기 gate 필수)도 같은 모양.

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

import anthropic

from app.settings import settings

from ..sources import SourceError
from ..sources.http import PoliteClient
from .budget import CallGate, CallRecord, Usage, worst_case_cost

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

    def to_dict(self) -> dict[str, Any]:
        """검색 결과를 저장할 수 있는 모양으로 (정리 단계만 다시 할 때 쓴다)."""
        return {
            "text": self.text,
            "sources": [{"uri": s.uri, "title": s.title} for s in self.sources],
            "supports": [[t, list(ids)] for t, ids in self.supports],
            "queries": list(self.queries),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SearchResult":
        return cls(
            text=str(d.get("text", "")),
            sources=[Source(str(s.get("uri", "")), str(s.get("title", ""))) for s in d.get("sources", [])],
            supports=[(str(t), [int(i) for i in ids]) for t, ids in d.get("supports", [])],
            queries=[str(q) for q in d.get("queries", [])],
        )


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


class ClaudeRejected(SourceError):
    """Claude 가 요청 자체를 거절함 (도구 종류·모델 이름·인증 등 설정 문제). 다시 해도 같으니 멈추고 사람에게 알린다."""


class ClaudeAdapter:
    """Claude Messages API (공식 anthropic 패키지). 유료 → 호출마다 CallGate 를 거친다 (스위치·상한·기록).

    - ask_json: 정해진 JSON 형식(output_config.format)으로만 답. 검색 없음 (판단 모델, 기본 Haiku)
    - search: 웹 검색 도구(서버 도구) + 인용 → SearchResult. 검색 모델(기본 Sonnet). 호출당 검색 max_uses 제한
    - 보내는 내용은 공개 편성 정보만. 키는 settings.anthropic_api_key 로만 읽고 로그·저장에 남기지 않음
    - temperature 등은 보내지 않음 (Claude 5.5 는 기본값 외를 거부)
    """

    PAUSE_RESUMES = 2  # 서버가 검색을 쉬었다 이어받을 수 있는 최대 횟수 (이어받기도 상한·기록 대상)

    def __init__(
        self,
        gate: CallGate | None = None,
        judge_model: str | None = None,
        search_model: str | None = None,
        client: Any = None,
        key: str | None = None,
    ):
        self.judge_model = judge_model or settings.claude_judge_model
        self.search_model = search_model or settings.claude_search_model
        self.gate = gate
        self.name = f"claude:{self.judge_model}"
        self._key = key if key is not None else settings.anthropic_api_key
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            if not self._key:
                raise SourceError("ANTHROPIC_API_KEY 가 비어 있음 (backend/.env)")
            self._client = anthropic.Anthropic(api_key=self._key, timeout=120.0)
        return self._client

    def count_tokens(self, model: str, prompt: str) -> int:
        """무료 토큰 세기 (스위치와 무관, 기록 안 함)."""
        try:
            r = self.client.messages.count_tokens(model=model, messages=[{"role": "user", "content": prompt}])
        except anthropic.APIError as e:
            raise SourceError(f"Claude 토큰 세기 실패: {type(e).__name__}") from None
        return int(r.input_tokens)

    def _create(self, kind: str, model: str, searches: int, prompt_chars: int, **kw: Any) -> Any:
        if self.gate is None:
            raise RuntimeError("ClaudeAdapter 는 CallGate 없이 호출할 수 없음 (스위치·상한·기록)")
        max_tokens = settings.claude_max_tokens
        self.gate.before(worst_case_cost(model, prompt_chars, max_tokens, searches))
        try:
            resp = self.client.messages.create(model=model, max_tokens=max_tokens, **kw)
        except (
            anthropic.BadRequestError,
            anthropic.NotFoundError,
            anthropic.AuthenticationError,
            anthropic.PermissionDeniedError,
        ) as e:
            raise ClaudeRejected(
                f"Claude 가 요청을 거절함 ({type(e).__name__} {getattr(e, 'status_code', '')}): "
                f"{str(getattr(e, 'message', ''))[:300]}"
            ) from None
        except anthropic.APIError as e:
            raise SourceError(
                f"Claude 요청 실패: {type(e).__name__} {getattr(e, 'status_code', '')}"
            ) from None
        u = resp.usage
        st = getattr(u, "server_tool_use", None)
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0,
            searches=(getattr(st, "web_search_requests", 0) or 0) if st else 0,
        )
        self.gate.after(
            CallRecord(model, kind, usage, resp.stop_reason or "", getattr(resp, "_request_id", "") or "")
        )
        return resp

    @staticmethod
    def _text(resp: Any) -> str:
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    def ask_json(self, prompt: str, schema: dict[str, Any] | None = None) -> str:
        cfg: dict[str, Any] = {"effort": settings.claude_effort}
        if schema:
            cfg["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        resp = self._create(
            "judge",
            self.judge_model,
            0,
            len(prompt),
            messages=[{"role": "user", "content": prompt}],
            output_config=cfg,
        )
        return "" if resp.stop_reason in ("max_tokens", "refusal") else self._text(resp)

    def search(self, prompt: str) -> SearchResult:
        max_uses = settings.claude_search_max_uses
        tool = {"type": settings.claude_search_tool, "name": "web_search", "max_uses": max_uses}
        system = "웹 검색 결과에 근거해서만 답하세요. 출처에서 확인되지 않는 사람 이름은 쓰지 마세요. 모르면 모른다고 쓰세요."
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        text = ""
        sources: list[Source] = []
        supports: list[tuple[str, list[int]]] = []
        queries: list[str] = []
        for _ in range(self.PAUSE_RESUMES + 1):
            resp = self._create(
                "search",
                self.search_model,
                max_uses,
                len(prompt) + len(system),
                system=system,
                messages=messages,
                tools=[tool],
                output_config={"effort": settings.claude_effort},
            )
            for b in resp.content:
                t = getattr(b, "type", "")
                if t == "text":
                    text += b.text
                    ids: set[int] = set()
                    for c in getattr(b, "citations", None) or []:
                        url = getattr(c, "url", "") or ""
                        if not url:
                            continue
                        uris = [s.uri for s in sources]
                        if url not in uris:
                            sources.append(Source(url, getattr(c, "title", "") or ""))
                            uris.append(url)
                        ids.add(uris.index(url))
                    if ids:
                        supports.append((b.text, sorted(ids)))
                elif t == "server_tool_use" and getattr(b, "name", "") == "web_search":
                    q = (getattr(b, "input", None) or {}).get("query")
                    if q:
                        queries.append(str(q))
            if resp.stop_reason != "pause_turn":
                break
            messages = [messages[0], {"role": "assistant", "content": resp.content}]
        return SearchResult(text, sources, supports, queries)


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


def make_llm(gate: CallGate | None = None) -> LLMAdapter:
    """설정에 맞는 어댑터. test 프로필이면 늘 가짜 (네트워크 금지). claude 는 gate(스위치·상한·기록) 필수."""
    if settings.profile == "test" or settings.data_llm_provider == "fake":
        return FakeLLM()
    if settings.data_llm_provider == "gemini":
        return GeminiAdapter()
    if settings.data_llm_provider == "claude":
        return ClaudeAdapter(gate)
    raise NotImplementedError(f"아직 없는 LLM 어댑터: {settings.data_llm_provider}")


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)
