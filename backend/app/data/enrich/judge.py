"""LLM 판단: 규칙으로 안 되는 빈칸·애매한 판단만 맡긴다.

- 정해진 JSON 형식({"value": ..., "confidence": 0~1})으로 받고, 서버가 검사한다. 형식이 틀리면 버린다.
- 판단 결과는 수집 DB 의 llm_judgments 표에 저장해 같은 질문을 다시 하지 않는다.
  형식이 틀린 답은 저장하지 않는다 (다음에 다시 물어봄).
- 진짜 LLM 은 나중에 app/llm 의 Claude/OpenAI 연결을 감싸서 쓴다. 테스트는 sources/fake.FakeJudgeLLM.
"""

import hashlib
import json
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..collect_db import LlmJudgment, upsert


class JudgeLLM(Protocol):
    def ask_json(self, prompt: str) -> str:
        """질문 → JSON 문자열 답."""
        ...


class Judgment(BaseModel):
    """LLM 이 돌려줘야 하는 모양."""

    value: Any
    confidence: float = Field(ge=0, le=1)


class Judge:
    def __init__(self, llm: JudgeLLM, session: Session, model: str = "fake"):
        self.llm = llm
        self.session = session
        self.model = model  # 어떤 LLM 이 판단했는지 기록용

    def ask(self, kind: str, question: dict[str, Any]) -> Judgment | None:
        """판단 하나. 저장된 답이 있으면 LLM 을 부르지 않는다. 형식이 틀리면 None.

        kind 예: "series_key"(회차 묶음), "match"(짝짓기), "genre"(장르), "person"(동명이인)
        TODO: kind 별 질문 문구와 value 모양 검사.
        """
        qkey = self.question_key(kind, question)
        saved = self.session.scalar(
            select(LlmJudgment).where(LlmJudgment.kind == kind, LlmJudgment.question_key == qkey)
        )
        if saved is not None:
            return Judgment.model_validate(saved.answer)

        judgment = self.parse(self.llm.ask_json(self.prompt(kind, question)))
        if judgment is None:
            return None
        upsert(
            self.session,
            LlmJudgment,
            [
                {
                    "kind": kind,
                    "question_key": qkey,
                    "question": question,
                    "answer": judgment.model_dump(),
                    "confidence": judgment.confidence,
                    "model": self.model,
                }
            ],
            keys=["kind", "question_key"],
        )
        return judgment

    @staticmethod
    def prompt(kind: str, question: dict[str, Any]) -> str:
        """LLM 에 보낼 질문. TODO: kind 별 설명 문구."""
        q = json.dumps(question, ensure_ascii=False)
        return f'[{kind}] {q}\nJSON {{"value": ..., "confidence": 0~1}} 로만 답하세요.'

    @staticmethod
    def question_key(kind: str, question: dict[str, Any]) -> str:
        raw = json.dumps({"kind": kind, "q": question}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def parse(answer: str) -> Judgment | None:
        """LLM 답 검사. JSON 이 아니거나 모양이 틀리면 None."""
        try:
            return Judgment.model_validate_json(answer)
        except ValidationError:
            return None
