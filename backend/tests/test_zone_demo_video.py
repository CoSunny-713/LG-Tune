"""시연용 대체 영상 (app/zone/demo_video.py): 목록 모양 · 안 겹치게 고르기 · API."""

import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.zone import demo_video as dv
from app.zone.themes import BY_KEY

DAY = date(2026, 12, 1)
ROWS = json.loads(dv.FILE.read_text(encoding="utf-8"))["videos"]


def test_file_rows_are_wellformed_and_unique():
    ids = [r["id"] for r in ROWS]
    assert len(ids) == len(set(ids)), [i for i, n in Counter(ids).items() if n > 1]
    for r in ROWS:
        assert re.fullmatch(r"[A-Za-z0-9_-]{11}", r["id"]), r
        assert r["zone"] in BY_KEY and r["title"] and r["start"] >= 0
        assert r["checked"] is None or (re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["checked"]) and r["channel"])


def test_only_checked_videos_are_used_and_every_zone_has_some():
    used = dv.videos()
    assert {v.id for v in used} == {r["id"] for r in ROWS if r["checked"]}
    assert set(dv.by_zone()) == set(BY_KEY)  # ZONE 11개 모두 (12/10 사랑)
    v = used[0]
    assert v.embed_url == f"https://www.youtube.com/embed/{v.id}?start={v.start}&rel=0"
    assert v.id in v.watch_url


def test_assign_prefers_same_program_and_never_repeats_within_zone():
    n = len(dv.by_zone()["food"])
    slots = [("한국인의 밥상", ["food"]), ("백반기행", ["food", "travel"])] + [
        (f"요리 방송 {i}", ["food"]) for i in range(n - 2)
    ]
    picks = dv.assign(slots, DAY, ["food"])
    assert picks[0].program == "한국인의 밥상" and picks[1].program == "백반기행"
    assert all(p.zone == "food" for p in picks)
    assert len({p.id for p in picks}) == n  # 영상 수만큼은 하나도 안 겹침
    again = dv.assign([*slots, ("요리 방송 더", ["food"])], DAY, ["food"])
    assert again[-1] is not None  # 다 쓰면 처음부터 다시


def test_assign_changes_by_day_and_skips_unknown_theme():
    slots = [(f"여행 방송 {i}", ["travel"]) for i in range(3)]
    a, b = dv.assign(slots, DAY, ["travel"]), dv.assign(slots, date(2026, 12, 2), ["travel"])
    assert [v.id for v in a] != [v.id for v in b]
    assert dv.assign([("뽀로로", [])], DAY) == [None]  # 테마 없는 칸은 영상 없음 (그림 그대로)
    assert dv.assign([("아침 방송", [])], DAY, ["news"])[0].zone == "news"  # ZONE 안이면 그 ZONE 장르로


def test_match_single_slot_by_title_and_genre():
    assert dv.match("KBS 뉴스 9", ["뉴스"], DAY).zone == "news"
    assert dv.match("한국인의 밥상", [], DAY).program == "한국인의 밥상"
    assert dv.match("뽀롱뽀롱 뽀로로", ["어린이"], DAY) is None
    assert dv.match("요리 방송", ["요리"], DAY, 0).id != dv.match("요리 방송", ["요리"], DAY, 1).id


def test_api_list_and_match():
    c = TestClient(app)
    r = c.get("/api/zones/demo-videos").json()
    assert r["notice"] == dv.NOTICE and r["count"] == len(dv.videos()) and set(r["zones"]) == set(BY_KEY)
    assert c.get("/api/zones/demo-videos", params={"zone": "sports"}).json()["count"] == len(
        dv.by_zone()["sports"]
    )
    m = c.get("/api/zones/demo-videos/match", params={"title": "걸어서 세계속으로", "genre": ["여행"]}).json()
    assert m["zone"] == "travel" and m["embed_url"].startswith("https://www.youtube.com/embed/")


def test_preview_js_is_in_sync_with_json(tmp_path):
    out = tmp_path / "demo-videos.js"
    dv.export_js(out)
    shipped = Path(__file__).parents[2] / "frontend" / "preview" / "zone-flow" / "demo-videos.js"
    assert shipped.read_text(encoding="utf-8") == out.read_text(encoding="utf-8"), (
        "cd backend && uv run python -m app.zone.demo_video 로 다시 만들 것"
    )


def test_preview_pages_served_with_video_list_inlined():
    c = TestClient(app)
    for path in ("tv", "video-check"):
        html = c.get(f"/api/zones/demo1/voice/{path}").text
        assert "window.DEMO_VIDEOS = " in html and 'src="demo-videos.js"' not in html
        assert dv.NOTICE in html


def test_other_slots_program_video_is_held_back_and_exclude_gives_another():
    picks = dv.assign(
        [("요리 대결 서바이벌", ["food"]), ("한국인의 밥상", ["food"]), ("백반기행", ["food"])], DAY, ["food"]
    )
    assert picks[0].program not in ("한국인의 밥상", "백반기행")  # 다음 방송의 영상이 먼저 나오지 않게
    assert picks[1].program == "한국인의 밥상" and picks[2].program == "백반기행"
    a = dv.match("요리 방송", ["요리"], DAY)
    b = dv.match("요리 방송", ["요리"], DAY, exclude=[a.id])
    assert b.zone == "food" and b.id != a.id
