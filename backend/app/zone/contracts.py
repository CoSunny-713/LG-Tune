"""ZONE API 모양. 칸 모양은 팀 하루표 칸(ScheduleItem)을 그대로 이어받아 화면이 같은 부품을 쓰게 함.

팀 contracts/rest.py 는 고치지 않으려고 여기 둔다 (openapi 에는 그대로 실림 → pnpm gen 으로 화면 타입 생성).
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from ..contracts.rest import ScheduleItem
from .demo_video import DemoVideo


class ZoneItem(ScheduleItem):
    themes: list[str] = Field(
        default_factory=list,
        description="이 방송이 드는 테마 키 (food·travel·memory·culture·news·drama·variety·sports·exercise)",
    )
    changed: bool = Field(
        default=False,
        description="오늘 취향 더하기·넓히기로 새로 들어온 칸 (오프닝 편성표에서 색 + '바뀜' 글자로 구분)",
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
    intro: str = Field(default="", description="소개 한 줄 (copy.json)")
    shown: Literal["featured", "liked", "pinned", "hidden"] = Field(
        default="featured",
        description="앞에 나온 까닭: featured 기본 4개 · liked 요즘 즐겨 봄 · pinned 직접 고름(또는 조합 ZONE) · hidden 숨김(더 보기 목록)",
    )
    main: str = Field(default="", description="주 주제 (테마 ZONE 은 그 테마, 조합 ZONE 은 비중 1위)")
    features: list[str] = Field(default_factory=list, description="이 ZONE 기능 (copy.json features)")


class ZoneMixSuggestion(BaseModel):
    key: str = Field(description="조합 열쇠, 예: food+memory+travel")
    name: str = Field(description="감성 이름, 예: 주말에 옛 동네로 떠나는 날 (copy.json)")
    intro: str = Field(description="ZONE 만들기 화면 소개 한 줄 (copy.json)")
    main: str = Field(default="", description="주 주제 = 조합 안 최근 14일 무게 1위 (12/9 비중 규칙)")
    copy_key: str = Field(
        default="", description="이름표 열쇠 '주>부+부', 예: travel>food+memory (copy.json ordered)"
    )
    shares: dict[str, int] = Field(default_factory=dict, description="재료마다 비중 % (합 100)")
    features: list[str] = Field(
        default_factory=list,
        description="이 ZONE 에서 쓸 기능 (주 주제 2개 + 부 주제마다 1개, copy.json features)",
    )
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
    zones: list[ZoneCard] = Field(description="앞에 띄울 ZONE (조합 ZONE → 요즘 많이 본 순)")
    more: list[ZoneCard] = Field(
        default_factory=list,
        description="숨겨 둔 ZONE ('ZONE 더 보기' 메뉴). 말로 부르거나 POST …/{ref}/show 로 앞에 꺼냄",
    )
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


class ZoneOtherResponse(BaseModel):
    """'이거 말고 딴 거': 편성은 그대로 두고 지금 칸만 바꿀 방송. 아무것도 저장하지 않음 (싫어함으로 배우지 않음)."""

    status: Literal["switch", "lg", "next", "none"] = Field(
        description="switch 같은 시각 그 ZONE 의 다른 실시간 방송 · lg 실시간 후보가 없어 LG채널·VOD · "
        "next 보던 방송이 곧 끝나 다음 ZONE 칸을 기다림 · none 바꿀 방송 없음(보던 방송 유지)"
    )
    item: ZoneItem | None = Field(
        default=None, description="바꿀 방송 (next 면 곧 시작할 다음 칸, none 이면 없음)"
    )
    say: str = Field(description="어르신께 보이고 읽어 줄 한 줄")
    left_min: int | None = Field(
        default=None, description="보던 방송이 끝나기까지 남은 분 (program_id 를 알 때)"
    )
    video: DemoVideo | None = Field(default=None, description="시연용 대체 영상 (실제 방송 아님)")


class ZoneTasteOption(BaseModel):
    direction: Literal["deeper", "wider"]
    facet: str
    say: str = Field(description="예: 우리나라 여행")
    examples: list[str] = Field(description="오늘 그 주제 방송 제목 몇 개")


class ZoneTasteResponse(BaseModel):
    ref: str
    options: list[ZoneTasteOption] = Field(description="비면 오늘은 고를 게 없음 (카드 안 띄움)")


class ZoneTasteAsk(BaseModel):
    ask: bool = Field(description="true 면 지금 취향 더하기·넓히기 카드를 띄움")
    reason: str = Field(description="띄우거나 안 띄우는 이유 (관리자 확인용, 어르신 화면엔 안 띄움)")
    options: list[ZoneTasteOption] = Field(default_factory=list, description="ask=true 일 때 고를 것")
    countdown_sec: int = Field(description="건너뛰기 버튼이 차오르는 시간. 다 차면 direction=skip 으로 보냄")


class ZoneSettings(BaseModel):
    ask_taste: bool = Field(default=True, description="false = 설정의 '묻지 않기' (카드가 저절로 안 뜸)")


class ZoneTasteRequest(BaseModel):
    direction: Literal["deeper", "wider", "keep", "skip"] = Field(
        description="keep = '그대로 보기', skip = 무응답·건너뛰기 (편성은 그대로, 그날 묻기 횟수에만 셈)"
    )
    date: str | None = Field(default=None, description="YYYY-MM-DD (없으면 시연일)")
    at: datetime | None = None


class ZoneMixRequest(BaseModel):
    key: str = Field(description="food+memory+travel 또는 주 주제를 붙인 travel>food+memory")
    name: str | None = Field(default=None, description="비우면 오늘 제안 이름")
    date: str | None = None


class ZoneRejectRequest(BaseModel):
    key: str
    date: str | None = None
