"""나들이 계획에 붙이는 '근처 밥집' (12/11 사용자: 여행 계획에 실제 음식점 자료를 붙이자. 국내 TourAPI, 해외는 구글).

AI 는 가게를 만들지 않는다. 여기서 받은 실제 가게 이름·주소만 계획에 붙이고, 못 받으면 빈 목록.
- ZONE_EATS=fake (기본·test): 붙이지 않음
- ZONE_EATS=real:
  · 국내 좌표 → 한국관광공사 TourAPI 위치기반 관광정보(음식점 contentTypeId=39), 키 ZONE_TOURAPI_KEY (공공데이터포털 서비스키)
  · 해외 좌표 → Google Places API (New) Nearby Search (restaurant), 키 ZONE_GOOGLE_PLACES_KEY
  주소 = ZONE_TOURAPI_URL (기본 KorService2/locationBasedList2). 공공데이터포털에서 신청한 서비스 주소가 다르면 .env 에서 바꿈
"""

import json
import math
import urllib.parse
from dataclasses import dataclass
from typing import Protocol

from .env import env

RADIUS_M = 2000  # 그 곳에서 이만큼 안 (어르신 걸음 · 차로 몇 분)
PER_STOP = 2
GOOGLE_URL = "https://places.googleapis.com/v1/places:searchNearby"


@dataclass
class Eat:
    name: str
    address: str = ""
    dist_m: int | None = None
    source: str = ""  # "TourAPI" · "Google"
    map_url: str = ""


class Opener(Protocol):
    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> bytes: ...


class PostOpener(Protocol):
    def __call__(self, url: str, headers: dict[str, str], timeout: float, body: bytes) -> bytes: ...


def in_korea(lat: float, lng: float) -> bool:
    return 33.0 <= lat <= 38.7 and 124.5 <= lng <= 131.0


def _m(lat1: float, lng1: float, lat2: float, lng2: float) -> int:
    p, q = math.radians(lat1), math.radians(lat2)
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return int(6371000 * 2 * math.asin(math.sqrt(h)))


def _kakao(name: str, lat: float, lng: float) -> str:
    return f"https://map.kakao.com/link/to/{urllib.parse.quote(name.replace(',', ' '))},{lat:.5f},{lng:.5f}"


def tourapi_items(raw: bytes) -> list[dict]:
    """TourAPI JSON → item 목록 (한 건이면 dict 로 오는 경우도 있음)."""
    d = json.loads(raw)
    body = ((d.get("response") or {}).get("body")) or {}
    items = (body.get("items") or {}) if isinstance(body.get("items"), dict) else {}
    it = items.get("item") or []
    return [it] if isinstance(it, dict) else list(it)


def from_tourapi(items: list[dict], lat: float, lng: float) -> list[Eat]:
    out = []
    for x in items:
        name = (x.get("title") or "").strip()
        if not name:
            continue
        try:
            y, xx = float(x.get("mapy")), float(x.get("mapx"))
        except (TypeError, ValueError):
            y = xx = None
        dist = x.get("dist")
        d = int(float(dist)) if dist not in (None, "") else (_m(lat, lng, y, xx) if y is not None else None)
        out.append(
            Eat(
                name,
                (x.get("addr1") or "").strip(),
                d,
                "TourAPI",
                _kakao(name, y, xx) if y is not None else "",
            )
        )
    return sorted(out, key=lambda e: (e.dist_m is None, e.dist_m or 0))


def from_google(places: list[dict], lat: float, lng: float) -> list[Eat]:
    out = []
    for p in places:
        name = ((p.get("displayName") or {}).get("text") or "").strip()
        if not name:
            continue
        loc = p.get("location") or {}
        y, x = loc.get("latitude"), loc.get("longitude")
        d = _m(lat, lng, y, x) if y is not None and x is not None else None
        out.append(
            Eat(name, (p.get("formattedAddress") or "").strip(), d, "Google", p.get("googleMapsUri") or "")
        )
    return sorted(out, key=lambda e: (e.dist_m is None, e.dist_m or 0))


def near(
    lat: float | None,
    lng: float | None,
    opener: Opener | None = None,
    post: PostOpener | None = None,
) -> list[Eat]:
    """그 좌표 근처 실제 음식점 (가까운 순 PER_STOP 곳). 꺼져 있거나 키가 없거나 실패하면 빈 목록."""
    if lat is None or lng is None or not env.real("eats"):
        return []
    try:
        if in_korea(lat, lng):
            key = env.tourapi_key.get_secret_value()
            if not key:
                return []
            q = urllib.parse.urlencode(
                {
                    "MobileOS": "ETC",
                    "MobileApp": "LGZONE",
                    "_type": "json",
                    "mapX": f"{lng:.6f}",
                    "mapY": f"{lat:.6f}",
                    "radius": str(RADIUS_M),
                    "contentTypeId": "39",
                    "arrange": "E",
                    "numOfRows": "10",
                    "pageNo": "1",
                }
            )
            # 공공데이터포털 서비스키는 이미 인코딩된 값으로 받는 경우가 많아 그대로 붙임
            url = f"{env.tourapi_url}?serviceKey={key}&{q}"
            if opener is None:
                from ..data.sources.http import urllib_opener as opener
            return from_tourapi(
                tourapi_items(opener(url, {"User-Agent": "lg-zone-preview/0.1"}, 10.0)), lat, lng
            )[:PER_STOP]
        key = env.google_places_key.get_secret_value()
        if not key:
            return []
        body = json.dumps(
            {
                "includedTypes": ["restaurant"],
                "maxResultCount": 5,
                "rankPreference": "DISTANCE",
                "languageCode": "ko",
                "locationRestriction": {
                    "circle": {"center": {"latitude": lat, "longitude": lng}, "radius": RADIUS_M}
                },
            }
        ).encode()
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": key,
            "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location,places.googleMapsUri",
        }
        if post is None:
            from ..data.sources.http import urllib_post_opener as post
        places = json.loads(post(GOOGLE_URL, headers, 10.0, body)).get("places") or []
        return from_google(places, lat, lng)[:PER_STOP]
    except (OSError, ValueError, KeyError, TypeError):  # 키 값은 남기지 않음
        return []
