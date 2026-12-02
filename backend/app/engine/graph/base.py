"""그래프 개인화 점수 자리 (갈아 끼우는 인터페이스).

엔진은 이 모양만 안다: 어르신 1명의 시청 기록(무게 붙은 것)·관심사·지난 편성 → `GraphScorer` → 방송 하나당 0~1.
- 지금 들어가는 것: ppr.py (학습 없는 그래프, 개인화 PageRank)
- 나중에 같은 자리에: LG 실제 시청 기록 여러 집으로 미리 학습한 모델(LightGCN 등 GNN). 학습은 밖에서 하고,
  여기서는 학습된 값(항목 임베딩 등)을 읽어 이 어르신 기록으로 점수만 냄 → 엔진·배치·규칙 코드는 그대로
- 설정: config.GRAPH_MODE ("off" 면 아예 안 만듦 = 지금 엔진과 같음), config.GRAPH_BLEND (섞는 비율)
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

# 그래프 마디 종류. 출연자가 비어 있으면(실제 편성표) 그 마디만 안 생김 — 손해 없음
SERIES, GENRE, CHANNEL, HOUR, CAST, SLOT = "series", "genre", "channel", "hour", "cast", "slot"


@dataclass(frozen=True)
class Item:
    """점수 낼 방송(또는 LG 콘텐츠)의 그래프용 모양. series·channel 이 없으면 그 선은 안 씀."""

    series: str | None
    genres: tuple[str, ...]
    channel: str | None
    start: datetime | None
    cast: tuple[str, ...] = ()

    def features(self) -> list[tuple[str, str]]:
        out = [(GENRE, g) for g in self.genres] + [(CAST, c) for c in self.cast]
        if self.channel:
            out.append((CHANNEL, self.channel))
        if self.start is not None:
            out.append((HOUR, str(self.start.hour)))
            if self.channel:  # 채널×시각 (평소 그 시각에 켜는 채널) — 평소 채널 습관을 그래프 선으로
                out.append((SLOT, f"{self.channel}@{self.start.hour}"))
        return out


class GraphScorer(Protocol):
    """만들어진 뒤엔 읽기만 함 (하루표 한 번 짜는 동안 같은 값)."""

    name: str

    def score(self, item: Item) -> float:
        """0~1. 이 어르신과 그래프로 얼마나 가까운가."""
        ...

    def why(self, item: Item) -> str | None:
        """가장 크게 이어 준 길 한 줄 (관리자 확인용). 없으면 None."""
        ...
