"""그래프 개인화 (D77, app/engine/graph): 갈아 끼우는 점수 자리 + 학습 없는 개인화 PageRank.

기본값(GRAPH_MODE=off)이면 엔진은 그래프 전과 똑같아야 하고, 켜도 필수 규칙(M)은 그대로 지켜야 한다.
"""

from datetime import date, datetime

import pytest

from app.engine import config
from app.engine.graph import Item, build_scorer
from app.engine.graph.ppr import PprScorer
from app.engine.preference import build_profile, weigh_logs
from app.engine.scoring import score_program
from app.models.db import Program, Senior, WatchLog

TODAY = date(2026, 12, 22)
MUST = ("M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9")


def _senior(seed=None) -> Senior:
    return Senior(
        id="g1",
        name="그래프",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs=seed or {"series": [], "cast": [], "genres": []},
        family_picks=[],
        fixed_breaks=[],
    )


def _log(series, genre, channel, hour, day=21, how="chosen", cast=()) -> WatchLog:
    return WatchLog(
        senior_id="g1",
        channel_id=channel,
        series_key=series,
        genre=genre,
        genres=[genre],
        cast=list(cast),
        started_at=datetime(2026, 12, day, hour, 0),
        watched_min=50,
        feedback="none",
        how_started=how,
        cancelled=False,
        end_reason="completed",
    )


def _prog(series, genre, channel, hour, cast=()) -> Program:
    start = datetime(2026, 12, 22, hour, 0)
    return Program(
        id=f"{channel}-{hour}-{series}",
        channel_id=channel,
        title=series,
        series_key=series,
        genre=genre,
        genres=[genre],
        start=start,
        end=start.replace(minute=50),
        cast=list(cast),
        cast_roles={},
        episode="1회",
        is_new=False,
        is_live=False,
    )


def _item(p: Program) -> Item:
    return Item(p.series_key, (p.genre,), p.channel_id, p.start, tuple(p.cast or []))


@pytest.fixture
def ppr(monkeypatch):
    monkeypatch.setattr(config, "GRAPH_MODE", "ppr")


LOGS = [_log("트로트쇼", "음악", "가요TV", 20, d) for d in range(8, 22)] + [
    _log("저녁뉴스", "뉴스", "KBS1", 21, d) for d in range(15, 22, 2)
]


def test_off_by_default_changes_nothing():
    assert config.GRAPH_MODE == "off"
    prof = build_profile(LOGS, _senior(), TODAY)
    assert prof.graph is None
    s = score_program(_prog("트로트쇼", "음악", "가요TV", 20), prof, [])
    assert "graph" not in s.parts


def test_watched_series_tops_and_neighbours_beat_strangers(ppr):
    prof = build_profile(LOGS, _senior(), TODAY)
    g = prof.graph
    watched = g.score(_item(_prog("트로트쇼", "음악", "가요TV", 20)))
    same_slot = g.score(_item(_prog("처음보는가요", "음악", "가요TV", 20)))  # 같은 채널·시각·장르
    same_genre = g.score(_item(_prog("다른가요", "음악", "MBN", 9)))
    stranger = g.score(_item(_prog("낚시", "레저", "FTV", 9)))
    assert watched == pytest.approx(1.0)
    assert watched > same_slot > same_genre > stranger == 0.0
    assert "트로트쇼" in g.why(_item(_prog("처음보는가요", "음악", "가요TV", 20)))


def test_missing_cast_costs_nothing(ppr):
    """실제 편성표는 출연진이 비어 있음: 출연진 없음 = 모르는 출연진 = 같은 점수 (손해 없음)."""
    g = build_profile(LOGS, _senior(), TODAY).graph
    bare = g.score(_item(_prog("새가요", "음악", "가요TV", 20)))
    unknown = g.score(_item(_prog("새가요", "음악", "가요TV", 20, cast=("모르는가수",))))
    assert bare == pytest.approx(unknown) and bare > 0


def test_history_outweighs_interests(ppr):
    """관심사(가족이 고른 장르) 선은 1 - 기록 비중만큼만: 기록 많은 분은 본 장르 쪽이 이김 (11/29 결정)."""
    prof = build_profile(LOGS, _senior({"series": [], "cast": [], "genres": ["요리"]}), TODAY)
    g = prof.graph
    assert g.score(_item(_prog("새가요", "음악", "MBN", 9))) > g.score(_item(_prog("집밥", "요리", "MBN", 9)))
    # 기록 없으면 관심사만으로도 점수가 남 (첫날)
    cold = build_profile([], _senior({"series": [], "cast": [], "genres": ["요리"]}), TODAY).graph
    assert cold.score(_item(_prog("집밥", "요리", "MBN", 9))) > 0


def test_no_history_no_interests_no_graph(ppr):
    assert build_scorer(weigh_logs([], TODAY), _senior(), TODAY, [], 0.0) is None


def test_blend_keeps_score_in_range_and_reason_honest(ppr, monkeypatch):
    monkeypatch.setattr(config, "GRAPH_BLEND", 0.5)
    prof = build_profile(LOGS, _senior(), TODAY)
    for p in (_prog("트로트쇼", "음악", "가요TV", 20), _prog("낚시", "레저", "FTV", 9)):
        s = score_program(p, prof, [])
        assert 0.0 <= s.score <= 1.0 + 1e-9
        assert s.score == pytest.approx(sum(s.parts.values()))
        assert "graph" in s.parts


def test_pagerank_mass_sums_to_one(ppr):
    g = build_profile(LOGS, _senior(), TODAY).graph
    assert isinstance(g, PprScorer)
    assert sum(g.pi.values()) == pytest.approx(1.0)


def test_sample_seniors_still_pass_every_must_rule_with_graph_on(tmp_path, monkeypatch):
    from app.engine.service import plan_day
    from app.models.db import init_db, make_engine, make_session_factory
    from app.models.sample import load_sample

    monkeypatch.setattr(config, "GRAPH_MODE", "ppr")
    engine = make_engine(tmp_path / "g.db")
    init_db(engine)
    with make_session_factory(engine)() as s:
        load_sample(s)
        for sid in ("s1", "s2", "s3"):
            _plan, report = plan_day(s, sid, date(2026, 12, 1))
            failed = {c: report.must[c].detail for c in MUST if not report.must[c].ok}
            assert not failed, (sid, failed)
    engine.dispose()
