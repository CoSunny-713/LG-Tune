"""3단계: 집단 사전값 — 그 사람 정보가 없을 때 '많은 분이 볼 만한 것'.

사전값 = 시간대별 시니어 장르 선호(가정) · 채널 등급(지상파·종편 본방 우선) · 인기 대리 지표(오늘 여러 채널·여러 번 나오는 시리즈)
각각 0~1, config.PRIOR_WEIGHTS 로 섞는다. 개인 점수와의 섞는 비율은 personal_share() (기록이 쌓일수록 개인 쪽).
"""

import math
from collections import defaultdict
from dataclasses import dataclass

from ..engine_legacy.genres import genres_of
from ..engine_legacy.preference import band_of
from ..models.db import Program
from . import config
from .content import hangul_ratio
from .extra import Extra


@dataclass(frozen=True)
class Prior:
    value: float  # 0~1
    genre: float
    channel: float
    popular: float
    band: str
    top_genre: str


def channel_tier(p: Program, first_run_known: bool) -> float:
    tier = config.CHANNEL_TIER.get(p.channel_id, config.CHANNEL_TIER_OTHER)
    if not first_run_known or p.is_new or p.is_live:
        return tier
    return tier * config.RERUN_FACTOR


def popularity(programs: list[Program]) -> dict[str, float]:
    """시리즈 → 0~1. 오늘 그 시리즈를 방송하는 채널 수·방송 횟수의 순위 백분위 (편성이 많을수록 찾는 사람이 많다고 보는
    대리 지표, 가정). 최댓값 대신 순위로 재서 한 시리즈의 몰아 편성이 나머지를 눌러 버리지 않게 함 (3h)."""
    channels: dict[str, set[str]] = defaultdict(set)
    airings: dict[str, int] = defaultdict(int)
    for p in programs:
        channels[p.series_key].add(p.channel_id)
        airings[p.series_key] += 1
    raw = {k: math.log1p(len(channels[k])) + 0.5 * math.log1p(airings[k]) for k in channels}
    ordered = sorted(raw.values())
    n = len(ordered)
    if n <= 1:
        return dict.fromkeys(raw, 0.0)
    import bisect

    return {k: bisect.bisect_left(ordered, v) / (n - 1) for k, v in raw.items()}


def priors(programs: list[Program], extra: Extra | None = None) -> dict[str, Prior]:
    if not config.PRIOR_3H:
        return _priors_3g(programs)
    pop = popularity_3i(programs) if config.POPULARITY_3I else popularity(programs)
    first_run_known = any(p.is_new for p in programs) or bool(
        extra and any(e.is_rerun is not None for e in extra.programs.values())
    )
    w = config.PRIOR_WEIGHTS_3H
    out = {}
    for p in programs:
        band = band_of(p.start)
        table = config.SENIOR_GENRE_BY_BAND.get(band, {})
        top_genre = max(genres_of(p), key=lambda g: (table.get(g, config.SENIOR_GENRE_OTHER), g))
        g = table.get(top_genre, config.SENIOR_GENRE_OTHER)
        c = channel_tier(p, False)  # 본방·재방 구분은 first_run 신호로 따로 (채널 값에는 안 섞음)
        q = pop.get(p.series_key, 0.0)
        rerun = extra.program(p.id).is_rerun if extra else None
        if rerun is None and first_run_known:
            rerun = not bool(p.is_new or p.is_live)
        first_run = config.FIRST_RUN_UNKNOWN if rerun is None else (0.0 if rerun else 1.0)
        ratio = hangul_ratio(p.title)
        korean = 1.0 if (ratio is None or ratio >= config.FOREIGN_HANGUL_RATIO_MAX) else 0.0
        value = (
            w["genre"] * g
            + w["channel"] * c
            + w["popular"] * q
            + w["first_run"] * first_run
            + w["korean"] * korean
        )
        out[p.id] = Prior(value, g, c, q, band, top_genre)
    return out


def personal_share(n_logs: int, seed: dict) -> float:
    """개인 점수 비중 = 정보량 / (정보량 + K). 설정 항목 하나는 기록 SEED_ITEM_EQUIV 건으로 침 (가정)."""
    seed_items = sum(len(seed.get(k) or []) for k in ("series", "cast", "genres"))
    info = n_logs + config.SEED_ITEM_EQUIV * seed_items
    return info / (info + config.PERSONAL_K) if info > 0 else 0.0


def _popularity_3g(programs: list[Program]) -> dict[str, float]:
    """3g 인기 지표: 채널 수·방송 횟수를 최댓값으로 나눔 (PRIOR_3H=False 일 때)."""
    channels: dict[str, set[str]] = defaultdict(set)
    airings: dict[str, int] = defaultdict(int)
    for p in programs:
        channels[p.series_key].add(p.channel_id)
        airings[p.series_key] += 1
    raw = {k: math.log1p(len(channels[k])) + 0.5 * math.log1p(airings[k]) for k in channels}
    top = max(raw.values(), default=0.0)
    return {k: v / top for k, v in raw.items()} if top > 0 else {}


def _priors_3g(programs: list[Program]) -> dict[str, Prior]:
    """3g 사전값 (PRIOR_3H=False 일 때): 장르·채널 등급(재방송 감점)·인기."""
    pop = popularity_3i(programs) if config.POPULARITY_3I else _popularity_3g(programs)
    first_run_known = any(p.is_new for p in programs)
    w = config.PRIOR_WEIGHTS
    out = {}
    for p in programs:
        band = band_of(p.start)
        table = config.SENIOR_GENRE_BY_BAND.get(band, {})
        top_genre = max(genres_of(p), key=lambda g: (table.get(g, config.SENIOR_GENRE_OTHER), g))
        g = table.get(top_genre, config.SENIOR_GENRE_OTHER)
        c = channel_tier(p, first_run_known)
        q = pop.get(p.series_key, 0.0)
        out[p.id] = Prior(w["genre"] * g + w["channel"] * c + w["popular"] * q, g, c, q, band, top_genre)
    return out


def popularity_3i(programs: list[Program]) -> dict[str, float]:
    """3i-3: 시리즈 → 0~1. 서로 다른 채널 수의 순위 백분위 (한 채널에서만 하는 시리즈는 0).
    한 채널에서 하루 FILLER_AIRINGS 번 이상 반복되는 시리즈는 '채움 편성'이라 보고 FILLER_POP_FACTOR 를 곱한다."""
    import bisect

    per_channel: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for p in programs:
        per_channel[p.series_key][p.channel_id] += 1
    raw = {k: math.log1p(len(ch)) for k, ch in per_channel.items()}
    ordered = sorted(raw.values())
    n = len(ordered)
    if n <= 1:
        return dict.fromkeys(raw, 0.0)
    out = {}
    for k, v in raw.items():
        pop = bisect.bisect_left(ordered, v) / (n - 1)
        if any(c >= config.FILLER_AIRINGS for c in per_channel[k].values()):
            pop *= config.FILLER_POP_FACTOR
        out[k] = pop
    return out
