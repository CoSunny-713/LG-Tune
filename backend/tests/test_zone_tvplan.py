"""확인 화면 전용 tv/setup · tv/plan: 처음 설정 취향이 팀 엔진 하루표·ZONE 에 들어가는지, DB 에 아무것도 안 쓰는지."""

from datetime import datetime, timedelta
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import PlanItem, Program, Senior
from app.zone import tvplan

EXTRA = [  # 시연일(12/1)에 요리·여행 방송을 더 넣음
    ("t-bapsang", "MBC", "한국인의 밥상", "bapsang", "요리", 11, 0, 50),
    ("t-cook", "KBS1", "최고의 요리비결", "cook", "요리", 15, 0, 30),
    ("t-world", "EBS1", "세계테마기행", "worldtheme", "교양", 9, 30, 50),
    ("t-walk", "KBS2", "걸어서 세계속으로", "walkworld", "교양", 17, 0, 50),
    ("t-animal", "SBS", "TV 동물농장", "animalfarm", "교양", 9, 0, 60),
    ("t-kids", "EBS1", "어린이 동물티비", "kidsanimal", "교양", 8, 0, 30),
    ("t-song", "KBS1", "임영웅 콘서트 다시 보기", "hero-live", "트로트", 20, 0, 60),
]
CAST = {"t-bapsang": ["최불암"], "t-song": ["임영웅"]}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "tv.db"
    s = next(open_session(path))
    for pid, ch, title, key, genre, h, m, mins in EXTRA:
        start = datetime(2026, 12, 1, h, m)
        s.add(
            Program(
                id=pid,
                channel_id=ch,
                title=title,
                series_key=key,
                genre=genre,
                genres=[genre],
                start=start,
                end=start + timedelta(minutes=mins),
                cast=CAST.get(pid, []),
                is_new=True,
            )
        )
    s.commit()
    s.close()
    return path


@pytest.fixture
def client(db):
    app.dependency_overrides[get_session] = lambda: (yield from open_session(db))
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def test_setup_candidates_follow_genre(client):
    r = client.get("/api/zones/demo1/tv/setup")
    assert r.status_code == 200
    by = {g["label"]: g for g in r.json()["genres"]}
    assert list(by) == list(tvplan.SETUP_GENRES)  # 화면 GEN 과 같은 순서
    food = [p["title"] for p in by["요리·음식"]["programs"]]
    assert "한국인의 밥상" in food
    travel = [p["title"] for p in by["여행·기행"]["programs"]]
    assert "세계테마기행" in travel
    assert all(len(g["programs"]) <= tvplan.SETUP_PER_GENRE for g in by.values())


def test_setup_cards_have_program_picture(client):
    """12/11 사용자: 카드는 장르 공용 그림 말고 그 프로그램 그림 → 공식 영상이 있는 프로그램만, 영상 ID(thumb)와 함께."""
    r = client.get("/api/zones/demo1/tv/setup")
    progs = [p for g in r.json()["genres"] for p in g["programs"]]
    assert progs and all(p["thumb"] for p in progs)
    pick = tvplan.vmatch.for_title("한국인의 밥상", tvplan.DEMO_DATE)
    food = next(g for g in r.json()["genres"] if g["label"] == "요리·음식")["programs"]
    assert pick and any(p["title"] == "한국인의 밥상" and p["thumb"] == pick.id for p in food)


def test_setup_more_candidates_and_no_kids(client):
    """12/10: 후보를 장르마다 여러 개 (per 로 조절), 어린이 방송은 빼고."""
    r = client.get("/api/zones/demo1/tv/setup", params={"per": 2})
    assert all(len(g["programs"]) <= 2 for g in r.json()["genres"])
    r = client.get("/api/zones/demo1/tv/setup")
    titles = [p["title"] for g in r.json()["genres"] for p in g["programs"]]
    assert "TV 동물농장" in titles
    assert not any("어린이" in t for t in titles)
    assert tvplan.SETUP_PER_GENRE > 4
    assert client.get("/api/zones/demo1/tv/setup", params={"per": 999}).status_code == 422


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("임영웅 나오는 거", ["임영웅"]),
        ("임영웅 나오는 거 찾아줘", ["임영웅"]),
        ("임영웅나오는거", ["임영웅"]),
        ("동물농장", ["동물농장"]),
        ("동물농장 틀어줘", ["동물농장"]),
        ("TV 동물농장 보여줘", ["tv", "동물농장"]),
        ("최불암이 나오는 프로그램", ["최불암"]),
        ("트로트 방송", ["트로트"]),
        ("찾아줘", []),
    ],
)
def test_search_words(text, words):
    from app.zone.setup_search import words_of

    assert words_of(text) == words


def _search(client, q):
    r = client.get("/api/zones/demo1/tv/setup/search", params={"q": q})
    assert r.status_code == 200
    return r.json()


def test_search_title_cast_genre(client):
    j = _search(client, "동물농장")
    assert [p["title"] for p in j["programs"]][:1] == ["TV 동물농장"]
    assert j["programs"][0]["why"] == "제목"
    assert not any("어린이" in p["title"] for p in j["programs"])  # 어린이 방송은 안 찾음
    j = _search(client, "한국인의밥상")  # 띄어쓰기 없이 말해도
    assert "한국인의 밥상" in [p["title"] for p in j["programs"]]
    j = _search(client, "최불암 나오는 거")  # 출연자
    assert j["programs"][0]["title"] == "한국인의 밥상"
    assert j["programs"][0]["why"] == "출연: 최불암"
    assert "1개" in j["say"]
    j = _search(client, "트로트")  # 장르 낱말
    assert any(p["title"] == "임영웅 콘서트 다시 보기" for p in j["programs"])


def test_search_not_found_does_not_make_up(client):
    j = _search(client, "세상에없는프로그램")
    assert j["programs"] == []
    assert "못 찾았어요" in j["say"]
    j = _search(client, "찾아줘")
    assert j["words"] == [] and j["programs"] == []


def test_plan_uses_setup_and_writes_nothing(db, client):
    s = next(open_session(db))
    before = (
        s.scalar(select(func.count()).select_from(Senior)),
        s.scalar(select(func.count()).select_from(PlanItem)),
    )
    s.close()
    r = client.post(
        "/api/zones/demo1/tv/plan", json={"genres": ["요리·음식"], "series": ["bapsang"], "clock": "10:30"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["seed"] == {"series": ["bapsang"], "cast": [], "genres": ["요리"]}
    assert body["themes"][0] == "food"
    day = body["day"]
    assert day and all(a["end"] <= b["start"] for a, b in pairwise(day)), [
        (i["start"], i["end"], i["title"]) for i in day
    ]
    assert any(i["title"] == "한국인의 밥상" for i in day)  # 고른 프로그램이 하루표에
    now = day[body["now_index"]]
    assert now["end"] > "2026-12-01T10:30:00"
    food = next(z for z in body["zones"] if z["key"] == "food")
    assert food["items"] and all("food" in i["themes"] for i in food["items"] if i["source"] != "ad")
    assert all(i["end"] > "2026-12-01T10:30:00" for i in food["items"])
    assert any(m["key"] == "memory+travel" for m in body["mixes"])
    s = next(open_session(db))
    after = (
        s.scalar(select(func.count()).select_from(Senior)),
        s.scalar(select(func.count()).select_from(PlanItem)),
    )
    s.close()
    assert after == before  # 어르신·plan_items 저장 안 함


def test_plan_runs_no_write_sql(db):
    s = next(open_session(db))
    writes = []
    event.listen(
        s.get_bind(),
        "before_cursor_execute",
        lambda c, cur, sql, *a: (
            writes.append(sql) if sql.split()[0].upper() in ("INSERT", "UPDATE", "DELETE") else None
        ),
    )
    out = tvplan.tv_plan(s, "demo1", tvplan.TvPlanRequest(genres=["여행·기행"], clock="09:00"))
    s.close()
    assert writes == []
    assert out.seed["series"]  # 장르 칸이 없는 여행은 그날 여행 대표 프로그램으로
    assert out.themes[0] == "travel"


def test_taste_change_marks_new_items(client):
    body = client.post("/api/zones/demo1/tv/plan", json={"genres": ["요리·음식", "여행·기행"]}).json()
    for z in body["zones"]:
        for d in ("deeper", "wider"):
            t = z[d]
            if t:
                assert t["why"] and t["direction"] == d
    assert body["suggest"] == "food+travel"


def test_unknown_genre_is_422(client):
    r = client.post("/api/zones/demo1/tv/plan", json={"genres": ["없는 장르"]})
    assert r.status_code == 422


def test_channels_by_number_with_program_at_clock(client):
    body = client.post("/api/zones/demo1/tv/plan", json={"genres": ["예능"], "clock": "11:10"}).json()
    ch = body["channels"]
    nums = [c["number"] for c in ch]
    assert nums == sorted(nums)
    for c in ch:
        if c["now"]:
            assert c["now"]["end"] > "2026-12-01T11:10:00" and c["now"]["channel_number"] == c["number"]
    kbs1 = next(c for c in ch if c["channel_id"] == "KBS1")
    assert kbs1["name"] and kbs1["now"]


def test_fast_forward_history_is_seeded_and_not_saved(db):
    s = next(open_session(db))
    writes = []
    event.listen(
        s.get_bind(),
        "before_cursor_execute",
        lambda c, cur, sql, *a: (
            writes.append(sql) if sql.split()[0].upper() in ("INSERT", "UPDATE", "DELETE") else None
        ),
    )
    req = tvplan.TvPlanRequest(genres=["요리·음식"], clock="09:00", days_after=3, watched=["bapsang"])
    a = tvplan.tv_plan(s, "demo1", req)
    b = tvplan.tv_plan(s, "demo1", req)
    s.close()
    assert writes == []
    assert a.history and [h.model_dump() for h in a.history] == [
        h.model_dump() for h in b.history
    ]  # 같은 입력 = 같은 기록
    assert {h.date for h in a.history} == {"2026-11-28", "2026-11-29", "2026-11-30"}
    assert sum(h.title == "한국인의 밥상" for h in a.history) == 3  # 시연 중 본 방송은 매일
    assert a.themes[0] == "food"
    assert any(i.title == "한국인의 밥상" for i in a.day)


def test_fast_forward_zero_days_has_no_history(client):
    body = client.post("/api/zones/demo1/tv/plan", json={"genres": ["예능"]}).json()
    assert body["history"] == []


def test_zone_items_follow_team_auto_schedule(client):
    """ZONE 칸 = 팀 ZONE 자동 편성(실시간 → LG채널·유튜브 → 광고) 그대로. 겹치지 않고, 영상·광고엔 채널 번호를 지어내지 않음."""
    body = client.post("/api/zones/demo1/tv/plan", json={"genres": ["요리·음식"]}).json()
    items = [x for z in body["zones"] for x in z["items"]]
    assert {x["source"] for x in items} <= {"live", "lgch", "youtube", "ad"}
    for x in items:
        if x["source"] != "live":
            assert x["channel_number"] is None and x["label"]
        if x["source"] in ("youtube", "ad"):
            assert x["embed_url"]
    for z in body["zones"]:
        assert all(a["end"] <= b["start"] for a, b in pairwise(z["items"]))


def test_plan_puts_a_zone_the_viewer_said_they_like_in_front(client):
    """12/10 오후: "나 로맨스 재밌어해" → 숨긴 사랑 ZONE 을 맨 앞에 (show). 말 안 하면 숨김 그대로, 모르는 이름은 버림."""
    plain = client.post("/api/zones/demo1/tv/plan", json={"genres": ["요리·음식"]}).json()
    assert "love" not in plain["themes"] and plain["themes"][0] == "food"
    body = client.post(
        "/api/zones/demo1/tv/plan", json={"genres": ["요리·음식"], "show": ["love", "없는주제", "love"]}
    ).json()
    assert body["themes"][:2] == ["love", "food"] and body["themes"].count("love") == 1
    assert body["zones"][0]["key"] == "love" and body["zones"][0]["name"] == "내가 중매 서고 싶네 ZONE"
    assert [z["key"] for z in body["zones"][1:]] == [z["key"] for z in plain["zones"]]


def test_fast_forward_never_watches_kids_or_study_shows():
    """12/11 사용자: 빨리 감기 뒤 TV 유치원·EBSe 초등·키즈 디스커버리가 '새로' 들어감 → 가상 기록에 안 넣음
    (기록에 남으면 팀 엔진의 부적합 거름이 풀림)."""
    import random as _r
    from datetime import date

    day = date(2026, 12, 1)
    titles = [
        "TV 유치원",
        "EBSe 초등 6학년 영어",
        "키즈 디스커버리",
        "중학 수학 특강",
        "TV 동물농장",
        "세계테마기행",
    ]
    progs = [
        Program(
            id=f"p{i}", channel_id="EBS1", title=t, series_key=f"k{i}", genre="교양", genres=["교양"],
            start=datetime(2026, 12, 1, 8 + i), end=datetime(2026, 12, 1, 8 + i, 50),
        )
        for i, t in enumerate(titles)
    ]  # fmt: skip
    seed = {"genres": ["교양"], "series": [], "cast": []}
    logs = tvplan.fake_history(progs, "s", seed, ["animal"], [], 7, day, _r.Random(1))
    seen = {lg.series_key for lg in logs}
    assert seen and seen <= {"k4", "k5"}
    assert [t for t in titles if tvplan._unfit(next(p for p in progs if p.title == t))] == titles[:4]


def test_ebs_cartoons_are_kids_but_vj_special_forces_is_not(db):
    def prog(title, ch):
        return Program(id="x", channel_id=ch, title=title, series_key="x", genre="교양", genres=["교양"])

    assert tvplan._kids(prog("지구 영웅 번개맨", "EBS1")) and tvplan._kids(
        prog("강철소방대 파이어로보Z", "EBS1")
    )
    assert not tvplan._kids(prog("VJ특공대 리턴즈", "리빙TV")) and not tvplan._kids(prog("한국기행", "EBS1"))
    s = next(open_session(db))
    req = tvplan.TvPlanRequest(genres=["동물·반려"], clock="09:00", days_after=7)
    a = tvplan.tv_plan(s, "demo1", req)
    s.close()
    assert not any("어린이" in i.title for i in a.day)
