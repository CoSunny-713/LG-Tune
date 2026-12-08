"""테스트 세트 생성 규칙(testset.py): 가상 편성으로만 확인. 메모리 DB, 네트워크 없음."""

from datetime import date, datetime, timedelta
from itertools import pairwise

import pytest
from sqlalchemy import func, select

from app.data.testset import (
    HISTORY_DAYS,
    PROFILES,
    NotTestSetData,
    Profile,
    RuleSpec,
    build_testset,
    check_demo_day,
    export_db,
    foreign_rows,
    history_days,
    write_testset,
)
from app.models.db import (
    Channel,
    PlanItem,
    Program,
    Senior,
    UserRule,
    WatchLog,
    init_db,
    make_engine,
    make_session_factory,
)

DAYS = [*HISTORY_DAYS, date(2026, 12, 5)]
# 가상 채널별 하루 편성: (시작 시, 분, 길이 분, 제목·시리즈, 장르). 03:00~05:00 은 방송 공백(편성 없음)
GRID = {
    "가상1": [(0, 0, 180, "심야", "교양")]
    + [(5 + i, 0, 60, f"가상 아침 {i}", "교양") for i in range(4)]
    + [(9, 0, 60, "가상 뉴스", "뉴스"), (10, 0, 60, "가상 노래", "트로트"), (11, 0, 60, "가상 건강", "건강")]
    + [(12 + i, 0, 60, f"가상 낮 {i}", "교양") for i in range(7)]
    + [
        (19, 0, 40, "가상 저녁뉴스", "뉴스"),
        (19, 40, 80, "가상 일일극", "드라마"),
        (21, 0, 180, "가상 밤", "예능"),
    ],
    "가상2": [(6, 0, 120, "가상 트롯쇼", "트로트")]
    + [(8 + 2 * i, 0, 120, f"가상 영화 {i}", "영화") for i in range(6)]
    + [
        (20, 0, 60, "가상 사극", "드라마"),
        (21, 0, 60, "가상 싫은극", "드라마"),
        (22, 0, 120, "가상 심야2", "예능"),
    ],
}


@pytest.fixture
def session():
    engine = make_engine(":memory:")
    init_db(engine)
    with make_session_factory(engine)() as s:
        for ch in GRID:
            s.add(Channel(id=ch, number=1, name=ch))
        for d in DAYS:
            for ch, rows in GRID.items():
                seen = set()
                for h, m, dur, title, genre in rows:
                    start = datetime.combine(d, datetime.min.time()) + timedelta(hours=h, minutes=m)
                    if (ch, start) in seen:
                        continue
                    seen.add((ch, start))
                    s.add(
                        Program(
                            id=f"{ch}-{start:%Y%m%d%H%M}",
                            channel_id=ch,
                            title=title,
                            series_key=f"title:{title}",
                            genre=genre,
                            genres=[genre],
                            start=start,
                            end=start + timedelta(minutes=dur),
                        )
                    )
        s.add(Senior(id="old", name="옛 샘플", age=70))
        s.flush()
        # 우리 SQLite 는 외래 키 검사를 켬(D91) → 없는 방송 id("x") 대신 실제로 있는 방송을 씀
        any_program = s.scalars(select(Program.id).limit(1)).one()
        s.add(PlanItem(senior_id="old", date="2026-12-01", program_id=any_program, score=0.5, reason="옛"))
        s.commit()
        yield s


def profiles():
    base = {"continued": 0.25, "plan": 0.2, "short": 0.16, "channels": ["가상1"], "prime_hours": (18, 22)}
    return [
        Profile(
            id="t1",
            name="가상 시청자1",
            age=75,
            wake="06:00",
            sleep="22:00",
            pref_source="child",
            genres=["트로트", "드라마"],
            series=["title:가상 일일극"],
            family_picks=["title:가상 노래"],
            also_likes=["title:가상 트롯쇼"],
            days=HISTORY_DAYS,
            per_day=6,
            feedback=("next", 0.05),
            rules=[RuleSpec("exclude", "title:가상 싫은극", datetime(2026, 12, 3, 8, 0))],
            early_views={"title:가상 싫은극": [date(2026, 12, 1), date(2026, 12, 2)]},
            **base,
        ),
        Profile(
            id="t2",
            name="가상 시청자2",
            age=80,
            wake="05:30",
            sleep="21:30",
            pref_source="self",
            genres=["뉴스"],
            series=["title:가상 사극"],
            family_picks=[],
            also_likes=["title:가상 뉴스"],
            days=HISTORY_DAYS,
            per_day=6,
            rules=[RuleSpec("pin", "title:가상 저녁뉴스", datetime(2026, 11, 30, 19, 0))],
            **base,
        ),
        Profile(
            id="t3",
            name="가상 시청자3",
            age=70,
            wake="06:30",
            sleep="22:30",
            pref_source="age_default",
            genres=["건강"],
            series=[],
            family_picks=["title:가상 건강"],
            also_likes=[],
            days=[HISTORY_DAYS[-1]],
            per_day=2,
            **{**base, "short": 0.4},
        ),
    ]


def as_tuples(ts):
    return [
        (lg.senior_id, lg.series_key, lg.started_at, lg.watched_min, lg.how_started, lg.feedback)
        for lg in ts.logs
    ]


def test_same_seed_same_result(session):
    assert as_tuples(build_testset(session, profiles())) == as_tuples(build_testset(session, profiles()))


def test_logs_only_on_history_days_within_wake_sleep(session):
    ts = build_testset(session, profiles())
    pf = {p.id: p for p in profiles()}
    for lg in ts.logs:
        d = lg.started_at.date()
        assert d in pf[lg.senior_id].days and d != date(2026, 12, 5)
        hm = lg.started_at.strftime("%H:%M")
        assert pf[lg.senior_id].wake <= hm < pf[lg.senior_id].sleep
        assert not (3 <= lg.started_at.hour < 5)  # 방송 공백엔 기록 없음
        assert lg.cast == []


def test_counts_per_day_and_new_user(session):
    s = build_testset(session, profiles()).summary()["by_day"]
    assert set(s["t3"]) == {"2026-12-04"} and s["t3"]["2026-12-04"] == 2
    for sid in ("t1", "t2"):
        assert set(s[sid]) == {d.isoformat() for d in HISTORY_DAYS}
        assert all(5 <= n <= 7 for n in s[sid].values())


def test_no_overlap_per_senior(session):
    ts = build_testset(session, profiles())
    progs = {(p.channel_id, p.start): p for p in session.scalars(select(Program))}
    by = {}
    for lg in ts.logs:
        by.setdefault((lg.senior_id, lg.started_at.date()), []).append(lg)
    for logs in by.values():
        spans = sorted((lg.started_at, progs[(lg.channel_id, lg.started_at)].end) for lg in logs)
        assert all(a[1] <= b[0] for a, b in pairwise(spans))


def test_rules_pin_daily_and_exclude_after_rule_time(session):
    ts = build_testset(session, profiles())
    pins = [lg for lg in ts.logs if lg.senior_id == "t2" and lg.series_key == "title:가상 저녁뉴스"]
    assert {lg.started_at.date() for lg in pins} == set(HISTORY_DAYS)
    hated = [lg.started_at for lg in ts.logs if lg.senior_id == "t1" and lg.series_key == "title:가상 싫은극"]
    assert hated and all(t < datetime(2026, 12, 3, 8, 0) for t in hated)  # 규칙 전에만 봄
    assert {(r.senior_id, r.kind, r.target) for r in ts.rules} == {
        ("t1", "exclude", "title:가상 싫은극"),
        ("t2", "pin", "title:가상 저녁뉴스"),
    }


def test_mix_of_how_started_and_short_views(session):
    ts = build_testset(session, profiles())
    how = {lg.how_started for lg in ts.logs if lg.senior_id in ("t1", "t2")}
    assert {"chosen", "continued"} <= how
    assert any(lg.watched_min < 5 for lg in ts.logs)


def test_seed_prefs_use_given_series_and_empty_cast(session):
    ts = build_testset(session, profiles())
    t1 = next(s for s in ts.seniors if s.id == "t1")
    assert t1.seed_prefs == {"series": ["title:가상 일일극"], "cast": [], "genres": ["트로트", "드라마"]}
    assert t1.family_picks == ["title:가상 노래"]


def test_missing_series_key_is_refused(session):
    bad = profiles()
    bad[0].series = ["title:없는 시리즈"]
    with pytest.raises(ValueError, match="없는 시리즈"):
        build_testset(session, bad)


def test_write_replaces_only_people_tables(session, tmp_path):
    before = session.scalar(select(func.count()).select_from(Program))
    with pytest.raises(NotTestSetData, match="old"):  # 테스트 세트 밖 시청자('old')가 있으면 멈춤
        write_testset(session, build_testset(session, profiles()))
    assert session.get(Senior, "old") is not None  # 아무것도 안 바뀜
    write_testset(session, build_testset(session, profiles()), force=True)
    assert sorted(session.scalars(select(Senior.id))) == ["t1", "t2", "t3"]
    assert session.scalar(select(func.count()).select_from(PlanItem)) == 0  # 옛 하루표 비움
    assert session.scalar(select(func.count()).select_from(UserRule)) == 2
    assert session.scalar(select(func.count()).select_from(WatchLog)) > 0
    assert session.scalar(select(func.count()).select_from(Program)) == before  # 편성은 그대로


def test_export_db_copies_file(tmp_path):
    src = tmp_path / "a.db"
    engine = make_engine(src)
    init_db(engine)
    with make_session_factory(engine)() as s:
        s.add(Senior(id="t1", name="가상", age=70))
        s.commit()
    engine.dispose()
    out = export_db(src, tmp_path / "out" / "mymode-testset.db")
    with make_session_factory(make_engine(out))() as s:
        assert s.get(Senior, "t1") is not None


def test_real_profiles_match_decisions():
    by = {p.id: p for p in PROFILES}
    assert by["s1"].per_day == by["s2"].per_day == 6 and by["s3"].per_day == 2
    assert history_days(by["s3"], date(2026, 12, 5)) == [date(2026, 12, 4)]
    assert history_days(by["s3"], date(2026, 12, 4)) == [date(2026, 12, 3)]
    assert history_days(by["s1"], date(2026, 12, 4)) == [
        date(2026, 12, 1),
        date(2026, 12, 2),
        date(2026, 12, 3),
    ]
    assert "드라마" in by["s2"].genres and "사극" not in by["s2"].genres
    assert len(by["s1"].cast) in (1, 2) and len(by["s2"].cast) in (1, 2) and by["s3"].cast == []


def test_favorites_dominate_even_with_many_other_programs(session):
    # 그 밖 방송이 훨씬 많아도 좋아하는 시리즈·자주 보는 시리즈가 기록의 큰 몫이어야 함
    ts = build_testset(session, profiles())
    t1 = [lg for lg in ts.logs if lg.senior_id == "t1" and lg.series_key != "title:가상 싫은극"]
    liked = {"title:가상 일일극", "title:가상 노래", "title:가상 트롯쇼"}
    assert sum(lg.series_key in liked for lg in t1) / len(t1) >= 0.4


def test_short_and_feedback_are_exact_quotas(session):
    ts = build_testset(session, profiles())
    t1 = [lg for lg in ts.logs if lg.senior_id == "t1"]
    assert sum(lg.watched_min < 5 for lg in t1) >= round(
        0.16 * len(t1)
    )  # 정해진 개수 (원래 짧은 방송 포함 가능)
    assert sum(lg.feedback == "next" for lg in t1) == round(0.05 * len(t1))
    t3 = [lg for lg in ts.logs if lg.senior_id == "t3"]
    assert sum(lg.watched_min < 5 for lg in t3) >= round(0.4 * len(t3))


def test_rewrite_over_own_testset_needs_no_force(session):
    session.query(PlanItem).delete()
    session.query(Senior).delete()
    session.commit()
    write_testset(session, build_testset(session, profiles()))
    write_testset(session, build_testset(session, profiles()))  # 두 번째도 자기 것뿐이라 그대로 됨
    assert foreign_rows(session, {"t1", "t2", "t3"}) == {}


def test_cast_preference_shows_up_in_logs(session):
    # 가상 출연자 '가상배우' 가 나오는 방송(가상 낮 0~6) — 좋아하는 시리즈·장르가 아니어도 기록에 섞여야 함
    for p in session.scalars(select(Program).where(Program.title.like("가상 낮%"))):
        p.cast = ["가상배우", "가상조연"]
    session.commit()
    pfs = profiles()
    pfs[0].cast = ["가상배우"]
    ts = build_testset(session, pfs)
    t1 = next(s for s in ts.seniors if s.id == "t1")
    assert t1.seed_prefs["cast"] == ["가상배우"]
    seen = [lg for lg in ts.logs if lg.senior_id == "t1" and "가상배우" in lg.cast]
    assert seen and all(lg.cast == ["가상배우", "가상조연"] for lg in seen)  # 기록 cast = 본 방송 출연진
    assert next(s for s in ts.seniors if s.id == "t3").seed_prefs["cast"] == []


def test_demo_date_moves_history_and_keeps_demo_day_empty(session):
    ts = build_testset(session, profiles(), demo_day=date(2026, 12, 3))
    days = {lg.started_at.date() for lg in ts.logs}
    assert days <= {date(2026, 12, 1), date(2026, 12, 2)}  # 시연일(12/3)과 그 뒤는 기록 없음
    t3 = {lg.started_at.date() for lg in ts.logs if lg.senior_id == "t3"}
    assert t3 <= {date(2026, 12, 2)}


def test_check_demo_day_counts_and_warns(session):
    pfs = profiles()
    pfs[0].cast = ["없는 배우"]
    checks = {(c.senior_id, c.item): c for c in check_demo_day(session, pfs, date(2026, 12, 5))}
    assert checks[("t1", "선호 시리즈 title:가상 일일극")].count == 1  # 19:40 가상 일일극
    assert checks[("t1", "선호 시리즈 title:가상 일일극")].first.startswith("19:40 가상1")
    assert checks[("t1", "가족 추천 title:가상 노래")].count == 1
    assert checks[("t2", "pin title:가상 저녁뉴스")].count == 1
    assert checks[("t1", "선호 출연자 없는 배우")].count == 0  # 경고 대상
