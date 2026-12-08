"""ZONE 에서 고른 방향 기록 (D97) — '더 깊게 / 새롭게 / 그대로'와 그 되돌리기.

고른 것은 senior_settings 한 줄(key=zone_signals)에 둔다 (새 표 없음, zone_fav 와 같은 방식).
하는 일은 하나: 그 ZONE 편성에서 고른 세부 주제 방송을 먼저 넣는다 (zone.build_zone_plan 이 weights 를 읽음).
- 종합 하루표·취향 점수는 안 바꾼다. 하루표는 그래서 실제로 본 기록으로만 따라온다 (한 번 누른 것으로 취향을 정하지 않음).
- ZONE 하나에 살아 있는 방향은 하나: 새로 고르면 앞의 것은 꺼진다. '그대로'는 아무것도 안 끄고 답했다는 기록만 남긴다.
- 날마다 약해져 config.ZONE_SIGNAL_DAYS 일 뒤엔 사라진다. 시각은 전부 가상 시각(at).
"""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.db import SeniorSetting
from . import config

KEY = "zone_signals"
DEEPER, WIDER, KEEP = "deeper", "wider", "keep"


@dataclass(frozen=True)
class Signal:
    id: int
    ref: str  # cat:travel | zone:3
    direction: str  # deeper | wider | keep
    tag: str  # 세부 주제 (config.ZONE_FACETS 키). keep 은 ""
    at: datetime
    active: bool = True


def _row(session: Session, senior_id: str) -> SeniorSetting | None:
    return session.scalars(
        select(SeniorSetting).where(SeniorSetting.senior_id == senior_id, SeniorSetting.key == KEY)
    ).first()


def load(session: Session, senior_id: str) -> list[Signal]:
    row = _row(session, senior_id)
    items = (row.value if row else {}).get("items", [])
    return [Signal(**{**x, "at": datetime.fromisoformat(x["at"])}) for x in items]


def _save(session: Session, senior_id: str, signals: list[Signal]) -> None:
    row = _row(session, senior_id)
    if row is None:
        row = SeniorSetting(senior_id=senior_id, key=KEY)
        session.add(row)
    kept = signals[-config.ZONE_SIGNAL_KEEP :]
    row.value = {
        "items": [{**asdict(s), "at": s.at.isoformat()} for s in kept]
    }  # 새 dict 라야 JSON 칸이 저장됨
    session.flush()


def _age(s: Signal, day: date) -> int:
    return (day - s.at.date()).days


def current(signals: list[Signal], ref: str, day: date) -> Signal | None:
    """그 ZONE 에서 지금 편성을 밀고 있는 방향 (없으면 None). day 뒤에 고른 것은 아직 없던 일 (가상 시각)."""
    alive = [
        s
        for s in signals
        if s.ref == ref and s.active and s.direction != KEEP and 0 <= _age(s, day) < config.ZONE_SIGNAL_DAYS
    ]
    return max(alive, key=lambda s: s.id, default=None)


def weights(signals: list[Signal], ref: str, day: date) -> dict[str, float]:
    """{세부 주제: 가산점}. 고른 날이 가장 크고 날마다 줄어듦."""
    s = current(signals, ref, day) if ref else None
    if s is None:
        return {}
    return {s.tag: config.ZONE_SIGNAL_BOOST[s.direction] * (1 - _age(s, day) / config.ZONE_SIGNAL_DAYS)}


def answered_recently(signals: list[Signal], ref: str, day: date) -> bool:
    """최근에 이 ZONE 갈림길에 답했나 ('그대로'·되돌린 것 포함) → 또 먼저 띄우지 않으려고."""
    return any(s.ref == ref and 0 <= _age(s, day) < config.ZONE_FORK_REST_DAYS for s in signals)


def add(session: Session, senior_id: str, ref: str, direction: str, tag: str, at: datetime) -> Signal:
    signals = load(session, senior_id)
    if direction != KEEP:
        signals = [replace(s, active=False) if s.ref == ref and s.direction != KEEP else s for s in signals]
    new = Signal(max((s.id for s in signals), default=0) + 1, ref, direction, tag, at)
    _save(session, senior_id, [*signals, new])
    return new


def turn_off(session: Session, senior_id: str, signal_id: int) -> None:
    _save(
        session,
        senior_id,
        [replace(s, active=False) if s.id == signal_id else s for s in load(session, senior_id)],
    )
