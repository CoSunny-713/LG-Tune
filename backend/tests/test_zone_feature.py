"""ZONE 마다 AI 콘텐츠 카드 한 장 (D86, 사용자 11/30) — 여행 지도 북마크 · 스포츠 좋아하는 팀 경기 일정 · 요리 일반 요리법 · 음악 모아 보기.

원칙: 방송에 나온 것처럼 말하지 않는다. LLM 은 요리법 한 곳뿐이고 '일반 요리법'으로 표시한다. 건강·식단 조언 없음. 경기 결과 없음.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.api.commands as commands_api
from app.api.schedules import get_session, open_session
from app.contracts.rest import SavedItem, ZoneTag
from app.engine import config, zone_fav
from app.engine.agents import zone_feature, zone_special
from app.engine.agents.registry import category_agents
from app.engine.reason import ieyo
from app.main import app
from app.models.db import Program

DAY = "2026-12-01"
BASE = "/api/schedules/s1"
HOME = "KBS1-20261201-1030"  # 고향 한 바퀴 (시연 샘플 여행지 = 통영)
FOOD = "MBC-20261201-1000"  # 시골 밥상 (시연 샘플 요리 = 된장찌개)
GOOD = '{"known": true, "ingredients": ["된장 2큰술", "두부 반 모", "애호박 반 개"], "steps": ["물에 된장을 풀어 끓여요.", "두부와 애호박을 넣고 5분 더 끓여요."]}'


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "zf.db"


@pytest.fixture
def client(db_path):
    def s():
        yield from open_session(db_path)

    app.dependency_overrides[get_session] = s
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


@pytest.fixture
def llm(monkeypatch):
    def make(raw):
        class Stub:
            calls = 0
            system = ""
            asked = ""

            async def reply(self, system, messages):
                Stub.calls += 1
                Stub.system, Stub.asked = system, messages[0].text
                return raw

        monkeypatch.setattr(commands_api, "_llm", lambda: Stub())
        return Stub

    return make


@pytest.fixture
def no_demo(monkeypatch):
    """시연용 방송 없이 (직접 넣은 경기만으로 계산을 확인하는 테스트용)."""
    monkeypatch.setattr(config, "ZONE_DEMO_EXTRAS", False)


def say(client, text, at="10:10", **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": f"{DAY}T{at}:00", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def content(client, ref, at="09:00"):
    r = client.get(f"{BASE}/zones/my/{ref}/agent", params={"at": f"{DAY}T{at}:00"})
    assert r.status_code == 200, r.text
    return r.json()["content"]


def add_games(db_path):
    """실제 편성표처럼 제목에 [팀:팀]이 있는 경기 3편을 넣음 (같은 시각에 겹치는 두 경기 + 내일 경기)."""
    for s in open_session(db_path):
        ch = s.get(Program, HOME).channel_id
        for pid, title, day, hour in [
            ("G1", "[한화:LG] 2026 KBO리그", 1, 19),
            ("G2", "[두산:롯데] 2026 KBO리그", 1, 19),
            ("G3", "[한화:두산] 2026 KBO리그", 2, 19),
            ("G4", "[한화:LG] 2026 KBO리그 하이라이트", 2, 21),
        ]:
            s.add(
                Program(
                    id=pid,
                    channel_id=ch if pid != "G2" else "KBS2",
                    title=title,
                    series_key=f"kbo-{pid}",
                    genre="스포츠",
                    genres=["스포츠", "야구"],
                    start=datetime(2026, 12, day, hour),
                    end=datetime(2026, 12, day, hour + 2),
                    cast=[],
                    is_new=True,
                    is_live=pid != "G4",
                )
            )
        s.commit()


# ── 팀 이름은 제목에서만 ──


def test_teams_come_only_from_title_brackets():
    assert zone_fav.teams_of("[BNK 썸:삼성생명] KB스타뱅킹 2026-2027 여자프로농구") == ["BNK 썸", "삼성생명"]
    assert zone_fav.teams_of("스포타임 야구랭킹쇼") == []
    assert zone_fav.teams_of("[손흥민] 스포타임 풋볼 스페셜") == []  # 한 사람 이름은 팀이 아님


def test_team_name_spacing_does_not_matter():
    p = SimpleNamespace(
        title="[BNK썸:삼성생명] 여자프로농구 하이라이트", genre="스포츠", genres=["스포츠", "농구"]
    )
    assert [m[:2] for m in zone_fav.hits(p, [("team", "BNK 썸")])] == [("team", "BNK썸")]
    assert zone_fav.form_of(p) == "highlight"


# ── 스포츠: 좋아하는 종목·팀 ──


def test_favorite_team_gets_into_zone_schedule_and_upcoming(client, db_path, no_demo):
    add_games(db_path)
    at = {"at": f"{DAY}T18:00:00"}
    before = client.get(f"{BASE}/zones/my/cat:sports/schedule", params=at).json()["items"]
    r = client.put(
        f"{BASE}/zones/my/cat:sports/favorites", params=at, json={"items": [{"kind": "team", "name": "한화"}]}
    )
    assert r.status_code == 200, r.text
    fav = r.json()
    assert fav["basis"] == "chosen" and fav["items"] == [{"kind": "team", "name": "한화"}]
    ups = fav["upcoming"]
    assert [u["program_id"] for u in ups] == ["G1", "G3", "G4"]  # 두산:롯데(G2)는 한화 경기가 아님
    assert [u["form"] for u in ups] == ["game", "game", "highlight"] and ups[0]["live"] is True
    assert ups[0]["when"] == "오늘 19:00" and ups[1]["when"] == "내일 19:00"
    assert ups[0]["in_zone_schedule"] is True and "한화" in fav["text"]
    after = client.get(f"{BASE}/zones/my/cat:sports/schedule", params=at).json()["items"]
    ids = [x["program_id"] for x in after]
    assert "G1" in ids and "G2" not in ids  # 같은 시각이면 좋아하는 팀 경기가 이김
    assert next(x for x in after if x["program_id"] == "G1")["reason"] == "좋아한다고 정하신 한화 방송이에요"
    assert before != after or "G1" in [x["program_id"] for x in before]


def test_favorites_do_not_change_day_schedule(client, db_path, no_demo):
    add_games(db_path)
    day = client.get(BASE, params={"date": DAY}).json()["items"]
    client.put(
        f"{BASE}/zones/my/cat:sports/favorites",
        params={"at": f"{DAY}T09:00:00"},
        json={"items": [{"kind": "team", "name": "한화"}, {"kind": "sport", "name": "야구"}]},
    )
    assert client.get(BASE, params={"date": DAY}).json()["items"] == day


def test_favorite_options_are_what_the_schedule_has(client, db_path, no_demo):
    add_games(db_path)
    fav = client.get(f"{BASE}/zones/my/cat:sports/favorites", params={"at": f"{DAY}T09:00:00"}).json()
    assert fav["kinds"] == ["sport", "team"] and fav["items"] == []
    names = {(o["kind"], o["name"]) for o in fav["options"]}
    assert {("sport", "야구"), ("team", "한화"), ("team", "LG"), ("team", "두산"), ("team", "롯데")} <= names
    assert next(o for o in fav["options"] if o["name"] == "한화")["programs"] == 3


def test_favorites_wrong_kind_and_wrong_zone(client):
    at = {"at": f"{DAY}T09:00:00"}
    bad = client.put(
        f"{BASE}/zones/my/cat:sports/favorites",
        params=at,
        json={"items": [{"kind": "artist", "name": "송미란"}]},
    )
    assert bad.status_code == 422
    assert client.get(f"{BASE}/zones/my/cat:travel/favorites", params=at).status_code == 404
    six = [{"kind": "team", "name": f"팀{n}"} for n in range(6)]
    assert (
        client.put(f"{BASE}/zones/my/cat:sports/favorites", params=at, json={"items": six}).status_code == 422
    )


def test_next_game_by_voice_and_no_results(client, db_path, no_demo, llm):
    add_games(db_path)
    stub = llm('{"known": true, "answer": "한화가 3대 2로 이겼어요"}')
    client.put(
        f"{BASE}/zones/my/cat:sports/favorites",
        params={"at": f"{DAY}T18:00:00"},
        json={"items": [{"kind": "team", "name": "한화"}]},
    )
    r = say(client, "다음 경기 언제야?", at="18:00", zone="cat:sports")
    assert "한화" in r["reply"] and "오늘 19:00" in r["reply"] and r["answer"]["via"] == "data"
    r = say(client, "한화 이겼어?", at="18:00", zone="cat:sports")
    assert "방송 정보에 없어요" in r["reply"] and stub.calls == 0  # 경기 결과는 범위 밖, LLM 에도 안 보냄


def test_ask_sport_by_name_without_choosing(client, db_path, no_demo):
    """'야구 언제 해?' — 좋아하는 것을 안 정했어도 편성표에 있는 종목·팀 이름이면 그 방송을 답함."""
    add_games(db_path)
    r = say(client, "야구 언제 해?", at="18:00", zone="cat:sports")
    assert r["answer"]["known"] is True and r["answer"]["via"] == "data"
    assert r["reply"].startswith("야구 경기·방송은 오늘 ") and "편 있어요" in r["reply"]
    r = say(client, "두산 경기 언제야?", at="18:00", zone="cat:sports")
    assert "두산" in r["reply"] and "[두산:롯데]" in r["reply"]


def test_next_in_zone_follows_zone_schedule(client):
    """ZONE 안의 '다음 방송 뭐야?'는 종합 하루표가 아니라 그 ZONE 편성 기준."""
    at = "09:00"
    plan = client.get(f"{BASE}/zones/my/cat:cooking/schedule", params={"at": f"{DAY}T{at}:00"}).json()[
        "items"
    ]
    nxt = next(x for x in plan if x["start"] > f"{DAY}T{at}:00")
    r = say(client, "다음 요리 방송 뭐야?", at=at, zone="cat:cooking")
    assert nxt["title"] in r["reply"] and r["answer"]["sources"] == ["요리 ZONE 편성표"]
    assert r["reply"].startswith("요리 ZONE의 다음 방송은")


# ── 음악: 좋아하는 가수 방송 모아 보기 ──


def test_music_collection_falls_back_to_watch_history(client):
    c = content(client, "cat:music")
    assert c["card"]["kind"] == "collection" and c["card"]["uses_llm"] is False
    fav = c["favorites"]
    assert fav["basis"] == "watch" and fav["items"] == [] and fav["upcoming"]
    assert fav["text"].startswith("많이 보신 ")


def test_music_favorite_artist(client):
    at = {"at": f"{DAY}T09:00:00"}
    opts = client.get(f"{BASE}/zones/my/cat:music/favorites", params=at).json()["options"]
    artist = next(o for o in opts if o["kind"] == "artist")
    r = client.put(
        f"{BASE}/zones/my/cat:music/favorites",
        params=at,
        json={"items": [{"kind": "artist", "name": artist["name"]}]},
    ).json()
    assert r["basis"] == "chosen" and len(r["upcoming"]) >= 1
    assert all(artist["name"] in [m["name"] for m in u["matched"]] for u in r["upcoming"])
    assert next(o for o in r["options"] if o["name"] == artist["name"])["chosen"] is True


# ── 여행: 찜한 여행지 지도 ──


def test_saved_places_for_map(client):
    assert client.get(f"{BASE}/saved/places").json() == {
        "senior_id": "s1",
        "places": [],
        "bounds": None,
        "without_place": [],
    }
    say(client, "여기 찜해 줘", at="10:40", zone="cat:travel", program_id=HOME)
    r = client.get(f"{BASE}/saved/places").json()
    (place,) = r["places"]
    assert place["name"] == "통영" and place["source"] == "sample" and place["count"] == 1
    assert place["lat"] and place["lng"] and place["saved"][0]["program_id"] == HOME
    assert r["bounds"]["south"] == r["bounds"]["north"] == place["lat"]
    card = content(client, "cat:travel")["card"]
    assert card["kind"] == "map" and card["path"] == f"{BASE}/saved/places" and "1곳" in card["text"]


def test_place_grouping_and_unknown_place():
    def item(n, tags, zone="cat:travel"):
        return SavedItem(
            id=n, what="program", zone=zone, text="찜", tags=tags, saved_at=datetime(2026, 12, 1)
        )

    def tag(name, source, lat=1.0, lng=2.0):
        return ZoneTag(kind="place", name=name, source=source, lat=lat, lng=lng)

    r = zone_feature.places(
        "s1",
        [
            item(3, [tag("통영", "sample")]),
            item(2, []),
            item(1, [tag("통영", "data"), tag("부산", "data", 5.0, 6.0)]),
            item(0, [], zone="cat:music"),
        ],
    )
    assert [(p.name, p.count, p.source) for p in r.places] == [("통영", 2, "data"), ("부산", 1, "data")]
    assert (r.bounds.south, r.bounds.north, r.bounds.west, r.bounds.east) == (1.0, 5.0, 2.0, 6.0)
    assert [x.id for x in r.without_place] == [2]  # 여행 ZONE 에 찜했지만 여행지를 모르는 방송만


# ── 요리: 일반 요리법 ──


def test_recipe_is_general_and_says_so(client, llm):
    stub = llm(GOOD)
    r = say(client, "된장찌개 만드는 법 알려 줘", zone="cat:cooking")
    a = r["answer"]
    assert stub.calls == 1 and stub.asked == "요리 이름: 된장찌개"
    assert a["via"] == "general" and a["known"] is True and a["sample"] is False
    assert a["sources"] == ["일반 요리법 (AI 작성, 방송 내용 아님)"]
    assert a["recipe"]["dish"] == "된장찌개" and a["recipe"]["dish_source"] == "said"
    assert a["recipe"]["source"] == "general" and "방송에 나온 레시피가 아니" in a["recipe"]["notice"]
    assert len(a["recipe"]["ingredients"]) == 3 and len(a["recipe"]["steps"]) == 2
    assert r["reply"].startswith("방송에 나온 레시피는 아니고, 일반적인 된장찌개 요리법이에요.")
    assert "방송" in stub.system and "건강" in stub.system  # 방송 언급·건강 조언 금지를 지시함
    assert "답:LLM(답함)" in r["steps"] and r["agent"] == "요리 ZONE 에이전트"


def test_recipe_uses_dish_of_current_program_marked_sample(client, llm):
    stub = llm(GOOD)
    r = say(client, "레시피 알려 줘", zone="cat:cooking", program_id=FOOD)
    assert stub.asked == "요리 이름: 된장찌개"
    assert r["answer"]["sample"] is True and r["answer"]["recipe"]["dish_source"] == "sample"
    assert "샘플" not in r["reply"] and "방송에 나온 레시피는 아니고" in r["reply"]
    assert r["sample"] is True and r["answer"]["sample_note"] == "요리 이름은 시연용 예시 정보예요."


def test_recipe_without_dish_name_asks_and_skips_llm(client, llm):
    stub = llm(GOOD)
    r = say(client, "레시피 알려 줘", at="06:30", zone="cat:cooking")
    assert stub.calls == 0 and r["answer"]["known"] is False
    assert "방송 정보에 없어요" in r["reply"] and "요리 이름" in r["reply"]


def test_recipe_no_health_advice(client, llm):
    stub = llm(GOOD)
    r = say(client, "당뇨에 좋은 된장찌개 레시피 알려 줘", zone="cat:cooking")
    assert stub.calls == 0 and r["answer"]["via"] == "none" and "건강" in r["reply"]
    bad = llm('{"known": true, "ingredients": ["된장"], "steps": ["혈압에 좋으니 많이 드세요."]}')
    r = say(client, "된장찌개 만드는 법 알려 줘", zone="cat:cooking")
    assert bad.calls == 1 and r["answer"]["known"] is False and r["answer"]["recipe"] is None


@pytest.mark.parametrize(
    "raw", ['{"known": false}', "모르겠어요", '{"known": true, "ingredients": [], "steps": []}']
)
def test_recipe_bad_llm_answer_stays_honest(client, llm, raw):
    llm(raw)
    r = say(client, "된장찌개 만드는 법 알려 줘", zone="cat:cooking")
    assert r["answer"]["known"] is False and r["answer"]["recipe"] is None
    assert "방송 정보에 없어요" in r["reply"]


def test_recipe_without_llm_stays_honest(client):
    r = say(client, "된장찌개 만드는 법 알려 줘", zone="cat:cooking")  # test 프로필 = LLM 없음
    assert r["answer"]["known"] is False and "방송 정보에 없어요" in r["reply"]


def test_recipe_only_in_cooking_zone(client, llm):
    stub = llm(GOOD)
    r = say(client, "가는 길 알려 줘", at="10:40", zone="cat:travel", program_id=HOME)
    assert stub.calls == 0 and "방송 정보에 없어요" in r["reply"]
    assert content(client, "cat:cooking")["card"] == {
        "kind": "recipe",
        "title": "요리법 물어보기",
        "text": "요리 이름을 말씀하시면 일반 요리법을 알려 드려요. 방송에 나온 레시피가 아니라 일반 요리법이에요.",
        "path": None,
        "say": "된장찌개 만드는 법 알려 줘",
        "uses_llm": True,
    }


@pytest.mark.parametrize(
    ("text", "dish"),
    [
        ("된장찌개 레시피 알려 줘", "된장찌개"),
        ("잡채는 어떻게 만들어?", "잡채"),
        ("김치전 재료 뭐야", "김치전"),
        ("이거 레시피 좀 알려 줘", ""),
        ("레시피", ""),
    ],
)
def test_dish_said(text, dish):
    assert zone_feature.dish_said(text) == dish


# ── 시연용으로 덧붙인 방송 (zone_demo_programs.json) ──

MOCK_AT = {"at": f"{DAY}T17:40:00"}  # 시연 mock 기준 시각


def test_demo_programs_do_not_change_day_schedule(client, tmp_path, monkeypatch):
    """시연용 방송을 넣어도 12/1 종합 하루표는 그대로 (ZONE 특화 기능만 보이게 하는 용도)."""
    with_demo = {
        sid: client.get(f"/api/schedules/{sid}", params={"date": DAY}).json() for sid in ("s1", "s2", "s3")
    }
    monkeypatch.setattr(config, "ZONE_DEMO_EXTRAS", False)

    def plain():
        yield from open_session(tmp_path / "plain.db")

    app.dependency_overrides[get_session] = plain
    for sid, body in with_demo.items():
        assert client.get(f"/api/schedules/{sid}", params={"date": DAY}).json() == body
    fav = client.get(f"{BASE}/zones/my/cat:sports/favorites", params=MOCK_AT).json()
    assert not [o for o in fav["options"] if o["kind"] == "team"]  # 끄면 팀 보기가 없음 (원래 샘플)


def test_demo_games_show_team_options_marked_sample(client):
    fav = client.get(f"{BASE}/zones/my/cat:sports/favorites", params=MOCK_AT).json()
    teams = [o for o in fav["options"] if o["kind"] == "team"]
    assert len(teams) >= 6 and all(o["source"] == "sample" for o in teams)
    r = client.put(
        f"{BASE}/zones/my/cat:sports/favorites",
        params=MOCK_AT,
        json={"items": [{"kind": "team", "name": "KIA"}]},
    ).json()
    ups = r["upcoming"]
    assert [u["when"] for u in ups] == ["오늘 18:00", "오늘 22:00", "모레 19:00"]
    assert [u["form"] for u in ups] == ["game", "highlight", "game"] and ups[0][
        "live"
    ] is False  # 비시즌이라 다시 보기
    assert "KBO" in ups[0]["title"] and all(m["source"] == "sample" for u in ups for m in u["matched"])
    assert ups[0]["in_zone_schedule"] is True
    spoken = say(client, "한화 경기 언제야?", at="17:40", zone="cat:sports")
    assert spoken["answer"]["sample"] is True and spoken["sample_note"] and "샘플" not in spoken["reply"]


def test_demo_music_choices_give_different_results(client):
    def pick(kind, name):
        r = client.put(
            f"{BASE}/zones/my/cat:music/favorites",
            params=MOCK_AT,
            json={"items": [{"kind": kind, "name": name}]},
        )
        assert r.status_code == 200, r.text
        return [u["program_id"] for u in r.json()["upcoming"]]

    results = {
        n: pick(k, n)
        for k, n in [("artist", "송미란"), ("artist", "김태호"), ("genre", "클래식"), ("genre", "가요")]
    }
    assert all(results.values())
    assert len({tuple(v) for v in results.values()}) == 4  # 고르는 것마다 결과가 다름
    assert results["클래식"] == ["MUSIC1-20261202-1900"]


def test_demo_programs_replace_older_demo_set(db_path):
    """예전 시연용 방송이 든 DB 를 다시 열면 지금 파일 것으로 바뀜 (DB 를 새로 안 만들어도 됨)."""
    for s in open_session(db_path):
        s.get(Program, "SPO1-20261201-1800").title = "[현대캐피탈:대한항공] 예전 시연 방송"
        s.commit()
    for s in open_session(db_path):
        assert "KBO" in s.get(Program, "SPO1-20261201-1800").title
        assert zone_fav.add_demo_programs(s) == 0  # 같으면 다시 안 넣음


# ── 안 골라도 채워지는 카드 (사용자 12/1: 평소엔 선호 기준, 생중계는 특별한 대회가 있을 때만 끼워 넣음) ──


def prog(title, live=False, genres=("스포츠",), key="x"):
    return SimpleNamespace(
        title=title, is_live=live, genre=genres[0], genres=list(genres), series_key=key, cast=[]
    )


def test_fill_order_tiers():
    a = next(x for x in category_agents() if x.ref == "cat:sports")
    watch = [("sport", "야구")]
    tier = lambda p: zone_feature._tier(p, a, watch)[:2]
    # 많이 보는 종목의 특별한 대회 생중계가 맨 앞, 잘 안 보는 종목의 대회는 많이 본 것 뒤
    assert tier(prog("2026 WBC [한국:일본]", live=True, genres=("스포츠", "야구"))) == (0, "event")
    assert tier(prog("[KIA:한화] KBO리그", live=True, genres=("스포츠", "야구"))) == (1, "watch")
    assert tier(prog("[KIA:한화] KBO리그 다시 보기", genres=("스포츠", "야구"))) == (1, "watch")
    assert tier(prog("2026 북중미 월드컵 [한국:멕시코]", live=True, genres=("스포츠", "축구"))) == (
        2,
        "event",
    )
    assert tier(prog("축구 국가대표 평가전 [한국:일본]", live=True, genres=("스포츠", "축구"))) == (
        2,
        "event",
    )
    # 생중계라는 이유만으로는 앞세우지 않음. 대회 이름이 있어도 생중계가 아니면 보통 방송
    assert tier(prog("[우리은행:신한은행] 여자프로농구", live=True, genres=("스포츠", "농구"))) == (3, "zone")
    assert tier(prog("2026 북중미 월드컵 하이라이트", genres=("스포츠", "축구"))) == (3, "zone")
    assert tier(prog("스포츠 뉴스")) == (3, "zone")
    music = next(x for x in category_agents() if x.ref == "cat:music")
    assert (
        zone_feature._tier(prog("올림픽 기념 음악회", live=True, genres=("클래식",)), music, [])[1] == "zone"
    )


def test_sports_card_is_filled_without_choosing(client):
    """스포츠를 본 기록이 없는 분(s1): 정규 경기 → 하이라이트 순으로 이른 것부터. 생중계라고 앞세우지 않음."""
    fav = content(client, "cat:sports", at="17:40")["favorites"]
    assert fav["items"] == [] and len(fav["upcoming"]) == 5  # 아무것도 안 골라도 채워짐
    assert fav["basis"] == "zone" and "생중계" not in fav["text"]
    ups = fav["upcoming"]
    assert ups[0]["lead"] and ups[0]["form"] == "game" and ups[0]["title"] in fav["text"]
    assert ups[0]["start"] == min(u["start"] for u in ups if u["form"] == "game")  # 가장 이른 경기
    assert all(u["form"] == "game" and u["why"] == "zone" for u in ups)  # 경기가 5편 넘게 있으면 경기만
    assert [u["start"] for u in ups[1:]] == sorted(u["start"] for u in ups[1:])  # 나머지는 시각 순
    assert all(u["sample"] for u in ups if u["channel_id"] == "SPO1")


def add_event(db_path, pid, title, genre, hour, day=2):
    for s in open_session(db_path):
        s.add(
            Program(
                id=pid,
                channel_id="SPO1",
                title=title,
                series_key=f"event-{pid}",
                genre="스포츠",
                genres=["스포츠", genre],
                start=datetime(2026, 12, day, hour),
                end=datetime(2026, 12, day, hour + 2),
                cast=[],
                is_new=True,
                is_live=True,
            )
        )
        s.commit()


def fav_of(client, sid):
    return client.get(f"/api/schedules/{sid}/zones/my/cat:sports/favorites", params=MOCK_AT).json()


def test_special_event_is_slotted_in_by_preference(client, db_path):
    """특별한 대회 생중계: 그 종목을 많이 보는 분은 맨 앞, 다른 종목을 보는 분은 한 편만 뒤쪽에, 기록 없는 분은 맨 앞."""
    assert not any(u["why"] == "event" for u in fav_of(client, "demo1")["upcoming"])  # 대회가 없으면 없음
    add_event(db_path, "EV1", "2026 북중미 월드컵 [한국:멕시코]", "축구", 4)
    d = fav_of(client, "demo1")  # 야구를 보는 분
    assert d["basis"] == "watch" and d["upcoming"][0]["why"] == "watch"
    assert [u["program_id"] for u in d["upcoming"] if u["why"] == "event"] == ["EV1"] and len(
        d["upcoming"]
    ) == 5
    s = fav_of(client, "s1")  # 스포츠 기록이 없는 분
    assert s["basis"] == "event" and s["upcoming"][0]["program_id"] == "EV1" and "큰 대회" in s["text"]
    add_event(db_path, "EV2", "2026 WBC [한국:일본]", "야구", 12)
    d = fav_of(client, "demo1")
    assert d["basis"] == "event" and d["upcoming"][0]["program_id"] == "EV2"
    assert d["upcoming"][0]["why_text"] == "큰 대회 생중계" and d["upcoming"][0]["title"] in d["text"]


def test_special_event_gets_into_zone_schedule(client, db_path):
    at = {"at": f"{DAY}T17:40:00"}
    before = client.get("/api/schedules/s1/zones/my/cat:sports/schedule", params=at).json()["items"]
    assert not any("큰 대회" in x["reason"] for x in before)
    add_event(db_path, "EV3", "축구 국가대표 평가전 [한국:일본]", "축구", 18, day=1)
    items = client.get("/api/schedules/s1/zones/my/cat:sports/schedule", params=at).json()["items"]
    row = next(x for x in items if x["program_id"] == "EV3")
    assert row["reason"] == "큰 대회 생중계라 넣었어요"


def test_suggested_is_short_and_watch_first(client):
    sports = content(client, "cat:sports", at="17:40")["favorites"]
    assert len(sports["suggested"]) == 4 and sports["options"] == []
    assert sports["suggested"][0] == {
        "kind": "sport",
        "name": "야구",
        "programs": 7,
        "source": "sample",
        "chosen": False,
        "watched_min": 0,
    }
    music = content(client, "cat:music", at="17:40")["favorites"]["suggested"]
    assert len(music) == 4 and [o["watched_min"] > 0 for o in music] == [True, True, True, False]
    client.put(
        f"{BASE}/zones/my/cat:music/favorites",
        params=MOCK_AT,
        json={"items": [{"kind": "genre", "name": "클래식"}]},
    )
    again = content(client, "cat:music", at="17:40")["favorites"]["suggested"]
    assert again[0]["name"] == "클래식" and again[0]["chosen"] is True  # 정한 것이 맨 앞


def test_chosen_without_programs_still_fills(client):
    r = client.put(
        f"{BASE}/zones/my/cat:sports/favorites",
        params=MOCK_AT,
        json={"items": [{"kind": "team", "name": "없는팀"}]},
    ).json()
    assert (
        r["items"] == [{"kind": "team", "name": "없는팀"}]
        and r["basis"] == "zone"
        and len(r["upcoming"]) == 5
    )


# ── 어르신이 듣는 말 (샘플 안내는 말에 없고, 채널 이름은 한 번만) ──


def test_spoken_wording_helpers():
    assert zone_special.spot("LG채널", None, "LG채널 집밥 한 그릇") == "LG채널 집밥 한 그릇"
    assert zone_special.spot("MBC", 11, "시골 밥상") == "11번 MBC 시골 밥상"
    assert [zone_special.ro(w) for w in ("통영", "서울", "잡채", "안동")] == [
        "통영으로",
        "서울로",
        "잡채로",
        "안동으로",
    ]


def test_next_in_zone_particle(client):
    at = "09:00"
    plan = client.get(f"{BASE}/zones/my/cat:cooking/schedule", params={"at": f"{DAY}T{at}:00"}).json()[
        "items"
    ]
    nxt = next(x for x in plan if x["start"] > f"{DAY}T{at}:00")
    r = say(client, "다음 요리 방송 뭐야?", at=at, zone="cat:cooking")
    assert (
        r["reply"].endswith(ieyo(nxt["title"]) + ".")
        and f"{nxt['channel_id']} {nxt['channel_id']}" not in r["reply"]
    )


def test_replies_never_carry_sample_note(client):
    for text, kw in [
        ("여기 어디야?", {"at": "10:40", "zone": "cat:travel", "program_id": HOME}),
        ("여기 찜해 줘", {"at": "10:40", "zone": "cat:travel", "program_id": HOME}),
        ("찜한 여행지 어디야?", {"at": "10:41", "zone": "cat:travel"}),
        ("이거 무슨 요리야?", {"zone": "cat:cooking", "program_id": FOOD}),
        ("야구 언제 해?", {"at": "17:40", "zone": "cat:sports"}),
    ]:
        r = say(client, text, **kw)
        assert "샘플" not in r["reply"] and "예시" not in r["reply"], text
        assert r["sample"] is True and r["sample_note"] == "시연용 예시 정보가 들어 있어요.", text
    picks = content(client, "cat:travel")
    assert "샘플" not in (picks["explore"] or {}).get("why", "")


def test_demo_senior_who_watches_baseball(client):
    """시연용 어르신 demo1: 야구를 자주 봄 → 안 골라도 '많이 보신 야구'로 채워짐. 12월은 비시즌이라 생중계라고 말하지 않음."""
    r = client.get("/api/schedules/demo1/zones/my/cat:sports/agent", params=MOCK_AT)
    assert r.status_code == 200, r.text
    fav = r.json()["content"]["favorites"]
    assert fav["items"] == [] and fav["basis"] == "watch" and len(fav["upcoming"]) == 5
    assert fav["text"].startswith("많이 보신 야구, KIA, 한화 경기·방송은 오늘 18:00 51번 SPO1 [KIA:한화]")
    assert "생중계" not in fav["text"]
    for u in fav["upcoming"]:
        assert (
            u["why"] == "watch"
            and u["live"] is False
            and "생중계" not in u["why_text"]
            and u["sample"] is True
        )
    lead = next(u for u in fav["upcoming"] if u["lead"])
    assert lead["program_id"] == "SPO1-20261201-1800" and lead["form"] == "game"
    assert [o["name"] for o in fav["suggested"]][:3] == ["야구", "KIA", "한화"] and fav["suggested"][0][
        "watched_min"
    ] > 0
    assert client.get("/api/schedules/demo1", params={"date": DAY}).status_code == 200  # 그분의 하루표도 짜짐


def test_demo_senior_is_only_in_sample_db(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ZONE_DEMO_EXTRAS", False)

    def plain():
        yield from open_session(tmp_path / "plain2.db")

    app.dependency_overrides[get_session] = plain
    assert client.get("/api/schedules/demo1", params={"date": DAY}).status_code == 404


def test_choosing_a_sport_leads_with_that_sport_game(client):
    """'야구'를 고르면 같은 시각의 종합 하이라이트가 아니라 야구 경기가 먼저 (자주 본 팀 경기 우선)."""
    for sid in ("demo1", "s1"):
        r = client.put(
            f"/api/schedules/{sid}/zones/my/cat:sports/favorites",
            params=MOCK_AT,
            json={"items": [{"kind": "sport", "name": "야구"}]},
        ).json()
        lead = next(u for u in r["upcoming"] if u["lead"])
        assert r["basis"] == "chosen" and lead["program_id"] == "SPO1-20261201-1800", sid
        assert (
            r["upcoming"][0] == lead
            and "[KIA:한화]" in r["text"]
            and "스포츠 하이라이트부터" not in r["text"]
        )
        assert [u["start"] for u in r["upcoming"]] == sorted(u["start"] for u in r["upcoming"])


def test_text_names_the_first_row_for_every_option(client):
    """어떤 종목·팀·가수를 골라도 문구가 말하는 방송 = 목록 첫 줄 = lead (스포츠·음악 후보 전부, 안 고른 경우 포함)."""
    checked = 0
    for sid in ("demo1", "s1"):
        for ref in ("cat:sports", "cat:music"):
            url = f"/api/schedules/{sid}/zones/my/{ref}/favorites"
            options = client.get(url, params=MOCK_AT).json()["options"]
            assert options, ref
            for items in [[], *([{"kind": o["kind"], "name": o["name"]}] for o in options)]:
                r = client.put(url, params=MOCK_AT, json={"items": items}).json()
                ups = r["upcoming"]
                assert ups and [u["lead"] for u in ups] == [True] + [False] * (len(ups) - 1), (sid, items)
                first = ups[0]
                assert f"{first['when']} " in r["text"] and first["title"] in r["text"], (
                    sid,
                    items,
                    r["text"],
                )
                others = [u["title"] for u in ups[1:] if u["title"] not in first["title"]]
                assert not any(t in r["text"] for t in others), (sid, items, r["text"])
                earliest = min(u["start"] for u in ups)
                assert ("부터" in r["text"]) == (first["start"] == earliest), (sid, items, r["text"])
                assert [u["start"] for u in ups[1:]] == sorted(u["start"] for u in ups[1:]), (sid, items)
                if items:
                    assert r["basis"] == "chosen", (sid, items)
                checked += 1
    assert checked > 20


def test_chosen_sport_fills_with_that_sport_before_general_shows(client):
    """'야구'를 고르면 제목·장르가 야구인 방송이 먼저. 종목을 예시 정보로만 아는 종합 '스포츠 하이라이트'는 모자랄 때만."""
    url = "/api/schedules/demo1/zones/my/cat:sports/favorites"
    r = client.put(url, params=MOCK_AT, json={"items": [{"kind": "sport", "name": "야구"}]}).json()
    assert len(r["upcoming"]) == 5 and "스포츠 하이라이트" not in [u["title"] for u in r["upcoming"]]
    assert all("KBO" in u["title"] for u in r["upcoming"]) and r["anytime"] == []
    late = {"at": f"{DAY}T23:30:00"}  # 12/3 것만 남아 야구가 모자라는 때가 아니어도, 종합 방송은 맞는 방송 뒤
    r = client.put(url, params=late, json={"items": [{"kind": "sport", "name": "야구"}]}).json()
    assert r["upcoming"] and all("KBO" in u["title"] for u in r["upcoming"])


def test_lg_channel_fills_the_card_when_broadcasts_run_short(client, db_path):
    from app.models.db import LgContent

    url = "/api/schedules/demo1/zones/my/cat:sports/favorites"
    lotte = {"items": [{"kind": "team", "name": "롯데"}]}
    assert client.put(url, params=MOCK_AT, json=lotte).json()["anytime"] == []  # 샘플엔 LG 채널 스포츠가 없음
    for s in open_session(db_path):
        s.add_all(
            [
                LgContent(
                    id="LGS1", title="[롯데:두산] KBO 명승부", genre="스포츠", cast=[], duration_min=60
                ),
                LgContent(id="LGS2", title="V-리그 명장면", genre="스포츠", cast=[], duration_min=30),
            ]
        )
        s.commit()
    r = client.put(url, params=MOCK_AT, json=lotte).json()
    assert len(r["upcoming"]) == 2 and [a["content_id"] for a in r["anytime"]] == ["LGS1"]  # 롯데 것만
    assert r["anytime"][0]["why"] == "chosen" and r["text"].endswith(
        "LG 채널에서 바로 볼 수 있는 것도 1편 있어요."
    )
    assert r["upcoming"][0]["title"] in r["text"]
    full = client.put(url, params=MOCK_AT, json={"items": []}).json()
    assert len(full["upcoming"]) == 5 and full["anytime"] == []  # 방송이 5편 차면 안 넣음
