"""빈 시간 채우기: 방송 칸(pick) 사이, 하루 첫 시청 구간 시작~첫 방송, 마지막 방송~취침. 그 시각의 TV 켜짐 단계(tv_pattern)에 따라:

- 높음 → 채우는 순서 (②-4): ① 하루표에 있는 시리즈의 다른 회차 → ② 좋아하는 출연자 → ③ 좋아하는 장르 → ④ 그 시간대 습관
         (그 시각에 하는 방송 중에서, 같은 순서 안에선 점수 높은 것 — 단 지금 채널이 0.1 이내면 지금 채널)
         → ⑤ 취향 하한을 넘는 LG 콘텐츠 → ⑥ 채널 유지(배경 편성: 앞 채널, 없으면 그 시각에 평소 켜 두는 채널)
- 중간 → 짧게만: 앞 채널 이어서 또는 LG 콘텐츠, 합쳐서 MID_FILL_MAX_MIN(20분) 이하
- 낮음 → 비움 ("쉬는 시간"으로 확인 화면에 표시)
이미 시작한 방송은 남은 시간이 절반 이상이고 15분 이상일 때만 (can_join).
LG 조건 (기준표 S9·S10): 취향 점수 ≥ 기준점 × 0.8 (새로 추천 1개는 예외), 하루표 전체 시간 중 LG ≤ 30%, LG 칸 수 < 방송 칸 수.
  단 방송·채우기가 하나도 없어 하루표가 비게 생겼으면 LG 1칸은 비율·칸 수 예외 (기준표 M9 가 목표보다 먼저, 결정 D48).
LG 배정 순서: 새로 추천(S5) → 켜짐 '높음' 첫 자리(S6) → 취향 점수 높은 것부터 (같은 콘텐츠는 하루 한 번).
채운 시간도 하루 총 시간 상한에 들어간다. LG 는 빈자리에만 들어가므로 방송 칸을 밀어내지 않는다 (기준표 M7).
"""

import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..models.db import LgContent, Program
from . import config
from .breaks import Break, after_breaks, in_break
from .genres import genres_of, same_episode
from .plan import BACKGROUND, NORMAL, NOVELTY, Entry
from .preference import Profile
from .rules import RuleSet
from .scoring import Scored, score_lg, score_program
from .tv_pattern import HIGH, LOW, MID


@dataclass
class Slot:
    """LG 를 넣을 수 있는 빈자리 (같은 켜짐 단계 안)."""

    start: datetime
    end: datetime
    tier: str
    first: bool  # 하루 첫 시청 구간 (S6)
    room: float  # 이 자리에 더 넣을 수 있는 분 ('중간'은 MID_FILL_MAX_MIN 까지)
    keep_channel: str | None = None  # '채널 그대로'일 때 이어 갈 채널
    prefer_keep: bool = False  # LG 가 '채널 그대로'와 0.1 이내라 빠짐 → 이 자리는 채널 그대로 먼저

    @property
    def minutes(self) -> float:
        return min((self.end - self.start).total_seconds() / 60, self.room)


@dataclass
class Filled:
    entries: list[Entry]
    rests: list[tuple[datetime, datetime]] = field(default_factory=list)  # '낮음' 시각의 쉬는 시간
    novelty_note: str | None = None


def first_viewing_moment(wake: datetime, sleep: datetime, hours: set[int]) -> datetime | None:
    """기상 이후 처음으로 시청 시간대(켜짐 '중간' 이상)가 되는 시각 (취침 전까지 없으면 None)."""
    return next((m for m in hour_marks(wake, sleep) if m.hour in hours), None)


def first_high_moment(wake: datetime, sleep: datetime, profile: Profile) -> datetime | None:
    """기상 이후 처음으로 TV 켜짐 '높음'이 되는 시각 (기준표 S6). 없으면 None."""
    return next((m for m in hour_marks(wake, sleep) if profile.tier(m.hour) == HIGH), None)


def hour_marks(wake: datetime, sleep: datetime) -> list[datetime]:
    """기상 시각, 그다음 정시들 … 취침 전까지 (취침이 다음 날이면 자정 넘어서도)."""
    marks, m = [wake], wake.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while m < sleep:
        marks.append(m)
        m += timedelta(hours=1)
    return marks


def fill_gaps(
    picks: list[Entry],
    usable: list[Program],
    lg_contents: list[LgContent],
    profile: Profile,
    rules: RuleSet,
    viewing_start: datetime | None,
    floor: float,
    novelty_lg_genres: list[str],
    sleep: datetime | None = None,
    first_high: datetime | None = None,
    breaks: list[Break] | None = None,
    preset_lg: list[Entry] | None = None,
    blocked_ids: set[str] | None = None,
) -> Filled:
    """preset_lg: 장르 상한 때문에 뺀 칸 자리에 미리 넣은 다른 장르 LG. blocked_ids: 뺀 방송 (채우기로 다시 안 넣음)."""
    breaks = breaks or []  # 고정 비움 시간: 그 안에서 시작하는 칸 없음
    preset_lg = preset_lg or []
    usable = [p for p in usable if p.id not in (blocked_ids or set())]
    used = [e.source for e in picks if isinstance(e.source, Program)]  # 이미 나온 회차들
    planned_series = {e.source.series_key for e in picks if isinstance(e.source, Program)}
    left = [
        profile.daily_budget_min - sum(e.minutes for e in picks + preset_lg)
    ]  # 하루 총 시간 중 남은 분 (함께 줄여 감)
    fills: list[Entry] = []
    slots: list[Slot] = []
    keep_later: list[tuple[Slot, str | None]] = []  # LG 뒤에도 남은 자리 → 채널 유지
    rests: list[tuple[datetime, datetime]] = []
    anchors = sorted(picks + preset_lg, key=lambda e: e.start)
    for start, end, before in _gaps(anchors, viewing_start, sleep):
        if rules.not_before is not None and start < rules.not_before:
            # 지금 칸 고정(D60) 뒤 다시 짤 때: 고정 칸에 걸친 빈 시간은 고정 끝부터 채움.
            # 전에는 allows_start 로 구간 전체를 건너뛰어 수락 뒤 칸이 사라졌음 (D80)
            if end <= rules.not_before:
                continue
            start, before = rules.not_before, None
        if not rules.allows_start(start):
            continue  # "오늘은 그만 볼래" 뒤
        channel = before.channel_id if before and before.kind != "lg" else None
        if (
            profile.cold_fill
        ):  # 첫 주 (D87): 켜짐 단계 없이 빈 시간 전체를 고루 채움. 못 채운 틈은 LG → 채널 그대로
            chosen, holes = _explore_fill(
                start, end, channel, usable, used, anchors, fills, profile, rules, breaks, left
            )
            fills += chosen
            for hole_start, hole_end, hole_channel in holes:
                room = (hole_end - hole_start).total_seconds() / 60
                slot = Slot(hole_start, hole_end, MID, False, room, keep_channel=hole_channel)
                slots.append(slot)
                keep_later.append((slot, hole_channel))
            continue
        for seg_start, seg_end, tier in _segments(start, end, profile):
            if not rules.allows_start(seg_start):
                break  # "오늘은 그만 볼래" 뒤 구간은 채우지도, 쉬는 시간으로 표시하지도 않음
            if tier == LOW:
                rests.append((seg_start, seg_end))
                channel = None
                continue
            if tier == HIGH:
                joined = _extend_into_high(fills, seg_start, seg_end, left)
                if joined > seg_start:
                    channel, seg_start = fills[-1].channel_id, joined
                    if seg_start >= seg_end:
                        continue
                channel = channel or profile.usual_channel.get(seg_start.hour)
                chosen, holes, channel = _taste_fill(
                    seg_start,
                    seg_end,
                    channel,
                    usable,
                    used,
                    planned_series,
                    profile,
                    rules,
                    breaks,
                    left,
                    floor,
                )
                fills += chosen
                for hole_start, hole_end in holes:  # 건너뛴 틈 → LG 자리, 그래도 남으면 채널 유지
                    hs = after_breaks(hole_start, breaks)
                    if hs < hole_end:
                        first = first_high is not None and hs <= first_high < hole_end
                        slot = Slot(hs, hole_end, tier, first, float("inf"), keep_channel=channel)
                        slots.append(slot)
                        keep_later.append((slot, channel))
                continue
            else:  # 중간: 앞 방송에 바로 붙은 구간만, MID_FILL_MAX_MIN 분까지 — 방송(기준점 이상) → LG → 채널 그대로
                prev = channel if seg_start == start else None
                limit = min(seg_end, seg_start + timedelta(minutes=config.MID_FILL_MAX_MIN))
                nxt = _on_channel(prev, seg_start, usable, used)
                good = nxt is not None and score_program(nxt, profile, []).score >= floor
                chosen = (
                    _keep_channel(prev, seg_start, limit, usable, used, rules, breaks, left, NORMAL, one=True)
                    if good
                    else []
                )
                room = config.MID_FILL_MAX_MIN - sum(e.minutes for e in chosen)
            fills += chosen
            t = after_breaks(chosen[-1].end if chosen else seg_start, breaks)
            if t < seg_end and room > 0:
                first = (
                    first_high is not None and t <= first_high < seg_end
                )  # 켜짐 '높음'이 처음 시작되는 자리 (S6)
                slot = Slot(t, seg_end, tier, first, room)
                slot.keep_channel = channel if tier == HIGH else (channel if seg_start == start else None)
                slots.append(slot)
                keep_later.append((slot, slot.keep_channel))
    base = picks + preset_lg + fills

    def keep_score(slot: Slot) -> float | None:
        """그 자리에서 '채널 그대로'일 때 이어질 방송의 점수 (없으면 None) — LG 와 0.1 이내면 채널 그대로."""
        ch = slot.keep_channel or (profile.usual_channel.get(slot.start.hour) if slot.tier == HIGH else None)
        p = _on_channel(ch, slot.start, usable, used)
        if p is None or (min(p.end, slot.end) - slot.start).total_seconds() / 60 > left[0]:
            return (
                None  # 이어 볼 방송이 없거나 하루 시간에 안 들어가면 '채널 그대로'가 못 됨 → LG 그대로 검토
            )
        return score_program(p, profile, []).score

    lgs, note = _choose_lg(
        slots, lg_contents, profile, rules, floor, base, left[0], novelty_lg_genres, breaks, keep_score
    )
    left[0] -= sum(e.minutes for e in lgs)
    for slot, channel in keep_later:  # LG 뒤에도 남은 자리
        if slot.start < slot.end and slot.room > 0:
            ch = channel or (profile.usual_channel.get(slot.start.hour) if slot.tier == HIGH else None)
            if slot.tier == HIGH:
                if slot.prefer_keep:  # LG 가 '채널 그대로'와 0.1 이내라 빠진 자리 → 채널 그대로 먼저
                    kept = _keep_channel(
                        ch, slot.start, slot.end, usable, used, rules, breaks, left, BACKGROUND, one=False
                    )
                    fills += kept
                    if kept:
                        slot.start = kept[-1].end
                    if slot.start >= slot.end:
                        continue
                # 맞는 LG 가 없으면 기준점 미만 방송이라도 취향 순서로 (결정 D42) → 그래도 빈 틈은 채널 그대로
                weak, holes, _ = _taste_fill(
                    slot.start,
                    slot.end,
                    ch,
                    usable,
                    used,
                    planned_series,
                    profile,
                    rules,
                    breaks,
                    left,
                    cut=True,
                )
                fills += weak
                for hole_start, hole_end in holes:
                    fills += _keep_channel(
                        ch, hole_start, hole_end, usable, used, rules, breaks, left, BACKGROUND, one=False
                    )
                continue
            end = min(slot.end, slot.start + timedelta(minutes=slot.room))
            fills += _keep_channel(ch, slot.start, end, usable, used, rules, breaks, left, NORMAL, one=True)
    return Filled(sorted(picks + preset_lg + fills + lgs, key=lambda e: e.start), rests, note)


IDLE_BREAK = "고정 비움 시간 (식사·약)"
IDLE_MID = "켜짐 '중간' 시각은 앞 방송에 이어 20분까지만 채움"
IDLE_BUDGET = "하루 시간 상한을 다 씀"
IDLE_LONG = "남은 하루 시간보다 긴 방송만 있음"
IDLE_LG = "LG 조건(취향 점수·비율·칸 수)에 맞는 LG 없음"
IDLE_NONE = "이어 볼 방송·맞는 LG 없음"


def idle_gaps(
    entries: list[Entry],
    rests: list[tuple[datetime, datetime]],
    wake: datetime,
    sleep: datetime,
    profile: Profile,
    rules: RuleSet,
    breaks: list[Break],
    usable: list[Program],
    lg_contents: list[LgContent],
    floor: float,
) -> list[tuple[datetime, datetime, str]]:
    """빈칸 이유 (E6b, 결정 D61 · 관리자 확인 화면용): 켜짐 '높음·중간' 시각 중 칸·쉬는 시간이 아닌 곳이
    SHORT_GAP_MIN 분 이상이면 (시작, 끝, 이유). 채우기가 끝난 하루표와 그때의 남은 하루 시간으로 판정.
    '오늘은 그만 볼래' 뒤는 뺌. 칸은 바꾸지 않는다 (기록만)."""
    covered = sorted([(e.start, e.end) for e in entries] + list(rests))
    left = profile.daily_budget_min - sum(e.minutes for e in entries)
    used = [e.source for e in entries if isinstance(e.source, Program)]
    step = timedelta(minutes=5)

    def kind(t: datetime) -> str | None:
        if not rules.allows_start(t) or profile.tier(t.hour) == LOW:
            return None
        if any(a <= t < b for a, b in covered):
            return None
        if in_break(t, breaks):
            return IDLE_BREAK
        if profile.tier(t.hour) != HIGH and not profile.cold_fill:
            return IDLE_MID
        if left < config.SHORT_GAP_MIN:
            return IDLE_BUDGET
        airing = [
            p
            for p in usable
            if p.start <= t < p.end
            and can_join(p, t)
            and not rules.blocks(p.series_key, genres_of(p))
            and not any(same_episode(p, u) for u in used)
        ]
        if airing:
            return IDLE_LONG
        lg_floor = floor * config.LG_SCORE_RATIO
        if any(
            not rules.blocks(c.id, genres_of(c)) and score_lg(c, profile, t).score >= lg_floor
            for c in lg_contents
        ):
            return IDLE_LG
        return IDLE_NONE

    out: list[tuple[datetime, datetime, str]] = []
    run: tuple[datetime, str] | None = None
    t = wake
    while t < sleep:
        why = kind(t)
        if run is not None and why != run[1]:
            out.append((run[0], t, run[1]))
            run = None
        if why is not None and run is None:
            run = (t, why)
        t += step
    if run is not None:
        out.append((run[0], sleep, run[1]))
    gap = timedelta(minutes=config.SHORT_GAP_MIN)
    return [(a, b, why) for a, b, why in out if b - a >= gap]


def _on_channel(
    channel: str | None, t: datetime, usable: list[Program], used: list[Program]
) -> Program | None:
    """그 채널에서 t 에 이어 볼 수 있는 방송 (이미 시작했으면 남은 시간 규칙, 이미 나온 회차 제외)."""
    if channel is None:
        return None
    return next(
        (
            p
            for p in usable
            if p.channel_id == channel
            and p.start <= t < p.end
            and can_join(p, t)
            and not any(same_episode(p, u) for u in used)
        ),
        None,
    )


def can_join(p: Program, t: datetime) -> bool:
    """이미 시작한 방송은 남은 시간이 JOIN_MIN_LEFT_MIN 분 이상이고 전체의 JOIN_MIN_LEFT_RATIO 이상일 때만 넣음."""
    if p.start >= t:
        return True
    left = (p.end - t).total_seconds() / 60
    total = (p.end - p.start).total_seconds() / 60
    return left >= config.JOIN_MIN_LEFT_MIN and left >= config.JOIN_MIN_LEFT_RATIO * total


def _taste_fill(
    start: datetime,
    end: datetime,
    channel: str | None,
    usable: list[Program],
    used: list[Program],
    planned_series: set[str],
    profile: Profile,
    rules: RuleSet,
    breaks: list[Break],
    left: list[float],
    floor: float = 0.0,
    cut: bool = False,
) -> tuple[list[Entry], list[tuple[datetime, datetime]], str | None]:
    """'높음' 빈 시간 채우기 1단계: 그 시각에 하는 방송 중 순서대로 — 같은 시리즈 다른 회차 → 좋아하는 출연자
    → 좋아하는 장르 → 그 시간대 습관. 같은 순서 안에선 점수 높은 것, 단 지금 채널이 0.1 이내면 지금 채널.
    그 시각에 맞는 방송이 없으면 다음 방송이 시작하는 시각으로 넘어가며, 건너뛴 틈은 (LG·채널 유지용) 빈자리로 돌려줌.
    cut=True(LG 를 고른 뒤 남은 자리): 방송이 남은 하루 시간보다 길면 잘라 넣음. 처음엔 안 잘라서 LG(새로 추천 등) 자리를 먼저 남김."""
    out: list[Entry] = []
    holes: list[tuple[datetime, datetime]] = []
    hole: datetime | None = None  # 지금 이어지는 틈의 시작 (맞는 방송이 없는 시각이 이어지면 한 틈으로 합침)
    t = start
    while t < end and rules.allows_start(t):
        if in_break(t, breaks):
            t = after_breaks(t, breaks)  # 고정 비움 시간은 건너뜀 (채우지 않음)
            continue
        on_air = [
            p
            for p in usable
            if p.start <= t < p.end and can_join(p, t) and not any(same_episode(p, u) for u in used)
        ]
        found = _by_fill_order(on_air, t, channel, planned_series, profile, floor)
        if found is not None and found[2].score < floor:
            found = (
                None  # 기준점 미만 방송은 안 넣음 → 이 칸은 LG(취향 하한 통과) → 그래도 없으면 채널 그대로
            )
        if found is None:
            hole = hole or t
            t = min((p.start for p in usable if t < p.start < end), default=end)
            continue
        p, why, s = found
        stop = min(p.end, end)
        minutes = (stop - t).total_seconds() / 60
        if (
            minutes > left[0]
        ):  # 하루 시간이 모자람 → 남은 시간만큼 잘라 넣기 (결정 D53), 너무 짧으면 끝까지 틈
            room = _cut_minutes(left[0]) if cut else None
            if room is None:
                hole = hole or t
                t = end
                break
            stop, minutes = t + timedelta(minutes=room), room
        if hole is not None:
            holes.append((hole, t))
            hole = None
        role = BACKGROUND if why == "habit" else NORMAL  # 평소 켜 두는 채널 = 배경 편성
        out.append(
            Entry(
                p.id, p.channel_id, p.title, t, stop, 0.0, "fill", scored=s, source=p, role=role, fill_why=why
            )
        )
        used.append(p)
        left[0] -= minutes
        t, channel = stop, p.channel_id
    if hole is not None:
        holes.append((hole, min(max(t, hole), end)))
    return out, holes, channel


def _explore_fill(
    start: datetime,
    end: datetime,
    channel: str | None,
    usable: list[Program],
    used: list[Program],
    anchors: list[Entry],
    fills: list[Entry],
    profile: Profile,
    rules: RuleSet,
    breaks: list[Break],
    left: list[float],
) -> tuple[list[Entry], list[tuple[datetime, datetime, str | None]]]:
    """첫 주 고루 채우기 (D87): 켜짐 패턴을 모르는 동안 빈 시간을 처음부터 끝까지 채운다. 그 시각에 하는 방송 중
    ① 같은 장르 3연속이 안 되는 것 → ② 아는 취향(시리즈·출연자) → ③ 오늘 '몫'에 비해 가장 덜 보여 준 장르
    (취향을 모르는 장르는 COLD_UNKNOWN_MAX_MIN 분 이하 방송 먼저) → ④ 처음부터 볼 수 있는 것 → ⑤ 지금 채널 → 긴 것 → 채널·ID 순 (같은 입력이면 같은 결과).
    장르 몫 ∝ (1 − 기록 비중) + COLD_TASTE_GAIN × 장르 취향 (새 회차·생방송이면 × COLD_FRESH_BOOST). 취향을 모르면 모든 장르가 같은 몫(고루),
    관심사를 골랐으면 그 장르가 더 많이, 기록이 쌓이면 취향표가 기록 쪽으로 옮겨 가며 관심사 몫이 줄어듦.
    JOIN_MIN_LEFT_MIN 분 미만으로 잘리는 자투리는 안 넣고 통째로 짧은 방송은 다른 게 없을 때만, COLD_SKIP_GENRES 는 안 넣음. 못 채운 틈은 (시작, 끝, 앞 채널)로 돌려줌."""
    out: list[Entry] = []
    holes: list[tuple[datetime, datetime, str | None]] = []
    hole: datetime | None = None
    genres_today = sorted({p.genre for p in usable} - set(config.COLD_SKIP_GENRES))
    # 장르 몫: 고루 보여 주는 기본 몫은 기록을 믿는 만큼 줄고(1 − 기록 비중), 취향 몫은 그대로 → 볼수록 취향 쪽으로
    base = 1.0 - profile.history_share
    taste = {g: base + config.COLD_TASTE_GAIN * profile.genre.get(g, 0.0) for g in genres_today}
    total_taste = sum(taste.values()) or 1.0

    def behind(p: Program, t: datetime) -> float:
        """그 장르가 지금까지 '몫'보다 얼마나 덜 나왔나 (분). 몫 = (t 전에 시작한 칸 전체 분 + COLD_SMOOTH_MIN) × 장르 몫 비율.
        하루 시각 순으로 맞춰 가므로 관심사 장르가 아침에 몰리지 않고 하루에 퍼짐."""
        seen = [e for e in [*anchors, *fills, *out] if e.start < t]
        mine = sum(e.minutes for e in seen if getattr(e.source, "genre", "") == p.genre)
        due = (sum(e.minutes for e in seen) + config.COLD_SMOOTH_MIN) * taste.get(p.genre, base) / total_taste
        if p.is_new or p.is_live:
            due *= config.COLD_FRESH_BOOST
        return due - mine

    def before(t: datetime) -> list[str]:
        """t 바로 앞 두 칸의 장르 (3연속 확인용)."""
        prev = sorted((e for e in [*anchors, *fills, *out] if e.end <= t), key=lambda e: e.end)
        return [getattr(e.source, "genre", "") for e in prev[-config.STREAK_MAX :]]

    def close(t: datetime) -> None:
        nonlocal hole
        if hole is not None and hole < t:
            holes.append((hole, t, channel))
        hole = None

    t = start
    while t < end and rules.allows_start(t):
        if in_break(t, breaks):
            close(t)
            t = after_breaks(t, breaks)  # 고정 비움 시간은 건너뜀
            continue
        on_air = [
            p
            for p in usable
            if p.start <= t < p.end
            and can_join(p, t)
            and p.genre not in config.COLD_SKIP_GENRES
            and (
                (min(p.end, end) - t).total_seconds() / 60 >= config.JOIN_MIN_LEFT_MIN
                # 통째로 들어가는 짧은 방송은 다른 게 없을 때만 (rank). MIN_SLOT_MIN 보다 짧으면 아예 안 넣고
                # 틈으로 남겨 앞 채널을 그대로 둠 (5분짜리를 보러 채널을 바꾸지 않게, D94)
                or (
                    p.start == t
                    and p.end <= end
                    and (p.end - p.start).total_seconds() / 60 >= config.MIN_SLOT_MIN
                )
            )
            and not any(same_episode(p, u) for u in used)
        ]
        if not on_air:
            hole = hole or t
            t = min((p.start for p in usable if t < p.start < end), default=end)
            continue
        prev = before(t)

        def rank(p: Program, t=t, prev=prev, channel=channel):
            s = score_program(p, profile, [])
            liked = p.series_key not in profile.left_on_series and (
                s.parts["series"] > 0 or (s.parts["cast"] > 0 and s.top_cast is not None)
            )
            stay = (min(p.end, end) - t).total_seconds() / 60
            long_unknown = stay > config.COLD_UNKNOWN_MAX_MIN and profile.genre.get(p.genre, 0.0) <= 0
            streak = len(prev) == config.STREAK_MAX and all(g == p.genre for g in prev)
            return (
                (
                    stay < config.JOIN_MIN_LEFT_MIN,  # 자투리는 다른 게 없을 때만
                    streak,
                    not liked,
                    long_unknown,
                    -round(behind(p, t), 6),
                    p.start < t,
                    p.channel_id != channel,
                ),
                (-(min(p.end, end) - t).total_seconds(), p.channel_id, p.id),
                s,
            )

        _, _, s, p = min(((*rank(p), p) for p in on_air), key=lambda x: (x[0], x[1]))
        stop = min(p.end, end)
        minutes = (stop - t).total_seconds() / 60
        if minutes > left[0]:  # 하루 시간이 모자라면 남은 만큼 잘라 넣고, 너무 짧으면 끝
            room = _cut_minutes(left[0])
            if room is None:
                hole = hole or t
                t = end
                break
            stop, minutes = t + timedelta(minutes=room), room
        close(t)
        out.append(
            Entry(p.id, p.channel_id, p.title, t, stop, 0.0, "fill", scored=s, source=p, fill_why="explore")
        )
        used.append(p)
        left[0] -= minutes
        t, channel = stop, p.channel_id
    close(min(max(t, hole or t), end))
    return out, holes


def _by_fill_order(
    on_air: list[Program],
    t: datetime,
    channel: str | None,
    planned_series: set[str],
    profile: Profile,
    floor: float = 0.0,
):
    """(방송, 고른 까닭, 점수) — 까닭 순서: series(다른 회차) → cast → genre → habit(그 시각에 평소 켜 두는 채널). 없으면 None.
    '틀어만 놓던 시리즈'는 취향 순서(series·cast·genre)에선 빼고 habit 에서만 (결정 D24)."""
    scored = [(p, score_program(p, profile, [])) for p in on_air]
    taste = [(p, s) for p, s in scored if p.series_key not in profile.left_on_series]
    usual = profile.usual_channel.get(t.hour)
    groups = {
        "series": [(p, s) for p, s in taste if p.series_key in planned_series],
        "cast": [(p, s) for p, s in taste if s.parts["cast"] > 0 and s.top_cast],
        "genre": [(p, s) for p, s in taste if s.parts["genre"] > 0 and s.top_genre],
        "habit": [(p, s) for p, s in scored if usual is not None and p.channel_id == usual],
    }

    def choose(members):
        best = max(members, key=lambda ps: (ps[1].score, -ps[0].start.timestamp(), ps[0].id))
        here = [
            ps
            for ps in members
            if ps[0].channel_id == channel and ps[1].score >= best[1].score - config.CHANNEL_TIE_SCORE
        ]
        return here[0] if here else best  # 점수 차 0.1 이내면 지금 채널

    order = [why for why in config.FILL_ORDER if groups[why]]
    if profile.left_on(t.hour) and groups["habit"]:  # 틀어 두는 시각: 평소 채널 먼저 (결정 D41)
        p, s = choose(groups["habit"])
        usual_best = max(hs.score for _, hs in groups["habit"])  # 0.2 비교는 평소 채널 최고 점수와
        taste_best = max((ts.score for why in order if why != "habit" for _, ts in groups[why]), default=None)
        beats = taste_best is not None and taste_best >= usual_best + config.LEFT_ON_TASTE_MARGIN
        if s.score >= floor and not beats:  # 기준점 미만 평소 채널은 취향 방송을 막지 않음 (원래 순서로)
            return p, "habit", s
    for why in order:
        p, s = choose(groups[why])
        return p, why, s
    return None


def _keep_channel(
    channel: str | None,
    start: datetime,
    end: datetime,
    usable: list[Program],
    used: list[Program],
    rules: RuleSet,
    breaks: list[Break],
    left: list[float],
    role: str,
    one: bool,
) -> list[Entry]:
    """그 채널(앞 방송 채널 또는 평소 켜 두는 채널)에서 이어지는 방송들. one=True 면 한 편만 ('중간' 시각)."""
    out: list[Entry] = []
    if channel is None:
        return out
    t = start
    while t < end and rules.allows_start(t) and not in_break(t, breaks):
        nxt = next(
            (
                p
                for p in usable
                if p.channel_id == channel
                and p.start <= t < p.end
                and can_join(p, t)
                and not any(same_episode(p, u) for u in used)
            ),
            None,
        )
        if nxt is None:
            break
        stop = min(nxt.end, end)
        minutes = (stop - t).total_seconds() / 60
        if minutes > left[0]:
            cut = _cut_minutes(left[0]) if role == BACKGROUND else None  # '높음' 배경만 잘라 넣기 (결정 D53)
            if cut is None:
                break
            stop, minutes = t + timedelta(minutes=cut), cut
        out.append(Entry(nxt.id, nxt.channel_id, nxt.title, t, stop, 0.0, "fill", source=nxt, role=role))
        used.append(nxt)
        left[0] -= minutes
        t = stop
        if one:
            break
    return out


def _cut_minutes(left: float) -> int | None:
    """'높음' 빈 시간에 방송이 남은 하루 시간보다 길 때 잘라 넣을 분. JOIN_MIN_LEFT_MIN 분 미만이면 None (안 넣음)."""
    cut = int(left)
    return cut if cut >= config.JOIN_MIN_LEFT_MIN else None


def _extend_into_high(
    fills: list[Entry], seg_start: datetime, seg_end: datetime, left: list[float]
) -> datetime:
    """'중간' 구간 끝에서 잘린 칸(바로 앞 채우기 칸)이 '높음' 구간에서도 이어지면 새 칸 없이 그 칸을 늘림 (결정 D54).
    같은 회차는 하루 1칸(M4)이라 새 칸으로는 못 이어 붙임. 늘린 끝 시각을 돌려줌 (못 늘리면 seg_start)."""
    if not fills:
        return seg_start
    last = fills[-1]
    if last.kind != "fill" or last.end != seg_start or not isinstance(last.source, Program):
        return seg_start
    extra = (min(last.source.end, seg_end) - seg_start).total_seconds() / 60
    if extra <= 0:
        return seg_start
    if extra > left[0]:  # 하루 시간에 다 안 들어가면 안 늘림 (자르기는 LG 를 고른 뒤에만 — D53)
        return seg_start
    last.end = seg_start + timedelta(minutes=extra)
    left[0] -= extra
    return last.end


def _gaps(picks: list[Entry], viewing_start: datetime | None, sleep: datetime | None = None):
    """(시작, 끝, 바로 앞 방송 칸) — 첫 칸 앞 구간은 앞 방송이 없음, 마지막 칸 뒤는 취침까지.
    방송 칸이 하나도 없으면 하루 첫 시청 시각~취침 전체가 빈 시간 (켜 두기만 하는 분도 배경 편성)."""
    if not picks:
        if viewing_start is not None and sleep is not None and viewing_start < sleep:
            yield viewing_start, sleep, None
        return
    if viewing_start is not None and viewing_start < picks[0].start:
        yield viewing_start, picks[0].start, None
    for cur, nxt in itertools.pairwise(picks):
        if cur.end < nxt.start:
            yield cur.end, nxt.start, cur
    if sleep is not None and picks[-1].end < sleep:
        yield picks[-1].end, sleep, picks[-1]


def _segments(start: datetime, end: datetime, profile: Profile):
    """빈 시간을 켜짐 단계가 같은 구간으로 나눈다 (정시마다 단계가 바뀔 수 있음)."""
    t = start
    while t < end:
        tier = profile.tier(t.hour)
        nxt = t.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        while nxt < end and profile.tier(nxt.hour) == tier:
            nxt += timedelta(hours=1)
        seg_end = min(nxt, end)
        yield t, seg_end, tier
        t = seg_end


def _novelty_room(
    slots: list[Slot],
    lg_contents: list[LgContent],
    novelty_genres: list[str],
    rules: RuleSet,
    n_picks: int,
    n_lg: int,
    budget: float,
) -> str | None:
    """새로 추천(S5) '여유' (결정 D56): 새로 추천할 장르 LG 중 가장 짧은 것이 켜짐 '높음·중간' 빈자리·남은 하루 시간·
    LG 칸 수(S10) 안에 들어가나. 들어가면 None, 안 들어가면 '해당 없음' 이유 (숫자 근거). 새 장르 방송은 planner 가
    먼저 봤고 남은 시간에 맞는 게 없어서 여기 온 것이라 LG 만 본다."""
    names = "·".join(novelty_genres)
    pool = [c for c in lg_contents if c.genre in novelty_genres and not rules.blocks(c.id, genres_of(c))]
    if not pool:
        return f"해당 없음: 새로 추천할 장르({names})의 LG 콘텐츠가 없고, 그 장르 방송은 남은 자리·하루 시간에 안 맞음"
    shortest = min(c.duration_min for c in pool)
    if n_picks > 0 and n_lg + 1 >= n_picks:  # 빈 하루표면 S10 예외 (D48, allowed() 와 같음)
        return f"해당 없음: LG 칸 수 상한(S10) — LG {n_lg}칸 / 방송 {n_picks}칸"
    if shortest > budget:
        return f"해당 없음: 새 장르({names}) 콘텐츠 최소 {shortest}분 > 남은 하루 {max(0, int(budget))}분"
    widest = max((slot.minutes for slot in slots), default=0)
    if shortest > widest:
        return f"해당 없음: 새 장르({names}) 콘텐츠 최소 {shortest}분 > 가장 긴 빈자리 {int(widest)}분"
    return None


def _choose_lg(
    slots: list[Slot],
    lg_contents: list[LgContent],
    profile: Profile,
    rules: RuleSet,
    floor: float,
    base: list[Entry],
    budget: float,
    novelty_genres: list[str],
    breaks: list[Break],
    keep_score=None,
) -> tuple[list[Entry], str | None]:
    min_score = floor * config.LG_SCORE_RATIO
    n_picks = sum(1 for e in base if e.kind == "pick")
    preset = [e for e in base if e.kind == "lg"]  # 장르 상한 때문에 미리 넣은 LG
    base_minutes = sum(e.minutes for e in base if e.kind != "lg")
    chosen: list[Entry] = []
    used: set[str] = {e.program_id for e in preset}

    def lg_minutes() -> float:
        return sum(e.minutes for e in preset + chosen)

    def allowed(c: LgContent, slot: Slot) -> bool:
        total = base_minutes + lg_minutes() + c.duration_min
        if (
            not base and not chosen
        ):  # 하루표가 비게 생겼으면 LG 1칸은 S9 비율·S10 칸 수 예외 (M9 > 목표, 결정 D48)
            return (
                rules.allows_start(slot.start)
                and not in_break(slot.start, breaks)
                and c.duration_min <= slot.minutes
                and not rules.blocks(c.id, genres_of(c))
                and c.duration_min <= budget
            )
        return (
            c.id not in used
            and rules.allows_start(slot.start)  # "그만 볼래" 뒤에 시작하지 않게
            and not in_break(slot.start, breaks)  # 고정 비움 시간에 시작하지 않게
            and c.duration_min <= slot.minutes
            and not rules.blocks(c.id, genres_of(c))
            and len(preset) + len(chosen) + 1 < n_picks  # S10: LG 칸 수 < 방송 칸 수
            and sum(e.minutes for e in chosen) + c.duration_min
            <= budget  # 하루 총 시간 (미리 넣은 LG 는 이미 뺌)
            and (lg_minutes() + c.duration_min) / total <= config.LG_SHARE_MAX + 1e-9  # S9 비율
        )

    def keeps_channel(s: Scored, slot: Slot) -> bool:
        """채널 그대로 이어질 방송이 LG 와 점수 차 0.1 이내면 LG 대신 채널 그대로 (새로 추천은 예외)."""
        ks = keep_score(slot) if keep_score else None
        tie = ks is not None and s.score <= ks + config.CHANNEL_TIE_SCORE
        slot.prefer_keep = slot.prefer_keep or tie
        return tie

    def options(score_rule: bool) -> list[tuple[Scored, Slot, LgContent]]:
        out = []
        for slot in slots:
            for c in lg_contents:
                if allowed(c, slot):
                    s = score_lg(c, profile, slot.start)
                    if not score_rule or (s.score >= min_score and not keeps_channel(s, slot)):
                        out.append((s, slot, c))
        return sorted(out, key=lambda o: (-o[0].score, o[1].start, o[2].id))

    def take(s: Scored, slot: Slot, c: LgContent, role: str) -> None:
        start = slot.start
        end = start + timedelta(minutes=c.duration_min)
        chosen.append(Entry(c.id, c.source, c.title, start, end, 0.0, "lg", scored=s, source=c, role=role))
        used.add(c.id)
        slot.start = end
        slot.room -= c.duration_min
        slot.prefer_keep = False  # 자리가 옮겨졌으니 다시 판단

    def tier_role(slot: Slot) -> str:
        return BACKGROUND if slot.tier == HIGH else NORMAL

    note = None
    if novelty_genres:
        novel = [o for o in options(not config.NOVELTY_LG_SKIPS_SCORE_RULE) if o[2].genre in novelty_genres]
        if novel:
            take(*novel[0], NOVELTY)
        elif no_room := _novelty_room(
            slots, lg_contents, novelty_genres, rules, n_picks, len(preset) + len(chosen), budget
        ):
            note = no_room
        else:
            note = "새로 추천할 장르의 콘텐츠가 남은 빈자리·LG 조건에 맞지 않음"
    first = [o for o in options(True) if o[1].first]
    if first:
        s, slot, c = first[0]
        take(s, slot, c, tier_role(slot))
    while rest := options(True):
        s, slot, c = rest[0]
        take(s, slot, c, tier_role(slot))
    return chosen, note
