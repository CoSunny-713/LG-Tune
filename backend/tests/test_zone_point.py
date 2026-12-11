"""My Point '제목에 나온 곳·음식'과 일반 요리법 (12/11). 네트워크 없음.

지키는 것: 방송 장면을 알아보는 척하지 않음 — 제목이 말한 것만 답하고, 유튜브 영상에는 제목에 없는 곳·음식을 붙이지 않음.
"""

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import Program
from app.zone import adapters, features, pointbook

BOOK = json.loads((pointbook.HERE / "pointbook.json").read_text(encoding="utf-8"))
RECIPES = json.loads((pointbook.HERE / "recipes.json").read_text(encoding="utf-8"))["recipes"]
FREE = (
    "CC0",
    "Public domain",
    "CC BY 2.0",
    "CC BY 3.0",
    "CC BY 4.0",
    "CC BY-SA 2.5",
    "CC BY-SA 3.0",
    "CC BY-SA 4.0",
)
EXTRA = [
    ("p-world", "EBS1", "세계테마기행", "worldtheme", "교양", 9),
    ("p-bapsang", "MBC", "한국인의 밥상", "bap", "요리", 11),
]


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "point.db"
    s = next(open_session(path))
    for pid, ch, title, key, genre, h in EXTRA:
        start = datetime(2026, 12, 1, h, 0)
        s.add(
            Program(
                id=pid,
                channel_id=ch,
                title=title,
                series_key=key,
                genre=genre,
                genres=[genre],
                start=start,
                end=start + timedelta(minutes=50),
                cast=[],
                is_new=True,
            )
        )
    s.commit()
    s.close()
    features.reset_caches()
    app.dependency_overrides[get_session] = lambda: (yield from open_session(path))
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def url(path):
    return f"/api/zones/s1/features/{path}"


# ── 사전: 제목이 말한 것만 ──────────────────────────────────────────────────
def test_title_place_is_not_a_sample():
    hit = pointbook.find("[Full] 세계테마기행 - 하늘에 더 가까이, 페루 천공의 도시 쿠스코", "", "travel")
    p = hit.places[0]
    assert (p["name"], hit.sample, p["sources"][0]["title"]) == ("쿠스코", False, pointbook.SRC_TITLE)
    assert p["lead"].endswith("쿠스코입니다.") and p["note"] and len(p["sights"]) >= 3
    assert p["image"] == "/api/zones/photos/cusco.jpg" and "Diego Delso" in p["image_credit"]


@pytest.mark.parametrize(
    ("video", "theme"),
    [
        ("밥상을 살리는 한 꼬집! 지리산 뽕소금 | 한국인의 밥상", "food"),  # 음식 ZONE 은 곳을 읽지 않음
        ("이탈리아 여행시리즈 : 로마 제국, 위대한 탄생", "food"),
        ("공연 전 필수 코스?! 매콤한 고추장삼겹살!", "travel"),  # 여행 ZONE 은 음식을 읽지 않음
        (
            "양인모, 프랑스 메츠 국립 오케스트라 - Saint-Saens",
            "culture",
        ),  # 악단 이름의 나라를 곳으로 읽지 않음
        (
            "기와로드 EP.5 | 완주·무주·진안·전주 기접놀이보존회",
            "culture",
        ),  # '전주' 한 낱말로 한옥마을이라 하지 않음
        ("가요무대 - 로마의 휴일", "memory"),  # 세 주제 밖은 안 읽음
        (
            "🎊한국기행 4000회 특집맞이 추억여행🎊",
            "travel",
        ),  # 영상 제목에 곳이 없으면 못 찾음 (샘플을 붙이지 않음)
    ],
)
def test_reads_nothing_that_the_title_did_not_say(video, theme):
    assert pointbook.find(video, "", theme) is None


def test_program_sample_only_for_a_broadcast_slot():
    assert pointbook.find("", "세계테마기행", "travel") is None
    hit = pointbook.find("", "세계테마기행", "travel", sample_ok=True)
    assert hit.sample and hit.places[0]["sources"][0]["title"] == pointbook.SRC_SAMPLE
    food = pointbook.find("", "한국인의 밥상", "food", sample_ok=True)
    assert (
        food.sample
        and [d["name"] for d in food.dishes] == ["시래기 된장국", "고등어 무조림"]
        and not food.places
    )


def test_dish_in_title():
    hit = pointbook.find("[한국인의 밥상] 찬바람이 불면 생각나는 한 그릇, ‘파개장’", "", "food")
    assert [d["name"] for d in hit.dishes] == ["파개장"] and not hit.sample


def test_book_is_consistent():
    names = [p["name"] for p in BOOK["places"]]
    assert len(names) == len(set(names))
    for p in BOOK["places"]:
        assert p["keys"] and p["lead"] and p["note"], p["name"]
        assert all(len(k) >= 2 for k in p["keys"]), p["name"]
    for row in BOOK["programs"]:
        assert set(row.get("places", [])) <= set(names) and set(row.get("dishes", [])) <= set(RECIPES), row


def test_photo_credits_are_free_licences():
    credits = {k: v for k, v in pointbook.credits().items() if not k.startswith("_")}
    used = {p["photo"] for p in BOOK["places"] if p.get("photo")}
    assert set(credits) <= used  # 안 쓰는 사진을 장부에 두지 않음
    for name, c in credits.items():
        assert name.endswith(".jpg") and c["license"] in FREE, name
        assert (
            c["author"] and c["shows"] and c["page"].startswith("https://commons.wikimedia.org/wiki/File:")
        ), name
        assert c["url"].startswith("https://") and "wikimedia.org/" in c["url"], name


# ── API ─────────────────────────────────────────────────────────────────────
def test_point_for_a_youtube_slot(client):
    r = client.get(
        url("point"), params={"theme": "travel", "title": "네덜란드 델프트 여행 [ 걸어서 세계속으로 847회 ]"}
    ).json()
    assert r["status"] == "found" and not r["sample"] and r["places"][0]["name"] == "델프트"
    assert r["say"].endswith("가고 싶은 곳 지도에 저장할까요?") and r["program_id"] == ""
    r = client.get(url("point"), params={"theme": "food", "title": "칼칼한 강릉 토속의 맛, 장칼국수!"}).json()
    assert r["say"].startswith("제목에 나온 음식은 장칼국수예요.") and r["dishes"][0]["name"] == "장칼국수"
    r = client.get(url("point"), params={"theme": "travel", "title": "고양이를 부탁해"}).json()
    assert r["status"] == "not_topic" and r["places"] == [] and r["say"] == features.NO_INFO


def test_point_sample_only_when_no_other_video_is_playing(client):
    r = client.get(
        url("point"), params={"theme": "travel", "program_id": "p-world", "title": "세계테마기행"}
    ).json()
    assert (
        r["status"] == "found"
        and r["sample"]
        and r["places"][0]["name"] == "쿠스코"
        and r["program_id"] == "p-world"
    )
    q = {"theme": "travel", "program_id": "p-world", "title": "세계테마기행"}
    r = client.get(url("point"), params={**q, "video": "휘파람이 언어라고요?!"}).json()
    assert r["places"] == [] and not r["sample"]  # 다른 영상이 나오는 중이면 샘플을 붙이지 않음
    r = client.get(url("point"), params={**q, "video": "요르단 여행"}).json()
    assert r["places"][0]["name"] == "요르단" and not r["sample"]  # 그 영상 제목이 말한 곳


def test_saving_a_book_place_fills_region_and_position(client):
    r = client.post(url("places"), json={"name": "쿠스코"}).json()
    assert r["region"] == "페루" and r["lat"] == pytest.approx(-13.5, 0.01)


def test_photo_route(client):
    r = client.get("/api/zones/photos/positano.jpg", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == pointbook.credits()["positano.jpg"]["url"]
    assert client.get("/api/zones/photos/nope.jpg", follow_redirects=False).status_code == 404
    assert client.get("/api/zones/photos/credits.json", follow_redirects=False).status_code == 404
    page = client.get("/api/zones/photos")
    assert page.status_code == 200 and "포지타노" in page.text and "Bernard Gagnon" in page.text


# ── 일반 요리법 ─────────────────────────────────────────────────────────────
def test_every_recipe_is_complete():
    for name, r in RECIPES.items():
        assert len(r["ingredients"]) >= 4 and len(r["steps"]) >= 4 and r["cook"] and r["keys"], name
        assert all(len(i) == 2 and i[0] and i[1] for i in r["ingredients"]), name


def test_doenjang_jjigae_is_a_real_recipe(client):
    r = client.post(url("recipe"), json={"dish": "된장찌개", "servings": 3}).json()
    amounts = {i["name"]: i["amount"] for i in r["ingredients"]}
    assert amounts["된장"] == "3큰술" and amounts["두부"] == "¾모" and len(r["steps"]) == 5
    assert "주재료" not in amounts and r["appliance"] and "인덕션" in r["appliance"][0]
    assert r["share_text"].startswith("[장보기] 된장찌개 3인분")


def test_unknown_dish_says_so_instead_of_an_empty_template(client):
    r = client.post(url("recipe"), json={"dish": "붕장어짜글이"}).json()
    assert (
        r["ingredients"] == []
        and r["steps"] == []
        and r["label"] == features.NO_RECIPE
        and r["share_text"] == ""
    )


def test_recipe_named_by_word_in_a_longer_name():
    assert adapters.recipe_named("어남선생 김치찌개") is adapters.RECIPES["김치찌개"]
    assert adapters.recipe_named("제육볶음 백반") is adapters.RECIPES["제육볶음"]
    assert adapters.recipe_named("고등어구이") is None


def test_shopping_text_carries_amounts(client):
    r = client.post(url("recipe"), json={"dish": "된장찌개", "servings": 2}).json()
    assert "· 된장 2큰술" in r["share_text"] and r["shopping"][0] == "된장"


# ── 기능 화면을 실제 편성 칸(유튜브 영상 제목)에서 열 때 ─────────────────────
def test_where_by_title_falls_back_to_what_the_title_says(client):
    q = {
        "theme": "food",
        "title": "공연 전 필수 코스?! 가수 신유의 단골 밥집 매콤한 고추장삼겹살! [2TV 생생정보]",
    }
    r = client.get(url("where"), params=q).json()
    assert r["status"] == "found" and r["dishes"][0]["name"] == "고추장 삼겹살" and not r["sample"]
    rec = client.post(url("recipe"), json={"dish": "고추장 삼겹살", "program_id": r["program_id"]}).json()
    assert len(rec["steps"]) >= 4
    r = client.get(
        url("where"), params={"theme": "travel", "title": "🎊한국기행 4000회 특집맞이 추억여행🎊"}
    ).json()
    assert r["status"] != "found" and r["places"] == []


@pytest.mark.parametrize(
    ("topic", "guide"),
    [
        (
            "부천필하모닉 오케스트라(Bucheon Philharmonic Orchestra) - N.Rimsky-Korsakov / Scheherazade",
            "클래식 음악 듣기",
        ),
        ("[KBS 국악관현악단] 제264회 정기연주회 1부 | KBS 250702 방송", "국악 듣기"),
        ("뜨개질 고수의 원조, 80년 경력의 뜨개질 장인 이정자 씨 [동네 한 바퀴]", "뜨개질"),
    ],
)
def test_hobby_guide_from_a_video_title(client, topic, guide):
    r = client.post(url("hobby"), json={"topic": topic}).json()
    assert r["topic"] == guide and len(r["steps"]) >= 3 and r["prep"] and r["label"] == "AI 정리"


@pytest.mark.parametrize(
    ("topic", "label"),
    [
        ("당뇨병의 마지막 시그널, 전당뇨 진단받고도 방심했더니｜명의", features.NO_GUIDE_HEALTH),
        ("오십견 통증에 도움 되는 스트레칭 운동 자세", features.NO_GUIDE_HEALTH),
        ("백제의 숨결이 살아 있는 전통과 장인의 도시, 전북 익산 [동네 한 바퀴]", features.NO_GUIDE),
        ("바둑", features.NO_GUIDE),  # 사전에 없는 주제: '바둑 기초 방송 한 편 보기' 같은 빈 틀을 만들지 않음
    ],
)
def test_no_hollow_hobby_guide(client, topic, label):
    r = client.post(url("hobby"), json={"topic": topic}).json()
    assert r["steps"] == [] and r["prep"] == [] and r["label"] == label
