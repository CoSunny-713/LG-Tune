"""돈 드는 단계: 규칙으로 안 된 프로그램만 LLM 에 묶어서 묻는다.

- 제목·채널만 보낸다 (검색 없음). 답은 정해진 장르·태그 안에서만, 모르면 '모름'.
- 출연자·줄거리는 묻지도 받지도 않는다 (출처 없이 그럴듯하게 지어내기 쉬움).
- 한 번에 BATCH 개씩. 호출 전마다 상한(호출 수·금액)을 확인하고 넘으면 멈춘다.
- 호출 기록은 usage_log 에 남는다 (usage.metered).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .. import usage
from ..usage_cost import DEFAULT_PRICES, load_prices, row_cost
from .rules import GENRES, TAGS

BATCH = 40
OUT_TOKENS_PER_ITEM = 14  # 답 한 줄 (번호|장르|태그|확신) 어림값 — 상한 확인용
PURPOSE = "enrich.genre"

SYSTEM = (
    "너는 한국 TV 편성표 정리 담당이다. 프로그램마다 채널 이름과 제목만 보고 장르를 고른다.\n"
    f"장르(하나만): {', '.join(GENRES)}, 모름\n"
    f"태그(0~2개, 쉼표): {', '.join(TAGS)}\n"
    "규칙:\n"
    "- 제목과 채널만으로 분명할 때만 고른다. 확실하지 않으면 추측하지 말고 '모름'.\n"
    "- 출연자, 줄거리, 설명은 쓰지 않는다.\n"
    "- 받은 줄마다 한 줄씩, 이 모양으로만 답한다: 번호|장르|태그|확신\n"
    "  확신은 0~9 숫자 (9 = 아주 확실). 태그가 없으면 비워 둔다. 예: 3|다큐|여행|8\n"
    "- 다른 말은 쓰지 않는다."
)


@dataclass
class Item:
    series_key: str
    title: str
    channel: str


@dataclass
class Answer:
    genre: str  # "" = 모름
    tags: tuple[str, ...]
    confidence: float


@dataclass
class LlmReport:
    calls: int = 0
    asked: int = 0
    answered: int = 0
    unknown: int = 0
    bad_lines: int = 0
    cost_usd: float | None = 0.0  # 단가표에 모델이 없으면 None
    cost_is_estimate: bool = False
    stopped_by: str = ""  # max_calls | max_usd | error | ""
    model: str = ""
    answers: dict[str, Answer] = field(default_factory=dict)


def prompt(items: list[Item]) -> str:
    return "\n".join(f"{i}|{it.channel}|{it.title}" for i, it in enumerate(items, 1))


def parse(text: str, n: int) -> tuple[dict[int, Answer], int]:
    """답 글 → {번호: Answer}. 모양이 틀리거나 목록 밖 값인 줄은 버린다 (bad 로 셈)."""
    out: dict[int, Answer] = {}
    bad = 0
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.strip().split("|")]
        if len(parts) != 4 or not parts[0].isdigit():
            bad += bool(line.strip())
            continue
        no, genre, tags_s, conf = int(parts[0]), parts[1], parts[2], parts[3]
        tags = tuple(t.strip() for t in tags_s.split(",") if t.strip())
        ok = (
            1 <= no <= n
            and no not in out
            and (genre in GENRES or genre == "모름")
            and all(t in TAGS for t in tags)
            and conf.isdigit()
            and 0 <= int(conf) <= 9
        )
        if not ok:
            bad += 1
            continue
        out[no] = Answer("" if genre == "모름" else genre, tags[:2], int(conf) / 9)
    return out, bad


def estimate_tokens(items: list[Item]) -> tuple[int, int]:
    """호출 전 어림: 한글은 대략 글자당 토큰 1개로 넉넉히 잡는다."""
    return len(SYSTEM) + len(prompt(items)), len(items) * OUT_TOKENS_PER_ITEM


def _cost(price: dict[str, Any] | None, tokens: tuple[int | None, int | None]) -> float | None:
    if price is None:
        return None
    return row_cost(price, {"kind": "llm", "input_tokens": tokens[0], "output_tokens": tokens[1]})


def make_llm() -> Any:
    """backend/.env 설정대로. Claude 면 답이 잘리지 않게 max_tokens 만 넉넉히 준다 (어댑터 파일은 안 고침)."""
    from ...llm import make_llm as base_make
    from ...settings import settings

    if settings.profile != "test" and settings.llm_provider == "claude":
        from ...llm.claude import ClaudeLLM

        inner: Any = ClaudeLLM(
            api_key=settings.anthropic_api_key,
            model=settings.claude_realtime_model,
            max_tokens=BATCH * OUT_TOKENS_PER_ITEM * 2,
        )
    else:
        inner = base_make(settings)
    return usage.metered(inner, PURPOSE, provider=settings.llm_provider)


async def _call(llm: Any, messages: list[Any]) -> tuple[str, tuple[int | None, int | None] | None]:
    """답 + 방금 호출의 실제 토큰 (SDK 가 줬을 때만. asyncio.run 밖에서는 안 보여서 안에서 읽는다)."""
    text = await llm.reply(SYSTEM, messages)
    return text, usage._tokens.get()


def ask(
    items: list[Item],
    llm: Any,
    *,
    max_calls: int,
    max_usd: float | None,
    batch: int = BATCH,
    prices_path: Any = DEFAULT_PRICES,
) -> LlmReport:
    from ...llm.base import Message

    rep = LlmReport(model=getattr(llm, "model", "") or "")
    price = load_prices(prices_path).find("llm", rep.model)
    if price is None:
        rep.cost_usd = None
        if max_usd is not None:  # 단가를 모르면 금액 상한을 지킬 수 없다 → 부르지 않음
            rep.stopped_by = "no_price"
            return rep
    for start in range(0, len(items), batch):
        chunk = items[start : start + batch]
        if rep.calls >= max_calls:
            rep.stopped_by = "max_calls"
            break
        if (
            max_usd is not None
            and (rep.cost_usd or 0) + (_cost(price, estimate_tokens(chunk)) or 0) > max_usd
        ):
            rep.stopped_by = "max_usd"
            break
        try:
            text, real = asyncio.run(_call(llm, [Message("user", prompt(chunk))]))
        except Exception as e:  # noqa: BLE001 — 한 번 실패하면 멈춘다 (같은 오류로 돈·시간을 더 쓰지 않게)
            rep.calls += 1
            rep.stopped_by = f"error:{type(e).__name__}"
            break
        rep.calls += 1
        rep.asked += len(chunk)
        if real and real[0] is not None and real[1] is not None:
            spent = _cost(price, real)
        else:
            spent, rep.cost_is_estimate = _cost(price, estimate_tokens(chunk)), True
        if rep.cost_usd is not None and spent is not None:
            rep.cost_usd += spent
        got, bad = parse(text, len(chunk))
        rep.bad_lines += bad
        for no, ans in got.items():
            rep.answers[chunk[no - 1].series_key] = ans
            rep.answered += 1
            rep.unknown += not ans.genre
    return rep
