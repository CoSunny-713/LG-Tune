"""Claude 가격표 — 단가는 여기 한 곳에만 둔다 (달러).

공식 요금표(PRICING_URL)를 CHECKED_ON 날짜에 확인한 값. 요금이 바뀌면 이 파일만 고치고 날짜도 갱신.
견적 화면에 이 날짜가 같이 나온다. 모르는 모델이면 금액을 못 구하므로 실행을 거부한다.
"""

from dataclasses import dataclass

PRICING_URL = "https://platform.claude.com/docs/en/about-claude/pricing"
CHECKED_ON = "2026-12-02"
SEARCH_PER_1000 = 10.0  # 웹 검색 1,000회당 달러 (검색 결과 글은 따로 입력 토큰으로 계산됨)


@dataclass(frozen=True)
class ModelPrice:
    input: float  # 100만 토큰당 달러
    output: float
    cache_read: float
    cache_write: float  # 5분 캐시 쓰기
    long_over: int | None = None  # 프롬프트가 이 토큰 수를 넘으면 아래 값 (Haiku 5.5)
    long_input: float = 0.0
    long_output: float = 0.0
    long_cache_read: float = 0.0
    long_cache_write: float = 0.0


PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(
        0.10,
        0.50,
        0.01,
        0.125,
        long_over=100_000,
        long_input=0.50,
        long_output=2.50,
        long_cache_read=0.05,
        long_cache_write=0.625,
    ),
    "claude-sonnet-5-5": ModelPrice(2.0, 10.0, 0.10, 2.50),
    "claude-opus-5-5": ModelPrice(4.0, 20.0, 0.20, 5.0),
}


class UnknownModelPrice(Exception):
    """가격표에 없는 모델 — 금액을 못 구하니 유료 호출을 하지 않는다."""


def price_of(model: str) -> ModelPrice:
    try:
        return PRICES[model]
    except KeyError:
        raise UnknownModelPrice(f"가격표(pricing.py)에 없는 모델: {model}") from None


def token_cost(
    model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0
) -> float:
    """토큰만의 금액. 검색 횟수 몫은 search_cost."""
    p = price_of(model)
    prompt_len = input_tokens + cache_read + cache_write  # Haiku 의 긴 프롬프트 기준은 캐시 포함
    if p.long_over is not None and prompt_len > p.long_over:
        i, o, cr, cw = p.long_input, p.long_output, p.long_cache_read, p.long_cache_write
    else:
        i, o, cr, cw = p.input, p.output, p.cache_read, p.cache_write
    return (input_tokens * i + output_tokens * o + cache_read * cr + cache_write * cw) / 1_000_000


def search_cost(searches: int) -> float:
    return searches * SEARCH_PER_1000 / 1000


def call_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read: int = 0,
    cache_write: int = 0,
    searches: int = 0,
) -> float:
    return token_cost(model, input_tokens, output_tokens, cache_read, cache_write) + search_cost(searches)


def price_lines(models: list[str]) -> list[str]:
    """견적 화면용 가격표 줄."""
    out = [f"가격표 (공식 요금표 {CHECKED_ON} 확인, {PRICING_URL})"]
    for m in dict.fromkeys(models):
        p = price_of(m)
        out.append(f"  {m}: 입력 ${p.input}/출력 ${p.output} (100만 토큰당)")
    out.append(f"  웹 검색: ${SEARCH_PER_1000} / 1,000회 (검색 결과 글은 입력 토큰으로 따로 계산)")
    return out
