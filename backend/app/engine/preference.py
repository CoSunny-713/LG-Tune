"""① 취향 추정: 시청 기록 + 첫날 정보(관심사) → 취향 점수표(0~1)와 시청 습관.

- 신호 세기: 직접 고름 1.0 / 이어짐·추천 0.3 / 5분 미만·취소 0
- 본 날 기준 반감기: 최근 본 날부터 세어 14번째 본 날의 기록은 절반 (달력 날짜가 아님 — 띄엄띄엄 보는 분도 공평)
- 기록이 적으면 첫날 정보(seed_prefs)를 더 믿음: 기록 비중 = n / (n + 10)
- 장르가 여러 개인 기록은 각 장르에 같은 무게로 더함 (나눠 갖지 않음)
- 장르 노출 보정 (D57): 지난 편성이 있으면 장르 = 본 횟수 ÷ (그 시각 편성 노출 기대 횟수 + 작은 값), 직접 고른 기록만.
  편성에 많이 나오는 장르(뉴스 등)가 '많이 봤다'로 부풀려지지 않게. 지난 편성이 없으면 본 횟수 그대로
- 평가 (D59): 좋아요·싫어요는 시리즈 합에 ±1.0 × 같은 반감기 (5분 필터 밖, 출연자·장르엔 안 넣음), 합이 0 미만이면 0.
  '다음에'(feedback=next) 기록은 시리즈 합에서 뺌 (지금은 아니라는 뜻이지 싫다는 뜻이 아님)
- 시리즈 점수엔 완주 추정 가중치(끝난 이유 별)도 곱함. 같은 시리즈를 자꾸 건너뛰면 7일 쉬어가기 (출연자 점수는 그대로)
- 시간대 습관은 1시간 단위, 그 시각 기록이 적으면 4구간(아침·낮·저녁·밤) 값
- 하루 틀(시청 시간대·하루 총 시간)은 신호 세기와 상관없이 TV 켜짐 패턴으로 (tv_pattern.py)
- 장르별 실제 시청 비율은 직접 고른 시청으로
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from ..models.db import Program, Senior, UserRule, WatchLog
from . import config
from .breaks import parse_hhmm
from .choice_model import ChoiceModel
from .choice_model import features as choice_features
from .choice_model import fit as fit_choice
from .genres import genres_of
from .tv_pattern import (
    LOW,
    continued_share_by_hour,
    daily_on_minutes,
    on_ratio_by_hour,
    tier_of,
    usual_channel_by_hour,
)


def band_of(dt: datetime) -> str:
    """시각 → 시간대 이름 (아침·낮·저녁·밤). 0~5시는 밤."""
    for name, start, end in config.TIME_BANDS:
        if start <= dt.hour < end:
            return name
    return "밤"


@dataclass(frozen=True)
class WeightedLog:
    log: WatchLog
    weight: float  # 신호 세기 × 반감기 × 머문 시간 (취향 점수에 더하는 값)
    recency: float = (
        1.0  # 반감기만 (시간대 기록이 충분한지 셀 때 — 신호·머문 시간과 상관없이 '기록이 있었나')
    )


def dwell_factor(watched_min: float) -> float:
    """머문 시간 무게 (D89): 본 분 ÷ DWELL_FULL_MIN, 최대 1. DWELL_FULL_MIN 이 0 이면 늘 1 (끔)."""
    full = config.DWELL_FULL_MIN
    return 1.0 if full <= 0 else min(1.0, watched_min / full)


@dataclass
class Profile:
    series: dict[str, float]
    cast: dict[str, float]
    genre: dict[str, float]
    timeslot: dict[str, float]  # 시간대 이름 → 0~1
    history_share: float  # 시청 기록을 믿는 비율 (0 = 첫날 정보만)
    n_logs: int
    daily_budget_min: float = config.DEFAULT_BUDGET_MIN  # 하루 총 시간 상한 (분) = 하루 TV 켜짐 시간 평균
    focus_budget_min: float | None = (
        None  # 집중 시청(pick) 상한 = 골라 본 시간 평균. None 이면 하루 총 시간과 같음
    )
    on_ratio: dict[int, float] = field(default_factory=dict)  # 시각(0~23) → TV 켜짐 비율. 비면 패턴 모름
    usual_channel: dict[int, str] = field(default_factory=dict)  # 시각 → 평소 켜 두는 채널
    continued_share: dict[int, float] = field(
        default_factory=dict
    )  # 시각 → 켜짐 중 '이어 봄' 비율 (틀어 두는 시각, D41)
    seen_channels: set[str] = field(
        default_factory=set
    )  # 직접 골라 본 채널 (숨긴 채널을 다시 보여 줄지, D94)
    left_on_series: set[str] = field(default_factory=set)  # '틀어만 놓기' 기록만 있는 시리즈 → 배경 편성 후보
    timeslot_hour: dict[int, float] = field(default_factory=dict)  # 시각(0~23) → 시간대 습관 0~1
    hour_weight: dict[int, float] = field(
        default_factory=dict
    )  # 시각별 기록 무게 합(반감기만) — 적으면 4구간 값
    paused: dict[str, date] = field(default_factory=dict)  # 쉬어가는 시리즈 → 이 날짜 전까지
    genre_watch_share: dict[str, float] = field(
        default_factory=dict
    )  # 대표 장르별 실제 시청 비율 (직접 고른 시청)
    genre_seen_share: dict[str, float] = field(
        default_factory=dict
    )  # 장르 목록 기준, 시청 시간 중 그 장르가 든 비율
    trial_genres: tuple[str, ...] = ()  # 관심사 맛보기 장르 (D73): 바꾼 뒤 며칠, 새로 추천 칸에 먼저
    choice: "ChoiceModel | None" = None  # 배운 선택 모형 (D78). None = 손 가중치
    channel: dict[str, float] = field(
        default_factory=dict
    )  # 채널 → 골라 본 정도 0~1 (D96, config.CHANNEL_WEIGHT 가 0 이면 안 씀)
    ml_scores: dict[str, float] = field(
        default_factory=dict
    )  # 방송 ID → 밖에서 학습한 모델 점수 (D95). 비어 있으면 엔진 점수 그대로
    pick_rate: dict[int, float] = field(
        default_factory=dict
    )  # 시각 → 하루 평균 '직접 고른' 횟수/분 (기대 시청 D78). 비면 모름
    genre_by_band: dict[str, dict[str, float]] = field(
        default_factory=dict
    )  # 시간대(아침·낮·저녁·밤) → 장르 취향 0~1 (D88). 기록이 충분한 시간대만
    cold_fill: bool = False  # 첫 주 하루표 (D87): 켜짐 패턴을 몰라 기상~취침 전체를 채우는 중
    timeslot_seen: set[str] | None = (
        None  # 실제 시청 기록이 있는 시간대(아침·낮·저녁·밤). None = 손으로 만든 취향표
    )

    def timeslot_has_history(self, dt: datetime) -> bool:
        """그 시각의 시간대 습관이 실제 기록에서 나왔나 (기록이 없으면 중립값일 뿐이라 이유로 못 씀).
        손으로 만든 취향표(timeslot_seen=None)는 주어진 값을 실제 습관으로 봄."""
        return self.timeslot_seen is None or band_of(dt) in self.timeslot_seen

    def timeslot_score(self, dt: datetime) -> float:
        """그 시각의 시간대 습관: 1시간 단위 기록이 충분하면 그 시각 값, 아니면 4구간 값."""
        if self.hour_weight.get(dt.hour, 0.0) >= config.TIMESLOT_HOUR_MIN_WEIGHT:
            return self.timeslot_hour.get(dt.hour, 0.0)
        return self.timeslot.get(band_of(dt), 0.0)

    def genre_at(self, genre: str, dt: datetime) -> float:
        """그 시각의 장르 점수 (D88): 전체 장르 취향에 그 시간대 장르 습관을 섞음. 그 시간대 기록이 적으면 전체 취향 그대로.
        전체 취향이 0 인 장르는 0 (본 적 없는 장르를 시간대만으로 올리지 않음)."""
        overall = self.genre.get(genre, 0.0)
        band = self.genre_by_band.get(band_of(dt))
        mix = config.BAND_GENRE_MIX
        if overall <= 0 or band is None or mix <= 0:
            return overall
        return (1 - mix) * overall + mix * (
            self.history_share * band.get(genre, 0.0) + (1 - self.history_share) * overall
        )

    def tier(self, hour: int) -> str:
        """그 시각의 TV 켜짐 단계 (높음·중간·낮음). 패턴을 모르면 '중간'."""
        return tier_of(self.on_ratio, hour)

    def left_on(self, hour: int) -> bool:
        """그 시각은 TV 를 틀어 두는 시각인가 (켜짐 중 '이어 봄' 비율 ≥ LEFT_ON_HOUR_SHARE, 결정 D41)."""
        return self.continued_share.get(hour, 0.0) >= config.LEFT_ON_HOUR_SHARE

    def viewing_hours(self) -> set[int]:
        """시청 시간대 = TV 켜짐 단계가 '중간' 이상인 시각들 (패턴을 모르면 0~23시 전부)."""
        return {h for h in range(24) if self.tier(h) != LOW}

    @property
    def pattern_known(self) -> bool:
        return bool(self.on_ratio)

    @property
    def knows_taste(self) -> bool:
        """관심사나 시청 기록에서 시리즈·출연자·장르 취향을 하나라도 알고 있나."""
        return any(v > 0 for d in (self.series, self.cast, self.genre) for v in d.values())

    def favorite_genre(self) -> str | None:
        """가장 좋아하는 장르 (같으면 이름순). 모르면 None."""
        liked = [(v, g) for g, v in self.genre.items() if v > 0]
        return min(liked, key=lambda vg: (-vg[0], vg[1]))[1] if liked else None


def weigh_logs(logs: list[WatchLog], today: date) -> list[WeightedLog]:
    """취향 계산에 쓸 기록과 그 무게. 버릴 기록(5분 미만·취소·60일 넘음·신호 0)은 빠진다."""
    kept = [
        lg
        for lg in logs
        if not lg.cancelled
        and lg.watched_min >= config.MIN_WATCH_MIN
        and 0 <= (today - lg.started_at.date()).days <= config.MAX_AGE_DAYS
        and config.SIGNAL.get(lg.how_started, 0) > 0
    ]
    viewing_days = sorted({lg.started_at.date() for lg in kept}, reverse=True)
    rank = {d: i for i, d in enumerate(viewing_days)}  # 0 = 가장 최근에 본 날
    # 반감기: 최근 본 날에서 14번째 본 날 전 기록은 무게 절반, 28번째는 1/4 ... (0.5 ^ (몇 번째 본 날 / 14))
    out = []
    for lg in kept:
        recency = 0.5 ** (rank[lg.started_at.date()] / config.HALF_LIFE_VIEW_DAYS)
        out.append(
            WeightedLog(lg, config.SIGNAL[lg.how_started] * recency * dwell_factor(lg.watched_min), recency)
        )
    return out


def _recent(logs: list[WatchLog], today: date, signals: tuple[str, ...]) -> list[WatchLog]:
    """최근 PATTERN_RECENT_DAYS 일 안의 유효 기록 중 how_started 가 signals 인 것."""
    return [
        w.log
        for w in weigh_logs(logs, today)
        if w.log.how_started in signals
        and (today - w.log.started_at.date()).days <= config.PATTERN_RECENT_DAYS
    ]


def pick_rate_by_hour(logs: list[WatchLog], today: date) -> dict[int, float]:
    """기대 시청(D78)용: 시각(0~23) → 하루 평균 '직접 고른' 횟수/분. 최근 PATTERN_RECENT_DAYS 일의 유효 기록 중
    FOCUS_SIGNALS(직접 고름·추천으로 봄). 날 수 = 유효 기록이 있는 날. 켜짐 패턴을 모르면(기록 있는 날 부족) 빈 dict."""
    if not on_ratio_by_hour(logs, today):
        return {}
    recent = [
        w.log
        for w in weigh_logs(logs, today)
        if (today - w.log.started_at.date()).days <= config.PICK_RATE_DAYS
    ]
    days = {lg.started_at.date() for lg in recent}
    if not days:
        return {}
    count: dict[int, float] = defaultdict(float)
    for lg in recent:
        if lg.how_started in config.FOCUS_SIGNALS:
            count[lg.started_at.hour] += 1
    return {h: c / len(days) / 60 for h, c in count.items()}


def focus_budget_min(logs: list[WatchLog], today: date) -> float | None:
    """집중 시청 상한 = 최근 14일 동안 직접 고르거나 추천으로 본(FOCUS_SIGNALS) 시간의 하루 평균 (그런 기록이 있는 날 기준).
    TV 켜짐 패턴을 모르면(기록 있는 날 < PATTERN_MIN_DAYS) None → 하루 총 시간을 그대로 씀."""
    if not on_ratio_by_hour(logs, today):
        return None
    minutes: dict[date, float] = defaultdict(float)
    for log in _recent(logs, today, config.FOCUS_SIGNALS):
        minutes[log.started_at.date()] += log.watched_min
    return sum(minutes.values()) / len(minutes) if minutes else 0.0


def daily_budget_min(logs: list[WatchLog], today: date) -> float:
    """하루 총 시간 상한 = 하루 TV 켜짐 시간 평균 (tv_pattern.daily_on_minutes, 모든 신호 100%)."""
    return daily_on_minutes(logs, today)


def genre_watch_share(logs: list[WatchLog], today: date) -> dict[str, float]:
    """대표 장르별 실제 시청 비율 (최근 직접 고른 시청 시간 기준). 기준표 S2 상한에 씀."""
    minutes: dict[str, float] = defaultdict(float)
    for log in _recent(logs, today, config.WATCH_SHARE_SIGNALS):
        minutes[log.genre] += log.watched_min
    total = sum(minutes.values())
    return {g: m / total for g, m in minutes.items()} if total else {}


def genre_seen_share(logs: list[WatchLog], today: date) -> dict[str, float]:
    """장르 목록 기준으로, 유효 시청 시간 중 그 장르가 들어 있던 비율. "거의 안 본 장르"(새로 추천) 판단에 씀."""
    kept = [w.log for w in weigh_logs(logs, today)]
    total = sum(log.watched_min for log in kept)
    minutes: dict[str, float] = defaultdict(float)
    for log in kept:
        for g in genres_of(log):
            minutes[g] += log.watched_min
    return {g: m / total for g, m in minutes.items()} if total else {}


def paused_series(logs: list[WatchLog], today: date, rules: list[UserRule] | None = None) -> dict[str, date]:
    """반복 거절 쉬어가기: REJECT_WINDOW_DAYS 일 안에 같은 시리즈를 건너뜀·"됐다"(REJECT_REASONS)로
    REJECT_COUNT 번 끝내면, 그 거절 날부터 PAUSE_DAYS 일 동안 쉼 → 지금 쉬는 시리즈 {시리즈: 쉬기 끝나는 날}.
    5분 미만 기록도 세지만 "방금 거 취소"(cancelled) 기록은 안 셈. unpause 규칙이 있으면 그 날까지의 거절은 잊음."""
    forgiven: dict[str, date] = {}
    for r in rules or []:
        if r.active and r.kind == "unpause" and r.target_type == "series" and r.date:
            d = date.fromisoformat(r.date)
            forgiven[r.target] = max(d, forgiven.get(r.target, d))
    rejections: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for log in logs:
        d = log.started_at.date()
        weight = reject_weight(log)
        if (
            not log.cancelled
            and weight > 0
            and 0
            < (today - d).days
            <= config.MAX_AGE_DAYS  # 자르는 곳에 따라 "3번 묶음"이 바뀌지 않게 취향 기록 범위(60일) 전체
            and d > forgiven.get(log.series_key, date.min)
        ):
            rejections[log.series_key].append((d, weight))
    out = {}
    for key, days in rejections.items():
        until = _last_pause_end(sorted(days))
        if until is not None and today < until:
            out[key] = until
    return out


def reject_weight(log: WatchLog) -> float:
    """쉬어가기 셈 무게 (D59): feedback 이 next·help·dislike 면 REJECT_FEEDBACK_WEIGHT, 없으면 끝난 이유가
    REJECT_REASONS(건너뜀·'됐다')일 때 1.0, 그 밖엔 0."""
    if log.feedback in config.REJECT_FEEDBACK_WEIGHT:
        return config.REJECT_FEEDBACK_WEIGHT[log.feedback]
    return 1.0 if (log.end_reason or "completed") in config.REJECT_REASONS else 0.0


def _last_pause_end(days: list[tuple[date, float]]) -> date | None:
    """거절 (날짜, 무게)를 시간 순으로 더하다가 REJECT_WINDOW_DAYS 안의 합이 REJECT_COUNT 이상이 되면 그날부터
    PAUSE_DAYS 일 쉬고, 그때까지의 거절은 잊고 다시 셈. 마지막 쉬어가기가 끝나는 날 (한 번도 안 쉬면 None)."""
    count: list[tuple[date, float]] = []
    until = None
    for d, w in days:
        count = [(x, v) for x, v in count if (d - x).days < config.REJECT_WINDOW_DAYS] + [(d, w)]
        if sum(v for _, v in count) >= config.REJECT_COUNT - 1e-9:
            until, count = d + timedelta(days=config.PAUSE_DAYS), []
    return until


def rating_by_series(logs: list[WatchLog], weighted: list[WeightedLog]) -> dict[str, float]:
    """평가 (D59): 좋아요·싫어요를 시리즈별로 ±RATING_WEIGHT × 반감기. 5분 필터 밖에서 따로 셈 (2분 보고 싫어요도).
    취소·60일 넘음만 뺌. 반감기의 '본 날 순위'는 weigh_logs 와 같은 본 날 기준 (그날보다 최근에 본 날 수)."""
    viewing_days = sorted({w.log.started_at.date() for w in weighted}, reverse=True)
    out: dict[str, float] = defaultdict(float)
    for lg in logs:
        if lg.cancelled or lg.feedback not in config.RATING_WEIGHT:
            continue
        d = lg.started_at.date()
        rank = sum(1 for v in viewing_days if v > d)
        out[lg.series_key] += config.RATING_WEIGHT[lg.feedback] * 0.5 ** (rank / config.HALF_LIFE_VIEW_DAYS)
    return out


def waking_minutes(senior: Senior) -> float:
    """기상~취침 길이(분). 취침이 기상보다 이르면 다음 날 그 시각, 깨진 값은 06:00·22:00 (planner.wake_and_sleep 과 같은 규칙)."""
    wake = parse_hhmm(senior.wake_time) or time(6, 0)
    sleep = parse_hhmm(senior.sleep_time) or time(22, 0)
    minutes = (sleep.hour * 60 + sleep.minute) - (wake.hour * 60 + wake.minute)
    return float(minutes if minutes > 0 else minutes + 24 * 60)


def _normalize(d: dict[str, float]) -> dict[str, float]:
    top = max(d.values(), default=0.0)
    return {k: v / top for k, v in d.items()} if top > 0 else {}


def find_trial_genres(source: str, seed: dict, seen_share: dict[str, float], today: date) -> tuple[str, ...]:
    """관심사 맛보기 장르 (D73): 바꾼 날부터 TRIAL_DAYS 안이고, 아직 거의 안 보는 고른 장르 (고른 순서)."""
    days, set_on = config.TRIAL_DAYS.get(source), seed.get("set_on")
    if not days or not set_on or not 0 <= (today - date.fromisoformat(set_on)).days < days:
        return ()
    return tuple(g for g in seed.get("genres") or [] if seen_share.get(g, 0.0) < config.TRIAL_MAX_SEEN_SHARE)


def _blend(history: dict[str, float], seed: dict[str, float], share: float) -> dict[str, float]:
    keys = history.keys() | seed.keys()
    return {k: share * history.get(k, 0.0) + (1 - share) * seed.get(k, 0.0) for k in keys}


def _left_on_only(weighted: list[WeightedLog], seed: dict) -> set[str]:
    """'틀어만 놓기'(continued) 기록만 있고 직접 고르거나 추천으로 본 적이 없는 시리즈 (관심사로 고른 시리즈는 제외)."""
    hows: dict[str, set[str]] = defaultdict(set)
    for w in weighted:
        hows[w.log.series_key].add(w.log.how_started)
    return {k for k, h in hows.items() if h == {"continued"}} - set(seed.get("series") or [])


def exposure_corrected_genre(weighted: list[WeightedLog], past_programs: list[Program]) -> dict[str, float]:
    """장르 노출 보정 (D57): 직접 고른 기록마다, 그 시각 방송 중이던 방송들의 장르 비율만큼 '기대 횟수'를 더하고
    장르 점수 = 본 횟수 ÷ (기대 횟수 + GENRE_EXPOSURE_PRIOR). 쓸 수 있는 기록이 없으면 빈 dict (→ 본 횟수 방식)."""
    by_day: dict[date, list[Program]] = defaultdict(list)
    for p in past_programs:
        by_day[p.start.date()].append(p)
        if p.end.date() != p.start.date():  # 자정 넘는 방송은 다음 날 기록에서도 찾게
            by_day[p.end.date()].append(p)
    seen, expected = defaultdict(float), defaultdict(float)
    for w in weighted:
        if w.log.how_started != "chosen":
            continue
        t = w.log.started_at
        airing = [p for p in by_day.get(t.date(), []) if p.start <= t < p.end]
        if not airing:
            continue
        for g in genres_of(w.log):
            seen[g] += w.weight
        for p in airing:
            for g in genres_of(p):
                expected[g] += w.weight / len(airing)
    return {g: seen[g] / (expected[g] + config.GENRE_EXPOSURE_PRIOR) for g in seen}


def learn_choice(logs: list[WatchLog], today: date, past_programs: list[Program]) -> ChoiceModel | None:
    """선택 모형 학습 (D78): 기록 범위(60일) 안의 직접 고른 시청마다 '그 시각 방송 중이던 것 중 무엇을 골랐나'.
    시리즈 특징은 그날 전까지의 횟수로만 (정답 누수 없음). 예측용 횟수는 오늘 전까지 전부."""
    by_day: dict[date, list[Program]] = defaultdict(list)
    for p in past_programs:
        by_day[p.start.date()].append(p)
        if p.end.date() != p.start.date():
            by_day[p.end.date()].append(p)
    picks = sorted(
        (
            lg
            for lg in logs
            if lg.how_started == "chosen"
            and not lg.cancelled
            and lg.watched_min >= config.MIN_WATCH_MIN
            and 0 < (today - lg.started_at.date()).days <= config.MAX_AGE_DAYS
        ),
        key=lambda lg: lg.started_at,
    )
    genres = tuple(sorted({g for p in past_programs for g in genres_of(p)}))
    seen: dict[str, int] = defaultdict(int)
    events, pending, day = [], [], None
    for lg in picks:
        t = lg.started_at
        if t.date() != day:  # 전날까지 본 것만 특징에 (같은 날 기록은 날이 바뀐 뒤 더함)
            for key in pending:
                seen[key] += 1
            pending, day = [], t.date()
        airing = [p for p in by_day.get(t.date(), []) if p.start <= t < p.end]
        k = next((i for i, p in enumerate(airing) if p.channel_id == lg.channel_id), None)
        if k is not None:
            events.append((k, [choice_features(p, t, seen, genres) for p in airing]))
        pending.append(lg.series_key)
    for key in pending:
        seen[key] += 1
    return fit_choice(events, genres, seen)


def band_genre_taste(
    weighted: list[WeightedLog], past_programs: list[Program]
) -> dict[str, dict[str, float]]:
    """시간대별 장르 습관 (D88): 시간대(아침·낮·저녁·밤)마다 그 시간대 기록만으로 장르 점수(0~1)를 만든다.
    전체 장르 취향과 같은 셈법 (신호 세기·반감기, 지난 편성이 있으면 노출 보정 D57). 그 시간대 기록 무게 합(반감기만)이
    BAND_GENRE_MIN_WEIGHT 보다 적으면 그 시간대는 만들지 않음 (→ 전체 취향 그대로)."""
    if config.BAND_GENRE_MIX <= 0:
        return {}
    by_band: dict[str, list[WeightedLog]] = defaultdict(list)
    for w in weighted:
        by_band[band_of(w.log.started_at)].append(w)
    out = {}
    for band, logs in by_band.items():
        if sum(w.recency for w in logs) < config.BAND_GENRE_MIN_WEIGHT:
            continue
        raw: dict[str, float] = defaultdict(float)
        for w in logs:
            for g in genres_of(w.log):
                raw[g] += w.weight
        out[band] = _normalize(exposure_corrected_genre(logs, past_programs) or raw)
    return out


def build_profile(
    logs: list[WatchLog],
    senior: Senior,
    today: date,
    rules: list[UserRule] | None = None,
    past_programs: list[Program] | None = None,
) -> Profile:
    """시청 기록과 첫날 관심사(seed_prefs)를 섞어 취향표를 만든다. 관심사를 바꾸면 다음 계산에 바로 반영된다."""
    weighted = weigh_logs(logs, today)
    series, cast, genre, slot = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
    slot_hour, hour_weight, channel = defaultdict(float), defaultdict(float), defaultdict(float)
    for w in weighted:
        if w.log.feedback != "next":  # '다음에'는 시리즈 점수 변화 0 (D59)
            series[w.log.series_key] += w.weight * config.END_REASON_WEIGHT.get(
                w.log.end_reason or "completed", 1.0
            )
        slot_hour[w.log.started_at.hour] += w.weight
        if w.log.how_started != "continued":  # 틀어 둔 것 말고 직접 고른 채널만
            channel[w.log.channel_id] += w.weight
        hour_weight[w.log.started_at.hour] += w.recency  # 반감기만
        for g in genres_of(w.log):
            genre[g] += w.weight
        slot[band_of(w.log.started_at)] += w.weight
        for person in w.log.cast or []:
            cast[person] += w.weight

    for key, r in rating_by_series(
        [lg for lg in logs if 0 <= (today - lg.started_at.date()).days <= config.MAX_AGE_DAYS], weighted
    ).items():
        series[key] = max(0.0, series[key] + r)  # 싫어요만 있으면 0 (음수 아님)

    corrected = exposure_corrected_genre(weighted, past_programs or [])
    if corrected:
        genre = corrected
    genre_by_band = band_genre_taste(weighted, past_programs or [])

    n = len(weighted)
    share = n / (n + config.COLD_START_K)
    seed = senior.seed_prefs or {}
    ones = lambda items: {k: 1.0 for k in items or []}
    neutral_slots = {name: config.NEUTRAL_TIMESLOT for name, _, _ in config.TIME_BANDS}
    on_ratio = on_ratio_by_hour(logs, today)
    cold = config.COLD_FILL and not on_ratio  # 첫 주 (D87): 하루 총 시간 = 기상~취침, 방송 칸은 기본 4시간 안
    return Profile(
        series=_blend(_normalize(series), ones(seed.get("series")), share),
        cast=_blend(_normalize(cast), ones(seed.get("cast")), share),
        genre=_blend(_normalize(genre), ones(seed.get("genres")), share),
        timeslot=_blend(_normalize(slot), neutral_slots, share),
        history_share=share,
        n_logs=n,
        daily_budget_min=waking_minutes(senior) if cold else daily_budget_min(logs, today),
        focus_budget_min=config.DEFAULT_BUDGET_MIN if cold else focus_budget_min(logs, today),
        on_ratio=on_ratio,
        cold_fill=cold,
        genre_by_band=genre_by_band,
        channel=_normalize(channel),
        timeslot_hour={
            h: share * v + (1 - share) * config.NEUTRAL_TIMESLOT for h, v in _normalize(slot_hour).items()
        },
        hour_weight=dict(hour_weight),
        paused=paused_series(logs, today, rules),
        usual_channel=usual_channel_by_hour(logs, today),
        seen_channels={
            lg.channel_id
            for lg in logs
            if lg.how_started == "chosen"
            and not lg.cancelled
            and lg.watched_min >= config.MIN_WATCH_MIN
            and 0 <= (today - lg.started_at.date()).days <= config.MAX_AGE_DAYS
        },
        continued_share=continued_share_by_hour(logs, today),
        left_on_series=_left_on_only(weighted, seed),
        genre_watch_share=genre_watch_share(logs, today),
        genre_seen_share=(seen := genre_seen_share(logs, today)),
        trial_genres=find_trial_genres(senior.pref_source, seed, seen, today),
        timeslot_seen={band for band, w in slot.items() if w > 0},
        pick_rate=pick_rate_by_hour(logs, today),
        choice=learn_choice(logs, today, past_programs) if config.CHOICE_MODEL and past_programs else None,
    )
