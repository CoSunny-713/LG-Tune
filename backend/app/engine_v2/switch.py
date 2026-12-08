"""엔진 고르기 (settings.engine_version = v1 | v2). API·확인 화면·bench 가 모두 여기로 부른다."""

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from ..contracts.rest import ScheduleResponse
from ..engine.service import SeniorNotFound
from ..settings import settings

__all__ = ["SeniorNotFound", "cast_ranking", "current", "make_schedule"]


def current(version: str | None = None) -> str:
    return version or settings.engine_version


def make_schedule(
    session: Session, senior_id: str, day: date, version: str | None = None
) -> ScheduleResponse:
    if current(version) == "v2":
        from .service import make_schedule as v2

        return v2(session, senior_id, day)
    from ..engine.service import make_schedule as v1

    return v1(session, senior_id, day)


def cast_ranking(
    logs: list[Any], senior: Any, day: date, version: str | None = None, session: Session | None = None
) -> list[str]:
    """엔진이 '좋아한다'고 보는 인물 순서 (동점은 이름 순). bench 의 선호 인물 예측에 씀."""
    if current(version) == "v2":
        if session is not None:  # 출연자 그래프까지 들어간 프로필 (DB 에서 읽은 출연자 연결 사용)
            from .service import load_inputs

            weights = load_inputs(session, senior.id, day).profile.cast_scores()
        else:
            from .profile import build_profile as v2

            weights = v2(logs, senior, day).cast_scores()
    else:
        from ..engine.preference import build_profile as v1

        weights = v1(logs, senior, day).cast
    return [n for n, v in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0])) if v > 0]
