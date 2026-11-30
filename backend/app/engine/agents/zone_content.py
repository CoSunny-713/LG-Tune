"""ZONE 콘텐츠 생성 에이전트 (D84) — 구조도의 각 ZONE 아래 둘째 칸. 그 ZONE 콘텐츠를 더 깊게 보게 하는 일만 한다.

방송 영상이나 사실을 만들어 내지 않는다. 편성표·시청 기록·찜에 있는 것만으로 '권할 방송 · 답 · 찜 목록'을 만든다.
새 시스템도 아니다. 음성 실행 그래프의 질문·기억 갈래(AI 시청 도우미 D82, 대화 기억 D74)를 그 ZONE 방송 안으로 좁힌 것.
일정 짜기는 안 한다 (ZONE 편성은 zone_schedule, 하루표는 추천 편성표 에이전트).

1. 취향 제안 (picks)     — 그 ZONE 방송을 그분 취향 점수 순으로. 찜한 방송 먼저. LLM 없음
2. 관련 정보 찾기·저장   — ZONE 편성표에서 답 (오늘 방송·새 회차·출연자·찜 목록) → 안 되면 도우미(D82) 순서 그대로.
                            방송 내용(레시피 등)은 데이터가 없어 "아직 없어요"라고 말하고 LLM 에 안 보냄.
                            저장 = 찜: senior_memos 에 kind=saved 한 줄. 하루표는 안 바꿈 (권하는 순서만 바뀜)
3. 다음 ZONE (neighbors) — 이 ZONE 을 즐겨 보는 다른 집이 같이 보는 ZONE. 집 수가 모자라면 만들지 않음.
                            demo=true 는 가상 가구(sim)로 만든 예시이고 응답에 virtual 로 표시
"""

import re
from datetime import date, datetime, time, timedelta
from functools import cache
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...contracts.rest import (
    AssistantAnswer,
    RelatedItem,
    SavedItem,
    ZoneContentAgent,
    ZoneFocus,
    ZoneInterest,
    ZoneNeighbor,
    ZoneNeighbors,
    ZonePick,
)
from ...models.db import Channel, ConversationTurn, LgContent, Program, Senior, SeniorMemo, WatchLog
from .. import assistant, config
from ..memo import eul, eun, i_ga
from ..reason import ieyo
from ..service import DayInputs, load_inputs, plan_day_of, saved_items_response
from ..zone import usable_programs
from . import zone_feature, zone_schedule, zone_special
from .registry import Agent, category_agents, resolve, zone_of

VIRTUAL_NOTE = "가상 가구 데이터로 만든 예시예요 (실제 고객 결과 아님)."
Q_LIST, Q_NEW, Q_SAVED = "오늘 볼 만한 거 뭐 있어?", "새로 하는 거 있어?", "찜한 거 뭐 있어?"


# ── 찜 (대화 기억에 kind=saved) ──


def saved_rows(session: Session, senior_id: str, zone: str | None = None) -> list[SeniorMemo]:
    rows = session.scalars(
        select(SeniorMemo)
        .where(SeniorMemo.senior_id == senior_id, SeniorMemo.kind == "saved", SeniorMemo.status == "active")
        .order_by(SeniorMemo.created_at.desc(), SeniorMemo.id.desc())
    )
    return [m for m in rows if zone is None or m.slots.get("zone") == zone]


def saved_out(m: SeniorMemo) -> SavedItem:
    s = m.slots
    return SavedItem(
        id=m.id,
        what=s["what"],
        zone=s.get("zone"),
        text=m.text,
        title=s.get("title"),
        program_id=s.get("program_id"),
        channel_id=s.get("channel_id"),
        start=s.get("start"),
        question=s.get("question"),
        tags=s.get("tags") or [],
        saved_at=m.created_at,
    )


def _add(
    session: Session, senior_id: str, at: datetime, text: str, slots: dict, turn_id: int | None
) -> SeniorMemo:
    m = SeniorMemo(
        senior_id=senior_id,
        kind="saved",
        text=text,
        slots=slots,
        evidence=[{"turn": turn_id or 0, "at": at.strftime("%Y-%m-%dT%H:%M")}],
        pinned=True,  # 찜은 스스로 지울 때까지 둠 (90일 만료 X)
        status="active",
        source="voice" if turn_id else "button",
        created_at=at,
    )
    session.add(m)
    session.flush()
    return m


def save_program(
    session: Session,
    senior_id: str,
    item: Program | LgContent,
    at: datetime,
    zone: str | None,
    turn_id: int | None = None,
) -> tuple[SeniorMemo, bool]:
    """(찜 줄, 새로 담았나). 같은 방송(시리즈)은 한 번만."""
    key = getattr(item, "series_key", None) or item.id
    for m in saved_rows(session, senior_id):
        if m.slots.get("series_key") == key:
            return m, False
    start = getattr(item, "start", None)
    zone = zone or zone_of(item)
    home = resolve(session, senior_id, zone) if zone else None
    slots = {
        "what": "program",
        "zone": zone,
        "tags": [t.model_dump() for t in zone_special.tags(item, home)] if home else [],
        "program_id": item.id,
        "series_key": key,
        "title": item.title,
        "channel_id": getattr(item, "channel_id", None) or getattr(item, "source", None),
        "start": start.isoformat() if start else None,
    }
    return _add(session, senior_id, at, f"{item.title} 찜", slots, turn_id), True


def save_last_answer(
    session: Session, senior_id: str, at: datetime, zone: str | None, turn_id: int
) -> SeniorMemo | None:
    """방금(ZONE_SAVE_RECENT_MIN 분 안) 도우미가 '알려 준' 답을 찜. 모른다고 한 답·질문이 아닌 말은 안 담음."""
    turns = list(
        session.scalars(
            select(ConversationTurn)
            .where(
                ConversationTurn.senior_id == senior_id,
                ConversationTurn.kind == "question",
                ConversationTurn.id < turn_id,
                ConversationTurn.at >= at - timedelta(minutes=config.ZONE_SAVE_RECENT_MIN),
            )
            .order_by(ConversationTurn.id.desc())
            .limit(2)
        )
    )
    if len(turns) < 2 or (turns[0].role, turns[1].role) != ("assistant", "user"):
        return None
    reply, asked = turns[0].text, turns[1].text
    if (
        "확인할 수 없어요" in reply
        or "아직 없어요" in reply
        or "방송 정보에 없어요" in reply
        or "기억하는 건 없어요" in reply
    ):
        return None
    for m in saved_rows(session, senior_id):
        if m.slots.get("what") == "info" and m.text == reply:
            return m, False
    slots = {"what": "info", "zone": zone, "question": asked}
    return _add(session, senior_id, at, reply, slots, turn_id), True


def unsave(session: Session, senior_id: str, saved_id: int) -> bool:
    m = session.get(SeniorMemo, saved_id)
    if m is None or m.senior_id != senior_id or m.kind != "saved" or m.status != "active":
        return False
    m.status = "deleted"
    session.commit()
    return True


# ── 1. 취향 제안 ──


def _zone_programs(i: DayInputs, agent: Agent, at: datetime) -> list[tuple[Program, float]]:
    """지금부터 틀 수 있는 그 ZONE 방송 (하루표·ZONE 편성과 같은 규칙: 안 볼래·채널 번호·취침·고정 비움)."""
    scored, _, _ = usable_programs(i, [p for p in i.programs if agent.topic.matches(p)], at)
    return sorted(scored.values(), key=lambda ps: (ps[0].start, ps[0].channel_id, ps[0].id))


def _why(p: Program, i: DayInputs, agent: Agent, is_saved: bool) -> str:
    if is_saved:
        return "찜해 두신 방송이에요"
    if i.profile.series.get(p.series_key, 0) > 0:
        return "자주 보시던 방송이에요"
    known = [c for c in p.cast or [] if i.profile.cast.get(c, 0) > 0]
    if known:
        return f"자주 보신 {max(known, key=lambda c: i.profile.cast[c])} 님이 나와요"
    if p.is_new:
        return "오늘 새로 하는 회차예요"
    return f"{agent.zone_label} 방송이에요"


def picks(session: Session, i: DayInputs, agent: Agent, at: datetime, limit: int) -> list[ZonePick]:
    """찜한 방송 → 취향 점수 높은 순 → 빨리 하는 순. 같은 방송(시리즈)은 가장 빠른 것 하나."""
    saved_keys = {m.slots.get("series_key") for m in saved_rows(session, i.senior.id)}
    numbers = {c.id: c.number for c in session.scalars(select(Channel))}
    in_plan = {x.program_id for x in saved_items_response(session, i.senior.id, i.day).items}
    first: dict[str, tuple[Program, float]] = {}
    for p, score in _zone_programs(i, agent, at):
        first.setdefault(p.series_key, (p, score))
    ranked = sorted(
        first.values(), key=lambda ps: (ps[0].series_key not in saved_keys, -ps[1].score, ps[0].start)
    )
    return [
        ZonePick(
            program_id=p.id,
            title=p.title,
            start=p.start,
            end=p.end,
            channel_id=p.channel_id,
            channel_number=numbers.get(p.channel_id),
            why=_why(p, i, agent, p.series_key in saved_keys),
            say=f"{p.title} 틀어 줘",
            save_say=f"{p.title} 찜해 줘",
            saved=p.series_key in saved_keys,
            in_schedule=p.id in in_plan,
            tags=zone_special.tags(p, agent),
        )
        for p, _ in ranked[:limit]
    ]


def interests(session: Session, senior_id: str, agent: Agent, day: date) -> list[ZoneInterest]:
    """그 ZONE 안 관심 (D85): 본인 시청 기록에서 가수·장르·종목·여행지별 본 시간. 오래 본 순, 전부."""
    start = datetime.combine(day, time.min)
    logs = session.scalars(
        select(WatchLog).where(
            WatchLog.senior_id == senior_id,
            WatchLog.started_at < start,
            WatchLog.started_at >= start - timedelta(days=config.ZONE_SUGGEST_DAYS),
        )
    )
    titles = _titles(session)
    minutes: dict[tuple[str, str, str], float] = {}
    for log in logs:
        item = _as_item(log, titles)
        if log.cancelled or not log.watched_min or not agent.topic.matches(item):
            continue
        for t in zone_special.tags(item, agent):
            key = (t.kind, t.name, t.source)
            minutes[key] = minutes.get(key, 0) + log.watched_min
    rows = sorted(minutes.items(), key=lambda kv: (-kv[1], kv[0]))
    return [
        ZoneInterest(kind=k, name=n, minutes=round(m), source=src) for (k, n, src), m in rows if round(m) > 0
    ]


def explore(
    session: Session, i: DayInputs, agent: Agent, at: datetime, seen: list[ZoneInterest]
) -> ZonePick | None:
    """맛보기 하나 (D85, 취향 확장): 이 ZONE 에서 아직 안 본 종목·가수·여행지가 나오는 오늘 방송. 취향 점수 높은 것.
    관심 정보가 없는 ZONE·방송은 맛보기를 만들지 않는다 (무엇이 새로운지 말할 근거가 없음)."""
    known = {(x.kind, x.name) for x in seen}
    for pick in picks(session, i, agent, at, 99):
        new = [t for t in pick.tags if (t.kind, t.name) not in known and not pick.saved]
        new = [t for t in new if t.kind == agent.special] or new
        if new:
            t = new[0]
            what = ieyo(f"{zone_special.label(t)} {zone_special.KIND_NAME[t.kind]}")
            return pick.model_copy(update={"tags": [t], "why": f"아직 안 보신 {what}. 맛보기로 어떠세요?"})
    return None


def _titles(session: Session) -> dict[str, str]:
    return {p.series_key: p.title for p in session.scalars(select(Program))}


def _as_item(log: WatchLog, titles: dict[str, str]) -> Any:
    """시청 기록을 ZONE 주제에 대 볼 수 있는 모양으로 (제목 키워드는 편성표에 남은 제목으로)."""
    return SimpleNamespace(
        genre=log.genre,
        genres=log.genres,
        series_key=log.series_key,
        cast=log.cast,
        title=titles.get(log.series_key, ""),
    )


def focus(session: Session, senior_id: str, agent: Agent, day: date) -> ZoneFocus | None:
    """그 ZONE 안에서 가장 오래 본 장르·출연자 (본인 기록, 최근 ZONE_SUGGEST_DAYS 일). 근거(분)를 같이 줌."""
    start = datetime.combine(day, time.min)
    logs = session.scalars(
        select(WatchLog).where(
            WatchLog.senior_id == senior_id,
            WatchLog.started_at < start,
            WatchLog.started_at >= start - timedelta(days=config.ZONE_SUGGEST_DAYS),
        )
    )
    titles = _titles(session)
    minutes: dict[tuple[str, str], float] = {}
    for log in logs:
        item = _as_item(log, titles)
        if log.cancelled or not agent.topic.matches(item):
            continue
        for g in item.genres or [item.genre]:
            if g in agent.topic.genres:
                minutes[("genre", g)] = minutes.get(("genre", g), 0) + log.watched_min
        for c in log.cast or []:
            minutes[("cast", c)] = minutes.get(("cast", c), 0) + log.watched_min
    if not minutes:
        return None
    (kind, value), m = max(minutes.items(), key=lambda kv: (kv[1], kv[0][0] == "genre", kv[0][1]))
    if m < config.ZONE_FOCUS_MIN_MINUTES:
        return None
    what = eul(value) if kind == "genre" else f"{value} 님이 나오는 방송을"
    amount = f"약 {round(m / 60)}시간" if m >= 120 else f"{round(m)}분"
    text = f"{agent.zone_label}에서는 {what} 가장 오래 보셨어요 (최근 {config.ZONE_SUGGEST_DAYS}일 {amount})."
    return ZoneFocus(kind=kind, value=value, minutes=round(m), text=text)


# ── 2. ZONE 안에서 묻기 ──


def _has(t: str, *words: str) -> bool:
    return any(w in t for w in words)


def _line(x: ZonePick | RelatedItem) -> str:
    where = f"{x.channel_number}번 {x.channel_id}" if x.channel_number else x.channel_id
    return f"{x.start:%H:%M} {where} {x.title}"


def _related(ps: list[ZonePick]) -> list[RelatedItem]:
    return [RelatedItem(**p.model_dump(include=set(RelatedItem.model_fields))) for p in ps]


def context_lines(session: Session, i: DayInputs, agent: Agent, at: datetime) -> str:
    """LLM 에 덧붙일 ZONE 방송 정보 (편성표로 답이 안 나왔을 때만 쓰임)."""
    ps = picks(session, i, agent, at, config.ZONE_AGENT_CONTEXT_ITEMS)
    lines = [f"[{agent.zone_label} 오늘 방송] (이 화면은 {agent.zone_label}입니다)"]
    lines += [f"- {_line(p)} / {p.why}" for p in ps] or ["- 남은 방송 없음"]
    return "\n".join(lines)


def answer(
    session: Session, senior: Senior, agent: Agent, text: str, at: datetime, watching: str | None = None
) -> assistant.Found | None:
    """ZONE 편성표·찜으로 답할 수 있으면 답. 아니면 None → 도우미(D82)의 순서(지금 방송 → 기억 → LLM)로 넘어감."""
    t = " ".join(text.lower().split())
    i = load_inputs(session, senior.id, plan_day_of(senior, at))

    def found(
        reply: str, known: bool, source: str, rel: list[ZonePick] | None = None, sample: bool = False
    ) -> assistant.Found:
        return assistant.Found(
            AssistantAnswer(
                question=text.strip(),
                text=reply,
                known=known,
                via="data" if known else "none",
                sources=[source] if known else [],
                related=_related(rel or []),
                sample=sample,
            )
        )

    if _has(t, "찜한", "찜 한", "찜해 둔", "찜해둔", "저장한", "담아 둔", "담아둔", "찜 목록"):
        rows = [saved_out(m) for m in saved_rows(session, senior.id, agent.ref)]
        if not rows:
            return found(f"{agent.zone_label}에 찜해 두신 건 아직 없어요.", True, "찜 목록")
        marks = [t for r in rows for t in r.tags if t.kind == agent.special]
        if marks and _has(t, *agent.ask, zone_special.KIND_NAME[agent.special]):  # "찜한 여행지 어디야?"
            names = ", ".join(dict.fromkeys(m.name for m in marks[:5]))
            fake = any(m.source == "sample" for m in marks)
            what = zone_special.KIND_NAME[agent.special]
            tail = " (시연용 샘플 정보예요.)" if fake else ""
            return found(f"{names} {eul(what)} 찜해 두셨어요.{tail}", True, "찜 목록", sample=fake)
        names = ", ".join(r.title or r.text for r in rows[:3])
        return found(f"{agent.zone_label}에 찜해 두신 건 {names}, 모두 {len(rows)}개예요.", True, "찜 목록")
    if agent.special and _has(t, *agent.ask):  # 이 방송의 여행지·요리·종목 — 방송 정보에 있을 때만 (D85)
        p = session.get(Program, watching) if watching else None
        tag = zone_special.main_tag(p, agent) if p is not None and agent.topic.matches(p) else None
        what = zone_special.KIND_NAME[agent.special]
        if tag is None:
            return found(f"이 방송의 {what}는 방송 정보에 없어요.", False, "")
        src = zone_special.SAMPLE_SOURCE if tag.source == "sample" else f"편성표 {tag.basis}"
        fake = tag.source == "sample"
        say = {
            "place": f"오늘 {i_ga(p.title)} 간 곳은 {ieyo(tag.name)}.",
            "dish": f"오늘 {p.title}의 요리는 {ieyo(tag.name)}.",
            "sport": f"{eun(p.title)} {ieyo(tag.name + ' 방송')}.",
        }.get(tag.kind, f"{eun(p.title)} {ieyo(tag.name)}.")
        return found(say + (" (시연용 샘플 정보예요.)" if fake else ""), True, src, sample=fake)
    everything = picks(session, i, agent, at, 99)
    if _has(t, "새로 하", "새로하", "새 회차", "새로운 거", "본방", "새 방송"):
        new_keys = {p.id for p, _ in _zone_programs(i, agent, at) if p.is_new}
        new = [p for p in everything if p.program_id in new_keys][: config.ZONE_AGENT_PICKS]
        if not new:
            return found(f"오늘 {agent.zone_label}에 새로 하는 방송은 없어요.", True, "편성표")
        return found(f"새로 하는 방송은 {', '.join(_line(p) for p in new)} 있어요.", True, "편성표", new)
    casts = {c for p, _ in _zone_programs(i, agent, at) for c in p.cast or []}
    name = next((c for c in sorted(casts, key=len, reverse=True) if c in text), None)
    if name and _has(t, "언제", "나와", "나오", "또", "어디"):
        hits = sorted(
            (p for p in everything if name in (session.get(Program, p.program_id).cast or [])),
            key=lambda p: p.start,
        )[: config.ZONE_AGENT_PICKS]
    else:
        hits = []
    if hits:
        return found(
            f"{name} 님은 {', '.join(_line(p) for p in hits)}에 나와요.", True, "편성표 출연자 정보", hits
        )
    more = _has(
        t, "비슷한", "더 보여", "더 추천", "더 골라", "또 추천", "이런 거 더", "이런 거 또", "더 없어"
    )
    if more or (
        _has(t, "뭐 있", "뭐있", "볼 만", "볼만", "추천", "골라", "뭐 볼", "뭐 봐")
        and not _has(t, "지금", "다음에", "다음은")
    ):
        if more:  # '비슷한 거 더' = 지금 보는 방송 말고
            everything = [p for p in everything if p.program_id != watching]
        top = everything[: config.ZONE_AGENT_PICKS]
        if not top:
            return found(f"오늘은 {agent.zone_label}에 남은 방송이 없어요.", True, "편성표")
        return found(
            f"{agent.zone_label}에는 {', '.join(_line(p) for p in top)} 있어요.", True, "편성표", top
        )
    if agent.favorite and _has(
        t, "경기", "언제", "일정", "모아", "하는 날"
    ):  # 다음 경기·좋아하는 가수 방송 (D86)
        favs = zone_feature.favorites(
            session, i, agent, at, interests(session, senior.id, agent, i.day), asked=text
        )
        if favs.basis == "asked" or _has(t, "다음 경기", "경기 일정", "경기 언제", "모아"):
            fake = any(m.source == "sample" for u in favs.upcoming for m in u.matched)
            tail = " (시연용 샘플 정보가 섞여 있어요.)" if fake else ""
            return found(favs.text + tail, True, "편성표", sample=fake)
    if _has(t, "다음", "이따", "지금") and _has(
        t, "뭐", "언제", "무슨"
    ):  # 이 ZONE 편성 기준 (종합 하루표 아님, D86)
        plan = zone_schedule.schedule(session, i, agent, at).items
        if _has(t, "지금") and not _has(t, "다음"):
            x = next((x for x in plan if x.start <= at < x.end), None)
            head = f"지금 {agent.zone_label}에서는"
        else:
            x = next((x for x in plan if x.start > at), None)
            head = f"{agent.zone_label}의 다음 방송은"
        if x is None:
            return found(f"{head} 편성된 방송이 없어요.", True, f"{agent.zone_label} 편성표")
        return found(
            f"{head} {_line(x)}{'예요' if _has(t, '다음') else ' 하고 있어요'}.",
            True,
            f"{agent.zone_label} 편성표",
        )
    if agent.general == "recipe" and _has(t, *agent.deep):  # 요리 ZONE 만: 일반 요리법 (방송 내용 아님, D86)
        p = session.get(Program, watching) if watching else None
        return zone_feature.recipe(session, senior.id, agent, text, p)
    if _has(t, *agent.deep):  # 방송 내용 데이터가 아직 없음 — 지어내지 않고, LLM 에도 안 보냄
        return found(
            f"{eun(agent.deep_name)} 방송 정보에 없어요. 이 방송을 찜해 둘까요? '이거 찜해 줘' 하시면 돼요.",
            False,
            "",
        )
    return None


def questions(session: Session, i: DayInputs, agent: Agent, at: datetime) -> list[str]:
    """ZONE 편성표·찜으로 답이 나오는 것만 (눌렀는데 모른다로 끝나는 질문 없음)."""
    usable = _zone_programs(i, agent, at)
    qs = [Q_LIST] if usable else []
    cast = next((c for p, _ in usable for c in p.cast or []), None)
    qs += [f"{cast} 언제 나와?"] if cast else []
    qs += [Q_NEW] if any(p.is_new for p, _ in usable) else []
    return (qs + [Q_SAVED])[: config.ASSISTANT_QUESTIONS_MAX]


# ── 3. 다음 ZONE (이 ZONE 을 즐겨 보는 집은 저 ZONE 도) ──


def favorites(logs: list[WatchLog], titles: dict[str, str], agents: list[Agent]) -> set[str]:
    """한 집의 '즐겨 보는 ZONE' = 시청 분 상위 ZONE_NEIGHBOR_TOP 개 (ZONE_NEIGHBOR_MIN_MINUTES 이상)."""
    minutes: dict[str, float] = {}
    for log in logs:
        if log.cancelled or not log.watched_min:
            continue
        item = _as_item(log, titles)
        for a in agents:
            if a.topic.matches(item):
                minutes[a.ref] = minutes.get(a.ref, 0) + log.watched_min
    top = sorted(minutes.items(), key=lambda kv: (-kv[1], kv[0]))[: config.ZONE_NEIGHBOR_TOP]
    return {ref for ref, m in top if m >= config.ZONE_NEIGHBOR_MIN_MINUTES}


def co_watch(favs: dict[str, set[str]], ref: str, me: str) -> tuple[int, dict[str, int]]:
    """(ref 를 즐겨 보는 다른 집 수, 그 집들이 같이 즐겨 보는 ZONE → 집 수). 본인은 빼고 셈."""
    houses = [f for house, f in favs.items() if house != me and ref in f]
    counts: dict[str, int] = {}
    for f in houses:
        for other in f - {ref}:
            counts[other] = counts.get(other, 0) + 1
    return len(houses), counts


def _real_favs(session: Session, day: date, agents: list[Agent]) -> dict[str, set[str]]:
    start = datetime.combine(day, time.min)
    by_house: dict[str, list[WatchLog]] = {}
    for log in session.scalars(
        select(WatchLog).where(
            WatchLog.started_at < start,
            WatchLog.started_at >= start - timedelta(days=config.ZONE_NEIGHBOR_DAYS),
        )
    ):
        by_house.setdefault(log.senior_id, []).append(log)
    titles = _titles(session)
    return {house: favorites(logs, titles, agents) for house, logs in by_house.items()}


@cache
def _demo_favs() -> dict[str, frozenset[str]]:
    """가상 가구(sim, 씨앗 고정 → 항상 같은 사람들)의 즐겨 보는 ZONE. 한 번만 계산."""
    from .. import sim

    schedule = sim.schedule_for("sample")
    titles = {p.series_key: p.title for p in schedule}
    agents = category_agents()
    people = sim.make_population(config.ZONE_NEIGHBOR_DEMO_N, seed=84, schedule=schedule)
    return {s.senior.id: frozenset(favorites(s.logs, titles, agents)) for s in people}


def neighbors(session: Session, senior_id: str, agent: Agent, day: date, demo: bool = False) -> ZoneNeighbors:
    agents = category_agents()
    if agent.ref not in {a.ref for a in agents}:
        agents = [*agents, agent]  # 만든 ZONE 도 기준이 될 수 있음 (권하는 쪽은 기본 ZONE 만)
    favs = _real_favs(session, day, agents)
    mine = favs.get(senior_id, set())
    if demo:  # 다른 집 = 가상 가구. 본인 기록은 실제 것 그대로
        favs = {senior_id: mine, **{k: set(v) for k, v in _demo_favs().items()}}
    n, counts = co_watch(favs, agent.ref, senior_id)
    least = config.ZONE_NEIGHBOR_MIN_HOUSEHOLDS
    if n < least:
        note = f"이 ZONE 을 즐겨 보는 다른 집이 {n}곳뿐이라 아직 권하지 않아요 ({least}곳부터)."
        return ZoneNeighbors(status="not_enough", virtual=demo, households=n, min_households=least, note=note)
    names = {a.ref: a for a in category_agents()}
    tail = " (가상 데이터)" if demo else ""
    items = [
        ZoneNeighbor(
            ref=ref,
            name=names[ref].zone_name,
            households=c,
            share=round(c / n, 2),
            text=f"{agent.zone_label}을 즐겨 보는 {n}집 중 {c}집이 {names[ref].zone_label}도 즐겨 봐요{tail}.",
        )
        for ref, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if ref in names and ref not in mine and c / n >= config.ZONE_NEIGHBOR_MIN_SHARE
    ][: config.ZONE_NEIGHBOR_MAX]
    note = VIRTUAL_NOTE if demo else f"최근 {config.ZONE_NEIGHBOR_DAYS}일, 다른 {n}집의 시청 기록 기준이에요."
    if not items:
        note = f"같이 즐겨 보는 ZONE 이 뚜렷하지 않아 권하지 않아요. {note}"
    return ZoneNeighbors(
        status="ok", virtual=demo, households=n, min_households=least, note=note, items=items
    )


# ── 콘텐츠 생성 에이전트 한 묶음 (카드의 content 칸) ──


def block(
    session: Session, senior: Senior, agent: Agent, at: datetime, demo: bool = False
) -> ZoneContentAgent:
    day = plan_day_of(senior, at)
    i = load_inputs(session, senior.id, day)
    top = picks(session, i, agent, at, config.ZONE_AGENT_PICKS)
    seen = interests(session, senior.id, agent, day)
    saved = [saved_out(m) for m in saved_rows(session, senior.id)]
    favs = zone_feature.favorites(session, i, agent, at, seen)
    return ZoneContentAgent(
        name=agent.content_name,
        greeting=(
            f"{agent.zone_label}에서 볼 만한 방송을 골라 봤어요."
            if top
            else f"오늘은 {agent.zone_label}에 남은 방송이 없어요."
        ),
        focus=focus(session, senior.id, agent, day),
        interests=seen[: config.ZONE_INTEREST_MAX],
        explore=explore(session, i, agent, at, seen),
        picks=top,
        questions=questions(session, i, agent, at),
        saved=[x for x in saved if x.zone == agent.ref],
        cannot=agent.deep_name,
        card=zone_feature.card(agent, senior.id, saved, favs),
        favorites=favs,
        next_zones=neighbors(session, senior.id, agent, day, demo),
    )


# ── "찜해 줘" 가 가리키는 방송 ──

_SAVE_TAIL = re.compile(r"\s*(좀|도)?\s*(을|를|은|는)?\s*(찜|저장|담아).*$")


def find_by_title(i: DayInputs, agent: Agent | None, text: str, at: datetime) -> tuple[str, Program | None]:
    """'시골 밥상 찜해 줘' → (찾은 말, 오늘 편성표에서 제목으로 찾은 방송). 그 ZONE 방송 먼저, 아직 안 끝난 것 먼저.
    찾은 말이 비면 제목을 말한 게 아님 ('이거 찜해 줘')."""
    q = _SAVE_TAIL.sub("", " ".join(text.split())).strip(" .,!~")
    q = re.sub(r"^(그거|이거|저거|여기|거기|이 방송|그|저)\s*", "", q).strip()
    if len(q) < 2:
        return "", None
    hits = [p for p in i.programs if q in p.title]
    hits.sort(key=lambda p: (not (agent and agent.topic.matches(p)), p.end <= at, p.start, p.id))
    return q, (hits[0] if hits else None)


def wants_last_answer(text: str) -> bool:
    return _has(text, "방금", "알려 준", "알려준", "말해 준", "말해준", "그 답", "그 얘기")
