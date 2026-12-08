"""v2 취향.

- 값(시리즈·인물·장르)은 v1 취향표(설정과 기록을 섞은 0~1)를 그대로 쓴다
- (2단계) 신호마다 '앎/모름'과 근거 출처(본 기록 / 설정)를 따로 기록
  · 시리즈·장르: 설정에 있거나 기록이 있으면 앎
  · 인물: 설정에 인물이 있거나, 출연진이 적힌 기록이 있으면 앎
  · 시간대: 기록이 있어야 앎 (v1 은 기록이 없어도 0.5 를 섞었음) — 값은 기록만으로 정규화
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

from ..engine_legacy import config as v1config
from ..engine_legacy.genres import genres_of
from ..engine_legacy.preference import Profile as V1Profile
from ..engine_legacy.preference import band_of, weigh_logs
from ..engine_legacy.preference import build_profile as v1_build_profile
from ..models.db import Senior, WatchLog
from . import config
from .content import log_kind
from .graph import build_graph, graph_scores


@dataclass
class Known:
    series: bool = False
    cast: bool = False
    genre: bool = False
    timeslot: bool = False


@dataclass
class Profile:
    base: V1Profile
    n_logs: int
    unfit_ok: set[str] = field(default_factory=set)  # 실제로 5분 이상 골라 본 부적합 종류 (어린이·교육 등)
    known: Known = field(default_factory=Known)
    seen_series: set[str] = field(default_factory=set)  # 기록에 있는 것 (근거 출처 '본 기록')
    seen_cast: set[str] = field(default_factory=set)
    seen_genres: set[str] = field(default_factory=set)
    slot_history: dict[str, float] = field(default_factory=dict)  # 시간대 → 기록만으로 정규화한 0~1
    seed: dict = field(default_factory=dict)  # 첫날 설정 (개인 점수 비중 계산에 씀)
    strong_series: list[str] = field(default_factory=list)  # 강한 선호 시리즈 (많이 본 순, 그다음 설정 순)
    habit_minutes: list[int] = field(default_factory=list)  # 전체 기록의 시작 시각(하루 중 분, 15분 단위)
    graph_cast: dict[str, float] = field(default_factory=dict)  # 5: 그래프로 새로 잡힌 사람 → 0~GRAPH_WEIGHT
    dislike_series: dict[str, float] = field(default_factory=dict)  # 명시 싫어함 0~1
    dislike_cast: dict[str, float] = field(default_factory=dict)
    series_per_day: dict[str, float] = field(default_factory=dict)  # 시리즈 → 본 날 하루 평균 시청 횟수
    daily_watch_min: float = 0.0  # 평소 하루 시청 시간(분) — 본 날 평균. 기록이 없으면 config 기본값
    series_minutes: dict[str, list[int]] = field(
        default_factory=dict
    )  # 시리즈 → 평소 본 시작 시각(하루 중 분, 15분 단위)

    @property
    def seed_items(self) -> int:
        """설정에서 말한 시리즈·인물·장르 항목 수."""
        return sum(len(self.seed.get(k) or []) for k in ("series", "cast", "genres"))

    def cast_scores(self) -> dict[str, float]:
        """좋아하는 사람 점수 (직접 본·말한 사람 + 5단계 그래프로 새로 잡힌 사람)."""
        return {**self.graph_cast, **self.base.cast}

    def timeslot_value(self, dt: datetime) -> float:
        return self.slot_history.get(band_of(dt), 0.0)


def build_profile(
    logs: list[WatchLog],
    senior: Senior,
    today: date,
    channels: dict[str, Any] | None = None,
    links: list[tuple[str, str, str]] | None = None,
) -> Profile:
    base = v1_build_profile(logs, senior, today)
    weighted = weigh_logs(logs, today)
    if config.SATURATE_TASTE:
        base = _saturated(base, weighted, senior.seed_prefs or {})
    kept = [w.log for w in weighted]
    seed = senior.seed_prefs or {}
    slot: dict[str, float] = defaultdict(float)
    for w in weighted:
        slot[band_of(w.log.started_at)] += w.weight
    top = max(slot.values(), default=0.0)
    ok = {
        k
        for lg in logs
        if not lg.cancelled and lg.watched_min >= v1config.MIN_WATCH_MIN and lg.how_started == "chosen"
        for k in [log_kind(lg, (channels or {}).get(lg.channel_id))]
        if k
    }
    seen_cast = {c for lg in kept for c in (lg.cast or [])}
    dis_series: dict[str, float] = defaultdict(float)
    dis_cast: dict[str, float] = defaultdict(float)
    if config.DISLIKE:
        for lg in logs:  # 명시 신호만. 시청 시간이 짧다는 이유로는 싫어함으로 치지 않음
            w = config.DISLIKE_FEEDBACK.get(lg.feedback or "none", 0.0)
            if w and not lg.cancelled:
                dis_series[lg.series_key] += w
                for person in lg.cast or []:
                    dis_cast[person] += w
    dislike_series = {k: 1.0 - math.exp(-n / config.DISLIKE_K) for k, n in dis_series.items()}
    graph_cast = graph_scores(build_graph(links), base.cast) if (config.GRAPH and links) else {}
    dislike_cast = {k: 1.0 - math.exp(-n / config.DISLIKE_K) for k, n in dis_cast.items()}
    per_day: dict[tuple[str, date], int] = defaultdict(int)
    for lg in kept:
        if lg.how_started == "chosen":
            per_day[(lg.series_key, lg.started_at.date())] += 1
    by_series: dict[str, list[int]] = defaultdict(list)
    for (key, _day), n in per_day.items():
        by_series[key].append(n)
    series_per_day = {k: sum(v) / len(v) for k, v in by_series.items()}
    days = {lg.started_at.date() for lg in kept}
    daily = sum(lg.watched_min for lg in kept) / len(days) if days else float(config.DEFAULT_DAILY_WATCH_MIN)
    watched: dict[str, float] = defaultdict(float)
    for lg in kept:
        if lg.how_started == "chosen":
            watched[lg.series_key] += lg.watched_min
    seen_at: dict[str, set[int]] = defaultdict(set)
    for lg in kept:
        if lg.how_started == "chosen":
            seen_at[lg.series_key].add((lg.started_at.hour * 60 + lg.started_at.minute) // 15 * 15)
    strong = [
        k
        for k, m in sorted(watched.items(), key=lambda kv: (-kv[1], kv[0]))
        if m >= config.STRONG_SERIES_MIN_WATCH_MIN
    ]
    if config.STRONG_INCLUDE_SEED:
        strong += [k for k in (seed.get("series") or []) if k not in strong]
    strong = [k for k in strong if dislike_series.get(k, 0.0) < config.DISLIKE_STRONG_BLOCK]
    return Profile(
        base=base,
        n_logs=base.n_logs,
        unfit_ok=ok,
        known=Known(
            series=bool(seed.get("series")) or bool(kept),
            cast=bool(seed.get("cast")) or bool(seen_cast),
            genre=bool(seed.get("genres")) or bool(kept),
            timeslot=bool(kept),
        ),
        seen_series={lg.series_key for lg in kept},
        seen_cast=seen_cast,
        seen_genres={g for lg in kept for g in (lg.genres or [lg.genre])},
        slot_history={k: v / top for k, v in slot.items()} if top > 0 else {},
        seed=dict(seed),
        strong_series=strong,
        daily_watch_min=daily,
        series_per_day=series_per_day,
        dislike_series=dislike_series,
        graph_cast=graph_cast,
        dislike_cast=dislike_cast,
        series_minutes={k: sorted(v) for k, v in seen_at.items()},
        habit_minutes=sorted({m for v in seen_at.values() for m in v}),
    )


def _saturated(base: V1Profile, weighted: list, seed: dict) -> V1Profile:
    """3i-1: 시리즈·인물·장르 값을 1-exp(-n/k) 로 (정규화 없음). 설정 항목은 SEED_UNITS 만큼 더함."""
    n_series: dict[str, float] = defaultdict(float)
    n_cast: dict[str, float] = defaultdict(float)
    n_genre: dict[str, float] = defaultdict(float)
    for w in weighted:
        n_series[w.log.series_key] += w.weight
        for person in w.log.cast or []:
            n_cast[person] += w.weight
        for g in genres_of(w.log):
            n_genre[g] += w.weight
    for key, table in (("series", n_series), ("cast", n_cast), ("genres", n_genre)):
        for item in seed.get(key) or []:
            table[item] += config.SEED_UNITS

    def sat(table: dict[str, float], k: float) -> dict[str, float]:
        return {item: 1.0 - math.exp(-n / k) for item, n in table.items()}

    return replace(
        base,
        series=sat(n_series, config.TASTE_K["series"]),
        cast=sat(n_cast, config.TASTE_K["cast"]),
        genre=sat(n_genre, config.TASTE_K["genre"]),
    )
