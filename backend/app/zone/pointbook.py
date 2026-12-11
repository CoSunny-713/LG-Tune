"""My Point 가 '제목에 나온 곳·음식'으로 답하는 사전 (12/11 사용자: 여행 ZONE My Point 는 곳 이름·설명·사진이 나와야).

방송 속 장면을 AI 가 알아보는 게 아니다. 근거는 둘뿐:
1. 제목이 말한 것 — 유튜브 영상·방송 제목에 곳·음식 낱말이 있으면 그걸로 답함 (sample 아님, 출처 '제목에 나온 곳')
2. 시연 샘플 — 제목에 낱말이 없는 몇몇 방송(programs)에는 표시 붙은 샘플을 붙임 (그 회차 내용 아님, sample=true)

곳 설명(lead·note)은 그 곳의 널리 알려진 사실이고 방송 내용이 아니다. 사진은 photos/ 의 실제 사진 (출처 credits.json).
"""

import json
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape
from pathlib import Path

HERE = Path(__file__).parent
PHOTOS = HERE / "photos"
THEMES = (
    "travel",
    "food",
    "culture",
)  # 이 주제 칸에서만 (드라마 '공주'·영화 '로마의 휴일' 같은 제목을 곳으로 읽지 않게)
SRC_TITLE = "제목에 나온 곳"
SRC_DISH = "제목에 나온 음식"
SRC_SAMPLE = "시연 샘플 (방송 내용 아님)"


@dataclass
class Point:
    places: list[dict] = field(default_factory=list)  # FeaturePlace 모양
    dishes: list[dict] = field(default_factory=list)  # FeatureDish 모양
    sample: bool = False  # True = 제목에 근거 없음 → 시연 샘플


@lru_cache(maxsize=1)
def _book() -> dict:
    book = json.loads((HERE / "pointbook.json").read_text(encoding="utf-8"))
    recipes = json.loads((HERE / "recipes.json").read_text(encoding="utf-8"))["recipes"]
    book["dishes"] = [{"name": k, "keys": v.get("keys") or [k]} for k, v in recipes.items()]
    return book


@lru_cache(maxsize=1)
def credits() -> dict:
    """사진 출처 장부: {파일 이름: {shows, author, license, title, page, url}}. url = 위키미디어 공용의 그 사진 주소."""
    f = PHOTOS / "credits.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def photo_url(name: str) -> str:
    """사진 파일 이름 → 화면이 부를 주소. 장부에도 폴더에도 없으면 빈 글자 (화면은 방송 그림 그대로)."""
    return f"/api/zones/photos/{name}" if name and (name in credits() or (PHOTOS / name).is_file()) else ""


def photo_credit(name: str) -> str:
    c = credits().get(name)
    if not c:
        return ""
    return " · ".join(
        x
        for x in (f"사진: {c.get('shows', '')}".rstrip(": "), c["author"], c["license"], "위키미디어 공용")
        if x
    )


def _place(p: dict, src: str) -> dict:
    photo = p.get("photo", "")
    return {
        "name": p["name"],
        "region": p.get("region", ""),
        "kind": p.get("kind", ""),
        "note": p.get("note", ""),
        "lead": p.get("lead", ""),
        "sights": list(p.get("sights", [])),
        "lat": p.get("lat"),
        "lng": p.get("lng"),
        "sources": [{"url": "", "title": src}],
        "image": photo_url(photo),
        "image_credit": photo_credit(photo) if photo_url(photo) else "",
    }


def gallery_html() -> str:
    """곳 이름 · 사진 · 출처를 한 쪽에 (사진이 그 곳이 맞는지 사람이 확인하는 쪽). 사진 없는 곳은 맨 아래 이름만."""
    cards, bare = [], []
    for p in _book()["places"]:
        c = credits().get(p.get("photo", ""))
        if not c:
            bare.append(p["name"])
            continue
        cards.append(
            f'<figure><img loading="lazy" src="/api/zones/photos/{escape(p["photo"])}" alt="">'
            f"<figcaption><b>{escape(p['name'])}</b> — 사진에 보이는 것: {escape(c.get('shows', ''))}<br>"
            f'{escape(c["author"])} · {escape(c["license"])} · <a href="{escape(c["page"])}">위키미디어 공용</a>'
            f"</figcaption></figure>"
        )
    return (
        '<!doctype html><meta charset="utf-8"><title>My Point 곳 사진 확인</title>'
        "<style>body{font:16px sans-serif;margin:24px;background:#111;color:#eee}a{color:#9cf}"
        ".g{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:16px}"
        "figure{margin:0}img{width:100%;aspect-ratio:16/9;object-fit:cover;background:#333}</style>"
        f"<h1>My Point 곳 사진 {len(cards)}장</h1><p>사진이 그 곳이 맞는지 확인하는 쪽이에요. 출처는 위키미디어 공용.</p>"
        f'<div class="g">{"".join(cards)}</div><p>사진 없는 곳: {escape(", ".join(bare))}</p>'
    )


def place_named(name: str) -> dict | None:
    """저장할 때: 이름이 사전에 있으면 지역·종류·좌표를 채움."""
    return next((p for p in _book()["places"] if p["name"] == name.strip()), None)


def _hits(rows: list[dict], text: str) -> list[dict]:
    """제목에 낱말이 든 줄을 제목에 나온 순서로. 같은 줄은 한 번."""
    found = []
    for r in rows:
        at = min((text.find(k) for k in r["keys"] if k in text), default=-1)
        if at >= 0:
            found.append((at, r))
    return [r for _, r in sorted(found, key=lambda x: x[0])]


def _dish(name: str, src: str) -> dict:
    return {"name": name, "recipe_url": "", "sources": [{"url": "", "title": src}]}


def find(video: str, title: str, theme: str, sample_ok: bool = False) -> Point | None:
    """지금 나오는 영상 제목(video)·방송 제목(title)에서 곳·음식을 찾음. 없으면 None.

    - 음식 ZONE 은 음식만, 여행·배움 ZONE 은 곳만 (음식 영상 제목의 '지리산 소금'을 곳으로 읽지 않게)
    - 시연 샘플(programs)은 sample_ok 일 때만 = 편성표 방송 칸이고 다른 영상이 나오는 중이 아닐 때.
      유튜브 영상은 제목이 내용을 말하므로 제목에 없는 곳·음식을 붙이면 영상과 어긋남 → 못 찾았다고 답함
    """
    if theme not in THEMES:
        return None
    book = _book()
    for text in (t for t in (video, title) if t):  # 1) 제목이 말한 것
        if theme == "food":
            dishes = [_dish(d["name"], SRC_DISH) for d in _hits(book["dishes"], text)]
            if dishes:
                return Point(dishes=dishes[:2])
        else:
            rows = [p for p in book["places"] if theme in p.get("themes", THEMES)]
            places = [_place(p, SRC_TITLE) for p in _hits(rows, text)]
            if places:
                return Point(places=places[:2])
    if not sample_ok or not title:
        return None
    names = {p["name"]: p for p in book["places"]}
    for row in _hits(book["programs"], title):  # 2) 시연 샘플 (편성표 방송 칸만)
        places = [
            _place(names[n], SRC_SAMPLE) for n in row.get("places", []) if n in names and theme != "food"
        ]
        dishes = [_dish(n, SRC_SAMPLE) for n in row.get("dishes", []) if theme == "food"]
        if places or dishes:
            return Point(places=places, dishes=dishes, sample=True)
    return None
