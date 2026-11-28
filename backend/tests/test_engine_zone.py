"""ZONE Z1 (설계/ZONE_설계.md 9절, 결정 D58): 관심사별 ZONE 전용 편성표 + ZONE 제안. 엔진만, 공용 파일 변경 없음.

- 후보 = 주제(장르·시리즈·출연자·제목 키워드 합집합) + exclude·skip_today 통과 + 채널 번호 + 지금 이후 시작
  (이미 시작했으면 이어 보기 조건) + 취침 전 + 고정 비움 시간 시작 X
- 적용 안 함: 시청 시간대(켜짐 패턴)·하루 시간 상한·'오늘은 그만 볼래'(직접 진입이 나중 행동)
- 점수는 하루표와 같은 취향표·같은 점수, 겹치지 않게 DP(기준점 0), 같은 회차 1번
- 빈 시간 20분 이상 = 주제 맞는 LG/VOD 점수 순, 같은 콘텐츠 1번
- 하루표(build_plan·plan_items)는 바꾸지 않음
판정은 칸 목록을 직접 본다 (엔진 배치 함수 재사용 X).
"""

import time as clock
from datetime import date, datetime, timedelta

from app.engine import config
from app.engine.genres import genres_of
from app.engine.preference import Profile
from app.engine.rules import RuleSet
from app.engine.service import DayInputs
from app.engine.zone import ZoneTopic, build_zone_plan, suggest_zones
from app.models.db import LgContent, Program, Senior, UserRule, WatchLog

DAY = date(2026, 12, 1)
COOK = ZoneTopic(name="요리 ZONE", genres=("요리",))


def at(hhmm: str, d: date = DAY) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day) + timedelta(hours=h, minutes=m)


def prog(pid, start, end, genres=("요리",), ch="KBS1", key=None, episode=None, cast=(), title=None):
    return Program(
        id=pid,
        channel_id=ch,
        title=title or pid,
        series_key=key or pid,
        genre=genres[0],
        genres=list(genres),
        start=at(start),
        end=at(end),
        cast=list(cast),
        cast_roles={},
        episode=episode,
        is_new=False,
        is_live=False,
    )


def lg(cid, minutes, genre="요리", cast=()):
    return LgContent(id=cid, title=cid, genre=genre, cast=list(cast), duration_min=minutes, source="LG VOD")


def senior(sleep="22:00", breaks=()):
    return Senior(
        id="t",
        name="테스트",
        age=75,
        wake_time="06:00",
        sleep_time=sleep,
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": []},
        family_picks=[],
        fixed_breaks=list(breaks),
    )


def profile(genre=None, cast=None):
    return Profile(
        series={},
        cast=cast or {},
        genre=genre if genre is not None else {"요리": 1.0},
        timeslot={},
        history_share=0.0,
        n_logs=0,
        daily_budget_min=60.0,  # 하루표 상한은 짧아도 ZONE 은 상관없음
        on_ratio={h: (0.0 if h < 18 else 1.0) for h in range(24)},  # 낮엔 TV 안 켜는 분 — ZONE 은 상관없음
    )


def rule(kind, target="", target_type="series", from_time=None):
    return UserRule(
        senior_id="t",
        kind=kind,
        target_type=target_type,
        target=target,
        date=DAY.isoformat(),
        from_time=from_time,
        active=True,
    )


def inputs(programs, lgs=(), prof=None, rules=(), sen=None, numbered=None):
    return DayInputs(
        senior=sen or senior(),
        programs=list(programs),
        lg_contents=list(lgs),
        profile=prof or profile(),
        rules=RuleSet(list(rules), DAY, "06:00"),
        day=DAY,
        numbered_channels=numbered if numbered is not None else {"KBS1", "KBS2", "MBC", "SBS", "EBS"},
    )


def shape(plan):
    return [(e.program_id, e.kind, e.start, e.end) for e in plan.entries]


def matches(topic: ZoneTopic, item) -> bool:
    """테스트용 주제 판정 (엔진 함수 안 씀)."""
    return (
        bool(set(genres_of(item)) & set(topic.genres))
        or getattr(item, "series_key", None) in topic.series
        or bool(set(item.cast or []) & set(topic.cast))
        or any(k in item.title for k in topic.keywords)
    )


# 1
def test_every_slot_matches_topic():
    progs = [
        prog("cook1", "10:00", "11:00"),
        prog("news", "11:00", "12:00", genres=("뉴스",)),
        prog("cook2", "12:00", "13:00", genres=("예능", "요리")),
        prog("drama", "13:00", "14:00", genres=("드라마",), title="오늘의 요리왕"),
    ]
    topic = ZoneTopic(name="요리", genres=("요리",), keywords=("요리",))
    plan = build_zone_plan(inputs(progs, [lg("vod", 30), lg("trot", 30, "트로트")]), topic, at("09:00"))
    ids = {e.program_id for e in plan.entries}
    assert {"cook1", "cook2", "drama"} <= ids and "news" not in ids and "trot" not in ids
    assert all(matches(topic, e.source) for e in plan.entries)


# 2
def test_different_tastes_pick_differently():
    progs = [
        prog("fun", "12:00", "13:00", genres=("요리", "예능"), ch="SBS"),
        prog("edu", "12:00", "13:00", genres=("요리", "교양"), ch="EBS"),
    ]
    lgs = [
        lg("vod_fun", 40, cast=["개그맨"]),
        lg("vod_edu", 40, cast=["요리연구가"]),
    ]  # LG 는 장르 1개라 출연자로 갈림
    pa = profile({"요리": 0.5, "예능": 1.0}, {"개그맨": 1.0})
    pb = profile({"요리": 0.5, "교양": 1.0}, {"요리연구가": 1.0})
    a = build_zone_plan(inputs(progs, lgs, pa), COOK, at("10:00"))
    b = build_zone_plan(inputs(progs, lgs, pb), COOK, at("10:00"))
    pick = lambda p: [e.program_id for e in p.entries if e.kind == "pick"]
    first_lg = lambda p: next(e.program_id for e in p.entries if e.kind == "lg")
    assert pick(a) == ["fun"] and pick(b) == ["edu"]
    assert first_lg(a) == "vod_fun" and first_lg(b) == "vod_edu"


# 3
def test_rules_block_everything():
    progs = [prog("cook1", "10:00", "11:00"), prog("cook2", "12:00", "13:00", key="s2")]
    lgs = [lg("vod", 30)]
    by_genre = build_zone_plan(
        inputs(progs, lgs, rules=[rule("exclude", "요리", "genre")]), COOK, at("09:00")
    )
    assert by_genre.entries == []
    by_series = build_zone_plan(
        inputs(progs, rules=[rule("exclude", "cook1"), rule("skip_today", "s2")]), COOK, at("09:00")
    )
    assert by_series.entries == []
    assert "규칙" in by_series.notes["ZONE"]


# 4
def test_already_started_needs_join_rule():
    progs = [prog("half", "13:30", "14:30"), prog("late", "13:00", "14:20", ch="MBC")]
    plan = build_zone_plan(inputs(progs), COOK, at("14:00"))
    ids = [e.program_id for e in plan.entries if e.kind == "pick"]
    assert ids == ["half"]  # 30분·절반 남음 → 이어 봄 / 20분 남음 → 안 넣음
    assert plan.entries[0].start == at("13:30")  # 원래 시각 그대로 (하루표와 같은 방식)
    now = at("14:00")
    assert all(e.start >= now or e.program_id == "half" for e in plan.entries)


# 5
def test_sleep_and_breaks():
    progs = [
        prog("ok", "17:00", "18:00"),
        prog("break", "18:10", "19:00", ch="MBC"),
        prog("night", "22:10", "23:00", ch="SBS"),
    ]
    plan = build_zone_plan(inputs(progs, sen=senior(breaks=["18:00-18:30"])), COOK, at("16:00"))
    assert [e.program_id for e in plan.entries if e.kind == "pick"] == ["ok"]
    assert all(not (at("18:00") <= e.start < at("18:30")) and e.start < at("22:00") for e in plan.entries)


# 6
def test_same_episode_and_same_vod_once():
    progs = [
        prog("ep1", "10:00", "11:00", key="cook", episode="7"),
        prog("ep1_re", "15:00", "16:00", key="cook", episode="7", ch="MBC"),
    ]
    plan = build_zone_plan(inputs(progs, [lg("vod", 50)]), COOK, at("09:00"))
    assert sum(e.source.series_key == "cook" for e in plan.entries if e.kind == "pick") == 1
    assert sum(e.program_id == "vod" for e in plan.entries) == 1


# 7
def test_vod_first_when_no_live_show():
    plan = build_zone_plan(
        inputs([prog("news", "10:00", "11:00", genres=("뉴스",))], [lg("vod", 40)]), COOK, at("10:05")
    )
    assert plan.entries and plan.entries[0].program_id == "vod"
    assert plan.entries[0].start == at("10:05")


# 8
def test_no_topic_content_gives_note():
    plan = build_zone_plan(inputs([prog("news", "10:00", "11:00", genres=("뉴스",))]), COOK, at("09:00"))
    assert plan.entries == []
    assert "주제" in plan.notes["ZONE"]


# 9
def test_input_order_does_not_matter():
    progs = [
        prog("a", "10:00", "11:00"),
        prog("b", "10:30", "11:30", ch="MBC"),
        prog("c", "12:00", "13:00", ch="SBS"),
    ]
    lgs = [lg("v1", 30), lg("v2", 30), lg("v3", 60)]
    one = build_zone_plan(inputs(progs, lgs), COOK, at("09:00"))
    two = build_zone_plan(inputs(list(reversed(progs)), list(reversed(lgs))), COOK, at("09:00"))
    assert shape(one) == shape(two)


# 10
def test_unnumbered_channel_skipped():
    plan = build_zone_plan(
        inputs([prog("x", "10:00", "11:00", ch="NONUM")], numbered={"KBS1"}), COOK, at("09:00")
    )
    assert plan.entries == []


# 11 (API: 하루표 저장 안 바뀜) → test_zone_view_does_not_touch_plan_items


# 12
def test_rest_day_does_not_block_zone():
    plan = build_zone_plan(
        inputs([prog("cook", "16:30", "17:30")], rules=[rule("rest_day", from_time="15:00")]),
        COOK,
        at("16:00"),
    )
    assert [e.program_id for e in plan.entries] == ["cook"]


def test_no_time_left_note():
    plan = build_zone_plan(inputs([prog("cook", "10:00", "11:00")], [lg("vod", 30)]), COOK, at("21:50"))
    assert plan.entries == [] and "시간" in plan.notes["ZONE"]


def test_viewing_hours_and_budget_not_applied():
    """켜짐 '낮음'(낮)이고 하루 상한 60분이어도 ZONE 은 3시간 다 넣음."""
    progs = [prog(f"c{i}", f"{9 + i}:00", f"{10 + i}:00", ch="KBS1") for i in range(3)]
    plan = build_zone_plan(inputs(progs), COOK, at("09:00"))
    assert [e.program_id for e in plan.entries] == ["c0", "c1", "c2"]


def test_vod_fills_gaps_between_shows_only_if_20min():
    progs = [
        prog("a", "10:00", "11:00"),
        prog("b", "11:15", "12:00", ch="MBC"),
        prog("c", "13:00", "14:00", ch="SBS"),
    ]
    plan = build_zone_plan(inputs(progs, [lg("v30", 30), lg("v50", 50)]), COOK, at("10:00"))
    gaps = [(e.program_id, e.start) for e in plan.entries if e.kind == "lg"]
    # 점수 같으면 ID 순 → 12:00 빈 60분엔 v30, 같은 VOD 1번이라 14:00 뒤엔 v50
    assert gaps == [("v30", at("12:00")), ("v50", at("14:00"))]
    assert all(not (at("11:00") <= s < at("11:15")) for _, s in gaps)  # 15분 빈 시간은 비움
    for a, b in zip(plan.entries, plan.entries[1:], strict=False):
        assert a.end <= b.start


# 13
def wlog(day_offset, genre="요리", minutes=40.0, how="chosen", cast=()):
    return WatchLog(
        senior_id="t",
        channel_id="KBS1",
        series_key=f"{genre}{day_offset}",
        genre=genre,
        genres=[genre],
        cast=list(cast),
        started_at=at("19:00", DAY - timedelta(days=day_offset)),
        watched_min=minutes,
        how_started=how,
        cancelled=False,
        end_reason="completed",
    )


def test_suggest_cooking_zone():
    logs = [wlog(d) for d in (1, 3, 5, 9)]  # 4일 160분
    out = suggest_zones(logs, [], DAY)
    assert [(z.genres, z.cast) for z in out] == [(("요리",), ())]


# 14
def test_no_false_suggestions():
    assert suggest_zones([], [], DAY) == []  # 첫날 관심사만 (기록 없음)
    assert suggest_zones([wlog(1, minutes=200.0)], [], DAY) == []  # 하루 몰아보기
    assert suggest_zones([wlog(d, how="continued") for d in (1, 3, 5, 9)], [], DAY) == []  # 틀어만 놓기
    assert suggest_zones([wlog(d) for d in (1, 3, 5, 9)], [COOK], DAY) == []  # 이미 있음
    assert suggest_zones([wlog(d) for d in (1, 3, 20)], [], DAY) == []  # 14일 밖은 안 셈
    assert suggest_zones([wlog(d, minutes=25.0) for d in (1, 3, 5, 9)], [], DAY) == []  # 100분 < 120분


def test_suggest_only_top_one():
    logs = [wlog(d) for d in (1, 3, 5, 9)] + [wlog(d, "트로트", 60.0) for d in (2, 4, 6)]
    assert [z.genres for z in suggest_zones(logs, [], DAY)] == [("트로트",)]  # 180분 > 160분


def test_suggest_config_values():
    assert (config.ZONE_SUGGEST_DAYS, config.ZONE_SUGGEST_MIN_DAYS, config.ZONE_SUGGEST_MIN_MINUTES) == (
        14,
        3,
        120,
    )


# 15
def test_thirty_channels_fast():
    progs = []
    for c in range(30):
        t = at("06:00") + timedelta(minutes=7 * c)
        while t < at("22:00"):
            g = ("요리",) if (c + t.hour) % 3 == 0 else ("뉴스",)
            progs.append(
                prog(f"p{c}-{t:%H%M}", f"{t:%H:%M}", f"{(t + timedelta(minutes=50)):%H:%M}", g, ch=f"C{c}")
            )
            t += timedelta(minutes=50)
    lgs = [lg(f"v{i}", 20 + i) for i in range(30)]
    began = clock.perf_counter()
    plan = build_zone_plan(inputs(progs, lgs, numbered={f"C{c}" for c in range(30)}), COOK, at("06:00"))
    assert clock.perf_counter() - began < 1.0
    assert plan.entries


# 11
def test_zone_view_does_not_touch_plan_items(tmp_path):
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.api.schedules import get_session, open_session
    from app.main import app
    from app.models.db import PlanItem

    def session_on_tmp_db():
        yield from open_session(tmp_path / "z.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    try:
        client = TestClient(app)
        before = client.get("/api/schedules/s1", params={"date": "2026-12-01"}).json()

        def saved():
            with next(open_session(tmp_path / "z.db")) as s:
                return sorted((r.program_id, str(r.start)) for r in s.scalars(select(PlanItem)))

        rows = saved()
        r = client.get("/api/schedules/s1/zone/view", params={"genres": "요리", "now": "09:00"})
        assert r.status_code == 200
        body = r.json()
        assert body["items"] or body["notes"].get("ZONE")
        assert all(i["start"] >= "2026-12-01T09:00" or i["kind"] == "pick" for i in body["items"])
        assert saved() == rows
        assert (
            client.get("/api/schedules/s1", params={"date": "2026-12-01"}).json()["items"] == before["items"]
        )
    finally:
        app.dependency_overrides.pop(get_session, None)
