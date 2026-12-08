"""총괄 메인 에이전트 (D84) — 구조도 맨 왼쪽 칸. 본체는 음성 실행 그래프(voice_graph).

말을 듣고 어디 일인지 나눠 보낸다 (route — 그래프의 '갈래' 노드가 부름):
- 질문·찜 → 그 ZONE 의 콘텐츠 생성 에이전트. ZONE 화면에서 들은 말(요청의 zone)이면 그 ZONE,
  아니면 말 속 ZONE 이름("요리 방송 뭐 있어?")으로. 어느 ZONE 도 아니면 총괄이 직접 답함 (AI 시청 도우미)
- 전환·규칙·소리 → 총괄이 직접 (추천 편성표를 다시 짜거나 기타 연동/확장 기능으로)
ZONE 으로 간 말도 그래프의 필수규칙 노드를 똑같이 지난다.

overview = 구조도를 그대로 돌려주는 조회.
"""

from datetime import datetime

from sqlalchemy.orm import Session

from ...contracts.rest import AgentOverview, MainAgent, Playing, ZoneContentBrief, ZoneMove, ZoneUnit
from ...models.db import Senior
from .. import config, switch_state, zone_core
from ..service import DayInputs, lineup_state, plan_day_of, saved_items_response
from ..voice_parse import Intent
from ..voice_switch import tune_item
from ..zone_shelf import Lookahead
from . import extensions, recommend, zone_schedule
from .registry import Agent, my_agents, nav_order, resolve

GENERAL = "총괄"
ROUTED_KINDS = (
    "question",
    "save",
)  # ZONE 콘텐츠 생성 에이전트로 보낼 수 있는 말 (전환·규칙·소리는 총괄이 직접)
_ZONE_WORDS = ("zone", "존", "방송", "프로", "쪽")


def _spoken(agent: Agent) -> list[str]:
    """말에서 그 ZONE 을 가리키는 이름들. '자연·동물' → 자연, 동물 / '스포츠 중계' → 스포츠 중계, 스포츠."""
    base = agent.zone_name.lower().replace("zone", "").strip()
    names = {base, *base.split("·"), base.split()[0] if base else ""}
    return sorted((n.strip() for n in names if len(n.strip()) >= 2), key=len, reverse=True)


MORE_WORDS = ("비슷한", "더 보여", "더 추천", "더 골라", "또 추천", "이런 거 더", "이런 거 또", "더 없어")


def in_zone(intent: Intent, zone: str | None, text: str) -> Intent:
    """ZONE 화면에서 한 '비슷한 거 더 보여 줘'는 채널 전환(제목 찾기)이 아니라 그 ZONE 의 취향 제안을 달라는 말.
    규칙 해석이 전환·잡담으로 봤을 때만 질문으로 바꿔 콘텐츠 생성 에이전트로 보낸다."""
    t = " ".join(text.lower().split())
    if zone and intent.kind in ("play", "chat") and any(w in t for w in MORE_WORDS):
        return Intent("question", slots={"more": True})
    return intent


def route(session: Session, senior_id: str, zone: str | None, kind: str, text: str) -> Agent | None:
    """이 말을 맡을 ZONE (없으면 None = 총괄이 직접). 화면이 알려 준 zone 이 먼저."""
    if kind not in ROUTED_KINDS:
        return None
    if zone:
        return resolve(session, senior_id, zone)
    t = " ".join(text.lower().split())
    if not any(w in t for w in _ZONE_WORDS):
        return None
    for agent in my_agents(session, senior_id):
        if any(f"{n} {w}" in t or f"{n}{w}" in t for n in _spoken(agent) for w in _ZONE_WORDS):
            return agent
    return None


RECOMMEND = "recommend"  # 이동 대상으로서의 추천(종합 하루표)
_RECOMMEND_WORDS = ("추천", "종합", "하루표")


def move(
    session: Session,
    i: DayInputs,
    at: datetime,
    current: str | None,
    direction: str | None,
    text: str = "",
    current_channel: str | None = None,
) -> ZoneMove | None:
    """ZONE 이동 (D85·D86). direction next|prev = 고정 순서(config.ZONE_NAV_ORDER)로 한 칸, 끝에서 돌아옴.
    추천(종합 하루표)도 한 칸이다 — ZONE 밖(current 없음)은 추천에 있는 것으로 봄.
    direction 이 없으면 말 속 이름으로. 못 찾으면 None."""
    zones = nav_order(session, i.senior.id)
    stops: list[Agent | str] = list(zones)
    if RECOMMEND in config.ZONE_NAV_ORDER:
        stops.insert(min(config.ZONE_NAV_ORDER.index(RECOMMEND), len(stops)), RECOMMEND)
    if not stops:
        return None
    refs = [x if isinstance(x, str) else x.ref for x in stops]
    here = current or RECOMMEND
    if direction in ("next", "prev"):
        step = 1 if direction == "next" else -1
        k = (refs.index(here) + step) % len(stops) if here in refs else (0 if step == 1 else -1)
        target = stops[k]
    elif text:
        t = " ".join(text.lower().split())
        target = next((a for a in zones if any(n in t for n in _spoken(a))), None)
        if target is None and RECOMMEND in refs and any(w in t for w in _RECOMMEND_WORDS):
            target = RECOMMEND
    else:
        target = stops[0]
    if target is None:
        return None
    if target == RECOMMEND:
        sched = saved_items_response(session, i.senior.id, i.day)
        ref, zone_name, name, card = RECOMMEND, "추천", recommend.NAME, None
    else:
        sched = zone_schedule.schedule(session, i, target, at)
        ref, zone_name, name = target.ref, target.zone_name, target.name
        card = f"/api/schedules/{i.senior.id}/zones/my/{target.ref}/agent"
    # 선택한 ZONE · 전환하려는 방송 · 실제로 틀려 있는 방송을 따로 (D90)
    items = [x for x in sched.items if switch_state.still_airs(session, x)]
    now = next((x for x in items if x.start <= at < x.end), None)
    nxt = next((x for x in items if x.start > at), None)
    switch_state.see(session, i.senior.id, current_channel, at)
    switch = None
    if now is not None and now.channel_id != current_channel:
        scope = switch_state.PLAN if target == RECOMMEND else ref
        switch = switch_state.request(
            session, i.senior.id, tune_item(now, at), switch_state.id_of(scope, now), at
        )
    on = switch_state.playing(session, current_channel, at)
    session.commit()
    return ZoneMove(
        kind="recommend" if target == RECOMMEND else "zone",
        ref=ref,
        zone_name=zone_name,
        name=name,
        position=refs.index(ref) + 1,
        total=len(stops),
        schedule=sched,
        now=now,
        card_path=card,
        state=lineup_state(session, i.senior, i.day, now is not None, nxt is not None),
        next=nxt,
        switch=switch,
        playing=Playing(**on) if on else None,
    )


def overview(session: Session, senior: Senior, at: datetime) -> AgentOverview:
    i = zone_core.load(session, senior.id, plan_day_of(senior, at))
    ahead = Lookahead(session, i)
    return AgentOverview(
        senior_id=senior.id,
        at=at,
        main=MainAgent(),
        recommend=recommend.status(session, senior.id, at),
        zones=[
            ZoneUnit(
                ref=a.ref,
                zone_name=a.zone_name,
                name=a.name,
                schedule=zone_schedule.status(i, a, at, ahead),
                content=ZoneContentBrief(
                    name=a.content_name,
                    cannot=a.deep_name,
                    card_path=f"/api/schedules/{senior.id}/zones/my/{a.ref}/agent",
                ),
            )
            for a in nav_order(session, senior.id)
        ],
        extensions=extensions.features(senior.id),
    )
