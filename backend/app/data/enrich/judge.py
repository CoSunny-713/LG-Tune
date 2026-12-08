"""LLM 판단: 규칙으로 안 되는 빈칸·애매한 판단만 맡긴다 (어댑터는 enrich/llm.py).

- 정해진 JSON 형식으로 받고, 서버가 검사한다(validate). 형식이 틀리면 버린다. 확신 없으면 '모름'
- 판단 결과는 수집 DB 의 llm_judgments 표에 저장해 같은 질문을 다시 하지 않는다
- 검색 판단(search_task)은 "검색 → JSON 정리" 2단계. 검색으로 찾은 이름은 근거 출처와 함께 저장하고,
  근거 문장에 없는 이름은 validate 에서 버린다 (지어내기 방지)
  검색 결과는 정리 전에 `kind:search` 로 먼저 저장 → 정리가 실패해도 다음엔 검색 없이 정리만 다시 (#49)
- 하루 검색 한도(settings.gemini_daily_search_limit)를 넘으면 SearchBudgetExceeded → 멈추고 다음 날 이어서.
  사용량은 llm_judgments 에 kind='search_usage', key=날짜 로 센다
"""

import hashlib
import json
from collections.abc import Callable
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.settings import settings

from ..collect_db import LlmJudgment
from .llm import LLMAdapter, SearchResult


class SearchBudgetExceeded(Exception):
    """오늘 검색 한도를 다 씀. 다음 날 이어서."""


class Judgment(BaseModel):
    """ask() 의 기본 답 모양."""

    value: Any
    confidence: float = Field(ge=0, le=1)


Validate = Callable[[dict[str, Any]], dict[str, Any] | None]
SearchValidate = Callable[[dict[str, Any], SearchResult], dict[str, Any] | None]


class Judge:
    def __init__(
        self,
        llm: LLMAdapter,
        session: Session,
        model: str | None = None,
        daily_search_limit: int | None = None,
    ):
        self.llm = llm
        self.session = session
        self.model = model or getattr(llm, "name", "fake")  # 어떤 LLM 이 판단했는지 기록용
        self.daily_search_limit = (
            daily_search_limit if daily_search_limit is not None else settings.gemini_daily_search_limit
        )
        self.gate = getattr(llm, "gate", None)  # 유료 어댑터의 문지기 (항목 수 기록용)
        self.asked = 0  # 이번에 실제로 LLM 에 물은 수 (캐시 제외)
        self.searched = 0

    # ── 저장·불러오기 ──
    def _saved(self, kind: str, qkey: str) -> LlmJudgment | None:
        return self.session.scalar(
            select(LlmJudgment).where(LlmJudgment.kind == kind, LlmJudgment.question_key == qkey)
        )

    def _save(
        self, kind: str, qkey: str, question: dict[str, Any], answer: dict[str, Any], model: str
    ) -> None:
        # SQLAlchemy 일반 방식 (찾아서 있으면 고치고 없으면 추가): SQLite·PostgreSQL 어느 쪽에서도 같게 동작
        conf = answer.get("confidence")
        values = {
            "question": question,
            "answer": answer,
            "confidence": float(conf) if isinstance(conf, int | float) else 0.0,
            "model": model,
        }
        if (row := self._saved(kind, qkey)) is not None:
            for k, v in values.items():
                setattr(row, k, v)
        else:
            self.session.add(LlmJudgment(kind=kind, question_key=qkey, **values))
        self.session.commit()

    def saved_answer(self, kind: str, question: dict[str, Any]) -> dict[str, Any] | None:
        """저장된 답 (없으면 None). LLM 을 부르지 않는다 — 견적·이어서 하기에서 '이미 판단한 건'을 가릴 때."""
        row = self._saved(kind, self.question_key(kind, question))
        return row.answer if row is not None else None

    # ── 예전 모양 (값 + 확신도) ──
    def ask(self, kind: str, question: dict[str, Any]) -> Judgment | None:
        """판단 하나 ({"value", "confidence"}). 저장된 답이 있으면 LLM 을 부르지 않는다. 형식이 틀리면 None."""
        qkey = self.question_key(kind, question)
        if (saved := self._saved(kind, qkey)) is not None:
            return Judgment.model_validate(saved.answer)
        self.asked += 1
        judgment = self.parse(self.llm.ask_json(self.prompt(kind, question)))
        if judgment is None:
            return None
        self._save(kind, qkey, question, judgment.model_dump(), self.model)
        return judgment

    # ── 검색 없는 판단 ──
    def ask_task(
        self,
        kind: str,
        question: dict[str, Any],
        prompt: str,
        schema: dict[str, Any],
        validate: Validate,
        items: int = 1,
    ) -> dict[str, Any] | None:
        """JSON 판단. validate 가 None 을 돌려주면(형식·값이 틀림) 저장하지 않고 None (다음에 다시 물음)."""
        qkey = self.question_key(kind, question)
        if (saved := self._saved(kind, qkey)) is not None:
            return saved.answer
        self.asked += 1
        self._begin(items)
        obj = self._load_json(self.llm.ask_json(prompt, schema))
        answer = self._check(validate, obj)
        if answer is None:
            return None
        self._save(kind, qkey, question, answer, self.model)
        return answer

    # ── 검색 판단 ──
    def searches_today(self) -> int:
        row = self._saved("search_usage", date.today().isoformat())
        return int((row.answer or {}).get("count", 0)) if row else 0

    def _count_search(self) -> None:
        n = self.searches_today() + 1
        today = date.today().isoformat()
        self._save("search_usage", today, {"date": today}, {"count": n}, self.model)

    def search_task(
        self,
        kind: str,
        question: dict[str, Any],
        search_prompt: str,
        structure_prompt: Callable[[SearchResult], str],
        schema: dict[str, Any],
        validate: SearchValidate,
    ) -> dict[str, Any] | None:
        """검색 → JSON 정리 → 근거 검사. 검색을 했으면 결과가 '모름'이어도 저장해 다시 검색하지 않는다."""
        qkey = self.question_key(kind, question)
        if (saved := self._saved(kind, qkey)) is not None:
            return saved.answer
        # 검색 결과는 정리 전에 먼저 저장한다 (#49): 정리가 실패해도 다시 호출하면 검색 없이 정리만 이어서
        stage_kind = f"{kind}:search"
        stage = self._saved(stage_kind, qkey)
        if stage is not None:
            result = SearchResult.from_dict(stage.answer)
        else:
            if self.searches_today() >= self.daily_search_limit:
                raise SearchBudgetExceeded(f"오늘 검색 {self.daily_search_limit}회를 다 씀 — 내일 이어서")
            self._begin(1)
            result = self.llm.search(search_prompt)
            self.searched += 1
            self._count_search()
            self._save(stage_kind, qkey, question, result.to_dict(), f"{self.model}+search")
        self.asked += 1
        obj = self._load_json(self.llm.ask_json(structure_prompt(result), schema))
        answer = self._check(validate, obj, result)
        if answer is None:
            return (
                None  # 정리 형식이 틀림: 최종 결과는 저장 안 함 (검색 결과는 저장돼 있어 다음에 정리만 다시)
            )
        answer["queries"] = result.queries
        self._save(kind, qkey, question, answer, f"{self.model}+search")
        return answer

    # ── 도우미 ──
    def _begin(self, items: int) -> None:
        if self.gate is not None:
            self.gate.begin_item(items)

    @staticmethod
    def _check(
        validate: Callable[..., dict[str, Any] | None], obj: dict[str, Any] | None, *extra: Any
    ) -> dict[str, Any] | None:
        """검사 함수를 부르되, 엉뚱한 모양의 답(예: 목록이어야 할 칸이 숫자) 때문에 오류가 나면 '형식 틀림'(None)으로 본다."""
        if obj is None:
            return None
        try:
            return validate(obj, *extra)
        except (TypeError, KeyError, ValueError, AttributeError):
            return None

    @staticmethod
    def _load_json(text: str) -> dict[str, Any] | None:
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return None
        return obj if isinstance(obj, dict) else None

    @staticmethod
    def prompt(kind: str, question: dict[str, Any]) -> str:
        q = json.dumps(question, ensure_ascii=False)
        return f'[{kind}] {q}\nJSON {{"value": ..., "confidence": 0~1}} 로만 답하세요.'

    @staticmethod
    def question_key(kind: str, question: dict[str, Any]) -> str:
        raw = json.dumps({"kind": kind, "q": question}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def parse(answer: str) -> Judgment | None:
        """ask() 답 검사. JSON 이 아니거나 모양이 틀리면 None."""
        try:
            return Judgment.model_validate_json(answer)
        except ValidationError:
            return None
