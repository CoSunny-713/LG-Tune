"""My Point 고급 AI 기능 (D99, 12/8 사용자, 화면 09).

- POST /zones/my/{ref}/premium   요리 = AI 레시피 정리 / 여행 = AI 여행 플래너 / 추억 = AI 최애 모음
- 데이터 부분(편성표·찜·시청 기록)은 늘 있음. LLM 일반 정보는 켜져 있고 모양이 맞을 때만 (test 프로필은 LLM 없음)
- 방송에 나온 것처럼 말하지 않음, 요금·운영 시간 같은 바뀌는 정보가 섞인 LLM 답은 버림
판정은 응답·DB 를 직접 본다. LLM 은 손으로 만든 가짜 답으로.
"""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.contracts.rest import PremiumRequest
from app.engine import assistant, premium_pass
from app.engine.agents import registry, zone_premium
from app.main import app
from app.models.db import LgContent, Program, Senior, WatchLog

DAY = "2026-12-01"
AT = f"{DAY}T09:00:00"
URL = "/api/schedules/{}/zones/my/{}/premium"


def program(pid, channel, title, start, end, genre="다큐", genres=None):
    return Program(
        id=pid,
        channel_id=channel,
        title=title,
        series_key=title,
        genre=genre,
        genres=genres or [genre],
        start=datetime.fromisoformat(f"{DAY}T{start}:00"),
        end=datetime.fromisoformat(f"{DAY}T{end}:00"),
        cast=[],
        cast_roles={},
        episode=pid,
        is_new=False,
        is_live=False,
    )


EXTRA = [
    ("p-italy-1", "EBS1", "세계테마기행 이탈리아", "09:00", "09:50", "다큐", ["다큐", "여행"]),
    ("p-italy-2", "KBS1", "걸어서 이탈리아 골목", "15:00", "15:50", "다큐", ["다큐", "여행"]),
    ("p-jeju", "KBS2", "제주 한 바퀴", "13:00", "13:50", "교양", ["교양", "여행"]),
    ("p-stew", "MBC", "된장찌개 이야기", "16:00", "16:30", "요리", ["요리"]),
    ("p-old-1", "KBS2", "전원일기", "10:00", "10:50", "드라마", None),
    ("p-old-2", "KBS2", "전원일기", "18:00", "18:50", "드라마", None),
]


class StubLLM:
    """정해 둔 글자를 돌려주는 LLM."""

    def __init__(self, text: str | None = None, fail: bool = False):
        self.text, self.fail, self.calls = text, fail, 0

    async def reply(self, system, messages):
        self.calls += 1
        if self.fail:
            raise RuntimeError("LLM 오류")
        return self.text


GOOD_TRIP = {
    "known": True,
    "days": [{"title": "1일차 · 로마 시내", "stops": ["콜로세움 둘러보기", "천천히 광장 산책"]}],
    "prepare": ["편한 신발", "모자"],
}
GOOD_RECIPE = {
    "known": True,
    "ingredients": ["된장 2큰술", "두부 반 모"],
    "steps": ["물을 끓여요.", "된장을 풀어요."],
}


@pytest.fixture
def db(tmp_path):
    return tmp_path / "premium.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    for s in open_session(db):
        s.add_all(program(*row) for row in EXTRA)
        s.commit()
        premium_pass.grant(
            s, "s1", "subscribe", datetime.fromisoformat(AT), premium_pass.FakeBilling()
        )  # 이용권 검사는 test_premium_pass
    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def post(client, ref, sid="s1", **body):
    return client.post(URL.format(sid, ref), params={"at": AT}, json=body)


def ok(client, ref, **body):
    r = post(client, ref, **body)
    assert r.status_code == 200, r.text
    return r.json()


def run(db, ref, llm, sid="s1", **body):
    for s in open_session(db):
        senior = s.get(Senior, sid)
        agent = registry.resolve(s, sid, ref)
        return zone_premium.run(
            s, senior, agent, datetime.fromisoformat(AT), PremiumRequest(**body), llm, 1.0
        )


# ── 여행 플래너 ──


def test_trip_without_places_says_how(client):
    j = ok(client, "cat:travel")
    assert j["kind"] == "trip" and j["title"] == "AI 여행 플래너"
    assert j["trip"]["places"] == [] and j["general"] is False
    assert "찜해 줘" in j["text"]


def test_trip_reads_place_from_watching_program(client):
    j = ok(client, "cat:travel", program_id="p-italy-1")
    places = j["trip"]["places"]
    assert places[0]["name"] == "이탈리아" and places[0]["source"] == "data"
    assert "p-italy-2" in [p["program_id"] for p in j["trip"]["related"]]
    assert j["trip"]["plan"] is None and j["general"] is False  # test 프로필 = LLM 없음
    assert j["uses_llm"] is True


def test_trip_uses_saved_places(client):
    r = client.post("/api/schedules/s1/saved", json={"program_id": "p-jeju", "at": AT})
    assert r.status_code == 201
    j = ok(client, "cat:travel", program_id="p-italy-1")
    assert [p["name"] for p in j["trip"]["places"]][:2] == ["이탈리아", "제주"]


def test_trip_plan_from_llm(db, client):
    llm = StubLLM(json.dumps(GOOD_TRIP, ensure_ascii=False))
    out = run(db, "cat:travel", llm, program_id="p-italy-1")
    assert out.general is True and out.trip.plan is not None
    assert out.trip.plan.place == "이탈리아"
    assert out.trip.plan.days[0].stops == ["콜로세움 둘러보기", "천천히 광장 산책"]
    assert "방송 내용이 아니라" in out.trip.plan.notice
    assert "일반 안내" in out.text


@pytest.mark.parametrize(
    "bad",
    [
        {**GOOD_TRIP, "known": False},
        {**GOOD_TRIP, "days": [{"title": "1일차", "stops": ["입장료 2만 원 내고 콜로세움"]}]},
        {**GOOD_TRIP, "days": [{"title": "1일차", "stops": ["가" * 61]}]},
        {**GOOD_TRIP, "days": []},
    ],
)
def test_trip_plan_dropped_when_unsafe(db, client, bad):
    out = run(db, "cat:travel", StubLLM(json.dumps(bad, ensure_ascii=False)), program_id="p-italy-1")
    assert out.trip.plan is None and out.general is False
    assert out.trip.places[0].name == "이탈리아"  # 데이터 부분은 그대로


def test_trip_plan_dropped_on_llm_error(db, client):
    out = run(db, "cat:travel", StubLLM(fail=True), program_id="p-italy-1")
    assert out.trip.plan is None and out.trip.places


def test_assistant_off_means_no_llm(db, client):
    for s in open_session(db):
        assistant.save_settings(s, "s1", False, None)
    llm = StubLLM(json.dumps(GOOD_TRIP, ensure_ascii=False))
    out = run(db, "cat:travel", llm, program_id="p-italy-1")
    assert llm.calls == 0 and out.trip.plan is None


# ── 레시피 정리 ──


def test_recipe_without_llm_is_honest(client):
    j = ok(client, "cat:cooking", dish="된장찌개")
    assert j["kind"] == "recipe" and j["recipe"]["dish"] == "된장찌개"
    assert j["recipe"]["recipe"] is None and j["general"] is False
    assert "p-stew" in [p["program_id"] for p in j["recipe"]["related"]]


def test_recipe_from_llm(db, client):
    out = run(db, "cat:cooking", StubLLM(json.dumps(GOOD_RECIPE, ensure_ascii=False)), dish="된장찌개")
    assert out.general is True and out.recipe.recipe.ingredients == ["된장 2큰술", "두부 반 모"]
    assert "일반 요리법" in out.text and out.recipe.recipe.notice


def test_recipe_without_dish_asks_for_name(client):
    j = ok(client, "cat:cooking")
    assert j["recipe"]["dish"] is None and j["recipe"]["related"] == []
    assert "요리 이름" in j["text"]


# ── 최애 모음 ──


def test_collection_without_history_uses_zone(client):
    j = ok(client, "cat:memory")
    assert j["kind"] == "collection" and j["uses_llm"] is False
    assert j["collection"]["basis"] in ("zone", "none")
    if j["collection"]["basis"] == "zone":
        assert all(x["minutes"] == 0 for x in j["collection"]["shows"])


def test_collection_from_watch_history(db, client):
    for s in open_session(db):
        s.add(
            WatchLog(
                senior_id="s1",
                channel_id="KBS2",
                series_key="전원일기",
                genre="드라마",
                genres=["드라마"],
                cast=["최불암"],
                started_at=datetime.fromisoformat("2026-11-30T10:00:00"),
                watched_min=50,
                feedback="none",
                how_started="chosen",
                cancelled=False,
                end_reason="completed",
            )
        )
        s.commit()
    j = ok(client, "cat:memory")
    c = j["collection"]
    assert c["basis"] == "watch"
    assert c["shows"][0]["title"] == "전원일기" and c["shows"][0]["minutes"] == 50
    assert c["shows"][0]["next"]["program_id"] == "p-old-1"
    assert c["cast"][0]["name"] == "최불암"
    assert "전원일기" in j["text"]


# ── 막는 것 ──


def test_zone_without_premium_is_404(client):
    assert post(client, "cat:music").status_code == 404


def test_lg_content_is_accepted(client, db):
    for s in open_session(db):
        lg = s.query(LgContent).first()
    assert lg is not None
    assert post(client, "cat:travel", program_id=lg.id).status_code == 200


def test_unknown_program_is_404(client):
    assert post(client, "cat:travel", program_id="nope").status_code == 404


def test_unknown_zone_is_404(client):
    assert post(client, "cat:nope").status_code == 404
