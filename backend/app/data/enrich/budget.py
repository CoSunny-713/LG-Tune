"""유료 LLM 호출의 문지기: 스위치 확인 → 상한 확인 → 호출 → 기록.

- Claude 어댑터는 호출마다 CallGate 를 거친다. gate 가 없으면 호출하지 않는다 (기록 없는 유료 호출 금지)
- before(): 스위치(ALLOW_PAID_LLM) 꺼짐이면 PaidLlmDisabled, 이번 실행 상한을 넘을 수 있으면 CostCapReached
  (넘을 수 있다 = 지금까지 쓴 금액 + 이 호출이 최대로 쓸 금액 > 상한. 최대치는 답변 토큰·검색 횟수 상한으로 계산)
- after(): 실제 usage 로 금액을 계산해 llm_calls 표에 한 줄 저장하고 누적
SQLAlchemy 일반 방식만 사용 (PostgreSQL 로 옮겨도 그대로).
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.settings import settings

from ..collect_db import LlmCall
from .pricing import call_cost, search_cost, token_cost

SEARCH_INPUT_ALLOWANCE = 15_000  # 검색 1회가 입력 토큰에 더할 수 있는 최대치(보수적 가정). 실제 usage 로 정산
CHARS_PER_TOKEN_FLOOR = 1.0  # 입력 토큰 상한 추정: 1글자 = 1토큰 (한글도 이보다 적게 나옴)


class PaidLlmDisabled(Exception):
    """ALLOW_PAID_LLM 이 꺼져 있음. 값은 사람이 backend/.env 에서 직접 바꾼다."""


class CostCapReached(Exception):
    """이번 실행의 상한 금액에 닿음 (또는 다음 호출이 넘길 수 있음). 같은 명령을 다시 실행하면 이어서 한다."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    searches: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write
        self.searches += other.searches


@dataclass
class CallRecord:
    model: str
    call_kind: str  # judge | search
    usage: Usage
    stop_reason: str = ""
    request_id: str = ""

    @property
    def cost(self) -> float:
        u = self.usage
        return call_cost(self.model, u.input_tokens, u.output_tokens, u.cache_read, u.cache_write, u.searches)


def worst_case_cost(model: str, prompt_chars: int, max_tokens: int, max_searches: int) -> float:
    """이 호출이 최대로 쓸 수 있는 금액 (상한 검사용). 실제는 대개 훨씬 적다."""
    input_tokens = int(prompt_chars / CHARS_PER_TOKEN_FLOOR) + max_searches * SEARCH_INPUT_ALLOWANCE
    return token_cost(model, input_tokens, max_tokens) + search_cost(max_searches)


class CallGate:
    def __init__(self, session: Session, mode: str, cap: float | None = None):
        self.session = session
        self.mode = mode  # trial | run | adhoc
        self.cap = cap
        self.spent = 0.0  # 이번 실행에서 쓴 금액
        self.calls = 0
        self.by_task: dict[str, float] = {}  # 작업별로 쓴 금액
        self.task = ""  # 지금 하는 작업 (기록용)
        self._pending_items = 0

    def begin_item(self, n: int = 1) -> None:
        """다음에 기록할 호출이 처리하는 항목 수 (개당 평균 계산용). 이어지는 호출(정리·이어받기)은 0."""
        self._pending_items = n

    def before(self, worst_case: float) -> None:
        if not settings.allow_paid_llm:
            raise PaidLlmDisabled("ALLOW_PAID_LLM 이 꺼져 있음 — backend/.env 에서 사람이 직접 켜야 함")
        if self.cap is not None and self.spent + worst_case > self.cap:
            raise CostCapReached(
                f"상한 ${self.cap:.2f} 에 닿음 (쓴 금액 ${self.spent:.4f}, 다음 호출 최대 ${worst_case:.4f})"
            )

    def after(self, rec: CallRecord) -> float:
        cost = rec.cost
        u = rec.usage
        self.session.add(
            LlmCall(
                run_mode=self.mode,
                task=self.task,
                model=rec.model,
                call_kind=rec.call_kind,
                items=self._pending_items,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read,
                cache_write_tokens=u.cache_write,
                web_searches=u.searches,
                cost_usd=cost,
                stop_reason=rec.stop_reason,
                request_id=rec.request_id,
            )
        )
        self.session.commit()
        self._pending_items = 0
        self.spent += cost
        self.by_task[self.task] = self.by_task.get(self.task, 0.0) + cost
        self.calls += 1
        return cost


# ── 기록 보기 ──


def month_spent(session: Session, today: date | None = None) -> float:
    """이번 달 유료 호출에 쓴 금액."""
    today = today or date.today()
    first = datetime(today.year, today.month, 1)
    nxt = datetime(today.year + (today.month == 12), today.month % 12 + 1, 1)
    total = session.scalar(
        select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)).where(
            LlmCall.created_at >= first, LlmCall.created_at < nxt
        )
    )
    return float(total or 0.0)


@dataclass
class TaskAverage:
    items: int
    calls: int
    input_tokens: int
    output_tokens: int
    searches: int
    cost: float

    def per(self, field: str) -> float:
        return getattr(self, field) / self.items if self.items else 0.0


def task_averages(session: Session) -> dict[str, TaskAverage]:
    """작업별 실측 합계 (시험·실행 기록). 항목 수가 0이면 아직 측정 전."""
    rows = session.execute(
        select(
            LlmCall.task,
            func.sum(LlmCall.items),
            func.count(LlmCall.id),
            func.sum(LlmCall.input_tokens + LlmCall.cache_read_tokens + LlmCall.cache_write_tokens),
            func.sum(LlmCall.output_tokens),
            func.sum(LlmCall.web_searches),
            func.sum(LlmCall.cost_usd),
        )
        .where(LlmCall.run_mode.in_(("trial", "run")))
        .group_by(LlmCall.task)
    ).all()
    return {
        r[0]: TaskAverage(
            int(r[1] or 0), int(r[2]), int(r[3] or 0), int(r[4] or 0), int(r[5] or 0), float(r[6] or 0)
        )
        for r in rows
    }
