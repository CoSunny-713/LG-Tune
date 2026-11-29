"""어르신 기억(메모) — 저장·답하기·밤 정리·가족 승인 (D74, 설계/음성_기억_설계.md 2·3·9·10절).

- 저장: 말 한 마디 → 같은 내용 메모가 있으면 근거(말한 시각)만 더함. 없으면 새로
- 답하기(ask_memory): 검색 없이 켜진 메모를 통째로 읽고(최대 MAX_READ) 질문 종류별 틀에 맞춰 답.
  근거(evidence) 없는 메모는 안 씀. 기억에 없으면 "기억하는 건 없어요" (추측 금지). LLM 으로 말 바꾸기 X
- 밤 정리(consolidate): 만료(메모 90일·대화 원문 30일) + 질문·답 정리(MeMo 의 reflections 아이디어, 학습 없음) +
  제안(관심사 장르 추가·고정 비움 추가·모순). 하루표는 직접 안 바꿈
- 승인(approve): 제안을 기존 칸(seed_prefs.genres · fixed_breaks)에 반영 → 다음 하루표부터 엔진 그대로
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models.db import ConversationTurn, Senior, SeniorMemo
from . import config
from .reason import has_batchim

READABLE = ("taste", "routine", "person", "request", "qa")
NO_MEMORY = "제가 기억하는 건 없어요."


class MemoNotFound(LookupError):
    pass


class MemoRejected(ValueError):
    """승인할 수 없는 메모 (제안이 아님·이미 처리됨·모순 알림) → API 422."""


def eul(word: str) -> str:
    return f"{word}을" if has_batchim(word) else f"{word}를"


def eun(word: str) -> str:
    return f"{word}은" if has_batchim(word) else f"{word}는"


def md(at: str | datetime) -> str:
    d = datetime.fromisoformat(at) if isinstance(at, str) else at
    return f"{d.month}월 {d.day}일"


def _key(kind: str, slots: dict[str, Any]) -> tuple:
    """같은 내용인가 판단하는 열쇠. taste 는 좋다/싫다를 따로 (모순은 밤 정리가 알림)."""
    if kind == "taste":
        return (kind, slots.get("genre") or "", slots.get("cast") or "", bool(slots.get("like", True)))
    if kind == "routine":
        return (kind, slots.get("time"), slots.get("what"))
    if kind == "person":
        return (kind, slots.get("relation"), slots.get("name"))
    if kind == "request":
        return (kind, slots.get("genre"), slots.get("from_time"), slots.get("to_time"))
    if kind == "qa":
        return (kind, slots.get("qa_key"))
    if kind == "proposal":
        return (kind, slots.get("action"), slots.get("genre") or slots.get("range"))
    return (kind, tuple(sorted(slots.items())))


def memo_text(kind: str, slots: dict[str, Any]) -> str:
    if kind == "taste":
        what = slots.get("genre") or f"{slots.get('cast')} 님"
        return f"{eul(what)} 좋아하신다고 하심" if slots.get("like", True) else f"{eun(what)} 싫다고 하심"
    if kind == "routine":
        return f"{slots['time']} {slots['what']} 시간"
    if kind == "person":
        return f"{slots['relation']} 이름은 {slots['name']}"
    if kind == "request":
        return f"{slots['from_time']}~{slots['to_time']}엔 {eul(slots['genre'])} 보고 싶다고 하심"
    return ""


def said(m: SeniorMemo) -> str:
    """메모 한 줄 → 말로 ('…하심' → '…하셨어요', 그 외 → '…라고 하셨어요')."""
    if m.text.endswith("하심"):
        return m.text[:-2] + "하셨어요"
    return f"'{m.text}'{'이라고' if has_batchim(m.text) else '라고'} 하셨어요"


def ko_time(hhmm: str) -> str:
    """'18:30' → '오후 6시 반', '00:00' → '밤 12시' (읽어 줄 때)."""
    h, mi = map(int, hhmm.split(":"))
    if h == 0 and mi == 0:
        return "밤 12시"
    part = "오전" if h < 12 else ("낮" if h == 12 else "오후")
    h12 = h % 12 or 12
    tail = " 반" if mi == 30 else (f" {mi}분" if mi else "")
    return f"{part} {h12}시{tail}"


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M")


def remember(
    session: Session, senior_id: str, kind: str, slots: dict[str, Any], turn_id: int, at: datetime
) -> SeniorMemo:
    """메모 저장 (같은 내용이면 근거만 더함). 지운(deleted) 메모는 되살리지 않고 새로 만듦."""
    key = _key(kind, slots)
    rows = session.scalars(
        select(SeniorMemo).where(
            SeniorMemo.senior_id == senior_id,
            SeniorMemo.kind == kind,
            SeniorMemo.status.in_(("active", "applied")),
        )
    )
    memo = next((m for m in rows if _key(m.kind, m.slots) == key), None)
    ev = {"turn": turn_id, "at": _stamp(at)}
    if memo is None:
        memo = SeniorMemo(
            senior_id=senior_id,
            kind=kind,
            text=memo_text(kind, slots),
            slots=dict(slots),
            evidence=[ev],
            status="active",
            source="voice",
            created_at=at,
        )
        session.add(memo)
    else:
        memo.evidence = [*memo.evidence, ev]
        memo.created_at = max(memo.created_at, at)  # 최근에 다시 말함 → 만료 미룸
    session.flush()
    return memo


def forget_turn(session: Session, senior_id: str, turn_id: int) -> list[int]:
    """'방금 거 취소': 그 말에서 나온 근거를 모든 메모에서 뺌. 근거가 하나도 안 남은 메모는 지움. 지운 메모 id."""
    gone = []
    for m in session.scalars(select(SeniorMemo).where(SeniorMemo.senior_id == senior_id)):
        if any(e.get("turn") == turn_id for e in m.evidence):
            m.evidence = [e for e in m.evidence if e.get("turn") != turn_id]
            if not m.evidence and m.status != "deleted":
                m.status = "deleted"
                gone.append(m.id)
    return gone


def readable(session: Session, senior_id: str) -> list[SeniorMemo]:
    """답할 때 읽는 메모: 켜졌고(active·applied) 근거 있는 것. 고정 먼저 → 최근 순, 최대 MAX_READ 개 (검색 없음)."""
    rows = session.scalars(
        select(SeniorMemo).where(
            SeniorMemo.senior_id == senior_id,
            SeniorMemo.kind.in_(READABLE),
            SeniorMemo.status.in_(("active", "applied")),
        )
    )
    ok = [m for m in rows if m.evidence]
    ok.sort(key=lambda m: (not m.pinned, -m.created_at.timestamp(), -m.id))
    return ok[: config.MEMO_MAX_READ]


def _last(m: SeniorMemo) -> str:
    return md(m.evidence[-1]["at"])


def _sleepy(t: str) -> bool:
    return any(w in t for w in ("주무", "잔다", "자는", "자고"))


def i_ga(word: str) -> str:
    return f"{word}이" if has_batchim(word) else f"{word}가"


def answer_from_memory(session: Session, senior_id: str, t: str) -> tuple[str, list[int]]:
    """기억 질문에 답 (근거 날짜를 붙여서). 맞는 메모가 없으면 NO_MEMORY."""
    memos = readable(session, senior_id)
    by_kind: dict[str, list[SeniorMemo]] = defaultdict(list)
    for m in memos:
        by_kind[m.kind].append(m)
    for m in by_kind["person"]:
        if m.slots.get("relation") and m.slots["relation"] in t:
            rel, name = m.slots["relation"], m.slots["name"]
            return f"{eun(rel + ' 이름')} {name} 씨라고 {_last(m)}에 말씀하셨어요.", [m.id]
    if any(w in t for w in ("약", "밥", "식사", "잠", "자는", "잔다", "자고", "주무")):
        hits = [
            m
            for m in by_kind["routine"]
            if m.slots.get("what") in t or (_sleepy(t) and m.slots.get("what") == "잠")
        ]
        hits = hits or by_kind["routine"]
        if hits:
            parts = [f"{m.slots['time']} {m.slots['what']} 시간" for m in hits[:2]]
            return f"{' · '.join(parts)}이라고 {_last(hits[0])}에 말씀하셨어요.", [m.id for m in hits[:2]]
    if any(w in t for w in ("좋아", "취향", "즐겨", "싫어")):
        want_like = "싫어" not in t
        hits = [m for m in by_kind["taste"] if bool(m.slots.get("like", True)) == want_like][:3]
        if hits:
            names = [m.slots.get("genre") or f"{m.slots.get('cast')} 님" for m in hits]
            verb = "좋아하신다고" if want_like else "싫다고"
            return f"{eul('·'.join(names))} {verb} 하셨어요 ({_last(hits[0])}).", [m.id for m in hits]
    if any(w in t for w in ("보고 싶", "시간대", "아침", "저녁", "밤", "점심")):
        hits = by_kind["request"][:2]
        if hits:
            return " ".join(f"{_last(m)}에 {said(m)}." for m in hits), [m.id for m in hits]
    hits = [
        m
        for m in memos
        if m.kind != "qa" and any(str(v) in t for v in m.slots.values() if isinstance(v, str) and len(v) >= 2)
    ]
    if hits:
        m = hits[0]
        return f"{_last(m)}에 {said(m)}.", [m.id]
    if "기억" in t and memos:
        top = [m for m in memos if m.kind != "qa"][:3]
        if top:
            return " ".join(f"{_last(m)}에 {said(m)}." for m in top), [m.id for m in top]
    return NO_MEMORY, []


# ── 가족 화면 ──


def list_memos(session: Session, senior_id: str) -> list[SeniorMemo]:
    """지운 것 빼고 전부 (제안 먼저 → 최근 순)."""
    rows = list(
        session.scalars(
            select(SeniorMemo).where(SeniorMemo.senior_id == senior_id, SeniorMemo.status != "deleted")
        )
    )
    rows.sort(key=lambda m: (m.status != "proposed", -m.created_at.timestamp(), -m.id))
    return rows


def _get(session: Session, senior_id: str, memo_id: int) -> SeniorMemo:
    m = session.get(SeniorMemo, memo_id)
    if m is None or m.senior_id != senior_id or m.status == "deleted":
        raise MemoNotFound(memo_id)
    return m


def delete_memo(session: Session, senior_id: str, memo_id: int) -> None:
    _get(session, senior_id, memo_id).status = "deleted"
    session.commit()


def clear_memory(session: Session, senior_id: str) -> None:
    """전체 초기화: 메모·대화 원문을 지움 (행 삭제)."""
    session.execute(delete(SeniorMemo).where(SeniorMemo.senior_id == senior_id))
    session.execute(delete(ConversationTurn).where(ConversationTurn.senior_id == senior_id))
    session.commit()


def approve(session: Session, senior_id: str, memo_id: int, day: date | None = None) -> None:
    """제안 승인 → 관심사(seed_prefs.genres) 또는 고정 비움(fixed_breaks)에 더함. 모순 알림은 승인 대상 아님."""
    m = _get(session, senior_id, memo_id)
    if m.kind != "proposal" or m.status != "proposed":
        raise MemoRejected("승인할 제안이 아니에요")
    senior = session.get(Senior, senior_id)
    action = m.slots.get("action")
    if action == "add_genre":
        seed = dict(senior.seed_prefs or {})
        genres = list(seed.get("genres") or [])
        if m.slots["genre"] not in genres:
            genres.append(m.slots["genre"])
        # 가족이 관심사를 바꾼 것과 같음 (PUT interests, D73): 바꾼 날(set_on) → 그날부터 맛보기
        senior.seed_prefs = {**seed, "genres": genres, **({"set_on": day.isoformat()} if day else {})}
        senior.pref_source = "child" if senior.pref_source == "none" else senior.pref_source
    elif action == "add_break":
        breaks = list(senior.fixed_breaks or [])
        if m.slots["range"] not in breaks:
            senior.fixed_breaks = [*breaks, m.slots["range"]]
    else:
        raise MemoRejected("이 알림은 메모 하나를 지워서 정리해 주세요")
    m.status = "applied"
    session.commit()


def reject(session: Session, senior_id: str, memo_id: int) -> None:
    m = _get(session, senior_id, memo_id)
    if m.kind != "proposal" or m.status != "proposed":
        raise MemoRejected("거절할 제안이 아니에요")
    m.status = "deleted"
    session.commit()


# ── 밤 정리 ──


def _plus(hhmm: str, minutes: int) -> str:
    t = datetime.combine(date(2000, 1, 1), time.fromisoformat(hhmm)) + timedelta(minutes=minutes)
    return t.strftime("%H:%M")


def _overlaps_break(rng: str, breaks: list[str]) -> bool:
    a, b = rng.split("-")
    for x in breaks:
        try:
            c, d = x.split("-")
        except ValueError:
            continue
        if a < d and c < b:
            return True
    return False


def consolidate(session: Session, senior_id: str, day: date) -> None:
    """하루 1번 (가상 날짜 day 끝 기준). 하루표는 안 바꿈 — 제안만."""
    senior = session.get(Senior, senior_id)
    end = datetime.combine(day, time(23, 59))
    # 1) 만료
    for m in session.scalars(
        select(SeniorMemo).where(SeniorMemo.senior_id == senior_id, SeniorMemo.status == "active")
    ):
        if (
            not m.pinned
            and m.kind != "proposal"
            and m.created_at < end - timedelta(days=config.MEMO_KEEP_DAYS)
        ):
            m.status = "deleted"
    session.execute(
        delete(ConversationTurn).where(
            ConversationTurn.senior_id == senior_id,
            ConversationTurn.at < end - timedelta(days=config.TURN_KEEP_DAYS),
        )
    )
    session.flush()
    memos = [m for m in readable(session, senior_id) if m.kind != "qa"]
    # 2) 질문·답 정리 (취향·생활 시간) — 답하기·가족 화면에서 한눈에
    tastes = [m for m in memos if m.kind == "taste" and m.slots.get("like", True)]
    routines = [m for m in memos if m.kind == "routine"]
    _upsert_qa(
        session,
        senior_id,
        "taste",
        "어떤 걸 좋아하셔?",
        tastes,
        lambda m: m.slots.get("genre") or m.slots.get("cast"),
        end,
    )
    _upsert_qa(session, senior_id, "routine", "정해진 생활 시간은?", routines, lambda m: m.text, end)
    # 3) 제안
    existing = {
        _key("proposal", m.slots)
        for m in session.scalars(
            select(SeniorMemo).where(SeniorMemo.senior_id == senior_id, SeniorMemo.kind == "proposal")
        )
    }
    since = end - timedelta(days=config.MEMO_PROPOSE_WINDOW_DAYS)
    seed_genres = set((senior.seed_prefs or {}).get("genres") or [])
    for m in tastes:
        g = m.slots.get("genre")
        recent = [e for e in m.evidence if datetime.fromisoformat(e["at"]) >= since]
        if g and g not in seed_genres and len(recent) >= config.MEMO_PROPOSE_MIN_MENTIONS:
            _propose(
                session,
                senior_id,
                existing,
                {"action": "add_genre", "genre": g},
                f"관심사에 '{g}' 넣을까요? ({config.MEMO_PROPOSE_WINDOW_DAYS}일 안에 {len(recent)}번 말씀)",
                recent,
                end,
            )
    for m in routines:
        if m.slots.get("what") not in ("식사", "약"):
            continue
        rng = f"{m.slots['time']}-{_plus(m.slots['time'], config.MEMO_BREAK_MIN)}"
        if not _overlaps_break(rng, list(senior.fixed_breaks or [])):
            _propose(
                session,
                senior_id,
                existing,
                {"action": "add_break", "range": rng},
                f"매일 {rng} 비워 둘까요? ({m.slots['what']} 시간)",
                m.evidence,
                end,
            )
    likes = {(m.slots.get("genre") or m.slots.get("cast")) for m in tastes}
    for m in memos:
        if m.kind == "taste" and not m.slots.get("like", True):
            name = m.slots.get("genre") or m.slots.get("cast")
            if name in likes:
                _propose(
                    session,
                    senior_id,
                    existing,
                    {"action": "conflict", "genre": name},
                    f"'{name}' 좋다·싫다 말씀이 둘 다 있어요. 맞지 않는 쪽 메모를 지워 주세요.",
                    m.evidence,
                    end,
                )
    session.commit()


def _upsert_qa(session, senior_id, key, question, memos, name, end) -> None:
    rows = session.scalars(
        select(SeniorMemo).where(
            SeniorMemo.senior_id == senior_id, SeniorMemo.kind == "qa", SeniorMemo.status == "active"
        )
    )
    old = next((m for m in rows if m.slots.get("qa_key") == key), None)
    if not memos:
        if old is not None:
            old.status = "deleted"
        return
    names = list(dict.fromkeys(name(m) for m in memos))
    days = sorted({md(e["at"]) for m in memos for e in m.evidence})
    text = f"Q: {question} A: {' · '.join(names)} (말씀: {', '.join(days[-3:])})"
    evidence = [e for m in memos for e in m.evidence]
    if old is None:
        session.add(
            SeniorMemo(
                senior_id=senior_id,
                kind="qa",
                text=text,
                slots={"qa_key": key, "items": names},
                evidence=evidence,
                status="active",
                source="consolidation",
                created_at=end,
            )
        )
    else:
        old.text, old.slots, old.evidence, old.created_at = (
            text,
            {"qa_key": key, "items": names},
            evidence,
            end,
        )


def _propose(
    session, senior_id, existing: set, slots: dict, text: str, evidence: list, end: datetime
) -> None:
    """같은 제안이 있었으면(승인·거절 포함) 다시 안 냄."""
    k = _key("proposal", slots)
    if k in existing:
        return
    existing.add(k)
    session.add(
        SeniorMemo(
            senior_id=senior_id,
            kind="proposal",
            text=text,
            slots=slots,
            evidence=list(evidence),
            status="proposed",
            source="consolidation",
            created_at=end,
        )
    )
