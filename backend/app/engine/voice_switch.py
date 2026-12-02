"""목소리로 채널 전환 (D79). 설계: 설계/음성_전환_설계.md (프로젝트 폴더)

엔진은 '무엇으로·언제 바꿀지'(SwitchCommand)까지만 정한다. 실제로 바꾸는 손은 TV(C):
broadcast = 셋톱이면 IR 블래스터로 채널 번호 · 안테나면 TV 직접 / lg_channel·vod = TV 앱.
셋톱 자동 전환 가능 여부는 미확인 → 시연은 시뮬레이션.

- switch_prompt: TV 가 1분마다 부름 → 켜면 지금 칸 바로(on) · 칸 바뀔 때 글자 띠 10초(slot). 묻지 않음 (11/30 기획 최종 방향)
- pause_for_manual: 직접 채널을 바꾸면 그 방송 끝난 뒤 다음 칸까지 자동 편성 멈춤 (싫어함으로 학습 X, 시청 기록은 남김)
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
from . import switch_state as SS
from .breaks import in_break, parse_breaks
from .memo import eul
from .planner import wake_and_sleep
from .reason import ieyo
from .rules import rest_moment
from .service import make_schedule, plan_day_of, saved_items_response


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


def pause_for_manual(
    session: Session, senior: Senior, at: datetime, channel_id: str | None
) -> datetime | None:
    """직접 고른 채널 → 그 채널에서 지금 하는 방송이 끝난 뒤 첫 칸 시작까지 자동 편성 멈춤 (D79, 기준은 내 판단:
    '직접 고른 방송이 끝나는 다음 칸 경계'). 평가는 안 남김 (싫어함으로 학습 X). 직접 튼 방송은 시청 기록(chosen)으로
    남김 — 머문 시간이 관심도 (D89). 멈춘 끝 시각을 돌려줌."""
    day = plan_day_of(senior, at)
    _, sleep = wake_and_sleep(senior, day)
    prog = (
        session.scalars(
            select(Program).where(Program.channel_id == channel_id, Program.start <= at, Program.end > at)
        ).first()
        if channel_id
        else None
    )
    ends = prog.end if prog else at
    items = saved_items_response(session, senior.id, day).items
    nxt = next((x.start for x in items if x.start >= ends), None)
    until = min(nxt or sleep, sleep)
    same = _manual_log(session, senior, day, at, channel_id)
    if same is None:
        _close_manual_logs(session, senior, day, at, "channel_change")
        if prog is not None:
            genres = list(prog.genres or [prog.genre])
            session.add(
                WatchLog(  # 끝까지 본 것으로 적어 두고, 먼저 떠나면(채널 바꿈·껐다 켬) 그때 줄임
                    senior_id=senior.id,
                    channel_id=prog.channel_id,
                    series_key=prog.series_key,
                    genre=genres[0],
                    genres=genres,
                    cast=list(prog.cast or []),
                    started_at=at,
                    watched_min=(prog.end - at).total_seconds() / 60,
                    feedback="none",
                    how_started="chosen",
                    cancelled=False,
                    end_reason="completed",
                )
            )
    for r in _pauses(session, senior, day):
        r.active = False  # 새로 고른 게 앞의 멈춤을 대신함
    session.add(
        UserRule(
            senior_id=senior.id,
            kind="manual_pause",
            target_type="none",
            target=channel_id or "",
            date=day.isoformat(),
            from_time=f"{at:%H:%M}",
            to_time=f"{until:%H:%M}",
        )
    )
    session.flush()
    return until


def _open_manual_logs(session: Session, senior: Senior, day, at: datetime) -> list[WatchLog]:
    """직접 튼 방송의 시청 기록 중 at 에 아직 보고 있는 것으로 적혀 있는 것 (멈춤 규칙의 채널·시작 분으로 찾음)."""
    out = []
    for r in _pauses(session, senior, day):
        a = rest_moment(day, r.from_time, senior.wake_time)
        if a is None or not r.target:
            continue
        for w in session.scalars(
            select(WatchLog).where(
                WatchLog.senior_id == senior.id,
                WatchLog.how_started == "chosen",
                WatchLog.channel_id == r.target,
                WatchLog.started_at >= a,
                WatchLog.started_at < a + timedelta(minutes=1),
            )
        ):
            if w.started_at <= at < w.started_at + timedelta(minutes=w.watched_min):
                out.append(w)
    return out


def _manual_log(
    session: Session, senior: Senior, day, at: datetime, channel_id: str | None
) -> WatchLog | None:
    """같은 채널을 또 고른 경우 — 보고 있던 기록을 그대로 둠."""
    return next((w for w in _open_manual_logs(session, senior, day, at) if w.channel_id == channel_id), None)


def _close_manual_logs(session: Session, senior: Senior, day, at: datetime, reason: str) -> None:
    """직접 튼 방송을 at 에 떠남 → 본 시간을 거기까지로 줄임. 5분 미만이면 취향 계산이 알아서 무시."""
    for w in _open_manual_logs(session, senior, day, at):
        w.watched_min = (at - w.started_at).total_seconds() / 60
        w.end_reason = reason


def _pauses(session: Session, senior: Senior, day) -> list[UserRule]:
    return list(
        session.scalars(
            select(UserRule).where(
                UserRule.senior_id == senior.id,
                UserRule.kind == "manual_pause",
                UserRule.active.is_(True),
                UserRule.date == day.isoformat(),
            )
        )
    )


def paused_until(session: Session, senior: Senior, at: datetime) -> datetime | None:
    day = plan_day_of(senior, at)
    for r in _pauses(session, senior, day):
        a, b = rest_moment(day, r.from_time, senior.wake_time), rest_moment(day, r.to_time, senior.wake_time)
        if a is not None and b is not None and a <= at < b:
            return b
    return None


def _valid(session: Session, items: list[ScheduleItem]) -> list[ScheduleItem]:
    return [x for x in items if SS.still_airs(session, x)]


def switch_prompt(
    session: Session,
    senior: Senior,
    at: datetime,
    power_on: bool = False,
    voice: bool = False,
    *,
    current_channel: str | None = None,
    panel_open: bool = False,
    resume: bool = False,
    zone: str | None = None,
    zone_items: list[ScheduleItem] | None = None,
) -> SwitchPrompt:
    """물어보지 않고 편성표대로 (11/30 기획 최종 방향).
    - on (TV 켬): 지금 칸 바로 재생. 앞의 '직접 고름' 멈춤은 풂
    - slot: 칸 시작 SWITCH_NOTICE_MIN 분 전 ~ 시작 뒤 SWITCH_LATE_MIN 분, 앞 칸과 채널이 달라 바꿔야 하는 칸, 아직 반응 없음
    - 직접 고른 방송을 보는 중(멈춤)이면 none + paused_until

    예외 (D90): 지난 칸을 몰아서 내지 않고 **지금 유효한 한 칸**만 본다.
    - 낼 때마다 지금 편성으로 다시 봄 (결방·시간 변경이면 안 냄, 아직 시작 안 한 칸이 바뀌었으면 남은 구간을 한 번 다시 짬)
    - 같은 전환은 같은 switch_id, 이미 보냈거나(sent) 끝난(confirmed·failed·unknown) 전환은 다시 안 냄
    - current_channel(TV 가 알려 준 실제 채널)이 목표 채널이면 안 바꿈
    - panel_open: 더 보기·질문·편성표가 열려 있으면 미룸. 닫을 때 resume=true 로 한 번 → 지금 칸만 다시 봄 (창 밖이어도)
    - zone: 그 ZONE 편성표(zone_items)만 봄 — ZONE 안에서는 하루표 칸이 전환을 내지 않음"""
    scope = zone or SS.PLAN
    base = {
        "senior_id": senior.id,
        "at": at,
        "voice": voice,
        "show_sec": config.SWITCH_BANNER_SEC,
        "zone": zone,
    }
    day = plan_day_of(senior, at)
    SS.see(session, senior.id, current_channel, at)

    def lineup() -> list[ScheduleItem]:
        if zone is not None:
            return _valid(session, zone_items or [])
        return _valid(session, saved_items_response(session, senior.id, day).items)

    if power_on:
        _close_manual_logs(
            session, senior, day, at, "power_off"
        )  # 껐다 켬: 직접 튼 방송은 길어야 지금까지 봄
        for r in _pauses(session, senior, day):
            r.active = False
        items = lineup()
        now = next((x for x in items if x.start <= at < x.end), None)
        if now is None:
            nxt = next((x for x in items if x.start > at), None)
            text = f"다음은 {nxt.start:%H:%M} {ieyo(nxt.title)}." if nxt else "오늘 편성표는 끝났어요."
            session.commit()
            return SwitchPrompt(kind="on", text=text, **base)
        sw = SS.request(session, senior.id, tune_item(now, at), SS.id_of(scope, now), at, fresh=True)
        session.commit()
        return SwitchPrompt(
            kind="on",
            text=f"편성표대로 {eul(label(sw))} 틀어요.",
            program_id=now.program_id,
            switch=sw,
            status=SS.status_of(session, senior.id, sw.switch_id, at),
            **base,
        )
    if panel_open:
        session.commit()
        return SwitchPrompt(kind="none", hold="panel_open", **base)
    until = paused_until(session, senior, at)
    if until is not None:
        session.commit()
        return SwitchPrompt(kind="none", paused_until=until, hold="manual", **base)
    changed = False
    if zone is None and SS.stale_ahead(session, senior.id, day.isoformat(), at):
        make_schedule(session, senior.id, day, reason="편성 변경", now=at)  # 지금 칸은 두고 뒤만
        changed = True
    answered = {w.series_key for w in _logs_today(session, senior, at)}
    saved = (zone_items or []) if zone is not None else saved_items_response(session, senior.id, day).items
    items = _valid(session, saved)
    changed = changed or any(x.end > at for x in saved if x not in items)  # 지난 칸은 안 따짐
    notice, late = timedelta(minutes=config.SWITCH_NOTICE_MIN), timedelta(minutes=config.SWITCH_LATE_MIN)
    out = None
    for i, x in enumerate(items):
        if resume:
            if not (x.start <= at < x.end):
                continue
        elif not (x.start - notice <= at < min(x.start + late, x.end)):
            continue
        prev = items[i - 1] if i else None
        if not resume and prev and prev.end == x.start and prev.channel_id == x.channel_id:
            continue  # 같은 채널에서 이어짐 → 안 바꿔도 됨
        if _series(session, x.program_id) in answered:
            continue
        sid = SS.id_of(scope, x)
        status = SS.status_of(session, senior.id, sid, at)
        if status in SS.DONE:
            hold = None if status == "confirmed" else status
            out = SwitchPrompt(
                kind="none",
                hold=hold,
                status=status,
                program_id=x.program_id,
                text=SS.SAY.get(status, ""),
                **base,
            )
            break
        if current_channel == x.channel_id:  # 이미 그 채널 → 다시 안 바꿈 (TV 가 알려 준 채널만 믿음)
            out = SwitchPrompt(kind="none", hold="same_channel", program_id=x.program_id, **base)
            break
        sw = SS.request(session, senior.id, tune_item(x, at), sid, at)
        head = "이제" if resume else "곧"
        text = f"{head} {where(sw)} {eul(x.title)} 틀어요. 싫으시면 '싫어'라고 하세요."
        if sw.route != "broadcast":
            text = f"{head} {eul(label(sw))} 틀어요. 싫으시면 '싫어'라고 하세요."
        out = SwitchPrompt(
            kind="slot", text=text, program_id=x.program_id, switch=sw, status="requested", **base
        )
        break
    session.commit()
    return out or SwitchPrompt(kind="none", hold="changed" if changed else None, **base)
