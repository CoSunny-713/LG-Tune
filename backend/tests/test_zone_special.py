"""ZONE 특화 기능 (D85, 11/30 회의) — 여행지 찜 · 요리 이름 · 관심 가수·장르 · 관심 종목과 맛보기 · ZONE 사이 이동.

원칙: 편성표 데이터에 있는 것만 답한다. 시연용으로 손으로 붙인 정보는 source=sample 로 표시한다. 없으면 "방송 정보에 없어요".
샘플 12/1: 여행 = 고향 한 바퀴(10:30 KBS1)·한국 기행 / 요리 = 시골 밥상(10:00 MBC)·요리 한 상·요리 비결 / 스포츠 2편.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.api.commands as commands_api
from app.api.schedules import get_session, open_session
from app.engine import config
from app.engine.agents import zone_special
from app.engine.agents.registry import category_agents
from app.engine.voice_parse import parse
from app.main import app

DAY = "2026-12-01"
BASE = "/api/schedules/s1"
HOME = "KBS1-20261201-1030"  # 고향 한 바퀴
FOOD = "MBC-20261201-1000"  # 시골 밥상 (재)
DEMO4 = {"cat:travel", "cat:cooking", "cat:music", "cat:sports"}


@pytest.fixture
def client(tmp_path):
    def s():
        yield from open_session(tmp_path / "zs.db")

    app.dependency_overrides[get_session] = s
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def say(client, text, at="10:40", **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": f"{DAY}T{at}:00", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def content(client, ref, at="09:00"):
    r = client.get(f"{BASE}/zones/my/{ref}/agent", params={"at": f"{DAY}T{at}:00"})
    assert r.status_code == 200, r.text
    return r.json()["content"]


def my_refs(client, at="09:00"):
    return [z["ref"] for z in client.get(f"{BASE}/zones/my", params={"at": f"{DAY}T{at}:00"}).json()["zones"]]


@pytest.fixture
def llm(monkeypatch):
    class Stub:
        calls = 0

        async def reply(self, system, messages):
            Stub.calls += 1
            return '{"known": true, "answer": "지어낸 답"}'

    monkeypatch.setattr(commands_api, "_llm", lambda: Stub())
    return Stub


def agent(key):
    return next(a for a in category_agents() if a.ref == f"cat:{key}")


def item(title, genres=(), cast=(), series="x"):
    return SimpleNamespace(
        title=title, series_key=series, genre=(genres or [""])[0], genres=list(genres), cast=list(cast)
    )


# ── 시연용 ZONE 4개 ──


def test_demo_shows_four_zones(client, monkeypatch):
    assert set(my_refs(client)) == DEMO4
    zones = client.get(f"{BASE}/agents", params={"at": f"{DAY}T09:00:00"}).json()["zones"]
    assert [z["ref"] for z in zones] == my_refs(client)  # 구조도와 나의 ZONE 목록이 같은 순서
    monkeypatch.setattr(config, "ZONE_DEMO_ONLY", None)  # 설정 한 줄로 되돌림
    assert len(my_refs(client)) == len(config.CATEGORY_ZONES)


# ── 방송에 붙는 정보 (tags): 데이터에 있는 것 vs 시연용 샘플 ──


def test_place_from_title_is_data():
    tags = zone_special.tags(item("스탠리 투치와 함께하는 이탈리아 여행", ["여행"]), agent("travel"))
    assert [(t.kind, t.name, t.source) for t in tags] == [("place", "이탈리아", "data")]
    assert tags[0].lat and tags[0].lng and tags[0].basis == "제목"
    assert (
        zone_special.tags(item("세계테마기행", ["여행"]), agent("travel")) == []
    )  # 제목에 없으면 지어내지 않음


def test_sport_from_title_and_genre_is_data():
    a = agent("sports")
    assert [
        t.name
        for t in zone_special.tags(item("[울산:전북] 하나은행 K리그1 2026 매치 리뷰", ["스포츠", "축구"]), a)
    ] == ["축구"]
    assert [t.name for t in zone_special.tags(item("휴온스 PBA 챔피언십 26-27", ["스포츠"]), a)] == ["당구"]
    assert zone_special.tags(item("스포츠 뉴스", ["스포츠"]), a) == []


def test_artist_is_cast_and_dish_is_never_guessed():
    tags = zone_special.tags(item("트로트 쇼", ["트로트"], ["송미란"]), agent("music"))
    assert ("artist", "송미란", "data") in [(t.kind, t.name, t.source) for t in tags]
    assert (
        zone_special.tags(item("최고의 요리비결", ["요리"]), agent("cooking")) == []
    )  # 요리 이름은 편성표에 없음


def test_sample_info_is_marked(client):
    pick = next(p for p in content(client, "cat:travel")["picks"] if p["title"] == "고향 한 바퀴")
    assert pick["tags"] == [
        {
            "kind": "place",
            "name": "통영",
            "source": "sample",
            "basis": "시연용 샘플",
            "lat": 34.8544,
            "lng": 128.4331,
        }
    ]


# ── 여행: 여행지 찜 (지도는 화면이 그림 — 이름·좌표만) ──


def test_save_place(client):
    r = say(client, "여기 찜해 줘", zone="cat:travel", program_id=HOME)
    assert r["kind"] == "save" and "통영" in r["reply"] and "샘플" in r["reply"]
    s = client.get(f"{BASE}/saved", params={"zone": "cat:travel"}).json()["items"][0]
    assert (
        s["title"] == "고향 한 바퀴" and s["tags"][0]["name"] == "통영" and s["tags"][0]["source"] == "sample"
    )
    r = say(client, "찜한 여행지 어디야?", at="10:41", zone="cat:travel")
    assert r["answer"]["known"] and "통영" in r["reply"] and r["answer"]["sample"] is True


def test_save_without_place_says_so(client, monkeypatch):
    monkeypatch.setattr(zone_special, "DEMO_INFO", {})
    r = say(client, "여기 찜해 줘", zone="cat:travel", program_id=HOME)
    assert "여행지" in r["reply"] and "방송 정보에 없" in r["reply"]  # 방송만 찜, 여행지는 없다고 말함
    assert client.get(f"{BASE}/saved").json()["items"][0]["tags"] == []


def test_ask_place(client, llm, monkeypatch):
    r = say(client, "여기 어디야?", zone="cat:travel", program_id=HOME)
    a = r["answer"]
    assert (
        a["known"] and "통영" in r["reply"] and a["sample"] is True and a["sources"] == ["시연용 샘플 정보"]
    )
    monkeypatch.setattr(zone_special, "DEMO_INFO", {})
    r = say(client, "여기 어디야?", zone="cat:travel", program_id=HOME)
    assert (
        r["answer"]["known"] is False
        and "방송 정보에 없어요" in r["reply"]
        and r["answer"]["sample"] is False
    )
    assert llm.calls == 0  # 없으면 없다고 — LLM 에 묻지 않음


# ── 요리: 요리 이름까지. 레시피는 데이터가 없음 ──


def test_dish_name_and_no_recipe(client, llm):
    r = say(client, "이거 무슨 요리야?", at="10:10", zone="cat:cooking", program_id=FOOD)
    assert r["answer"]["known"] and "된장찌개" in r["reply"] and r["answer"]["sample"] is True
    r = say(client, "레시피 알려 줘", at="10:11", zone="cat:cooking", program_id=FOOD)
    assert r["answer"]["known"] is False and "방송 정보에 없어요" in r["reply"]
    assert llm.calls == 0


# ── 음악: 관심 가수·장르 ──


def test_music_interests_from_own_logs(client):
    ints = content(client, "cat:music")["interests"]
    assert ints and all(x["minutes"] > 0 and x["source"] == "data" for x in ints)
    assert {x["kind"] for x in ints} <= {"artist", "genre"}
    assert "트로트" in [x["name"] for x in ints]
    assert ints == sorted(ints, key=lambda x: -x["minutes"])


# ── 스포츠: 관심 종목 + 안 본 종목 하나 맛보기 ──


def test_sports_taster_is_unseen_sport(client):
    c = content(client, "cat:sports")
    seen = {x["name"] for x in c["interests"]}
    e = c["explore"]
    assert e is not None and e["tags"][0]["kind"] == "sport" and e["tags"][0]["name"] not in seen
    assert "안 보신" in e["why"] and e["say"].endswith("틀어 줘")


def test_no_taster_when_nothing_new(client):
    assert content(client, "cat:cooking", at="23:00")["explore"] is None  # 남은 방송이 없으면 맛보기도 없음


# ── ZONE 사이 이동 (채널 돌리듯) ──


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("다음 존", "zone"),
        ("이전 ZONE 으로", "zone"),
        ("여행 ZONE 틀어 줘", "zone"),
        ("요리존 보여 줘", "zone"),
        ("스포츠 존으로 가 줘", "zone"),
        ("가요무대 틀어 줘", "play"),
        ("다음 거 틀어 줘", "skip_today"),
        ("여행 방송 뭐 있어?", "question"),
    ],
)
def test_parse_zone_move(text, kind):
    assert parse(text).kind == kind


def test_zone_next_prev_follow_my_zone_order(client):
    refs = my_refs(client, at="10:40")
    r = say(client, "다음 존", zone=refs[0])
    m = r["zone_move"]
    assert r["kind"] == "zone" and m["ref"] == refs[1] and (m["position"], m["total"]) == (2, len(refs))
    assert (
        say(client, "이전 존", zone=refs[0])["zone_move"]["ref"] == refs[-1]
    )  # 처음에서 이전 = 맨 끝 (채널처럼 돎)
    assert say(client, "다음 존")["zone_move"]["ref"] == refs[0]  # ZONE 밖에서 = 첫 ZONE
    assert "필수규칙:통과" in r["steps"] and "zone_schedule" in r["agent_layers"]


def test_zone_by_name_gives_schedule(client):
    r = say(client, "여행 ZONE 틀어 줘")
    m = r["zone_move"]
    assert m["ref"] == "cat:travel" and m["name"] == "여행 ZONE 에이전트" and r["switch"] is None
    direct = client.get(f"{BASE}/zones/my/cat:travel/schedule", params={"at": f"{DAY}T10:40:00"}).json()
    assert m["schedule"] == direct
    assert m["now"]["program_id"] == HOME and "고향 한 바퀴" in r["reply"]
    assert r["schedule"] is None  # 하루표는 안 바뀜


def test_zone_unknown_name_asks_back(client):
    r = say(client, "게임 ZONE 틀어 줘")
    assert r["zone_move"] is None and "여행" in r["reply"] and "?" in r["reply"]


def test_zone_nav_rest_matches_voice(client):
    refs = my_refs(client, at="10:40")
    at = {"at": f"{DAY}T10:40:00"}
    r = client.get(f"{BASE}/zones/nav", params={**at, "from": refs[1], "dir": "next"})
    assert r.status_code == 200 and r.json()["ref"] == refs[2]
    assert client.get(f"{BASE}/zones/nav", params=at).json()["ref"] == refs[0]
    assert client.get(f"{BASE}/zones/nav", params={**at, "from": "cat:nope"}).status_code == 404
