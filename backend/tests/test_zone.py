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
    assert themes.themes_of(P(title="이시각 금융시장", genre="뉴스", genres=["뉴스"])) == [
        "news"
    ]  # 추억 오탐 X, 뉴스 ZONE


def test_animal_zone_takes_animal_shows(client):
    """12/9 오후 사용자: 동물 방송(TV 동물농장 등)은 배움이 아니라 동물 ZONE. 어린이 동물 방송은 안 넣음.
    12/10: 기본 6개로 앞에 띄움 (이름 '말은 못 해도 다 아는 녀석들')."""
    from types import SimpleNamespace as P

    a = themes.BY_KEY["animal"]
    assert a.name == "말은 못 해도 다 아는 녀석들 ZONE" and a.featured and a.mixable
    for title, genres in (
        ("TV 동물농장", ["교양"]),
        ("개는 훌륭하다", ["교양"]),
        ("Big Cat Tales S2", ["다큐", "자연·동물"]),
        ("동물 친구들 (재)", ["다큐"]),
    ):
        got = themes.themes_of(P(title=title, genre=genres[0], genres=genres))
        assert "animal" in got and "culture" not in got, (title, got)
    assert themes.themes_of(P(title="어린이 동물티비", genre="어린이", genres=["어린이"])) == []
    j = client.get("/api/zones/s1/theme:animal", params={"date": D}).json()
    assert j["name"] == "말은 못 해도 다 아는 녀석들 ZONE" and j["items"]
    assert all("animal" in i["themes"] for i in j["items"] if i["source"] != "ad")


def test_list_has_all_themes(client):
    """앞 = 기본 5개(12/10: 음식·여행·추억·배움·동물) + 요즘 즐겨 보는 숨김 ZONE
    (s1 샘플은 일일드라마를 날마다 봄), 나머지는 '더 보기'. 사랑 ZONE 은 12/10 오후 숨김으로(이름은 그대로)."""
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert sorted(z["ref"] for z in j["zones"]) == [
        "theme:animal",  # 12/10 기본 장르로 앞에 (샘플 '동물 친구들'·'동물 이야기')
        "theme:culture",
        "theme:drama",
        "theme:food",
        "theme:memory",
        "theme:travel",
    ]
    assert {z["ref"]: z["shown"] for z in j["zones"]}["theme:drama"] == "liked"
    assert all(z["kind"] == "theme" and z["intro"] for z in j["zones"])
    assert all(z["count"] for z in j["zones"])
    # 트로트 오디션(추억+예능)만 봐서는 예능 ZONE 을 안 꺼냄. 뉴스는 한두 번이라 숨김 그대로
    assert sorted(z["ref"] for z in j["more"]) == [
        "theme:exercise",
        "theme:love",  # 12/10 오후: 숨김 (이름 '내가 중매 서고 싶네' 그대로)
        "theme:news",
        "theme:sports",
        "theme:variety",
    ]
    assert all(z["shown"] == "hidden" for z in j["more"])


def test_hidden_zone_opens_on_request_and_can_be_pinned(client):
    """숨긴 ZONE 도 바로 열리고(말·메뉴), '앞에 두기'로 고르면 앞 목록에 고정. 지우면 다시 숨김."""
    j = client.get("/api/zones/s1/theme:news", params={"date": D}).json()
    assert j["name"] == "밤새 별일 없었나? ZONE" and j["items"]
    assert all("news" in i["themes"] for i in j["items"] if i["source"] != "ad")
    card = client.post("/api/zones/s1/theme:news/show", params={"date": D}).json()
    assert card["shown"] == "pinned" and card["count"] > 0
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert {z["ref"]: z["shown"] for z in j["zones"]}["theme:news"] == "pinned"
    assert "theme:news" not in [z["ref"] for z in j["more"]]
    assert client.delete("/api/zones/s1/theme:news", params={"date": D}).status_code == 204
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert "theme:news" in [z["ref"] for z in j["more"]]
    assert client.post("/api/zones/s1/theme:kids/show").status_code == 404


def test_new_genre_watcher_gets_that_zone_up_front(client, session):
    """뉴스를 사흘 넘게 오래 보신 분은 뉴스 ZONE 이 저절로 앞에 (기본 4개는 그대로)."""
    for d in range(1, 5):
        watch(session, "s1", "sbs-news-pm", d, 60, genre="뉴스")
    session.commit()
    j = client.get("/api/zones/s1", params={"date": D}).json()
    shown = {z["ref"]: z["shown"] for z in j["zones"]}
    assert shown["theme:news"] == "liked" and shown["theme:food"] == "featured"
    refs = [z["ref"] for z in j["zones"]]
    assert refs.index("theme:news") < refs.index(
        "theme:food"
    )  # 요즘 본 무게 순 (s1 샘플은 트로트가 가장 많음)


def test_list_order_follows_recent_taste(client, session):
    """'나의 ZONE' 은 요즘 많이 본 테마 순. 취향이 바뀌면 며칠 안에 1위가 옮겨 감 (어제가 가장 무거움)."""
    for d in range(3, 10):
        watch(session, "s1", "gayo", d, 60)  # 예전엔 가요무대
    session.commit()
    first = lambda: client.get("/api/zones/s1", params={"date": D}).json()["zones"][0]["ref"]
    assert first() == "theme:memory"  # 트로트는 추억 ZONE('추억의 테레비 극장') 에 듦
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
    items = [i for i in items if i["source"] == "live"]  # 영상·광고 칸은 test_zone_fill.py
    assert items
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
    # s1 샘플은 트로트를 가장 많이 봐서 주 주제 = 추억 → '추억>요리+여행' 이름 (copy.json ordered)
    assert (
        s["key"] == "food+memory+travel" and s["main"] == "memory" and s["copy_key"] == "memory>food+travel"
    )
    assert s["name"] == "기차 타고 먹던 삶은 달걀" and sum(s["shares"].values()) in (99, 100, 101)
    assert s["features"][:2] == [
        "AI 최애 모음 (좋아하는 가수·배우의 옛 방송 모아 보기)",
        "좋아하는 가수 공연 일정 내 폰으로 보내기 (예매는 추후 연동)",
    ]
    assert len(s["features"]) == 4  # 주 2개 + 부 주제마다 1개
    assert s["anchor"] == "식객 허영만의 백반기행" and s["anchor_from"] == "watched"
    assert s["bridge"] >= 1 and s["count"] >= 3


def test_no_suggestion_without_enough_taste(client):
    assert client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"] is None


def test_accept_mix_then_list_schedule_delete(client, session):
    foodie(session)
    r = client.post("/api/zones/s1/mix", json={"key": "food+memory+travel", "date": D})
    assert r.status_code == 201
    card = r.json()
    assert card["name"] == "기차 타고 먹던 삶은 달걀" and card["kind"] == "mix" and card["main"] == "memory"
    assert card["sub"] == "추억 + 요리 + 여행" and card["intro"].startswith(
        "추억의 노래와 옛 방송을 중심으로"
    )
    j = client.get("/api/zones/s1", params={"date": D}).json()
    assert j["zones"][0]["ref"] == card["ref"]
    s = j[
        "mix_suggestion"
    ]  # 더한 조합(과 그 일부)은 다시 안 권함. s1 샘플은 일일드라마도 즐겨 봐서 드라마 조합은 나올 수 있음
    assert s is None or not set(s["parts"]) <= {"food", "memory", "travel"}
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
    assert list(t["themes"]) == [
        th.key for th in themes.THEMES
    ]  # 11개 주제 (12/9 뉴스·드라마·예능·응원·운동·동물, 12/10 사랑)
    keys = mix.MIX_KEYS  # 조합 재료 10개 (뉴스 빼고)
    assert len(keys) == 10 and "news" not in keys
    combos = {mix.mix_key(c) for n in (2, 3) for c in combinations(keys, n)}
    assert set(t["mixes"]) == combos and len(combos) == 165  # 빠짐없이
    names = [v["name"] for v in t["mixes"].values()]
    assert len(set(names)) == len(names) and all(v["intro"] for v in t["mixes"].values())
    for th in themes.THEMES:  # 엔진 주제 이름 = 표 이름
        assert th.name == t["themes"][th.key]["name"] and th.short == t["themes"][th.key]["short"]
    assert all(mix.parts_of(k) for k in combos if set(k.split("+")) <= set(mix.MIX_KEYS))


def test_suggestion_uses_copy_intro(client, session):
    foodie(session)
    s = client.get("/api/zones/s1", params={"date": D}).json()["mix_suggestion"]
    assert s["intro"] == "추억의 노래와 옛 방송을 중심으로 요리 한 편과 여행 한 편을 곁들였어요."


def test_main_topic_by_share_changes_copy():
    """12/9 사용자: 같은 재료라도 비중 1위(주 주제)가 바뀌면 다른 이름·소개·기능 (여행6·요리2·추억2 ≠ 추억6·요리2·여행2)."""
    from app.zone import mix

    parts = ("food", "memory", "travel")
    a, sa = mix.ranked(parts, {"travel": 600, "food": 200, "memory": 200})
    b, _ = mix.ranked(parts, {"memory": 600, "food": 200, "travel": 200})
    assert (a, b) == ("travel", "memory") and round(sa["travel"], 2) == 0.6
    assert mix.default_name(parts, a) == "신혼여행 그 식당 아직 있을까"
    assert mix.default_name(parts, b) == "기차 타고 먹던 삶은 달걀"
    assert mix.intro_of(parts, a).startswith("여행 방송을 중심으로")
    assert mix.features_of(parts, a)[0] == "가고 싶은 곳 지도 (방송 속 장소를 지도에 저장)"
    # 드라마·예능·뉴스는 기능 없음(12/9 사용자) → 주 주제가 드라마면 부 주제 몫만
    assert mix.features_of(("drama", "food"), "drama") == ["방송 음식 이름·기본 재료 안내"]
    assert mix.theme_features("news") == [] and mix.theme_features("variety") == []
    assert (
        mix.default_name(parts) == mix.copy_table()["mixes"]["food+memory+travel"]["name"]
    )  # 주 주제 없으면 옛 표
    assert mix.ranked(("food", "travel"), {"food": 300, "travel": 300})[0] == "food"  # 같으면 정한 순서
    assert (
        mix.split_key("travel>food+memory") == ("travel", parts)
        and mix.main_of("travel>food+memory") == "travel"
    )


def test_add_mix_with_main_topic_key(client, session):
    foodie(session)
    r = client.post("/api/zones/s1/mix", json={"key": "travel>food+memory", "date": D})
    assert (
        r.status_code == 201
        and r.json()["name"] == "신혼여행 그 식당 아직 있을까"
        and r.json()["main"] == "travel"
    )
    assert r.json()["sub"] == "여행 + 요리 + 추억"


def test_ordered_copy_covers_every_main_and_subs():
    """주 주제 10개 × 부 주제(1개 9가지 + 2개 36가지) = 450가지, 이름 겹침 없음. 기능 표: 드라마·예능은 기능 없음."""
    from itertools import combinations

    from app.zone import mix

    t = mix.copy_table()
    want = {
        mix.copy_key(m, (m, *c))
        for m in mix.MIX_KEYS
        for n in (1, 2)
        for c in combinations([k for k in mix.MIX_KEYS if k != m], n)
    }
    assert set(t["ordered"]) == want and len(want) == 450
    names = [v["name"] for v in t["ordered"].values()]
    assert len(set(names)) == 450 and all(v["intro"] for v in t["ordered"].values())
    assert set(t["features"]) - {"_설명"} == {
        "food",
        "travel",
        "memory",
        "culture",
        "sports",
        "exercise",
        "animal",
    }  # 사랑은 숨김 ZONE, 기능 없음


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


# ── 시연용 대체 영상 (demo_video.py) ──


def test_api_zone_videos_gives_each_slot_a_distinct_same_genre_video(client):
    sched = client.get("/api/zones/s1/theme:food", params={"date": "2026-12-01"}).json()
    r = client.get("/api/zones/s1/theme:food/videos", params={"date": "2026-12-01"}).json()
    assert r["notice"] == "시연용 대체 영상 · 실제 방송 아님" and r["ref"] == "theme:food"
    assert [i["program_id"] for i in r["items"]] == [i["program_id"] for i in sched["items"]] and r["items"]
    live = [s["program_id"] for s in sched["items"] if s["source"] == "live"]
    assert all(
        i["video"] is None for i in r["items"] if i["program_id"] not in live
    )  # 영상·광고 칸엔 안 붙임
    vids = [i["video"] for i in r["items"] if i["program_id"] in live]
    assert all(v and v["zone"] == "food" and v["embed_url"] for v in vids)
    assert len({v["id"] for v in vids}) == min(
        len(vids), client.get("/api/zones/demo-videos?zone=food").json()["count"]
    )
    assert client.get("/api/zones/s1/theme:nope/videos").status_code == 404


# ── 이거 말고 딴 거 (service.other): 같은 시각 그 ZONE 의 다음 후보. 저장·학습 없음 ──


def _other(client, ref, at_, **q):
    r = client.get(f"/api/zones/s1/{ref}/other", params={"date": "2026-12-01", "at": at_.isoformat(), **q})
    assert r.status_code == 200, r.text
    return r.json()


def _airing(client, ref="theme:food"):
    """그 ZONE 편성에서 30분 넘는 첫 칸과 시작 10분 뒤 시각."""
    items = client.get(f"/api/zones/s1/{ref}", params={"date": "2026-12-01"}).json()["items"]
    cur = next(
        i
        for i in [x for x in items if x["source"] == "live"]
        if datetime.fromisoformat(i["end"]) - datetime.fromisoformat(i["start"]) > timedelta(minutes=30)
    )
    return cur, datetime.fromisoformat(cur["start"]) + timedelta(minutes=10), items


def test_other_gives_another_program_airing_now_in_the_zone_or_lg(client):
    cur, now, _ = _airing(client)
    seen, r = [cur["program_id"]], _other(client, "theme:food", now, program_id=cur["program_id"])
    for _ in range(30):  # 계속 "딴 거" → 실시간 후보가 떨어지면 LG 채널·VOD, 그것도 없으면 none
        assert r["status"] in ("switch", "lg", "none") and r["say"]
        if r["status"] == "none":
            assert r["item"] is None
            break
        it = r["item"]
        assert it["program_id"] not in seen and it["title"] != cur["title"]
        if r["status"] == "switch":
            assert it["kind"] == "pick" and "food" in it["themes"] and it["channel_number"] is not None
            assert datetime.fromisoformat(it["start"]) <= now < datetime.fromisoformat(it["end"])
            assert datetime.fromisoformat(it["end"]) - now >= timedelta(
                minutes=10
            )  # 곧 끝나는 방송으론 안 바꿈
        else:
            assert (
                it["kind"] == "lg"
                and it["channel_number"] is None
                and datetime.fromisoformat(it["start"]) == now
            )
        seen.append(it["program_id"])
        r = _other(client, "theme:food", now, program_id=cur["program_id"], exclude=seen[1:])
    else:
        raise AssertionError("끝이 없음")
    assert len(set(seen)) == len(seen)


def test_other_near_the_end_waits_for_next_zone_slot(client):
    refs = [f"theme:{k}" for k in ("food", "travel", "memory", "culture", "news", "drama", "variety")]
    ref, a, b = next(
        (ref, a, b)
        for ref in refs
        for a, b in pairwise([x for x in _airing(client, ref)[2] if x["source"] == "live"])
        if timedelta(0)
        <= datetime.fromisoformat(b["start"]) - datetime.fromisoformat(a["end"])
        <= timedelta(minutes=5)
    )
    end = datetime.fromisoformat(a["end"])
    r = _other(client, ref, end - timedelta(minutes=2), program_id=a["program_id"])
    assert r["status"] == "next" and r["item"]["program_id"] == b["program_id"] and "곧" in r["say"]
    assert r["left_min"] == 2
    early = _other(client, ref, end - timedelta(minutes=6), program_id=a["program_id"])
    assert early["status"] != "next"  # 아직 넉넉히 남았으면 기다리라 하지 않음


def test_other_saves_nothing_and_schedule_stays(client, session):
    from app.zone.models import ZoneSignal

    cur, now, items = _airing(client)
    logs = session.scalar(select(func.count()).select_from(WatchLog))
    _other(client, "theme:food", now, program_id=cur["program_id"])
    assert client.get("/api/zones/s1/theme:food", params={"date": "2026-12-01"}).json()["items"] == items
    assert session.scalar(select(func.count()).select_from(ZoneSignal)) == 0  # 싫어함으로 배우지 않음
    assert session.scalar(select(func.count()).select_from(WatchLog)) == logs


def test_other_carries_demo_video_and_bad_input(client):
    cur, now, _ = _airing(client)
    r = _other(client, "theme:food", now, program_id=cur["program_id"])
    if r["item"]:
        assert r["video"]["zone"] in r["item"]["themes"] or r["item"]["kind"] == "lg"
    assert client.get("/api/zones/s1/theme:food/other").status_code == 422  # at 필수
    assert client.get("/api/zones/s1/theme:nope/other", params={"at": now.isoformat()}).status_code == 404
