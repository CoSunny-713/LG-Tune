"""Performance Tracker: 고객경험 목표 → 측정 지표 (심사 11번). 엔진 품질(필수 규칙 위반 등)은 합격표(report.py)에서 따로.

목표 출처
- 목표 1 '채널을 찾아 돌리지 않고 본다': 서비스 개념 = 셋톱으로 채널 돌려 보던 과정을 하루표대로 자동 전환 (팀 결정)
- 목표 2 '취향에 맞는 방송을 본다': docs/기획.md 한 줄 정의 '취향에 맞춘 하루표'

지표는 이미 쌓이는 기록만 읽는다 (새 표 없음):
- 칸 반응(POST /feedback, 목소리 대답도 같은 길) → WatchLog how_started=plan, feedback·end_reason (service.FEEDBACK_LOG)
- 직접 고른 시청 → WatchLog how_started=chosen / 목소리 조작 → ConversationTurn.kind
목표값은 근거 자료가 없어 전부 임시. 시연 뒤 실제 기록으로 다시 정한다.
"""

import random
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.db import ConversationTurn, LgContent, PlanItem, Program, Senior, WatchLog, init_db, make_engine
from ..models.db import make_session_factory as _factory
from ..models.sample import load_sample
from .planner import wake_and_sleep

MIN_N = 5  # 분모가 이보다 적으면 값 대신 '기록 부족' (한두 개로 %를 말하지 않음)
DONE_SHARE = 0.8  # 칸 길이의 이 비율 이상 보면 '끝까지 봄' (임시)
# 목소리로 한 TV 조작 (voice_parse Intent.kind + 목소리 전환 PR 의 play·back·answer). chat·question·memo 는 조작이 아님
VOICE_CONTROL_KINDS = {
    "change_channel",
    "play",
    "back",
    "answer",
    "skip_today",
    "exclude",
    "pin",
    "rest_day",
    "prefer",
}
TEMP_BASIS = "임시 — 근거 자료 없음. 시연 뒤 실제 기록으로 다시 정함"

GOALS = [
    {
        "key": "g1",
        "title": "채널을 찾아 돌리지 않고 본다",
        "source": "서비스 개념: 하루표대로 자동 전환 (팀 결정)",
    },
    {
        "key": "g2",
        "title": "취향에 맞는 방송을 본다",
        "source": "docs/기획.md 한 줄 정의 '취향에 맞춘 하루표'",
    },
]
# key: (목표, 이름, 계산식, 목표값, high=높을수록 좋음 / low=낮을수록 좋음)
DEFS = {
    "accept_rate": ("g1", "하루표 수락률", "수락 ÷ (수락 + 다음에 + 됐다)", 0.6, "high"),
    "self_search_share": ("g1", "직접 찾아 본 시간 비율", "직접 고른 시청 분 ÷ 전체 시청 분", 0.3, "low"),
    "completion_rate": (
        "g2",
        "끝까지 본 비율",
        f"수락한 칸 중 본 시간 ≥ 칸 길이 {DONE_SHARE:.0%}",
        0.7,
        "high",
    ),
    "like_rate": ("g2", "좋아요 비율", "좋아요 ÷ (좋아요 + 싫어요)", 0.7, "high"),
}

# 시연용 가상 기록 (실제 고객 결과 아님): 샘플 어르신 3명 × 7일
DEMO_FROM, DEMO_TO = date(2026, 12, 1), date(2026, 12, 7)
DEMO_LABEL = "시연용 가상 기록 — 실제 고객 결과 아님 (고정 난수로 만든 예시)"
LIVE_LABEL = "실제 기록 (이 서버 DB 에 쌓인 반응·시청)"


@dataclass
class Metric:
    key: str
    goal: str
    name: str
    formula: str
    num: float
    den: float
    value: float | None
    target: float
    better: str
    target_basis: str
    status: str


def _metric(key: str, num: float, den: float) -> Metric:
    goal, name, formula, target, better = DEFS[key]
    value = num / den if den >= MIN_N else None
    if value is None:
        status = "기록 부족"
    else:
        ok = value >= target if better == "high" else value <= target
        status = "목표 달성" if ok else "목표 미달"
    digits = 0 if key == "self_search_share" else 1  # 시청 분은 정수로
    return Metric(
        key,
        goal,
        name,
        formula,
        round(num, digits),
        round(den, digits),
        value,
        target,
        better,
        TEMP_BASIS,
        status,
    )


def _day_of(senior: Senior, at: datetime) -> date:
    prev = at.date() - timedelta(days=1)  # service.plan_day_of 와 같음 (순환 import 피함)
    return prev if at < wake_and_sleep(senior, prev)[1] else at.date()


@dataclass
class _Counts:
    accept: int = 0
    later: int = 0
    no: int = 0
    like: int = 0
    dislike: int = 0
    chosen_min: float = 0.0
    all_min: float = 0.0
    done: int = 0
    done_den: int = 0

    def add(self, o: "_Counts") -> None:
        for k in asdict(self):
            setattr(self, k, getattr(self, k) + getattr(o, k))

    def metrics(self) -> list[Metric]:
        return [
            _metric("accept_rate", self.accept, self.accept + self.later + self.no),
            _metric("self_search_share", self.chosen_min, self.all_min),
            _metric("completion_rate", self.done, self.done_den),
            _metric("like_rate", self.like, self.like + self.dislike),
        ]


def _slot_minutes(session: Session, senior_id: str, day: date) -> dict[str, list[tuple[datetime, float]]]:
    """그날 하루표 칸: 시리즈 키(LG 는 콘텐츠 id) → [(칸 시작, 칸 길이 분)]."""
    out: dict[str, list[tuple[datetime, float]]] = {}
    rows = session.scalars(
        select(PlanItem).where(PlanItem.senior_id == senior_id, PlanItem.date == day.isoformat())
    ).all()
    for it in rows:
        if it.start is None or it.end is None:
            continue
        p = session.get(Program, it.program_id)
        key = p.series_key if p is not None else it.program_id
        out.setdefault(key, []).append((it.start, (it.end - it.start).total_seconds() / 60))
    return out


def _count_day(session: Session, senior: Senior, day: date, logs: list[WatchLog]) -> _Counts:
    c = _Counts()
    slots: dict[str, list[tuple[datetime, float]]] | None = None
    for w in logs:
        c.all_min += w.watched_min
        if w.how_started == "chosen":
            c.chosen_min += w.watched_min
        if w.how_started != "plan":
            continue
        fb, end = w.feedback, w.end_reason or "completed"
        if fb == "none" and end == "completed":
            c.accept += 1
            slots = slots if slots is not None else _slot_minutes(session, senior.id, day)
            cands = slots.get(w.series_key, [])
            if cands:  # 반응 시각과 가장 가까운 칸 (같은 시리즈가 하루 두 번일 때)
                _, length = min(cands, key=lambda s: abs((s[0] - w.started_at).total_seconds()))
                c.done_den += 1
                c.done += int(w.watched_min >= DONE_SHARE * length - 1e-6)
        elif fb == "next":
            c.later += 1
        elif fb == "help":
            c.no += 1
        elif fb == "like":
            c.like += 1
        elif fb == "dislike":
            c.dislike += 1
    return c


def compute_tracker(session: Session, senior_id: str | None, start: date, end: date) -> dict:
    """기간 [start, end] (하루표 날짜) 고객경험 지표. senior_id 가 None 이면 전체 어르신."""
    q = select(Senior).order_by(Senior.id)
    seniors = session.scalars(q.where(Senior.id == senior_id) if senior_id else q).all()
    lo, hi = datetime.combine(start, time()), datetime.combine(end + timedelta(days=2), time())
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    total, by_day = _Counts(), {d: _Counts() for d in days}
    per_senior = []
    voice = 0
    for s in seniors:
        logs = session.scalars(
            select(WatchLog).where(
                WatchLog.senior_id == s.id,
                WatchLog.cancelled.is_(False),
                WatchLog.started_at >= lo - timedelta(days=1),
                WatchLog.started_at < hi,
            )
        ).all()
        grouped: dict[date, list[WatchLog]] = {}
        for w in logs:
            d = _day_of(s, w.started_at)
            if start <= d <= end:
                grouped.setdefault(d, []).append(w)
        mine = _Counts()
        for d, ws in grouped.items():
            c = _count_day(session, s, d, ws)
            by_day[d].add(c)
            mine.add(c)
        total.add(mine)
        turns = session.scalars(
            select(ConversationTurn).where(
                ConversationTurn.senior_id == s.id,
                ConversationTurn.role == "user",
                ConversationTurn.undone.is_(False),
                ConversationTurn.at >= lo - timedelta(days=1),
                ConversationTurn.at < hi,
            )
        ).all()
        voice += sum(1 for t in turns if t.kind in VOICE_CONTROL_KINDS and start <= _day_of(s, t.at) <= end)
        per_senior.append({"senior_id": s.id, "name": s.name, "metrics": [asdict(m) for m in mine.metrics()]})
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "senior_id": senior_id,
        "goals": GOALS,
        "metrics": [asdict(m) for m in total.metrics()],
        "daily": [{"date": d.isoformat(), "metrics": [asdict(m) for m in by_day[d].metrics()]} for d in days],
        "seniors": per_senior,
        "voice_controls": voice,
        "min_n": MIN_N,
        "engine_quality_note": "엔진 품질(필수 규칙 위반 0 등)은 합격표 /api/schedules/report/scorecard 에서 따로 봄",
    }


# ── 시연용 가상 기록 ──

# 어르신별 반응 확률 (가상): 수락·다음에·됐다 / 끝까지 볼 확률 / 좋아요 확률 / 하루 직접 고른 분
_DEMO_PEOPLE = {
    "s1": (0.72, 0.18, 0.85, 0.8, 40),
    "s2": (0.64, 0.2, 0.7, 0.75, 70),
    "s3": (0.58, 0.25, 0.66, 0.6, 90),
}


@contextmanager
def demo_session() -> Iterator[Session]:
    """메모리 DB 에 샘플 + 시연용 가상 7일 반응을 넣은 세션. 개발 DB 는 건드리지 않음. 같은 결과 (seed 고정)."""
    engine = make_engine(":memory:")
    init_db(engine)
    try:
        with _factory(engine)() as session:
            load_sample(session)
            _fill_demo(session, random.Random(20261201))
            yield session
    finally:
        engine.dispose()


def _fill_demo(session: Session, rng: random.Random) -> None:
    contents = session.scalars(select(LgContent).order_by(LgContent.id)).all()
    for sid, (p_acc, p_later, p_done, p_like, chosen) in _DEMO_PEOPLE.items():
        for i in range((DEMO_TO - DEMO_FROM).days + 1):
            day = DEMO_FROM + timedelta(days=i)
            t = datetime.combine(day, time(8, 0))
            for _ in range(6):  # 하루 6칸
                c = rng.choice(contents)
                end = t + timedelta(minutes=c.duration_min)
                session.add(
                    PlanItem(
                        senior_id=sid,
                        date=day.isoformat(),
                        program_id=c.id,
                        score=0.6,
                        reason="시연용",
                        kind="lg",
                        start=t,
                        end=end,
                    )
                )
                r = rng.random()
                fb, why, watched = ("none", "completed", float(c.duration_min))
                if r < p_acc:
                    if rng.random() >= p_done:
                        watched = round(c.duration_min * rng.uniform(0.2, 0.7))
                elif r < p_acc + p_later:
                    fb, why, watched = "next", "skipped", 0.0
                else:
                    fb, why, watched = "help", "help_cancel", 0.0
                session.add(_log(sid, c, t, watched, fb, why))
                if fb == "none" and rng.random() < 0.5:  # 수락한 칸의 절반쯤 평가
                    like = "like" if rng.random() < p_like else "dislike"
                    session.add(_log(sid, c, t, 0.0, like, "completed"))
                t = end + timedelta(minutes=30)
            session.add(
                WatchLog(
                    senior_id=sid,
                    channel_id="KBS1",
                    series_key="demo-chosen",
                    genre="뉴스",
                    started_at=datetime.combine(day, time(20, 0)),
                    watched_min=chosen * rng.uniform(0.6, 1.4),
                    how_started="chosen",
                )
            )
            if rng.random() < 0.6:
                session.add(
                    ConversationTurn(
                        senior_id=sid,
                        role="user",
                        text="(시연) 틀어 줘",
                        kind="change_channel",
                        at=datetime.combine(day, time(19, 0)),
                    )
                )
    session.commit()


def _log(sid: str, c: LgContent, t: datetime, watched: float, fb: str, why: str) -> WatchLog:
    return WatchLog(
        senior_id=sid,
        channel_id=c.source,
        series_key=c.id,
        genre=c.genre,
        genres=[c.genre],
        started_at=t,
        watched_min=watched,
        feedback=fb,
        how_started="plan",
        end_reason=why,
    )
