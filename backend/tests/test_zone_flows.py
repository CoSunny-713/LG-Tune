"""피그마 새 화면 동작(12/10 밤): 말로 ZONE 만들기 · 방송 찾기 · 나의 ZONE 보기 · 좋아하는 가수.

- wish     말 → ZONE 주제 (규칙만으로, 못 알아들으면 AI 가 정해진 목록에서만)
- tvflow   POST …/tv/make · …/tv/search (DB 에 아무것도 안 씀, 편성표에 있는 방송만)
- flowtalk 음성 뜻 4개 (기존 음성 문장을 가로채지 않는지)
"""

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import Program
from app.zone import flowtalk, mix, tvflow, wish
from app.zone.voice_eval import CASES, ZONES

EXTRA = [  # 시연일(12/1)에 요리·여행·옛 노래 방송을 더 넣음
    ("f-bapsang", "MBC", "한국인의 밥상", "bapsang", "요리", 11, 0, 50),
    ("f-cook", "KBS1", "최고의 요리비결", "cook", "요리", 15, 0, 30),
    ("f-world", "EBS1", "세계테마기행", "worldtheme", "교양", 9, 30, 50),
    ("f-walk", "KBS2", "걸어서 세계속으로", "walkworld", "교양", 17, 0, 50),
    ("f-gayo", "KBS1", "가요무대", "gayo", "음악", 22, 0, 60),
]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "flow.db"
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
                cast=["김영철"] if key == "walkworld" else [],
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


# ── wish: 말 → 주제 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("80년대 그 시절 노래와 추억의 드라마를 보고 싶어.", ["memory", "drama"]),  # 피그마 04.1 예시 넷
        ("해외의 맛있는 음식 구경하면서 TV 여행 떠나고 싶어.", ["travel", "food"]),
        ("오늘은 지치는 날이라서 잔잔하거나 조용한 프로그램 보며 쉬고 싶어.", ["travel", "animal"]),
        ("신나는 공연이나 예능 같이 기분 좋아지는 방송 보고 싶어.", ["memory", "variety"]),
        ("드라마는 빼고 노래랑 여행", ["memory", "travel"]),  # 빼 달라는 주제는 안 넣음
        ("뉴스 보고 싶어", ["news"]),
        ("뉴스랑 요리", ["food"]),  # 뉴스는 섞는 재료가 아님
        ("경기도 여행 가고 싶네", ["travel"]),  # '경기'(스포츠)로 읽지 않음
        ("아무거나", []),
    ],
)
def test_wish_topics(text, want):
    got = wish.topics(text)
    assert got == want
    assert len(got) <= wish.MAX_PARTS
    if len(got) > 1:
        assert all(k in mix.MIX_KEYS for k in got)


def test_wish_llm_only_when_rules_fail():
    class Fake:
        def __init__(self, answer):
            self.answer, self.calls = answer, 0

        async def complete(self, *a, **k):
            self.calls += 1
            return self.answer

    llm = Fake("travel, 낚시, food")
    assert asyncio.run(wish.understand("요리 방송 보고 싶어", llm)) == (["food"], "rule") and llm.calls == 0
    keys, via = asyncio.run(wish.understand("바람 좀 쐬고 싶네", llm))
    assert via in ("llm", "none") and set(keys) <= {"travel", "food"}  # 목록 밖 낱말(낚시)은 버림
    assert asyncio.run(wish.understand("아무거나", None)) == ([], "none")
    assert wish.from_llm("없음") == [] and wish.from_llm("drama memory drama") == ["drama", "memory"]


# ── tv/make · tv/search ─────────────────────────────────────────────────────
def test_make_zone_from_words_writes_nothing(db, client):
    s = next(open_session(db))
    writes = []
    event.listen(
        s.get_bind(),
        "before_cursor_execute",
        lambda c, cur, sql, *a: (
            writes.append(sql) if sql.split()[0].upper() in ("INSERT", "UPDATE", "DELETE") else None
        ),
    )
    req = tvflow.TvMakeRequest(genres=["요리·음식"], clock="09:00", text="여행이랑 요리 방송 보고 싶어")
    out = asyncio.run(tvflow.tv_make(s, "demo1", req))
    one = asyncio.run(
        tvflow.tv_make(s, "demo1", tvflow.TvMakeRequest(clock="09:00", text="요리 방송만 볼래"))
    )
    found = tvflow.tv_search(s, "demo1", tvflow.TvSearchRequest(clock="09:00", q="밥상"))
    s.close()
    assert writes == []
    assert out.ok and out.kind == "mix" and out.key == "food+travel" and out.main == "travel"
    assert out.parts == ["food", "travel"] and out.part_names[0] == "여행"  # 먼저 말한 주제가 주
    assert out.name == mix.default_name(("food", "travel"), "travel") and out.intro
    live = [i for i in out.items if i.source == "live"]
    assert live and all(set(i.themes) & {"food", "travel"} for i in live)  # 편성표에 있는 그 주제 방송만
    assert out.name.removesuffix(" ZONE") in out.say and out.via == "rule"
    assert one.ok and one.kind == "theme" and one.key == "food" and one.parts == ["food"]
    assert "한국인의 밥상" in [i.title for i in found.items] and all("밥상" in i.title for i in found.items)
    assert found.zones == ["food"]


def test_make_asks_again_when_not_understood(client):
    r = client.post("/api/zones/demo1/tv/make", json={"text": "아무거나", "clock": "09:00"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False and body["items"] == [] and body["say"] == wish.SAY_UNKNOWN
    assert "tv/make" not in json.dumps(client.get("/openapi.json").json())  # 확인 화면 전용 (계약 밖)


def test_search_finds_only_what_is_on_today(client):
    def find(q, clock="09:00"):
        r = client.post("/api/zones/demo1/tv/search", json={"q": q, "clock": clock})
        assert r.status_code == 200, r.text
        return r.json()

    r = find("가요무대")
    assert [i["title"] for i in r["items"]] == ["가요무대"] and "1개" in r["say"]
    assert r["items"][0]["channel_number"] is not None  # 번호 있는 채널만 (바로 틀 수 있게)
    assert find("가요무대", "23:30")["items"] == []  # 끝난 방송은 안 나옴
    assert [i["title"] for i in find("김영철")["items"]] == ["걸어서 세계속으로"]  # 출연자 이름으로도
    r = find("세계", "17:10")  # 지금 하는 방송이 먼저 (세계테마기행은 끝남)
    titles = [i["title"] for i in r["items"]]
    assert titles[0] == "걸어서 세계속으로" and "세계테마기행" not in titles
    none = find("없는방송이름")
    assert none["items"] == [] and "찾지 못했어요" in none["say"]
    assert find("요")["items"] == [] and "말씀해 주세요" in find("요")["say"]  # 한 글자는 안 찾음
    assert len(find("뉴스")["items"]) <= tvflow.SEARCH_MAX


# ── flowtalk: 음성 뜻 4개 ───────────────────────────────────────────────────
def hit(text, pending=None):
    return flowtalk.match(text, ZONES, pending)


@pytest.mark.parametrize(
    ("text", "intent", "query"),
    [
        ("새 ZONE 만들어 줘", "zone_make", None),
        (
            "옛날 노래랑 여행 방송 모아서 ZONE 만들어 줘",
            "zone_make",
            "옛날 노래랑 여행 방송 모아서 ZONE 만들어 줘",
        ),
        ("나의 ZONE 보여줘", "zone_list", None),
        ("가요무대 찾아 줘", "search", "가요무대"),
        ("동물 나오는 방송 찾아 줘", "search", "동물"),
        ("나훈아 좋아해", "singer_like", "나훈아"),
    ],
)
def test_flow_intents(text, intent, query):
    h = hit(text)
    assert h is not None and h.status == "do" and h.intent == intent and h.say
    assert (h.query or None) == query


def test_flow_singer_unknown_name_is_confirmed_first():
    h = hit("박미자 팬이야")  # 목록에 없는 이름 → 넣기 전에 되물음
    assert h.status == "confirm" and h.intent == "singer_like" and h.query == "박미자" and "박미자" in h.say
    pending = SimpleNamespace(intent="singer_like", query="박미자", value="on")
    yes, no = hit("응", pending), hit("아니", pending)
    assert yes.status == "do" and yes.query == "박미자"
    assert no.status == "cancel"
    off = hit("나훈아 이제 안 좋아해")
    assert off.status == "do" and off.value == "off" and off.query == "나훈아"


@pytest.mark.parametrize(
    "text",
    [
        "리모컨 찾아줘",  # 물건·사람 찾기는 방송 찾기가 아님
        "약 찾아줘",
        "우리 딸이 좋아해",
        "된장국 좋아해",
        "아까 보던 거 찾아줘",
        "동물농장 틀어줘",
        "트로트 가수 중에 누가 제일 잘해",
        "저 트로트 가수 이름이 뭐야",
        "추억의 노래 하면 이미자지",
    ],
)
def test_flow_leaves_other_talk_alone(text):
    assert hit(text) is None


def test_flow_never_steals_existing_voice_sentences():
    """기존 음성 시험 문장(정답이 있는 1,700여 개)은 한 문장도 새 뜻으로 가로채지 않는다."""
    data = json.loads(CASES.read_text(encoding="utf-8"))
    texts = [t for split in data.values() for rows in split.values() for t, _ in rows]
    stolen = [t for t in texts if hit(t) is not None]
    assert len(texts) > 1500 and stolen == []


def test_flow_through_voice_api(client):
    def ask(text, pending=None):
        r = client.post("/api/zones/demo1/voice", json={"text": text, "pending": pending})
        assert r.status_code == 200, r.text
        return r.json()

    r = ask("나의 ZONE 보여줘")
    assert r["status"] == "do" and r["actions"][0]["intent"] == "zone_list" and r["via"] == "rule"
    r = ask("가요무대 찾아 줘")
    assert r["actions"][0]["intent"] == "search" and r["actions"][0]["query"] == "가요무대"
    assert r["actions"][0]["api"].endswith("/tv/search")
    r = ask("박미자 팬이야")
    assert r["status"] == "confirm" and r["actions"][0]["query"] == "박미자"
    again = ask("응", r["actions"][0])
    assert again["status"] == "do" and again["actions"][0]["intent"] == "singer_like"
    assert again["actions"][0]["api"].startswith("PUT ") and "features/prefs" in again["actions"][0]["api"]
    # 되묻는 중에 딴 말을 하면 되물음은 버리고 그 말을 처리
    other = ask("자막 켜줘", r["actions"][0])
    assert other["actions"][0]["intent"] == "caption"
    # 기존 뜻은 그대로
    assert ask("추억여행 ZONE 틀어줘")["actions"][0]["intent"] == "zone_on"
