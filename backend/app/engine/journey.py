"""써 볼수록 바뀌는 하루표 (발표용·관리자 보기): 가상 어르신 한 명을 며칠 살게 하고, 하루표가 어떻게·왜 바뀌는지 보여 준다.

- 결과를 미리 써 두지 않는다. 메모리 DB 에서 **실제 엔진**을 날마다 돌린다:
  아침 하루표(service.schedule_for_day) → 칸마다 반응(service.record_feedback, 화면이 쓰는 것과 같은 길) → 다음 날 다시 짬
- 가상 어르신의 '숨긴 진짜 취향'은 엔진에게 안 보여 준다. 엔진은 자녀가 고른 관심사와 반응 기록만 받는다
- 편성은 샘플 하루치를 매일 똑같이 복제 → 날마다 달라진 칸은 전부 개인화 때문 (편성이 달라서가 아님)
- 하트·찜 = 기존 좋아요 평가 (POST .../feedback action=like). 새 칸·새 API 없음
- 바뀐 이유 = 그 사이의 반응 기록 묶음(because) + 엔진이 만든 칸별 이유(engine_reason). 칸별 이유는 관리자 확인용 (11/28 결정)
- 같은 입력이면 같은 결과 (무작위 없음)
"""

from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import pairwise

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import FeedbackRequest, ScheduleItem
from ..models.db import LgContent, PlanVersion, Program, Senior, WatchLog, init_db, make_engine
from ..models.db import make_session_factory as _factory
from ..models.sample import load_sample
from . import config, service, sim
from .planner import wake_and_sleep

FIRST_DAY = sim.FIRST_DAY  # 1일차 = 시연일 (2026-12-01)
MAX_DAYS = 14
DEFAULT_DAYS = 7
DEFAULT_SHOW = (1, 3, 7)

SOURCE_LABEL = "가상 어르신 · 실제 엔진이 날마다 다시 짠 결과 (미리 써 둔 값 아님)"
AUDIENCE_LABEL = "발표용·관리자 보기 — 칸별 이유는 어르신·자녀 화면에 띄우지 않아요"
EPG_LABEL = "샘플 하루 편성을 매일 똑같이 복제 → 달라진 칸은 전부 개인화 때문"
HEART_NOTE = "하트·찜 = 기존 좋아요 평가 (POST /api/schedules/{senior_id}/feedback, action=like)"

ACTION_LABEL = {
    "accept": "끝까지 봄",
    "like": "하트(좋아요)",
    "dislike": "싫어요",
    "later": "다음에",
    "no": "안 볼래",
    "chosen": "직접 채널을 바꿔서 봄",
}


KEEP_CHANNEL = "채널을 그대로 두고 이어서 봐요"  # reason.explain 의 '채널 그대로' 칸 문구


@dataclass(frozen=True)
class Persona:
    """가상 어르신. likes·dislikes 는 숨긴 진짜 취향 — 반응을 만드는 데만 쓰고 엔진엔 안 준다."""

    id: str
    name: str
    age: int
    wake: str
    sleep: str
    interests: tuple[str, ...]  # 자녀가 고른 관심사 (엔진이 첫날 아는 전부)
    likes: frozenset[str]
    dislikes: frozenset[str]
    habit_series: tuple[str, ...]  # 하루표에 없어도 날마다 직접 틀어 보는 방송

    def behavior(self) -> list[str]:
        likes, dislikes = "·".join(sorted(self.likes)), "·".join(sorted(self.dislikes))
        return [
            f"좋아하는 장르({likes}) 칸: 끝까지 보고 하트",
            "그 밖의 칸: 끝까지 봄 (하트 없음)",
            f"안 좋아하는 장르({dislikes}) 칸: 그 장르를 처음 거절할 땐 '다음에', 그 뒤로는 '안 볼래'",
            "엔진이 대신 넣어 준 방송이 없으면 그 시각에 하는 좋아하는 장르 방송으로 직접 채널을 바꿈",
            "하루표에 없어도 날마다 직접 틀어 보는 방송이 하나 있음",
        ]


# 자녀는 "뉴스·드라마"를 골랐지만 실제로는 트로트·다큐를 좋아하고 뉴스는 안 보는 어르신
PERSONA = Persona(
    id="v-journey",
    name="이순자",
    age=76,
    wake="06:30",
    sleep="22:00",
    interests=("뉴스", "드라마"),
    likes=frozenset({"트로트", "다큐"}),
    dislikes=frozenset({"뉴스", "시사"}),
    habit_series=("kbs1-trot-party",),
)


# ───────── 무대: 메모리 DB ─────────


@contextmanager
def journey_session(days: int, persona: Persona = PERSONA) -> Iterator[Session]:
    """메모리 DB 에 샘플 + days 일치 편성 + 가상 어르신(관심사만, 시청 기록 0). 개발 DB 는 건드리지 않음."""
    engine = make_engine(":memory:")
    init_db(engine)
    try:
        with _factory(engine)() as session:
            load_sample(session)
            have = set(session.scalars(select(Program.id)))
            session.add_all(p for p in sim.make_schedule(first_day=FIRST_DAY, days=days) if p.id not in have)
            session.add(
                Senior(
                    id=persona.id,
                    name=persona.name,
                    age=persona.age,
                    wake_time=persona.wake,
                    sleep_time=persona.sleep,
                    pref_source="child",
                    seed_prefs={"genres": list(persona.interests)},
                    family_picks=[],
                    fixed_breaks=["12:00-12:30"],
                )
            )
            session.commit()
            yield session
    finally:
        engine.dispose()


# ───────── 하루 살기: 실제 엔진 길로 반응 ─────────


def _source(session: Session, program_id: str) -> Program | LgContent | None:
    return session.get(Program, program_id) or session.get(LgContent, program_id)


def _genre(session: Session, program_id: str) -> str:
    src = _source(session, program_id)
    return src.genre if src else ""


def _series(session: Session, program_id: str) -> str:
    src = _source(session, program_id)
    return src.series_key if isinstance(src, Program) else program_id


def _event(at: datetime, action: str, title: str, channel: str, genre: str, minutes: float = 0.0) -> dict:
    return {
        "at": at.isoformat(),
        "action": action,
        "label": ACTION_LABEL[action],
        "title": title,
        "channel_id": channel,
        "genre": genre,
        "watched_min": round(minutes),
    }


def _chosen_log(senior_id: str, p: Program, at: datetime) -> WatchLog:
    """직접 채널을 바꿔 본 기록 (시청 기록 넣는 통로가 만드는 것과 같은 모양)."""
    return WatchLog(
        senior_id=senior_id,
        channel_id=p.channel_id,
        series_key=p.series_key,
        genre=p.genre,
        genres=list(p.genres or [p.genre]),
        cast=list(p.cast or []),
        started_at=at,
        watched_min=(p.end - at).total_seconds() / 60,
        feedback="none",
        how_started="chosen",
        cancelled=False,
        end_reason="completed",
    )


def _switch_target(session: Session, persona: Persona, at: datetime, busy_until: datetime) -> Program | None:
    """그 시각에 하고 있는 좋아하는 장르 방송 중 가장 오래 남은 것 (같으면 채널·ID 순)."""
    airing = session.scalars(
        select(Program).where(Program.start <= at, Program.end > at + timedelta(minutes=config.MIN_WATCH_MIN))
    )
    liked = [p for p in airing if p.genre in persona.likes and p.end <= busy_until]
    return min(liked, key=lambda p: (-(p.end - at), p.channel_id, p.id), default=None)


def live_day(
    session: Session, persona: Persona, day: date, rejected: set[str]
) -> tuple[list[ScheduleItem], list[dict]]:
    """하루를 산다: 아침 하루표를 받고, 칸 순서대로 반응한다. 반응할 때마다 엔진이 남은 구간을 다시 짜므로
    다음 칸은 항상 방금 다시 짠 하루표에서 꺼낸다. → (아침 하루표, 그날 반응 목록)
    rejected: 지금까지 거절해 본 장르 (날을 넘겨 이어 씀)"""
    sid = persona.id
    morning = service.schedule_for_day(session, sid, day).items
    cold = service.load_inputs(session, sid, day).profile.cold_fill
    _, sleep = wake_and_sleep(session.get(Senior, sid), day)
    items, done, events = morning, set(), []
    watched: list[tuple[datetime, datetime]] = []  # 실제로 TV 를 본 구간 (겹쳐 볼 수 없음)
    cursor = datetime.combine(day, time.min)
    while True:
        slot = next((x for x in items if x.program_id not in done and x.start >= cursor), None)
        if slot is None:
            break
        done.add(slot.program_id)
        if slot.kind == "fill" and not (cold and slot.reason != KEEP_CHANNEL):
            continue  # 채널 그대로 두는 칸은 반응 없음. 첫 주 고루 채우기 칸(D87)은 자동 전환되는 칸이라 방송 칸처럼 반응
        genre = _genre(session, slot.program_id)
        at = slot.start + timedelta(minutes=1)

        def react(action: str, when: datetime, slot: ScheduleItem = slot) -> list[ScheduleItem]:
            return service.record_feedback(
                session, sid, FeedbackRequest(program_id=slot.program_id, action=action, at=when)
            ).items

        if genre in persona.dislikes:
            # 그 장르를 처음 거절할 땐 시작 전 예고 때 "다음에"(→ 엔진이 그 자리를 바로 다시 짬), 그 뒤로는 "안 볼래"
            action = "no" if genre in rejected else "later"
            rejected.add(genre)
            at = slot.start - timedelta(minutes=1) if action == "later" else at
            items = react(action, at)
            events.append(_event(at, action, slot.title, slot.channel_id, genre))
            nxt = next((x for x in items if x.program_id not in done and x.start >= cursor), None)
            if nxt is not None and nxt.start < slot.end:  # 엔진이 빈 자리에 넣은 대체 방송 → 그 칸에 반응
                continue
            switch_at = max(at, slot.start) + timedelta(minutes=1)
            target = _switch_target(session, persona, switch_at, nxt.start if nxt else sleep)
            if target is not None:
                log = _chosen_log(sid, target, switch_at)
                session.add(log)
                session.commit()
                events.append(
                    _event(
                        switch_at, "chosen", target.title, target.channel_id, target.genre, log.watched_min
                    )
                )
                watched.append((switch_at, target.end))
                cursor = target.end
            else:
                cursor = slot.start + timedelta(minutes=1)
            continue
        minutes = (slot.end - slot.start).total_seconds() / 60
        items = react("accept", at)
        events.append(_event(at, "accept", slot.title, slot.channel_id, genre, minutes))
        if genre in persona.likes:
            heart_at = slot.end - timedelta(minutes=1)
            items = react("like", heart_at)
            events.append(_event(heart_at, "like", slot.title, slot.channel_id, genre))
        watched.append((slot.start, slot.end))
        cursor = slot.end
    planned = {_series(session, x.program_id) for x in service.saved_items(session, sid, day) or []}
    for key in persona.habit_series:  # 하루표에 없으면 직접 틀어 봄 (다른 걸 보던 시간과 겹치면 못 봄)
        if key in planned:
            continue
        day_start = datetime.combine(day, time.min)
        p = session.scalars(
            select(Program)
            .where(
                Program.series_key == key,
                Program.start >= day_start,
                Program.start < day_start + timedelta(days=1),
            )
            .order_by(Program.start, Program.id)
        ).first()
        if p is None or any(a < p.end and p.start < b for a, b in watched):
            continue
        session.add(_chosen_log(sid, p, p.start))
        session.commit()
        events.append(
            _event(p.start, "chosen", p.title, p.channel_id, p.genre, (p.end - p.start).total_seconds() / 60)
        )
        watched.append((p.start, p.end))
    events.sort(key=lambda e: e["at"])
    return morning, events


# ───────── 보여 줄 모양 ─────────


def _minutes(x: ScheduleItem) -> float:
    return (x.end - x.start).total_seconds() / 60


def taste_match(session: Session, persona: Persona, items: list[ScheduleItem]) -> float:
    """하루표 시간 중 숨긴 진짜 취향(likes) 장르가 차지하는 비율 (0~1). 가상 어르신이라서만 잴 수 있는 값."""
    total = sum(_minutes(x) for x in items)
    hit = sum(_minutes(x) for x in items if _genre(session, x.program_id) in persona.likes)
    return round(hit / total, 3) if total else 0.0


def _profile_view(session: Session, senior_id: str, day: date) -> dict:
    """그날 아침 엔진이 알고 있던 취향 (엔진이 실제로 쓴 값 그대로)."""
    inputs = service.load_inputs(session, senior_id, day)
    p = inputs.profile
    top = sorted(((v, g) for g, v in p.genre.items() if v > 0), key=lambda vg: (-vg[0], vg[1]))[:5]
    titles = _series_titles(session)
    return {
        "history_share": round(p.history_share, 3),
        "n_logs": p.n_logs,
        "top_genres": [{"genre": g, "weight": round(v, 3)} for v, g in top],
        "paused": [
            {"title": titles.get(key, key), "until": until.isoformat()}
            for key, until in sorted(p.paused.items())
        ],
        "daily_budget_min": round(p.daily_budget_min),
    }


def _series_titles(session: Session) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in session.scalars(select(Program).order_by(Program.start, Program.id)):
        out.setdefault(p.series_key, p.title)
    return out


def _slot_view(session: Session, x: ScheduleItem) -> dict:
    return {
        "start": x.start.strftime("%H:%M"),
        "end": x.end.strftime("%H:%M"),
        "title": x.title,
        "channel_id": x.channel_id,
        "channel_number": x.channel_number,
        "genre": _genre(session, x.program_id),
        "kind": x.kind,
        "score": x.score,
        "series_key": _series(session, x.program_id),
        "engine_reason": x.reason,  # 관리자 확인용
    }


def _replans(session: Session, senior_id: str, day: date) -> list[dict]:
    """그날 반응 직후 엔진이 남은 구간을 다시 짜며 바꾼 칸 (변경 기록 plan_versions 그대로, 아침 첫 편성은 뺌)."""
    versions = session.scalars(
        select(PlanVersion)
        .where(
            PlanVersion.senior_id == senior_id, PlanVersion.date == day.isoformat(), PlanVersion.version > 1
        )
        .order_by(PlanVersion.version)
    )
    return [
        {
            "trigger": v.reason,
            "changes": [{k: c[k] for k in ("change", "title", "start", "why")} for c in v.changes],
        }
        for v in versions
    ]


@dataclass
class _Evidence:
    """두 날 사이의 반응 기록 묶음 (시리즈별·장르별)."""

    counts: dict[tuple[str, str], int]  # (시리즈 또는 'g:'+장르, 행동) → 횟수. 1일차부터 그날 아침까지 전부
    minutes: dict[str, float]  # 직접 고른 시청 분 (같은 키)

    def n(self, key: str, action: str) -> int:
        return self.counts.get((key, action), 0)


def _action_of(log: WatchLog) -> str | None:
    if log.how_started == "chosen":
        return "chosen"
    if log.how_started != "plan":
        return None
    by_feedback = {"like": "like", "dislike": "dislike", "next": "later", "help": "no"}
    return by_feedback.get(log.feedback, "accept")


def gather_evidence(session: Session, senior_id: str, start: date, end: date) -> _Evidence:
    """start 일 0시 ~ end 일 0시 사이의 시청·반응 기록을 시리즈별·장르별로 센다."""
    logs = session.scalars(
        select(WatchLog)
        .where(
            WatchLog.senior_id == senior_id,
            WatchLog.started_at >= datetime.combine(start, time.min),
            WatchLog.started_at < datetime.combine(end, time.min),
            WatchLog.cancelled.is_(False),
        )
        .order_by(WatchLog.started_at, WatchLog.id)
    )
    counts: dict[tuple[str, str], int] = defaultdict(int)
    minutes: dict[str, float] = defaultdict(float)
    for log in logs:
        action = _action_of(log)
        if action is None:
            continue
        for key in (log.series_key, f"g:{log.genre}"):
            counts[(key, action)] += 1
            if action == "chosen":
                minutes[key] += log.watched_min
    return _Evidence(dict(counts), dict(minutes))


def _why_added(slot: dict, ev: _Evidence, removed: list[dict]) -> list[str]:
    """새로 들어온 칸의 이유: 그 방송에 대한 반응 → 같은 장르에 대한 반응 → 빈 자리 순."""
    out, seen = [], set()
    key, genre = slot["series_key"], slot["genre"]
    for scope, label in ((key, "이 방송"), (f"g:{genre}", f"{genre} 장르")):
        parts = []
        if ev.n(scope, "chosen"):
            parts.append(
                f"직접 채널을 바꿔 {ev.n(scope, 'chosen')}번 봄 ({round(ev.minutes.get(scope, 0))}분)"
            )
        if ev.n(scope, "like"):
            parts.append(f"하트 {ev.n(scope, 'like')}번")
        if ev.n(scope, "accept"):
            parts.append(f"끝까지 {ev.n(scope, 'accept')}번 봄")
        if parts and tuple(parts) not in seen:  # 장르 전체가 이 방송 하나뿐이면 한 줄만
            seen.add(tuple(parts))
            out.append(f"{label}: " + " · ".join(parts))
    if not out:
        gone = [r["title"] for r in removed]
        out.append(
            f"빠진 칸({', '.join(gone)}) 자리에 다음 순위 방송이 들어옴"
            if gone
            else "취향 점수 순위가 바뀌어 새로 들어옴"
        )
    return out


def _why_removed(slot: dict, ev: _Evidence, paused_now: dict[str, str]) -> list[str]:
    out = []
    key, genre = slot["series_key"], slot["genre"]
    rejects = [(a, ev.n(key, a)) for a in ("no", "later", "dislike") if ev.n(key, a)]
    if rejects:
        out.append("이 방송: " + " · ".join(f"'{ACTION_LABEL[a]}' {n}번" for a, n in rejects))
    if slot["title"] in paused_now:
        out.append(
            f"같은 방송을 {config.REJECT_COUNT}번 거절 → {paused_now[slot['title']]} 전까지 쉬어 가기 (다시 권하지 않음)"
        )
    genre_rejects = sum(ev.n(f"g:{genre}", a) for a in ("no", "later", "dislike"))
    if not rejects and genre_rejects:
        out.append(f"{genre} 장르: 거절 {genre_rejects}번")
    if not out:
        out.append("다른 방송의 취향 점수가 더 높아져 밀려남")
    return out


def diff_days(base: dict, cur: dict, ev: _Evidence) -> dict:
    """두 날의 아침 하루표 비교 (시리즈 기준): 새로 들어온 칸·빠진 칸·그대로인 칸 + 장르별 분 + 이유."""
    old = {s["series_key"]: s for s in base["schedule"]}
    new = {s["series_key"]: s for s in cur["schedule"]}
    paused_now = {p["title"]: p["until"] for p in cur["profile"]["paused"]}
    removed = [
        {**_brief(s), "because": _why_removed(s, ev, paused_now)} for k, s in old.items() if k not in new
    ]
    added = [
        {
            **_brief(s),
            "because": _why_added(s, ev, removed),
            "engine_reason": s["engine_reason"],
        }
        for k, s in new.items()
        if k not in old
    ]
    genres = sorted({s["genre"] for s in (*old.values(), *new.values())})
    by_genre = lambda day: {
        g: round(sum(_span(s) for s in day["schedule"] if s["genre"] == g)) for g in genres
    }
    before, after = by_genre(base), by_genre(cur)
    return {
        "since_day": base["day_no"],
        "added": added,
        "removed": removed,
        "kept": [s["title"] for k, s in new.items() if k in old],
        "genre_minutes": [
            {"genre": g, "before": before[g], "after": after[g]} for g in genres if before[g] != after[g]
        ],
        "summary": _summary(base, cur, added, removed),
    }


def _brief(s: dict) -> dict:
    return {k: s[k] for k in ("start", "end", "title", "channel_id", "genre", "kind")}


def _span(s: dict) -> float:
    a, b = (datetime.strptime(s[k], "%H:%M") for k in ("start", "end"))
    return ((b - a).total_seconds() / 60) % (24 * 60)


def _summary(base: dict, cur: dict, added: list[dict], removed: list[dict]) -> str:
    if not added and not removed:
        return f"{base['day_no']}일차와 같은 하루표예요"
    parts = []
    if added:
        parts.append(f"새로 들어옴 {len(added)}칸 ({', '.join(a['title'] for a in added)})")
    if removed:
        parts.append(f"빠짐 {len(removed)}칸 ({', '.join(r['title'] for r in removed)})")
    match = f"진짜 취향과 맞는 시간 {round(base['taste_match'] * 100)}% → {round(cur['taste_match'] * 100)}%"
    return f"{base['day_no']}일차 → {cur['day_no']}일차: " + " · ".join(parts) + f" · {match}"


# ───────── 전체 흐름 ─────────


def run_journey(
    days: int = DEFAULT_DAYS, show: tuple[int, ...] = DEFAULT_SHOW, persona: Persona = PERSONA
) -> dict:
    """가상 어르신을 1일차부터 days 일차까지 살게 하고, show 일차의 아침 하루표와 그 사이 바뀐 것·이유를 돌려준다.
    days 일차 아침 하루표까지 짠다 (마지막 날 반응은 다음 날에만 쓰이므로 만들지 않음)."""
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"days 는 1~{MAX_DAYS}")
    show = tuple(sorted({n for n in show if 1 <= n <= days} | {1}))
    views: dict[int, dict] = {}
    timeline = []
    yesterday: set[str] | None = None
    rejected: set[str] = set()
    with journey_session(days, persona) as session:
        for n in range(1, days + 1):
            day = FIRST_DAY + timedelta(days=n - 1)
            profile = _profile_view(session, persona.id, day) if n in show else None
            if n < days:
                morning, events = live_day(session, persona, day, rejected)
            else:
                morning, events = service.schedule_for_day(session, persona.id, day).items, []
            match = taste_match(session, persona, morning)
            today = {_series(session, x.program_id) for x in morning}
            counts: dict[str, int] = defaultdict(int)
            for e in events:
                counts[e["action"]] += 1
            timeline.append(
                {
                    "day_no": n,
                    "date": day.isoformat(),
                    "slots": len(morning),
                    "taste_match": match,
                    "new_vs_yesterday": None if yesterday is None else len(today - yesterday),
                    "reactions": dict(counts),
                }
            )
            yesterday = today
            if n in show:
                views[n] = {
                    "day_no": n,
                    "date": day.isoformat(),
                    "schedule": [_slot_view(session, x) for x in morning],
                    "profile": profile,
                    "taste_match": match,
                    "reactions": events,
                    "same_day_replans": _replans(session, persona.id, day),
                    "changes": None,
                }
        for prev, cur in pairwise(show):
            # 엔진은 지난 기록 전부로 취향을 계산하므로 이유도 1일차부터 그날 아침까지의 기록으로 센다
            ev = gather_evidence(session, persona.id, FIRST_DAY, FIRST_DAY + timedelta(days=cur - 1))
            views[cur]["changes"] = diff_days(views[prev], views[cur], ev)
            new_keys = {s["series_key"] for s in views[cur]["schedule"]} - {
                s["series_key"] for s in views[prev]["schedule"]
            }
            for s in views[cur]["schedule"]:
                s["is_new"] = s["series_key"] in new_keys
        for s in views[show[0]]["schedule"]:
            s["is_new"] = False
    return {
        "source": "demo",
        "source_label": SOURCE_LABEL,
        "audience": AUDIENCE_LABEL,
        "epg": EPG_LABEL,
        "heart": HEART_NOTE,
        "persona": {
            "id": persona.id,
            "name": persona.name,
            "age": persona.age,
            "interests": list(persona.interests),
            "hidden_taste": {"likes": sorted(persona.likes), "dislikes": sorted(persona.dislikes)},
            "behavior": persona.behavior(),
        },
        "shown": list(show),
        "days": [views[n] for n in show],
        "timeline": timeline,
    }
