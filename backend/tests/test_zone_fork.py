"""감성 ZONE · 취향 갈림길 (D97, 12/7 팀 수정 기획안 · 12/8 사용자).

- 주제 표시: 프로그램 이름 목록(engine/zone_tags.json)으로만 붙음. 낱말이 비슷한 엉뚱한 방송은 안 걸림
- 감성 ZONE: 먹지·떠나·추억. 추억은 편성표 장르에 없어 표시로만 채움
- GET  /zones/my/{ref}/fork        더 깊게 / 새롭게 카드 (오늘 실제로 틀 수 있는 방송만)
- POST /zones/my/{ref}/fork        고르기 → 그 ZONE 편성만 바뀜 (종합 하루표는 그대로)
- GET  /zones/my/{ref}/change      한 줄 + 추가됨
- POST /zones/my/{ref}/fork/undo   되돌리기
판정은 응답·DB 를 직접 본다.
"""

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine import config, zone_signal, zone_tags
from app.main import app
from app.models.db import Program, UserRule

DAY = "2026-12-01"
AT = f"{DAY}T09:00:00"
BASE = "/api/schedules/{}/zones/my/{}"

KOREA_A, KOREA_B = "t-korea-1000", "t-korea-1500"
WORLD_A, WORLD_B = "t-world-1000", "t-world-1600"
MARKET_A, MARKET_B = "t-market-1300", "t-market-1400"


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
    # 여행 ZONE 안: 우리나라 여행 2편, 세계 여행 2편. 10시는 서로 겹침 → 어느 쪽을 미느냐로 갈림
    (KOREA_A, "KBS1", "한국기행", "10:00", "10:50", "다큐", ["다큐", "여행"]),
    (KOREA_B, "KBS1", "한국기행", "15:00", "15:50", "다큐", ["다큐", "여행"]),
    (WORLD_A, "EBS1", "세계테마기행", "10:00", "10:50", "다큐", ["다큐", "여행"]),
    (WORLD_B, "EBS1", "세계테마기행", "16:00", "16:50", "다큐", ["다큐", "여행"]),
    # 여행 ZONE 밖 이웃 주제: 시장 이야기 2편 (장르는 다큐뿐)
    (MARKET_A, "MBC", "휴먼다큐 시장 사람들", "13:00", "13:50", "다큐", None),
    (MARKET_B, "MBC", "휴먼다큐 시장사람들 시즌3", "14:00", "14:50", "다큐", None),
    # 밤 시간: 우리나라 여행 2편 → 세계 여행 2편 (서로 안 겹침)
    ("t-late-k1", "KBS2", "동네 한 바퀴", "20:00", "20:30", "교양", None),
    ("t-late-k2", "KBS2", "동네 한 바퀴", "20:30", "21:00", "교양", None),
    ("t-late-w1", "KBS2", "걸어서 세계속으로", "21:00", "21:30", "교양", None),
    ("t-late-w2", "KBS2", "걸어서 세계속으로", "21:30", "21:55", "교양", None),
    # 추억: 표시로만 드는 방송 + 낱말만 비슷한 방송
    ("t-old-1", "KBS2", "전원일기", "10:00", "10:50", "드라마", None),
    ("t-old-2", "KBS1", "가요무대", "17:00", "17:50", "트로트", None),
    ("t-gag", "KBS2", "개그콘서트", "11:00", "11:50", "예능", None),
    # 먹지: 장르는 예능인데 맛집 표시가 붙는 방송
    ("t-eat", "SBS", "맛있는 녀석들", "11:00", "11:50", "예능", None),
]


@pytest.fixture
def db(tmp_path):
    return tmp_path / "fork.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    for s in open_session(db):
        s.add_all(program(*row) for row in EXTRA)
        s.commit()
    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def get(client, path, ref="cat:travel", sid="s1", at=AT, **params):
    r = client.get(f"{BASE.format(sid, ref)}/{path}", params={"at": at, **params})
    assert r.status_code == 200, r.text
    return r.json()


def choose(client, direction, ref="cat:travel", sid="s1", at=AT, **body):
    return client.post(
        f"{BASE.format(sid, ref)}/fork", params={"at": at}, json={"direction": direction, **body}
    )


def undo(client, ref="cat:travel", sid="s1", at=AT):
    return client.post(f"{BASE.format(sid, ref)}/fork/undo", params={"at": at})


def ids(schedule):
    return [i["program_id"] for i in schedule["items"]]


def day_plan(client, sid="s1"):
    r = client.get(f"/api/schedules/{sid}", params={"date": DAY})
    assert r.status_code == 200, r.text
    return r.json()


# ───────── 주제 표시 ─────────


def test_tags_come_only_from_program_names():
    assert zone_tags.by_title("한국기행") == ("국내여행",)
    assert zone_tags.by_title("휴먼다큐 시장사람들 시즌3") == ("시장",)  # 띄어쓰기·시즌 표기가 달라도
    assert zone_tags.by_title("부부클리닉 사랑과 전쟁") == ("옛드라마",)
    assert zone_tags.by_title("허준") == ("옛드라마",)
    # 낱말만 비슷한 방송은 안 걸림 (12/7 실측에서 낱말 맞추기로 걸렸던 것들)
    for title in ("이시각 금융시장", "소상공인시장tv 뉴스온", "개그콘서트", "구암 허준", "살맛나는 세상"):
        assert zone_tags.by_title(title) == (), title


def test_every_tag_in_the_list_is_a_known_facet():
    assert zone_tags.unknown_tags() == []
    for c in config.CATEGORY_ZONES:
        assert set(c.get("facets", ())) <= set(config.ZONE_FACETS), c["key"]
    for tag, row in config.ZONE_FACETS.items():
        assert set(row["wider"]) <= set(config.ZONE_FACETS) - {tag}, tag


# ───────── 감성 ZONE ─────────


def test_three_theme_zones_are_listed_with_their_names(client):
    r = client.get("/api/schedules/s1/zones/my", params={"at": AT})
    zones = {z["ref"]: z for z in r.json()["zones"]}
    assert zones["cat:cooking"]["theme_name"] == "오늘 뭐 먹지?"
    assert zones["cat:travel"]["theme_name"] == "훌쩍 떠나고 싶은 오후"
    assert zones["cat:memory"]["theme_name"] == "그 시절 우리가 사랑한 방송"
    assert zones["cat:travel"]["name"] == "여행"  # 원래 이름은 그대로 (음성 이동·기존 화면)
    assert zones["cat:memory"]["facets"] == ["옛드라마", "옛가요", "옛이야기"]
    assert zones["cat:music"]["theme_name"] is None


def test_memory_zone_is_filled_by_tags_not_by_words(client):
    got = ids(get(client, "schedule", ref="cat:memory"))
    assert {"t-old-1", "t-old-2"} <= set(got)
    assert "t-gag" not in got


def test_cooking_zone_takes_tagged_shows_of_other_genres(client):
    assert "t-eat" in ids(get(client, "schedule", ref="cat:cooking"))


# ───────── 갈림길 카드 ─────────


def test_fork_offers_deeper_on_what_was_watched_and_wider_on_a_neighbor(client):
    f = get(client, "fork", program_id=KOREA_A)
    assert f["question"] and f["keep_label"]
    assert f["theme_name"] == "훌쩍 떠나고 싶은 오후"
    assert f["offer"] is True
    assert (f["deeper"]["title"], f["deeper"]["tag"], f["deeper"]["label"]) == (
        "더 깊게",
        "국내여행",
        "우리나라 여행",
    )
    assert f["deeper"]["count"] >= 2 and "한국기행" in f["deeper"]["examples"]
    assert (f["wider"]["title"], f["wider"]["tag"], f["wider"]["label"]) == ("새롭게", "시장", "시장 이야기")
    assert f["wider"]["count"] == 2
    assert f["wider"]["examples"] == ["휴먼다큐 시장 사람들", "휴먼다큐 시장사람들 시즌3"]
    assert len(f["deeper"]["examples"]) <= config.ZONE_FORK_EXAMPLES


def test_fork_follows_the_show_just_watched(client):
    assert get(client, "fork", program_id=WORLD_A)["deeper"]["tag"] == "해외여행"


def test_fork_skips_a_neighbor_that_cannot_be_played(client, db):
    """'안 볼래' 한 방송뿐인 이웃 주제는 카드로 안 냄 → 다음 이웃으로."""
    for s in open_session(db):
        for key in ("휴먼다큐 시장 사람들", "휴먼다큐 시장사람들 시즌3"):
            s.add(UserRule(senior_id="s1", kind="exclude", target_type="series", target=key))
        s.commit()
    wider = get(client, "fork", program_id=KOREA_A)["wider"]
    assert wider is None or wider["tag"] != "시장"


def test_fork_has_no_card_without_enough_shows(client):
    """추억 ZONE: 옛드라마·옛가요가 한 편씩뿐 → 더 깊게 카드 없음 (1편으로 '더 깊게'라 하지 않음)."""
    f = get(client, "fork", ref="cat:memory", program_id="t-old-1")
    assert f["deeper"] is None
    r = choose(client, "deeper", ref="cat:memory", program_id="t-old-1")
    assert r.status_code == 409


# ───────── 고르기 → 편성 반영 → 한 줄 → 되돌리기 ─────────


def test_wider_adds_neighbor_shows_to_the_zone_only(client):
    before, whole = get(client, "schedule"), day_plan(client)
    cooking = ids(get(client, "schedule", ref="cat:cooking"))
    assert not {MARKET_A, MARKET_B} & set(ids(before))

    r = choose(client, "wider", tag="시장")
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["summary"] == "시장 이야기 방송을 추가했어요."
    assert (c["direction"], c["tag"], c["label"]) == ("wider", "시장", "시장 이야기")
    assert c["changed"] is True and c["can_undo"] is True
    assert {MARKET_A, MARKET_B} <= {x["program_id"] for x in c["added"]}
    assert {MARKET_A, MARKET_B} <= set(ids(c["schedule"]))
    assert ids(get(client, "schedule")) == ids(c["schedule"])  # ZONE 편성표 경로도 같은 편성
    starts = [i["start"] for i in c["schedule"]["items"]]
    assert starts == sorted(starts)

    assert day_plan(client) == whole  # 종합 하루표는 그대로
    assert ids(get(client, "schedule", ref="cat:cooking")) == cooking
    assert MARKET_A not in ids(get(client, "schedule", ref="cat:memory"))  # 다른 ZONE 도 그대로


def test_change_line_stays_until_undone(client):
    original = ids(get(client, "schedule"))
    assert get(client, "change")["can_undo"] is False
    assert get(client, "change")["summary"] is None

    choose(client, "wider", tag="시장")
    c = get(client, "change")
    assert c["summary"] == "시장 이야기 방송을 추가했어요."
    assert {MARKET_A, MARKET_B} <= {x["program_id"] for x in c["added"]}
    assert get(client, "fork", program_id=KOREA_A)["offer"] is False  # 방금 답했으니 또 먼저 묻지 않음

    r = undo(client)
    assert r.status_code == 200, r.text
    u = r.json()
    assert ids(u["schedule"]) == original
    assert u["can_undo"] is False and u["added"] == [] and u["summary"]
    assert ids(get(client, "schedule")) == original
    assert undo(client).status_code == 409  # 되돌릴 게 없음


def test_deeper_wins_the_overlapping_slot_and_latest_choice_counts(client):
    """10시에 우리나라 여행과 세계 여행이 겹침 → 고른 쪽이 그 칸을 가져감. 다시 고르면 나중 것이 이김."""
    r = choose(client, "deeper", tag="해외여행")
    got = ids(r.json()["schedule"])
    assert WORLD_A in got and KOREA_A not in got

    r = choose(client, "deeper", tag="국내여행")
    c = r.json()
    got = ids(c["schedule"])
    assert KOREA_A in got and WORLD_A not in got
    assert c["tag"] == "국내여행"
    assert c["summary"] in (
        "우리나라 여행 방송을 더 넣었어요.",
        "오늘은 더 넣을 우리나라 여행 방송이 없어요.",
    )
    reason = next(i["reason"] for i in c["schedule"]["items"] if i["program_id"] == KOREA_A)
    assert reason == "더 보고 싶다고 하신 우리나라 여행 방송이에요"


def test_keep_changes_nothing_but_counts_as_answered(client):
    before = ids(get(client, "schedule"))
    r = choose(client, "keep")
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["changed"] is False and c["can_undo"] is False and c["direction"] is None
    assert c["summary"] == "지금 편성 그대로 볼게요."
    assert ids(c["schedule"]) == before
    assert get(client, "fork", program_id=KOREA_A)["offer"] is False


def test_keep_does_not_cancel_an_earlier_choice(client):
    choose(client, "wider", tag="시장")
    pushed = ids(get(client, "schedule"))
    choose(client, "keep")
    assert ids(get(client, "schedule")) == pushed
    assert get(client, "change")["can_undo"] is True


def test_choice_is_per_senior_and_per_zone(client):
    choose(client, "wider", tag="시장")
    assert not {MARKET_A, MARKET_B} & set(ids(get(client, "schedule", sid="s2")))
    assert get(client, "change", sid="s2")["can_undo"] is False
    assert get(client, "change", ref="cat:cooking")["can_undo"] is False


def test_unknown_tag_or_zone_is_refused(client):
    assert choose(client, "wider", tag="없는주제").status_code == 409
    assert choose(client, "wider", ref="cat:nope").status_code == 404
    assert choose(client, "sideways").status_code == 422
    assert client.get(f"{BASE.format('nobody', 'cat:travel')}/fork", params={"at": AT}).status_code == 404


# ───────── 며칠 지나면 약해짐 ─────────


def test_choice_fades_and_ends():
    at = datetime(2026, 12, 1, 9, 0)
    s = [zone_signal.Signal(1, "cat:travel", "wider", "시장", at)]
    full = config.ZONE_SIGNAL_BOOST["wider"]
    assert zone_signal.weights(s, "cat:travel", date(2026, 12, 1)) == {"시장": full}
    assert zone_signal.weights(s, "cat:travel", date(2026, 12, 4))["시장"] == pytest.approx(
        full * (1 - 3 / 7)
    )
    deeper = [zone_signal.Signal(2, "cat:travel", "deeper", "국내여행", at)]
    assert (
        zone_signal.weights(deeper, "cat:travel", date(2026, 12, 1))["국내여행"] > full
    )  # 더 깊게가 더 세게 밈
    assert zone_signal.weights(s, "cat:travel", date(2026, 12, 1 + config.ZONE_SIGNAL_DAYS)) == {}
    assert (
        zone_signal.weights(s, "cat:travel", date(2026, 11, 30)) == {}
    )  # 고르기 전 날짜(가상 시각)엔 없던 일
    assert zone_signal.weights(s, "cat:cooking", date(2026, 12, 1)) == {}
    assert zone_signal.weights(s, "", date(2026, 12, 1)) == {}  # 저장 안 된 주제(미리 보기)는 안 밀림


def test_wider_is_not_offered_when_its_shows_are_already_in_the_zone(client):
    """세계 여행의 첫 이웃은 우리나라 여행인데, 그 방송이 이미 여행 ZONE 편성에 다 들어 있으면 '새롭게'로 안 냄."""
    late = f"{DAY}T19:30:00"
    assert {"t-late-k1", "t-late-k2"} <= set(ids(get(client, "schedule", at=late)))
    assert get(client, "fork", at=late, program_id="t-late-k1")["deeper"]["count"] == 2  # 남은 건 이 두 편뿐
    wider = get(client, "fork", at=late, program_id="t-late-w1")["wider"]
    assert wider is None or wider["tag"] != "국내여행"
