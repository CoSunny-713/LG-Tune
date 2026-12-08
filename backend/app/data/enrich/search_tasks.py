"""LLM 으로 빈칸 채우기 — 웹 검색 작업 ①③④ (이슈 #50).

① check_cast: '확인 필요'(오래 방송 중이라 진행·고정이 바뀌었을 수 있는) 시리즈의 지금 진행자·고정 출연자
③ find_cast: TMDB 에 없는 시리즈(자주 방송되는 것부터)의 진행자·고정 출연자
④ episode_singers: 트로트 프로그램의 회차(방송일)별 출연 가수 — 시연일(12/4) 회차부터

원칙은 #47 과 같다: 공개 편성 정보만 보내고, 정해진 JSON 을 서버가 검사하고, 근거 문장에 없는 이름은 버린다.
결과는 llm_judgments 에 저장만 한다 (진열대 cast 반영은 시험 정확도를 본 뒤 따로).
"""

import re
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..collect_db import Person, Series, SeriesPerson, SrcChannel, SrcProgram
from ..genres import standard_genre
from .judge import Judge
from .llm import SearchResult, dumps

DEMO_DAY = date(2026, 12, 4)  # 시연일: 이 날 방송부터 처리
NOW_TEXT = "2026년 12월"
TMDB_GENRES = {
    "드라마",
    "사극",
    "예능",
    "교양",
    "트로트",
    "다큐",
    "건강",
    "요리",
}  # TMDB 대상 장르 (cast.py 와 같음)
MIN_AIRINGS = 3  # 5일간 3편 이상 나온 시리즈만
_NAME = re.compile(r"^[가-힣]{2,5}$")

PEOPLE_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "description": "확인 또는 모름"},
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {
                        "type": "string",
                        "description": "host(진행) / regular(고정) / guest(회차 출연)",
                    },
                },
                "required": ["name", "role"],
            },
        },
        "confidence": {"type": "number"},
    },
    "required": ["status", "people", "confidence"],
}


def structure_prompt(result: SearchResult, roles: tuple[str, ...]) -> str:
    """검색 결과 글을 JSON 으로 정리시키는 질문 (검색 없음)."""
    return (
        "아래 검색 결과 글에서 확인된 사람만 JSON 으로 정리하세요.\n"
        f"- people: 한글 이름과 역할(role: {' / '.join(roles)}). 글에 없는 사람은 넣지 마세요. 추측 금지.\n"
        "- status: 확인된 사람이 있으면 '확인', 없거나 불확실하면 '모름' (이때 people 은 빈 목록)\n"
        "- confidence: 0~1\n"
        f"검색 결과 글:\n{result.text}"
    )


def validate_people(
    obj: dict[str, Any], result: SearchResult, roles: tuple[str, ...]
) -> dict[str, Any] | None:
    """형식·값 검사 + 근거 검사: 한글 이름이고, 근거 있는 문장에 이름이 들어 있어야 남긴다."""
    raw = obj.get("people")
    if not isinstance(raw, list) or not isinstance(obj.get("confidence"), int | float):
        return None
    conf = float(obj["confidence"])
    if not 0 <= conf <= 1:
        return None
    keep: list[dict[str, Any]] = []
    dropped: list[str] = []  # 근거 문장에 없어 버린 이름
    seen: set[str] = set()
    for p in raw:
        if not isinstance(p, dict):
            continue
        name, role = str(p.get("name", "")).strip(), p.get("role")
        if not _NAME.match(name) or role not in roles or name in seen:
            continue
        src = result.evidence_for(name)
        if not src:  # 근거 문장에 없음 → 지어낸 것으로 보고 버림
            dropped.append(name)
            continue
        seen.add(name)
        keep.append({"name": name, "role": role, "sources": [s.uri for s in src][:3]})
    ok = bool(keep) and obj.get("status") == "확인"
    return {
        "status": "확인" if ok else "모름",
        "people": keep if ok else [],
        "confidence": conf,
        "dropped_no_evidence": dropped,
    }


# ── 대상 고르기 ──────────────────────────────────────────


def _airings(collect: Session) -> dict[int, dict[str, Any]]:
    """후보 채널에서 방송된 시리즈별 공개 정보 (제목·채널·편수·시연일 방송 여부·장르)."""
    cands = {
        c.src_id: c
        for c in collect.scalars(
            select(SrcChannel).where(SrcChannel.source == "uplus", SrcChannel.is_candidate.is_(True))
        )
    }
    out: dict[int, dict[str, Any]] = {}
    rows = collect.execute(
        select(SrcProgram.series_id, SrcProgram.title, SrcProgram.genre, SrcProgram.src_channel_id, SrcProgram.start)
        .where(SrcProgram.src_channel_id.in_(cands), SrcProgram.series_id.is_not(None))
    )  # fmt: skip
    for sid, title, code, ch, start in rows:
        d = out.setdefault(sid, {"count": 0, "channels": {}, "demo": False, "genres": defaultdict(int)})
        d["count"] += 1
        d["channels"][cands[ch].name] = d["channels"].get(cands[ch].name, 0) + 1
        d["demo"] = d["demo"] or start.date() == DEMO_DAY
        d["genres"][standard_genre(title, code, cands[ch].genre)] += 1
    return out


def _priority(info: dict[str, Any], title: str) -> tuple:
    return (0 if info["demo"] else 1, -info["count"], title)  # 시연일 방송 먼저 → 자주 방송 먼저


def _channels(info: dict[str, Any]) -> list[str]:
    return sorted(info["channels"], key=lambda c: -info["channels"][c])[:3]


def check_targets(collect: Session) -> list[dict[str, Any]]:
    """① '확인 필요'(role=check) 연결이 있는 시리즈."""
    air = _airings(collect)
    rows = collect.execute(
        select(Series, Person.name)
        .join(SeriesPerson, SeriesPerson.series_id == Series.id)
        .join(Person, Person.id == SeriesPerson.person_id)
        .where(SeriesPerson.role == "check")
    ).all()
    names: dict[int, list[str]] = defaultdict(list)
    series: dict[int, Series] = {}
    for s, n in rows:
        series[s.id] = s
        names[s.id].append(n)
    return [
        {
            "series_key": s.series_key,
            "title": s.title,
            "channels": _channels(air[sid]) if sid in air else [],
            "known": sorted(names[sid])[:8],
            "priority": _priority(air.get(sid, {"demo": False, "count": 0}), s.title),
        }
        for sid, s in series.items()
    ]


def check_prompt(t: dict[str, Any]) -> str:
    return (
        f"한국 TV 프로그램 「{t['title']}」 (채널: {', '.join(t['channels']) or '모름'}) 의 "
        f"{NOW_TEXT} 현재 진행자(MC)와 고정 출연자를 웹 검색으로 확인해 주세요.\n"
        f"- 참고: TMDB 기록의 진행·고정 출연자 {dumps(t['known'])} — 지금도 맞는지 확인 필요\n"
        "- 하차했거나 바뀌었으면 현재 진행자를 찾아 주세요. 확인된 이름만 쓰고, 출처에서 못 찾으면 모른다고 쓰세요."
    )


def find_targets(collect: Session) -> list[dict[str, Any]]:
    """③ TMDB 와 짝이 없는 시리즈 (TMDB 대상 장르, 5일간 3편 이상). 자주 방송되는 것부터."""
    air = _airings(collect)
    matched = {  # 확실히 짝지어진 시리즈
        sid for (sid,) in collect.execute(select(Series.id).where(Series.tmdb_id.is_not(None)))
    }
    out = []
    for s in collect.scalars(select(Series).where(Series.id.in_(air))):
        a = air[s.id]
        genre = max(a["genres"], key=lambda g: a["genres"][g])
        if s.id in matched or a["count"] < MIN_AIRINGS or genre not in TMDB_GENRES:
            continue
        out.append(
            {
                "series_key": s.series_key,
                "title": s.title,
                "channels": _channels(a),
                "genre": genre,
                "priority": _priority(a, s.title),
            }
        )
    return out


def find_prompt(t: dict[str, Any]) -> str:
    return (
        f"한국 TV 프로그램 「{t['title']}」 (채널: {', '.join(t['channels'])}, 장르: {t['genre']}) 의 "
        f"{NOW_TEXT} 현재 진행자(MC)와 고정 출연자를 웹 검색으로 찾아 주세요.\n"
        "- 확인된 이름만 쓰고, 출처에서 못 찾으면 모른다고 쓰세요. 게스트는 제외하세요."
    )


def episode_targets(collect: Session) -> list[dict[str, Any]]:
    """④ 트로트 프로그램의 (시리즈, 방송일)별 한 건. 시연일 먼저, 그다음 날짜 순."""
    cands = {
        c.src_id: c
        for c in collect.scalars(
            select(SrcChannel).where(SrcChannel.source == "uplus", SrcChannel.is_candidate.is_(True))
        )
    }
    rows = collect.execute(
        select(SrcProgram, Series.series_key, Series.title)
        .join(Series, Series.id == SrcProgram.series_id)
        .where(SrcProgram.src_channel_id.in_(cands))
        .order_by(SrcProgram.start)
    ).all()
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for p, key, title in rows:
        if standard_genre(p.title, p.genre, cands[p.src_channel_id].genre) != "트로트":
            continue
        k = (key, p.start.date().isoformat())
        if k in seen:
            continue
        seen[k] = {
            "series_key": key,
            "title": title,
            "day": k[1],
            "channel": cands[p.src_channel_id].name,
            "episode": p.episode,
            "description": (p.description or "")[:120],
            "priority": (0 if p.start.date() == DEMO_DAY else 1, k[1], title),
        }
    return list(seen.values())


def episode_prompt(t: dict[str, Any]) -> str:
    ep = f" {t['episode']}회" if t.get("episode") else ""
    desc = f"\n- 편성표 설명: {t['description']}" if t["description"] else ""
    return (
        f"한국 TV 프로그램 「{t['title']}」{ep} ({t['channel']}, {t['day']} 방송분)에 출연한 가수·출연진을 "
        f"웹 검색으로 찾아 주세요.{desc}\n"
        "- 그 날 방송분(회차)의 출연자만. 재방송이면 원래 방송분 출연자. 확인된 이름만 쓰고 못 찾으면 모른다고 쓰세요."
    )


# ── 실행 ────────────────────────────────────────────────

CAST_ROLES = ("host", "regular")
EPISODE_ROLES = ("host", "regular", "guest")


def run_search_task(
    judge: Judge, kind: str, question: dict[str, Any], prompt: str, roles: tuple[str, ...]
) -> dict[str, Any] | None:
    return judge.search_task(
        kind,
        question,
        prompt,
        lambda res: structure_prompt(res, roles),
        PEOPLE_SCHEMA,
        lambda obj, res: validate_people(obj, res, roles),
    )
