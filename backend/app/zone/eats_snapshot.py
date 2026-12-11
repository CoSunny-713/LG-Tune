"""국내 여행 곳 근처 실제 음식점을 TourAPI 에서 미리 받아 eats_snapshot.json 에 저장 (12/11 사용자: 미리 찾아 붙여 두자).

키가 있는 사용자 PC 에서만 돌림. 키는 backend/.env 의 ZONE_TOURAPI_KEY 에서 읽고 파일·화면에 남기지 않음.
    cd backend
    uv run python -m app.zone.eats_snapshot

대상 = pointbook.json 의 국내 곳. 그 곳 좌표가 사전에 있으면 그 좌표, 없으면 TourAPI 키워드 검색(searchKeyword2)
첫 결과의 좌표를 씀(맞은 이름·주소를 같이 적어 두니 엉뚱한 곳이면 그 줄을 지우면 됨). 그 좌표 2km(없으면 5km) 안 음식점(39) 가까운 순 5곳, 카페·빵집은 뺌.
검색은 주소가 그 곳 지역(pointbook region 끝 낱말)인 결과만 씀 → 못 고르면 '위치 못 찾음'.
"""

import json
import sys
import urllib.parse
from datetime import date

from . import eats
from .env import env
from .pointbook import _book

KEEP = 5
RADII = (eats.RADIUS_M, 5000)


def _get(op: str, params: dict[str, str], opener) -> list[dict]:
    key = env.tourapi_key.get_secret_value()
    base = env.tourapi_url.rsplit("/", 1)[0]
    q = urllib.parse.urlencode({"MobileOS": "ETC", "MobileApp": "LGZONE", "_type": "json", **params})
    raw = opener(f"{base}/{op}?serviceKey={key}&{q}", {"User-Agent": "lg-zone-preview/0.1"}, 15.0)
    try:
        return eats.tourapi_items(raw)
    except ValueError:  # 키·주소가 틀리면 XML 오류가 옴 → 앞부분만 보여 줌 (키는 응답에 안 들어 있음)
        raise RuntimeError(raw[:300].decode("utf-8", "replace")) from None


def _words(p: dict) -> list[str]:
    """검색 낱말: 이름 그대로 → '·' 앞 → 지역 말 뺀 끝 낱말 (서울 남산 → 남산)."""
    name = p["name"]
    out = [name, name.split("·")[0].strip(), name.split()[-1]]
    return list(dict.fromkeys(w for w in out if len(w) >= 2))


def _in_region(addr: str, region: str) -> bool:
    """주소가 그 곳 지역 안인가 (지역 끝 낱말이 주소에 있어야). 지역이 여러 도에 걸치면(영남·호남) 못 가림 → False."""
    last = region.replace("·", " ").split()[-1] if region.strip() else ""
    return bool(last) and "·" not in region and last in addr


def where(p: dict, opener) -> tuple[float, float, str] | None:
    """그 곳 좌표. 사전 좌표 우선, 없으면 키워드 검색 중 주소가 그 지역이고 이름이 제목에 든 것 (여행 코스(25)는 뒤로)."""
    if p.get("lat") is not None and p.get("lng") is not None:
        return float(p["lat"]), float(p["lng"]), "사전 좌표"
    for w in _words(p):
        good = []
        for it in _get("searchKeyword2", {"keyword": w, "numOfRows": "20", "pageNo": "1"}, opener):
            addr, title = (it.get("addr1") or "").strip(), it.get("title") or ""
            try:
                y, x = float(it["mapy"]), float(it["mapx"])
            except (KeyError, TypeError, ValueError):
                continue
            if _in_region(addr, p.get("region", "")):
                good.append(
                    (w not in title, str(it.get("contenttypeid")) == "25", y, x, f"검색: {title} ({addr})")
                )
        if good:
            return min(good)[2:]
    return None


def run(opener=None, out=eats.SNAPSHOT) -> dict:
    if not env.tourapi_key.get_secret_value():
        sys.exit("backend/.env 에 ZONE_TOURAPI_KEY 가 없어요.")
    if opener is None:
        from ..data.sources.http import urllib_opener as opener
    got: dict = {
        "_설명": (
            f"{date.today().isoformat()} 한국관광공사 TourAPI(국문 관광정보, 음식점 contentTypeId=39)에서 받은 실제 가게. "
            "AI 가 만든 이름 아님. python -m app.zone.eats_snapshot 으로 다시 받음. 출처 표기 = 한국관광공사"
        )
    }
    for p in _book()["places"]:
        if eats.abroad(p.get("lat"), p.get("lng"), p.get("region", "")):
            continue
        at = where(p, opener)
        if at is None:
            print(f"- {p['name']}: 위치 못 찾음")
            continue
        lat, lng, how = at
        found = []
        for radius in RADII:  # 산·바닷가처럼 2km 안에 없으면 한 번 더 넓게
            items = _get(
                "locationBasedList2",
                {
                    "mapX": f"{lng:.6f}",
                    "mapY": f"{lat:.6f}",
                    "radius": str(radius),
                    "contentTypeId": "39",
                    "arrange": "E",
                    "numOfRows": "20",
                    "pageNo": "1",
                },
                opener,
            )
            found = eats.from_tourapi(items, lat, lng)[:KEEP]
            if found:
                break
        got[p["name"]] = {
            "lat": lat,
            "lng": lng,
            "where": how,
            "eats": [vars(e) for e in found],
        }
        print(f"- {p['name']}: {len(found)}곳 ({how}) " + ", ".join(e.name for e in found[:3]))
    out.write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"저장: {out}  ({len(got) - 1}곳)")
    return got


if __name__ == "__main__":
    run()
