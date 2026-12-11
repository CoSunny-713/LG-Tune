"""편성 칸과 같은 프로그램 영상을 유튜브에서 찾기 (12/11 사용자 "맞는 영상이 없으면 찾아내", 카드 '둘 다').

먼저 손으로 넣은 목록(vmatch: demo_videos.json·video_pool.json)을 보고, 거기 없을 때만 여기서 찾는다.
- ZONE_YOUTUBE=fake (기본·test): 찾지 않음 → 화면은 방송 이름·그림만
- ZONE_YOUTUBE=api + ZONE_YOUTUBE_API_KEY: YouTube Data API v3 search.list (한 번에 할당량 100, 하루 기본 10,000 → 약 100번)
  · 방송사 공식 채널(OFFICIAL)이 올린 영상이고, 영상 제목에 프로그램 이름이 들어 있을 때만 씀 (제목과 다른 영상 금지)
  · 찾은 것·못 찾은 것 모두 CACHE 에 남겨 같은 제목은 다시 안 찾음. 하루 DAILY_CAP 번까지만
"""

import json
import re
import threading
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Protocol

from .env import env
from .themes import norm
from .vmatch import Pick

# backend/data/*.db* 는 .gitignore 에 있음 → 저장소에 안 올라감
CACHE = Path(__file__).resolve().parents[2] / "data" / "zone_yt_found.db.json"
DAILY_CAP = 90
API = "https://www.googleapis.com/youtube/v3/search"
# 방송사·기관 공식 채널 이름에 들어 있는 말 (대소문자·띄어쓰기 무시)
OFFICIAL = (
    "kbs", "mbc", "sbs", "ebs", "jtbc", "tvchosun", "tv조선", "mbn", "채널a", "channela", "ytn", "연합뉴스",
    "tvn", "kfn", "국방tv", "국악방송", "아리랑", "arirang", "골라듄다큐", "옛날티비",
)  # fmt: skip
_TAIL = re.compile(
    r"\s*(\(.*?\)|\[.*?\]|스페셜|특집|재방송|베스트|하이라이트|\d+부|시즌\s*\d+|\d+회)\s*", re.IGNORECASE
)
_LOCK = threading.Lock()


def base(title: str) -> str:
    """칸 제목 → 찾을 프로그램 이름 (스페셜·(재)·3부 같은 꼬리 뗌)."""
    t = _TAIL.sub(" ", title).strip()
    return t or title


def official(channel_title: str, own: str = "") -> bool:
    """방송사 공식 채널. own = 그 칸의 채널 이름(예: 국회방송·실버아이TV) — 그 채널 자체 이름이 든 유튜브 채널도 인정."""
    c = norm(channel_title).lower()
    o = norm(own).lower()
    return any(w in c for w in OFFICIAL) or (len(o) >= 2 and o in c)


class Opener(Protocol):
    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> bytes: ...


def _load() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"found": {}, "used": {}}


def _save(d: dict) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def table() -> dict:
    """이미 찾아 둔 것 (네트워크 없음). tv/plan 응답 하나에 한 번 읽음."""
    return _load()["found"]


def cached(title: str, found: dict | None = None) -> Pick | None:
    hit = (table() if found is None else found).get(norm(base(title)))
    return Pick(hit["id"], hit["title"], hit["channel"], 0, "search") if hit else None


def pick(items: list[dict], name: str, own: str = "") -> dict | None:
    """검색 결과에서: 공식 채널 + 영상 제목에 프로그램 이름. 없으면 None (다른 영상으로 메우지 않음)."""
    n = norm(name)
    for it in items:
        s = it.get("snippet") or {}
        vid = (it.get("id") or {}).get("videoId")
        if vid and official(s.get("channelTitle", ""), own) and n and n in norm(s.get("title", "")):
            return {"id": vid, "title": s.get("title", ""), "channel": s.get("channelTitle", "")}
    return None


def find(
    title: str, today: date | None = None, opener: Opener | None = None, own: str = ""
) -> tuple[Pick | None, str]:
    """(영상, 상태). 상태: cached · found · none · off(fake) · cap(오늘 한도) · error.
    own = 칸의 채널 이름. 예전에 못 찾은 제목도 own 을 처음 받으면 한 번 더 찾음 (12/11: 케이블 채널 영상이 안 나옴)."""
    name = base(title)
    key = norm(name)
    if not key:
        return None, "none"
    with _LOCK:
        d = _load()
        again = bool(own) and d["found"].get(key, 0) is None and key not in d.setdefault("again", [])
        if key in d["found"] and not again:
            hit = d["found"][key]
            return (Pick(hit["id"], hit["title"], hit["channel"], 0, "search") if hit else None), "cached"
        if not env.real("youtube"):
            return None, "off"
        day = (today or date.today()).isoformat()
        if d["used"].get(day, 0) >= DAILY_CAP:
            return None, "cap"
        d["used"] = {day: d["used"].get(day, 0) + 1}
        if again:
            d["again"].append(key)
        _save(d)
    key_value = env.youtube_api_key.get_secret_value()
    if not key_value:
        return None, "off"
    q = urllib.parse.urlencode(
        {
            "part": "snippet",
            "type": "video",
            "q": name,
            "maxResults": "15",
            "regionCode": "KR",
            "relevanceLanguage": "ko",
            "videoEmbeddable": "true",
            "safeSearch": "strict",
            "key": key_value,
        }
    )
    if opener is None:
        from ..data.sources.http import urllib_opener as opener
    try:
        items = json.loads(opener(f"{API}?{q}", {"User-Agent": "lg-zone-preview/0.1"}, 10.0)).get("items", [])
    except (OSError, ValueError):  # 키 값은 남기지 않음
        return None, "error"
    hit = pick(items, name, own)
    with _LOCK:
        d = _load()
        d["found"][key] = hit  # 못 찾은 것도 None 으로 남김 (같은 제목 다시 안 찾음)
        _save(d)
    return (Pick(hit["id"], hit["title"], hit["channel"], 0, "search") if hit else None), (
        "found" if hit else "none"
    )
