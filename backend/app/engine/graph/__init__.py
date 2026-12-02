"""그래프 개인화 (D77): 갈아 끼우는 점수 자리. 고르는 곳은 build_scorer 하나."""

from datetime import date

from ...models.db import Program, Senior
from .. import config
from .base import GraphScorer, Item

__all__ = ["GraphScorer", "Item", "build_scorer", "item_of_program"]


def build_scorer(
    weighted, senior: Senior, today: date, past_programs: list[Program] | None, history_share: float
) -> GraphScorer | None:
    """config.GRAPH_MODE 에 맞는 점수기. 'off' 면 None (엔진은 지금과 똑같이 돎).
    새 방식(학습 모델 등)은 여기에 이름 하나 더 다는 것으로 끝."""
    mode = config.GRAPH_MODE
    if mode == "off":
        return None
    if mode == "ppr":
        from .ppr import PprScorer

        return PprScorer.build(weighted, senior.seed_prefs or {}, past_programs or [], history_share)
    raise ValueError(f"모르는 GRAPH_MODE: {mode}")


def item_of_program(p) -> Item:
    from ..genres import genres_of

    return Item(
        series=p.series_key,
        genres=tuple(genres_of(p)),
        channel=p.channel_id,
        start=p.start,
        cast=tuple(p.cast or []),
    )
