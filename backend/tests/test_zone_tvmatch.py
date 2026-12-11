"""확인 화면에서 '칸 제목과 나오는 영상이 같은가' · ZONE 주제 밖 영상 · 지금 시각부터 · "다음 영상" (12/11 사용자).

- 방송 칸은 같은 프로그램 영상이 있을 때만 서버가 영상을 정해 준다 (없으면 화면이 같은 장르 대체 영상을 고름)
- LG 채널·VOD 샘플 칸은 짝 지어 둔 영상(lg_stand_in.json)이 있을 때만 TV 편성에 넣는다 ('바둑 명국' 칸에 히말라야 영상이 나오던 것)
- 눈으로 보고 뺀 영상(topic_off.json)은 ZONE 편성에 안 나온다
- ZONE 목록은 지금 볼 수 있는 것부터 (지난 시각 칸을 그대로 내보내지 않음)
"""

import json
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import Program
from app.zone import fill, topic, tvplan, vmatch

ZONE = Path(__file__).parents[1] / "app" / "zone"
DAY = date(2026, 12, 1)
DT = datetime(2026, 12, 1, 9)
EXTRA = [
    ("t-bapsang", "MBC", "한국인의 밥상", "bapsang", "요리", 11, 0, 50),
    ("t-world", "EBS1", "세계테마기행", "worldtheme", "교양", 9, 30, 50),
    ("t-dalin", "KBS2", "세상의 모든 달인", "dalin", "교양", 10, 0, 30),
]


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "tv.db"
    s = next(open_session(path))
    for pid, ch, title, key, genre, h, m, mins in EXTRA:
        start = datetime(2026, 12, 1, h, m)
        s.add(
            Program(
                id=pid, channel_id=ch, title=title, series_key=key, genre=genre, genres=[genre],
                start=start, end=start + timedelta(minutes=mins), cast=[], is_new=True,
            )
        )  # fmt: skip
    s.commit()
    s.close()
    app.dependency_overrides[get_session] = lambda: (yield from open_session(path))
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def plan(client, clock="10:00", genres=("요리·음식", "여행·기행"), **more):
    r = client.post("/api/zones/demo1/tv/plan", json={"genres": list(genres), "clock": clock, **more})
    assert r.status_code == 200, r.text
    return r.json()


# ── 같은 프로그램 영상 ──


def test_same_program_video_for_a_broadcast_slot():
    v = vmatch.for_title("한국인의 밥상", DAY)
    assert v and v.how == "program" and "한국인의밥상" in v.title.replace(" ", "")
    # 제목 뒤에 말이 붙어도 (걸어서 세계속으로 트래블홀릭 · 현역가왕 3)
    assert "걸어서" in vmatch.for_title("걸어서 세계속으로 트래블홀릭", DAY).title.replace(" ", "")
    assert vmatch.for_title("현역가왕 3", DAY).how == "program"


def test_no_video_is_made_up_for_an_unknown_program():
    assert vmatch.for_title("세상의 모든 달인", DAY) is None
    assert vmatch.for_title("LG채널 바둑 명국", DAY) is None


def test_kind_names_are_topic_matches_not_programs():
    """'뉴스'·'클래식' 같은 갈래 이름으로 맞은 것은 같은 프로그램이 아니라 같은 갈래 (how=topic)."""
    v = vmatch.for_title("클래식 온에어", DAY)
    assert v and v.how == "topic"


def test_pool_video_counts_only_when_its_own_title_names_the_program():
    """video_pool.json 의 program 칸은 채널로 붙인 것이라 틀린 게 있다 (볼리비아 여행 영상에 '명의')."""
    for name, vs in vmatch.by_program().items():
        for v in vs:
            assert v.curated or name in vmatch.norm(v.title), (name, v.title)


def test_different_titles_get_different_videos():
    used: set[str] = set()
    a = vmatch.for_title("한국기행", DAY, used)
    b = vmatch.for_title("한국기행 스페셜", DAY, used)
    assert a and b and a.id != b.id


# ── LG 채널 샘플 칸 ──


def test_lg_stand_in_table_points_only_at_known_videos():
    book = json.loads((ZONE / "lg_stand_in.json").read_text(encoding="utf-8"))["items"]
    known = vmatch.known()
    lg_ids = {v.id for v in fill.lg_samples()}
    assert lg_ids <= set(book), "LG 샘플 칸마다 짝 또는 null 이 있어야 함"
    for lg_id, row in book.items():
        assert row["title"]
        if row["video"]:
            assert row["video"] in known, (lg_id, row["video"])
    picked = [r["video"] for r in book.values() if r["video"]]
    assert len(picked) == len(set(picked)), "한 영상은 한 칸에만"


def test_baduk_slot_has_no_stand_in_and_doctor_slot_has_one():
    assert vmatch.for_lg("lg-baduk-1") is None
    v = vmatch.for_lg("lg-health-2")
    assert v and "명의" in v.title and v.how == "stand_in"


def test_tv_zone_keeps_lg_slots_but_never_plays_a_mismatched_video(client):
    """12/11 오후 사용자: 맞는 영상이 없는 칸도 유튜브로 바꾸지 않고 그대로 (화면은 이름·그림). 틀어도 짝 지은 영상만."""
    p = plan(client, "06:00", genres=("전통·민속", "요리·음식"))
    lg = [x for z in p["zones"] for x in z["items"] if x["source"] == "lgch"]
    assert lg, "LG 채널 칸이 하나는 있어야 이 테스트가 뜻이 있음"
    for x in lg:
        if x["video"]:
            assert x["video"]["how"] in ("stand_in", "program", "topic"), x
    assert not any(x["swapped"] for z in p["zones"] for x in z["items"])
    baduk = [x for x in lg if "바둑" in x["title"]]
    assert all(x["video"] is None for x in baduk)  # 바둑 칸에 히말라야가 나오지 않게


def test_day_keeps_live_slots_and_youtube_is_capped(client):
    """12/11 오후 사용자: 맞춤 편성이 유튜브 도배면 안 됨 → 하루표는 실시간·LG 채널 그대로, ZONE 은 유튜브 ≤ 1/3 (최소 2)."""
    p = plan(client, "14:16", genres=("요리·음식", "옛 드라마·추억"))
    assert not any(x["source"] == "youtube" for x in p["day"])
    for z in p["zones"]:
        yt = sum(x["source"] == "youtube" for x in z["items"])
        others = sum(x["source"] in ("live", "lgch") for x in z["items"])
        assert yt <= max(tvplan.YT_MIN, others // 2), z["key"]
        kinds = [x["source"] for x in z["items"]]
        assert not any(a == b == "ad" for a, b in pairwise(kinds)), z["key"]


def test_taste_card_never_picks_youtube(client):
    p = plan(client, "14:16", genres=("요리·음식", "옛 드라마·추억"))
    picks = [t["pick"] for z in p["zones"] for t in (z["deeper"], z["wider"]) if t and t["pick"]]
    assert picks and all(x["source"] in ("live", "lgch") for x in picks)
    a = tvplan.TvItem(
        program_id="y",
        title="y",
        series_key="y",
        channel_id="y",
        start=DT,
        end=DT,
        kind="fill",
        reason="",
        source="youtube",
    )
    b = a.model_copy(update={"source": "lgch", "program_id": "l"})
    c = a.model_copy(update={"source": "live", "program_id": "c", "changed": True})
    assert (
        tvplan.taste_pick([a, b, c]) is c
        and tvplan.taste_pick([a, b]) is b
        and tvplan.taste_pick([a]) is None
    )
    # 12/11 사용자: 더하기·넓히기 두 카드에 같은 방송("내 새끼의 연애 3")이 나옴 → 넓히기는 다른 방송
    d = b.model_copy(update={"title": "다른 방송", "program_id": "d"})
    assert tvplan.taste_pick([b, d], avoid=b.title) is d
    for z in p["zones"]:
        if z["deeper"] and z["wider"] and z["deeper"]["pick"] and z["wider"]["pick"]:
            assert z["deeper"]["pick"]["title"] != z["wider"]["pick"]["title"]


def test_love_zone_leads_with_lg_channel_when_nothing_is_live(client):
    p = plan(client, "14:16", genres=("요리·음식",), show=["love"])
    z = next(z for z in p["zones"] if z["key"] == "love")
    assert z["items"] and z["items"][0]["source"] == "lgch" and z["items"][0]["title"].startswith("[샘플]")


def test_broadcast_slot_carries_its_program_video(client):
    p = plan(client, "06:00")
    by = {x["title"]: x for x in p["day"]}
    for z in p["zones"]:
        by.update({x["title"]: x for x in z["items"] if x["source"] == "live"})
    assert by["한국인의 밥상"]["video"]["how"] == "program"
    if "세상의 모든 달인" in by:
        assert by["세상의 모든 달인"]["video"] is None
    own = [x for z in p["zones"] for x in z["items"] if x["source"] == "youtube"]
    assert own and all(x["video"] is None and x["embed_url"] for x in own)  # 유튜브 칸은 제 영상 그대로


# ── ZONE 주제 밖 영상 ──


def test_off_topic_videos_are_not_in_the_zone_pool():
    off = topic.off_ids()
    assert off["travel"] and off["food"]
    for theme, vs in fill.youtube_pool().items():
        assert not {v.id.removeprefix("yt:") for v in vs} & set(off.get(theme, {})), theme


def test_off_topic_list_has_a_reason_for_each():
    for theme, rows in topic.off_ids().items():
        assert theme in ("food", "travel", "memory", "culture")
        assert all(len(why) >= 2 for why in rows.values())


def test_not_food_business_show_is_out_of_food_zone():
    from types import SimpleNamespace

    from app.zone.themes import BY_KEY, in_theme

    p = SimpleNamespace(title="찾아라 성공레시피", genre="교양", genres=["교양"], channel_id="연합뉴스TV JOB")
    assert not in_theme(BY_KEY["food"], p)
    ok = SimpleNamespace(title="도널의 즉석 요리 레시피", genre="요리", genres=["요리"], channel_id="x")
    assert in_theme(BY_KEY["food"], ok)


# ── 지금 시각부터 ──


def test_zone_list_starts_from_now_not_from_the_morning(client):
    """밤늦게 켜도 ZONE 첫 칸이 아침 시각으로 나오지 않는다 (남은 게 없으면 영상 칸을 지금부터 다시 깖)."""
    p = plan(client, "21:30")
    at = datetime.fromisoformat(p["at"])
    for z in p["zones"]:
        if not z["items"]:
            continue
        first = z["items"][0]
        assert datetime.fromisoformat(first["end"]) > at, (z["key"], first["title"], first["start"])
        assert all(datetime.fromisoformat(x["end"]) > at for x in z["items"])


def test_zone_has_something_to_play_right_now(client):
    """ZONE 에 들어가면 바로 볼 게 있다: 첫 칸이 한참 뒤 생방송이면 그 앞을 영상 칸으로 채움."""
    p = plan(client, "10:18")
    at = datetime.fromisoformat(p["at"])
    for z in p["zones"]:
        if not z["items"]:
            continue
        first = z["items"][0]
        if first["source"] == "live" and len(fill.youtube_pool().get(z["key"], ())) < 5:
            continue  # 영상이 몇 개뿐인 주제(동물)는 다음 생방송까지 틀 게 없을 수 있음
        assert datetime.fromisoformat(first["start"]) <= at + timedelta(minutes=5), (z["key"], first["start"])


def test_refilled_slots_are_on_demand_only(client):
    """다시 깐 칸은 언제든 틀 수 있는 영상·LG 채널뿐 (지난 생방송을 지금 하는 것처럼 내보내지 않음)."""
    p = plan(client, "21:30")
    live_ids = {x["program_id"] for x in plan(client, "06:00")["day"]}
    at = datetime.fromisoformat(p["at"])
    for z in p["zones"]:
        for x in z["items"]:
            if x["source"] == "live":
                assert datetime.fromisoformat(x["end"]) > at
    assert live_ids  # 하루표는 그대로 있음


# ── "다음 영상으로 넘겨 줘" = 채널 번호 순서대로 다음 채널 (12/11 사용자: 일반 TV 처럼 5번부터 900번까지) ──


def say(client, text):
    r = client.post(
        "/api/zones/demo1/voice", json={"text": text, "candidates": ["다음 방송 틀어줘", "홈 화면 보여줘"]}
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(
    "text",
    [
        "다음 영상으로 넘겨줘",
        "다음 영상 틀어줘",
        "다음 영상",
        "넘겨줘",
        "다음 걸로 넘겨 줘",
        "이거 좀 넘겨줘",
        "채널 넘겨줘",
    ],
)
def test_next_video_means_channel_up(client, text):
    body = say(client, text)
    a = body["actions"][0]
    assert body["status"] == "do" and (a["intent"], a["value"], a["press"]) == ("channel", "up", "chUp"), body


@pytest.mark.parametrize("text", ["다음 방송 틀어줘", "다음 거 틀어줘", "다음으로 넘어가줘"])
def test_next_program_is_still_the_next_slot_of_the_schedule(client, text):
    body = say(client, text)
    assert body["actions"][0]["intent"] == "next_program" and body["match"] == "다음 방송 틀어줘", body


@pytest.mark.parametrize("text", ["소리 좀 넘겨", "다음 화면으로 넘겨줘", "요리 존으로 넘겨줘"])
def test_other_words_are_not_channel_up(client, text):
    assert all(a["intent"] != "channel" for a in say(client, text)["actions"])
