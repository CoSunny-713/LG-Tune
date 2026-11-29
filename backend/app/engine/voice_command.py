"""음성 명령 실행 (D73) — POST /api/commands 의 본체.

말 → (가림) 대화 저장 → 해석(voice_parse) → 되묻기·확인 → 실행 → 답 저장.
- 규칙(exclude·pin·skip_today·rest_day·prefer)은 기존 user_rules·평가·set_prefer 를 그대로 쓰고 at 뒤만 다시 짬
- 메모는 기억만 (하루표 직접 안 바뀜). 답하기는 저장된 하루표 + 메모만 읽음 (근거 없으면 말 안 함)
- "방금 거 취소" = 마지막으로 실행된 말의 규칙 끄기 + 그 말에서 나온 메모 근거 빼기
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import (
    ChannelTarget,
    CommandRequest,
    CommandResponse,
    FeedbackRequest,
    ScheduleResponse,
)
from ..models.db import Channel, ConversationTurn, LgContent, Program, Senior, SeniorMemo, UserRule
from . import config
from .memo import NO_MEMORY, answer_from_memory, eul, eun, forget_turn, i_ga, ko_time, remember
from .reason import ieyo
from .service import (
    FeedbackRejected,
    SeniorNotFound,
    make_schedule,
    now_next,
    plan_day_of,
    record_feedback,
    saved_items_response,
    set_prefer,
)
from .voice_parse import Intent, llm_classify, mask, parse

ACTIONS = ("exclude", "pin", "skip_today", "rest_day", "undo", "change_channel", "prefer", "memo")
CONFIRM_ALWAYS = ("exclude", "pin")  # 명세 4절: 확인 질문 있음


@dataclass
class _Out:
    reply: str
    needs_confirm: bool = False
    schedule: ScheduleResponse | None = None
    channel: ChannelTarget | None = None
    memo_ids: list[int] = field(default_factory=list)
    effect: tuple[str, int] | None = None  # ("rule", id) | ("memo", id)


def handle(session: Session, req: CommandRequest, llm: Any = None) -> CommandResponse:
    senior = session.get(Senior, req.senior_id)
    if senior is None:
        raise SeniorNotFound(req.senior_id)
    text, masked = mask(req.text.strip())
    intent = parse(req.text)
    if intent.kind == "chat" and llm is not None:
        intent = llm_classify(req.text, llm, config_timeout()) or intent
    turn = ConversationTurn(
        senior_id=senior.id,
        role="user",
        text=text,
        masked=masked,
        kind=intent.kind,
        confidence=req.confidence,
        at=req.at,
    )
    session.add(turn)
    session.flush()
    out = _run(session, senior, req, intent, turn, text)
    if out.effect and not out.needs_confirm:
        turn.effect_type, turn.effect_id = out.effect
    session.add(
        ConversationTurn(senior_id=senior.id, role="assistant", text=out.reply, kind=intent.kind, at=req.at)
    )
    session.commit()
    return CommandResponse(
        kind=intent.kind,
        reply=out.reply,
        needs_confirm=out.needs_confirm,
        schedule=out.schedule,
        channel=out.channel,
        memo_ids=out.memo_ids,
        turn_id=turn.id,
    )


def config_timeout() -> float:
    from ..settings import settings

    return settings.llm_timeout_s


def _run(session: Session, senior: Senior, req: CommandRequest, it: Intent, turn, text: str) -> _Out:
    if it.kind in ACTIONS and req.confidence < config.VOICE_CONFIRM_BELOW and not req.confirm:
        return _Out(f'"{text}" 이렇게 말씀하셨어요?', needs_confirm=True)
    if it.kind == "question":
        return _answer(session, senior, req)
    if it.kind == "chat":
        return _Out("네, 말씀 잘 들었어요.")
    return HANDLERS[it.kind](session, senior, req, it, turn)


def _again(session: Session, senior: Senior, at: datetime, why: str) -> ScheduleResponse:
    return make_schedule(session, senior.id, plan_day_of(senior, at), reason=f"음성: {why}", now=at)


def _current(session: Session, senior: Senior, req: CommandRequest):
    """'이거' = 요청의 program_id, 없으면 하루표 지금 칸. (Program | LgContent | None)"""
    pid = req.program_id
    if pid is None:
        now = now_next(session, senior.id, req.at).now
        pid = now.program_id if now else None
    if pid is None:
        return None
    return session.get(Program, pid) or session.get(LgContent, pid)


def _target(src) -> tuple[str, str]:
    """(series_key 또는 LG id, 이름)"""
    if isinstance(src, Program):
        return src.series_key, src.title
    return src.id, src.title


def _rule(session: Session, senior: Senior, req: CommandRequest, **kw) -> UserRule:
    r = UserRule(senior_id=senior.id, **kw)
    session.add(r)
    session.flush()
    return r


def _exclude(session, senior, req, it: Intent, turn) -> _Out:
    if it.genre:
        target_type, target, name = "genre", it.genre, it.genre
    else:
        src = _current(session, senior, req)
        if src is None:
            return _Out("지금 보시는 방송을 못 찾았어요.")
        (target, name), target_type = _target(src), "series"
    if not req.confirm:
        return _Out(f"앞으로 {eul(name)} 안 넣을까요?", needs_confirm=True)
    r = _rule(session, senior, req, kind="exclude", target_type=target_type, target=target)
    sched = _again(session, senior, req.at, f"안 볼래 {name}")
    return _Out(f"앞으로 {eun(name)} 안 넣을게요.", schedule=sched, effect=("rule", r.id))


def _pin(session, senior, req, it, turn) -> _Out:
    src = _current(session, senior, req)
    if src is None:
        return _Out("지금 보시는 방송을 못 찾았어요.")
    if not isinstance(src, Program):
        return _Out("LG 콘텐츠는 매일 챙기기가 안 돼요.")
    if not req.confirm:
        return _Out(f"{eul(src.title)} 매일 챙겨 드릴까요?", needs_confirm=True)
    r = _rule(session, senior, req, kind="pin", target_type="series", target=src.series_key)
    sched = _again(session, senior, req.at, f"챙겨 줘 {src.title}")
    return _Out(f"{eul(src.title)} 매일 챙겨 드릴게요.", schedule=sched, effect=("rule", r.id))


def _skip_today(session, senior, req, it, turn) -> _Out:
    src = _current(session, senior, req)
    if src is None:
        return _Out("지금은 하루표 방송이 없어요.")
    try:
        sched = record_feedback(
            session, senior.id, FeedbackRequest(program_id=src.id, action="later", at=req.at)
        )
    except FeedbackRejected:
        return _Out("지금 보시는 건 하루표 방송이 아니라서 뺄 수 없어요.")
    target, _ = _target(src)
    r = session.scalars(
        select(UserRule)
        .where(UserRule.senior_id == senior.id, UserRule.kind == "skip_today", UserRule.target == target)
        .order_by(UserRule.id.desc())
    ).first()
    nxt = next((x for x in sched.items if x.start > req.at), None)
    tail = f" 다음은 {nxt.start:%H:%M} {nxt.title}예요." if nxt else ""
    return _Out(
        f"오늘은 {eul(src.title)} 뺄게요.{tail}", schedule=sched, effect=("rule", r.id) if r else None
    )


def _rest_day(session, senior, req, it, turn) -> _Out:
    day = plan_day_of(senior, req.at)
    r = _rule(
        session,
        senior,
        req,
        kind="rest_day",
        target_type="none",
        date=day.isoformat(),
        from_time=f"{req.at:%H:%M}",
    )
    sched = _again(session, senior, req.at, "그만 볼래")
    return _Out("오늘은 여기까지 할게요. 푹 쉬세요.", schedule=sched, effect=("rule", r.id))


def _prefer(session, senior, req, it: Intent, turn) -> _Out:
    sched = set_prefer(session, senior.id, it.genre, it.from_time, it.to_time, req.at)
    r = session.scalars(
        select(UserRule)
        .where(UserRule.senior_id == senior.id, UserRule.kind == "prefer", UserRule.target == it.genre)
        .order_by(UserRule.id.desc())
    ).first()
    m = remember(
        session,
        senior.id,
        "request",
        {"genre": it.genre, "from_time": it.from_time, "to_time": it.to_time},
        turn.id,
        req.at,
    )
    slot = next((x for x in sched.items if it.genre in (x.reason or "") and x.start >= req.at), None)
    today = f" 오늘은 {ko_time(f'{slot.start:%H:%M}')} {ieyo(slot.title)}." if slot else ""
    return _Out(
        f"{ko_time(it.from_time)}부터 {ko_time(it.to_time)}까지는 {eul(it.genre)} 챙겨 드릴게요.{today}",
        schedule=sched,
        memo_ids=[m.id],
        effect=("rule", r.id),
    )


def _channel(session, senior, req, it: Intent, turn) -> _Out:
    if it.channel_number is not None:
        ch = session.scalars(select(Channel).where(Channel.number == it.channel_number)).first()
    else:
        ch = session.get(Channel, it.channel_id)
    if ch is None:
        return _Out("그 채널은 없어요.")
    return _Out(
        f"{ch.number}번 {ch.name} 틀어 드릴게요.",
        channel=ChannelTarget(channel_id=ch.id, channel_number=ch.number),
    )


def _memo(session, senior, req, it: Intent, turn) -> _Out:
    m = remember(session, senior.id, it.memo_kind, it.slots, turn.id, req.at)
    s = it.slots
    if it.memo_kind == "taste":
        name = s.get("genre") or f"{s.get('cast')} 님"
        reply = (
            f"{eul(name)} 좋아하시는 거 기억해 둘게요."
            if s.get("like", True)
            else f"{eun(name)} 별로시군요. 기억해 둘게요."
        )
    elif it.memo_kind == "routine":
        what = "약 드시는" if s["what"] == "약" else ("주무시는" if s["what"] == "잠" else "식사")
        reply = f"{i_ga(ko_time(s['time']))} {what} 시간이시군요. 기억해 둘게요."
    else:
        reply = f"{s['relation']} 이름이 {s['name']} 씨군요. 기억해 둘게요."
    return _Out(reply, memo_ids=[m.id], effect=("memo", m.id))


def _undo(session, senior, req, it, turn) -> _Out:
    last = session.scalars(
        select(ConversationTurn)
        .where(
            ConversationTurn.senior_id == senior.id,
            ConversationTurn.role == "user",
            ConversationTurn.effect_type.is_not(None),
            ConversationTurn.undone.is_(False),
            ConversationTurn.id != turn.id,
        )
        .order_by(ConversationTurn.id.desc())
    ).first()
    if last is None:
        return _Out("취소할 게 없어요.")
    last.undone = True
    sched = None
    if last.effect_type == "rule":
        r = session.get(UserRule, last.effect_id)
        if r is not None:
            r.active = False
        session.flush()
        sched = _again(session, senior, req.at, "방금 거 취소")
    gone = forget_turn(session, senior.id, last.id)
    if last.effect_type == "memo" and last.effect_id not in gone:
        m = session.get(SeniorMemo, last.effect_id)
        gone += [m.id] if m and m.status == "deleted" else []
    return _Out(f'"{last.text}" 취소했어요.', schedule=sched, memo_ids=gone)


def _answer(session: Session, senior: Senior, req: CommandRequest) -> _Out:
    t = req.text
    if any(w in t for w in ("지금", "다음", "이따", "오늘")) and any(
        w in t for w in ("뭐", "무슨", "몇 시", "몇시", "볼")
    ):
        nn = now_next(session, senior.id, req.at)
        now = (
            f"지금은 {_ch(nn.now)} {nn.now.title} 하고 있어요."
            if nn.now
            else "지금은 하루표 쉬는 시간이에요."
        )
        nxt = f" 다음은 {nn.next.start:%H:%M} {nn.next.title}예요." if nn.next else " 오늘 하루표는 끝났어요."
        return _Out(now + nxt)
    if "언제" in t or "몇 시" in t or "몇시" in t:
        day = plan_day_of(senior, req.at)
        for x in saved_items_response(session, senior.id, day).items:
            words = [w for w in x.title.split() if len(w) >= 2]
            if any(w in t for w in words):
                return _Out(f"{eun(x.title)} {x.start:%H:%M} {_ch(x)}에서 해요.")
    reply, ids = answer_from_memory(session, senior.id, t)
    if reply == NO_MEMORY:
        reply += " 방송 시간은 물어봐 주시면 알려 드려요."
    return _Out(reply, memo_ids=ids)


def _ch(item) -> str:
    return f"{item.channel_number}번 {item.channel_id}" if item.channel_number else item.channel_id


HANDLERS = {
    "exclude": _exclude,
    "pin": _pin,
    "skip_today": _skip_today,
    "rest_day": _rest_day,
    "prefer": _prefer,
    "change_channel": _channel,
    "memo": _memo,
    "undo": _undo,
}
