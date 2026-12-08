"""그분 취향 무게 (시청 기록만, 팀 엔진 점수와 따로). ZONE 순서 · ZONE 안 '즐겨 본 프로그램' · 조합 ZONE 이 같이 씀.

한 편 무게 = 머문 시간(30분까지) × 직접 골라 봄 W_CHOSEN × 30분 이상 W_LONG × 같은 프로그램 FREQ_DAYS 일 이상 W_FREQ
(12/8 사용자 "장르, 최근 자주 본 방송, 요청하고 오래 머무르면서 본 방송").
12/8 시험(app/zone/eval.py): 팀 v2 점수는 즐겨 본 프로그램을 ZONE 안에서 더 높이지 않음(평균 0.17~0.25 vs 0.20~0.30)
→ ZONE 안 맞춤은 여기서 더한다. 팀 엔진은 그대로.
"""

from collections import defaultdict
from datetime import date

from . import config
from .reader import Log
from .themes import THEMES, in_theme


def usable(logs: list[Log], today: date, days: int) -> list[Log]:
    return [
        lg
        for lg in logs
        if not lg.cancelled
        and lg.watched_min >= config.MIN_WATCH_MIN
        and 0 < (today - lg.started_at.date()).days <= days
    ]


def weights(logs: list[Log]) -> list[tuple[Log, float]]:
    seen: dict[str, set] = defaultdict(set)
    for lg in logs:
        seen[lg.series_key].add(lg.started_at.date())
    out = []
    for lg in logs:
        w = min(lg.watched_min, config.CAP_MIN)
        if lg.how_started == "chosen":
            w *= config.W_CHOSEN
        if lg.watched_min >= config.CAP_MIN:
            w *= config.W_LONG
        if len(seen[lg.series_key]) >= config.FREQ_DAYS:
            w *= config.W_FREQ
        out.append((lg, w))
    return out


def _decay(lg: Log, today: date) -> float:
    return config.TASTE_DECAY ** ((today - lg.started_at.date()).days - 1)


def by_theme(logs: list[Log], today: date) -> dict[str, float]:
    """테마 키 → 최근일수록 무거운 무게 합 (어제 1, 그제 TASTE_DECAY …). '나의 ZONE' 순서."""
    out: dict[str, float] = defaultdict(float)
    for lg, w in weights(usable(logs, today, config.TASTE_DAYS)):
        for t in THEMES:
            if in_theme(t, lg):
                out[t.key] += w * _decay(lg, today)
    return dict(out)


def by_series(logs: list[Log], today: date) -> dict[str, float]:
    """series_key → 0~1 (SERIES_FULL 만큼 보면 1). ZONE 안에서 즐겨 본 프로그램을 먼저."""
    got: dict[str, float] = defaultdict(float)
    for lg, w in weights(usable(logs, today, config.TASTE_DAYS)):
        got[lg.series_key] += w * _decay(lg, today)
    return {k: min(1.0, v / config.SERIES_FULL) for k, v in got.items()}
