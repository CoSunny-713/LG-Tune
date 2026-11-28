"""합격표 (engine/report.py · api/report.py): 판정을 새로 하지 않고 quality.py 결과를 그대로 모으는지."""

from fastapi.testclient import TestClient

from app.engine import report
from app.main import app


def test_rows_copy_quality_verdicts_and_every_scenario_points_to_a_real_rule():
    rows = report.persona_cases()
    cases = report._load_personas()
    assert [r["name"] for r in rows] == list(cases.PERSONAS)
    for r in rows:
        musts = {c["code"]: c["ok"] for c in r["checks"]["must"]}
        assert r["ok"] == all(ok is not False for ok in musts.values())
        every = {c["code"]: c["ok"] for part in r["checks"].values() for c in part}
        for s in r["scenarios"]:
            assert s["code"] in every and s["ok"] == every[s["code"]]
    assert set(report.SCENARIOS) - {r["name"] for r in rows} <= {f"샘플 {s}" for s in report.SAMPLES}


def test_midnight_persona_day_shows_sleep_after_midnight():
    row = next(r for r in report.persona_cases() if r["name"] == "자정 넘는 방송")
    assert row["day"]["sleep"].startswith("2026-12-02T01:00")


def test_signals_without_cache_say_not_measured(monkeypatch, tmp_path):
    monkeypatch.setattr(report, "CACHE", tmp_path / "none.json")
    data = report.build_report()
    assert len(data["rows"]) == 22
    personal = next(s for s in data["signals"] if s["key"] == "personal")
    assert personal["state"] == "gray"
    must = next(s for s in data["signals"] if s["key"] == "must")
    assert must["state"] in ("yellow", "red")  # 무작위 검사 없이 초록 아님


def test_personal_signal_follows_baselines():
    def row(kind, engine_hit=0.2, fair=True):
        r = {
            "kind": kind,
            "fair": fair,
            "engine_hit": engine_hit,
            "trunc_hit": 0.19,
            "engine_prec": 0.2,
            "trunc_prec": 0.1,
            "engine_top2": 0.7,
            "seed_top2": 0.7,
        }
        return {**r, "better": report._better(r)}

    sig = lambda rows: report._signal_personal({"rows": rows})["state"]
    assert sig([row("전체"), row("A")]) == "green"
    assert sig([row("전체"), row("A", engine_hit=0.16)]) == "yellow"  # 같은 칸 수에서 평소 채널에 짐
    assert sig([row("전체", engine_hit=0.16)]) == "red"
    assert sig([row("전체", fair=False)]) == "gray"  # 옛 지표(같은 칸 수 없음) → 재측정 필요


def test_scorecard_page_renders(monkeypatch, tmp_path):
    monkeypatch.setattr(report, "CACHE", tmp_path / "none.json")
    res = TestClient(app).get("/api/schedules/report/scorecard")
    assert res.status_code == 200
    assert "__REPORT_DATA__" not in res.text and "편성표 합격표" in res.text


def test_scorecard_escapes_script_closing_tag(monkeypatch, tmp_path):
    monkeypatch.setattr(report, "CACHE", tmp_path / "none.json")
    real = report.persona_cases
    monkeypatch.setattr(
        report, "persona_cases", lambda: [{**real()[0], "summary": "</script><img src=x onerror=alert(1)>"}]
    )
    res = TestClient(app).get("/api/schedules/report/scorecard")
    assert "</script><img" not in res.text and "\\u003c/script>" in res.text


def test_problem_mark_needs_whole_title():
    from types import SimpleNamespace

    from app.engine.quality import Check

    news = SimpleNamespace(title="뉴스")
    failed = [("M2", Check(False, "'안 볼래' 위반: 뉴스데스크 06:00"))]
    assert report._problems(news, failed) == []
    assert report._problems(SimpleNamespace(title="뉴스데스크"), failed) == ["M2"]


def test_broken_cache_shows_not_measured(monkeypatch, tmp_path):
    bad = tmp_path / "latest.json"
    bad.write_text('{"random": {"n": 200}}', encoding="utf-8")
    monkeypatch.setattr(report, "CACHE", bad)
    data = report.build_report()
    assert data["random"] is None and data["signals"][2]["state"] == "gray"
