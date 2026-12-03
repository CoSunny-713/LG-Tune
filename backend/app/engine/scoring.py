"""② 점수: 방송(또는 LG 콘텐츠) 하나 → 0~1 점수와 항목별 내역.

- 장르 점수 = 장르 목록 중 가장 좋아하는 것 하나
- 출연자 정보가 없으면(빈 목록) 출연자 항목을 빼고, 나머지 가중치 합(0.75)으로 나눠 0~1 로 맞춘다
  기준표 S7: 출연자 정보가 없어도 만점(1.0)에 닿을 수 있고, 출연자 선호 0 인 방송보다 손해 보지 않음
"""

from dataclasses import dataclass
from datetime import datetime

from ..models.db import LgContent, Program
from . import config
from .genres import genres_of
from .preference import Profile


@dataclass(frozen=True)
class Scored:
    score: float
    parts: dict[str, float]  # 항목별 기여 (가중치 곱한 값) → 고른 이유 만들 때 씀
    top_cast: str | None  # 가장 좋아하는 출연자
    top_genre: str | None = None  # 장르 목록 중 가장 좋아하는 장르
    timeslot_seen: bool = (
        True  # 그 시각 시간대 습관이 실제 기록에서 나왔나 (아니면 점수엔 넣되 이유로는 안 씀)
    )


def _score(
    profile: Profile,
    series_key: str | None,
    cast: list[str],
    genres: list[str],
    when: datetime,
    fresh: bool,
    family: bool,
    roles: dict | None = None,
    channel_id: str | None = None,
) -> Scored:
    liked_cast = {
        n: profile.cast.get(n, 0.0) * config.CAST_ROLE_WEIGHT.get((roles or {}).get(n), 1.0) for n in cast
    }
    top_cast = _best_liked(cast, liked_cast)  # 역할 무게 반영 (진행·주연 1.0 / 고정 0.6 / 손님 0.3)
    liked_genre = {
        g: profile.genre_at(g, when) for g in genres
    }  # 그 시각 장르 점수 (시간대별 장르 습관, D88)
    top_genre = _best_liked(genres, liked_genre)
    w = config.WEIGHTS
    parts = {
        "series": w["series"] * (profile.series.get(series_key, 0.0) if series_key else 0.0),
        "cast": w["cast"] * (liked_cast[top_cast] if top_cast else 0.0),
        "genre": w["genre"] * (liked_genre[top_genre] if top_genre else 0.0),
        "timeslot": w["timeslot"] * profile.timeslot_score(when),
        "fresh": w["fresh"] * (1.0 if fresh else 0.0),
        "family": w["family"] * (1.0 if family else 0.0),
    }
    if not cast:  # 출연자 정보 없음 → 출연자 항목 빼고 나머지로 비율 맞춤
        rescale = 1.0 / (1.0 - w["cast"])
        parts = {k: v * rescale for k, v in parts.items()}
    cw = config.CHANNEL_WEIGHT
    # 자주 보는 채널 (D96). 골라 본 채널 기록이 아직 없는 분은 이 항목을 빼고 나머지 무게 그대로 (출연자 정보 없을 때와 같은 방식)
    if cw > 0 and channel_id is not None and profile.channel:
        parts = {k: v * (1 - cw) for k, v in parts.items()}
        parts["channel"] = cw * profile.channel.get(channel_id, 0.0)
    return Scored(
        score=sum(parts.values()),
        parts=parts,
        top_cast=top_cast,
        top_genre=top_genre,
        timeslot_seen=profile.timeslot_has_history(when),
    )


def _best_liked(names: list[str], liked: dict[str, float]) -> str | None:
    """names 중 취향 점수가 가장 높은 것 (아무것도 0 보다 크지 않으면 None)."""
    best = max(names, key=lambda n: liked.get(n, 0.0), default=None)
    return best if best is not None and liked.get(best, 0.0) > 0 else None


def score_program(p: Program, profile: Profile, family_picks: list[str]) -> Scored:
    return _score(
        profile,
        series_key=p.series_key,
        cast=p.cast or [],
        genres=genres_of(p),
        when=p.start,
        channel_id=p.channel_id,
        roles=getattr(p, "cast_roles", None),
        fresh=bool(p.is_new or p.is_live),
        family=p.series_key in (family_picks or []),
    )


def score_lg(c: LgContent, profile: Profile, when: datetime) -> Scored:
    return _score(
        profile,
        series_key=None,
        cast=c.cast or [],
        genres=genres_of(c),
        when=when,
        fresh=False,
        family=False,
    )
