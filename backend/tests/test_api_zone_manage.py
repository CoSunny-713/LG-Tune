"""ZONE 만들기·추가·관리 (결정 D82, 사용자 11/30: 피그마 UX SCREEN KIT 07·09·10 화면용).

기본(카테고리) ZONE 은 그대로 자동으로 깔려 있고(D67), 원하는 분만 ZONE 을 만들고·숨기고·지우고·순서를 바꾼다.
- GET   /zones/my?at=                나의 ZONE (기본 + 만든 것) 한 목록, 칸마다 '채워짐' 정보
- PATCH /zones/my/{ref}              숨기기·다시 보이기 (ref = cat:music | zone:3)
- PUT   /zones/my/order              순서 저장 (빈 목록 = 자동 순서로 되돌림)
- GET   /zones/my/{ref}/schedule?at= ZONE 편성표 (못 채우면 empty_reason)
- GET   /zones/options?at=           만들기 화면 칩 (오늘 실제로 방송이 있는 장르·출연자만)
- POST  /zones/preview?at=           저장하기 전에 채워지는지 미리 보기
- GET   /zones/explore?at=           추가할 만한 ZONE (숨긴 것 + 그분 기록·취향에서 나온 것)
못 채우는 ZONE 은 조용히 비우지 않고 이유(fill.status·reason·next_date)를 돌려준다.
판정은 응답·DB 를 직접 본다 (엔진 함수 재사용 X).
"""

from datetime import datetime
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.engine import config
from app.main import app
from app.models.db import Program, UserRule

DAY = "2026-12-01"
AT = f"{DAY}T09:00:00"
BASE = "/api/schedules/{}/zones"
BASIC = sorted(f"cat:{c['key']}" for c in config.CATEGORY_ZONES)


@pytest.fixture
def db(tmp_path):
    return tmp_path / "zm.db"


@pytest.fixture(autouse=True)
def _all_zones(monkeypatch):
    """이 파일은 ZONE 관리 틀을 기본 ZONE 전부로 본다 (시연용 4개 제한 D85 는 test_zone_special 에서)."""
    monkeypatch.setattr(config, "ZONE_DEMO_ONLY", None)


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def my(client, sid="s1", at=AT, **params):
    r = client.get(f"{BASE.format(sid)}/my", params={"at": at, **params})
    assert r.status_code == 200, r.text
    return r.json()


def refs(client, **kw):
    return [z["ref"] for z in my(client, **kw)["zones"]]


def create(client, sid="s1", at=AT, name="내 ZONE", **topic):
    return client.post(BASE.format(sid), params={"at": at} if at else {}, json={"name": name, **topic})


def preview(client, sid="s1", at=AT, **topic):
    return client.post(f"{BASE.format(sid)}/preview", params={"at": at}, json=topic)


def hide(client, ref, hidden=True, sid="s1"):
    return client.patch(f"{BASE.format(sid)}/my/{ref}", json={"hidden": hidden})


def order(client, refs_, sid="s1"):
    return client.put(f"{BASE.format(sid)}/my/order", json={"refs": refs_})


# ---------- 나의 ZONE 목록 ----------


def test_default_list_is_basic_zones_in_auto_order(client):
    body = my(client)
    zones = body["zones"]
    assert sorted(z["ref"] for z in zones) == BASIC
    assert all(z["kind"] == "basic" and not z["hidden"] for z in zones)
    assert body["ordered"] is False
    full = [z for z in zones if z["fill"]["item_count"] > 0]
    assert zones == full + [z for z in zones if z["fill"]["item_count"] == 0]
    for a, b in pairwise(full):
        assert a["fill"]["taste"] >= b["fill"]["taste"]


def test_empty_zone_always_says_why(client):
    for z in my(client)["zones"]:
        f = z["fill"]
        if f["item_count"]:
            assert f["status"] == "ok" and f["reason"] is None
        else:
            assert f["status"] in ("not_today", "blocked", "no_content") and f["reason"]


def test_created_zone_joins_the_list(client):
    r = create(client, name="트로트 ZONE", genres=["트로트"])
    assert r.status_code == 201, r.text
    z = r.json()
    assert z["fill"]["status"] == "ok" and z["fill"]["item_count"] > 0
    mine = next(x for x in my(client)["zones"] if x["ref"] == f"zone:{z['id']}")
    assert (mine["kind"], mine["name"], mine["genres"]) == ("custom", "트로트 ZONE", ["트로트"])
    assert mine["fill"]["item_count"] == z["fill"]["item_count"]


def test_create_without_at_keeps_old_shape(client):
    r = create(client, at=None, genres=["요리"])
    assert r.status_code == 201 and r.json()["fill"] is None


# ---------- 숨기기 ----------


def test_hide_and_show_basic_zone(client):
    assert hide(client, "cat:music").json() == {"ref": "cat:music", "hidden": True}
    assert "cat:music" not in refs(client)
    all_ = my(client, include_hidden=True)
    assert next(z for z in all_["zones"] if z["ref"] == "cat:music")["hidden"] is True
    assert all_["hidden_count"] == 1
    assert "cat:music" in refs(client, sid="s2"), "다른 어르신 목록은 그대로"
    hide(client, "cat:music", hidden=False)
    assert "cat:music" in refs(client)


def test_hide_custom_zone_and_unknown_ref(client):
    z = create(client, genres=["요리"]).json()
    assert hide(client, f"zone:{z['id']}").status_code == 200
    assert f"zone:{z['id']}" not in refs(client)
    assert hide(client, f"zone:{z['id']}", sid="s2").status_code == 404
    for bad in ("cat:nope", "zone:999", "zone:abc", "music"):
        assert hide(client, bad).status_code == 404, bad


def test_hidden_zone_does_not_change_old_category_api(client):
    hide(client, "cat:music")
    r = client.get(f"{BASE.format('s1')}/categories", params={"at": AT})
    assert len(r.json()["categories"]) == len(config.CATEGORY_ZONES)


# ---------- 순서 ----------


def test_saved_order_comes_first_and_reset(client):
    z = create(client, genres=["요리"]).json()
    auto = refs(client)
    want = [f"zone:{z['id']}", "cat:nature", "cat:cooking"]
    assert order(client, want).json() == {"refs": want}
    body = my(client)
    got = [x["ref"] for x in body["zones"]]
    assert got[:3] == want and body["ordered"] is True
    assert got[3:] == [r for r in auto if r not in want], "안 정한 것은 자동 순서 그대로 뒤에"
    order(client, [])
    assert refs(client) == auto and my(client)["ordered"] is False


def test_order_rejects_unknown_and_duplicate(client):
    assert order(client, ["cat:music", "cat:music"]).status_code == 422
    assert order(client, ["cat:nope"]).status_code == 422
    assert order(client, ["zone:999"]).status_code == 422


def test_delete_removes_from_list_and_order(client):
    z = create(client, genres=["요리"]).json()
    ref = f"zone:{z['id']}"
    order(client, [ref, "cat:music"])
    assert client.delete(f"{BASE.format('s1')}/{z['id']}").status_code == 204
    assert ref not in refs(client, include_hidden=True)
    assert refs(client)[0] == "cat:music"


# ---------- 못 채우는 ZONE ----------


def test_zone_with_no_content_is_saved_with_reason(client):
    r = create(client, name="바둑 ZONE", keywords=["없는주제xyz"])
    assert r.status_code == 201
    z = r.json()
    assert (z["fill"]["status"], z["fill"]["item_count"], z["fill"]["next_date"]) == ("no_content", 0, None)
    assert z["fill"]["reason"]
    ref = f"zone:{z['id']}"
    assert next(x for x in my(client)["zones"] if x["ref"] == ref)["fill"]["status"] == "no_content"
    s = client.get(f"{BASE.format('s1')}/my/{ref}/schedule", params={"at": AT}).json()
    assert s["items"] == [] and s["empty_reason"] == z["fill"]["reason"]
    old = client.get(f"{BASE.format('s1')}/{z['id']}/schedule", params={"at": AT}).json()
    assert old["items"] == [] and old["empty_reason"]


def test_not_today_gives_next_date(client, db):
    s = next(open_session(db))
    s.add(
        Program(
            id="t-baduk",
            channel_id="KBS1",
            title="바둑 한 판",
            series_key="t-baduk",
            genre="바둑",
            genres=["바둑"],
            cast=[],
            start=datetime(2026, 12, 3, 10),
            end=datetime(2026, 12, 3, 11),
        )
    )
    s.commit()
    f = preview(client, genres=["바둑"]).json()["fill"]
    assert (f["status"], f["next_date"], f["item_count"]) == ("not_today", "2026-12-03", 0)
    assert "12월 3일" in f["reason"]


def test_all_done_today(client):
    f = preview(client, at=f"{DAY}T21:59:00", genres=["요리"]).json()["fill"]
    assert f["status"] == "not_today" and f["item_count"] == 0 and f["reason"]


def test_blocked_by_rule(client, db):
    s = next(open_session(db))
    s.add(UserRule(senior_id="s1", kind="exclude", target_type="genre", target="요리"))
    s.commit()
    f = preview(client, genres=["요리"]).json()["fill"]
    assert f["status"] == "blocked" and f["item_count"] == 0
    assert preview(client, sid="s2", genres=["요리"]).json()["fill"]["status"] == "ok"


def test_filled_schedule_has_no_empty_reason(client):
    s = client.get(f"{BASE.format('s1')}/my/cat:music/schedule", params={"at": AT}).json()
    old = client.get(f"{BASE.format('s1')}/categories/music/schedule", params={"at": AT}).json()
    assert s["items"] and s["empty_reason"] is None
    assert s["items"] == old["items"]


# ---------- 미리 보기 ----------


def test_preview_does_not_save_and_needs_topic(client):
    r = preview(client, genres=["트로트"])
    assert r.status_code == 200
    body = r.json()
    assert body["fill"]["status"] == "ok" and 1 <= len(body["items"]) <= 3
    assert sorted(refs(client, include_hidden=True)) == BASIC
    assert preview(client).status_code == 422
    assert preview(client, genres=["  "]).status_code == 422


# ---------- 만들기 칩 ----------


def test_options_are_fillable_and_taste_first(client):
    r = client.get(f"{BASE.format('s1')}/options", params={"at": AT})
    assert r.status_code == 200, r.text
    body = r.json()
    genres = body["genres"]
    assert genres and len(genres) <= config.ZONE_CHIP_MAX and len(body["cast"]) <= config.ZONE_CHIP_MAX
    assert "트로트" in [g["value"] for g in genres]
    for a, b in pairwise(genres):
        assert a["taste"] >= b["taste"]
    for kind in ("genres", "cast"):
        for chip in body[kind]:
            assert chip["count"] >= 1
            f = preview(client, **{kind: [chip["value"]]}).json()["fill"]
            assert f["status"] == "ok", f"칩 {chip['value']} 은 오늘 채워져야 함"


def test_options_differ_by_person_and_time(client):
    top = lambda sid: client.get(f"{BASE.format(sid)}/options", params={"at": AT}).json()["genres"][0][
        "value"
    ]
    assert top("s1") != top("s2"), "칩 순서는 그분 취향 순 (기본 장르 없음)"
    late = client.get(f"{BASE.format('s1')}/options", params={"at": f"{DAY}T21:59:00"}).json()
    now = client.get(f"{BASE.format('s1')}/options", params={"at": AT}).json()
    assert sum(g["count"] for g in late["genres"]) < sum(g["count"] for g in now["genres"])


def test_options_skip_excluded_genre(client, db):
    s = next(open_session(db))
    s.add(UserRule(senior_id="s1", kind="exclude", target_type="genre", target="트로트"))
    s.commit()
    body = client.get(f"{BASE.format('s1')}/options", params={"at": AT}).json()
    assert "트로트" not in [g["value"] for g in body["genres"]]


# ---------- 탐색 ----------


def test_explore_candidates_are_new_and_fillable(client):
    r = client.get(f"{BASE.format('s1')}/explore", params={"at": AT})
    assert r.status_code == 200, r.text
    body = r.json()
    cands = body["candidates"]
    assert cands and len(cands) <= config.ZONE_EXPLORE_MAX
    assert all(c["fill"]["item_count"] >= config.ZONE_EXPLORE_MIN_ITEMS for c in cands)
    assert all(c["basis"] in ("watched", "taste") for c in cands)
    assert (cands[0]["basis"], cands[0]["cast"]) == ("watched", ["송미란"]), (
        "반복해서 본 것이 맨 앞 (Z1 제안)"
    )
    assert body["hidden"] == []


def test_explore_drops_what_i_already_have_and_lists_hidden(client):
    first = client.get(f"{BASE.format('s1')}/explore", params={"at": AT}).json()["candidates"][0]
    create(client, name=first["name"], genres=first["genres"], cast=first["cast"])
    hide(client, "cat:travel")
    body = client.get(f"{BASE.format('s1')}/explore", params={"at": AT}).json()
    assert first["cast"] not in [c["cast"] for c in body["candidates"]]
    assert [z["ref"] for z in body["hidden"]] == ["cat:travel"]
    covered = {g for c in config.CATEGORY_ZONES if c["key"] != "travel" for g in c["genres"]}
    assert not [c for c in body["candidates"] if set(c["genres"]) & covered], (
        "기본 ZONE 이 이미 다루는 장르는 안 권함"
    )


# ---------- 만들기·고치기 지킴이 ----------


def test_same_topic_twice_and_too_many(client):
    assert create(client, genres=["요리"]).status_code == 201
    assert create(client, name="다른 이름", genres=["요리"]).status_code == 409
    for k in range(config.ZONE_MAX_CUSTOM - 1):
        assert create(client, keywords=[f"주제{k}"]).status_code == 201
    r = create(client, keywords=["하나 더"])
    assert r.status_code == 409 and str(config.ZONE_MAX_CUSTOM) in r.json()["detail"]
    assert create(client, sid="s2", genres=["요리"]).status_code == 201, "다른 어르신은 따로 셈"


def test_update_topic(client):
    z = create(client, genres=["요리"]).json()
    url = f"{BASE.format('s1')}/{z['id']}"
    r = client.patch(url, json={"genres": ["트로트"], "cast": ["송미란"]})
    assert r.status_code == 200 and (r.json()["genres"], r.json()["cast"]) == (["트로트"], ["송미란"])
    assert client.patch(url, json={"genres": [], "cast": []}).status_code == 422, "주제가 하나는 남아야 함"
    assert client.patch(url, json={"name": "새 이름"}).json()["genres"] == ["트로트"]


def test_manage_does_not_touch_day_plan(client, db):
    client.get("/api/schedules/s1", params={"date": DAY})
    s = next(open_session(db))
    from app.models.db import PlanItem

    before = [(x.program_id, x.start) for x in s.scalars(select(PlanItem).order_by(PlanItem.id))]
    z = create(client, genres=["트로트"]).json()
    hide(client, "cat:music")
    order(client, [f"zone:{z['id']}"])
    my(client)
    client.get(f"{BASE.format('s1')}/explore", params={"at": AT})
    s.expire_all()
    assert [(x.program_id, x.start) for x in s.scalars(select(PlanItem).order_by(PlanItem.id))] == before
