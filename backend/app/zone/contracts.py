"""ZONE API 모양. 칸 모양은 팀 하루표 칸(ScheduleItem)을 그대로 이어받아 화면이 같은 부품을 쓰게 함.

팀 contracts/rest.py 는 고치지 않으려고 여기 둔다 (openapi 에는 그대로 실림 → pnpm gen 으로 화면 타입 생성).
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from ..contracts.rest import ScheduleItem


class ZoneItem(ScheduleItem):
    themes: list[str] = Field(
        default_factory=list, description="이 방송이 드는 테마 키 (food·trot·travel·culture·memory)"
    )


class ZoneCard(BaseModel):
    ref: str = Field(description="theme:food (기본 테마) | zone:3 (조합 ZONE)")
    name: str
    sub: str = Field(description="타일 아래 줄")
    kind: Literal["theme", "mix"]
    parts: list[str] = Field(description="테마 키. 기본 테마는 1개, 조합 ZONE 은 2~3개")
    count: int = Field(description="오늘(또는 at 뒤) 편성 칸 수")
    now: ZoneItem | None = Field(default=None, description="at 에 방송 중인 칸")
    next: ZoneItem | None = Field(default=None, description="at 뒤 첫 칸")


class ZoneMixSuggestion(BaseModel):
    key: str = Field(description="조합 열쇠, 예: food+memory+travel")
    name: str = Field(description="예: 백반여행 ZONE (그분이 본 '이어 주는 방송' 이름에서)")
    parts: list[str]
    part_names: list[str]
    anchor: str | None = Field(default=None, description="이름을 따온 방송")
    anchor_from: Literal["watched", "today", "none"]
    why: str = Field(description="어르신께 보일 한 줄")
    count: int
    bridge: int = Field(description="두 테마 이상에 걸친 방송 수")
    preview: list[ZoneItem]


class ZoneListResponse(BaseModel):
    senior_id: str
    date: str
    zones: list[ZoneCard]
    mix_suggestion: ZoneMixSuggestion | None = None


class ZoneChange(BaseModel):
    direction: Literal["deeper", "wider"]
    facet: str
    say: str
    why: str = Field(description="바뀐 이유 한 줄 (08 화면)")
    added: list[str] = Field(description="새로 들어온 방송 제목")
    removed: list[str] = Field(description="빠진 방송 제목")


class ZoneScheduleResponse(BaseModel):
    senior_id: str
    date: str
    ref: str
    name: str
    items: list[ZoneItem]
    empty_reason: str | None = Field(default=None, description="칸이 없을 때 어르신께 보일 이유")
    change: ZoneChange | None = Field(default=None, description="취향 더하기·넓히기 직후에만")


class ZoneTasteOption(BaseModel):
    direction: Literal["deeper", "wider"]
    facet: str
    say: str = Field(description="예: 우리나라 여행")
    examples: list[str] = Field(description="오늘 그 주제 방송 제목 몇 개")


class ZoneTasteResponse(BaseModel):
    ref: str
    options: list[ZoneTasteOption] = Field(description="비면 오늘은 고를 게 없음 (카드 안 띄움)")


class ZoneTasteRequest(BaseModel):
    direction: Literal["deeper", "wider", "keep"]
    date: str | None = Field(default=None, description="YYYY-MM-DD (없으면 시연일)")
    at: datetime | None = None


class ZoneMixRequest(BaseModel):
    key: str
    name: str | None = Field(default=None, description="비우면 오늘 제안 이름")
    date: str | None = None


class ZoneRejectRequest(BaseModel):
    key: str
    date: str | None = None
