"""목소리로 채널 전환 (D79). 설계: 설계/음성_전환_설계.md (프로젝트 폴더)

엔진은 '무엇으로·언제 바꿀지'(SwitchCommand)까지만 정한다. 실제로 바꾸는 손은 TV(C):
broadcast = 셋톱이면 IR 블래스터로 채널 번호 · 안테나면 TV 직접 / lg_channel·vod = TV 앱.
셋톱 자동 전환 가능 여부는 미확인 → 시연은 시뮬레이션.

- switch_prompt: TV 가 1분마다 물어봄 → 그날 첫 물음 '편성표대로 볼까요?' 또는 칸 시작 예고
- find_target: "가요무대 틀어 줘" → 하루표 칸 > 지금 방송 > 오늘 이따 방송 > LG 콘텐츠 순으로 찾음
- guard: 직접 말한 전환도 잘 시간·식사·약 시간·'그만 볼래' 뒤면 한 번 더 물음 (필수 규칙은 자동 편성에만이 아님)
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import ScheduleItem, SwitchCommand, SwitchPrompt
from ..models.db import Channel, LgContent, Program, Senior, UserRule, WatchLog
from . import config
from .breaks import in_break, parse_breaks
from .memo import eun
from .planner import wake_and_sleep
from .reason import ieyo
from .rules import rest_moment
from .service import now_next, plan_day_of, saved_items_response


def route_of(channel_id: str) -> str:
    if channel_id == "LG채널":
        return "lg_channel"
    if channel_id == "LG VOD":
        return "vod"
    return "broadcast"


def tune_item(item: ScheduleItem, at: datetime) -> SwitchCommand:
    return SwitchCommand(
        action="tune",
        route=route_of(item.channel_id),
        channel_id=item.channel_id,
        channel_number=item.channel_number,
        program_id=item.program_id,
        title=item.title,
        when=max(at, item.start),
    )


def tune_program(session: Session, p: Program, at: datetime) -> SwitchCommand:
    ch = session.get(Channel, p.channel_id)
    return SwitchCommand(
        action="tune",
        route="broadcast",
        channel_id=p.channel_id,
        channel_number=ch.number if ch else None,
        program_id=p.id,
        title=p.title,
        when=max(at, p.start),
    )


def tune_lg(c: LgContent, at: datetime) -> SwitchCommand:
    return SwitchCommand(
        action="tune",
        route=route_of(c.source),
        channel_id=c.source,
        program_id=c.id,
        title=c.title,
        when=at,
    )


def tune_channel(ch: Channel, at: datetime) -> SwitchCommand:
    return SwitchCommand(
        action="tune", route="broadcast", channel_id=ch.id, channel_number=ch.number, when=at
    )


BACK = SwitchCommand(action="back")


def where(sw: SwitchCommand) -> str:
    """'9번 KBS1' · 'LG채널' · 'LG VOD'"""
    if sw.route == "broadcast" and sw.channel_number is not None:
        return f"{sw.channel_number}번 {sw.channel_id}"
    return sw.channel_id or ""


def label(sw: SwitchCommand) -> str:
    """'9번 KBS1 어르신 노래교실' · 'LG VOD 사극 명장면' (제목에 이미 LG VOD 가 붙어 있으면 한 번만)."""
    w, t = where(sw), sw.title or ""
    return t if t.startswith(w) else f"{w} {t}".strip()


# ── 필수 규칙 (직접 말한 전환에도) ──


def guard(session: Session, senior: Senior, at: datetime) -> str | None:
    """지금 TV 를 켜 두지 않기로 한 때면 이유 한 마디. 괜찮으면 None.
    하루 상한은 '엔진이 얼마나 채울지'라서 어르신이 직접 말한 전환은 막지 않음 (D79)."""
    day = plan_day_of(senior, at)
    wake, sleep = wake_and_sleep(senior, day)
    if not (wake <= at < sleep):
        return "주무실 시간이에요"
    if in_break(at, parse_breaks(senior)):
        return "식사·약 드실 시간이에요"
    rests = session.scalars(
        select(UserRule.from_time).where(
            UserRule.senior_id == senior.id,
            UserRule.kind == "rest_day",
            UserRule.active.is_(True),
            UserRule.date == day.isoformat(),
        )
    )
    moments = [m for m in (rest_moment(day, t, senior.wake_time) for t in rests if t) if m is not None]
    if moments and at >= min(moments):
        return "오늘은 그만 보신다고 하셨어요"
    return None


# ── 제목·장르로 찾기 ──


def _compact(s: str) -> str:
    return re.sub(r"[\s\-·:,.!?~'\"()\[\]]", "", s.lower())


def _hit(query: str, title: str) -> bool:
    q, t = _compact(query), _compact(title)
    return len(q) >= 2 and (q in t or (len(t) >= 2 and t in q))


@dataclass
class Target:
    switch: SwitchCommand | None  # None = 지금은 안 함 (이따 방송)
    title: str
    start: datetime | None = None
    item: ScheduleItem | None = None  # 하루표 칸이면


def find_target(session: Session, senior: Senior, at: datetime, query: str, genre: str) -> Target | None:
    """하루표 칸(지금 > 이따) > 지금 방송 > 오늘 이따 방송 > LG 콘텐츠. 제목이 안 맞으면 장르로 (지금 칸·지금 방송만)."""
    day = plan_day_of(senior, at)
    items = [x for x in saved_items_response(session, senior.id, day).items if x.end > at]
    _, sleep = wake_and_sleep(senior, day)
    airing = list(
        session.scalars(
            select(Program).where(Program.start <= at, Program.end > at).order_by(Program.channel_id)
        )
    )
    later = list(
        session.scalars(
            select(Program).where(Program.start > at, Program.start < sleep).order_by(Program.start)
        )
    )
    lgs = list(session.scalars(select(LgContent).order_by(LgContent.id)))

    def by(match) -> Target | None:
        for x in items:
            if match(x.title, [x.reason]):
                return Target(tune_item(x, at) if x.start <= at else None, x.title, x.start, x)
        for p in airing:
            if match(p.title, list(p.genres or [p.genre])):
                return Target(tune_program(session, p, at), p.title, p.start)
        return None

    if query:
        t = by(lambda title, _g: _hit(query, title))
        if t:
            return t
        p = next((p for p in later if _hit(query, p.title)), None)
        if p:
            return Target(None, p.title, p.start)
        c = next((c for c in lgs if _hit(query, c.title)), None)
        if c:
            return Target(tune_lg(c, at), c.title, at)
    if genre:
        now_items = [x for x in items if x.start <= at]
        for x in now_items:
            src = session.get(Program, x.program_id) or session.get(LgContent, x.program_id)
            gs = list(getattr(src, "genres", None) or [src.genre]) if src else []
            if genre in gs:
                return Target(tune_item(x, at), x.title, x.start, x)
        p = next((p for p in airing if genre in (p.genres or [p.genre])), None)
        if p:
            return Target(tune_program(session, p, at), p.title, p.start)
        c = next((c for c in lgs if c.genre == genre), None)
        if c:
            return Target(tune_lg(c, at), c.title, at)
    return None


# ── 전환 물음 (TV 가 1분마다) ──


def _logs_today(session: Session, senior: Senior, at: datetime) -> list[WatchLog]:
    day = plan_day_of(senior, at)
    wake, sleep = wake_and_sleep(senior, day)
    return list(
        session.scalars(
            select(WatchLog).where(
                WatchLog.senior_id == senior.id,
                WatchLog.how_started == "plan",
                WatchLog.started_at >= wake,
                WatchLog.started_at < sleep,
            )
        )
    )


def _series(session: Session, program_id: str) -> str:
    p = session.get(Program, program_id)
    return p.series_key if p else program_id


def switch_prompt(session: Session, senior: Senior, at: datetime) -> SwitchPrompt:
    """그날 첫 물음(start) → 칸 시작 예고(slot) → 없음(none).
    - start: 그날 하루표 반응이 하나도 없을 때. 지금 칸(없으면 다음 칸)에 대해 '편성표대로 볼까요?'
    - slot: 시작 SWITCH_NOTICE_MIN 분 전 ~ 시작 뒤 SWITCH_LATE_MIN 분, 앞 칸과 채널이 달라 바꿔야 하는 칸, 아직 반응 없음
    - mode: 그날 수락(accept)이 하나라도 있으면 auto (대답 없으면 TV 가 when 에 바꿈), 아니면 ask"""
    logs = _logs_today(session, senior, at)
    mode = "auto" if any(w.feedback == "none" for w in logs) else "ask"
    none = SwitchPrompt(senior_id=senior.id, at=at, kind="none", mode=mode)
    nn = now_next(session, senior.id, at)
    if not logs:
        first = nn.now or nn.next
        if first is None:
            return none
        sw = tune_item(first, at)
        what = f"지금은 {ieyo(label(sw))}" if nn.now else f"첫 방송은 {first.start:%H:%M} {ieyo(first.title)}"
        return SwitchPrompt(
            senior_id=senior.id,
            at=at,
            kind="start",
            mode=mode,
            text=f"오늘 편성표대로 볼까요? {what}.",
            program_id=first.program_id,
            switch=sw,
        )
    answered = {w.series_key for w in logs}
    day = plan_day_of(senior, at)
    items = saved_items_response(session, senior.id, day).items
    notice, late = timedelta(minutes=config.SWITCH_NOTICE_MIN), timedelta(minutes=config.SWITCH_LATE_MIN)
    for i, x in enumerate(items):
        if not (x.start - notice <= at < min(x.start + late, x.end)):
            continue
        prev = items[i - 1] if i else None
        if prev and prev.end == x.start and prev.channel_id == x.channel_id:
            continue  # 같은 채널에서 이어짐 → 안 바꿔도 됨
        if _series(session, x.program_id) in answered:
            continue
        sw = tune_item(x, at)
        if mode == "auto":
            lead = "시작했어요" if x.start <= at else f"{x.start:%H:%M}에 시작해요"
            text = f"{eun(x.title)} {lead}. {where(sw)}로 바꿔 드릴게요."
        else:
            text = f"{x.title} 할 시간이에요. {where(sw)} 틀까요?"
        return SwitchPrompt(
            senior_id=senior.id, at=at, kind="slot", mode=mode, text=text, program_id=x.program_id, switch=sw
        )
    return none
