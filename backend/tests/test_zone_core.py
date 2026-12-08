"""ZONE ↔ 하루표 엔진 연결 지점 (D101, engine/zone_core.py).

팀원 엔진으로 바꿀 때 zone_core 만 고치면 되도록:
1. ZONE 코드가 엔진의 취향 읽기·점수를 zone_core 밖에서 직접 부르지 않는다 (코드 모양 검사)
2. zone_core 점수를 바꾸면 ZONE 편성이 실제로 따라 바뀐다 (연결이 살아 있음)
3. zone_core 가 주는 값이 ZONE 이 기대하는 모양이다 (엔진을 바꿔도 지켜야 할 약속)
"""

import ast
from pathlib import Path

from app.engine import zone_core
from app.engine.scoring import Scored, score_program
from app.engine.zone import ZoneTopic, build_zone_plan
from tests.test_engine_zone import at, inputs, lg, prog

APP = Path(__file__).resolve().parents[1] / "app"
ZONE_FILES = sorted(
    [p for p in (APP / "engine").glob("zone*.py") if p.name != "zone_core.py"]
    + list((APP / "engine" / "agents").glob("*.py"))
    + [APP / "api" / n for n in ("zones.py", "zone_manage.py", "agents.py")]
)
# zone_core 만 부를 수 있는 것: 취향 읽기·점수·하루표 짜기 (팀원 엔진이 바꾸는 부분)
ENGINE_MODULES = {"scoring", "preference", "engine_v2"}
ENGINE_NAMES = {
    "load_inputs",
    "make_schedule",
    "replan_after",
    "build_profile",
    "score_program",
    "score_lg",
    "score_all",
}


def _violations(path: Path) -> list[str]:
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")
            if ENGINE_MODULES & set(mod):
                out.append(f"from {'.' * node.level}{node.module} import ...")
            out += [f"import {a.name}" for a in node.names if a.name in ENGINE_NAMES | ENGINE_MODULES]
        elif isinstance(node, ast.Attribute) and node.attr in ENGINE_NAMES:
            if isinstance(node.value, ast.Name) and node.value.id == "zone_core":
                continue
            out.append(f".{node.attr}")
    return out


def test_zone_code_uses_engine_only_through_zone_core():
    assert len(ZONE_FILES) > 10
    bad = {p.relative_to(APP).as_posix(): v for p in ZONE_FILES if (v := _violations(p))}
    assert bad == {}


def test_scores_come_from_zone_core(monkeypatch):
    """zone_core 점수를 뒤집으면 ZONE 이 고르는 방송도 뒤집힌다."""
    progs = [prog("A", "10:00", "11:00"), prog("B", "10:00", "11:00", ch="MBC")]
    i = inputs(progs)
    topic = ZoneTopic(name="요리 ZONE", genres=("요리",))
    real = zone_core.score_programs

    def favor(name):
        def fake(i, programs):
            return {
                k: Scored(9.0 if k == name else 0.1, s.parts, s.top_cast, s.top_genre)
                for k, s in real(i, programs).items()
            }

        return fake

    monkeypatch.setattr(zone_core, "score_programs", favor("A"))
    assert [e.program_id for e in build_zone_plan(i, topic, at("09:00")).entries if e.kind == "pick"] == ["A"]
    monkeypatch.setattr(zone_core, "score_programs", favor("B"))
    assert [e.program_id for e in build_zone_plan(i, topic, at("09:00")).entries if e.kind == "pick"] == ["B"]


def test_contract_shape():
    """엔진을 바꿔도 지킬 것: 목록 전부에 Scored, 한 편씩 낸 v1 점수와 같음, LG 콘텐츠도 Scored."""
    progs = [prog("A", "10:00", "11:00"), prog("B", "12:00", "13:00", genres=("여행",))]
    i = inputs(progs)
    got = zone_core.score_programs(i, progs)
    assert set(got) == {"A", "B"}
    assert all(isinstance(s, Scored) for s in got.values())
    assert got["A"].score == score_program(progs[0], i.profile, []).score
    assert got["A"].score > got["B"].score  # 요리 좋아하는 분
    assert isinstance(zone_core.score_lg(i, lg("L", 30), at("10:00")), Scored)
    assert zone_core.score_programs(i, []) == {}


# ── D103: 팀원 엔진 v2 (ENGINE_VERSION=v2) 를 켜면 ZONE 도 v2 점수를 쓴다 ──


def _v2_session(monkeypatch, tmp_path):
    from app.api.schedules import open_session
    from app.settings import settings

    monkeypatch.setattr(settings, "engine_version", "v2")
    return open_session(tmp_path / "t.db")


def test_v2_zone_scores_are_v2_day_scores(monkeypatch, tmp_path):
    from datetime import date

    from app.engine_v2.scoring import score_all

    gen = _v2_session(monkeypatch, tmp_path)
    s = next(gen)
    i = zone_core.load(s, "s1", date(2026, 12, 1))
    assert i.v2 is not None
    some = i.programs[::7]
    got = zone_core.score_programs(i, some)
    # ZONE 후보 몇 편만 넣어도 '그날 전체' 기준 v2 점수와 같다 (평균·사전값이 하루표와 같음)
    want = score_all(i.v2.x.programs, i.v2.x.profile, i.senior.family_picks or [], i.v2.x.extra)
    assert some and all(abs(got[p.id].score - want[p.id].score) < 1e-9 for p in some)
    assert all(
        set(got[p.id].parts) <= {"series", "cast", "genre", "timeslot", "fresh", "family"} for p in some
    )
    gen.close()


def test_v1_default_has_no_v2_inputs(tmp_path):
    from datetime import date

    from app.api.schedules import open_session

    gen = open_session(tmp_path / "t.db")
    i = zone_core.load(next(gen), "s1", date(2026, 12, 1))
    assert zone_core.engine() == "v1" and i.v2 is None
    gen.close()


def test_v2_zone_schedules_answer(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.api.schedules import get_session, open_session
    from app.main import app
    from app.settings import settings

    monkeypatch.setattr(settings, "engine_version", "v2")

    def session_on_tmp_db():
        yield from open_session(tmp_path / "t.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    try:
        c = TestClient(app)
        cats = c.get("/api/schedules/s1/zones/categories", params={"at": "2026-12-01T09:00:00"})
        assert cats.status_code == 200, cats.text
        for key in ("cooking", "travel", "memory"):
            r = c.get(
                f"/api/schedules/s1/zones/categories/{key}/schedule", params={"at": "2026-12-01T09:00:00"}
            )
            assert r.status_code == 200, (key, r.text)
    finally:
        app.dependency_overrides.pop(get_session, None)
