"""ZONE 목록 (D84) — 구조도의 '요리 · 여행 · 음악 · 스포츠 ZONE 에이전트' (같은 구조로 확장).

ZONE 하나 = config.CATEGORY_ZONES 한 줄 (기본 ZONE) 또는 zones 표 한 줄 (어르신이 만든 ZONE).
줄 하나만 더하면 그 ZONE 의 편성표 생성(zone_schedule)과 콘텐츠 생성(zone_content) 에이전트가 같은 구조로 붙는다 — 코드 추가 없음.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models.db import LgContent, Program, ZoneSetting
from ...models.db import Zone as ZoneRow
from .. import config
from ..service import DayInputs
from ..zone import ZoneTopic
from ..zone_shelf import Lookahead, zone_fill


@dataclass(frozen=True)
class Agent:
    ref: str  # cat:music | zone:3
    zone_name: str
    topic: ZoneTopic
    deep: tuple[str, ...]  # 이 ZONE 에서 '더 깊게' 묻는 말
    deep_name: str  # 그 말로 찾는 것 (아직 데이터 없음)
    special: str = ""  # 방송에 붙이는 관심 정보 종류 (D85): place | dish | artist | sport | "" (없음)
    ask: tuple[str, ...] = ()  # 그 정보를 묻는 말

    @property
    def name(self) -> str:
        """구조도의 'OO ZONE 에이전트' (화면·steps 에 보임)."""
        return f"{self.zone_label} 에이전트"

    @property
    def schedule_name(self) -> str:
        return f"{self.zone_label} 편성표 생성 에이전트"

    @property
    def content_name(self) -> str:
        return f"{self.zone_label} 콘텐츠 생성 에이전트"

    @property
    def zone_label(self) -> str:
        return self.zone_name if self.zone_name.upper().endswith("ZONE") else f"{self.zone_name} ZONE"


def _category(c: dict) -> Agent:
    d = config.ZONE_AGENT_DEFAULT  # deep 을 안 적은 ZONE 은 기본 말로
    topic = ZoneTopic(name=c["name"], genres=tuple(c["genres"]), keywords=tuple(c["keywords"]))
    return Agent(
        f"cat:{c['key']}",
        c["name"],
        topic,
        tuple(c.get("deep", d["deep"])),
        c.get("deep_name", d["deep_name"]),
        c.get("special", ""),
        tuple(c.get("ask", ())),
    )


def shown_categories() -> list[dict]:
    """목록·이동에 보이는 기본 ZONE (시연 설정 config.ZONE_DEMO_ONLY 적용). 숨긴 ZONE 도 ref 로는 열림."""
    only = config.ZONE_DEMO_ONLY
    return [c for c in config.CATEGORY_ZONES if only is None or c["key"] in only]


def category_agents() -> list[Agent]:
    return [_category(c) for c in shown_categories()]


def resolve(session: Session, senior_id: str, ref: str) -> Agent | None:
    """ref → ZONE 에이전트. 없는 ZONE·남의 ZONE·지운 ZONE 은 None."""
    kind, _, value = ref.partition(":")
    if kind == "cat":
        return next((_category(c) for c in config.CATEGORY_ZONES if c["key"] == value), None)
    if kind == "zone" and value.isdigit():
        z = session.get(ZoneRow, int(value))
        if z is None or z.senior_id != senior_id or not z.active:
            return None
        topic = ZoneTopic(z.name, tuple(z.genres), tuple(z.series), tuple(z.cast), tuple(z.keywords))
        d = config.ZONE_AGENT_DEFAULT
        return Agent(ref, z.name, topic, tuple(d["deep"]), d["deep_name"])
    return None


def zone_of(item: Program | LgContent) -> str | None:
    """방송에 맞는 기본 ZONE (config 순 첫 번째). 총괄에게 '찜해 줘' 해도 맞는 ZONE 에 담으려고."""
    return next((a.ref for a in category_agents() if a.topic.matches(item)), None)


def my_agents(session: Session, senior_id: str) -> list[Agent]:
    """그분의 ZONE 전부 (기본 → 만든 순). 숨긴 ZONE 은 뺌."""
    hidden = {
        s.ref
        for s in session.scalars(select(ZoneSetting).where(ZoneSetting.senior_id == senior_id))
        if s.hidden
    }
    rows = session.scalars(
        select(ZoneRow).where(ZoneRow.senior_id == senior_id, ZoneRow.active).order_by(ZoneRow.id)
    )
    custom = [resolve(session, senior_id, f"zone:{z.id}") for z in rows]
    return [a for a in [*category_agents(), *custom] if a and a.ref not in hidden]


def ordered(session: Session, i: DayInputs, at: datetime) -> list[Agent]:
    """ZONE 이동 순서 = 나의 ZONE 목록(GET zones/my)과 같은 순서: 직접 정한 순서 → 즐겨찾기 → 평균 취향 점수 → 빈 것 맨 뒤."""
    settings = {
        s.ref: s for s in session.scalars(select(ZoneSetting).where(ZoneSetting.senior_id == i.senior.id))
    }
    favorite = {
        f"zone:{z.id}"
        for z in session.scalars(select(ZoneRow).where(ZoneRow.senior_id == i.senior.id, ZoneRow.active))
        if z.favorite
    }
    ahead = Lookahead(session, i)
    rows = []
    for base, a in enumerate(my_agents(session, i.senior.id)):
        fill = zone_fill(i, a.topic, at, ahead)[1]
        pos = settings[a.ref].position if a.ref in settings else None
        rows.append(
            ((pos is None, pos or 0, a.ref not in favorite, fill.item_count == 0, -fill.taste, base), a)
        )
    return [a for _, a in sorted(rows, key=lambda r: r[0])]
