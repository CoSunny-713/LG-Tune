"""ZONE 이 어제 본 것을 바로 따라가게 (D104, 12/8 사용자 "늦어도 하루 뒤엔 따라와야").

하루표 엔진의 취향은 시청 기록 반감기 14일이라 취향이 바뀌면 ZONE 이 약 1주 늦게 따라왔다 (D100 실측).
엔진 값은 그대로 두고 ZONE 편성 순위에만 '최근 며칠 그 ZONE 안에서 본 것' 가산점을 더한다.

- 기간: 그날 전 ZONE_RECENT_DAYS 일, 어제가 가장 크고 하루마다 줄어듦 (ZONE_RECENT_DECAY)
- 그 ZONE 주제에 드는 기록만 봄 → '그 ZONE 안에서' 무엇을 봤나 (음악 ZONE 이면 트로트 vs 클래식)
- 한 편 무게 = 머문 시간 (5분 미만·취소는 뺌, 30분에서 멈춤 — D89 와 같은 기준)
- '새로 보기 시작한 것'만 민다: 최근 비율 − 그 전 평소 비율(ZONE_RECENT_BASE_DAYS 일, 최근 기간 뺌).
  늘 보던 것은 엔진 점수가 이미 반영하므로 0 → 취향이 그대로인 분은 ZONE 이 흔들리지 않음 (12/8 실측으로 정함:
  평소 비율을 안 빼면 클래식 애호가가 어쩌다 본 트로트에도 음악 ZONE 이 95→79% 로 흔들림)
- 방송 가산점 = ZONE_RECENT_BOOST × (그 방송 장르·세부 주제 중 늘어난 비율이 가장 큰 것)
- 그 ZONE 최근 기록이 ZONE_RECENT_MIN_MIN 분 안 되면 0, ZONE_RECENT_FULL_MIN 분(30분짜리 세 편)이 돼야 다 반영
  (12/8 실측: 클래식 애호가가 어쩌다 본 트로트 한 편에 음악 ZONE 클래식이 95→19% 로 뒤집힘 → 기록 양만큼만)
"""

from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.db import WatchLog
from . import config, zone_tags
from .genres import genres_of


def load(session: Session, senior_id: str, day: date) -> list[WatchLog]:
    start = datetime.combine(day, datetime.min.time())
    return list(
        session.scalars(
            select(WatchLog)
            .where(
                WatchLog.senior_id == senior_id,
                WatchLog.started_at < start,
                WatchLog.started_at >= start - timedelta(days=config.ZONE_RECENT_BASE_DAYS),
            )
            .order_by(WatchLog.started_at, WatchLog.id)
        )
    )


def _title(lg: WatchLog) -> str:
    key = lg.series_key or ""
    return key.split(":", 1)[1] if key.startswith("title:") else key


def _keys(item, title: str | None = None) -> set[str]:
    """장르 + 세부 주제 (기록은 제목 칸이 없어 series_key 의 제목으로 표시를 찾음)."""
    tags = zone_tags.by_title(title) if title is not None else zone_tags.tags_of(item)
    return set(genres_of(item)) | set(tags)


def _shares(
    logs: list[WatchLog], topic, day: date, first: int, last: int, decay: float
) -> tuple[dict[str, float], float]:
    """그날 전 first~last 일 기록의 {장르·세부 주제: 그 ZONE 안 시청 중 비율}, 무게 합."""
    wanted = set(topic.genres) | set(topic.tags)
    got: dict[str, float] = defaultdict(float)
    total = 0.0
    for lg in logs:
        if lg.cancelled or lg.watched_min < config.MIN_WATCH_MIN:
            continue
        age = (day - lg.started_at.date()).days  # 어제 = 1
        if not first <= age <= last:
            continue
        keys = _keys(lg, _title(lg)) & wanted
        if not keys and not (topic.series and lg.series_key in topic.series):
            continue
        w = min(lg.watched_min, config.ZONE_RECENT_CAP_MIN) * decay ** (age - first)
        total += w
        for k in keys:
            got[k] += w
    return ({k: v / total for k, v in got.items()} if total else {}), total


def log_keys(lg: WatchLog) -> set[str]:
    """시청 기록 한 줄의 장르 + 세부 주제."""
    return _keys(lg, _title(lg))


def shares(logs: list[WatchLog], topic, day: date) -> dict[str, float]:
    """{장르·세부 주제: 최근 그 ZONE 안 비율 − 평소 비율 (늘어난 만큼, 0 이상)}. 최근 ZONE 기록이 너무 적으면 빈 것."""
    recent, total = _shares(logs, topic, day, 1, config.ZONE_RECENT_DAYS, config.ZONE_RECENT_DECAY)
    if total < config.ZONE_RECENT_MIN_MIN:
        return {}
    base, _ = _shares(logs, topic, day, config.ZONE_RECENT_DAYS + 1, config.ZONE_RECENT_BASE_DAYS, 1.0)
    sure = min(
        1.0, total / config.ZONE_RECENT_FULL_MIN
    )  # 한 편뿐이면 1/3 만 — 어쩌다 본 한 편에 ZONE 이 뒤집히지 않게
    out = {k: (v - base.get(k, 0.0)) * sure for k, v in recent.items()}
    return {k: v for k, v in out.items() if v > 0}


def boost(share: dict[str, float], item) -> float:
    if not share:
        return 0.0
    return config.ZONE_RECENT_BOOST * max((share.get(k, 0.0) for k in _keys(item)), default=0.0)
