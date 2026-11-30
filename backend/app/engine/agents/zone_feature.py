"""ZONE 마다 한 장뿐인 AI 콘텐츠 카드 (D86, 사용자 11/30 확정). 같은 틀에 ZONE 마다 종류만 다르다 (config 의 card).

| ZONE        | card       | 하는 일                                                        | LLM |
| 여행        | map        | 찜한 여행지를 지도에 찍을 수 있는 목록 (북마크). 지도는 화면이 그림 | X   |
| 스포츠 중계 | games      | 좋아하는 종목·팀을 정하면 그 ZONE 편성에 먼저 넣고 다음 경기 일정   | X   |
| 요리        | recipe     | 요리 이름으로 '일반 요리법' — 방송에 나온 레시피가 아님을 항상 표시  | O   |
| 음악        | collection | 좋아하는 가수·장르 방송 모아 보기                                | X   |

지키는 것: 방송에 나온 것처럼 말하지 않는다. 경기 결과는 다루지 않는다. 건강·식단 조언은 하지 않는다.
LLM 은 요리법 한 곳뿐이고 실행 그래프의 '답:LLM' 노드로만 간다 (usage 기록·시간 제한·실패 시 정직한 답 그대로).
"""

import asyncio
import json
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...contracts.rest import (
    AssistantAnswer,
    MapBounds,
    Recipe,
    SavedItem,
    SavedPlace,
    SavedPlacesResponse,
    ZoneCard,
    ZoneFavorite,
    ZoneFavoriteOption,
    ZoneFavorites,
    ZoneInterest,
    ZoneTag,
    ZoneUpcoming,
)
from ...models.db import Channel, Program
from .. import assistant, config, zone_fav
from ..genres import genres_of
from ..memo import eun
from ..service import DayInputs
from ..zone_shelf import Lookahead, zone_fill
from . import zone_special
from .registry import Agent, category_agents

# ── 여행: 찜한 여행지 지도 ──


def places(senior_id: str, saved: list[SavedItem]) -> SavedPlacesResponse:
    """찜 목록을 여행지별로 묶음 (최근에 찜한 곳 먼저). 좌표는 찜할 때 적어 둔 지역 대표 지점."""
    by_name: dict[str, SavedPlace] = {}
    place_zones = {a.ref for a in category_agents() if a.special == "place"}
    nowhere = []
    for item in saved:  # saved 는 최근 것 먼저
        tags = [t for t in item.tags if t.kind == "place"]
        if not tags and item.what == "program" and item.zone in place_zones:
            nowhere.append(item)
        for t in tags:
            row = by_name.setdefault(
                t.name, SavedPlace(name=t.name, lat=t.lat, lng=t.lng, source=t.source, count=0, saved=[])
            )
            row.count += 1
            row.saved.append(item)
            if t.source == "data":  # 한 편이라도 편성표에서 읽었으면 예시가 아님
                row.source = "data"
    rows = list(by_name.values())
    dots = [r for r in rows if r.lat is not None and r.lng is not None]
    bounds = (
        MapBounds(
            south=min(r.lat for r in dots),
            west=min(r.lng for r in dots),
            north=max(r.lat for r in dots),
            east=max(r.lng for r in dots),
        )
        if dots
        else None
    )
    return SavedPlacesResponse(senior_id=senior_id, places=rows, bounds=bounds, without_place=nowhere)


# ── 스포츠·음악: 좋아하는 것과 다음 방송 ──


def _when(at: datetime, start: datetime) -> str:
    days = (start.date() - at.date()).days
    day = {0: "오늘", 1: "내일", 2: "모레"}.get(days, f"{start.month}월 {start.day}일")
    return f"{day} {start:%H:%M}"


def _future(session: Session, i: DayInputs, agent: Agent, at: datetime) -> list[Program]:
    """지금부터 며칠 치 그 ZONE 방송 (리모컨 번호 있는 채널, 안 볼래로 뺀 것 제외)."""
    rows = session.scalars(
        select(Program)
        .where(Program.end > at, Program.start < at + timedelta(days=config.ZONE_LOOKAHEAD_DAYS))
        .order_by(Program.start, Program.channel_id, Program.id)
    )
    return [
        p
        for p in rows
        if agent.topic.matches(p)
        and p.channel_id in i.numbered_channels
        and not i.rules.blocks(p.series_key, genres_of(p))
    ]


def chosen(i: DayInputs, agent: Agent) -> list[tuple[str, str]]:
    return [(k, n) for k, n in i.favorites if k in agent.favorite]


def favorites(
    session: Session,
    i: DayInputs,
    agent: Agent,
    at: datetime,
    seen: list[ZoneInterest],
    with_options: bool = False,
    asked: str = "",
) -> ZoneFavorites | None:
    """정한 것이 없으면 많이 본 것(seen)으로 대신 고르고 basis=watch 로 알림. 정할 수 없는 ZONE 은 None.
    asked = 물어본 말 ('야구 언제 해?'): 그 안에 편성표에 있는 종목·팀·가수 이름이 있으면 그것만 (basis=asked)."""
    if not agent.favorite:
        return None
    picked = chosen(i, agent)
    future = _future(session, i, agent, at)
    said = "".join(asked.split()).lower()
    named = list(
        dict.fromkeys(
            (k, n)
            for p in future
            for k, n, _ in zone_fav.marks(p)
            if k in agent.favorite and said and zone_fav.norm(n) in said
        )
    )
    favs = (
        named
        or picked
        or [(x.kind, x.name) for x in seen if x.kind in agent.favorite][: config.ZONE_INTEREST_MAX]
    )
    basis = "asked" if named else ("chosen" if picked else ("watch" if favs else "none"))
    numbers = {c.id: c.number for c in session.scalars(select(Channel))}
    in_plan = {e.program_id for e in zone_fill(i, agent.topic, at, Lookahead(session, i))[0].entries}
    upcoming: list[ZoneUpcoming] = []
    for p in future:
        hit = zone_fav.hits(p, favs)
        if not hit or len(upcoming) >= config.ZONE_FAVORITE_UPCOMING:
            continue
        upcoming.append(
            ZoneUpcoming(
                program_id=p.id,
                title=p.title,
                start=p.start,
                end=p.end,
                channel_id=p.channel_id,
                channel_number=numbers.get(p.channel_id),
                form=zone_fav.form_of(p),
                live=bool(p.is_live),
                matched=[
                    ZoneTag(kind=k, name=n, source=src, basis="편성표" if src == "data" else "시연용 샘플")
                    for k, n, src in dict.fromkeys(hit)
                ],
                when=_when(at, p.start),
                in_zone_schedule=p.id in in_plan,
            )
        )
    options: list[ZoneFavoriteOption] = []
    if with_options:
        count: dict[tuple[str, str], list] = {}
        for p in future:
            for k, n, src in dict.fromkeys(zone_fav.marks(p)):
                if k not in agent.favorite or (k == "genre" and n not in agent.topic.genres):
                    continue
                row = count.setdefault((k, zone_fav.norm(n)), [n, 0, src])
                row[1] += 1
                row[2] = "data" if "data" in (row[2], src) else "sample"
        want = {(k, zone_fav.norm(n)) for k, n in picked}
        ranked = sorted(count.items(), key=lambda kv: (agent.favorite.index(kv[0][0]), -kv[1][1], kv[1][0]))
        options = [
            ZoneFavoriteOption(kind=key[0], name=n, programs=c, source=src, chosen=key in want)
            for key, (n, c, src) in ranked[: config.ZONE_FAVORITE_OPTIONS]
        ]
    return ZoneFavorites(
        senior_id=i.senior.id,
        ref=agent.ref,
        kinds=list(agent.favorite),
        max=config.ZONE_FAVORITE_MAX,
        items=[ZoneFavorite(kind=k, name=n) for k, n in picked],
        basis=basis,
        upcoming=upcoming,
        options=options,
        text=_fav_text(agent, basis, favs, upcoming),
    )


def _fav_text(agent: Agent, basis: str, favs: list[tuple[str, str]], upcoming: list[ZoneUpcoming]) -> str:
    names = ", ".join(n for _, n in favs[:3])
    what = "경기·방송" if "team" in agent.favorite else "방송"
    if basis == "none":
        kinds = "·".join(zone_special.KIND_NAME[k] for k in agent.favorite)
        return f"좋아하는 {kinds}을 정해 두시면 그 {what}을 모아 드려요."
    if not upcoming:
        return f"{names} {what}은 앞으로 며칠 편성에 없어요."
    x = upcoming[0]
    where = f"{x.channel_number}번 {x.channel_id}" if x.channel_number else x.channel_id
    lead = "많이 보신 " if basis == "watch" else ""
    return f"{lead}{names} {what}은 {x.when} {where} {x.title}부터 {len(upcoming)}편 있어요."


def set_favorites(
    session: Session, i: DayInputs, agent: Agent, items: list[ZoneFavorite]
) -> list[tuple[str, str]]:
    """이 ZONE 종류의 것만 갈아 끼움 (다른 ZONE 에서 정한 것은 그대로). 같은 이름은 한 번."""
    mine: dict[tuple[str, str], tuple[str, str]] = {}
    for x in items:
        mine.setdefault((x.kind, zone_fav.norm(x.name)), (x.kind, x.name.strip()))
    others = [(k, n) for k, n in i.favorites if k not in agent.favorite]
    i.favorites = others + list(mine.values())
    zone_fav.save(session, i.senior.id, i.favorites)
    return i.favorites


# ── 요리: 일반 요리법 (LLM, 방송 내용 아님) ──

RECIPE_NOTICE = "방송에 나온 레시피가 아니라 일반 요리법이에요."
RECIPE_SOURCE = "일반 요리법 (AI 작성, 방송 내용 아님)"
NO_HEALTH = (
    "건강이나 식단에 맞는지는 제가 답해 드리지 않아요. 요리 이름을 말씀하시면 일반 요리법만 알려 드려요."
)
_HEALTH = ("당뇨", "혈압", "혈당", "콜레스테롤", "다이어트", "살 빠", "살빠", "살 찌", "살찌", "칼로리")
_HEALTH += ("건강", "몸에 좋", "몸에 나쁘", "먹어도 돼", "먹어도 되", "저염", "환자", "병에", "효능")
RECIPE_SYSTEM = (
    "너는 TV 요리 ZONE 의 도우미다. 사용자가 말한 요리의 '일반적인 가정식 요리법'을 알려 준다.\n"
    "- 이것은 방송에 나온 레시피가 아니다. 방송·프로그램·출연자를 언급하지 않는다.\n"
    "- 건강·질병·식단·영양·효능에 대한 조언이나 평가는 쓰지 않는다. 재료와 만드는 순서만 쓴다.\n"
    "- 음식 이름이 아니거나 잘 모르는 요리면 known=false.\n"
    '- 답은 JSON 하나로만: {"known": true|false, "ingredients": ["재료와 분량", ...], '
    '"steps": ["한 문장, 존댓말", ...]}. 재료 최대 8개, 순서 최대 5개. 다른 글자 금지.'
)
_DISH_CUT = re.compile(
    r"(레시피|재료|만드는\s*법|만드는\s*방법|어떻게\s*만들\S*|양념|조리법|조리|요리법|끓이는\s*법|"
    r"알려\s*줘\S*|알려\s*주\S*|가르쳐\S*|말해\s*줘\S*|좀|뭐야|뭐예요|뭐가\s*들어가\S*|이거|그거|저거|이\s*요리|오늘|방송)"
)


def dish_said(text: str) -> str:
    """'된장찌개 레시피 알려 줘' → '된장찌개'. 요리 이름을 말하지 않았으면 빈 말."""
    q = _DISH_CUT.sub(" ", text)
    q = re.sub(r"[?!.,~]", " ", q)
    words = [re.sub(r"(은|는|이|가|을|를|의|도)$", "", w) if len(w) > 2 else w for w in q.split()]
    words = [w for w in words if len(w) >= 2]
    return " ".join(words)[:20]


def recipe(
    session: Session, senior_id: str, agent: Agent, text: str, watching: Program | None
) -> assistant.Found:
    """요리 이름 = 말한 것 먼저 → 지금 보는 방송의 요리 이름(편성표·시연 샘플). LLM 이 없거나 실패하면 처음의 정직한 답 그대로."""

    def plain(reply: str) -> AssistantAnswer:
        return AssistantAnswer(question=text.strip(), text=reply, known=False, via="none")

    if any(w in text for w in _HEALTH):
        return assistant.Found(plain(NO_HEALTH))
    dish, source = dish_said(text), "said"
    if not dish and watching is not None and agent.topic.matches(watching):
        tag = zone_special.main_tag(watching, agent)
        if tag is not None:
            dish, source = tag.name, tag.source
    if not dish:
        return assistant.Found(
            plain(
                f"{eun(agent.deep_name)} 방송 정보에 없어요. 요리 이름을 말씀해 주시면 일반 요리법을 알려 드려요. "
                "예: '된장찌개 만드는 법 알려 줘'"
            )
        )
    fallback = plain(f"{eun(agent.deep_name)} 방송 정보에 없어요. 지금은 일반 요리법도 알려 드릴 수 없어요.")
    on = assistant.settings_of(session, senior_id).enabled

    def ask(llm: Any, timeout_s: float) -> AssistantAnswer:
        from ...llm.base import Message

        async def call() -> str:
            return await asyncio.wait_for(
                llm.reply(RECIPE_SYSTEM, [Message("user", f"요리 이름: {dish}")]), timeout_s
            )

        try:
            raw = asyncio.run(call())
            data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
            n, width = config.RECIPE_MAX_ITEMS, config.RECIPE_MAX_LINE
            ing = [str(x).strip() for x in data.get("ingredients") or []][:n]
            steps = [str(x).strip() for x in data.get("steps") or []][:n]
            words = " ".join(ing + steps)
            ok = (
                data.get("known") is True
                and ing
                and steps
                and all(0 < len(x) <= width for x in ing + steps)
                and not any(w in words for w in _HEALTH)  # 건강 얘기가 섞여 나오면 버림
            )
        except Exception:  # noqa: BLE001 — 어떤 실패든 정직한 답으로
            return fallback
        if not ok:
            return fallback
        order = " ".join(f"{k}. {s}" for k, s in enumerate(steps, 1))
        tail = " (요리 이름은 시연용 샘플 정보예요.)" if source == "sample" else ""
        return AssistantAnswer(
            question=text.strip(),
            text=f"방송에 나온 레시피는 아니고, 일반적인 {dish} 요리법이에요.{tail} 재료는 {', '.join(ing)}. 만드는 법은 {order}",
            known=True,
            via="general",
            sources=[RECIPE_SOURCE],
            sample=source == "sample",
            recipe=Recipe(dish=dish, dish_source=source, ingredients=ing, steps=steps, notice=RECIPE_NOTICE),
        )

    return assistant.Found(fallback, needs_llm=on, custom=ask)


# ── 카드 한 장 ──


def card(agent: Agent, senior_id: str, saved: list[SavedItem], favs: ZoneFavorites | None) -> ZoneCard | None:
    kind, title = agent.card
    base = f"/api/schedules/{senior_id}"
    if kind == "map":
        n = len(places(senior_id, saved).places)
        text = (
            f"찜한 여행지 {n}곳을 지도에서 볼 수 있어요."
            if n
            else "방송을 보다가 '여기 찜해 줘' 하시면 지도에 표시돼요."
        )
        return ZoneCard(
            kind=kind, title=title, text=text, path=f"{base}/saved/places", say="여기 찜해 줘", uses_llm=False
        )
    if kind in ("games", "collection") and favs is not None:
        path = f"{base}/zones/my/{agent.ref}/favorites"
        return ZoneCard(kind=kind, title=title, text=favs.text, path=path, uses_llm=False)
    if kind == "recipe":
        text = f"요리 이름을 말씀하시면 일반 요리법을 알려 드려요. {RECIPE_NOTICE}"
        return ZoneCard(kind=kind, title=title, text=text, say="된장찌개 만드는 법 알려 줘", uses_llm=True)
    return None
