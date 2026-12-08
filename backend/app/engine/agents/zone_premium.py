"""My Point 고급 AI 기능 (D99, 12/8 사용자, 팀 명세 화면 09). ZONE 마다 버튼 하나, 같은 틀에 종류만 다르다.

| ZONE | 종류       | 데이터로 만드는 부분 (늘 있음)                    | LLM 일반 정보 (있을 때만)         |
| 요리 | recipe     | 요리 이름(말한 것 → 지금 방송) + 그 요리 오늘 방송 | 일반 요리법 (D86 요리법 그대로)   |
| 여행 | trip       | 지금 방송 여행지 + 찜한 여행지 + 그곳 오늘 방송    | 일반 일정 안내 (하루~이틀, 챙길 것) |
| 추억 | collection | 이 ZONE 에서 오래 본 방송·출연자 + 다음 방송 + 찜 | 없음                              |

지키는 것 (D86 과 같음): 방송에 나온 것처럼 말하지 않는다. LLM 답은 '일반 정보'라고 항상 표시한다.
요금·운영 시간·예약처럼 바뀌는 정보와 건강 조언은 담지 않는다. LLM 이 없거나 실패하면 데이터 부분만 돌려준다.
유료·광고 체험 여부는 이번 범위 밖 (버튼을 누르면 바로 결과).
"""

import asyncio
import json
from datetime import datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...contracts.rest import (
    FavoriteShow,
    PremiumCollection,
    PremiumRecipe,
    PremiumRequest,
    PremiumTrip,
    SavedPlace,
    TripDay,
    TripPlan,
    ZoneInterest,
    ZonePick,
    ZonePremium,
)
from ...models.db import Channel, LgContent, Program, Senior, WatchLog
from .. import assistant, config, zone_core
from ..service import DayInputs, plan_day_of, saved_items_response
from . import zone_content, zone_feature, zone_special
from .registry import Agent


class NoPremium(LookupError):
    """이 ZONE 에는 고급 기능이 없음 → API 404."""


def kind_of(agent: Agent) -> tuple[str, str] | None:
    kind, _, key = agent.ref.partition(":")
    return config.ZONE_PREMIUM.get(key) if kind == "cat" else None


def run(
    session: Session,
    senior: Senior,
    agent: Agent,
    at: datetime,
    req: PremiumRequest,
    llm: Any = None,
    timeout_s: float = 8.0,
) -> ZonePremium:
    found = kind_of(agent)
    if found is None:
        raise NoPremium(agent.ref)
    kind, title = found
    i = zone_core.load(session, senior.id, plan_day_of(senior, at))
    # ZONE 칸에는 LG 콘텐츠도 섞임 → 둘 다 받음 (제목·장르로만 읽음)
    watching = (
        (session.get(Program, req.program_id) or session.get(LgContent, req.program_id))
        if req.program_id
        else None
    )
    on = assistant.settings_of(session, senior.id).enabled
    use = llm if on else None
    base = {"senior_id": senior.id, "ref": agent.ref, "kind": kind, "title": title}
    if kind == "recipe":
        return _recipe(session, i, agent, at, req, watching, use, timeout_s, base)
    if kind == "trip":
        return _trip(session, i, agent, at, watching, use, timeout_s, base)
    return _collection(session, i, agent, at, base)


# ── 요리: AI 레시피 정리 ──


def _recipe(session, i, agent, at, req, watching, llm, timeout_s, base) -> ZonePremium:
    dish = (req.dish or "").strip()
    text = f"{dish} 만드는 법 알려 줘" if dish else "이 요리 만드는 법 알려 줘"
    found = zone_feature.recipe(session, i.senior.id, agent, text, watching)
    ans = found.answer
    if found.custom is not None and llm is not None:
        ans = found.custom(llm, timeout_s)
    name = ans.recipe.dish if ans.recipe else (dish or _dish_of(watching, agent))
    related = _related(session, i, agent, at, name) if name else []
    tail = f" 오늘 {related[0].title} 방송도 있어요." if related else ""
    return ZonePremium(
        **base,
        text=(
            f"{name} 요리법을 정리했어요. 방송에 나온 레시피가 아니라 일반 요리법이에요."
            if ans.recipe
            else ans.text
        )
        + tail,
        uses_llm=True,
        general=ans.recipe is not None,
        sample=bool(ans.sample),
        recipe=PremiumRecipe(dish=name or None, recipe=ans.recipe, related=related),
    )


def _dish_of(p: Program | None, agent: Agent) -> str:
    if p is None or not agent.topic.matches(p):
        return ""
    tag = zone_special.main_tag(p, agent)
    return tag.name if tag else ""


# ── 여행: AI 여행 플래너 ──

TRIP_NOTICE = "방송 내용이 아니라 AI 가 쓴 일반 안내예요. 요금·운영 시간은 가기 전에 꼭 확인하세요."
_TRIP_BAN = (
    "요금",
    "입장료",
    "가격",
    "영업시간",
    "영업 시간",
    "운영시간",
    "운영 시간",
    "예약",
    "시간표",
    "원)",
)
TRIP_SYSTEM = (
    "너는 TV 여행 ZONE 의 도우미다. 사용자가 말한 여행지로 어르신이 무리 없이 다닐 '일반적인 여행 일정'을 쓴다.\n"
    "- 이것은 방송에 나온 일정이 아니다. 방송·프로그램·출연자를 언급하지 않는다.\n"
    "- 요금·입장료·운영 시간·예약·교통 시간표처럼 바뀌는 정보는 쓰지 않는다. 건강 조언도 쓰지 않는다.\n"
    "- 널리 알려진 곳만 쓴다. 잘 모르는 곳이거나 여행지 이름이 아니면 known=false.\n"
    '- 답은 JSON 하나로만: {"known": true|false, "days": [{"title": "1일차 · 짧은 이름", "stops": ["한 줄, 존댓말", ...]}], '
    '"prepare": ["챙길 것", ...]}. 날은 최대 2일, 하루에 최대 4줄, 챙길 것 최대 5개, 한 줄 60자 이내. 다른 글자 금지.'
)


def _trip(session, i, agent, at, watching, llm, timeout_s, base) -> ZonePremium:
    saved = [zone_content.saved_out(m) for m in zone_content.saved_rows(session, i.senior.id)]
    rows = zone_feature.places(i.senior.id, saved).places
    now_tag = (
        zone_special.main_tag(watching, agent)
        if watching is not None and agent.topic.matches(watching)
        else None
    )
    if now_tag is not None:
        rows = [r for r in rows if r.name != now_tag.name]
        rows.insert(
            0,
            SavedPlace(
                name=now_tag.name, lat=now_tag.lat, lng=now_tag.lng, source=now_tag.source, count=0, saved=[]
            ),
        )
    if not rows:
        return ZonePremium(
            **base,
            text="아직 정리할 여행지가 없어요. 방송을 보다가 '여기 찜해 줘' 하시면 그곳으로 일정을 짜 드려요.",
            uses_llm=True,
            general=False,
            trip=PremiumTrip(places=[], related=[]),
        )
    names = [r.name for r in rows]
    related = [p for n in names for p in _related(session, i, agent, at, n)]
    related = list({p.program_id: p for p in related}.values())[: config.PREMIUM_RELATED]
    plan = _trip_plan(names[0], llm, timeout_s) if llm is not None else None
    head = names[0]
    if plan:
        text = f"{head} 일정을 {len(plan.days)}일로 정리했어요. 방송 내용이 아니라 일반 안내예요."
    else:
        text = f"{head} 포함 여행지 {len(names)}곳과 오늘 방송을 모았어요. 일정 안내는 지금 만들 수 없어요."
    return ZonePremium(
        **base,
        text=text,
        uses_llm=True,
        general=plan is not None,
        sample=any(r.source == "sample" for r in rows),
        trip=PremiumTrip(places=rows, related=related, plan=plan),
    )


def _trip_plan(place: str, llm: Any, timeout_s: float) -> TripPlan | None:
    """LLM 한 번. 실패·시간 초과·모양이 틀림·바뀌는 정보가 섞임·known=false → None (데이터 부분만 보여 줌)."""
    from ...llm.base import Message

    async def call() -> str:
        return await asyncio.wait_for(
            llm.reply(TRIP_SYSTEM, [Message("user", f"여행지: {place}")]), timeout_s
        )

    try:
        raw = asyncio.run(call())
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
        width = config.TRIP_MAX_LINE
        days = [
            TripDay(
                title=str(d.get("title", "")).strip(),
                stops=[str(s).strip() for s in d.get("stops") or []][: config.TRIP_MAX_STOPS],
            )
            for d in (data.get("days") or [])[: config.TRIP_MAX_DAYS]
        ]
        prepare = [str(x).strip() for x in data.get("prepare") or []][: config.TRIP_MAX_PREPARE]
        lines = [d.title for d in days] + [s for d in days for s in d.stops] + prepare
        ok = (
            data.get("known") is True
            and days
            and all(d.stops for d in days)
            and all(0 < len(x) <= width for x in lines)
            and not any(w in x for x in lines for w in _TRIP_BAN)
            and not any(w in x for x in lines for w in zone_feature._HEALTH)
        )
    except Exception:  # noqa: BLE001 — 어떤 실패든 데이터 부분만
        return None
    return TripPlan(place=place, days=days, prepare=prepare, notice=TRIP_NOTICE) if ok else None


# ── 추억: AI 최애 모음 ──


def _collection(session, i: DayInputs, agent: Agent, at: datetime, base) -> ZonePremium:
    start = datetime.combine(i.day, time.min)
    titles = zone_content._titles(session)
    shows: dict[str, float] = {}
    cast: dict[str, float] = {}
    for log in session.scalars(
        select(WatchLog).where(
            WatchLog.senior_id == i.senior.id,
            WatchLog.started_at < at,
            WatchLog.started_at >= start - timedelta(days=config.PREMIUM_COLLECTION_DAYS),
        )
    ):
        item = zone_content._as_item(log, titles)
        if log.cancelled or not log.watched_min or not agent.topic.matches(item):
            continue
        shows[log.series_key] = shows.get(log.series_key, 0) + log.watched_min
        for c in log.cast or []:
            cast[c] = cast.get(c, 0) + log.watched_min
    saved = [zone_content.saved_out(m) for m in zone_content.saved_rows(session, i.senior.id, agent.ref)]
    nexts = _next_by_series(session, i, agent, at)
    if shows:
        top = sorted(shows.items(), key=lambda kv: (-kv[1], kv[0]))[: config.PREMIUM_COLLECTION_SHOWS]
        rows = [
            FavoriteShow(title=titles.get(k, k), series_key=k, minutes=round(m), next=nexts.get(k))
            for k, m in top
        ]
        basis = "watch"
        text = f"자주 보신 {rows[0].title} 등 {len(rows)}편을 모았어요."
    else:
        picks = zone_content.picks(session, i, agent, at, config.PREMIUM_COLLECTION_SHOWS)
        rows = [FavoriteShow(title=p.title, series_key=_series(session, p), minutes=0, next=p) for p in picks]
        basis = "zone" if rows else "none"
        text = (
            f"아직 보신 기록이 없어서, 오늘 볼 수 있는 {rows[0].title} 등 {len(rows)}편을 모았어요."
            if rows
            else "아직 모을 방송이 없어요. 이 ZONE 방송을 보시면 자주 보신 것부터 모아 드려요."
        )
    people = [
        ZoneInterest(kind="artist", name=n, minutes=round(m), source="data")
        for n, m in sorted(cast.items(), key=lambda kv: (-kv[1], kv[0]))[: config.PREMIUM_COLLECTION_CAST]
    ]
    return ZonePremium(
        **base,
        text=text,
        uses_llm=False,
        general=False,
        collection=PremiumCollection(basis=basis, shows=rows, cast=people, saved=saved),
    )


def _series(session: Session, pick: ZonePick) -> str:
    p = session.get(Program, pick.program_id)
    return p.series_key if p is not None else pick.program_id


def _next_by_series(session: Session, i: DayInputs, agent: Agent, at: datetime) -> dict[str, ZonePick]:
    out: dict[str, ZonePick] = {}
    for p in _future(session, i, at):
        out.setdefault(p.series_key, _pick(session, i, agent, p, "자주 보신 방송이에요"))
    return out


# ── 같이 보여 줄 오늘 방송 ──


def _future(session: Session, i: DayInputs, at: datetime) -> list[Program]:
    return sorted((p for p in i.programs if p.start >= at), key=lambda p: (p.start, p.channel_id, p.id))


def _related(session: Session, i: DayInputs, agent: Agent, at: datetime, name: str) -> list[ZonePick]:
    """그 여행지·요리 이름이 제목이나 관심 정보에 나오는 오늘 남은 방송 (그 ZONE 방송만)."""
    out: list[ZonePick] = []
    seen: set[str] = set()
    for p in _future(session, i, at):
        if p.series_key in seen or not agent.topic.matches(p):
            continue
        if name in (p.title or "") or any(t.name == name for t in zone_special.tags(p, agent)):
            seen.add(p.series_key)
            out.append(_pick(session, i, agent, p, f"{name} 이야기가 나와요"))
        if len(out) >= config.PREMIUM_RELATED:
            break
    return out


def _pick(session: Session, i: DayInputs, agent: Agent, p: Program, why: str) -> ZonePick:
    ch = session.get(Channel, p.channel_id)
    in_plan = {x.program_id for x in saved_items_response(session, i.senior.id, i.day).items}
    return ZonePick(
        program_id=p.id,
        title=p.title,
        start=p.start,
        end=p.end,
        channel_id=p.channel_id,
        channel_number=ch.number if ch else None,
        why=why,
        say=f"{p.title} 틀어 줘",
        save_say=f"{p.title} 찜해 줘",
        saved=False,
        in_schedule=p.id in in_plan,
        tags=zone_special.tags(p, agent),
    )
