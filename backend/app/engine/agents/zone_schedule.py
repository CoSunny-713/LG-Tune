"""ZONE 편성표 생성 에이전트 (D84) — 구조도의 각 ZONE 아래 첫 칸. 그 ZONE 의 오늘 편성표를 짜고 상태를 알려 준다.

본체는 이미 있는 ZONE 편성 엔진 (zone.build_zone_plan, zone_shelf.zone_fill — D58·D67·D82). 여기는 그 결과를
'이 ZONE 의 편성표 생성 에이전트' 한 칸으로 묶어 줄 뿐이다. 계산이라 LLM 을 안 쓰고, 하루표와 같은 규칙(안 볼래·채널 번호·취침·식사)을 지킨다.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from ...contracts.rest import ScheduleResponse, ZoneScheduleAgent
from ..service import DayInputs, to_items
from ..zone_shelf import Lookahead, zone_fill
from .registry import Agent


def status(i: DayInputs, agent: Agent, at: datetime, ahead: Lookahead) -> ZoneScheduleAgent:
    plan, fill = zone_fill(i, agent.topic, at, ahead)
    first = min(plan.entries, key=lambda e: e.start, default=None)
    return ZoneScheduleAgent(
        name=agent.schedule_name,
        status=fill.status,
        item_count=fill.item_count,
        minutes=fill.minutes,
        reason=fill.reason,
        next_date=fill.next_date.isoformat() if fill.next_date else None,
        first_start=first.start if first else None,
        schedule_path=f"/api/schedules/{i.senior.id}/zones/my/{agent.ref}/schedule",
    )


def schedule(session: Session, i: DayInputs, agent: Agent, at: datetime) -> ScheduleResponse:
    """그 ZONE 의 편성표를 지금 규칙으로 다시 짬 (ZONE 화면에서 '다른 거'·'안 볼래'로 규칙이 바뀐 뒤)."""
    plan, fill = zone_fill(i, agent.topic, at, Lookahead(session, i))
    return ScheduleResponse(
        senior_id=i.senior.id, date=i.day.isoformat(), items=to_items(session, plan), empty_reason=fill.reason
    )
