"""방송에 붙이는 주제 표시 (D97) — 감성 ZONE(먹지·떠나·추억)과 '더 깊게 / 새롭게'가 쓰는 세부 주제.

편성표에는 '추억'·'맛집' 같은 표시가 없다. 제목 낱말로 맞추면 엉뚱한 방송이 걸려서(금융시장·개그콘서트),
프로그램 이름 목록(zone_tags.json)에 손으로 붙인다. 목록에 없는 프로그램은 표시가 없다 (지어내지 않음).

- 읽을 때만 붙인다: programs 표를 안 고친다 → 하루표 취향 점수·장르 비율은 그대로다. ZONE 편성만 본다.
- 편성표가 이미 준 장르·세부 태그(여행·자연·동물 …) 가운데 세부 주제 이름과 같은 것도 같이 돌려준다.
- 표시 이름은 config.ZONE_FACETS 의 키.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import config
from .genres import genres_of

FILE = Path(__file__).parent / "zone_tags.json"


def _norm(text: str) -> str:
    return "".join((text or "").split()).lower()


@lru_cache(maxsize=1)
def _table() -> tuple[tuple[str, tuple[str, ...]], ...]:
    rows = json.loads(FILE.read_text(encoding="utf-8"))["programs"]
    # 긴 이름 먼저: '부부클리닉 사랑과 전쟁' 이 '사랑과 전쟁' 보다 먼저 맞게
    table = [(_norm(r["title"]), tuple(r["tags"])) for r in rows]
    return tuple(sorted(table, key=lambda r: (-len(r[0]), r[0])))


@lru_cache(maxsize=20000)
def by_title(title: str) -> tuple[str, ...]:
    """제목이 목록의 프로그램 이름으로 시작하면 그 표시. 없으면 빈 것."""
    t = _norm(title)
    return next((tags for key, tags in _table() if t.startswith(key)), ())


def tags_of(item: Any) -> tuple[str, ...]:
    """방송·LG 콘텐츠 한 편의 세부 주제 (순서 고정, 겹침 없음)."""
    known = [g for g in genres_of(item) if g in config.ZONE_FACETS]
    return tuple(dict.fromkeys([*by_title(getattr(item, "title", "") or ""), *known]))


def unknown_tags() -> list[str]:
    """목록에 적힌 표시 가운데 config.ZONE_FACETS 에 없는 것 (오타 검사용)."""
    return sorted({t for _, tags in _table() for t in tags if t not in config.ZONE_FACETS})
