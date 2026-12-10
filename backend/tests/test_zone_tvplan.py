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
]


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
                cast=[],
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
    assert food["items"] and all("food" in i["themes"] for i in food["items"])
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


def _it(h1, m1, h2, m2, n="방송"):
    d = datetime(2026, 12, 1)
    return tvplan.TvItem(
        program_id=f"p{h1}{m1}",
        title=n,
        series_key="",
        channel_id="KBS1",
        channel_number=9,
        start=d.replace(hour=h1, minute=m1),
        end=d.replace(hour=h2, minute=m2),
        kind="pick",
        reason="",
        genres=[],
        themes=[],
    )


def test_with_lg_fills_first_gap_with_theme_lg_channel():
    from app.models.db import LgContent

    lgs = [
        LgContent(id="v", title="LG VOD 사극", genre="요리", duration_min=20, source="LG VOD"),
        LgContent(id="c", title="LG채널 집밥 한 그릇", genre="요리", duration_min=25, source="LG채널"),
        LgContent(id="t", title="LG채널 트로트", genre="트로트", duration_min=20, source="LG채널"),
    ]
    items = [_it(9, 0, 10, 0), _it(10, 10, 11, 0), _it(12, 0, 13, 0)]  # 10분 틈(짧음) · 1시간 틈
    out = tvplan.with_lg(items, lgs, ["food"])
    lg = [x for x in out if x.kind == "lg"]
    assert len(lg) == 1 and lg[0].channel_id == "LG채널"  # 무료 채널(광고) 먼저
    assert lg[0].start == items[1].end and lg[0].end <= items[2].start
    assert [x.start for x in out] == sorted(x.start for x in out)
    assert tvplan.with_lg(items, lgs, ["sports"]) == items  # 맞는 LG 콘텐츠 없으면 그대로


def test_zone_items_carry_lg_channel(client):
    body = client.post("/api/zones/demo1/tv/plan", json={"genres": ["요리·음식"]}).json()
    lg = [x for z in body["zones"] for x in z["items"] if x["kind"] == "lg"]
    for x in lg:
        assert x["channel_id"] in ("LG채널", "LG VOD") and x["channel_number"] is None
    for z in body["zones"]:
        xs = z["items"]
        assert all(a["end"] <= b["start"] for a, b in pairwise(xs))  # 끼워도 겹치지 않음
