"""추천 편성표 에이전트 (D84) — 구조도의 '사용자 맞춤형으로 하나의 종합 추천 편성표를 생성'.

본체는 하루표 엔진 그대로 (service.schedule_for_day · planner, GET /api/schedules/{senior_id}). 여기는 구조도의 한 칸으로 묶어 줄 뿐.
계산이라 LLM 을 안 쓴다. 써 볼수록(시청·평가·'다른 거') 다음 하루표가 다시 맞춰진다.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from ...contracts.rest import RecommendAgent
from ..service import now_next

NAME = "추천 편성표 에이전트"


def status(session: Session, senior_id: str, at: datetime) -> RecommendAgent:
    nn = now_next(session, senior_id, at)
    return RecommendAgent(
        now_title=nn.now.title if nn.now else None,
        next_title=nn.next.title if nn.next else None,
        schedule_path=f"/api/schedules/{senior_id}",
    )
