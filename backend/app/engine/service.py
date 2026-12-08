"""엔진 전체 흐름: DB 에서 읽기 → 취향 → 하루표 짜기 → (기준표 판정) → plan_items 저장 → API 응답 모양.

- make_schedule(): 하루표 API 용 (판정 없이 빠르게)
- plan_day(): 확인 화면·테스트용 (기준표 판정까지)
- now_next() / record_feedback(): 지금·다음 꺼내기, 칸 반응 기록 후 지금 칸 고정으로 다시 짜기 (D62)
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.orm import Session

from ..contracts.rest import FeedbackRequest, NowNextResponse, ScheduleItem, ScheduleResponse
from ..models.db import Channel, LgContent, PlanItem, PlanVersion, Program, Senior, UserRule, WatchLog
from . import config, zone_fav, zone_signal
from .breaks import in_break, parse_breaks
from .genres import genres_of
from .plan import NORMAL, Entry, Plan
from .planner import BUDGET, build_plan, wake_and_sleep
from .preference import Profile, build_profile
from .quality import Report, check_plan
from .reason import explain
from .rules import RuleSet
from .scoring import score_program


class SeniorNotFound(LookupError):
    pass


@dataclass
class DayInputs:
    """하루표 계산에 들어가는 것 전부 (항상 같은 순서로 읽음 — 기준표 M6)."""

    senior: Senior
    programs: list[Program]
    lg_contents: list[LgContent]
    profile: Profile
    rules: RuleSet
    day: date
    numbered_channels: set[str]  # 리모컨 번호가 있는 채널 (기준표 M8)
    favorites: list[tuple[str, str]] = field(
        default_factory=list
    )  # ZONE 에서 정한 종목·팀·가수 (D86, ZONE 편성만)
    signals: list = field(default_factory=list)  # ZONE 에서 고른 방향 (D97 zone_signal.Signal, ZONE 편성만)
    recent_logs: list = field(default_factory=list)  # 최근 며칠 기록 (D104 zone_recent, ZONE 편성만)
    # 팀원 엔진 v2 를 켰을 때(ENGINE_VERSION=v2) ZONE 이 쓸 v2 입력·점수 (zone_core 만 씀, D103)
    v2: Any = None


def past_programs(session: Session, logs: list[WatchLog], day_start: datetime) -> list[Program]:
    """장르 노출 보정용 지난 편성: 직접 고른 기록(취향 기록 범위 안) 시각에 방송 중이던 방송만.
    채널이 많아도 며칠 치 편성 전체를 읽지 않게 기록 시각으로 바로 거른다."""
    oldest = day_start - timedelta(days=config.MAX_AGE_DAYS + 1)
    times = sorted(
        {lg.started_at for lg in logs if lg.how_started == "chosen" and oldest <= lg.started_at < day_start}
    )
    out: dict[str, Program] = {}
    for i in range(0, len(times), 200):  # SQL 조건 수 제한
        airing = or_(*(and_(Program.start <= t, Program.end > t) for t in times[i : i + 200]))
        for p in session.scalars(select(Program).where(airing)):
            out[p.id] = p
    return sorted(out.values(), key=lambda p: (p.start, p.channel_id, p.id))


def load_inputs(session: Session, senior_id: str, day: date) -> DayInputs:
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    day_start = datetime.combine(day, time.min)
    day_end = max(
        day_start + timedelta(days=1), wake_and_sleep(senior, day)[1]
    )  # 취침이 다음 날이면 그때까지
    programs = list(
        session.scalars(
            select(Program)
            .where(Program.start >= day_start, Program.start < day_end)
            .order_by(Program.start, Program.channel_id, Program.id)
        )
    )
    logs = list(
        session.scalars(
            select(WatchLog)
            .where(WatchLog.senior_id == senior_id, WatchLog.started_at < day_start)
            .order_by(WatchLog.started_at, WatchLog.id)
        )
    )
    rules = list(
        session.scalars(select(UserRule).where(UserRule.senior_id == senior_id).order_by(UserRule.id))
    )
    lg = list(session.scalars(select(LgContent).order_by(LgContent.id)))
    numbered = {c.id for c in session.scalars(select(Channel)) if c.number is not None}
    profile = build_profile(
        logs, senior, day, rules, past_programs(session, logs, day_start)
    )  # rules: 쉬어가기 되돌리기(unpause), 지난 편성: 장르 노출 보정(D57)
    return DayInputs(
        senior,
        programs,
        lg,
        profile,
        RuleSet(rules, day, senior.wake_time),
        day,
        numbered,
        zone_fav.load(session, senior_id),
        zone_signal.load(session, senior_id),
        v2=_v2_inputs(session, senior_id, day),
    )


def _v2_inputs(session: Session, senior_id: str, day: date) -> Any:
    """ENGINE_VERSION=v2 면 팀원 v2 입력(점수 캐시 포함)을 같이 싣는다 (D107). v1 이면 None."""
    from . import zone_core  # zone_core 가 이 파일을 읽으므로 여기서

    if zone_core.engine() != "v2":
        return None
    from ..engine_v2.service import load_inputs as v2_load

    return zone_core._V2(v2_load(session, senior_id, day))


def whole_plan(i: DayInputs) -> Plan:
    """그날 하루 전체를 지금 엔진으로 짠다 (D107). 처음 짜기·다시 짜기 모두 여기를 거쳐 한 엔진만 쓴다.
    v2 면 팀원 v2 build_plan 결과를 우리 Plan 모양으로 옮긴다 (저장·변경 기록·지금 칸 고정은 그대로 v1 것)."""
    if i.v2 is None:
        return build_plan(i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels)
    from ..engine_v2.planner import build_plan as v2_build
    from ..engine_v2.reason import make_reason as v2_reason
    from .plan import PIN

    x = i.v2.x
    raw = v2_build(x.programs, x.lg, x.senior, x.profile, x.rules, i.day, x.extra)
    entries = [
        Entry(
            e.program_id,
            e.channel_id,
            e.title,
            e.start,
            e.end,
            e.score,
            e.kind,
            source=e.source,
            role=PIN if e.pinned else NORMAL,
            reason=v2_reason(e, x.profile),
        )
        for e in raw
        if _v1_rules_allow(i, e)
    ]
    return Plan(
        entries,
        floor=0.0,
        budget_min=i.profile.daily_budget_min,
        hours=set(),
        knows_taste=True,
        day=i.day,
        scores={e.program_id: e.score for e in raw},
    )


def plan_day(session: Session, senior_id: str, day: date) -> tuple[Plan, Report]:
    """하루표 + 기준표 판정 (확인 화면·테스트용)."""
    i = load_inputs(session, senior_id, day)
    return check_plan(i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels)


def make_schedule(
    session: Session,
    senior_id: str,
    day: date,
    reason: str = "하루표 조회",
    now: datetime | None = None,
    freed: tuple[datetime, datetime] | None = None,
) -> ScheduleResponse:
    """하루표 API 응답을 만들고 plan_items 에 저장한다 (같은 날 것은 새로 덮어씀).
    now(가상 시각)를 주면 그 전에 시작한 칸은 그대로 두고 뒤만 다시 짬 (D60). 없으면 하루 전체를 새로 짬."""
    i = load_inputs(session, senior_id, day)
    if now is None:
        plan = whole_plan(i)
    else:
        plan = replan_after(session, i, now, freed)
    return save_and_respond(session, senior_id, day, plan, reason)


def replan_after(
    session: Session, i: DayInputs, now: datetime, freed: tuple[datetime, datetime] | None = None
) -> Plan:
    """지금 칸 고정 (D60): 저장된 하루표에서 now 전에 시작한 칸(지난 칸 + 지금 칸)은 그대로 두고,
    lock_end = max(now, 지금 칸 끝) 이후에 시작하는 칸만 다시 짠다. 고정 칸 시간은 하루 상한에서 빼고,
    고정 칸 시리즈는 다시 넣지 않는다 (M4). 저장본이 없으면 처음부터 짬."""
    saved = list(
        session.scalars(
            select(PlanItem)
            .where(PlanItem.senior_id == i.senior.id, PlanItem.date == i.day.isoformat())
            .order_by(PlanItem.start, PlanItem.program_id)
        )
    )
    if not saved:
        return whole_plan(i)
    locked = [x for x in saved if x.start is not None and x.end is not None and x.start <= now]
    entries = [e for e in (_locked_entry(session, x) for x in locked) if e is not None]
    return replan_locked(i, entries, max([now, *(x.end for x in locked)]), freed)


def replan_locked(
    i: DayInputs, entries: list[Entry], lock_end: datetime, freed: tuple[datetime, datetime] | None = None
) -> Plan:
    """replan_after 의 계산 부분 (DB 없이): 고정 칸 entries 는 그대로, lock_end 이후 시작하는 칸만 다시 짠다."""
    series = {_series_of(e) for e in entries}
    # 고정 칸 시리즈·LG 콘텐츠는 다시 안 넣음 (M4 · 같은 LG 1번)
    minutes = lambda kinds: sum(e.minutes for e in entries if e.kind in kinds)
    prof = i.profile
    profile = replace(
        prof,
        daily_budget_min=max(0.0, prof.daily_budget_min - minutes(("pick", "fill", "lg"))),
        focus_budget_min=None
        if prof.focus_budget_min is None
        else max(0.0, prof.focus_budget_min - minutes(("pick",))),
    )
    # 먼저 하루 전체를 지금 입력으로 짜 본다: 고정 시각 전 칸이 고정 칸과 똑같으면 그 하루표의 뒤를 그대로 씀.
    # 수락·좋아요처럼 그날 입력이 안 바뀌는 반응이면 뒤 칸이 흔들리지 않는다 (D80). 다르면 고정 뒤만 다시 짬
    whole = whole_plan(i)
    if _same_slots([e for e in whole.entries if e.start < lock_end], entries):
        rest = whole
    elif (
        i.v2 is not None
    ):  # v2 는 규칙에 '이 시각 뒤만'이 없어 하루 전체에서 뒤 칸만 꺼냄 (고정 칸 시리즈 빼고)
        rest = whole
        rest.entries = [e for e in whole.entries if _series_of(e) not in series]
    else:
        rules = RuleSet(i.rules.rows, i.day, i.senior.wake_time, not_before=lock_end, locked_series=series)
        rules.drop_prefers_met(
            [(e.start, genres_of(e.source)) for e in entries]
        )  # 고정 칸이 이미 채운 시간대 규칙
        rest = build_plan(i.programs, i.lg_contents, i.senior, profile, rules, i.day, i.numbered_channels)
    rest.entries = sorted(
        entries + [e for e in rest.entries if e.start >= lock_end], key=lambda e: (e.start, e.program_id)
    )
    if freed is not None:
        _replace_freed(rest, i, profile, lock_end, freed)
    return rest


def _v1_rules_allow(i: DayInputs, e) -> bool:
    """v2 가 아직 안 지키는 어르신 규칙을 우리가 한 번 더 거름 (D107): 식사·약 같은 고정 비움 시간, 'LG 이거 빼 줘',
    '그만 볼래' 뒤, 쉬어가기(반복 거절), 리모컨 번호 없는 채널. 빠진 자리는 비워 둠 (v2 가 다시 채우지 않음)."""
    p = e.source
    key = p.series_key if isinstance(p, Program) else e.program_id
    pinned = i.rules.is_pinned(key)
    if not i.rules.allows_start(e.start) or i.rules.blocks(key, genres_of(p) if p is not None else []):
        return False
    if in_break(e.start, parse_breaks(i.senior)):
        return False
    if isinstance(p, Program):
        if p.channel_id not in i.numbered_channels:
            return False
        if key in i.profile.paused and not pinned:
            return False
    return True


def _series_of(e: Entry) -> str:
    return e.source.series_key if isinstance(e.source, Program) else e.program_id


def _same_slots(a: list[Entry], b: list[Entry]) -> bool:
    key = lambda e: (e.start, e.end, e.program_id, e.kind)
    return sorted(map(key, a)) == sorted(map(key, b))


def _replace_freed(
    plan: Plan, i: DayInputs, profile: Profile, lock_end: datetime, freed: tuple[datetime, datetime]
) -> None:
    """'다음에'로 빠진 칸 자리 대신 채우기 (결정 D66). 빠진 칸 시간에 방송 칸이 없으면, 하루 상한(S3) 때문에만
    빠진 방송 중 그 시간과 겹치는 1편을 상한 + REPLACE_OVER_CAP_MIN 분 안에서 넣는다 (점수 높은 순 → 시작 → ID).
    다른 칸과 겹치거나 이미 나온 시리즈면 안 넣음 (M1·M4). 넘긴 분은 확인 화면 S3 메모에 남김."""
    extra = config.REPLACE_OVER_CAP_MIN
    start, end = freed
    if extra <= 0 or any(e.kind == "pick" and e.start < end and start < e.end for e in plan.entries):
        return
    after = [e for e in plan.entries if e.start >= lock_end]
    spent = sum(e.minutes for e in after)
    spent_picks = sum(e.minutes for e in after if e.kind == "pick")
    focus = profile.focus_budget_min
    series = {getattr(e.source, "series_key", None) for e in plan.entries}
    best = None
    for p in i.programs:
        if plan.dropped.get(p.id) != BUDGET or p.start < lock_end or not (p.start < end and start < p.end):
            continue
        if plan.scores.get(p.id, 0.0) < plan.floor or p.series_key in series:
            continue
        if any(e.start < p.end and p.start < e.end for e in plan.entries):
            continue
        m = round((p.end - p.start).total_seconds() / 60)
        if spent + m > profile.daily_budget_min + extra:
            continue
        if focus is not None and spent_picks + m > focus + extra:
            continue
        key = (-plan.scores[p.id], p.start, p.id)
        if best is None or key < best[0]:
            best = (key, p)
    if best is None:
        return
    p = best[1]
    s = score_program(p, profile, i.senior.family_picks or [])
    e = Entry(p.id, p.channel_id, p.title, p.start, p.end, s.score, "pick", scored=s, source=p)
    r = explain(e, plan.knows_taste, plan.favorite_genre)
    e.reason, e.basis = r.text, r.basis
    plan.entries = sorted([*plan.entries, e], key=lambda x: (x.start, x.program_id))
    plan.dropped.pop(p.id, None)
    over = spent + e.minutes - profile.daily_budget_min
    if over > 0:
        plan.notes["S3"] = (
            f"'다음에'로 빠진 칸 대신 {p.title} — 하루 상한 {over:.0f}분 넘김 (D66, 최대 {extra}분)"
        )


def _locked_entry(session: Session, x: PlanItem) -> Entry | None:
    """저장된 칸 → 하루표 칸 (이유는 저장된 그대로)."""
    src = session.get(Program, x.program_id) or session.get(LgContent, x.program_id)
    if src is None:
        return None
    channel = src.channel_id if isinstance(src, Program) else src.source
    return Entry(
        x.program_id, channel, src.title, x.start, x.end, x.score, x.kind, source=src, reason=x.reason
    )


def save_and_respond(
    session: Session, senior_id: str, day: date, plan: Plan, reason: str = "하루표 조회"
) -> ScheduleResponse:
    """하루표 응답을 만들고 plan_items 를 새로 덮어씀. 칸이 바뀌었으면 변경 기록(plan_versions)에 한 줄."""
    items = to_items(session, plan)
    record_version(session, senior_id, day, plan, reason)
    session.execute(delete(PlanItem).where(PlanItem.senior_id == senior_id, PlanItem.date == day.isoformat()))
    session.add_all(
        PlanItem(
            senior_id=senior_id,
            date=day.isoformat(),
            program_id=i.program_id,
            score=i.score,
            reason=i.reason,
            kind=i.kind,
            start=i.start,
            end=i.end,
        )
        for i in items
    )
    session.commit()
    return ScheduleResponse(senior_id=senior_id, date=day.isoformat(), items=items)


def to_items(session: Session, plan: Plan) -> list[ScheduleItem]:
    """하루표(또는 ZONE 편성표) 칸 → API 칸 모양 (저장 안 함)."""
    numbers = {c.id: c.number for c in session.scalars(select(Channel))}
    return [
        ScheduleItem(
            program_id=e.program_id,
            channel_id=e.channel_id,
            channel_number=numbers.get(e.channel_id),
            title=e.title,
            start=e.start,
            end=e.end,
            score=round(e.score, 3),
            reason=e.reason,
            kind=e.kind,
        )
        for e in plan.entries
    ]


def record_version(
    session: Session, senior_id: str, day: date, plan: Plan, reason: str
) -> PlanVersion | None:
    """지난 저장본(plan_items)과 비교해 칸이 바뀌었으면 새 버전을 남긴다 (처음이면 버전 1). 안 바뀌었으면 None.
    같은 방송이라도 시작·끝 시각이나 종류(pick/fill/lg)가 바뀌면 '바뀜'."""
    old = {
        i.program_id: (i.kind, i.start, i.end)
        for i in session.scalars(
            select(PlanItem).where(PlanItem.senior_id == senior_id, PlanItem.date == day.isoformat())
        )
    }
    new = {e.program_id: e for e in plan.entries}
    last = session.scalars(
        select(PlanVersion)
        .where(PlanVersion.senior_id == senior_id, PlanVersion.date == day.isoformat())
        .order_by(PlanVersion.version.desc())
    ).first()
    added = [e for pid, e in new.items() if pid not in old]
    removed = sorted(old.keys() - new.keys())
    moved = [e for pid, e in new.items() if pid in old and old[pid] != (e.kind, e.start, e.end)]
    if last is not None and not added and not removed and not moved:
        return None
    changes = (
        [
            {
                "change": "추가",
                "program_id": e.program_id,
                "title": e.title,
                "start": e.start.isoformat(),
                "why": e.reason,
            }
            for e in added
        ]
        + [
            {
                "change": "바뀜",
                "program_id": e.program_id,
                "title": e.title,
                "start": e.start.isoformat(),
                "why": e.reason,
            }
            for e in moved
        ]
        + [
            {
                "change": "빠짐",
                "program_id": pid,
                "title": _title(session, pid),
                "start": "",
                "why": plan.dropped.get(pid, "다시 계산하며 다른 칸으로 바뀜"),
            }
            for pid in removed
        ]
    )
    version = PlanVersion(
        senior_id=senior_id,
        date=day.isoformat(),
        version=(last.version + 1) if last else 1,
        reason=reason,
        changes=changes,
    )
    session.add(version)
    return version


def _title(session: Session, program_id: str) -> str:
    p = session.get(Program, program_id) or session.get(LgContent, program_id)
    return p.title if p else program_id


# ── 지금·다음 + 평가 보내기 (F2, D62) ──

FEEDBACK_LOG = {  # action → (feedback, end_reason). how_started 는 전부 plan (하루표 칸에 대한 반응)
    "accept": ("none", "completed"),
    "later": ("next", "skipped"),
    "no": ("help", "help_cancel"),
    "like": ("like", "completed"),
    "dislike": ("dislike", "completed"),
}


class ProgramNotFound(LookupError):
    pass


def plan_day_of(senior: Senior, at: datetime) -> date:
    """가상 시각이 속한 하루표 날짜: 전날 취침(자정 넘는 분) 전이면 전날 하루표."""
    prev = at.date() - timedelta(days=1)
    return prev if at < wake_and_sleep(senior, prev)[1] else at.date()


def now_next(session: Session, senior_id: str, at: datetime) -> NowNextResponse:
    """저장된 하루표에서 지금 칸·다음 칸·그다음 2칸을 꺼낸다 (다시 안 짬 → 지금 칸이 흔들리지 않음).
    그날 저장본이 없으면 한 번 짜서 저장."""
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    day = plan_day_of(senior, at)
    items = saved_items(session, senior_id, day)
    if items is None:
        items = make_schedule(session, senior_id, day).items
    now = next((x for x in items if x.start <= at < x.end), None)
    later = [x for x in items if x.start > at]
    return NowNextResponse(
        senior_id=senior_id,
        at=at,
        now=now,
        next=later[0] if later else None,
        upcoming=later[1:3],
        state=lineup_state(session, senior, day, now is not None, bool(later)),
    )


def lineup_state(session: Session, senior: Senior, day: date, has_now: bool, has_later: bool) -> str:
    """지금 방송 없음(nothing_now·empty)과 편성 정보 자체가 없음(info_unavailable)을 가른다 (D90).
    그날 기상~취침에 시작하는 방송이 편성표에 한 편도 없으면 '정보 없음' — 방송이 없는 날로 치지 않음."""
    if has_now:
        return "airing"
    wake, sleep = wake_and_sleep(senior, day)
    known = session.scalar(select(Program.id).where(Program.start >= wake, Program.start < sleep).limit(1))
    if known is None:
        return "info_unavailable"
    return "nothing_now" if has_later else "empty"


def saved_items(session: Session, senior_id: str, day: date) -> list[ScheduleItem] | None:
    """plan_items 저장본 → ScheduleItem 목록 (시작 순). 저장본이 없으면 None."""
    rows = list(
        session.scalars(
            select(PlanItem)
            .where(PlanItem.senior_id == senior_id, PlanItem.date == day.isoformat())
            .order_by(PlanItem.start, PlanItem.program_id)
        )
    )
    if not rows:
        return None
    numbers = {c.id: c.number for c in session.scalars(select(Channel))}
    out = []
    for x in rows:
        e = _locked_entry(session, x)
        if e is None or x.start is None or x.end is None:
            continue
        out.append(
            ScheduleItem(
                program_id=x.program_id,
                channel_id=e.channel_id,
                channel_number=numbers.get(e.channel_id),
                title=e.title,
                start=x.start,
                end=x.end,
                score=round(x.score, 3),
                reason=x.reason,
                kind=x.kind,
            )
        )
    return out


class RuleNotFound(LookupError):
    """끌 규칙이 없음 → API 404."""


def set_prefer(
    session: Session, senior_id: str, genre: str, from_time: str, to_time: str, at: datetime
) -> ScheduleResponse:
    """시간대 장르 규칙 저장 (D70): 같은 장르의 켜진 규칙은 끄고(기록은 남김) 새로 저장 → at 뒤만 다시 짠 하루표."""
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    for r in _active_prefers(session, senior_id, genre):
        r.active = False
    session.add(
        UserRule(
            senior_id=senior_id,
            kind="prefer",
            target_type="genre",
            target=genre,
            from_time=from_time,
            to_time=to_time,
        )
    )
    session.commit()
    day = plan_day_of(senior, at)
    return make_schedule(
        session, senior_id, day, reason=f"시간대 규칙: {from_time}~{to_time} {genre}", now=at
    )


def clear_prefer(session: Session, senior_id: str, genre: str, at: datetime) -> ScheduleResponse:
    """시간대 장르 규칙 끄기 (기록은 남김) → at 뒤만 다시 짠 하루표. 켜진 규칙이 없으면 RuleNotFound."""
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    rows = _active_prefers(session, senior_id, genre)
    if not rows:
        raise RuleNotFound(genre)
    for r in rows:
        r.active = False
    session.commit()
    day = plan_day_of(senior, at)
    return make_schedule(session, senior_id, day, reason=f"시간대 규칙 끔: {genre}", now=at)


def _active_prefers(session: Session, senior_id: str, genre: str) -> list[UserRule]:
    return list(
        session.scalars(
            select(UserRule).where(
                UserRule.senior_id == senior_id,
                UserRule.kind == "prefer",
                UserRule.target == genre,
                UserRule.active.is_(True),
            )
        )
    )


class FeedbackRejected(ValueError):
    """평가를 받을 수 없음 (그날 하루표 칸이 아님 · 기상~취침 밖) → API 422."""


def record_feedback(session: Session, senior_id: str, req: FeedbackRequest) -> ScheduleResponse:
    """칸 반응을 시청 기록 한 줄로 남기고 (later 면 오늘만 빼기 규칙도), 지금 칸 고정으로 뒤만 다시 짠다.
    그날 기록은 그날 취향 계산에 안 들어가므로 좋아요·싫어요·수락은 다음 날부터, '다음에'는 바로 반영.
    레드팀 H3 (D64): 그 어르신의 그날 저장 하루표 칸만 받음 · at 은 그날 기상~취침 안 · 본 시간은 칸 길이까지 ·
    같은 (칸, 행동)은 그 하루표 날짜에 1번만 셈 (연타는 기록 없이 지금 하루표 그대로 돌려줌)."""
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    src = session.get(Program, req.program_id) or session.get(LgContent, req.program_id)
    if src is None:
        raise ProgramNotFound(req.program_id)
    day = plan_day_of(senior, req.at)
    wake, sleep = wake_and_sleep(senior, day)
    if not (wake <= req.at < sleep):
        raise FeedbackRejected(f"기상~취침 밖 시각이에요: {req.at:%Y-%m-%d %H:%M}")
    slot = session.scalars(
        select(PlanItem).where(
            PlanItem.senior_id == senior_id,
            PlanItem.date == day.isoformat(),
            PlanItem.program_id == req.program_id,
        )
    ).first()
    if slot is None or slot.start is None or slot.end is None:
        raise FeedbackRejected(f"그날 하루표에 없는 칸이에요: {req.program_id}")
    if isinstance(src, Program):
        channel, series, genres = src.channel_id, src.series_key, list(src.genres or [src.genre])
    else:
        channel, series, genres = src.source, src.id, [src.genre]
    minutes = (slot.end - slot.start).total_seconds() / 60
    feedback, end_reason = FEEDBACK_LOG[req.action]
    duplicate = session.scalars(
        select(WatchLog).where(
            WatchLog.senior_id == senior_id,
            WatchLog.series_key == series,
            WatchLog.feedback == feedback,
            WatchLog.end_reason == end_reason,
            WatchLog.how_started == "plan",
            WatchLog.started_at >= wake,
            WatchLog.started_at < sleep,
        )
    ).first()
    if duplicate is not None:
        return saved_items_response(session, senior_id, day)
    watched = req.watched_min if req.watched_min is not None else (minutes if req.action == "accept" else 0.0)
    session.add(
        WatchLog(
            senior_id=senior_id,
            channel_id=channel,
            series_key=series,
            genre=genres[0],
            genres=genres,
            cast=list(src.cast or []),
            started_at=req.at,
            watched_min=min(watched, minutes),
            feedback=feedback,
            how_started="plan",
            cancelled=False,
            end_reason=end_reason,
        )
    )
    if req.action == "later":
        session.add(
            UserRule(
                senior_id=senior_id,
                kind="skip_today",
                target_type="series",
                target=series,
                date=day.isoformat(),
            )
        )
    session.commit()
    freed = (slot.start, slot.end) if req.action == "later" and slot.start > req.at else None
    return make_schedule(session, senior_id, day, reason=f"평가: {req.action}", now=req.at, freed=freed)


class NothingToUndo(ValueError):
    """되돌릴 '오늘만 빼기'가 없음 → API 409."""


def undo_skip(session: Session, senior_id: str, program_id: str, at: datetime) -> ScheduleResponse:
    """'다음에'(오늘만 빼기) 되돌리기 (화면 03): 그날 그 시리즈의 skip_today 규칙을 끄고, 그 반응 기록(next·skipped)을
    지운 뒤 같은 at 으로 뒤만 다시 짠다. 입력이 빼기 전과 같아져 빼기 전 하루표로 돌아온다 (D80 같은 입력 = 같은 결과).
    at 전에 이미 시작한 칸은 고정이라, 뺀 방송 시각이 지났으면 그 칸은 안 돌아온다."""
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    src = session.get(Program, program_id) or session.get(LgContent, program_id)
    if src is None:
        raise ProgramNotFound(program_id)
    series = src.series_key if isinstance(src, Program) else src.id
    day = plan_day_of(senior, at)
    rules = list(
        session.scalars(
            select(UserRule).where(
                UserRule.senior_id == senior_id,
                UserRule.kind == "skip_today",
                UserRule.target == series,
                UserRule.date == day.isoformat(),
                UserRule.active.is_(True),
            )
        )
    )
    if not rules:
        raise NothingToUndo(f"오늘 뺀 방송이 아니에요: {program_id}")
    for r in rules:
        r.active = False
    wake, sleep = wake_and_sleep(senior, day)
    feedback, end_reason = FEEDBACK_LOG["later"]
    for log in session.scalars(
        select(WatchLog).where(
            WatchLog.senior_id == senior_id,
            WatchLog.series_key == series,
            WatchLog.feedback == feedback,
            WatchLog.end_reason == end_reason,
            WatchLog.how_started == "plan",
            WatchLog.started_at >= wake,
            WatchLog.started_at < sleep,
        )
    ):
        session.delete(log)
    session.commit()
    return make_schedule(session, senior_id, day, reason="되돌리기: later", now=at)


def schedule_for_day(
    session: Session, senior_id: str, day: date, at: datetime | None = None
) -> ScheduleResponse:
    """하루표 GET (레드팀 H1, D64): 그날 하루표 칸에 반응한 기록(how_started=plan)이 있으면 마지막 반응 시각을
    now 로 지금 칸 고정해서 다시 짬 → 반응 때 고정한 지난 칸·지금 칸은 그대로, 관심사·규칙이 바뀌면 그 뒤만 반영.
    반응이 없으면 하루 전체를 새로 짬 (전과 같음). 같은 입력이면 같은 결과 (M6).
    at(가상 시각, D65)을 주면 at 전에 시작한 칸도 고정 (마지막 반응과 at 중 늦은 쪽까지)."""
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise SeniorNotFound(senior_id)
    wake, sleep = wake_and_sleep(senior, day)
    last = session.scalar(
        select(WatchLog.started_at)
        .where(
            WatchLog.senior_id == senior_id,
            WatchLog.how_started == "plan",
            WatchLog.started_at >= wake,
            WatchLog.started_at < sleep,
        )
        .order_by(WatchLog.started_at.desc())
    )
    now = max((t for t in (last, at) if t is not None), default=None)
    return make_schedule(session, senior_id, day, now=now)


def saved_items_response(session: Session, senior_id: str, day: date) -> ScheduleResponse:
    """그날 저장본 그대로 (없으면 처음 짜서 저장). 하루표 GET 이 지금 칸 고정을 깨지 않게 (레드팀 H1, D64)."""
    items = saved_items(session, senior_id, day)
    if items is None:
        return make_schedule(session, senior_id, day)
    return ScheduleResponse(senior_id=senior_id, date=day.isoformat(), items=items)
