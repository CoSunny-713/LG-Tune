"""ZONE 에서 '좋아하는 것' 정하기 (D86) — 스포츠 = 종목·팀, 음악 = 가수·장르.

정한 것은 senior_settings 한 줄(key=zone_favorites)에 둔다 (새 표 없음). 하는 일은 둘뿐:
1. 그 ZONE 편성에서 좋아하는 것이 나오는 방송을 먼저 넣음 (겹치면 이김). 종합 하루표는 안 바꿈
2. 앞으로 며칠 편성에서 그 방송만 모아 보여 줌 (다음 경기 일정 · 좋아하는 가수 방송)

팀 이름은 편성표 제목의 '[팀:팀]' 표기에서만 읽는다 (당구처럼 선수 이름일 수도 있음). 표기가 없는 방송의 팀은 모른다.
경기 결과·순위는 편성표에 없어 다루지 않는다. LLM 안 씀.
"""

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.db import SeniorSetting
from . import config
from .genres import genres_of

KEY = "zone_favorites"
Mark = tuple[str, str, str]  # (kind, name, source: data|sample)
DEMO_INFO: dict[str, dict[str, str]] = {
    k: v
    for k, v in json.loads(
        (Path(__file__).parent / "agents" / "zone_demo_info.json").read_text(encoding="utf-8")
    ).items()
    if k[0] != "_"
}
_VS = re.compile(r"\[([^\[\]:]{1,20}):([^\[\]:]{1,20})\]")
_RECAP = ("하이라이트", "H/L", "리뷰", "Goals", "클라이맥스", "최고의", "에브리 샷", "스페셜", "랭킹")


def norm(name: str) -> str:
    """'BNK 썸' = 'BNK썸' (편성표 표기가 방송마다 조금 다름)."""
    return "".join(name.split()).lower()


def teams_of(title: str) -> list[str]:
    m = _VS.search(title or "")
    return [m.group(1).strip(), m.group(2).strip()] if m else []


def sports_of(item: Any) -> list[tuple[str, str]]:
    """(종목, 근거). 세부 장르·제목 낱말이 먼저, 없을 때만 시연용 샘플."""
    title = item.title or ""
    found = [g for g in genres_of(item) if g in config.SPORT_WORDS.values()]
    found += [sport for word, sport in config.SPORT_WORDS.items() if word in title]
    if found:
        return [(n, "data") for n in dict.fromkeys(found)]
    demo = DEMO_INFO.get(getattr(item, "series_key", "") or "", {})
    return [(demo["sport"], "sample")] if "sport" in demo else []


def borrowed(item: Any) -> bool:
    """종목을 편성표(세부 장르·제목)가 아니라 손으로 붙인 예시 정보로만 아는 방송. 예: 종합 '스포츠 하이라이트'에 붙인 '야구'.
    '야구'를 골랐을 때 이런 방송은 제목·장르가 야구인 방송이 모자랄 때만 넣는다."""
    return any(src == "sample" for _, src in sports_of(item))


DEMO_PREFIX = "demo-"  # 시연용으로 손으로 넣은 방송의 series_key (zone_demo_programs.json)


def is_demo(item: Any) -> bool:
    return (getattr(item, "series_key", "") or "").startswith(DEMO_PREFIX)


def marks(item: Any) -> list[Mark]:
    """방송 한 편에서 '좋아하는 것'에 댈 수 있는 것 전부. 시연용으로 넣은 방송에서 읽은 것은 전부 sample."""
    out: list[Mark] = [("sport", n, src) for n, src in sports_of(item)]
    out += [("team", t, "data") for t in teams_of(item.title or "")]
    out += [("artist", c, "data") for c in getattr(item, "cast", None) or []]
    out += [("genre", g, "data") for g in genres_of(item)]
    return [(k, n, "sample") for k, n, _ in out] if is_demo(item) else out


def add_demo_programs(session: Session) -> int:
    """시연용 방송과 시연용 어르신·시청 기록(zone_demo_programs.json)을 샘플 DB 에 덧붙임. 파일과 같으면 아무것도 안 함.
    파일이 바뀌었으면(예: 배구 → 프로야구) 예전 시연용 방송을 지우고 다시 넣음. 넣은 방송 수를 돌려줌."""
    from datetime import datetime

    from ..models.db import Channel, Program

    data = json.loads(
        (Path(__file__).parent / "agents" / "zone_demo_programs.json").read_text(encoding="utf-8")
    )
    from ..models.db import Senior, WatchLog

    people, logs = data.get("seniors", []), data.get("watch_logs", [])
    ids = [x["id"] for x in people]
    old = list(session.scalars(select(Program).where(Program.series_key.startswith(DEMO_PREFIX))))
    old_logs = list(session.scalars(select(WatchLog).where(WatchLog.senior_id.in_(ids)))) if ids else []
    same = {(p.id, p.title) for p in old} == {(p["id"], p["title"]) for p in data["programs"]}
    same = same and all(session.get(Senior, x) is not None for x in ids) and len(old_logs) >= len(logs)
    if same:
        return 0
    for row in [*old, *old_logs]:  # 시연용 어르신의 기록만 지움 (기존 어르신 기록은 안 건드림)
        session.delete(row)
    session.flush()
    for x in people:
        if session.get(Senior, x["id"]) is None:
            session.add(Senior(**x))
    session.add_all(WatchLog(**{**w, "started_at": datetime.fromisoformat(w["started_at"])}) for w in logs)
    for c in data["channels"]:
        if session.get(Channel, c["id"]) is None:
            session.add(Channel(**c))
    session.add_all(
        Program(**{**p, "start": datetime.fromisoformat(p["start"]), "end": datetime.fromisoformat(p["end"])})
        for p in data["programs"]
    )
    session.commit()
    return len(data["programs"])


def hits(item: Any, favs: list[tuple[str, str]]) -> list[Mark]:
    want = {(k, norm(n)) for k, n in favs}
    return [m for m in marks(item) if (m[0], norm(m[1])) in want]


def big_event(item: Any) -> bool:
    """특별한 대회 생중계 (월드컵·올림픽·국가대표 경기 등). 편성표 제목에 그 말이 있고 생방송 표시가 있는 스포츠 방송만 —
    제목에 없으면 큰 대회로 치지 않는다 (지어내지 않음)."""
    return (
        bool(getattr(item, "is_live", False))
        and "스포츠" in genres_of(item)
        and any(w in (item.title or "") for w in config.BIG_EVENT_WORDS)
    )


def form_of(item: Any) -> str:
    """game = 경기 (제목에 [팀:팀]이 있고 다시 보기 낱말이 없음) / highlight = 하이라이트·리뷰 / program = 그 밖."""
    title = item.title or ""
    if any(w in title for w in _RECAP):
        return "highlight"
    return "game" if teams_of(title) else "program"


def load(session: Session, senior_id: str) -> list[tuple[str, str]]:
    row = session.scalars(
        select(SeniorSetting).where(SeniorSetting.senior_id == senior_id, SeniorSetting.key == KEY)
    ).first()
    return [(x["kind"], x["name"]) for x in (row.value if row else {}).get("items", [])]


def save(session: Session, senior_id: str, items: list[tuple[str, str]]) -> None:
    row = session.scalars(
        select(SeniorSetting).where(SeniorSetting.senior_id == senior_id, SeniorSetting.key == KEY)
    ).first()
    if row is None:
        row = SeniorSetting(senior_id=senior_id, key=KEY)
        session.add(row)
    row.value = {"items": [{"kind": k, "name": n} for k, n in items]}
    session.flush()
