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
    """요리·여행·추억을 고루 오래 본 분 (백반기행을 가장 많이). 요리만·여행만인 방송도 봄 (조합 재료 조건)."""
    for d in range(1, 7):
        watch(session, sid, "baekban", d, 50)
        watch(session, sid, "bapsang", d, 25)
        watch(session, sid, "jeonwon", d, 40)
        watch(session, sid, "market", d, 20)
        watch(session, sid, "worldtheme", d, 20)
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


def test_list_has_all_themes(client):
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert sorted(z["ref"] for z in j["zones"]) == [
        "theme:culture",
        "theme:food",
        "theme:memory",
        "theme:travel",
    ]
    assert all(z["kind"] == "theme" and z["count"] > 0 for z in j["zones"])


def test_list_order_follows_recent_taste(client, session):
    """'나의 ZONE' 은 요즘 많이 본 테마 순. 취향이 바뀌면 며칠 안에 1위가 옮겨 감 (어제가 가장 무거움)."""
    for d in range(3, 10):
        watch(session, "s1", "gayo", d, 60)  # 예전엔 가요무대
    session.commit()
    first = lambda: client.get("/api/zones/s1", params={"date": D}).json()["zones"][0]["ref"]
    assert first() == "theme:memory"  # 트로트는 '그 시절 우리가 사랑한 방송' 에 듦
    for d in (1, 2):  # 이틀 전부터 요리 방송
        watch(session, "s1", "baekban", d, 50)
        watch(session, "s1", "bapsang", d, 50)
        watch(session, "s1", "market", d, 50)
    session.commit()
    assert first() == "theme:food"


def test_liked_program_goes_first_in_zone(session):
    """ZONE 안에선 즐겨 본 프로그램에 가산 (팀 점수는 즐겨 본 것을 따로 안 높임 — 12/8 시험)."""
    before = {i.program_id: i for i in zone_schedule(session, "s1", "theme:food", DAY, None).items}
    for d in (1, 2, 3):
        watch(session, "s1", "market2", d, 40)
    session.commit()
    after = {i.program_id: i for i in zone_schedule(session, "s1", "theme:food", DAY, None).items}
    assert "z-market2" in after and after["z-market2"].reason == "즐겨 보시는 프로그램이에요"
    if "z-market2" in before:
        assert after["z-market2"].score > before["z-market2"].score


def test_no_mix_for_one_theme_fan(client, session):
    """요리·여행에 걸친 방송만 보는 요리 애호가에겐 여행 조합을 권하지 않음 (12/8 시험에서 39% 오제안)."""
    for d in range(1, 8):
        watch(session, "s1", "baekban", d, 50)
        watch(session, "s1", "bapsang", d, 40)
        watch(session, "s1", "market", d, 30)
    session.commit()
    s = client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"]
    assert s is None or "travel" not in s["parts"]  # s1 은 샘플 기록에 트로트(추억)가 많아 요리+추억은 맞음


@pytest.mark.parametrize("ref", ["theme:food", "theme:travel", "theme:culture", "theme:memory"])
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
    assert s["key"] == "food+memory+travel" and s["name"] == "추억의 맛 찾아 떠나는 날"  # 감성 이름
    assert s["anchor"] == "식객 허영만의 백반기행" and s["anchor_from"] == "watched"
    assert s["bridge"] >= 1 and s["count"] >= 3


def test_no_suggestion_without_enough_taste(client):
    assert client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"] is None


def test_accept_mix_then_list_schedule_delete(client, session):
    foodie(session)
    r = client.post("/api/zones/s1/mix", json={"key": "food+memory+travel", "date": D})
    assert r.status_code == 201
    card = r.json()
    assert card["name"] == "추억의 맛 찾아 떠나는 날" and card["kind"] == "mix"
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


# ── 취향 더하기·넓히기 카드가 뜨는 때 (12/8 밤 사용자 기준) ──


def ask(client, pid="z-baekban", watched=58, ref="theme:food"):
    r = client.get(
        f"/api/zones/s1/{ref}/taste/ask", params={"program_id": pid, "watched_min": watched, "date": D}
    )
    assert r.status_code == 200, r.text
    return r.json()


def choose(client, direction, ref="theme:food"):
    r = client.post(f"/api/zones/s1/{ref}/taste", json={"direction": direction, "date": D})
    assert r.status_code == 200, r.text
    return r.json()


def test_ask_after_finishing_hour_long_zone_program(client):
    j = ask(client)
    assert j["ask"] is True and j["options"] and j["countdown_sec"] == 30


@pytest.mark.parametrize(
    ("pid", "watched", "why"),
    [
        ("z-baekban", 5, "짧게"),
        ("z-baekban", 30, "끝까지"),
        ("z-market", 50, "1시간"),  # 50분짜리
        ("z-jeonwon", 60, "ZONE 방송이 아니"),  # 요리 ZONE 이 아님
    ],
)
def test_ask_not_when(client, pid, watched, why):
    j = ask(client, pid, watched)
    assert j["ask"] is False and why in j["reason"]


def test_ask_not_when_next_episode_follows(client, session):
    p = session.get(Program, "z-baekban")
    session.add(
        Program(
            id="z-baekban-2",
            channel_id=p.channel_id,
            title=p.title,
            series_key=p.series_key,
            genre=p.genre,
            genres=p.genres,
            start=p.end,
            end=p.end + timedelta(minutes=60),
            cast=[],
            is_new=True,
        )
    )
    session.commit()
    assert "다음 편" in ask(client)["reason"]


def test_ask_once_a_day_after_choice_and_shows_changed_slots(client):
    j = choose(client, "deeper")
    assert j["change"] and any(i["changed"] for i in j["items"]) == bool(j["change"]["added"])
    again = client.get("/api/zones/s1/theme:food", params={"date": D}).json()  # 오프닝 편성표도 같은 표시
    assert again["change"] == j["change"] and [i["changed"] for i in again["items"]] == [
        i["changed"] for i in j["items"]
    ]
    assert "이미 고르" in ask(client)["reason"]
    assert "이미 고르" in ask(client, "z-world", 50, "theme:travel")["reason"]  # 다른 ZONE 도 하루 한 번
    undone = client.post("/api/zones/s1/theme:food/taste/undo", json={"date": D}).json()
    assert undone["change"] is None and not any(i["changed"] for i in undone["items"])
    assert "이미 고르" in ask(client)["reason"]  # 되돌려도 그날은 다시 안 물음


def test_keep_or_two_skips_stop_asking_for_the_day(client):
    before = client.get("/api/zones/s1/theme:food", params={"date": D}).json()["items"]
    assert choose(client, "skip")["items"] == before  # 무응답은 편성을 안 바꿈
    assert ask(client)["ask"] is True  # 한 번 무응답이면 다음에 또 물을 수 있음
    choose(client, "skip")
    assert "두 번" in ask(client)["reason"]


def test_keep_stops_asking(client):
    choose(client, "keep")
    assert "그대로" in ask(client)["reason"]


def test_dont_ask_setting(client):
    assert client.get("/api/zones/s1/settings").json() == {"ask_taste": True}
    r = client.put("/api/zones/s1/settings", json={"ask_taste": False})
    assert r.status_code == 200 and r.json() == {"ask_taste": False}
    assert "묻지 않기" in ask(client)["reason"]
    assert client.get("/api/zones/nobody/settings").status_code == 200  # 읽기는 기본값
    assert client.put("/api/zones/nobody/settings", json={"ask_taste": False}).status_code == 404


# ── ZONE 이름표 (copy.json) ──


def test_copy_table_covers_every_combo_and_matches_themes():
    from itertools import combinations

    from app.zone import mix

    t = mix.copy_table()
    keys = list(t["themes"])
    assert len(keys) == 6
    combos = {mix.mix_key(c) for n in (2, 3) for c in combinations(keys, n)}
    assert set(t["mixes"]) == combos  # 35가지 빠짐없이
    names = [v["name"] for v in t["mixes"].values()]
    assert len(set(names)) == len(names) and all(v["intro"] for v in t["mixes"].values())
    for th in themes.THEMES:  # 엔진 주제 이름 = 표 이름
        assert th.name == t["themes"][th.key]["name"] and th.short == t["themes"][th.key]["short"]
    assert all(mix.parts_of(k) for k in combos if set(k.split("+")) <= set(mix.MIX_KEYS))


def test_suggestion_uses_copy_intro(client, session):
    foodie(session)
    s = client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"]
    assert s["intro"] == "그 시절 먹던 음식과 고향 시장을 찾아가는 여행을 모았어요."


_LIVE_COMBOS = ["+".join(sorted(c)) for n in (2, 3) for c in __import__("itertools").combinations(
    ("food", "travel", "memory", "culture"), n)]  # fmt: skip


@pytest.mark.parametrize("key", _LIVE_COMBOS)
def test_every_live_combo_gets_copy_name(client, key):
    """지금 엔진이 만들 수 있는 조합 10가지 모두 감성 이름이 붙음 (기본 이름 '요리·여행 ZONE' 으로 떨어지지 않음)."""
    from app.zone import mix

    r = client.post("/api/zones/s1/mix", json={"key": key, "date": D})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == mix.copy_table()["mixes"][key]["name"]
    assert not r.json()["name"].endswith(" ZONE")
