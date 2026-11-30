"""AI 시청 도우미 · 소리 설정 (D82, 피그마 16·17·18·21). 음성 실행 그래프(voice_graph)의 '질문'·'소리' 갈래가 부름.

답하는 순서 (앞에서 답이 나오면 뒤로 안 감):
| 1 | 편성표 (data)  | 지금 방송의 끝나는 시각·남은 시간·출연자·제목·채널·다음 방송·또 하는 날 — 네트워크 0 |
| 2 | 기억 (memory)  | 어르신이 말해 준 것 (memo.answer_from_memory, 근거 날짜 붙임) |
| 3 | LLM (llm)      | 위 둘로 안 될 때만, 도우미가 켜져 있을 때만. 편성표 정보만 주고 그 안에서만 답하게 함 (그래프 '답:LLM' 노드) |
| 4 | 모름 (none)    | "확인할 수 없어요" — 지어내지 않음 |

추천 질문(피그마 17)은 1번으로 답이 나오는 것만 내줌 → 눌렀는데 "모른다"가 나오는 막다른 질문이 없음.
소리 설정(피그마 21)은 '무엇을 얼마로'까지만 정하고 실제 조정은 TV(C). 직전 값 1개를 기억해 되돌리기.
"""

import asyncio
import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import (
    AssistantAnswer,
    AssistantQuestions,
    AssistantSettings,
    ChangeExample,
    ChangePrompt,
    RelatedItem,
    SoundCommand,
    SoundState,
)
from ..models.db import Channel, LgContent, Program, Senior, SeniorSetting
from . import config
from .memo import NO_MEMORY, answer_from_memory, eul, eun, ko_time
from .planner import wake_and_sleep
from .reason import ieyo
from .service import now_next, plan_day_of, saved_items_response
from .voice_parse import RELATIONS

UNKNOWN = "그건 제가 가진 방송 정보로는 확인할 수 없어요."
Q_END, Q_CAST, Q_NEXT, Q_AGAIN, Q_NOW = (
    "이거 언제 끝나?",
    "누가 나와?",
    "다음에 뭐 해?",
    "이거 또 언제 해?",
    "지금 뭐 해?",
)

# ── 설정 저장 (senior_settings: key → value) ──


def _row(session: Session, senior_id: str, key: str) -> SeniorSetting | None:
    return session.scalars(
        select(SeniorSetting).where(SeniorSetting.senior_id == senior_id, SeniorSetting.key == key)
    ).first()


def _load(session: Session, senior_id: str, key: str, default: dict[str, Any]) -> dict[str, Any]:
    row = _row(session, senior_id, key)
    return {**default, **(row.value if row else {})}


def _save(session: Session, senior_id: str, key: str, value: dict[str, Any]) -> SeniorSetting:
    row = _row(session, senior_id, key)
    if row is None:
        row = SeniorSetting(senior_id=senior_id, key=key)
        session.add(row)
    row.value = dict(value)  # 새 dict 로 넣어야 JSON 칸이 바뀐 걸 앎
    session.flush()
    return row


def settings_of(session: Session, senior_id: str) -> AssistantSettings:
    v = _load(session, senior_id, "assistant", {"enabled": True, "level": config.ASSISTANT_DEFAULT_LEVEL})
    on, level = bool(v["enabled"]), v["level"]
    return AssistantSettings(
        senior_id=senior_id,
        enabled=on,
        level=level,
        announce_next=on and level in ("mid", "high"),
        suggest=on and level == "high",
    )


def save_settings(
    session: Session, senior_id: str, enabled: bool | None, level: str | None
) -> AssistantSettings:
    cur = settings_of(session, senior_id)
    _save(
        session,
        senior_id,
        "assistant",
        {
            "enabled": cur.enabled if enabled is None else enabled,
            "level": cur.level if level is None else level,
        },
    )
    session.commit()
    return settings_of(session, senior_id)


# ── 지금 방송 정보 ──


@dataclass
class Info:
    program_id: str
    title: str
    channel_id: str
    channel_number: int | None
    genre: str
    cast: list[str]
    start: datetime | None
    end: datetime | None
    series_key: str = ""  # 방송(Program)일 때만
    episode: str | None = None
    is_new: bool = False
    is_live: bool = False

    @property
    def where(self) -> str:
        return f"{self.channel_number}번 {self.channel_id}" if self.channel_number else self.channel_id


def current(session: Session, senior: Senior, at: datetime, program_id: str | None = None) -> Info | None:
    """'이거' = 화면이 알려 준 program_id, 없으면 하루표 지금 칸."""
    item = None
    if program_id is None:
        item = now_next(session, senior.id, at).now
        if item is None:
            return None
        program_id = item.program_id
    p = session.get(Program, program_id)
    if p is not None:
        ch = session.get(Channel, p.channel_id)
        return Info(
            p.id,
            p.title,
            p.channel_id,
            ch.number if ch else None,
            p.genre,
            list(p.cast or []),
            p.start,
            p.end,
            p.series_key,
            p.episode,
            p.is_new,
            p.is_live,
        )
    c = session.get(LgContent, program_id)
    if c is None:
        return None
    if item is None:  # LG 콘텐츠는 시작·끝이 하루표 칸에만 있음
        day = plan_day_of(senior, at)
        item = next(
            (x for x in saved_items_response(session, senior.id, day).items if x.program_id == c.id), None
        )
    return Info(
        c.id,
        c.title,
        c.source,
        None,
        c.genre,
        list(c.cast or []),
        item.start if item else None,
        item.end if item else None,
    )


def _day_word(at: datetime, when: datetime) -> str:
    d = (when.date() - at.date()).days
    return "오늘" if d == 0 else ("내일" if d == 1 else f"{when.month}월 {when.day}일")


def _again(session: Session, info: Info) -> Program | None:
    if not info.series_key or info.end is None:
        return None
    return session.scalars(
        select(Program)
        .where(Program.series_key == info.series_key, Program.start >= info.end)
        .order_by(Program.start)
    ).first()


def related(session: Session, senior: Senior, at: datetime, info: Info | None) -> list[RelatedItem]:
    """오늘 이따 하는 방송 중 같은 출연자 > 같은 장르 (같은 시리즈·채널 번호 없는 방송 제외). 최대 2개."""
    if info is None:
        return []
    _, sleep = wake_and_sleep(senior, plan_day_of(senior, at))
    numbers = {c.id: c.number for c in session.scalars(select(Channel))}
    rows = session.scalars(
        select(Program).where(Program.start > at, Program.start < sleep).order_by(Program.start, Program.id)
    )
    by_cast, by_genre, seen = [], [], {info.series_key}
    for p in rows:
        if p.series_key in seen or numbers.get(p.channel_id) is None:
            continue
        shared = [c for c in (p.cast or []) if c in info.cast]
        if shared:
            why, bucket = f"{shared[0]} 님이 나와요", by_cast
        elif info.genre and info.genre in (p.genres or [p.genre]):
            why, bucket = f"같은 {ieyo(info.genre + ' 방송')}", by_genre
        else:
            continue
        seen.add(p.series_key)
        bucket.append(
            RelatedItem(
                program_id=p.id,
                title=p.title,
                start=p.start,
                channel_id=p.channel_id,
                channel_number=numbers[p.channel_id],
                why=why,
                say=f"{p.title} 틀어 줘",
            )
        )
    return (by_cast + by_genre)[: config.ASSISTANT_RELATED_MAX]


# ── 질문에 답하기 ──


@dataclass
class Found:
    """assistant.answer 결과. needs_llm = 편성표·기억으로 안 됐고 도우미가 켜져 있음 → 그래프가 '답:LLM' 노드로 보냄."""

    answer: AssistantAnswer
    memo_ids: list[int] = field(default_factory=list)
    needs_llm: bool = False
    info: Info | None = None
    extra: str = ""  # LLM 에 덧붙일 방송 정보 (ZONE 도우미가 그 ZONE 방송 줄을 넣음, D84)
    custom: Any = None  # (llm, timeout_s) → AssistantAnswer. ZONE 이 자기 방식으로 묻는 것 (D86 일반 요리법)


def _has(t: str, *words: str) -> bool:
    return any(w in t for w in words)


_MEMORY_MARKS = (
    "내가",
    "제가",
    "우리",
    "했지",
    "했더라",
    "였지",
    "였더라",
)  # 어르신 자신에 대한 질문 → 기억에서만


def _topic(t: str) -> str:
    """질문 종류 (규칙). 순서 = 우선순위. 가족 이름 같은 기억 질문은 여기서 안 잡음."""
    if _has(t, *RELATIONS, *_MEMORY_MARKS):
        return ""
    if _has(t, "또 언제", "다시 언제", "재방", "또 해", "또 하", "다음 회"):
        return "again"
    if _has(t, "끝나", "끝날", "남았", "남은", "멀었"):
        return "end"
    if _has(t, "누가 나", "누구", "출연", "나오는 사람", "나오는 분", "진행자", "사회자"):
        return "cast"
    if _has(t, "몇 번", "몇번") or ("채널" in t and _has(t, "뭐", "어디", "무슨")):
        return "channel"
    if _has(t, "지금", "다음", "이따", "오늘") and _has(t, "뭐", "무슨", "몇 시", "몇시", "볼"):
        return "nownext"
    if _has(
        t,
        "이거 뭐",
        "이게 뭐",
        "이건 뭐",
        "무슨 방송",
        "무슨 프로",
        "이 방송 뭐",
        "방송 제목",
        "프로 제목",
        "프로그램 제목",
    ):
        return "what"
    return ""


def _data_answer(
    session: Session, senior: Senior, at: datetime, t: str, info: Info | None
) -> tuple[str, bool, str] | None:
    """(답, 아는가, 출처) — 편성표로 답할 질문이 아니면 None."""
    topic = _topic(t)
    if topic == "nownext":
        nn = now_next(session, senior.id, at)
        now = (
            f"지금은 {_ch(nn.now)} {nn.now.title} 하고 있어요."
            if nn.now
            else "지금은 하루표 쉬는 시간이에요."
        )
        nxt = (
            f" 다음은 {nn.next.start:%H:%M} {ieyo(nn.next.title)}." if nn.next else " 오늘 하루표는 끝났어요."
        )
        return now + nxt, True, "편성표"
    if topic and info is None:
        return "지금은 편성표 방송이 없어서 확인할 수 없어요.", False, ""
    if topic == "end":
        if info.end is None:
            return "이 방송은 끝나는 시각 정보가 없어서 확인할 수 없어요.", False, ""
        if info.start and at < info.start:
            text = f"{eun(info.title)} {ko_time(f'{info.start:%H:%M}')}에 시작해서 {ko_time(f'{info.end:%H:%M}')}에 끝나요."
            return text, True, "편성표"
        left = math.ceil((info.end - at).total_seconds() / 60)
        if left <= 0:
            return f"{eun(info.title)} {ko_time(f'{info.end:%H:%M}')}에 끝났어요.", True, "편성표"
        return (
            f"{eun(info.title)} {ko_time(f'{info.end:%H:%M}')}에 끝나요. {left}분 남았어요.",
            True,
            "편성표",
        )
    if topic == "cast":
        if not info.cast:
            return "이 방송은 출연자 정보가 없어서 누가 나오는지 확인할 수 없어요.", False, ""
        names = ", ".join(info.cast[: config.ASSISTANT_CAST_MAX])
        return f"{info.title}에는 {names} 님이 나와요.", True, "편성표 출연자 정보"
    if topic == "channel":
        return f"지금 {info.where}에서 보고 계세요.", True, "편성표"
    if topic == "what":
        extra = " 생방송이에요." if info.is_live else (" 오늘 새로 하는 회차예요." if info.is_new else "")
        end = f" {ko_time(f'{info.end:%H:%M}')}에 끝나요." if info.end else ""
        text = f"지금 보시는 건 {info.where} {ieyo(info.title)}. {ieyo(info.genre + ' 방송')}.{extra}{end}"
        return text, True, "편성표"
    if topic == "again":
        p = _again(session, info)
        if p is None:
            return f"{eun(info.title)} 제가 가진 편성표에는 다음 방송이 아직 없어요.", True, "편성표"
        ch = session.get(Channel, p.channel_id)
        where = f"{ch.number}번 {p.channel_id}" if ch else p.channel_id
        text = (
            f"{eun(info.title)} {_day_word(at, p.start)} {ko_time(f'{p.start:%H:%M}')}에 {where}에서 또 해요."
        )
        return text, True, "편성표"
    if _has(t, "언제", "몇 시", "몇시"):  # "가요무대 언제 해?" — 오늘 하루표에서 제목으로
        for x in saved_items_response(session, senior.id, plan_day_of(senior, at)).items:
            if any(w in t for w in x.title.split() if len(w) >= 2):
                return f"{eun(x.title)} {x.start:%H:%M} {_ch(x)}에서 해요.", True, "편성표"
    return None


def _ch(item) -> str:
    return f"{item.channel_number}번 {item.channel_id}" if item.channel_number else item.channel_id


def answer(session: Session, senior: Senior, text: str, at: datetime, program_id: str | None) -> Found:
    t = " ".join(text.lower().split())
    info = current(session, senior, at, program_id)
    on = settings_of(session, senior.id).enabled

    def make(reply: str, known: bool, via: str, sources: list[str], rel: bool) -> AssistantAnswer:
        return AssistantAnswer(
            question=text.strip(),
            text=reply,
            known=known,
            via=via,
            sources=sources,
            program_id=info.program_id if info else None,
            related=related(session, senior, at, info) if rel and on else [],
        )

    hit = _data_answer(session, senior, at, t, info)
    if hit is not None:
        reply, known, source = hit
        return Found(
            make(reply, known, "data" if known else "none", [source] if known else [], known), info=info
        )
    reply, ids = answer_from_memory(session, senior.id, text)
    if reply != NO_MEMORY:
        return Found(make(reply, True, "memory", ["어르신이 말씀해 주신 기억"], False), ids, info=info)
    if _has(
        t, *RELATIONS, *_MEMORY_MARKS
    ):  # 기억 질문은 LLM 에 안 보냄 (방송 정보엔 답이 없어 지어낼 위험만 있음)
        tail = f"{NO_MEMORY} 방송 시간은 물어봐 주시면 알려 드려요."
        return Found(make(tail, False, "none", [], False), info=info)
    return Found(make(UNKNOWN, False, "none", [], False), needs_llm=on, info=info)


# ── LLM (편성표·기억으로 안 된 질문만) ──

LLM_SYSTEM = (
    "너는 어르신의 TV 시청 도우미다. 아래 [방송 정보]에 적힌 사실만으로 질문에 답한다.\n"
    "- 정보에 없는 것(사람의 이력·줄거리·레시피·날씨 등)은 추측하거나 지어내지 않는다.\n"
    '- 답은 JSON 하나로만: {"known": true|false, "answer": "한두 문장, 존댓말"}. 다른 글자 금지.\n'
    "- [방송 정보]로 답할 수 없으면 known=false, answer 는 빈 문자열."
)


def llm_context(session: Session, senior: Senior, at: datetime, info: Info | None) -> str:
    lines = [f"지금 시각: {at:%H:%M}"]
    if info is None:
        lines.append("지금 방송: 없음 (편성표 쉬는 시간)")
    else:
        lines.append(f"지금 방송: {info.title} / {info.where} / 장르 {info.genre}")
        if info.start and info.end:
            lines.append(f"방송 시간: {info.start:%H:%M}~{info.end:%H:%M}")
        lines.append(f"출연자: {', '.join(info.cast) if info.cast else '정보 없음'}")
        if info.episode:
            lines.append(f"회차: {info.episode}{' (새 회차)' if info.is_new else ''}")
    items = saved_items_response(session, senior.id, plan_day_of(senior, at)).items
    for x in [x for x in items if x.start > at][: config.ASSISTANT_CONTEXT_ITEMS]:
        lines.append(f"이따 편성: {x.start:%H:%M} {x.title} ({_ch(x)})")
    return "\n".join(lines)


def llm_answer(
    session: Session, senior: Senior, found: Found, at: datetime, llm: Any, timeout_s: float
) -> AssistantAnswer:
    """LLM 한 번. 실패·시간 초과·모양이 틀린 답·known=false → 원래의 '확인할 수 없어요' 그대로."""
    from ..llm.base import Message

    if found.custom is not None:
        return found.custom(llm, timeout_s)
    system = f"{LLM_SYSTEM}\n\n[방송 정보]\n{llm_context(session, senior, at, found.info)}"
    if found.extra:
        system += f"\n{found.extra}"

    async def ask() -> str:
        return await asyncio.wait_for(llm.reply(system, [Message("user", found.answer.question)]), timeout_s)

    try:
        raw = asyncio.run(ask())
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
        text = str(data.get("answer") or "").strip()
        ok = data.get("known") is True and 0 < len(text) <= config.ASSISTANT_ANSWER_MAX
    except Exception:  # noqa: BLE001 — 어떤 실패든 '모름'으로
        return found.answer
    if not ok:
        return found.answer
    return found.answer.model_copy(
        update={
            "text": text,
            "known": True,
            "via": "llm",
            "sources": ["편성표", "AI 정리"],
            "related": related(session, senior, at, found.info),
        }
    )


# ── 추천 질문 (피그마 17) ──


def questions(session: Session, senior: Senior, at: datetime, program_id: str | None) -> AssistantQuestions:
    st = settings_of(session, senior.id)
    info = current(session, senior, at, program_id) if st.enabled else None
    qs: list[str] = []
    if st.enabled:
        if info is None:
            qs = [Q_NOW]
        else:
            qs = [Q_END] if info.end else []
            qs += [Q_CAST] if info.cast else []
            qs += [Q_NEXT]
            qs += [Q_AGAIN] if _again(session, info) else []
    return AssistantQuestions(
        senior_id=senior.id,
        at=at,
        enabled=st.enabled,
        level=st.level,
        proactive=st.suggest,
        program_id=info.program_id if info else None,
        title=info.title if info else None,
        questions=qs[: config.ASSISTANT_QUESTIONS_MAX],
    )


# ── '편성 변경' 버튼 → 음성 ──

CHANGE_HELP = (
    "이렇게 말씀해 보세요. '다른 거 틀어 줘', '아침엔 뉴스 보고 싶어', '이거 이제 안 볼래', '방금 거 취소'."
)


def change_prompt(session: Session, senior: Senior, at: datetime) -> ChangePrompt:
    """보기는 지금 방송에 맞춰 만들고, 전부 실제로 되는 말만 (기본 장르를 정해 두지 않음)."""
    info = current(session, senior, at)
    ex = [
        ChangeExample(
            say="다른 거 틀어 줘", does="지금 방송을 오늘만 빼고 다른 방송으로 바꿔요", kind="skip_today"
        )
    ]
    if info is not None and info.genre:
        ex.append(
            ChangeExample(
                say=f"저녁엔 {info.genre} 보고 싶어",
                does=f"저녁마다 {eul(info.genre)} 한 편 넣어요",
                kind="prefer",
            )
        )
        ex.append(
            ChangeExample(
                say=f"{info.genre} 이제 안 볼래",
                does=f"앞으로 {eul(info.genre)} 안 넣어요 (한 번 더 여쭤봐요)",
                kind="exclude",
            )
        )
    ex.append(
        ChangeExample(say="이거 매일 챙겨 줘", does="지금 방송을 매일 넣어요 (한 번 더 여쭤봐요)", kind="pin")
    )
    ex.append(ChangeExample(say="방금 거 취소", does="마지막으로 바꾼 걸 되돌려요", kind="undo"))
    return ChangePrompt(senior_id=senior.id, at=at, prompt="편성표를 어떻게 바꿔 드릴까요?", examples=ex)


# ── 소리 설정 (피그마 21) ──


def sound_state(session: Session, senior_id: str) -> SoundState:
    v = _load(session, senior_id, "sound", {"clarity": 0, "last": None})
    return SoundState(senior_id=senior_id, dialogue_clarity=v["clarity"], can_undo=v["last"] is not None)


def sound_apply(session: Session, senior_id: str, op: str) -> tuple[str, SoundCommand | None, int | None]:
    """op = clarity | up | down | restore → (TV 가 읽을 말, 소리 명령, 설정 줄 id). 되돌릴 게 없으면 명령 None."""
    v = _load(session, senior_id, "sound", {"clarity": 0, "last": None})
    cur, step = v["clarity"], config.SOUND_VOLUME_STEP
    if op == "restore":
        last = v["last"]
        if last is None:
            return "되돌릴 소리 설정이 없어요.", None, None
        if last["setting"] == "dialogue_clarity":
            cmd = SoundCommand(
                action="restore", setting="dialogue_clarity", value=last["previous"], previous=cur
            )
            v["clarity"] = last["previous"]
        else:
            cmd = SoundCommand(action="restore", setting="volume", delta=-last["delta"])
        v["last"] = None
        return "이전 소리 설정으로 되돌렸어요.", cmd, _save(session, senior_id, "sound", v).id
    if op == "clarity" and cur < config.SOUND_CLARITY_MAX:
        cmd = SoundCommand(action="set", setting="dialogue_clarity", value=cur + 1, previous=cur)
        v["clarity"] = cur + 1
        reply = "말소리를 더 또렷하게 했어요. 마음에 안 드시면 '되돌려 줘' 하세요."
    else:
        delta = -step if op == "down" else step
        cmd = SoundCommand(action="set", setting="volume", delta=delta)
        reply = (
            "말소리는 이미 가장 또렷하게 해 뒀어요. 소리를 조금 키울게요."
            if op == "clarity"
            else ("소리를 조금 줄였어요." if delta < 0 else "소리를 조금 키웠어요.")
        )
    v["last"] = {"setting": cmd.setting, "previous": cmd.previous, "delta": cmd.delta}
    return reply, cmd, _save(session, senior_id, "sound", v).id
