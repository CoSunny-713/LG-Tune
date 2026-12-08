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
NAV = [
    "recommend",
    "cat:cooking",
    "cat:travel",
    "cat:memory",
    "cat:music",
    "cat:sports",
]  # config.ZONE_NAV_ORDER
DEMO4 = {"cat:travel", "cat:cooking", "cat:memory", "cat:music", "cat:sports"}  # 4개 + 추억 (D97)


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
    assert [z["ref"] for z in zones] == NAV[1:]  # 구조도는 ZONE 이동과 같은 고정 순서 (D86)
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
    ] == ["축구", "울산", "전북"]  # 팀은 제목의 [팀:팀] 표기에서 (D86)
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
    assert r["kind"] == "save" and "통영으로 적어 뒀어요" in r["reply"]
    assert (
        "샘플" not in r["reply"] and r["sample"] is True and r["sample_note"]
    )  # 말에는 없고 표시용 칸으로만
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
    assert llm.calls == 0  # 요리 이름은 편성표·샘플에서. 레시피(일반 요리법)는 test_zone_feature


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


def test_zone_next_prev_fixed_order_with_recommend(client):
    """채널 ▲▼처럼 순서가 매번 같음 (D86·D97): 추천 → 요리 → 여행 → 추억 → 음악 → 스포츠 → 추천. 취향 순(zones/my)과 무관."""
    here, seen = None, []
    for _ in NAV:
        r = say(client, "다음 존", **({"zone": here} if here else {}))
        here = r["zone_move"]["ref"]
        seen.append(here)
        if here == "recommend":
            break
    assert seen == NAV[1:] + ["recommend"]
    m = r["zone_move"]
    assert m["kind"] == "recommend" and m["zone_name"] == "추천" and m["card_path"] is None
    assert (m["position"], m["total"]) == (1, 6) and r["reply"].startswith("추천 편성표예요.")
    assert m["schedule"] == client.get(BASE, params={"date": DAY}).json()  # 종합 하루표 그대로
    assert r["agent_layers"] == ["main", "recommend"] and r["schedule"] is None
    r = say(client, "이전 존")  # ZONE 밖 = 추천에 있는 것 → 이전은 맨 끝
    assert r["zone_move"]["ref"] == "cat:sports" and "zone_schedule" in r["agent_layers"]
    assert "필수규칙:통과" in r["steps"]


def test_zone_nav_order_is_config(client, monkeypatch):
    monkeypatch.setattr(config, "ZONE_NAV_ORDER", ("music", "recommend", "sports"))
    at = {"at": f"{DAY}T10:40:00"}
    order, here = [], "cat:music"
    for _ in range(6):
        here = client.get(f"{BASE}/zones/nav", params={**at, "from": here}).json()["ref"]
        order.append(here)
    assert order == [
        "recommend",
        "cat:sports",
        "cat:travel",
        "cat:cooking",
        "cat:memory",
        "cat:music",
    ]  # 설정에 없는 ZONE 은 뒤에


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
    at = {"at": f"{DAY}T10:40:00"}
    r = client.get(f"{BASE}/zones/nav", params={**at, "from": "cat:cooking", "dir": "next"})
    assert r.status_code == 200 and r.json()["ref"] == "cat:travel"
    assert client.get(f"{BASE}/zones/nav", params=at).json()["ref"] == "cat:cooking"  # 추천에서 다음
    back = client.get(f"{BASE}/zones/nav", params={**at, "from": "cat:cooking", "dir": "prev"}).json()
    assert back["ref"] == "recommend" and back["kind"] == "recommend"
    assert client.get(f"{BASE}/zones/nav", params={**at, "from": "recommend"}).json()["ref"] == "cat:cooking"
    assert client.get(f"{BASE}/zones/nav", params={**at, "from": "cat:nope"}).status_code == 404
