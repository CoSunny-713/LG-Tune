"""v2 배치.

3g: 부적합 판정은 채널 분류(어린이·외국어)·시청 등급(19세) 기준, 제목 규칙은 보조
3f: 탐색(장르 섞기)은 설정도 기록도 없을 때만
3e: 기준점을 그날 점수 분포(60% 지점)로, 빈 시간은 LG 콘텐츠보다 먼저 남은 후보로 메움
3d: 같은 시리즈 방송 중 평소 본 시각에 가까운 것·본방 우선, 좋아하는 시리즈는 다른 회차면 하루 2번(두 번째 감점)
3c: 강한 선호 시리즈(직접 고른 시청 60분 이상 + 설정 시리즈)는 그날 방송이 있으면 하루 최소 1번 (judge 의 guaranteed)
3단계: 점수에 집단 사전값을 섞고(engine_v2.prior), 기록이 없는 날은 한 장르가 너무 많으면 깎아 다시 배치(탐색)
2단계 (점수): engine_v2.scoring — 신호마다 앎/모름, 모르는 칸은 평균 기대값으로 채움 (÷0.75 보정 없음)
1단계 (후보 거르기·중복)
- 부적합(어린이·교육·외국어·성인) 방송은 좋아한다는 신호가 없으면 뺌
  신호 = 그 종류를 실제로 골라 본 기록 / 그 시리즈를 좋아함 / 좋아하는 출연자가 나옴
- 취침 + SLEEP_OVERRUN_MAX_MIN 보다 늦게 끝나는 방송은 뺌
- 같은 시리즈는 하루에 가장 점수 높은 방송 하나만 후보
배치(가중 구간 스케줄링)와 빈 시간 채우기는 v1 과 같은 방식을 쓴다.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..engine_legacy.genres import genres_of
from ..engine_legacy.planner import (
    Candidate,
    Entry,
    _entry,
    _fill_gaps,
    select_best,
    wake_and_sleep,
)
from ..engine_legacy.rules import RuleSet
from ..models.db import LgContent, Program, Senior
from . import config
from .content import program_kind
from .extra import Extra
from .profile import Profile
from .scoring import Scored, score_all


@dataclass
class Judged:
    """후보 판정 (확인 화면이 '왜 빠졌나'를 보여 줄 때도 씀)."""

    program: Program
    scored: Scored
    why_out: str | None  # None 이면 후보
    guaranteed: bool = False  # 강한 선호 시리즈라 하루 최소 1번 넣기로 한 방송
    score: float = 0.0  # 3d: 시각·본방 보정을 거친 점수 (배치에 씀)


def judge(
    programs: list[Program],
    senior: Senior,
    profile: Profile,
    rules: RuleSet,
    day: date,
    extra: Extra | None = None,
) -> tuple[list[Judged], float]:
    extra = extra or Extra()
    wake, sleep = wake_and_sleep(senior, day)
    latest_end = (
        sleep + timedelta(minutes=config.SLEEP_OVERRUN_MAX_MIN)
        if config.SLEEP_OVERRUN_MAX_MIN is not None
        else None
    )
    scores = score_all(programs, profile, senior.family_picks or [], extra)
    fillers = filler_series(programs, profile, extra) if config.FILLER_MODE else set()
    suspects = foreign_suspects(programs, extra) if config.FOREIGN_SUSPECT else set()
    out: list[Judged] = []
    for p in programs:
        s = scores[p.id]
        if not (wake <= p.start < sleep):
            why = "기상 전·취침 후"
        elif not rules.allows_start(p.start) or rules.blocks(p.series_key, genres_of(p)):
            why = "규칙으로 제외"
        elif latest_end is not None and p.end > latest_end and not rules.is_pinned(p.series_key):
            why = "취침을 크게 넘김"
        elif config.FILTER_UNFIT and not _liked_enough(p, profile, extra):
            why = f"취향 밖 {program_kind(p, extra)}"
        elif p.series_key in suspects and not rules.is_pinned(p.series_key):
            why = "외국 의심 방송"
        elif (
            config.KNOWN_ONLY_FALLBACK
            and not rules.is_pinned(p.series_key)
            and _little_known(p, s, profile, extra)
            and (config.KNOWN_ONLY_MAX_SCORE is None or s.score <= config.KNOWN_ONLY_MAX_SCORE)
        ):
            why = "아는 정보 없음"
        elif p.series_key in fillers and config.FILLER_MODE == "drop" and not rules.is_pinned(p.series_key):
            why = "채움 편성"
        else:
            why = None
        score = _adjusted(p, s.score, profile, extra)
        if p.series_key in fillers and config.FILLER_MODE == "penalty":
            score -= config.FILLER_PENALTY
        out.append(Judged(p, s, why, score=score))
    usable = [j for j in out if j.why_out is None]
    if config.ONE_AIRING_PER_SERIES:
        _one_per_series(usable, profile, extra)
    floor = person_floor([j.score for j in usable if j.why_out is None])
    # 강한 선호 시리즈: 그날 후보가 있으면 가장 점수 높은 방송 하나는 기준점과 상관없이 넣음
    _guarantee(out, profile)
    _discover(out, profile, extra)
    for j in out:
        if (
            j.why_out is None
            and j.score < floor
            and not j.guaranteed
            and not rules.is_pinned(j.program.series_key)
        ):
            j.why_out = "기준점 미만"
    return out, floor


def filler_series(programs: list[Program], profile: Profile, extra: Extra) -> set[str]:
    """4-2: '채움 편성' 시리즈 — 한 채널에서 하루 FILLER_AIRINGS 번↑ + TMDB 미연결 + 출연진 없음 + 시청자 기록·설정에 없음."""
    if not extra.has_tmdb_info:
        return set()
    per: dict[tuple[str, str], int] = {}
    has_cast: set[str] = set()
    for p in programs:
        per[(p.series_key, p.channel_id)] = per.get((p.series_key, p.channel_id), 0) + 1
        if p.cast:
            has_cast.add(p.series_key)
    keys = {k for (k, _c), n in per.items() if n >= config.FILLER_AIRINGS}
    return {
        k
        for k in keys
        if k not in extra.tmdb_linked
        and k not in has_cast
        and k not in profile.seen_series
        and profile.base.series.get(k, 0.0) <= 0
    }


def foreign_suspects(programs: list[Program], extra: Extra) -> set[str]:
    """5-2c: (a) TMDB 매칭 실패 (b) 같은 채널 하루 N번↑ (c) 드라마·영화 — 셋 다 만족하는 시리즈."""
    if not extra.has_tmdb_info:
        return set()
    per: dict[tuple[str, str], int] = {}
    cast_keys: set[str] = set()
    genre_keys: set[str] = set()
    for p in programs:
        per[(p.series_key, p.channel_id)] = per.get((p.series_key, p.channel_id), 0) + 1
        if p.cast:
            cast_keys.add(p.series_key)
        if set(genres_of(p)) & set(config.FOREIGN_SUSPECT_GENRES):
            genre_keys.add(p.series_key)
    repeated = {k for (k, _c), n in per.items() if n >= config.FOREIGN_SUSPECT_AIRINGS}
    return {
        k
        for k in repeated & genre_keys
        if k not in extra.tmdb_linked and k not in extra.origins and k not in cast_keys
    }


def _little_known(p: Program, s: Scored, profile: Profile, extra: Extra) -> bool:
    """5-2a: TMDB 미연결 + 출연진 없음 + 설명 없음 + 지상파·종편 아님 + 그 시청자의 기록·설정 근거 없음."""
    if not extra.has_tmdb_info or p.series_key in extra.tmdb_linked or p.cast:
        return False
    if (extra.program(p.id).description or "").strip() or p.channel_id in config.CHANNEL_TIER:
        return False
    if any(s.evidence.get(k) in ("log", "seed") for k in ("series", "cast")):  # 장르 근거는 너무 넓어 안 봄
        return False
    return p.series_key not in profile.seen_series


def _guarantee(out: list[Judged], profile: Profile) -> None:
    """3c·3i-1·3i-2: 강한 선호 시리즈마다 그날 가장 점수 높은 방송을 보장하고, 몰아보기로 남긴 다른 회차도 보장.
    개수는 시간 예산으로: 보장 방송 시간 합계가 (평소 하루 시청 시간 × 비율)을 넘지 않을 때까지 (첫 번째는 항상)."""
    budget = profile.daily_watch_min * config.GUARANTEE_BUDGET_SHARE if config.GUARANTEE_BY_BUDGET else None
    cap = config.MAX_GUARANTEED_SERIES if config.GUARANTEE_BY_BUDGET else 4
    used, count = 0.0, 0
    chosen: list[Judged] = []
    for key in profile.strong_series:
        if count >= cap:
            break
        mine = sorted(
            (j for j in out if j.why_out is None and j.program.series_key == key),
            key=lambda j: (-j.score, j.program.start),
        )
        got = False
        for j in mine:
            minutes = (j.program.end - j.program.start).total_seconds() / 60
            if budget is not None and chosen and used + minutes > budget:
                break
            if _overlaps(j, chosen):
                continue
            j.guaranteed = True
            chosen.append(j)
            used += minutes
            got = True
        count += got


def _discover(out: list[Judged], profile: Profile, extra: Extra) -> None:
    """4-4: 좋아하는 인물(기록·설정)이 출연하는데 그 시청자 기록에 없는 시리즈 중 점수가 가장 높은 방송 DISCOVERY_SLOTS 개를 보장.
    같은 시리즈는 한 번만, 이미 보장된 방송과 시간이 겹치면 건너뜀."""
    if config.DISCOVERY_SLOTS <= 0:
        return
    taken = [j for j in out if j.guaranteed]
    seen_keys = {j.program.series_key for j in taken}
    pool = sorted(
        (
            j
            for j in out
            if j.why_out is None
            and not j.guaranteed
            and j.program.series_key not in profile.seen_series
            and j.scored.top_cast is not None
            and j.scored.evidence.get("cast") in ("log", "seed")
        ),
        key=lambda j: (-j.score, j.program.start, j.program.id),
    )
    n = 0
    for j in pool:
        if n >= config.DISCOVERY_SLOTS:
            break
        if j.program.series_key in seen_keys or _overlaps(j, taken):
            continue
        j.guaranteed = True
        taken.append(j)
        seen_keys.add(j.program.series_key)
        n += 1


def _quantile(values: list[float], q: float) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    pos = q * (len(v) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def person_floor(scores: list[float]) -> float:
    """3e: 그 사람의 그날 점수 분포로 정한 기준점 (고정 0.35 대신)."""
    return max(config.FLOOR_MIN, _quantile(scores, config.FLOOR_QUANTILE))


def _adjusted(p: Program, score: float, profile: Profile, extra: Extra) -> float:
    """3d: 본방 가산, 그 시리즈를 평소 본 시각에서 먼 방송 감점."""
    if extra.program(p.id).is_rerun is False:
        score += config.FIRST_RUN_BONUS
    seen = profile.series_minutes.get(p.series_key)
    factor = 1.0
    is_fav = (
        p.series_key in profile.strong_series
        or profile.base.series.get(p.series_key, 0.0) >= config.FAV_SERIES_MIN
    )
    if not seen and config.HABIT_FALLBACK and is_fav:
        # 3h: 좋아하는 시리즈인데 그 시리즈를 본 기록이 없으면(설정으로만 앎) 평소 TV 보던 시각대로 대신함
        seen, factor = profile.habit_minutes, config.HABIT_FALLBACK_FACTOR
    if seen:
        at = p.start.hour * 60 + p.start.minute
        hours = min(abs(at - m) for m in seen) / 60
        score -= factor * min(config.HABIT_PENALTY_MAX, config.HABIT_PENALTY_PER_HOUR * hours)
    return score


def _overlaps(j: Judged, kept: list[Judged]) -> bool:
    return any(j.program.start < k.program.end and k.program.start < j.program.end for k in kept)


def _target_airings(key: str, profile: Profile) -> tuple[int, bool]:
    """시리즈의 하루 최대 방송 횟수와, 회차를 모를 때도 겹치지 않으면 넣을지(몰아보기).
    강한 선호 시리즈는 기록에서 배운 '본 날 하루 평균 횟수'(없으면 1), 그냥 좋아하는 시리즈는 MAX_AIRINGS_FAV."""
    if config.BINGE and key in profile.strong_series:
        n = round(profile.series_per_day.get(key, 1.0))
        return max(1, min(config.MAX_BINGE_AIRINGS, n)), config.BINGE_UNKNOWN_EPISODES
    if key in profile.strong_series or profile.base.series.get(key, 0.0) >= config.FAV_SERIES_MIN:
        return config.MAX_AIRINGS_FAV, False
    return 1, False


def _one_per_series(usable: list[Judged], profile: Profile, extra: Extra) -> None:
    """시리즈마다 점수 가장 높은 방송 하나. 좋아하는 시리즈는 서로 다른 회차로 더 (두 번째부터 감점).
    같은 회차는 반복하지 않는다. 회차를 모르면: 몰아보기 시리즈는 방송 시각이 겹치지 않는 것만, 아니면 반복 안 함."""
    groups: dict[str, list[Judged]] = {}
    for j in usable:
        groups.setdefault(j.program.series_key, []).append(j)
    for key, js in groups.items():
        js.sort(key=lambda j: (-j.score, j.program.start, j.program.id))
        keep = [js[0]]
        target, allow_unknown = _target_airings(key, profile)
        for j in js[1:]:
            if len(keep) >= target:
                break
            if _overlaps(j, keep):
                continue
            ep = extra.program(j.program.id).episode
            kept_eps = [extra.program(k.program.id).episode for k in keep]
            if ep and all(kept_eps):
                if ep in kept_eps:
                    continue  # 같은 회차
            elif not allow_unknown:
                continue  # 회차를 모르면 (몰아보기가 아니면) 반복하지 않음
            j.score -= config.SECOND_AIRING_PENALTY
            keep.append(j)
        for j in js:
            if j not in keep:
                j.why_out = "같은 시리즈 다른 시간"


def _liked_enough(p: Program, profile: Profile, extra: Extra) -> bool:
    kind = program_kind(p, extra)
    if kind is None or kind in profile.unfit_ok:
        return True
    base = profile.base
    return base.series.get(p.series_key, 0.0) > 0 or any(base.cast.get(c, 0.0) > 0 for c in p.cast or [])


def build_plan(
    programs: list[Program],
    lg_contents: list[LgContent],
    senior: Senior,
    profile: Profile,
    rules: RuleSet,
    day: date,
    extra: Extra | None = None,
) -> list[Entry]:
    wake, _ = wake_and_sleep(senior, day)
    judged, floor = judge(programs, senior, profile, rules, day, extra)
    usable = [j for j in judged if j.why_out is None]
    penalty: dict[str, float] = {}  # 장르 → 점수 배율 (탐색)
    # 3f: 설정도 기록도 없을 때만 장르를 섞어 반응을 빨리 배움 (설정이 있으면 말한 취향을 따름)
    no_info = profile.n_logs == 0 and (profile.seed_items == 0 or not config.EXPLORE_ONLY_WITHOUT_SETTINGS)
    rounds = config.EXPLORE_ROUNDS if no_info else 0
    for _ in range(rounds + 1):
        cands = [
            Candidate(
                j.program.id,
                j.program.start,
                j.program.end,
                # 탐색 감점은 기준점 위 여유분에만 → 순서만 바뀌고, 대안이 없으면 그대로 뽑힘
                floor + (j.score - floor) * penalty.get(_main_genre(j.program), 1.0),
                floor=floor,
                pinned=rules.is_pinned(j.program.series_key) or j.guaranteed,
                payload=(j.program, j.scored),
            )
            for j in usable
        ]
        chosen = select_best(cands)
        over = _over_share(chosen)
        if not over or rounds == 0:
            break
        penalty[over] = penalty.get(over, 1.0) * config.EXPLORE_PENALTY
    # Entry.pinned 는 '매일 챙겨 줘' 규칙일 때만 (이유 문장이 달라짐). 보장 방송은 일반 방송처럼 이유를 댐
    picks = [
        _entry(c.payload[0], c.payload[1], "pick", pinned=rules.is_pinned(c.payload[0].series_key))
        for c in chosen
    ]
    # 빈 시간 '채널 유지'는 걸러진 방송(부적합·취침 넘김)으로 채우지 않게, 후보로 남을 수 있었던 방송만 씀
    fillable = [j.program for j in judged if j.why_out in (None, "같은 시리즈 다른 시간", "기준점 미만")]
    _, sleep = wake_and_sleep(senior, day)
    if config.FILL_WITH_CANDIDATES:
        picks = _fill_with_candidates(picks, judged, wake, sleep)
    return _fill_gaps(picks, fillable, lg_contents, profile.base, rules, wake)


def _main_genre(p: Program) -> str:
    return genres_of(p)[0]


def _over_share(chosen: list[Candidate]) -> str | None:
    """방송 시간 중 EXPLORE_MAX_GENRE_SHARE 를 넘는 장르 (가장 많은 것 하나), 없으면 None."""
    minutes: dict[str, float] = {}
    for c in chosen:
        g = _main_genre(c.payload[0])
        minutes[g] = minutes.get(g, 0.0) + (c.end - c.start).total_seconds() / 60
    total = sum(minutes.values())
    if not total:
        return None
    g, m = max(minutes.items(), key=lambda kv: (kv[1], kv[0]))
    return g if m / total > config.EXPLORE_MAX_GENRE_SHARE else None


def _gaps(entries: list[Entry], wake: datetime, sleep: datetime) -> list[tuple[datetime, datetime, bool]]:
    """하루표 빈 구간 (시작, 끝, 마지막 구간인가). 기상~첫 방송, 방송 사이, 마지막 방송~취침."""
    out: list[tuple[datetime, datetime, bool]] = []
    cur = wake
    for e in sorted(entries, key=lambda e: e.start):
        if e.start > cur:
            out.append((cur, e.start, False))
        cur = max(cur, e.end)
    if cur < sleep:
        out.append((cur, sleep, True))
    return out


def _fill_with_candidates(
    picks: list[Entry], judged: list[Judged], wake: datetime, sleep: datetime
) -> list[Entry]:
    """3e: LG 콘텐츠·채널 유지보다 먼저, 남은 후보 중 다음으로 좋은 방송으로 빈 시간을 메운다.
    빈 구간에 통째로 들어가는 방송(마지막 구간은 시작만 취침 전이면 됨)을 점수 순으로, 시리즈 중복 없이."""
    candidates = [j for j in judged if j.why_out in (None, "기준점 미만")]
    if not candidates:
        return picks
    fill_floor = _quantile([j.score for j in candidates], config.FILL_QUANTILE)
    taken = {e.source.series_key for e in picks}
    pool = [j for j in candidates if j.program.series_key not in taken and j.score >= fill_floor]
    out = list(picks)
    while pool:
        best: Judged | None = None
        for g_start, g_end, tail in _gaps(out, wake, sleep):
            if (g_end - g_start).total_seconds() / 60 < config.MIN_FILL_GAP_MIN:
                continue
            for j in pool:
                p = j.program
                fits = p.start >= g_start and (p.end <= g_end or (tail and p.start < g_end))
                if fits and (best is None or (j.score, p.id) > (best.score, best.program.id)):
                    best = j
        if best is None:
            break
        out.append(_entry(best.program, best.scored, "pick"))
        pool = [j for j in pool if j.program.series_key != best.program.series_key]
    return sorted(out, key=lambda e: e.start)
