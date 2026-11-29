"""채널 찾기(이름·번호·id 아무거나) + 표준 장르로 바꾸기 + 시리즈 키 만들기.

시리즈 키·장르 규칙은 실제 편성표 스냅샷(epg_snapshot)과 같은 것을 쓴다 → 넣은 편성표와 시청 기록의 이름이 맞아야
취향 점수가 맞는다.
"""

import json
from functools import cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models.db import Channel
from ...models.sample import SAMPLE_DIR
from ..epg_snapshot.build import clean, series_of
from ..epg_snapshot.classify import CHANNELS, classify
from .table import norm_name

UNKNOWN_GENRE = "기타"  # 장르를 끝내 모를 때 (A 파이프라인 normalize.py 와 같은 이름)


class ChannelIndex:
    def __init__(self, session: Session):
        self.by_key: dict[str, set[str]] = {}
        self.by_number: dict[int, set[str]] = {}
        for c in session.scalars(select(Channel)):
            self.add(c.id, c.name, c.number)

    def add(self, cid: str, name: str, number: int | None) -> None:
        for k in (norm_name(cid), norm_name(name)):
            self.by_key.setdefault(k, set()).add(cid)
        if number is not None:
            self.by_number.setdefault(number, set()).add(cid)

    def find(self, channel: object | None, number: object | None = None) -> tuple[str | None, str | None]:
        """(채널 id, 못 찾은 이유). 이름/id 먼저, 그다음 번호. 여러 개와 겹치면 못 찾음으로 본다."""
        for value in (channel, number):
            if value is None:
                continue
            s = str(value).strip()
            hits = self.by_key.get(norm_name(s), set())
            if not hits and s.isdigit():
                hits = self.by_number.get(int(s), set())
            if len(hits) == 1:
                return next(iter(hits)), None
            if len(hits) > 1:
                return None, f"채널이 여러 개와 겹침 ({s})"
        if channel is None and number is None:
            return None, "채널 칸이 비어 있음"
        return None, "모르는 채널"


@cache
def _genre_map() -> dict[str, dict]:
    return json.loads((SAMPLE_DIR / "genre_map.json").read_text(encoding="utf-8"))["genres"]


def _from_name(raw: str) -> str | None:
    s = raw.strip().lower()
    for std, rule in _genre_map().items():
        if s == std.lower() or s in (x.lower() for x in rule["synonyms"]):
            return std
    return None


def standard_genres(raw: object | None, title: str, channel_id: str | None) -> tuple[list[str], bool]:
    """(표준 장르 목록 — 첫 번째가 대표, 추정했는가). 순서: 장르 칸 → 스냅샷 채널 규칙 → 제목 키워드 → '기타'."""
    out: list[str] = []
    if raw:
        values = raw if isinstance(raw, list) else [str(raw)]
        for v in values:
            whole = _from_name(str(v))
            parts = (
                [whole]
                if whole
                else [_from_name(p) for p in str(v).replace("|", "/").replace(",", "/").split("/")]
            )
            out += [p for p in parts if p and p not in out]
        if out:
            return out, False
    if channel_id in CHANNELS:
        genre, tags, _ = classify(channel_id, title)
        return [genre, *[t for t in tags if t != genre]], True
    low = title.lower()
    for std, rule in _genre_map().items():
        if any(k.lower() in low for k in rule["title_keywords"]):
            return [std], True
    return [UNKNOWN_GENRE], True


def series_key_of(title: str) -> str:
    return series_of(clean(title)) or title.strip()


def clean_title(title: str) -> str:
    return clean(title) or title.strip()
