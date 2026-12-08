"""엔진 v2: 네트워크 없이, 손으로 만든 방송과 공통 샘플로."""

from datetime import date, datetime, timedelta
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine.rules import RuleSet
from app.engine_v2 import config
from app.engine_v2.content import FOREIGN, KIDS_EDU, unfit_kind
from app.engine_v2.planner import build_plan, judge
from app.engine_v2.profile import build_profile
from app.main import app
from app.models.db import Program, Senior, WatchLog
from app.settings import settings

DAY = date(2026, 12, 4)


def prog(pid, hour, minutes=60, title=None, series=None, ch="KBS1", genre="드라마", cast=None, minute=0):
    start = datetime(2026, 12, 4, hour, minute)
    return Program(
        id=pid,
        channel_id=ch,
        title=title or f"방송 {pid}",
        series_key=series or f"title:{pid}",
        genre=genre,
        genres=[genre],
        start=start,
        end=start + timedelta(minutes=minutes),
        cast=cast or [],
        is_new=False,
        is_live=False,
    )


def senior(**seed):
    return Senior(
        id="t", name="시험", age=75, wake_time="06:00", sleep_time="22:00", seed_prefs=seed, family_picks=[]
    )


def log(series, ch="KBS1", minutes=40, title_key=None):
    return WatchLog(
        senior_id="t",
        channel_id=ch,
        series_key=title_key or series,
        genre="교양",
        genres=["교양"],
        cast=[],
        started_at=datetime(2026, 12, 3, 9),
        watched_min=minutes,
        how_started="chosen",
        cancelled=False,
    )


def why(programs, s, logs=()):
    judged, _ = judge(programs, s, build_profile(list(logs), s, DAY), RuleSet([], DAY), DAY)
    return {j.program.id: j.why_out for j in judged}


def test_unfit_kinds():
    assert unfit_kind("Peppa Pig", "EBS1") == FOREIGN
    assert unfit_kind("[수능 빌드업] 통합과학", "EBS1") == KIDS_EDU
    assert unfit_kind("왕초보 영어", "EBS English") == KIDS_EDU
    assert unfit_kind("성인가요 콘서트", "가요TV") is None


def test_unfit_dropped_without_signal_kept_with_signal():
    ps = [prog("bbc", 9, title="BBC News", ch="BBC News"), prog("drama", 10)]
    assert why(ps, senior(genres=["드라마"]))["bbc"] == "취향 밖 외국어"
    # 외국어 방송을 실제로 본 기록이 있으면 신호가 있는 것
    assert why(ps, senior(genres=["드라마"]), [log("title:bbcnews", ch="BBC News")])["bbc"] in (
        None,
        "기준점 미만",
    )
    # 그 시리즈를 좋아한다고 말했으면 신호
    assert why(ps, senior(series=["title:bbc"]))["bbc"] is None


def test_sleep_overrun_limit():
    ps = [
        prog("ok", 21, minutes=60 + config.SLEEP_OVERRUN_MAX_MIN),
        prog("late", 21, minutes=61 + config.SLEEP_OVERRUN_MAX_MIN),
    ]
    w = why(ps, senior(genres=["드라마"]))
    assert w["ok"] != "취침을 크게 넘김" and w["late"] == "취침을 크게 넘김"


def test_one_airing_per_series_keeps_best():
    ps = [prog("a1", 9, series="title:same"), prog("a2", 15, series="title:same"), prog("b", 12)]
    w = why(ps, senior(series=["title:same"], genres=["드라마"]))
    kept = [k for k in ("a1", "a2") if w[k] is None]
    assert len(kept) == 1 and w[{"a1": "a2", "a2": "a1"}[kept[0]]] == "같은 시리즈 다른 시간"


def test_plan_has_no_overlap_and_no_repeated_series():
    ps = [prog(f"p{h}", h, series=f"title:s{h % 3}") for h in range(6, 22)]
    s = senior(genres=["드라마"])
    plan = build_plan(ps, [], s, build_profile([], s, DAY), RuleSet([], DAY), DAY)
    picks = [e for e in plan if e.kind == "pick"]
    assert all(a.end <= b.start for a, b in pairwise(picks))
    series = [e.source.series_key for e in picks]
    assert len(series) == len(set(series))


@pytest.fixture
def v2_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "engine_version", "v2")

    def session_on_tmp_db():
        yield from open_session(tmp_path / "t.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


@pytest.fixture
def v1_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "engine_version", "v1")

    def session_on_tmp_db():
        yield from open_session(tmp_path / "t.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def test_engine_version_v1_still_works(v1_client):
    """ENGINE_VERSION=v1 이면 기본이 v2 여도 이전 엔진이 같은 모양으로 답한다."""
    r = v1_client.get("/api/schedules/s1", params={"date": "2026-12-01"})
    assert r.status_code == 200
    body = r.json()
    assert body["senior_id"] == "s1" and body["items"]
    keys = {"program_id", "channel_id", "channel_number", "title", "start", "end", "score", "reason", "kind"}
    assert keys <= set(body["items"][0])


@pytest.mark.parametrize("senior_id", ["s1", "s2", "s3"])
def test_api_shape_same_with_v2(v2_client, senior_id):
    r = v2_client.get(f"/api/schedules/{senior_id}", params={"date": "2026-12-01"})
    assert r.status_code == 200
    body = r.json()
    assert {"senior_id", "date", "items"} <= set(body)  # 합친 브랜치 하루표 응답엔 empty_reason(D61)도 있음
    for item in body["items"]:
        assert set(item) == {
            "program_id",
            "channel_id",
            "channel_number",
            "title",
            "start",
            "end",
            "score",
            "reason",
            "kind",
        }


def test_view_page_uses_v2(v2_client):
    r = v2_client.get("/api/schedules/s1/view", params={"date": "2026-12-01"})
    assert r.status_code == 200
    assert '"engine": "v2"' in r.text


# ── 2단계: 앎/모름 점수, 근거 있는 이유 ──


def test_unknown_cast_is_not_boosted_like_v1():
    """v1 은 출연진을 모르면 나머지를 ÷0.75 해서 오히려 유리했다. v2 는 평균 기대값으로 채움."""
    from app.engine_v2.scoring import score_all

    s = senior(genres=["드라마"], cast=["홍길동"])
    ps = [prog("known0", 9, cast=["다른사람"]), prog("unknown", 10), prog("liked", 11, cast=["홍길동"])]
    sc = score_all(ps, build_profile([], s, DAY), [])
    assert sc["liked"].score > sc["unknown"].score >= sc["known0"].score
    assert sc["unknown"].known["cast"] is False and sc["known0"].known["cast"] is True


def _reason_of(pid, ps, s, logs=()):
    from app.engine_v2.reason import make_reason

    profile = build_profile(list(logs), s, DAY)
    plan = build_plan(ps, [], s, profile, RuleSet([], DAY), DAY)
    return {e.program_id: make_reason(e, profile) for e in plan}.get(pid)


def test_reason_from_settings_is_not_called_habit():
    ps = [prog("fav", 9, series="title:fav")]
    assert _reason_of("fav", ps, senior(series=["title:fav"])) == "좋아하신다고 한 프로그램이에요"


def test_reason_from_logs_is_habit():
    ps = [prog("fav", 9, series="title:fav")]
    s = senior()
    logs = [log("title:fav") for _ in range(20)]  # 기록이 적으면 v1 취향표가 기록을 거의 안 믿음 (n/(n+10))
    for lg in logs:
        lg.genre, lg.genres = "드라마", ["드라마"]
    r = _reason_of("fav", ps, s, logs)
    assert r in ("자주 보시는 프로그램이에요", "이 시간에 자주 보시는 방송이에요")


def test_no_evidence_gives_population_reason_not_personal():
    ps = [prog(f"p{h}", h) for h in range(8, 14)]
    s = senior()
    reasons = {_reason_of(f"p{h}", ps, s) for h in range(8, 14)} - {None}
    assert reasons
    assert all(r.startswith(("많은 분이 즐겨 보는", "오늘 볼 만한")) or "에서 하는" in r for r in reasons)
    assert not any("자주 보시는" in r or "좋아하시" in r for r in reasons)


# ── 3단계: 집단 사전값·탐색 ──


def test_personal_share_grows_with_information():
    from app.engine_v2.prior import personal_share

    assert personal_share(0, {}) == 0.0
    assert 0 < personal_share(0, {"genres": ["드라마"]}) < personal_share(5, {"genres": ["드라마"]}) < 1


def test_prior_prefers_terrestrial_popular_series():
    from app.engine_v2.prior import priors

    ps = [prog("kbs", 19, ch="KBS1"), prog("small", 19, ch="작은채널")]
    ps += [prog(f"kbs{i}", 8 + i, ch=f"채널{i}", series="title:kbs") for i in range(3)]  # 여러 채널에서 방송
    pr = priors(ps)
    assert pr["kbs"].value > pr["small"].value


def test_exploration_mixes_genres_without_history():
    genres = ["드라마", "뉴스", "교양", "트로트"]
    ps = [prog(f"p{h}", h, genre=genres[h % 4], ch="KBS1") for h in range(6, 22)]
    s = senior()
    plan = build_plan(ps, [], s, build_profile([], s, DAY), RuleSet([], DAY), DAY)
    picked = {e.source.genre for e in plan if e.kind == "pick"}
    assert len(picked) >= 3


# ── 3c: 개인 우선·강한 선호 시리즈 보장 ──


def test_strong_series_from_settings_is_guaranteed_once_a_day():
    from app.engine.rules import RuleSet as RS

    ps = [prog("fav", 9, series="title:fav", ch="작은채널")]
    ps += [prog(f"x{h}", h, ch="KBS1", genre="뉴스") for h in range(6, 22) if h != 9]
    s = senior(series=["title:fav"])
    profile = build_profile([], s, DAY)
    assert profile.strong_series == ["title:fav"]
    plan = build_plan(ps, [], s, profile, RS([], DAY), DAY)
    assert "fav" in {e.program_id for e in plan if e.kind == "pick"}


def test_strong_series_from_logs_needs_enough_watching():
    s = senior()
    short = [log("title:a", minutes=20)]
    long = [log("title:b", minutes=45), log("title:b", minutes=30)]
    assert build_profile(short, s, DAY).strong_series == []
    assert build_profile(long, s, DAY).strong_series == ["title:b"]


def test_personal_first_prior_cannot_lower_logged_favorite():
    from app.engine_v2.scoring import score_all

    s = senior()
    logs = [log("title:fav", ch="작은채널") for _ in range(8)]
    for lg in logs:
        lg.genre, lg.genres = "드라마", ["드라마"]
    ps = [prog("fav", 9, series="title:fav", ch="작은채널"), prog("kbs", 19, ch="KBS1")]
    sc = score_all(ps, build_profile(logs, s, DAY), [])
    assert sc["fav"].score >= sc["fav"].personal - 1e-9


# ── 3d: 방송 시간 고르기 ──


def _extra(**eps):
    from app.engine_v2.extra import Extra, ProgramExtra

    return Extra(programs={pid: ProgramExtra(**kw) for pid, kw in eps.items()})


def _log_at(series, hour, minutes=45):
    lg = log(series)
    lg.started_at = datetime(2026, 12, 3, hour)
    lg.watched_min = minutes
    return lg


def test_airing_closest_to_usual_time_is_kept():
    s = senior()
    logs = [_log_at("title:fav", 19), _log_at("title:fav", 19)]
    logs[0].started_at = datetime(2026, 12, 2, 19)  # 하루에 한 번씩 이틀 → 몰아보기(하루 여러 번)가 아님
    ps = [prog("am", 8, series="title:fav"), prog("pm", 19, series="title:fav")]
    why_ = {
        j.program.id: j.why_out for j in judge(ps, s, build_profile(logs, s, DAY), RuleSet([], DAY), DAY)[0]
    }
    assert why_["pm"] != "같은 시리즈 다른 시간" and why_["am"] == "같은 시리즈 다른 시간"


def test_binge_series_gets_as_many_airings_as_usual_per_day_with_different_episodes(monkeypatch):
    s = senior()
    # 이 시리즈를 본 날마다 하루 2번씩 본 기록 (직접 고름, 60분 이상 → 강한 선호)
    logs = []
    for day in (1, 2, 3):
        for hour in (9, 15):
            lg = _log_at("title:fav", hour, 40)
            lg.started_at = datetime(2026, 12, day, hour)
            logs.append(lg)
    profile = build_profile(logs, s, DAY)
    assert profile.series_per_day["title:fav"] == 2.0
    ps = [
        prog("a", 9, series="title:fav"),
        prog("b", 15, series="title:fav"),
        prog("c", 20, series="title:fav"),
    ]

    def kept(extra):
        judged, _ = judge(ps, s, profile, RuleSet([], DAY), DAY, extra)
        return {j.program.id for j in judged if j.why_out is None or j.why_out == "기준점 미만"}

    assert (
        len(kept(_extra(a={"episode": "5"}, b={"episode": "5"}, c={"episode": "5"}))) == 1
    )  # 같은 회차는 1번
    assert (
        len(kept(_extra(a={"episode": "5"}, b={"episode": "6"}, c={"episode": "7"}))) == 2
    )  # 하루 평균 2번만큼
    assert len(kept(None)) == 1  # 회차를 모르면 같은 회차인지 알 수 없어 몰아보기에 안 씀 (기본값)
    monkeypatch.setattr(config, "BINGE_UNKNOWN_EPISODES", True)
    assert len(kept(None)) == 2  # 켜면: 회차를 몰라도 겹치지 않는 것만, 평균 횟수 2번까지


def test_series_without_logs_gets_one_airing_only():
    s = senior(series=["title:fav"])  # 설정으로만 앎 → 기록이 없으면 1번
    profile = build_profile([], s, DAY)
    ps = [prog("a", 9, series="title:fav"), prog("b", 15, series="title:fav")]
    judged, _ = judge(ps, s, profile, RuleSet([], DAY), DAY, _extra(a={"episode": "5"}, b={"episode": "6"}))
    assert sum(j.why_out != "같은 시리즈 다른 시간" for j in judged) == 1


def test_binge_airings_that_overlap_are_not_both_kept():
    s = senior()
    logs = []
    for day in (1, 2, 3):
        for hour in (9, 15):
            lg = _log_at("title:fav", hour, 40)
            lg.started_at = datetime(2026, 12, day, hour)
            logs.append(lg)
    profile = build_profile(logs, s, DAY)
    ps = [
        prog("a", 9, series="title:fav", ch="A"),
        prog("b", 9, series="title:fav", ch="B", minute=30),
    ]  # 겹침
    judged, _ = judge(ps, s, profile, RuleSet([], DAY), DAY, _extra(a={"episode": "5"}, b={"episode": "6"}))
    assert sum(j.why_out != "같은 시리즈 다른 시간" for j in judged) == 1


def test_binge_guarantees_all_kept_airings_within_budget():
    s = senior()
    logs = []
    for day in (1, 2, 3):
        for hour in (9, 15):
            lg = _log_at("title:fav", hour, 120)  # 하루 240분 → 예산 120분
            lg.started_at = datetime(2026, 12, day, hour)
            logs.append(lg)
    profile = build_profile(logs, s, DAY)
    ps = [prog("a", 9, series="title:fav"), prog("b", 15, series="title:fav")]
    judged, _ = judge(ps, s, profile, RuleSet([], DAY), DAY, _extra(a={"episode": "5"}, b={"episode": "6"}))
    assert {j.program.id for j in judged if j.guaranteed} == {"a", "b"}


def test_first_run_preferred_over_rerun():
    s = senior()
    ps = [prog("rerun", 9, series="title:x"), prog("first", 15, series="title:x")]
    extra = _extra(rerun={"is_rerun": True}, first={"is_rerun": False})
    judged, _ = judge(ps, s, build_profile([], s, DAY), RuleSet([], DAY), DAY, extra)
    sc = {j.program.id: j.score for j in judged}
    assert sc["first"] > sc["rerun"]


# ── 3e: 사람별 기준점·빈 시간 ──


def test_floor_follows_the_persons_score_distribution():
    from app.engine_v2.planner import person_floor

    low = person_floor([0.10, 0.12, 0.15, 0.20, 0.25])
    high = person_floor([0.5, 0.6, 0.7, 0.8, 0.9])
    assert low < high
    assert person_floor([0.0, 0.01]) == config.FLOOR_MIN  # 전부 낮아도 바닥은 유지
    assert person_floor([]) == config.FLOOR_MIN


def test_gap_is_filled_by_next_best_candidate_before_lg():
    from app.models.db import LgContent

    ps = [prog("fav", 9, series="title:fav", ch="KBS1"), prog("later", 13, series="title:later", ch="MBC")]
    # 비슷한 점수의 다른 후보들 (하루에는 후보가 많아서 '하위 30%'가 한두 개를 잘라내지 않음)
    ps += [prog(f"o{h}", h, series=f"title:o{h}", ch="MBC") for h in (6, 7, 15, 16, 17, 18, 19, 20)]
    lg = [LgContent(id="lg1", title="LG 채널", genre="교양", cast=[], duration_min=60, source="LG채널")]
    s = senior(series=["title:fav"])
    plan = build_plan(ps, lg, s, build_profile([], s, DAY), RuleSet([], DAY), DAY)
    kinds = {e.program_id: e.kind for e in plan}
    assert kinds.get("later") == "pick"  # 남은 후보가 빈 시간을 메움
    # 후보가 들어가는 빈 시간에는 LG 콘텐츠가 들어가지 않음
    later = next(e for e in plan if e.program_id == "later")
    assert not any(e.kind == "lg" and e.start < later.end and later.start < e.end for e in plan)


# ── 3f: 탐색은 설정도 기록도 없을 때만 ──


def _mixed_day():
    genres = ["드라마", "뉴스", "교양", "트로트"]
    return [prog(f"p{h}", h, genre=genres[h % 4], ch="KBS1") for h in range(6, 22)]


def test_explore_mixes_genres_only_without_settings_or_logs():
    ps = _mixed_day()
    nothing = senior()
    picked = {
        e.source.genre
        for e in build_plan(ps, [], nothing, build_profile([], nothing, DAY), RuleSet([], DAY), DAY)
        if e.kind == "pick"
    }
    assert len(picked) >= 3  # 아무 정보도 없으면 섞음
    said = senior(genres=["드라마"])
    plan = build_plan(ps, [], said, build_profile([], said, DAY), RuleSet([], DAY), DAY)
    genres = [e.source.genre for e in plan if e.kind == "pick"]
    assert genres.count("드라마") >= max(genres.count(g) for g in set(genres))  # 말한 장르를 따름


def test_one_setting_item_outweighs_population_prior():
    from app.engine_v2.prior import personal_share

    assert personal_share(0, {"genres": ["드라마"]}) > 0.5


# ── 3g: 채널 분류·시청 등급 기준 부적합 판정 ──


def test_unfit_by_channel_flags_and_rating_before_title():
    from app.engine_v2.extra import ChannelExtra

    kids = ChannelExtra(category="어린이/교육", is_kids=True)
    foreign = ChannelExtra(category="뉴스/경제", is_foreign=True)
    plain = ChannelExtra(category="교양/다큐")
    assert unfit_kind("재미있는 한글 제목", "키즈채널", kids) == KIDS_EDU
    assert unfit_kind("한글 제목 뉴스", "외국채널", foreign) == FOREIGN  # 제목이 한글이어도 외국어 채널
    assert unfit_kind("한글 제목", "KBS1", plain, "19세") == "성인"
    assert unfit_kind("한글 제목", "KBS1", plain, "15세") is None


def test_unfit_falls_back_to_title_rules_without_extra_columns():
    assert unfit_kind("Peppa Pig", "아무채널") == FOREIGN
    assert unfit_kind("한글 제목", "아무채널") is None


def test_judge_uses_channel_flags_from_extra():
    from app.engine_v2.extra import ChannelExtra, Extra

    ps = [prog("k", 9, ch="키즈채널", title="한글 만화")]
    extra = Extra(channels={"키즈채널": ChannelExtra(category="어린이/교육", is_kids=True)})
    s = senior(genres=["드라마"])
    judged, _ = judge(ps, s, build_profile([], s, DAY), RuleSet([], DAY), DAY, extra)
    assert judged[0].why_out == "취향 밖 어린이·교육"
    # 어린이 방송을 실제로 본 기록이 있으면(같은 채널 분류) 신호가 있는 것
    lg = log("title:한글만화", ch="키즈채널")
    judged2, _ = judge(ps, s, build_profile([lg], s, DAY, extra.channels), RuleSet([], DAY), DAY, extra)
    assert judged2[0].why_out != "취향 밖 어린이·교육"


# ── 3h: 외국 콘텐츠·인기·친숙 신호·평소 본 시각 ──


def test_hangul_ratio_rule_for_foreign_titles():
    from app.engine_v2.content import hangul_ratio

    assert (
        hangul_ratio("K-POP 스타") >= config.FOREIGN_HANGUL_RATIO_MAX
    )  # 영문이 섞여도 한글이 충분하면 한국 방송
    assert hangul_ratio("123 456") is None  # 글자가 없으면 판단 안 함
    assert unfit_kind("Hello NHK WORLD JAPAN", "NHK") == FOREIGN
    assert unfit_kind("tvN 월화드라마", "tvN") is None
    assert unfit_kind("MBC 뉴스", "MBC") is None


def test_foreign_by_tmdb_origin_and_channel_share(monkeypatch):
    monkeypatch.setattr(config, "FOREIGN_BY_ORIGIN", True)
    from app.engine_v2.extra import ChannelExtra

    assert unfit_kind("한글 제목", "X", origin="CN") == FOREIGN
    assert unfit_kind("한글 제목", "X", origin="KR") is None
    heavy = ChannelExtra(foreign_share=0.8, foreign_matched=5)
    few = ChannelExtra(foreign_share=1.0, foreign_matched=1)  # 시리즈 하나로는 채널을 판단하지 않음
    assert unfit_kind("한글 제목", "X", heavy) == FOREIGN
    assert unfit_kind("한글 제목", "X", few) is None


def test_foreign_series_excluded_without_signal_but_kept_if_liked(monkeypatch):
    monkeypatch.setattr(config, "FOREIGN_BY_ORIGIN", True)
    from app.engine_v2.extra import Extra

    ps = [prog("cn", 9, title="한글 제목", series="title:cn")]
    extra = Extra(origins={"title:cn": "CN"})
    s = senior(genres=["드라마"])
    judged, _ = judge(ps, s, build_profile([], s, DAY), RuleSet([], DAY), DAY, extra)
    assert judged[0].why_out == "취향 밖 외국어"
    liked = senior(series=["title:cn"])
    judged2, _ = judge(ps, liked, build_profile([], liked, DAY), RuleSet([], DAY), DAY, extra)
    assert judged2[0].why_out is None  # 그 시리즈를 좋아한다고 했으면 신호가 있음


def test_popularity_is_rank_based():
    from app.engine_v2.prior import popularity

    ps = [prog(f"big{i}", 8 + i, series="title:big", ch=f"채널{i}") for i in range(6)]
    ps += [prog("mid", 9, series="title:mid", ch="가"), prog("mid2", 10, series="title:mid", ch="나")]
    ps += [prog("small", 12, series="title:small", ch="다")]
    pop = popularity(ps)
    assert pop["title:big"] == 1.0 and pop["title:small"] == 0.0 and 0 < pop["title:mid"] < 1


def test_prior_rewards_first_run_and_korean_title(monkeypatch):
    monkeypatch.setattr(config, "PRIOR_3H", True)
    from app.engine_v2.extra import Extra, ProgramExtra
    from app.engine_v2.prior import priors

    ps = [
        prog("first", 19, title="한글 드라마", ch="KBS1", series="title:a"),
        prog("rerun", 19, title="한글 드라마", ch="KBS1", series="title:b"),
        prog("eng", 19, title="Some Drama", ch="KBS1", series="title:c"),
    ]
    extra = Extra(
        programs={
            "first": ProgramExtra(is_rerun=False),
            "rerun": ProgramExtra(is_rerun=True),
            "eng": ProgramExtra(is_rerun=False),
        }
    )
    pr = priors(ps, extra)
    assert pr["first"].value > pr["rerun"].value  # 본방 우선
    assert pr["first"].value > pr["eng"].value  # 한글 제목 우선


def test_habit_fallback_picks_airing_near_usual_viewing_time(monkeypatch):
    monkeypatch.setattr(config, "HABIT_FALLBACK", True)
    s = senior(series=["title:fav"])  # 설정으로만 아는 시리즈(그 시리즈 기록은 없음)
    logs = [_log_at("title:other", 19), _log_at("title:other", 19)]
    profile = build_profile(logs, s, DAY)
    assert "title:fav" in profile.strong_series and "title:fav" not in profile.series_minutes
    ps = [prog("am", 8, series="title:fav"), prog("pm", 19, series="title:fav")]
    judged, _ = judge(ps, s, profile, RuleSet([], DAY), DAY)
    sc = {j.program.id: j.score for j in judged}
    assert sc["pm"] > sc["am"]


# ── 3h 부분 스위치 ──


def test_foreign_switch_off_restores_3g_rule(monkeypatch):
    monkeypatch.setattr(config, "FOREIGN_3H", False)
    assert unfit_kind("Hello 한글", "X", origin="CN") is None  # 한글이 한 글자라도 있으면, 제작 국가는 무시
    assert unfit_kind("Hello NHK", "X") == FOREIGN


def test_prior_switch_off_restores_3g_prior(monkeypatch):
    from app.engine_v2.prior import priors

    ps = [prog("a", 19, ch="KBS1", series="title:a"), prog("b", 19, ch="작은채널", series="title:b")]
    monkeypatch.setattr(config, "PRIOR_3H", True)
    on = priors(ps)
    monkeypatch.setattr(config, "PRIOR_3H", False)
    off = priors(ps)
    assert set(on) == set(off) == {"a", "b"}
    assert on["a"].value != off["a"].value  # 구성이 다름 (본방·한글 신호, 순위 인기)
    assert off["a"].value > off["b"].value  # 3g 에서도 지상파가 앞섬


# ── 3i-1: 취향 포화·보장 시간 예산 ──


def test_taste_saturates_without_normalizing_to_the_top_series(monkeypatch):
    monkeypatch.setattr(config, "SATURATE_TASTE", True)
    s = senior()
    logs = [_log_at("title:often", 10, 45) for _ in range(12)] + [
        _log_at("title:some", 11, 45) for _ in range(3)
    ]
    base = build_profile(logs, s, DAY).base
    assert 0.9 < base.series["title:often"] < 1.0  # 많이 봐도 1 을 못 넘고 완만히 수렴
    assert (
        base.series["title:some"] > 0.4
    )  # 덜 본 것이 최댓값 정규화로 0 근처에 눌리지 않음 (v1 은 3/12 = 0.25 쪽)
    assert base.series["title:often"] > base.series["title:some"]


def test_seed_items_count_as_units(monkeypatch):
    monkeypatch.setattr(config, "SATURATE_TASTE", True)
    s = senior(series=["title:said"], genres=["드라마"], cast=["홍길동"])
    base = build_profile([], s, DAY).base
    assert (
        abs(base.series["title:said"] - (1 - 2.718281828 ** (-config.SEED_UNITS / config.TASTE_K["series"])))
        < 1e-3
    )
    assert base.genre["드라마"] > 0 and base.cast["홍길동"] > 0


def test_saturation_switch_off_keeps_v1_table(monkeypatch):
    monkeypatch.setattr(config, "SATURATE_TASTE", False)
    s = senior(series=["title:said"])
    assert build_profile([], s, DAY).base.series == {"title:said": 1.0}  # v1: 설정만 있으면 1.0


def test_guarantee_is_limited_by_time_budget_not_count():
    s = senior(series=[f"title:s{i}" for i in range(6)])
    ps = [prog(f"s{i}", 8 + 2 * i, minutes=60, series=f"title:s{i}", ch=f"채널{i}") for i in range(6)]
    profile = build_profile([], s, DAY)
    judged, _ = judge(ps, s, profile, RuleSet([], DAY), DAY)
    guaranteed = [j for j in judged if j.guaranteed]
    budget = config.DEFAULT_DAILY_WATCH_MIN * config.GUARANTEE_BUDGET_SHARE  # 120분 → 60분짜리 2개
    assert sum((j.program.end - j.program.start).total_seconds() / 60 for j in guaranteed) <= budget
    assert len(guaranteed) == 2


def test_daily_watch_minutes_from_logs():
    s = senior()
    logs = [_log_at("title:a", 10, 60), _log_at("title:a", 15, 60)]  # 같은 날 120분
    assert build_profile(logs, s, DAY).daily_watch_min == 120
    assert build_profile([], s, DAY).daily_watch_min == config.DEFAULT_DAILY_WATCH_MIN


# ── 3i-3: 인기 신호 교정 ──


def test_popularity_counts_distinct_channels_and_discounts_filler_programming():
    from app.engine_v2.prior import popularity_3i

    ps = [
        prog(f"multi{i}", 8 + i, series="title:multi", ch=f"채널{i}") for i in range(4)
    ]  # 4개 채널에서 한 번씩
    ps += [prog(f"filler{i}", 8 + i, series="title:filler", ch="한채널") for i in range(5)]  # 한 채널에서 5번
    ps += [prog("lone", 12, series="title:lone", ch="다른채널")]
    ps += [prog(f"two{i}", 9 + i, series="title:two", ch=f"두채널{i}") for i in range(2)]
    pop = popularity_3i(ps)
    assert pop["title:multi"] == 1.0  # 가장 많은 채널
    assert pop["title:filler"] == 0.0 and pop["title:lone"] == 0.0  # 한 채널에서만: 몇 번을 해도 인기 아님
    assert 0 < pop["title:two"] < pop["title:multi"]


def test_filler_programming_is_discounted_even_on_multiple_channels():
    from app.engine_v2.prior import popularity_3i

    ps = [prog(f"a{i}", 8 + i, series="title:a", ch="X") for i in range(3)]  # X 채널에서 3번 = 채움 편성
    ps += [prog("a_y", 12, series="title:a", ch="Y")]
    ps += [
        prog("b_x", 8, series="title:b", ch="X"),
        prog("b_y", 9, series="title:b", ch="Y"),
    ]  # 두 채널, 각 1번
    ps += [prog("c", 10, series="title:c", ch="Z")]
    pop = popularity_3i(ps)
    assert pop["title:a"] < pop["title:b"]  # 같은 채널 수(2)여도 채움 편성인 쪽이 낮음


def test_popularity_switch_off_restores_previous(monkeypatch):
    from app.engine_v2.prior import _priors_3g

    ps = [prog(f"f{i}", 8 + i, series="title:f", ch="한채널") for i in range(4)] + [
        prog("o", 12, series="title:o", ch="두")
    ]
    monkeypatch.setattr(config, "POPULARITY_3I", False)
    old = _priors_3g(ps)["f0"].popular
    monkeypatch.setattr(config, "POPULARITY_3I", True)
    new = _priors_3g(ps)["f0"].popular
    assert old > new  # 이전엔 반복 횟수 덕에 인기가 높게 나옴


# ── 4: 출연 역할 가중·명시 싫어함 ──


def test_role_weight_makes_host_count_more_than_regular(monkeypatch):
    monkeypatch.setattr(config, "ROLE_WEIGHTING", True)
    from app.engine_v2.extra import Extra, ProgramExtra
    from app.engine_v2.scoring import score_all

    s = senior(cast=["가수", "배우"])
    ps = [prog("host", 19, cast=["가수"], series="title:h"), prog("reg", 19, cast=["배우"], series="title:r")]
    extra = Extra(
        programs={
            "host": ProgramExtra(cast_roles={"가수": "host"}),
            "reg": ProgramExtra(cast_roles={"배우": "regular"}),
        }
    )
    sc = score_all(ps, build_profile([], s, DAY), [], extra)
    assert sc["host"].parts["cast"] > sc["reg"].parts["cast"]  # 같은 취향값이어도 진행자가 더 무거움
    plain = score_all(ps, build_profile([], s, DAY), [], None)  # 역할을 모르면 같은 값
    assert plain["host"].parts["cast"] == plain["reg"].parts["cast"]


def _fb_log(series, feedback, minutes=40, cancelled=False):
    lg = log(series)
    lg.feedback, lg.watched_min, lg.cancelled = feedback, minutes, cancelled
    return lg


def test_only_explicit_feedback_counts_as_dislike(monkeypatch):
    monkeypatch.setattr(config, "DISLIKE", True)
    s = senior()
    logs = [
        _fb_log("title:short", "none", minutes=2),  # 5분 미만 시청 = 채널 돌리기, 싫어함 아님
        _fb_log("title:next", "next", minutes=2),  # 다른 거 틀어 줘
        _fb_log("title:cancelled", "dislike", cancelled=True),  # 취소된 기록은 제외
    ]
    pr = build_profile(logs, s, DAY)
    assert "title:short" not in pr.dislike_series and "title:cancelled" not in pr.dislike_series
    assert 0 < pr.dislike_series["title:next"] < pr.dislike_series.get("x", 1.0)


def test_dislike_penalizes_score_and_blocks_guarantee(monkeypatch):
    monkeypatch.setattr(config, "DISLIKE", True)
    from app.engine_v2.scoring import score_all

    base = senior(series=["title:fav"])
    liked = score_all([prog("a", 9, series="title:fav")], build_profile([], base, DAY), [])["a"].score
    logs = [_fb_log("title:fav", "dislike", minutes=2) for _ in range(3)]  # 안 볼래를 여러 번
    profile = build_profile(logs, base, DAY)
    assert profile.dislike_series["title:fav"] >= config.DISLIKE_STRONG_BLOCK
    assert "title:fav" not in profile.strong_series  # 보장에서 빠짐
    assert score_all([prog("a", 9, series="title:fav")], profile, [])["a"].score < liked


def test_dislike_switch_off(monkeypatch):
    monkeypatch.setattr(config, "DISLIKE", False)
    pr = build_profile([_fb_log("title:x", "dislike")], senior(), DAY)
    assert pr.dislike_series == {}


def test_explicit_dislike_does_not_remove_a_different_liked_series(monkeypatch):
    monkeypatch.setattr(config, "DISLIKE", True)
    """감점 때문에 좋아하는 시리즈가 빠지지 않는지: 다른 시리즈를 싫어해도 최애는 그대로 들어감."""
    s = senior(series=["title:fav"])
    logs = [_fb_log("title:other", "next", minutes=2) for _ in range(4)]
    ps = [prog("fav", 9, series="title:fav"), prog("other", 10, series="title:other")]
    plan = build_plan(ps, [], s, build_profile(logs, s, DAY), RuleSet([], DAY), DAY)
    ids = {e.program_id for e in plan if e.kind == "pick"}
    assert "fav" in ids


# ── 5: 출연자 그래프가 프로필·점수·이유에 반영 ──

GRAPH_LINKS = [
    ("title:a", "가수A", "host"),
    ("title:a", "가수B", "regular"),
    ("title:b", "가수B", "regular"),
    ("title:b", "가수C", "regular"),
]


def test_profile_adds_graph_people_but_keeps_direct_taste(monkeypatch):
    monkeypatch.setattr(config, "GRAPH", True)
    s = senior(cast=["가수A"])
    pr = build_profile([], s, DAY, links=GRAPH_LINKS)
    assert "가수B" in pr.graph_cast and "가수A" not in pr.graph_cast
    scores = pr.cast_scores()
    assert scores["가수A"] == pr.base.cast["가수A"]  # 직접 말한 사람은 그대로
    assert 0 < scores["가수B"] <= config.GRAPH_WEIGHT


def test_graph_switch_off_and_no_links(monkeypatch):
    s = senior(cast=["가수A"])
    monkeypatch.setattr(config, "GRAPH", True)
    assert build_profile([], s, DAY).graph_cast == {}  # 연결 정보가 없으면 그래프 없음
    monkeypatch.setattr(config, "GRAPH", False)
    assert build_profile([], s, DAY, links=GRAPH_LINKS).graph_cast == {}


def test_graph_person_raises_score_with_graph_evidence_and_reason(monkeypatch):
    monkeypatch.setattr(config, "GRAPH", True)
    from app.engine_v2.reason import make_reason
    from app.engine_v2.scoring import score_all

    s = senior(cast=["가수A"])
    pr = build_profile([], s, DAY, links=GRAPH_LINKS)
    ps = [
        prog("b", 19, cast=["가수B"], series="title:x"),
        prog("none", 19, cast=["모르는사람"], series="title:y"),
    ]
    sc = score_all(ps, pr, [])
    assert sc["b"].evidence["cast"] == "graph"
    assert sc["b"].parts["cast"] > sc["none"].parts["cast"]
    plan = build_plan(ps, [], s, pr, RuleSet([], DAY), DAY)
    reasons = {e.program_id: make_reason(e, pr) for e in plan if e.kind == "pick"}
    if "b" in reasons:
        assert "함께 나온 가수B 님이 나와요" in reasons["b"] or "가수B" in reasons["b"]


# ── 최종 구성: 스위치 기본값과 각 스위치 ──


def test_final_switch_defaults():
    """효과가 확인된 것만 켜짐. 바꾸려면 bench 로 재고 이 목록과 config 맨 위 요약, V2_CHANGES.md 를 같이 고친다."""
    on = {
        "FILTER_UNFIT",
        "ONE_AIRING_PER_SERIES",
        "PERSONAL_FIRST",
        "GUARANTEE_BY_BUDGET",
        "BINGE",
        "FILL_WITH_CANDIDATES",
        "FOREIGN_3H",
        "PRIOR_3H",
    }
    off = {
        "BINGE_UNKNOWN_EPISODES",
        "SATURATE_TASTE",
        "POPULARITY_3I",
        "ROLE_WEIGHTING",
        "DISLIKE",
        "HABIT_FALLBACK",
        "GRAPH",
        "FOREIGN_BY_ORIGIN",
        "SEED_FIRST",
        "KNOWN_ONLY_FALLBACK",
        "FOREIGN_SUSPECT",
    }
    state = config.switch_state()
    assert {k for k in on} == {k for k in on if state[k] is True}
    assert {k for k in off} == {k for k in off if state[k] is False}
    assert on | off == set(config.SWITCHES)
    assert state["SLEEP_OVERRUN_MAX_MIN"] == 60
    assert state["FILLER_MODE"] is None and state["SEED_ALPHA_MIN"] == 0.0 and state["DISCOVERY_SLOTS"] == 1


def test_engine_version_default_is_v2(monkeypatch):
    from app.settings import Settings

    monkeypatch.delenv("ENGINE_VERSION", raising=False)
    assert Settings(_env_file=None).engine_version == "v2"


def test_filter_unfit_switch(monkeypatch):
    ps = [prog("bbc", 9, title="BBC News", ch="BBC News")]
    s = senior(genres=["드라마"])
    assert why(ps, s)["bbc"] == "취향 밖 외국어"
    monkeypatch.setattr(config, "FILTER_UNFIT", False)
    assert why(ps, s)["bbc"] != "취향 밖 외국어"


def test_sleep_overrun_can_be_turned_off(monkeypatch):
    ps = [prog("late", 21, minutes=61 + config.SLEEP_OVERRUN_MAX_MIN)]
    s = senior(genres=["드라마"])
    assert why(ps, s)["late"] == "취침을 크게 넘김"
    monkeypatch.setattr(config, "SLEEP_OVERRUN_MAX_MIN", None)
    assert why(ps, s)["late"] != "취침을 크게 넘김"


def test_fill_with_candidates_switch(monkeypatch):
    # 드라마를 좋아하는 사람: 드라마(기준점 위)가 아침~낮, 뉴스(기준점 아래)가 저녁 → 빈 저녁을 후보로 메우는지
    ps = [prog(f"d{h}", h, series=f"title:d{h}", genre="드라마", ch="KBS1") for h in range(7, 15)]
    ps += [prog(f"n{h}", h, series=f"title:n{h}", genre="뉴스", ch="MBC") for h in range(15, 22)]
    s = senior(genres=["드라마"])

    def picks():
        plan = build_plan(ps, [], s, build_profile([], s, DAY), RuleSet([], DAY), DAY)
        return [e for e in plan if e.kind == "pick"]

    on = picks()
    monkeypatch.setattr(config, "FILL_WITH_CANDIDATES", False)
    off = picks()
    assert len(on) > len(off)  # 켜면 기준점 아래 뉴스가 빈 저녁을 메움


def test_origin_is_ignored_by_default():
    assert unfit_kind("한글 제목", "X", origin="CN") is None  # 기본: 제작 국가는 판정에 안 씀


# ── 이번 단계: 채움 편성·설정 비중·발견 슬롯 ──


def _filler_day():
    ps = [prog(f"f{h}", h, series="title:filler", ch="채움채널") for h in (6, 8, 10)]
    ps += [prog("real", 12, series="title:real", ch="KBS1", cast=["배우"])]
    return ps


def test_filler_series_needs_repeat_no_tmdb_no_cast_no_record():
    from app.engine_v2.extra import Extra
    from app.engine_v2.planner import filler_series

    s = senior()
    profile = build_profile([], s, DAY)
    assert filler_series(_filler_day(), profile, Extra(has_tmdb_info=True)) == {"title:filler"}
    assert filler_series(_filler_day(), profile, Extra()) == set()  # TMDB 칸이 없으면 판정 안 함
    assert (
        filler_series(_filler_day(), profile, Extra(has_tmdb_info=True, tmdb_linked={"title:filler"}))
        == set()
    )
    seen = build_profile([log("title:filler")], s, DAY)
    assert filler_series(_filler_day(), seen, Extra(has_tmdb_info=True)) == set()  # 기록에 있으면 아님


def test_filler_mode_drop_and_penalty(monkeypatch):
    from app.engine_v2.extra import Extra

    s = senior()
    profile = build_profile([], s, DAY)
    ex = Extra(has_tmdb_info=True)
    base = {j.program.id: j for j in judge(_filler_day(), s, profile, RuleSet([], DAY), DAY, ex)[0]}
    monkeypatch.setattr(config, "FILLER_MODE", "penalty")
    pen = {j.program.id: j for j in judge(_filler_day(), s, profile, RuleSet([], DAY), DAY, ex)[0]}
    assert (
        all(pen[k].score < base[k].score for k in ("f6", "f8", "f10"))
        and pen["real"].score == base["real"].score
    )
    monkeypatch.setattr(config, "FILLER_MODE", "drop")
    drop = {j.program.id: j for j in judge(_filler_day(), s, profile, RuleSet([], DAY), DAY, ex)[0]}
    assert {drop[k].why_out for k in ("f6", "f8", "f10")} == {"채움 편성"} and drop["real"].why_out is None


def test_seed_alpha_min_raises_personal_share(monkeypatch):
    from app.engine_v2.scoring import score_all

    s = senior(series=["title:fav"])
    ps = [prog("fav", 9, series="title:fav", ch="작은채널"), prog("kbs", 19)]
    profile = build_profile([], s, DAY)
    before = score_all(ps, profile, [])["fav"].alpha
    monkeypatch.setattr(config, "SEED_ALPHA_MIN", 0.95)
    assert score_all(ps, profile, [])["fav"].alpha == 0.95 > before


def test_discovery_slot_picks_unseen_series_with_liked_person(monkeypatch):
    s = senior(cast=["좋아하는배우"])
    logs = [log("title:seen") for _ in range(3)]
    ps = [
        prog("seen", 9, series="title:seen"),
        prog("new1", 11, series="title:new1", ch="작은채널", cast=["좋아하는배우"]),
        prog("new2", 14, series="title:new2", ch="작은채널", cast=["다른배우"]),
    ]
    profile = build_profile(logs, s, DAY)
    monkeypatch.setattr(config, "DISCOVERY_SLOTS", 0)
    off = {j.program.id: j.guaranteed for j in judge(ps, s, profile, RuleSet([], DAY), DAY)[0]}
    assert not off["new1"]
    monkeypatch.setattr(config, "DISCOVERY_SLOTS", 1)
    on = {j.program.id: j.guaranteed for j in judge(ps, s, profile, RuleSet([], DAY), DAY)[0]}
    assert on["new1"] and not on["new2"]


def test_known_only_fallback_drops_little_known_programs(monkeypatch):
    from app.engine_v2.extra import Extra, ProgramExtra

    s = senior()
    profile = build_profile([], s, DAY)
    ps = [
        prog("obscure", 9, title="어느 마을 이야기", series="title:obscure", ch="작은채널"),
        prog("desc", 10, title="소문난 칠공주", series="title:desc", ch="작은채널"),
        prog("cast", 11, title="백년의 약속", series="title:cast", ch="작은채널", cast=["배우"]),
        prog("kbs", 12, series="title:kbs", ch="KBS1"),
    ]
    ex = Extra(programs={"desc": ProgramExtra(description="줄거리")}, has_tmdb_info=True)
    ex.programs["obscure"] = ProgramExtra()
    monkeypatch.setattr(config, "KNOWN_ONLY_FALLBACK", True)
    got = {j.program.id: j.why_out for j in judge(ps, s, profile, RuleSet([], DAY), DAY, ex)[0]}
    assert got["obscure"] == "아는 정보 없음"
    assert (
        got["desc"] != "아는 정보 없음" and got["cast"] != "아는 정보 없음" and got["kbs"] != "아는 정보 없음"
    )
    monkeypatch.setattr(config, "KNOWN_ONLY_FALLBACK", False)
    off = {j.program.id: j.why_out for j in judge(ps, s, profile, RuleSet([], DAY), DAY, ex)[0]}
    assert off["obscure"] != "아는 정보 없음"


def test_foreign_suspect_needs_all_three_conditions(monkeypatch):
    from app.engine_v2.extra import Extra
    from app.engine_v2.planner import foreign_suspects

    def day(genre="드라마", n=3, ch="채널X", cast=None):
        return [
            prog(f"s{h}", h, title="어느 사극", series="title:s", ch=ch, genre=genre, cast=cast)
            for h in range(6, 6 + n)
        ]

    ex = Extra(has_tmdb_info=True)
    assert foreign_suspects(day(), ex) == {"title:s"}
    assert foreign_suspects(day(genre="교양"), ex) == set()  # (c) 장르
    assert foreign_suspects(day(n=2), ex) == set()  # (b) 횟수
    assert foreign_suspects(day(cast=["배우"]), ex) == set()  # (a) 출연진
    assert foreign_suspects(day(), Extra(has_tmdb_info=True, tmdb_linked={"title:s"})) == set()
    assert foreign_suspects(day(), Extra(has_tmdb_info=True, origins={"title:s": "KR"})) == set()
    assert foreign_suspects(day(), Extra()) == set()  # TMDB 칸이 없으면 판정 안 함
    # 스위치 꺼짐이면 후보에서 안 뺌, 켜면 뺌 (사용자 규칙으로 고정한 시리즈는 예외)
    s = senior()
    profile = build_profile([], s, DAY)
    off = {j.program.id: j.why_out for j in judge(day(), s, profile, RuleSet([], DAY), DAY, ex)[0]}
    assert "외국 의심 방송" not in off.values()
    monkeypatch.setattr(config, "FOREIGN_SUSPECT", True)
    on = {j.program.id: j.why_out for j in judge(day(), s, profile, RuleSet([], DAY), DAY, ex)[0]}
    assert set(on.values()) == {"외국 의심 방송"}
