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
    ZoneAnytime,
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


_WHY_TEXT = {
    "event": "큰 대회 생중계",
    "watch": "많이 보신 {name}",
    "zone": "{zone} 방송",
    "chosen": "좋아한다고 정하신 {name}",
    "asked": "물어보신 {name}",
}
_FORM_RANK = {"game": 0, "highlight": 1, "program": 2}


def _tier(p: Program, agent: Agent, watch: list[tuple[str, str]]) -> tuple[int, str, list]:
    """안 골라도 채우는 순서 (사용자 12/1): 평소엔 **선호**가 기준이고 생중계라는 이유만으로 앞세우지 않는다.
    0 많이 보는 종목의 특별한 대회 생중계 → 1 많이 본 것(경기·하이라이트) → 2 그 밖의 특별한 대회 생중계 → 3 나머지.
    특별한 대회는 zone_fav.big_event (제목에 그 말 + 생방송 표시, 스포츠만)."""
    hit = zone_fav.hits(p, watch)
    if zone_fav.big_event(p):
        return (0 if hit else 2), "event", hit
    return (1, "watch", hit) if hit else (3, "zone", [])


def favorites(
    session: Session,
    i: DayInputs,
    agent: Agent,
    at: datetime,
    seen: list[ZoneInterest],
    with_options: bool = False,
    asked: str = "",
) -> ZoneFavorites | None:
    """좋아하는 것과 앞으로의 방송. **아무것도 안 골라도 채워서 준다** (_tier 순서). 정할 수 없는 ZONE 은 None.
    정한 것이 있으면 그 방송만 (basis=chosen), 정한 것의 방송이 편성에 없으면 안 고른 것처럼 채움.
    asked = 물어본 말 ('야구 언제 해?'): 그 안에 편성표에 있는 종목·팀·가수 이름이 있으면 그것만 (basis=asked).
    suggested = 화면에 내놓을 고르기 후보 몇 개 (정한 것 → 많이 본 것 → 편성에 많은 것)."""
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
    watch = [(x.kind, x.name) for x in seen if x.kind in agent.favorite][: config.ZONE_INTEREST_MAX]
    rows: list[tuple[Program, str, list]] = []  # (방송, 왜, 맞은 것)
    favs, basis = named or picked, "asked" if named else "chosen"
    form_rank = _FORM_RANK

    def order(p: Program, tier: int = 0) -> tuple:
        """고르는 순서: 단계 → 고른 것·많이 본 것과 더 많이 겹치는 방송 → 이른 시각 → 경기가 하이라이트보다 먼저.
        '야구'를 골랐는데 같은 시각의 종합 하이라이트가 야구 경기보다 앞서지 않게.
        본 기록이 없어 '나머지'로 채울 때(3단계)는 정규 경기 → 하이라이트 → 그 밖 순서가 시각보다 먼저."""
        overlap = len(zone_fav.hits(p, [*favs, *watch]))
        form = form_rank[zone_fav.form_of(p)]
        return (tier, -overlap, form if tier == 3 else 0, p.start, form, p.id)

    if favs:
        # 고르거나 물어본 것은 전부 '그 방송'이라 이른 시각부터. 같은 시각이면 경기가 하이라이트보다 먼저.
        # 종목을 예시 정보로만 아는 종합 방송(borrowed)은 제목·장르가 맞는 방송이 모자랄 때만.
        rows = [(p, basis, hit) for p in future if (hit := zone_fav.hits(p, favs))]
        rows.sort(key=lambda r: (zone_fav.borrowed(r[0]), r[0].start, *order(r[0])[1:]))
    if not rows and not named:  # 안 골랐거나, 고른 것의 방송이 없음 → 채워서 줌
        favs = watch
        ranked = sorted(((*_tier(p, agent, watch), p) for p in future), key=lambda r: order(r[3], r[0]))
        rows = [(p, why, hit) for _, why, hit, p in ranked]
        basis = rows[0][1] if rows else "none"
        # 잘 안 보는 종목의 특별한 대회도 한 편은 끼워 넣음 (많이 본 것에 밀려 잘리지 않게, 맨 앞은 아님)
        top, n = rows[: config.ZONE_FAVORITE_UPCOMING], config.ZONE_FAVORITE_UPCOMING
        extra = next((r for r in rows[n:] if r[1] == "event"), None)
        if extra and not any(r[1] == "event" for r in top):
            rows = [*top[:-1], extra]
    # 목록 첫 줄 = 먼저 권하는 방송(lead) = 문구가 말하는 방송. 나머지는 시각 순.
    rows = rows[: config.ZONE_FAVORITE_UPCOMING]
    lead = rows[0][0].id if rows else None
    rows.sort(key=lambda r: (r[0].id != lead, r[0].start, form_rank[zone_fav.form_of(r[0])], r[0].id))
    anytime = _anytime(i, agent, favs, basis, config.ZONE_FAVORITE_UPCOMING - len(rows))
    numbers = {c.id: c.number for c in session.scalars(select(Channel))}
    in_plan = {e.program_id for e in zone_fill(i, agent.topic, at, Lookahead(session, i))[0].entries}
    upcoming = [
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
            sample=zone_fav.is_demo(p) or any(src == "sample" for _, _, src in hit),
            lead=p.id == lead,
            why=why,
            why_text=_WHY_TEXT[why].format(name=hit[0][1] if hit else "", zone=agent.zone_name),
            when=_when(at, p.start),
            in_zone_schedule=p.id in in_plan,
        )
        for p, why, hit in rows
    ]
    count: dict[tuple[str, str], list] = {}
    for p in future:
        for k, n, src in dict.fromkeys(zone_fav.marks(p)):
            if k not in agent.favorite or (k == "genre" and n not in agent.topic.genres):
                continue
            row = count.setdefault((k, zone_fav.norm(n)), [n, 0, src])
            row[1] += 1
            row[2] = "data" if "data" in (row[2], src) else "sample"
    want = {(k, zone_fav.norm(n)) for k, n in picked}
    minutes = {(x.kind, zone_fav.norm(x.name)): x.minutes for x in seen}
    every = [
        ZoneFavoriteOption(
            kind=key[0], name=n, programs=c, source=src, chosen=key in want, watched_min=minutes.get(key, 0)
        )
        for key, (n, c, src) in count.items()
    ]
    options = sorted(every, key=lambda o: (agent.favorite.index(o.kind), -o.programs, o.name))
    top = sorted(every, key=lambda o: (not o.chosen, -o.watched_min, -o.programs, o.name))
    return ZoneFavorites(
        senior_id=i.senior.id,
        ref=agent.ref,
        kinds=list(agent.favorite),
        max=config.ZONE_FAVORITE_MAX,
        items=[ZoneFavorite(kind=k, name=n) for k, n in picked],
        basis=basis,
        upcoming=upcoming,
        anytime=anytime,
        suggested=top[: config.ZONE_FAVORITE_SUGGEST],
        options=options[: config.ZONE_FAVORITE_OPTIONS] if with_options else [],
        text=_fav_text(agent, basis, favs, upcoming)
        + (f" LG 채널에서 바로 볼 수 있는 것도 {len(anytime)}편 있어요." if anytime else ""),
    )


def _anytime(i: DayInputs, agent: Agent, favs: list, basis: str, room: int) -> list[ZoneAnytime]:
    """앞으로의 방송이 모자란 만큼 LG 채널·VOD 의 그 ZONE 콘텐츠로 채움 (사용자 12/1: 경기·하이라이트 내지 LG 채널).
    고르거나 물어본 경우는 그것에 맞는 것만, 안 고른 경우는 많이 본 것에 맞는 것 먼저. 없으면 빈 목록 (지어내지 않음)."""
    if room <= 0:
        return []
    only = basis in ("chosen", "asked")
    found = []
    for c in sorted(i.lg_contents, key=lambda c: c.id):
        if not agent.topic.matches(c) or i.rules.blocks(c.id, genres_of(c)):
            continue
        hit = zone_fav.hits(c, favs)
        if hit or not only:
            found.append((not hit, c, hit))
    found.sort(key=lambda r: (r[0], r[1].id))
    return [
        ZoneAnytime(
            content_id=c.id,
            title=c.title,
            source=c.source,
            duration_min=c.duration_min,
            matched=[
                ZoneTag(kind=k, name=n, source=src, basis="편성표" if src == "data" else "시연용 샘플")
                for k, n, src in dict.fromkeys(hit)
            ],
            why=(basis if only else "watch") if hit else "zone",
            why_text=_WHY_TEXT[(basis if only else "watch") if hit else "zone"].format(
                name=hit[0][1] if hit else "", zone=agent.zone_name
            ),
        )
        for _, c, hit in found[:room]
    ]


def _fav_text(agent: Agent, basis: str, favs: list[tuple[str, str]], upcoming: list[ZoneUpcoming]) -> str:
    names = ", ".join(n for _, n in favs[:3])
    what = "경기·방송" if "team" in agent.favorite else "방송"
    if not upcoming:
        if basis in ("asked", "chosen"):
            return f"{names} {what}은 앞으로 며칠 편성에 없어요."
        return f"{agent.zone_label} 방송은 앞으로 며칠 편성에 없어요."
    x = upcoming[0]  # 목록 첫 줄 (favorites 가 lead 를 맨 앞에 둠)
    first = f"{x.when} {zone_special.spot(x.channel_id, x.channel_number, x.title)}"
    # 첫 줄이 가장 이른 방송이 아니면 '부터'라고 하지 않음
    first += " 등" if any(u.start < x.start for u in upcoming) else "부터"
    if basis == "event":
        return f"큰 대회 생중계가 있어요. {first} {len(upcoming)}편 골라 뒀어요."
    if basis == "zone":
        return f"{agent.zone_label} 방송을 골라 뒀어요. {first} {len(upcoming)}편 있어요."
    lead = "많이 보신 " if basis == "watch" else ""
    return f"{lead}{names} {what}은 {first} {len(upcoming)}편 있어요."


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
        return AssistantAnswer(
            question=text.strip(),
            text=f"방송에 나온 레시피는 아니고, 일반적인 {dish} 요리법이에요. 재료는 {', '.join(ing)}. 만드는 법은 {order}",
            known=True,
            via="general",
            sources=[RECIPE_SOURCE],
            sample=source == "sample",
            sample_note="요리 이름은 시연용 예시 정보예요." if source == "sample" else None,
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
