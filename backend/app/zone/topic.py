"""ZONE 주제에 안 맞아 뺀 영상 (topic_off.json — 12/11 사용자: "ZONE 에 맞는 방송이 제대로 편성이 안 된다").

video_pool.json 은 제목·재생목록 낱말 규칙으로 만든 목록이라 주제가 다른 영상이 섞여 있다 (음식 ZONE 에 온천·부채 만들기,
여행 ZONE 에 다리 건설·자동차 수리). 목록을 다시 만들지 않고도 빠지게, 눈으로 보고 고른 영상 ID 를 여기서 읽어
fill.youtube_pool 이 건너뛴다. 목록을 만드는 쪽 규칙(video_filter.py)에 옮겨 적으면 이 파일에서 지워도 된다.
"""

import json
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).parent / "topic_off.json"


@lru_cache(maxsize=1)
def off_ids() -> dict[str, dict[str, str]]:
    """테마 → {영상 ID: 뺀 까닭}."""
    if not FILE.exists():
        return {}
    doc = json.loads(FILE.read_text(encoding="utf-8"))["off"]
    return {theme: {vid: row["why"] for vid, row in rows.items()} for theme, rows in doc.items()}


def is_off(theme: str, video_id: str) -> bool:
    return video_id in off_ids().get(theme, {})
