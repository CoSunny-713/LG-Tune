"""ZONE 이 어제 본 것을 바로 따라가게 (jinhyeok D104 를 옮김, 12/8 사용자 "늦어도 하루 뒤엔 따라와야").

팀 엔진 취향은 기록이 오래 쌓여야 바뀐다. 엔진은 그대로 두고 ZONE 순위에만
'최근 며칠 그 ZONE 안에서 새로 보기 시작한 것' 가산점을 더한다.
- 최근 비율(어제가 가장 큼) − 평소 비율 → 늘 보던 것은 0 (취향이 그대로면 ZONE 이 안 흔들림)
- 최근 기록이 RECENT_MIN_MIN 분 안 되면 0, RECENT_FULL_MIN 분이 돼야 다 반영
"""

from collections import defaultdict
from datetime import date

from . import config
from .reader import Log
from .themes import Theme, in_theme, keys_of


def _shares(logs: list[Log], theme: Theme, day: date, first: int, last: int, decay: float):
    got: dict[str, float] = defaultdict(float)
    total = 0.0
    for lg in logs:
        if lg.cancelled or lg.watched_min < config.MIN_WATCH_MIN:
            continue
        age = (day - lg.started_at.date()).days
        if not first <= age <= last or not in_theme(theme, lg):
            continue
        w = min(lg.watched_min, config.CAP_MIN) * decay ** (age - first)
        total += w
        for k in keys_of(lg):
            got[k] += w
    return ({k: v / total for k, v in got.items()} if total else {}), total


def shares(logs: list[Log], theme: Theme, day: date) -> dict[str, float]:
    """{장르·세부 주제: 최근 비율 − 평소 비율 (0 이상)}. 최근 기록이 적으면 빈 것."""
    recent, total = _shares(logs, theme, day, 1, config.RECENT_DAYS, config.RECENT_DECAY)
    if total < config.RECENT_MIN_MIN:
        return {}
    base, _ = _shares(logs, theme, day, config.RECENT_DAYS + 1, config.RECENT_BASE_DAYS, 1.0)
    sure = min(1.0, total / config.RECENT_FULL_MIN)
    out = {k: (v - base.get(k, 0.0)) * sure for k, v in recent.items()}
    return {k: v for k, v in out.items() if v > 0}


def boost(share: dict[str, float], item) -> float:
    if not share:
        return 0.0
    return config.RECENT_BOOST * max((share.get(k, 0.0) for k in keys_of(item)), default=0.0)
