"""음성 명령 실행 (D74·D79) — POST /api/commands 의 본체.

명령별 실행 함수(HANDLERS)만 둔다. 말 → 단계 흐름(노드·엣지·상태·승인 지점)은 voice_graph.py (D79).
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import (
    AssistantAnswer,
    ChannelTarget,
    CommandRequest,
    FeedbackRequest,
    ScheduleResponse,
    SoundCommand,
    SwitchCommand,
)
from ..models.db import Channel, ConversationTurn, LgContent, Program, Senior, SeniorMemo, UserRule
from . import assistant
from .agents import main_agent, zone_content, zone_special
from .agents.registry import Agent, nav_order, resolve
from .memo import eul, eun, forget_turn, i_ga, ko_time, remember
from .reason import ieyo
from .service import (
    FeedbackRejected,
    ProgramNotFound,
    load_inputs,
    make_schedule,
    now_next,
    plan_day_of,
    record_feedback,
    saved_items_response,
    set_prefer,
)
from .voice_parse import Intent
from .voice_switch import BACK, find_target, label, pause_for_manual, tune_channel, tune_item

ACTIONS = (
    "exclude",
    "pin",
    "skip_today",
    "rest_day",
    "undo",
    "change_channel",
    "prefer",
    "memo",
    "play",
    "back",
    "answer",
    "sound",
    "save",
    "zone",
)
BRANCH = {  # 갈래 이름 (steps 에 보임)
    "play": "전환",
    "change_channel": "전환",
    "back": "전환",
    "zone": "전환",
    "skip_today": "전환",
    "answer": "대답",
    "exclude": "규칙",
    "pin": "규칙",
    "rest_day": "규칙",
    "prefer": "규칙",
    "undo": "규칙",
    "memo": "기억",
    "save": "기억",
    "question": "질문",
    "sound": "소리",
    "chat": "잡담",
}
VIA = {"data": "데이터", "memory": "기억", "llm": "LLM", "none": "모름"}  # steps 표시
CONFIRM_ALWAYS = ("exclude", "pin")  # 명세 4절: 확인 질문 있음


@dataclass
class _Out:
    reply: str
    needs_confirm: bool = False
    schedule: ScheduleResponse | None = None
    channel: ChannelTarget | None = None
    switch: SwitchCommand | None = None
    memo_ids: list[int] = field(default_factory=list)
    effect: tuple[str, int] | None = None  # ("rule", id) | ("memo", id) | ("sound", id)
    zone_move: Any = None  # 옮겨 갈 ZONE (contracts ZoneMove, D85)
    agent: str = ""  # 답한 ZONE 콘텐츠 생성 에이전트 이름 (D84). 비면 총괄
    answer: AssistantAnswer | None = None  # 질문이면 도우미 답 (D82)
    sound: SoundCommand | None = None
    found: assistant.Found | None = None  # needs_llm 이면 그래프가 '답:LLM' 노드로
    sample: bool = False  # 답에 시연용 예시 정보가 들어 있음 — 말에는 안 넣고 응답 칸으로만 (D86)


def _again(session: Session, senior: Senior, at: datetime, why: str) -> ScheduleResponse:
    return make_schedule(session, senior.id, plan_day_of(senior, at), reason=f"음성: {why}", now=at)


def _current(session: Session, senior: Senior, req: CommandRequest):
    """'이거' = 요청의 program_id, 없으면 하루표 지금 칸. (Program | LgContent | None)"""
    pid = req.program_id or req.answer_to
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
    now = next((x for x in sched.items if x.start <= req.at < x.end and x.program_id != src.id), None)
    nxt = next((x for x in sched.items if x.start > req.at), None)
    if now:
        tail, sw = (
            f" 대신 {eul(label(tune_item(now, req.at)))} 틀어 드릴게요.",
            tune_item(now, req.at),
        )
    elif nxt:
        tail, sw = f" 다음은 {nxt.start:%H:%M} {ieyo(nxt.title)}. 그때 바꿔 드릴게요.", tune_item(nxt, req.at)
    else:
        tail, sw = "", None
    return _Out(
        f"오늘은 {eul(src.title)} 뺄게요.{tail}",
        schedule=sched,
        switch=sw,
        effect=("rule", r.id) if r else None,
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
    until = pause_for_manual(session, senior, req.at, ch.id)
    return _Out(
        f"{ch.number}번 {ch.name} 틀어 드릴게요.{_resume(until)}",
        channel=ChannelTarget(channel_id=ch.id, channel_number=ch.number),
        switch=tune_channel(ch, req.at),
    )


def _resume(until) -> str:
    return f" 편성표는 {until:%H:%M}부터 이어서 할게요." if until else ""


def _feedback(session, senior, program_id: str, action: str, at: datetime) -> ScheduleResponse | None:
    try:
        return record_feedback(
            session, senior.id, FeedbackRequest(program_id=program_id, action=action, at=at)
        )
    except (FeedbackRejected, ProgramNotFound):
        return None


def _play(session, senior, req, it: Intent, turn) -> _Out:
    t = it.slots.get("target") or find_target(
        session, senior, req.at, it.query, it.genre
    )  # 필수규칙 단계가 찾아 둠
    if t is None:
        return _Out(f"{it.query or it.genre}, 오늘은 못 찾았어요.")
    if t.switch is None:  # 이따 하는 방송
        tail = " 그때 바꿔 드릴게요." if t.item else ""
        return _Out(
            f"{eun(t.title)} {t.start:%H:%M}에 해요.{tail}",
            switch=tune_item(t.item, req.at) if t.item else None,
        )
    sched = _feedback(session, senior, t.item.program_id, "accept", req.at) if t.item else None
    tail = "" if t.item else _resume(pause_for_manual(session, senior, req.at, t.switch.channel_id))
    return _Out(
        f"{label(t.switch)} 틀어 드릴게요.{tail}",
        schedule=sched,
        switch=t.switch,
    )


def _back(session, senior, req, it, turn) -> _Out:
    """헬프 = 마이모드가 바꾼 채널을 되돌림. 지금 칸이 하루표 칸이면 '됐다'(help_cancel)로 기록."""
    now = now_next(session, senior.id, req.at).now
    sched = _feedback(session, senior, now.program_id, "no", req.at) if now else None
    return _Out("원래 보시던 채널로 돌려 드릴게요.", schedule=sched, switch=BACK)


def _answer_slot(session, senior, req, it: Intent, turn) -> _Out:
    """전환 물음에 대한 대답. yes = 수락하고 바꿈 / later = 오늘만 빼기(skip_today 와 같음) / no = 안 바꿈(헬프)."""
    day = plan_day_of(senior, req.at)
    item = next(
        (x for x in saved_items_response(session, senior.id, day).items if x.program_id == req.answer_to),
        None,
    )
    if item is None:
        return _Out("그 방송은 오늘 하루표에 없어요.")
    ans = it.slots["answer"]
    if ans == "later":
        return _skip_today(session, senior, req, it, turn)
    if ans == "no":
        sched = _feedback(session, senior, item.program_id, "no", req.at)
        return _Out("네, 안 바꿀게요.", schedule=sched, switch=BACK if item.start <= req.at else None)
    sched = _feedback(session, senior, item.program_id, "accept", req.at)
    sw = tune_item(item, req.at)
    if item.start <= req.at:
        return _Out(f"{label(sw)} 틀어 드릴게요.", schedule=sched, switch=sw)
    return _Out(f"{item.start:%H:%M}에 {item.title} 틀어 드릴게요.", schedule=sched, switch=sw)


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
    if last.effect_type == "sound":
        reply, cmd, _ = assistant.sound_apply(session, senior.id, "restore")
        return _Out(reply, sound=cmd)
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


def _agent(it: Intent) -> Agent | None:
    """총괄(그래프 '갈래' 노드, agents/main_agent.route)이 정해 준 ZONE. 없으면 총괄이 직접 답함."""
    return it.slots.get("zone_agent")


def _question(session, senior, req, it, turn) -> _Out:
    """질문 갈래 = AI 시청 도우미 (D82). 편성표 → 기억 순으로 답하고, 둘 다 안 되면 found.needs_llm.
    총괄이 ZONE 으로 보낸 말이면 그 ZONE 콘텐츠 생성 에이전트 가 ZONE 편성표·찜으로 먼저 답함 (D84)."""
    agent = _agent(it)
    f = None
    if agent:
        now = now_next(session, senior.id, req.at).now
        watching = req.program_id or (now.program_id if now else None)
        f = zone_content.answer(session, senior, agent, req.text, req.at, watching)
    if f is None:
        f = assistant.answer(session, senior, req.text, req.at, req.program_id)
        if agent and f.needs_llm:  # LLM 까지 가게 되면 그 ZONE 방송 줄만 덧붙임
            i = load_inputs(session, senior.id, plan_day_of(senior, req.at))
            f.extra = zone_content.context_lines(session, i, agent, req.at)
    return _Out(
        f.answer.text, memo_ids=f.memo_ids, answer=f.answer, found=f, agent=agent.name if agent else ""
    )


def _save(session, senior, req, it, turn) -> _Out:
    """찜 (D84): 지금 방송 · 제목으로 말한 방송 · 방금 도우미가 알려 준 답. 대화 기억에 한 줄, 하루표는 안 바꿈."""
    agent = _agent(it)
    who, ref = (agent.name, agent.ref) if agent else ("", None)
    if zone_content.wants_last_answer(req.text):
        hit = zone_content.save_last_answer(session, senior.id, req.at, ref, turn.id)
        if hit is None:
            return _Out("찜할 답이 없어요. 궁금한 걸 먼저 물어봐 주세요.", agent=who)
        m, new = hit
        reply = "방금 알려 드린 걸 찜해 뒀어요." if new else "이미 찜해 두신 내용이에요."
        return _Out(reply, memo_ids=[m.id], effect=("memo", m.id) if new else None, agent=who)
    i = load_inputs(session, senior.id, plan_day_of(senior, req.at))
    q, item = zone_content.find_by_title(i, agent, req.text, req.at)
    if q and item is None:
        return _Out(f"오늘 편성표에서 '{q}' 방송을 못 찾았어요.", agent=who)
    if item is None:
        info = assistant.current(session, senior, req.at, req.program_id)
        item = info and (session.get(Program, info.program_id) or session.get(LgContent, info.program_id))
    if item is None:
        return _Out("지금은 찜할 방송이 없어요.", agent=who)
    m, new = zone_content.save_program(session, senior.id, item, req.at, ref, turn.id)
    if not new:
        return _Out(f"{eun(item.title)} 이미 찜해 두신 방송이에요.", memo_ids=[m.id], agent=who)
    home = resolve(session, senior.id, m.slots["zone"]) if m.slots["zone"] else None
    where = f"{home.zone_label}에 " if home else ""
    extra, fake = "", False
    if home and home.special in (
        "place",
        "dish",
        "sport",
    ):  # 여행지·요리·종목도 같이 적어 둠 (있을 때만, D85)
        what = zone_special.KIND_NAME[home.special]
        tag = next((t for t in m.slots.get("tags", []) if t["kind"] == home.special), None)
        if tag:
            fake = tag["source"] == "sample"
            extra = f" {what}는 {zone_special.ro(tag['name'])} 적어 뒀어요."
        elif home.special == "place":
            extra = f" {what}는 방송 정보에 없어서 방송만 찜했어요."
    return _Out(
        f"{eul(item.title)} {where}찜해 뒀어요.{extra} '찜한 거 뭐 있어' 하시면 다시 알려 드려요.",
        memo_ids=[m.id],
        effect=("memo", m.id),
        agent=who,
        sample=fake,
    )


def _zone(session, senior, req, it: Intent, turn) -> _Out:
    """ZONE 이동 (D85) — 채널 돌리듯 다음·이전·이름으로. 그 ZONE 편성표를 내줄 뿐 하루표·자동 편성은 안 바꿈."""
    i = load_inputs(session, senior.id, plan_day_of(senior, req.at))
    move = main_agent.move(session, i, req.at, req.zone, it.slots.get("dir"), req.text)
    if move is None:
        names = ", ".join(a.zone_name for a in nav_order(session, senior.id))
        return _Out(f"어느 ZONE 으로 갈까요? {names} ZONE 이 있어요.")
    now = f" 지금은 {_ch_title(move.now)} 하고 있어요." if move.now else ""
    empty = f" {move.schedule.empty_reason}" if not move.schedule.items and move.schedule.empty_reason else ""
    head = "추천 편성표예요." if move.kind == "recommend" else f"{move.zone_name} ZONE 이에요."
    return _Out(f"{head}{now}{empty}", zone_move=move)


def _ch_title(x) -> str:
    return zone_special.spot(x.channel_id, x.channel_number, x.title)


def _sound(session, senior, req, it: Intent, turn) -> _Out:
    reply, cmd, row_id = assistant.sound_apply(session, senior.id, it.slots["op"])
    undoable = cmd is not None and cmd.action == "set"
    return _Out(reply, sound=cmd, effect=("sound", row_id) if undoable else None)


def _chat(session, senior, req, it: Intent, turn) -> _Out:
    if it.slots.get("ask_when"):
        g = it.slots["ask_when"]
        return _Out(f"{eul(g)} 언제 넣어 드릴까요? '저녁엔 {g}'처럼 말씀해 주세요.")
    return _Out(assistant.CHANGE_HELP if it.slots.get("help") else "네, 말씀 잘 들었어요.")


HANDLERS = {
    "exclude": _exclude,
    "pin": _pin,
    "skip_today": _skip_today,
    "rest_day": _rest_day,
    "prefer": _prefer,
    "change_channel": _channel,
    "memo": _memo,
    "undo": _undo,
    "play": _play,
    "back": _back,
    "answer": _answer_slot,
    "question": _question,
    "save": _save,
    "zone": _zone,
    "sound": _sound,
    "chat": _chat,
}
