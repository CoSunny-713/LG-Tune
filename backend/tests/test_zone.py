"""ZONE (app/zone): 팀 엔진을 읽기만 하는지, 테마·개인 편성·따라가기·조합 ZONE·취향 더하기가 도는지."""

from datetime import date, datetime, timedelta
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import PlanItem, Program, UserRule, WatchLog
from app.zone import themes
from app.zone.reader import read_day
from app.zone.service import zone_schedule

DAY = date(2026, 12, 1)
D = DAY.isoformat()

# 주제 표시가 붙는 실제 프로그램 이름 (tags.json) — 시연일에 넣음
EXTRA = [
    ("z-baekban", "KBS1", "식객 허영만의 백반기행", "baekban", 8, 0, 60),
    ("z-bapsang", "MBC", "한국인의 밥상", "bapsang", 12, 0, 50),
    ("z-jeonwon", "SBS", "전원일기", "jeonwon", 14, 0, 60),
    ("z-gayo", "KBS2", "가요무대", "gayo", 20, 0, 60),
    ("z-world", "EBS1", "세계테마기행", "worldtheme", 9, 30, 50),
    ("z-market", "KBS2", "휴먼다큐 시장 사람들", "market", 10, 30, 50),
    ("z-market2", "SBS", "임현식의 시장 사람들", "market2", 16, 0, 40),
]


def at(h, m=0):
    return datetime(2026, 12, 1, h, m)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "zone.db"
    s = next(open_session(path))  # 빈 DB → 팀 샘플
    for pid, ch, title, key, h, m, mins in EXTRA:
        s.add(
            Program(
                id=pid,
                channel_id=ch,
                title=title,
                series_key=key,
                genre="교양",
                genres=["교양"],
                start=at(h, m),
                end=at(h, m) + timedelta(minutes=mins),
                cast=[],
                is_new=True,
            )
        )
    s.commit()
    s.close()
    return path


@pytest.fixture
def session(db):
    s = next(open_session(db))
    yield s
    s.close()


@pytest.fixture
def client(db):
    app.dependency_overrides[get_session] = lambda: (yield from open_session(db))
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def watch(session, sid, key, days_ago, minutes=40, how="chosen", genre="교양"):
    session.add(
        WatchLog(
            senior_id=sid,
            channel_id="KBS1",
            series_key=key,
            genre=genre,
            genres=[genre],
            started_at=datetime(2026, 12, 1, 19) - timedelta(days=days_ago),
            watched_min=minutes,
            how_started=how,
        )
    )


def foodie(session, sid="s1"):
    """요리·여행·추억을 고루 오래 본 분 (백반기행을 가장 많이)."""
    for d in range(1, 7):
        watch(session, sid, "baekban", d, 50)
        watch(session, sid, "bapsang", d, 25)
        watch(session, sid, "jeonwon", d, 40)
    session.commit()


def no_overlap(items):
    s = sorted(items, key=lambda i: i["start"])
    return all(a["end"] <= b["start"] for a, b in pairwise(s))


# ── 테마 · 편성 ──


def test_theme_tags_by_program_name():
    from types import SimpleNamespace as P

    item = P(title="식객 허영만의 백반기행 (재)", genre="교양", genres=["교양"])
    assert set(themes.themes_of(item)) == {"food", "travel"}
    assert themes.facets_of(item) == ("맛집", "국내여행")
    assert themes.themes_of(P(title="이시각 금융시장", genre="뉴스", genres=["뉴스"])) == []


def test_list_has_themes_in_screen_order(client):
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert [z["ref"] for z in j["zones"]] == [
        "theme:food",
        "theme:trot",
        "theme:travel",
        "theme:culture",
        "theme:memory",
    ]
    assert all(z["kind"] == "theme" and z["count"] > 0 for z in j["zones"])


@pytest.mark.parametrize("ref", ["theme:food", "theme:trot", "theme:travel", "theme:culture", "theme:memory"])
def test_zone_schedule_is_in_theme_no_overlap_one_per_series(client, session, ref):
    items = client.get(f"/api/zones/s1/{ref}", params={"date": D}).json()["items"]
    assert items and no_overlap(items)
    key = ref.split(":")[1]
    assert all(key in i["themes"] for i in items)
    series = [session.get(Program, i["program_id"]).series_key for i in items]
    assert len(series) == len(set(series))
    assert all(i["channel_number"] is not None and i["reason"] for i in items)


def test_at_drops_finished_and_gives_now_next(client):
    j = client.get("/api/zones/s1", params={"date": D, "at": "2026-12-01T12:20:00"}).json()
    food = next(z for z in j["zones"] if z["ref"] == "theme:food")
    assert food["now"] is not None and food["now"]["start"] <= "2026-12-01T12:20:00" < food["now"]["end"]
    assert "food" in food["now"]["themes"]
    items = client.get("/api/zones/s1/theme:food", params={"date": D, "at": "2026-12-01T12:20:00"}).json()[
        "items"
    ]
    assert all(i["end"] > "2026-12-01T12:20:00" for i in items)


def test_uses_team_rules(client, session):
    session.add(UserRule(senior_id="s1", kind="exclude", target_type="series", target="bapsang"))
    session.commit()
    titles = [i["title"] for i in client.get("/api/zones/s1/theme:food", params={"date": D}).json()["items"]]
    assert "한국인의 밥상" not in titles


def test_reads_team_engine_only(client, session):
    """ZONE 을 아무리 불러도 팀 표(하루표·기록·규칙)는 그대로."""
    count = lambda m: session.scalar(select(func.count()).select_from(m))
    before = [count(m) for m in (PlanItem, WatchLog, UserRule, Program)]
    client.get("/api/zones/s1", params={"date": D})
    client.get("/api/zones/s1/theme:travel", params={"date": D})
    client.get("/api/zones/s1/theme:travel/taste", params={"date": D})
    session.expire_all()
    assert [count(m) for m in (PlanItem, WatchLog, UserRule, Program)] == before


def test_404s(client):
    assert client.get("/api/zones/nobody", params={"date": D}).status_code == 404
    assert client.get("/api/zones/s1/theme:nope", params={"date": D}).status_code == 404
    assert client.get("/api/zones/s1/zone:999", params={"date": D}).status_code == 404


# ── 어제 본 것 따라가기 ──


def test_recent_watching_lifts_that_subtopic_next_day(session):
    base = {i.program_id: i.score for i in zone_schedule(session, "s1", "theme:food", DAY, None).items}
    for d in (1, 2, 3):
        watch(session, "s1", "market", d, 40)
    session.commit()
    after = {i.program_id: i.score for i in zone_schedule(session, "s1", "theme:food", DAY, None).items}
    assert after["z-market"] > base.get("z-market", 0.0)


# ── 취향 조합 ZONE ──


def test_mix_suggestion_named_from_bridge_program(client, session):
    foodie(session)
    s = client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"]
    assert s is not None
    assert s["key"] == "food+memory+travel" and s["name"] == "백반여행 ZONE"
    assert s["anchor"] == "식객 허영만의 백반기행" and s["anchor_from"] == "watched"
    assert s["bridge"] >= 1 and s["count"] >= 3


def test_no_suggestion_without_enough_taste(client):
    assert client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"] is None


def test_accept_mix_then_list_schedule_delete(client, session):
    foodie(session)
    r = client.post("/api/zones/s1/mix", json={"key": "food+memory+travel", "date": D})
    assert r.status_code == 201
    card = r.json()
    assert card["name"] == "백반여행 ZONE" and card["kind"] == "mix"
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert j["zones"][0]["ref"] == card["ref"] and j["mix_suggestion"] is None
    items = client.get(f"/api/zones/s1/{card['ref']}", params={"date": D}).json()["items"]
    assert no_overlap(items) and {"food", "travel", "memory"} <= {t for i in items for t in i["themes"]}
    assert client.post("/api/zones/s1/mix", json={"key": "food+memory+travel", "date": D}).status_code == 422
    assert client.delete(f"/api/zones/s1/{card['ref']}", params={"date": D}).status_code == 204
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert card["ref"] not in [z["ref"] for z in j["zones"]]
    assert (j["mix_suggestion"] or {}).get("key") != "food+memory+travel"  # 지운 조합은 한동안 안 권함


def test_reject_mix(client, session):
    foodie(session)
    assert (
        client.post("/api/zones/s1/mix/reject", json={"key": "food+memory+travel", "date": D}).status_code
        == 204
    )
    s = client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"]
    assert s is None or s["key"] != "food+memory+travel"
    assert client.post("/api/zones/s1/mix/reject", json={"key": "trot+food", "date": D}).status_code == 422


def test_hide_theme(client):
    assert client.delete("/api/zones/s1/theme:culture", params={"date": D}).status_code == 204
    refs = [z["ref"] for z in client.get("/api/zones/s1", params={"date": D}).json()["zones"]]
    assert "theme:culture" not in refs


# ── 취향 더하기 · 넓히기 ──


def test_taste_wider_adds_neighbor_and_undo_restores(client):
    before = client.get("/api/zones/s1/theme:food", params={"date": D}).json()["items"]
    opts = client.get("/api/zones/s1/theme:food/taste", params={"date": D}).json()["options"]
    wider = next(o for o in opts if o["direction"] == "wider")
    r = client.post("/api/zones/s1/theme:food/taste", json={"direction": "wider", "date": D}).json()
    assert r["change"]["facet"] == wider["facet"] and r["change"]["why"]
    assert r["change"]["added"], "넓힌 주제 방송이 ZONE 에 들어와야 함"
    undone = client.post("/api/zones/s1/theme:food/taste/undo", params={"date": D}).json()
    assert [i["program_id"] for i in undone["items"]] == [i["program_id"] for i in before]
    assert client.post("/api/zones/s1/theme:food/taste/undo", params={"date": D}).status_code == 422


def test_taste_keep_changes_nothing(client):
    before = client.get("/api/zones/s1/theme:food", params={"date": D}).json()["items"]
    r = client.post("/api/zones/s1/theme:food/taste", json={"direction": "keep", "date": D}).json()
    assert r["change"] is None and r["items"] == before


def test_read_day_has_titles_on_logs(session):
    foodie(session)
    logs = read_day(session, "s1", DAY).logs
    assert any(lg.title == "식객 허영만의 백반기행" for lg in logs)
