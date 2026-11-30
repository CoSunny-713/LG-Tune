"""써 볼수록 바뀌는 하루표 (발표용·관리자 보기, engine/journey.py).

GET /api/schedules/journey/demo?days=7&show=1,3,7
- 가상 어르신 한 명을 메모리 DB 에서 days 일 살게 하고 (실제 엔진이 날마다 다시 짬), show 일차의 아침 하루표와
  그 사이 바뀐 칸·이유를 돌려준다. 개발 DB 는 읽지도 쓰지도 않는다
- 같은 입력이면 같은 결과라 한 번 계산한 값은 기억해 둔다
- 칸별 이유(engine_reason)는 관리자 확인용 → 어르신·자녀 화면에 띄우지 않는다 (응답의 audience 문구)
"""

from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from ..engine.journey import DEFAULT_DAYS, DEFAULT_SHOW, MAX_DAYS, run_journey

router = APIRouter(prefix="/journey")


@lru_cache(maxsize=16)
def _cached(days: int, show: tuple[int, ...]) -> dict:
    return run_journey(days, show)


def _parse_show(raw: str | None, days: int) -> tuple[int, ...]:
    if raw is None:
        return tuple(n for n in DEFAULT_SHOW if n < days) + (days,)
    try:
        out = tuple(sorted({int(x) for x in raw.split(",") if x.strip()}))
    except ValueError:
        raise HTTPException(422, "show 는 '1,3,7' 처럼 숫자를 쉼표로 이어 주세요") from None
    if not out or out[0] < 1 or out[-1] > days:
        raise HTTPException(422, f"show 는 1~{days} 사이 날짜여야 해요")
    return out


@router.get("/demo", include_in_schema=False)
def journey_demo(
    days: Annotated[int, Query(ge=2, le=MAX_DAYS, description="며칠 살게 할지")] = DEFAULT_DAYS,
    show: Annotated[str | None, Query(description="보여 줄 날 (예: 1,3,7). 1일차는 항상 포함")] = None,
) -> dict:
    return _cached(days, _parse_show(show, days))
