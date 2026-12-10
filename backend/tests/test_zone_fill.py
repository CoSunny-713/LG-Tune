"""ZONE 자동 편성: 적합 기준선 → 영상 채우기(LG 30%·하루 한 번·개인화) → 광고 자리 → 응답 칸."""

import json
from datetime import date, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace

import pytest

from app.zone import ads, config, fill, planner
from app.zone import eval as zone_eval
from app.zone.planner import Slot
from app.zone.reader import Cand, DayView, Log
from app.zone.themes import BY_KEY, FACETS

DAY = date(2026, 12, 1)
FOOD = [BY_KEY["food"]]


def t(h, m=0):
    return datetime(2026, 12, 1, h, m)


def live(pid, h, m, mins, score=0.5, title="한국인의 밥상"):
    p = SimpleNamespace(
        id=pid, title=title, series_key=pid, genre="요리", genres=["요리"],
        start=t(h, m), end=t(h, m) + timedelta(minutes=mins), channel_id="KBS1",
    )  # fmt: skip
    return Cand(p, score, 9)


def view(cands=(), logs=(), sid="s1", day=DAY):
    return DayView(SimpleNamespace(id=sid), day, t(6), t(22), list(cands), list(logs))


def lg(i, mins):
    return SimpleNamespace(id=f"lg-{i}", title=f"LG채널 요리 {i}", genre="요리", genres=["요리"], cast=[],
                           duration_min=mins, source="LG채널")  # fmt: skip


def compose(v, lg_rows=(), signals=()):
    return fill.compose(v, FOOD, planner.build(v, FOOD, signals, fit=True), list(lg_rows), signals)


def span(x):
    return (x.program.start, x.program.end) if isinstance(x, Slot) else (x.start, x.end)


def blocks(out, source=None):
    return [x for x in out if not isinstance(x, Slot) and (source is None or x.source == source)]


def test_fit_cut_only_when_asked():
    v = view([live("low", 9, 0, 60, score=0.1), live("short", 12, 0, 10), live("ok", 14, 0, 60)])
    assert [s.program.id for s in planner.build(v, FOOD, fit=True)] == ["ok"]
    assert {s.program.id for s in planner.build(v, FOOD)} == {
        "low",
        "short",
        "ok",
    }  # 조합 ZONE 제안 쪽 그대로


def test_no_overlap_inside_waking_hours_and_each_video_once():
    out = compose(view([live("a", 9, 0, 60), live("b", 13, 0, 60)]), [lg(1, 25), lg(2, 40)])
    spans = [span(x) for x in out]
    assert all(a[1] <= b[0] for a, b in pairwise(spans))
    assert all(t(6) <= s and e <= t(22) for s, e in spans)
    ids = [x.ref_id for x in blocks(out) if x.source != "ad"]
    assert ids and len(ids) == len(set(ids))


def test_gap_limits():
    v = view([live("a", 6, 4, 60), live("b", 7, 5, 120, title="다른 방송")])  # 구간 4분·1분
    out = compose(v)
    assert not [x for x in blocks(out) if x.source != "ad" and x.start < t(7, 5)]
    out = compose(view([live("c", 14, 0, 60)]))
    for a, b in ((t(6), t(14)), (t(15), t(22))):
        assert (
            1
            <= len([x for x in blocks(out) if x.source != "ad" and a <= x.start < b])
            <= config.GAP_MAX_ITEMS
        )


def test_lg_share_cap_sample_and_no_channel_number():
    out = compose(view([live("a", 12, 0, 60)]), [lg(i, 60) for i in range(8)])
    free = 16 * 60 - 60
    got = blocks(out, "lgch")
    assert got and sum(x.minutes for x in got) <= config.LG_SHARE_MAX * free
    assert all(x.sample and x.embed_url is None for x in got)


def test_empty_when_pool_runs_out(monkeypatch):
    one = fill.Video("yt:only", "youtube", "하나", "ch", "", (), ("food",), 30.0)
    monkeypatch.setattr(fill, "youtube_pool", lambda: {"food": (one,)})
    monkeypatch.setattr(fill, "lg_samples", lambda: ())
    got = [x for x in blocks(compose(view([live("a", 12, 0, 60)]))) if x.source != "ad"]
    assert [x.ref_id for x in got] == ["yt:only"]  # 되풀이하지 않고 비워 둠


def test_one_long_beats_several_short():
    vs = [
        fill.Video(f"v{i}", "youtube", "", "", "", (), ("food",), m) for i, m in enumerate((58, 19, 19, 19))
    ]
    scores = {v.id: (0.5, "") for v in vs}
    assert [v.id for v in fill.best_combo(vs, scores, 60, 0)] == ["v0"]


def test_personal_order_and_reasons():
    log = Log(
        "k", "식객 허영만의 백반기행", "요리", ["요리"], datetime(2026, 11, 30, 12), 50, "chosen", False
    )
    pool = fill.candidates(FOOD, [])
    fan, other = fill.scorer(view(logs=[log]), FOOD, [], set()), fill.scorer(view(sid="s2"), FOOD, [], set())

    def top(s):
        return [v.id for v in sorted(pool, key=lambda v: -s(v)[0])[:15]]

    assert top(fan) != top(other)
    assert any("자주 보신" in fan(v)[1] or "즐겨 보신" in fan(v)[1] for v in pool)


def test_recent_videos_are_penalized():
    first = fill.video_ids(compose(view()))
    assert fill.video_ids(compose(view())) == first  # 같은 입력이면 같은 편성 (기억 없음)
    v = view()
    again = fill.video_ids(fill.compose(v, FOOD, [], [], (), recent=first))
    assert again and len(again & first) < len(first) / 2


def test_reason_says_the_real_cause():
    log = Log("k", "한국인의 밥상", "요리", ["요리"], datetime(2026, 11, 30, 12), 50, "chosen", False)
    seen = fill.Video("a", "youtube", "봄 밥상", "ch", "한국인의 밥상", (), ("food",), 30)
    other = fill.Video("b", "youtube", "아무 영상", "ch", "", (), ("food",), 30)
    picked = fill.Video("c", "youtube", "시장 구경", "ch", "", ("시장",), ("food",), 30)
    score = fill.scorer(view(logs=[log]), FOOD, [planner.Signal("시장", "deeper", DAY)], set())
    assert score(seen)[1] == "즐겨 보시는 ‘한국인의 밥상’ 영상이에요"
    assert score(picked)[1] == f"고르신 ‘{FACETS['시장']['say']}’ 영상이에요"
    assert score(other)[1] == "요리 주제 영상이에요"


def test_lg_samples_file():
    rows = json.loads(fill.LG_SAMPLE_FILE.read_text(encoding="utf-8"))["items"]
    for z in ("food", "travel", "memory", "culture"):
        mine = [r for r in rows if r["zone"] == z]
        assert len(mine) == 12
    for r in rows:
        assert r["sample"] and r["title"].startswith("[샘플]") and r["channel_number"] is None
        assert 20 <= r["duration_min"] <= 40 and set(r["facets"]) <= set(FACETS)


def test_theme_false_positives():
    from app.zone.themes import themes_of

    def got(title, genre, channel="KBS1"):
        return themes_of(SimpleNamespace(title=title, genre=genre, genres=[genre], channel_id=channel))

    assert "food" not in got("하림 The미식 장인라면 PBA 챔피언십", "스포츠")
    assert "culture" not in got("중계방송 국정원장 후보자 청문회", "교양")
    assert "travel" not in got("드럼번 마을의 미스터리", "드라마") and "travel" not in got(
        "풍경속에 가요산책", "트로트"
    )
    assert "memory" not in got("더 마스터피스", "트로트", "한경arteTV") and "memory" in got(
        "가요무대", "트로트"
    )


def test_one_program_or_channel_is_capped():
    same = [live(f"c{i}", 6 + 2 * i, 0, 110, title=f"요리 {i}") for i in range(4)]  # 한 채널 7시간
    long = live("long", 15, 0, 360, title="맛집 마라톤")  # 한 프로그램 6시간
    long.program.channel_id = "SBS"
    out = planner.build(view([*same, long]), FOOD, fit=True)
    cap = config.SERIES_SHARE_MAX * 16 * 60
    assert "long" not in [x.program.id for x in out]
    assert sum(x.minutes for x in out if x.program.channel_id == "KBS1") <= cap
    assert len(planner.build(view([*same, long]), FOOD)) > len(out)  # 조합 ZONE 제안 쪽은 그대로


def test_video_channel_cap_leaves_empty(monkeypatch):
    many = tuple(
        fill.Video(f"v{i}", "youtube", f"영상 {i}", "한 채널", "", (), ("food",), 55.0) for i in range(30)
    )
    monkeypatch.setattr(fill, "youtube_pool", lambda: {"food": many})
    monkeypatch.setattr(fill, "lg_samples", lambda: ())
    got = blocks(compose(view()), "youtube")
    assert got and sum(x.minutes for x in got) <= config.SERIES_SHARE_MAX * 16 * 60


def test_memory_prefers_old_and_limits_stage_shows(monkeypatch):
    from app.zone import limits

    assert (
        limits.is_stage("미스터트롯3 TOP7 무대")
        and not limits.is_stage("가요무대")
        and limits.is_old("[#전원일기] 420화")
    )
    stage = [
        fill.Video(f"s{i}", "youtube", f"미스트롯 무대 {i}", f"ch{i}", "", (), ("memory",), 55.0)
        for i in range(12)
    ]
    old = [
        fill.Video(f"o{i}", "youtube", f"전원일기 {i}화", f"옛{i}", "", (), ("memory",), 55.0)
        for i in range(3)
    ]
    monkeypatch.setattr(fill, "youtube_pool", lambda: {"memory": (*stage, *old)})
    monkeypatch.setattr(config, "VIDEO_ROTATE_PENALTY", 0.0)  # 옛 것 가산만 본다
    monkeypatch.setattr(fill, "lg_samples", lambda: ())
    shows = blocks(fill.compose(view(), [BY_KEY["memory"]], [], []), "youtube")
    assert {o.id for o in old} <= {x.ref_id for x in shows}
    assert sum(x.minutes for x in shows if x.ref_id.startswith("s")) <= config.SHOW_STAGE_SHARE_MAX * 16 * 60


def test_travel_drops_sports_events_only():
    from app.zone.themes import themes_of

    def got(title):
        return themes_of(SimpleNamespace(title=title, genre="스포츠", genres=["스포츠"], channel_id="SPOTV"))

    assert "travel" not in got("마을 배 당구 챔피언십") and "travel" not in got("여행컵 결승")
    assert "travel" in got("아폴로의 트래블앤트레킹") and "travel" in got("풍경이 있는 낚시터")


def test_one_facet_is_capped():
    hobby = [live(f"h{i}", 6 + 2 * i, 0, 110, title=f"바둑 {i}") for i in range(7)]
    for i, c in enumerate(hobby):
        c.program.channel_id, c.program.genre, c.program.genres = f"ch{i}", "취미", ["취미"]
    got = planner.build(view(hobby), [BY_KEY["culture"]], fit=True)
    assert got and sum(x.minutes for x in got) <= config.FACET_SHARE_MAX * 16 * 60


def test_culture_and_travel_exclusions():
    from app.zone.themes import themes_of

    def got(title, genre, channel="KBS1"):
        return themes_of(SimpleNamespace(title=title, genre=genre, genres=[genre], channel_id=channel))

    assert "culture" not in got("건강한가요", "트로트", "SBS")
    assert "culture" not in got("스타프로리그 2012", "취미", "OGN") and "culture" in got(
        "바둑 명국", "취미", "바둑TV"
    )
    assert "travel" not in got("마을 배구 올스타", "스포츠") and "travel" in got("주말 캠핑 트레킹", "스포츠")


def test_video_filter_rules():
    from app.zone.video_filter import DROP_IDS, unfit

    assert unfit("food", "초등학생 요리 대장", "EBS") == "어린이"
    assert (
        unfit("travel", "충격의 여행지", "EBS") == "자극적"
        and unfit("memory", "특가 앨범 광고", "x") == "광고성"
    )
    assert unfit("food", "편스토랑 레시피", "KBS") == "무대·연예인" and not unfit(
        "memory", "미스트롯 무대 모음", "TV"
    )
    assert not unfit("culture", "30년 된 정원의 사계절", "EBS")
    assert unfit("memory", "누나의 남자친구가 50살 우리 아빠였다", "KBS") == "자극적"
    assert unfit("food", "가성비 횟감", "EBS") == "광고성"
    # 프로그램 이름·낱말 일부는 안 걸림
    for theme, ok in (("culture", "혈압 관리 | 생로병사의 비밀"), ("food", "담양 죽순 밥상"), ("food", "바지락 칼국수 맛집"),
                      ("food", "광장시장 마약김밥"), ("food", "동네 한의원 이야기"), ("food", "전복죽이 일품"), ("food", "호박죽은 따뜻해")):  # fmt: skip
        assert not unfit(theme, ok, "KBS"), ok
    assert (
        unfit("food", "칼을 든 남자", "x")
        and unfit("travel", "죽음의 계곡", "x")
        and unfit("food", "마약 사건", "x")
    )
    assert unfit("food", "아무 제목", "x", video_id=next(iter(DROP_IDS))) == "검토 제외"
    from app.zone.video_filter import KEEP_IDS

    assert len(KEEP_IDS) == 13 and not KEEP_IDS & DROP_IDS
    pool_ids = {v.id.removeprefix("yt:") for vs in fill.youtube_pool().values() for v in vs}
    assert not pool_ids & DROP_IDS


def test_lg_contents_titles_are_marked_sample_but_broadcasts_are_not():
    out = compose(view([live("a", 12, 0, 60)]), [lg(1, 25)])
    assert fill.sample_title("[샘플] 이미 있음") == "[샘플] 이미 있음"
    assert all(v.title.startswith("[샘플] ") for v in fill.lg_videos([lg(1, 25)]))
    assert all(x.title.startswith("[샘플] ") for x in blocks(out, "lgch"))
    assert not any(x.program.title.startswith("[샘플]") for x in out if isinstance(x, Slot))


def test_past_days_are_recomputed_for_repeats(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIDEO_RECOMPUTE_DAYS", config.VIDEO_REPEAT_DAYS)  # 기본은 꺼 둠
    """이틀치 편성이 있으면 둘째 날은 첫날 영상을 (같은 입력으로 다시 계산해) 피한다. 요청 순서와 무관."""
    from app.api.schedules import open_session
    from app.models.db import Program
    from app.zone.service import zone_schedule

    s = next(open_session(tmp_path / "r.db"))
    base = list(s.query(Program))
    for p in base:
        s.add(Program(id=p.id + "-d2", channel_id=p.channel_id, title=p.title, series_key=p.series_key, genre=p.genre,
                      genres=list(p.genres or []), cast=[], start=p.start + timedelta(days=1), end=p.end + timedelta(days=1)))  # fmt: skip
    s.commit()

    def ids(day):
        return {
            i.program_id
            for i in zone_schedule(s, "s1", "theme:food", day, None).items
            if i.source == "youtube"
        }

    second = ids(DAY + timedelta(days=1))  # 첫날을 부른 적 없어도
    first = ids(DAY)
    assert first and second and len(first & second) <= 1
    assert ids(DAY + timedelta(days=1)) == second
    s.close()


def test_ads_only_between_videos_or_before_live_and_rate_limited():
    out = compose(view([live("a", 9, 0, 60), live("b", 13, 0, 90), live("c", 19, 0, 60)]), [lg(1, 25)])
    got = blocks(out, "ad")
    assert got
    for i, x in enumerate(out):
        if isinstance(x, Slot) or x.source != "ad":
            continue
        before = next(y for y in reversed(out[:i]) if isinstance(y, Slot) or y.source != "ad")
        assert not isinstance(before, Slot)  # 실시간 바로 뒤엔 안 넣음
        assert config.AD_MIN_SEC <= (x.end - x.start).total_seconds() <= config.AD_MAX_SEC
        assert not any(s <= x.start < e for s, e in (span(y) for y in out if isinstance(y, Slot)))
    starts, run, per_hour = [], 0, {}
    for x in out:
        is_ad = not isinstance(x, Slot) and x.source == "ad"
        run = run + 1 if is_ad else 0
        assert run <= config.AD_BREAK_MAX_ITEMS
        if run == 1:
            starts.append(x.start.replace(minute=0, second=0, microsecond=0))
    for h in starts:
        per_hour[h] = per_hour.get(h, 0) + 1
    assert max(per_hour.values()) <= config.AD_BREAKS_PER_HOUR_MAX


def test_one_break_does_not_repeat_a_product():
    breaks = ads.Breaks("s1", DAY, ["food"])
    by_id = {a["id"]: a["product"] for a in ads.pool()}
    for h in range(6, 22):
        got = breaks.take(t(h), 120)
        assert len({by_id[x.ref_id.split(":")[1]] for x in got}) == len(got)


def test_sample_ad_slot_without_pool(monkeypatch):
    monkeypatch.setattr(ads, "pool", lambda: ())
    got = ads.Breaks("s1", DAY, ["food"]).take(t(10), 90)
    assert [(x.title, x.sample, x.embed_url) for x in got] == [("샘플 광고", True, None)]


def test_zone_themed_ads_first():
    got = ads.Breaks("s1", DAY, ["food"]).take(t(10), 120)
    food = {a["id"] for a in ads.pool() if "food" in a["zones"]}
    assert got and all(x.ref_id.split(":")[1] in food for x in got)


@pytest.mark.parametrize("name,key", [("video_pool.json", "videos"), ("ad_pool.json", "ads")])
def test_pool_files(name, key):
    rows = json.loads((fill.POOL_FILE.parent / name).read_text(encoding="utf-8"))[key]
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)) and all(
        r["checked"] and r["duration_sec"] and r["embed_url"] for r in rows
    )
    if key == "videos":
        for z in ("food", "travel", "memory", "culture"):
            mine = [r for r in rows if r["zone"] == z]
            assert 60 <= len(mine) <= 90 and 2 * sum(r["duration_sec"] >= 1200 for r in mine) >= len(mine)
            assert all(r["facets"] and set(r["facets"]) <= set(FACETS) for r in mine)
    else:
        assert all(15 <= r["duration_sec"] <= 60 and r["zones"] for r in rows)


def test_schedule_metrics():
    items = [
        SimpleNamespace(source=s, program_id=i, start=t(h, m), end=t(h2, m2), score=sc, themes=th)
        for s, i, h, m, h2, m2, sc, th in (
            ("live", "a", 6, 0, 7, 0, 0.4, ["food"]),
            ("youtube", "yt:b", 7, 0, 7, 30, 0.6, ["food"]),
            ("ad", "ad:x:1", 7, 30, 7, 31, 0.0, []),
        )
    ]
    m = zone_eval.schedule_metrics(items, t(6), t(8), ["food"])
    assert m["min_live"] == 60 and m["min_youtube"] == 30 and m["min_ad"] == 1 and m["min_lgch"] == 0
    assert m["theme_fill"] == 1.0 and m["empty"] == 29 and m["longest"] == 29 and m["score"] == 0.5
    assert m["switches_per_hour"] == pytest.approx(1 / (91 / 60))


def test_api_items_have_source_fields(tmp_path):
    from fastapi.testclient import TestClient

    from app.api.schedules import get_session, open_session
    from app.main import app

    app.dependency_overrides[get_session] = lambda: (yield from open_session(tmp_path / "z.db"))
    try:
        c = TestClient(app)
        items = c.get("/api/zones/s1/theme:food", params={"date": "2026-12-01"}).json()["items"]
        card = c.get("/api/zones/s1", params={"date": "2026-12-01", "at": "2026-12-01T06:05:00"}).json()
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert {i["source"] for i in items} >= {"youtube"}
    for i in items:
        if i["source"] == "youtube":
            assert i["label"] == "유튜브" and i["embed_url"] and i["channel_number"] is None and i["why"]
        if i["source"] == "ad":
            assert i["label"].startswith("광고")
        if i["source"] == "lgch":
            assert i["sample"] and i["label"] == "LG채널 · 샘플"
    food = next(z for z in card["zones"] if z["ref"] == "theme:food")
    assert food["now"] and food["now"]["program_id"] in {i["program_id"] for i in items}
