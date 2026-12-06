"""기준표 판정 (QUALITY.md): 하루표 하나를 M1~M9(반드시)·S1~S10(목표)로 검사하고 가치 지표를 잰다.

엔진이 남긴 기록(Plan.notes)은 "왜 못 지켰는지" 설명에만 쓰고, 통과 여부는 하루표 칸을 직접 보고 판정한다.
check_plan() 은 하루표를 세 번 짠다: 원래대로 / 입력 순서를 뒤집어서(M6) / LG 콘텐츠 없이(M7).
"""

import itertools
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from ..models.db import LgContent, Program, Senior
from . import config
from .diversity import genre_cap, genre_minutes_share
from .gaps import hour_marks
from .genres import genres_of, same_episode
from .plan import NOVELTY, PIN, REPRESENTATIVE, RULED, Entry, Plan
from .planner import build_plan
from .preference import Profile, band_of
from .rules import RuleSet
from .scoring import score_lg, score_program

TASTE_BASIS = (
    "series",
    "cast:",
    "genre:",
    "timeslot",
    "representative",
    "channel",
)  # channel = 직접 골라 본 채널 (D96)


def _clock(text) -> time | None:
    """판정용 시각 읽기 (엔진 breaks.parse_hhmm 안 씀 — 자기 채점 금지). H:MM·HH:MM·HH:MM:SS, 24:00=00:00, 깨지면 None."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", text) if isinstance(text, str) else None
    if not m:
        return None
    h, mi, se = int(m[1]), int(m[2]), int(m[3] or 0)
    if h == 24 and mi == 0 and se == 0:
        return time(0, 0)
    return time(h, mi, se) if h < 24 and mi < 60 and se < 60 else None


@dataclass
class Check:
    ok: bool | None  # None = 해당 없음
    detail: str = ""


@dataclass
class Report:
    must: dict[str, Check] = field(default_factory=dict)
    goals: dict[str, Check] = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)


def check_plan(
    programs: list[Program],
    lg_contents: list[LgContent],
    senior: Senior,
    profile: Profile,
    rules: RuleSet,
    day: date,
    numbered_channels: set[str] | None = None,
) -> tuple[Plan, Report]:
    """하루표를 짜고 기준표로 판정한다 (M6·M7 확인을 위해 두 번 더 짠다)."""
    nums = numbered_channels
    plan = build_plan(programs, lg_contents, senior, profile, rules, day, nums)
    again = build_plan(
        list(reversed(programs)), list(reversed(lg_contents)), senior, profile, rules, day, nums
    )
    no_lg = build_plan(programs, [], senior, profile, rules, day, nums)
    shape = lambda p: [(e.program_id, e.kind, e.start, e.end, e.reason) for e in p.entries]
    report = evaluate(
        plan,
        programs=programs,
        senior=senior,
        profile=profile,
        rules=rules,
        same_when_rebuilt=shape(plan) == shape(again),
        same_without_lg=[e.program_id for e in plan.picks()] == [e.program_id for e in no_lg.picks()],
        numbered_channels=nums,
        lg_contents=lg_contents,
    )
    return plan, report


def evaluate(
    plan: Plan,
    programs: list[Program],
    senior: Senior,
    profile: Profile,
    rules: RuleSet,
    same_when_rebuilt: bool = True,
    same_without_lg: bool = True,
    numbered_channels: set[str] | None = None,
    lg_contents: list[LgContent] | None = None,
) -> Report:
    day = plan.day or (plan.entries[0].start.date() if plan.entries else date.today())
    f = Facts.of(senior, rules, profile, day)
    r = Report()
    r.must["M1"] = _no_overlap(plan.entries)
    r.must["M2"] = _rules_kept(plan, programs, senior, profile, f, numbered_channels)
    r.must["M3"] = _inside_hours(plan, f)
    r.must["M4"] = _series_once(plan.entries)
    r.must["M5"] = _reasons_true(plan, senior, profile, f)
    r.must["M6"] = Check(
        same_when_rebuilt, "" if same_when_rebuilt else "입력 순서만 바꿨는데 하루표가 달라짐"
    )
    r.must["M7"] = Check(same_without_lg, "" if same_without_lg else "LG 콘텐츠 때문에 방송 칸이 바뀜")
    r.must["M8"] = _numbered(plan, numbered_channels)
    r.must["M9"] = _not_empty(plan, programs, lg_contents or [], senior, profile, f, numbered_channels)

    r.goals["S1"] = _representative(plan)
    r.goals["S2"] = _genre_share(plan, profile)
    r.goals["S3"] = _budget(plan)
    r.goals["S9"] = _lg(plan, profile)
    r.goals["S10"] = _lg_count(plan)
    r.goals["S8"] = Check(True, f"채널 전환 {_switches(plan.entries)}번")
    r.goals["S4"] = _streak(plan, profile)
    r.goals["S5"] = _novelty(plan)
    r.goals["S6"] = _first_slot(plan, f)
    r.metrics = metrics(plan)
    return r


# ───────── 채점용 사실 (엔진 함수 없이 원자료에서 직접) ─────────


@dataclass(frozen=True)
class Facts:
    """M2·M3·M5·M9·S6 판정에 쓰는 사실. 엔진 함수(RuleSet·plan.hours·profile.tier·breaks·wake_and_sleep)를 쓰지 않고
    규칙 행(UserRule)·어르신 정보(Senior)·켜짐 비율(Profile.on_ratio)에서 직접 계산 (자기 채점 금지, 독립 리뷰 M-d).
    엔진에 버그가 있어도 채점이 같이 틀리지 않게."""

    wake: datetime
    sleep: datetime
    breaks: tuple[tuple[time, time | None], ...]  # 끝 None = 자정까지
    blocked_series: frozenset[str]
    blocked_genres: frozenset[str]
    pinned: frozenset[str]
    rest_from: datetime | None
    on_ratio: dict[int, float]
    prefers: tuple[tuple[str, datetime, datetime], ...] = ()  # (장르, 시작 이상, 끝 미만) — "아침엔 뉴스"

    @classmethod
    def of(cls, senior: Senior, rules, profile: Profile, day: date) -> "Facts":
        wake = datetime.combine(day, _clock(senior.wake_time) or time(6, 0))  # 깨진 값은 DB 기본값
        sleep = datetime.combine(day, _clock(senior.sleep_time) or time(22, 0))
        if sleep <= wake:  # 취침이 기상보다 이르면 다음 날 (D50)
            sleep += timedelta(days=1)
        breaks = []
        for text in senior.fixed_breaks or []:
            ab = [_clock(x) for x in text.split("-")] if isinstance(text, str) else []
            if len(ab) != 2 or None in ab or ab[0] == ab[1]:
                continue
            a, b = ab
            if a < b:
                breaks.append((a, b))
            elif (24 * 60 - a.hour * 60 - a.minute) + b.hour * 60 + b.minute <= 360:
                # 자정 넘김 (23:30-00:30, 6시간 이하만): 자정 전 조각은 끝=None 으로 표시
                breaks.append((a, None))
                if b != time(0, 0):
                    breaks.append((time(0, 0), b))
        rows = [r for r in getattr(rules, "rows", []) if r.active]
        today = day.isoformat()
        blocking = [r for r in rows if r.kind == "exclude" or (r.kind == "skip_today" and r.date == today)]
        blocked_series = frozenset(r.target for r in blocking if r.target_type == "series")
        return cls(
            wake=wake,
            sleep=sleep,
            breaks=tuple(sorted(breaks, key=lambda x: x[0])),
            blocked_series=blocked_series,
            blocked_genres=frozenset(r.target for r in blocking if r.target_type == "genre"),
            pinned=frozenset(r.target for r in rows if r.kind == "pin" and r.target_type == "series")
            - blocked_series,
            rest_from=_rest_from(rules, wake),
            on_ratio=dict(profile.on_ratio),
            prefers=_prefers(rows, day),
        )

    def blocks(self, series: str | None, genres: list[str]) -> bool:
        return series in self.blocked_series or any(g in self.blocked_genres for g in genres)

    def is_pinned(self, series: str | None) -> bool:
        return series in self.pinned

    def prefer_holds(self, genre: str, start: datetime, genres: list[str]) -> bool:
        return genre in genres and any(g == genre and a <= start < b for g, a, b in self.prefers)

    def allowed(self, start: datetime) -> bool:
        """'오늘은 그만 볼래' 전에 시작."""
        return self.rest_from is None or start < self.rest_from

    def in_day(self, start: datetime) -> bool:
        return self.wake <= start < self.sleep

    def _break_at(self, dt: datetime):
        return next(((a, b) for a, b in self.breaks if a <= dt.time() and (b is None or dt.time() < b)), None)

    def in_break(self, dt: datetime) -> bool:
        return self._break_at(dt) is not None

    def after_breaks(self, dt: datetime) -> datetime:
        while (hit := self._break_at(dt)) is not None:
            b = hit[1]
            dt = (
                datetime.combine(dt.date() + timedelta(days=1), time(0, 0))
                if b is None
                else datetime.combine(dt.date(), b)
            )
        return dt

    def viewing(self, hour: int) -> bool:
        """시청 시간대 = 켜짐 비율 '중간'(ON_MID) 이상. 패턴을 모르면 전부."""
        return not self.on_ratio or self.on_ratio.get(hour, 0.0) >= config.ON_MID

    def high(self, hour: int) -> bool:
        return bool(self.on_ratio) and self.on_ratio.get(hour, 0.0) >= config.ON_HIGH

    def first_high(self) -> datetime | None:
        """기상 이후 처음으로 켜짐 '높음'이 되는 시각 (기상 시각, 그다음 정시들)."""
        return next((m for m in hour_marks(self.wake, self.sleep) if self.high(m.hour)), None)


# ───────── 반드시 ─────────


def _no_overlap(entries: list[Entry]) -> Check:
    for a, b in itertools.pairwise(entries):
        if b.start < a.start:
            return Check(False, f"시간 순이 아님: {a.title} → {b.title}")
        if b.start < a.end:
            return Check(False, f"겹침: {a.title} · {b.title}")
    return Check(True)


def _prefers(rows, day: date) -> tuple[tuple[str, datetime, datetime], ...]:
    """시간대 장르 규칙을 규칙 행에서 직접 (엔진 RuleSet 안 씀). 끝이 시작보다 이르거나 같으면 다음 날."""
    out = set()
    for r in rows:
        if r.kind != "prefer" or r.target_type != "genre" or not (r.from_time and r.to_time):
            continue
        ta, tb = _clock(r.from_time), _clock(r.to_time)
        if ta is None or tb is None:
            continue  # 시각이 깨진 규칙은 없는 것으로
        a, b = datetime.combine(day, ta), datetime.combine(day, tb)
        out.add((r.target, a, b if b > a else b + timedelta(days=1)))
    return tuple(sorted(out, key=lambda x: (x[1], x[2], x[0])))


def _rest_from(rules: RuleSet, wake) -> datetime | None:
    """'오늘은 그만 볼래' 시각을 규칙 행(UserRule)에서 직접 계산 (엔진 RuleSet 함수 안 씀 — 자기 채점 금지).
    그날 켜진 rest_day 중 가장 이른 것, 날짜+시각. 기상 시각보다 이르면 다음 날 그 시각."""
    day = wake.date()
    moments = []
    for r in getattr(rules, "rows", []):
        if r.active and r.kind == "rest_day" and r.date == day.isoformat() and r.from_time:
            t = _clock(r.from_time)
            if t is None:
                continue
            at = datetime.combine(day, t)
            moments.append(at + timedelta(days=1) if at < wake else at)
    return min(moments, default=None)


def _rules_kept(plan, programs, senior, profile, f: Facts, numbered=None) -> Check:
    allowed = f.allowed
    for e in plan.entries:
        series = getattr(e.source, "series_key", None) or e.program_id  # LG 콘텐츠는 id 로 막음 (레드팀 H4)
        if f.blocks(series, genres_of(e.source)):
            return Check(False, f"'안 볼래' 위반: {e.title}")
        if not allowed(e.start):
            return Check(False, f"'오늘은 그만 볼래' 뒤에 시작: {e.title} {e.start:%m-%d %H:%M}")
    # '챙겨 줘'는 엔진 함수를 다시 쓰지 않고 규칙대로 직접 확인: 빠진 pin 은 (같은 회차가 더 좋은 쪽으로 있거나)
    # (겹치는 pin 이 점수가 더 높을 때 — 같으면 이른 시작 → ID)만 허용
    family = senior.family_picks or []
    rank = lambda p: (-score_program(p, profile, family).score, p.start, p.id)
    pinned = [
        p
        for p in programs
        if f.is_pinned(p.series_key)
        and f.in_day(p.start)
        and allowed(p.start)
        and not f.blocks(p.series_key, genres_of(p))
        and (numbered is None or p.channel_id in numbered)  # 채널 번호 없는 방송은 넣지 않음 (M8 이 먼저)
        and not f.in_break(p.start)  # 고정 비움 시간 시작도 넣지 않음 (M3 가 먼저)
    ]
    planned = {e.program_id for e in plan.entries}
    in_plan = [p for p in pinned if p.id in planned]
    for p in pinned:
        if p.id in planned:
            continue
        same_ep = any(same_episode(q, p) and rank(q) < rank(p) for q in in_plan)
        beaten = any(q.start < p.end and p.start < q.end and rank(q) < rank(p) for q in in_plan)
        if not (same_ep or beaten):
            return Check(False, f"'챙겨 줘' 빠짐: {p.title} {p.start:%H:%M}")
    # 시간대 장르("아침엔 뉴스"): 그 시간대에 넣을 수 있는 그 장르 방송이 있으면 하루표에 그 장르 칸이 있어야 함.
    # 넣을 수 있는 방송이 전부 챙겨 줘 칸과 겹칠 때만 빠져도 됨 (챙겨 줘가 먼저)
    pins = [e for e in plan.entries if e.role == PIN]
    for genre, a, b in f.prefers:
        if any(genre in genres_of(e.source) and a <= e.start < b for e in plan.entries):
            continue
        can = [
            p
            for p in programs
            if genre in genres_of(p)
            and a <= p.start < b
            and f.in_day(p.start)
            and allowed(p.start)
            and not f.blocks(p.series_key, genres_of(p))
            and (numbered is None or p.channel_id in numbered)
            and not f.in_break(p.start)
            and not any(e.start < p.end and p.start < e.end for e in pins)
        ]
        if can:
            return Check(False, f"'{genre}' 시간대 규칙 빠짐: {a:%H:%M}~{b:%H:%M} ({can[0].title} 가능)")
    return Check(True, f"챙겨 줘 {len(in_plan)}개 포함")


def _inside_hours(plan: Plan, f: Facts) -> Check:
    for e in plan.entries:
        if f.in_break(e.start):
            return Check(False, f"고정 비움 시간에 시작: {e.title} {e.start:%H:%M}")
        if not f.in_day(e.start):
            return Check(False, f"기상~취침 밖 시작: {e.title} {e.start:%H:%M}")
        if e.role not in RULED and not f.viewing(e.start.hour):
            return Check(False, f"시청 시간대 밖 시작: {e.title} {e.start:%H:%M}")
    return Check(True)


def _series_once(entries: list[Entry]) -> Check:
    """같은 회차 하루 1번 (회차를 모르면 같은 시리즈 1번 — genres.same_episode)."""
    seen: list = []
    for e in entries:
        if getattr(e.source, "series_key", None) is None:
            continue
        if any(same_episode(e.source, s) for s in seen):
            return Check(False, f"같은 회차 두 번: {e.title}")
        seen.append(e.source)
    return Check(True)


def _numbered(plan: Plan, numbered: set[str] | None) -> Check:
    """채널 번호가 없는 방송은 하루표에 없어야 함 (LG 콘텐츠는 상관없음)."""
    if numbered is None:
        return Check(None, "확인 안 함: 채널 번호표가 없음")
    bad = [e.title for e in plan.entries if isinstance(e.source, Program) and e.channel_id not in numbered]
    return Check(not bad, f"번호 없는 채널 방송: {', '.join(bad)}" if bad else "")


def _reasons_true(plan: Plan, senior: Senior, profile: Profile, f: Facts) -> Check:
    for e in plan.entries:
        if not e.reason:
            return Check(False, f"이유 없음: {e.title}")
        bad = [b for b in e.basis.split("+") if not _basis_holds(b, e, plan, senior, profile, f)]
        if bad:
            return Check(False, f"이유와 근거가 다름: {e.title} — {e.reason} ({bad[0]})")
    return Check(True)


def _basis_holds(b: str, e: Entry, plan: Plan, senior: Senior, profile: Profile, f: Facts) -> bool:
    src = e.source
    series = getattr(src, "series_key", None)
    kind, _, arg = b.partition(":")
    checks = {
        "fill": lambda: e.kind == "fill",
        "series": lambda: profile.series.get(series, 0) > 0,
        "new": lambda: bool(getattr(src, "is_new", False)),
        "live": lambda: bool(getattr(src, "is_live", False)),
        "cast": lambda: arg in (src.cast or []) and profile.cast.get(arg, 0) > 0,
        "genre": lambda: arg in genres_of(src) and profile.genre.get(arg, 0) > 0,
        "timeslot": lambda: profile.timeslot_score(e.start) > 0 and _slot_seen(profile, e.start),
        "more_episode": lambda: any(
            q.source.series_key == series and not same_episode(q.source, src) for q in plan.picks()
        ),
        "family": lambda: series in (senior.family_picks or []),
        "channel": lambda: profile.channel.get(e.channel_id, 0) > 0,
        "pin": lambda: f.is_pinned(series),
        "prefer": lambda: f.prefer_holds(arg, e.start, genres_of(src)),
        "representative": lambda: (
            bool(getattr(src, "is_new", False))
            and profile.series.get(series, 0) == max(profile.series.values(), default=0)
        ),
        "trial": lambda: arg == src.genre and arg in ((senior.seed_prefs or {}).get("genres") or []),
        "novelty": lambda: arg == src.genre and arg in config.NEAR_GENRES.get(plan.favorite_genre or "", []),
        "lg": lambda: arg in genres_of(src) and e.kind == "lg",
        "unknown_taste": lambda: not plan.knows_taste and bool(src.is_new or src.is_live),
        "background": lambda: f.high(e.start.hour),
        "explore": lambda: e.kind == "fill" and not f.on_ratio and arg == src.genre,
        "none": lambda: True,
    }
    return kind in checks and checks[kind]()


def _not_empty(plan, programs, lg_contents, senior, profile, f: Facts, numbered) -> Check:
    """M9: 시청 시간대가 있고 후보(방송·LG)가 있는데 칸이 0개면 실패. 후보가 없으면 이유를 적고 통과.
    후보는 엔진 함수를 다시 쓰지 않고 규칙대로 직접 셈 (M2 와 같은 방식).
    - 점수로 고르는 방송은 엔진과 같은 뜻으로 '후보 기준점' 이상만 (THRESHOLD, 고를 수 있는 방송이 MIN_CANDIDATES 개
      이상이면 그 순위 점수까지)
    - 이유가 있어 비는 건 통과 (11/28 사람 결정): 방송이 집중 시청 상한보다 김 / 켜짐 '높음' 시각의 배경 방송인데
      그 시각에 평소 켜 두는 채널이 아님. 단 엔진이 하루표에 이유(notes["M9"])를 남겨야 함. 챙겨 줘·LG 는 예외 없음"""
    if plan.entries:
        return Check(True)
    viewing = [m for m in hour_marks(f.wake, f.sleep) if f.viewing(m.hour) and f.allowed(m)]
    kinds = {p.id: _show_kind(p, plan, profile, f, numbered) for p in programs}
    family = senior.family_picks or []
    scores = {p.id: score_program(p, profile, family).score for p in programs if "choose" in kinds[p.id]}
    ranked = sorted(scores.values(), reverse=True)
    floor = config.THRESHOLD
    if len(ranked) >= config.MIN_CANDIDATES:
        floor = min(floor, ranked[config.MIN_CANDIDATES - 1])
    focus = profile.daily_budget_min if profile.focus_budget_min is None else profile.focus_budget_min
    cap = min(focus, profile.daily_budget_min)
    shows, unexcused = [], []
    for p in programs:
        k = kinds[p.id]
        pickable = "choose" in k and scores[p.id] >= floor
        if not (pickable or "pin" in k or "high" in k):
            continue
        shows.append(p)
        too_long = _minutes(p) > cap + 1e-9  # 집중 시청 상한 (틀어만 두는 분은 0분)
        no_channel = p.channel_id != profile.usual_channel.get(p.start.hour)  # 빈 하루표라 앞 채널도 없음
        # 고르는 방송은 상한보다 길 때만, '높음' 시각 방송은 이어 갈 채널(평소 켜 두는 채널)이 아닐 때만 봐줌
        excused = "pin" not in k and (not pickable or too_long) and ("high" not in k or no_channel)
        if not excused:
            unexcused.append(p)
    lg_floor = floor * config.LG_SCORE_RATIO
    lgs = [
        c
        for c in lg_contents
        if not f.blocks(c.id, [c.genre])
        and c.duration_min <= profile.daily_budget_min
        and any(
            c.duration_min <= room and score_lg(c, profile, t).score >= lg_floor - 1e-9
            for t, room in _lg_spots(f)
        )
    ]
    if not (viewing or shows) or not (shows or lgs):
        return Check(
            True, "빈 하루표 — 후보 없음: " + _why_no_candidates(plan, programs, lg_contents, viewing)
        )
    note = plan.notes.get("M9")
    if not unexcused and not lgs and note:
        return Check(True, note)
    bad = unexcused[:1]
    example = f" (예: {bad[0].title} {bad[0].start:%H:%M})" if bad else ""
    missing = "" if note else " · 하루표에 빈 이유 없음"
    return Check(False, f"후보가 있는데 칸 0개: 방송 {len(unexcused)}개{example}, LG {len(lgs)}개{missing}")


def _minutes(p: Program) -> float:
    return (p.end - p.start).total_seconds() / 60


def _lg_spots(f: Facts) -> list[tuple]:
    """빈 하루표에서 LG 를 넣을 수 있는 자리 [(시작, 넣을 수 있는 분)]: 켜짐 '높음·중간' 구간마다 하나.
    시작 = 구간 시작(고정 비움 안이면 끝난 뒤), 끝 = 구간 끝(단계가 바뀌는 정시 또는 취침). '중간'은 20분까지.
    '오늘은 그만 볼래' 뒤에 시작하는 자리는 없음."""
    segments: list[list] = []
    marks = hour_marks(f.wake, f.sleep)
    for a, b in itertools.pairwise([*marks, f.sleep]):
        if not f.viewing(a.hour):
            continue
        tier = "high" if f.high(a.hour) else "mid"
        if segments and segments[-1][2] == tier and segments[-1][1] == a:
            segments[-1][1] = b
        else:
            segments.append([a, b, tier])
    spots = []
    for a, b, tier in segments:
        t = f.after_breaks(a)
        if t < b and f.allowed(t):
            room = (b - t).total_seconds() / 60
            spots.append((t, room if tier == "high" else min(room, config.MID_FILL_MAX_MIN)))
    return spots


def _show_kind(p: Program, plan: Plan, profile: Profile, f: Facts, numbered) -> set:
    """M9 의 방송 구분 (여럿일 수 있음): 넣을 수 없으면 빈 집합 / "pin" 챙겨 줘 / "high" 켜짐 '높음' 시각
    (배경 편성 자리) / "choose" 점수로 고를 수 있는 방송 (시청 시간대, 취향을 모르면 새 회차·생방송)."""
    if not f.in_day(p.start) or (numbered is not None and p.channel_id not in numbered):
        return set()
    if not f.allowed(p.start) or f.blocks(p.series_key, genres_of(p)) or f.in_break(p.start):
        return set()
    pinned = f.is_pinned(p.series_key)
    if p.series_key in profile.paused and not pinned:
        return set()
    if p.channel_id in config.HIDDEN_CHANNELS and p.channel_id not in profile.seen_channels and not pinned:
        return set()  # 기본으로 숨긴 채널 (D94)
    kinds = set()
    if pinned:
        return {"pin"}
    if f.high(p.start.hour):
        kinds.add("high")
    choosable = (plan.knows_taste or p.is_new or p.is_live) and _minutes(p) >= config.MIN_SLOT_MIN
    if f.viewing(p.start.hour) and p.series_key not in profile.left_on_series and choosable:
        kinds.add("choose")
    return kinds


def _why_no_candidates(plan: Plan, programs: list[Program], lg_contents: list[LgContent], viewing) -> str:
    if not viewing:
        return "기상~취침 사이에 시청 시간대가 없음"
    if not programs:
        shows = "그날 편성 데이터 없음"
    else:
        top = Counter(plan.dropped.get(p.id, "기타") for p in programs).most_common(3)
        shows = "방송 " + ", ".join(f"{why} {n}개" for why, n in top)
    lg = "LG 콘텐츠 없음" if not lg_contents else "LG 는 취향 점수 미달·뺀 장르"
    return f"{shows} / {lg}"


def _slot_seen(profile: Profile, when) -> bool:
    """M5 시간대 근거: 그 시간대(아침·낮·저녁·밤)에 실제 시청 기록이 있음 (기록 없으면 0.5 중립값일 뿐).
    손으로 만든 취향표(timeslot_seen=None)는 주어진 값을 실제 습관으로 봄."""
    return profile.timeslot_seen is None or band_of(when) in profile.timeslot_seen


# ───────── 목표 ─────────


def _representative(plan: Plan) -> Check:
    rep = plan.with_role(REPRESENTATIVE)
    if rep:
        return Check(True, f"{rep[0].title} {rep[0].start:%H:%M}")
    return Check(None, plan.notes.get("S1", "해당 없음"))


def _counted_for_share(plan: Plan) -> list[Entry]:
    """장르 비율에 세는 칸: 방송 칸 중 대표 방송·챙겨 줘·시간대 장르 규칙 제외."""
    return [e for e in plan.picks() if e.role not in (REPRESENTATIVE, *RULED)]


def _genre_share(plan: Plan, profile: Profile) -> Check:
    counted = _counted_for_share(plan)
    if (
        sum(1 for e in counted if e.role != NOVELTY) < config.GENRE_SHARE_MIN_COUNT
    ):  # 새로 추천은 3칸에 안 셈 (D72)
        return Check(
            None,
            f"해당 없음: 대표 방송·챙겨 줘·새로 추천 말고 고른 방송이 {config.GENRE_SHARE_MIN_COUNT}개 미만",
        )
    shares = genre_minutes_share(counted)
    over = {g: s for g, s in shares.items() if s > genre_cap(g, profile) + 1e-9}
    detail = ", ".join(
        f"{g} {s:.0%}(상한 {genre_cap(g, profile):.0%})"
        for g, s in sorted(shares.items(), key=lambda kv: -kv[1])
    )
    if over:
        return Check(False, f"{detail} — {plan.notes.get('S2', '')}")
    return Check(True, detail)


def _budget(plan: Plan) -> Check:
    used = sum(e.minutes for e in plan.entries)  # 하루표 전체 (방송 + 채널 유지 + LG)
    lower = plan.budget_min * config.BUDGET_LOWER_RATIO
    detail = (
        f"{used}분 / 상한 {plan.budget_min:.0f}분 (하한 {lower:.0f}분{' — 짧음' if used < lower else ''})"
    )
    if used > plan.budget_min + 1e-9:
        return Check(False, f"{detail} — {plan.notes.get('S3', '')}")
    return Check(True, detail)


def _lg(plan: Plan, profile: Profile) -> Check:
    lgs = [e for e in plan.entries if e.kind == "lg"]
    total = sum(e.minutes for e in plan.entries)
    share = sum(e.minutes for e in lgs) / total if total else 0.0
    exempt = config.NOVELTY_LG_SKIPS_SCORE_RULE  # 새로 추천 LG 1개는 점수 기준 예외
    weak = [
        e.title
        for e in lgs
        if not (exempt and e.role == NOVELTY)
        and score_lg(e.source, profile, e.start).score < plan.floor * config.LG_SCORE_RATIO - 1e-9
    ]
    detail = f"LG {sum(e.minutes for e in lgs)}분 ({share:.0%}, 상한 {config.LG_SHARE_MAX:.0%})"
    if exempt and any(e.role == NOVELTY for e in lgs):
        detail += " · 새로 추천 LG 1개는 점수 기준 예외"
    if lgs and len(lgs) == len(plan.entries) == 1:
        detail += " · 방송 후보가 없어 빈 하루표 대신 LG 1칸 (M9 가 먼저)"
    if weak:
        return Check(False, f"{detail} — 취향 점수 미달: {', '.join(weak)}")
    if share > config.LG_SHARE_MAX + 1e-9:
        return Check(False, detail)
    return Check(True, detail)


def _lg_count(plan: Plan) -> Check:
    n_lg = sum(1 for e in plan.entries if e.kind == "lg")
    n_pick = len(plan.picks())
    detail = f"LG {n_lg}칸 / 방송 {n_pick}칸"
    if n_pick == 0 and n_lg == 1 and len(plan.entries) == 1:
        detail += " — 방송 후보가 없어 빈 하루표 대신 LG 1칸 (M9 가 먼저)"
    return Check(n_lg < n_pick or n_lg == 0, detail)


def _switches(entries: list[Entry]) -> int:
    return sum(1 for a, b in itertools.pairwise(entries) if a.channel_id != b.channel_id)


def _streak(plan: Plan, profile: Profile) -> Check:
    """S4. 그 장르를 실제로 2/3 넘게 보는 분의 그 장르 줄은 '해당 없음' (D71, 시청 비율은 원자료 값 그대로 비교)."""
    genres = [e.source.genre for e in plan.picks()]
    limit = config.STREAK_MAX / (config.STREAK_MAX + 1)
    exempt = []
    for i in range(len(genres) - config.STREAK_MAX):
        g = genres[i]
        if len(set(genres[i : i + config.STREAK_MAX + 1])) == 1:
            share = profile.genre_watch_share.get(g, 0.0)
            if share > limit + 1e-9:
                exempt.append(f"{g} 실제 시청 {share:.0%}")
                continue
            return Check(False, f"{g} {config.STREAK_MAX + 1}연속 — {plan.notes.get('S4', '')}")
    if exempt:
        return Check(None, f"해당 없음: 3연속 장르를 2/3 넘게 보심 ({', '.join(dict.fromkeys(exempt))})")
    return Check(True)


def _novelty(plan: Plan) -> Check:
    nov = plan.with_role(NOVELTY)
    if nov:
        return Check(True, f"{nov[0].source.genre} — {nov[0].title}")
    note = plan.notes.get("S5", "새로 추천할 방송이 없음")
    return Check(None if note.startswith("해당 없음") else False, note)


def _first_slot(plan: Plan, f: Facts) -> Check:
    """S6: 켜짐 '높음' 구간이 처음 시작되면 30분 안에 칸 (그때 이미 이어지고 있는 칸이어도 됨).
    첫 '높음'이 '오늘은 그만 볼래' 시각 이후면 칸을 넣을 수 없으니 해당 없음 (결정 D52)."""
    moment, rest_from = f.first_high(), f.rest_from
    if moment is None:
        return Check(None, "해당 없음: 켜짐 '높음' 시각이 없음")
    if rest_from is not None and moment >= rest_from:
        return Check(None, f"해당 없음: 첫 '높음' {moment:%H:%M} 이 '그만 볼래' {rest_from:%H:%M} 뒤")
    limit = moment + timedelta(minutes=config.FIRST_SLOT_WITHIN_MIN)
    hit = [e for e in plan.entries if e.start <= limit and e.end > moment]
    detail = f"'높음' 시작 {moment:%H:%M}" + (f", 칸 {hit[0].start:%H:%M}" if hit else "")
    return Check(bool(hit), detail if hit else f"{detail} — 30분 안에 칸 없음 (빈자리·LG 조건)")


# ───────── 가치 지표 ─────────


def metrics(plan: Plan) -> dict:
    entries = plan.entries
    total = sum(e.minutes for e in entries)
    lg_min = sum(e.minutes for e in entries if e.kind == "lg")
    chosen = [
        e for e in entries if e.kind != "fill" and e.role != NOVELTY
    ]  # 새로 추천·채널 유지는 분모에서 뺌
    taste = [e for e in chosen if any(b.startswith(TASTE_BASIS) for b in e.basis.split("+"))]
    nov = plan.with_role(NOVELTY)
    share = lambda items: {g: round(s, 3) for g, s in genre_minutes_share(items).items()}
    return {
        "taste_match": round(len(taste) / len(chosen), 3) if chosen else None,  # 셀 칸이 없으면 해당 없음
        "new_genre": nov[0].source.genre if nov else None,
        "lg_minutes": lg_min,
        "lg_share": round(lg_min / total, 3) if total else 0.0,
        "genre_share_with_rep": share(plan.picks()),
        "genre_share_without_rep": share([e for e in plan.picks() if e.role != REPRESENTATIVE]),
        "switches": _switches(entries),
        "ask_interests": not plan.knows_taste,
        "rest_minutes": round(sum((b - a).total_seconds() / 60 for a, b in plan.rests)),
        "background_minutes": sum(e.minutes for e in entries if e.role == "background"),
    }
