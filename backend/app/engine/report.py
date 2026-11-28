"""합격표 (관리자용): 기준표 판정 결과를 한눈에 보이게 모은다. 판정은 새로 하지 않는다.

- 고정 사례 22명 = 테스트 페르소나(tests/test_engine_quality.py) + 샘플 s1~s3. 화면을 열 때마다 quality.check_plan 으로 짬
- 무작위 검사·전후 비교(compare)·개인화 비교(offline_eval)는 느려서 미리 돌려 파일(data/report/latest.json)에 저장해 두고 읽음
  저장: cd backend && uv run python -m app.engine.report --refresh [--n 200] [--base origin/jinhyeok]
- 신호등 기준은 표시용 (통과/실패 자체는 quality.py 가 정함). 개인화 기준은 11/28 임시 목표
"""

import argparse
import json
import re
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..models.db import Program, init_db, make_engine, make_session_factory
from ..models.sample import SAMPLE_DIR, load_sample
from . import quality
from .breaks import parse_breaks
from .planner import wake_and_sleep
from .service import load_inputs

BACKEND = Path(__file__).resolve().parents[2]
CACHE = BACKEND / "data" / "report" / "latest.json"
SAMPLE_DAY = date(2026, 12, 1)
SAMPLES = ("s1", "s2", "s3")

LABELS = {  # 쉬운 이름 (기준표 QUALITY.md)
    "M1": "칸 겹침 없음·시간 순",
    "M2": "'안 볼래' 0 · '챙겨 줘' 다 넣기",
    "M3": "시청 시간대·취침·식사 시간 지킴",
    "M4": "같은 회차 하루 1번",
    "M5": "이유가 실제 근거와 맞음",
    "M6": "같은 입력이면 같은 하루표",
    "M7": "LG 가 방송을 안 밀어냄",
    "M8": "채널 번호 없는 방송 없음",
    "M9": "후보가 있으면 빈 하루표 아님",
    "S1": "오늘의 대표 방송",
    "S2": "한 장르 쏠림 없음",
    "S3": "하루 시간 상한",
    "S9": "LG 콘텐츠 기준",
    "S10": "LG 칸 < 방송 칸",
    "S8": "채널 전환",
    "S4": "같은 장르 3연속 없음",
    "S5": "새로 추천 1칸",
    "S6": "첫 칸 30분 안",
}

# 상황별 판정: 사례마다 "어떤 상황이고, 무엇이 지켜져야 하나". 실제 결과는 그 기준표 코드의 판정을 그대로 씀.
# 새 페르소나를 추가하면 여기에 한 줄 (없으면 상황 없이 규칙 판정만 보임)
SCENARIOS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "관심사·기록 없음": (
        "관심사도 시청 기록도 없음",
        [("모르는 취향을 아는 척하는 이유 없음", "M5"), ("빈 하루표가 아님", "M9")],
    ),
    "한 장르만": (
        "사극만 봄",
        [("한 장르가 실제 보는 비율보다 많지 않음", "S2"), ("같은 장르 3연속 없음", "S4")],
    ),
    "저녁 1시간만": (
        "저녁에 1시간만 봄",
        [("시청 시간대 밖에서 시작하는 칸 없음", "M3"), ("하루 시간 상한 지킴", "S3")],
    ),
    "거의 다 안 볼래": (
        "장르 10개를 '안 볼래'",
        [("'안 볼래' 장르 방송 없음", "M2"), ("남은 후보가 있으면 빈 하루표 아님", "M9")],
    ),
    "외출 잦은 분": (
        "아침·저녁만 TV, 오후엔 거의 안 켬",
        [("TV 안 켜는 시간에 시작하는 칸 없음", "M3"), ("TV 켜는 시간 시작 30분 안에 첫 칸", "S6")],
    ),
    "평일·주말 다른 분": (
        "평일 저녁 드라마, 주말 낮 예능",
        [("시청 시간대 지킴", "M3"), ("같은 입력이면 같은 하루표", "M6")],
    ),
    "식사·약 시간 고정": (
        "07:30·12:00·18:00 식사·약 시간 비움",
        [("식사·약 시간에 시작하는 칸 없음", "M3")],
    ),
    "같은 드라마 2회 연속": ("같은 드라마가 두 회 이어서 방송", [("같은 회차 두 번 없음", "M4")]),
    "자주 '다음에'": ("넘기거나 끈 방송이 많음", [("이유가 실제 근거와 맞음", "M5")]),
    "뉴스·사극 위주": ("뉴스·사극 위주로 봄", [("한 장르 쏠림 없음", "S2"), ("오늘의 대표 방송", "S1")]),
    "드라마·교양 위주": ("드라마·교양 위주로 봄", [("한 장르 쏠림 없음", "S2"), ("오늘의 대표 방송", "S1")]),
    "기록 0일": (
        "관심사만 고르고 기록은 없음",
        [("이유가 실제 근거와 맞음", "M5"), ("빈 하루표가 아님", "M9")],
    ),
    "기록 3일": ("기록이 3일뿐 (7일 미만)", [("하루 시간 상한 지킴", "S3"), ("빈 하루표가 아님", "M9")]),
    "틀어만 두는 분만": (
        "직접 고른 적 없이 틀어만 둠",
        [("빈 하루표면 이유가 있음", "M9"), ("이유가 실제 근거와 맞음", "M5")],
    ),
    "관심 장르 전부 안 볼래": (
        "고른 관심 장르를 전부 '안 볼래'",
        [("'안 볼래' 장르 방송 없음", "M2"), ("새로 추천도 뺀 장르가 아님", "S5")],
    ),
    "LG 콘텐츠 0개": (
        "LG 콘텐츠가 하나도 없음",
        [("LG 가 없어도 방송 칸 그대로", "M7"), ("LG 칸 < 방송 칸", "S10")],
    ),
    "자정 넘는 방송": (
        "09:00 기상, 새벽 01:00 취침 (밤 영화가 자정을 넘김)",
        [("취침 01:00 이후 시작하는 칸 없음", "M3"), ("칸끼리 겹침 없음", "M1")],
    ),
    "'챙겨 줘' 3개 겹침": (
        "'챙겨 줘' 3개가 20:30~22:20 에 겹침",
        [("'챙겨 줘' 빠짐 없음 (겹치면 점수 높은 쪽)", "M2"), ("칸끼리 겹침 없음", "M1")],
    ),
    "편성 5개 미만": (
        "그날 방송이 4개뿐",
        [("후보가 있으면 빈 하루표 아님", "M9"), ("채널 번호 없는 방송 없음", "M8")],
    ),
    "샘플 s1": ("샘플 어르신 (하루 종일 켜 두는 분)", [("오늘의 대표 방송", "S1")]),
}


# ───────── 고정 사례 22명 ─────────


def _load_personas():
    """테스트 페르소나 모듈. persona_plan 이 부르는 check_plan 을 잠깐 감싸서 입력(취향·규칙)도 같이 받는다."""
    from .compare import _load  # 테스트 파일을 모듈로 읽는 방법은 전후 비교와 같게

    return _load("report_cases_quality", BACKEND / "tests" / "test_engine_quality.py")


def persona_cases() -> list[dict]:
    cases = _load_personas()
    captured: dict = {}
    real = cases.check_plan

    def capture(**kw):
        captured.update(kw)
        return real(**kw)

    cases.check_plan = capture
    out = []
    try:
        for name in cases.PERSONAS:
            captured.clear()
            plan, report = cases.persona_plan(name)
            out.append(_row(name, plan, report, captured["senior"], captured["profile"], captured["rules"]))
    finally:
        cases.check_plan = real
    return out


def sample_cases(day: date = SAMPLE_DAY) -> list[dict]:
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        engine = make_engine(Path(tmp) / "report.db")
        init_db(engine)
        with make_session_factory(engine)() as session:
            load_sample(session, SAMPLE_DIR)
            for sid in SAMPLES:
                i = load_inputs(session, sid, day)
                plan, report = quality.check_plan(
                    i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels
                )
                out.append(_row(f"샘플 {sid}", plan, report, i.senior, i.profile, i.rules))
        engine.dispose()
    return out


def _checks(checks: dict) -> list[dict]:
    return [{"code": c, "label": LABELS.get(c, c), "ok": k.ok, "detail": k.detail} for c, k in checks.items()]


def _actual(check) -> str:
    if check is None:
        return "판정 없음"
    if check.ok is None:
        d = check.detail.removeprefix("해당 없음").lstrip(": ")
        return f"해당 없음 — {d}" if d else "해당 없음"
    if check.ok:
        return f"지켜짐 — {check.detail}" if check.detail else "지켜짐"
    return check.detail or "못 지킴"


def _summary(report) -> str:
    must = [(c, k) for c, k in report.must.items() if k.ok is False]
    if must:
        c, k = must[0]
        more = f" 외 {len(must) - 1}개" if len(must) > 1 else ""
        return f"{LABELS.get(c, c)} 위반: {k.detail}{more}"
    goals = [c for c, k in report.goals.items() if k.ok is False]
    if goals:
        return "반드시 규칙은 통과 · 목표 못 지킴: " + ", ".join(LABELS.get(c, c) for c in goals)
    return "모두 통과"


def _problems(entry, failed: list) -> list[str]:
    """실패한 판정 문장에 칸 제목이 나오면 그 칸을 문제 칸으로 표시 (표시용, 판정은 quality.py)."""
    if not entry.title:
        return []
    # 제목 앞뒤가 구분 기호일 때만 (짧은 제목 "뉴스"가 "뉴스데스크" 위반 문장에 걸리지 않게)
    pattern = re.compile(rf"(?:^|[:·,(—]\s?|\s){re.escape(entry.title)}(?=$|[\s,·)])")
    return [c for c, k in failed if pattern.search(k.detail or "")]


def _stop_after(rules, wake: datetime) -> datetime | None:
    t: time | None = getattr(rules, "_rest_from", None)  # '오늘은 그만 볼래' 시각 (RuleSet 이 들고 있음)
    if t is None:
        return None
    at = datetime.combine(wake.date(), t)
    return at + timedelta(days=1) if at < wake else at


def _row(name: str, plan, report, senior, profile, rules) -> dict:
    day = plan.day or SAMPLE_DAY
    wake, sleep = wake_and_sleep(senior, day)
    failed = [(c, k) for part in (report.must, report.goals) for c, k in part.items() if k.ok is False]
    situation, expects = SCENARIOS.get(name, (None, []))
    every = {**report.must, **report.goals}
    return {
        "name": name,
        "ok": all(k.ok is not False for k in report.must.values()),
        "goal_fails": sum(1 for k in report.goals.values() if k.ok is False),
        "summary": _summary(report),
        "situation": situation,
        "scenarios": [
            {
                "expect": text,
                "code": code,
                "ok": every[code].ok if code in every else None,
                "actual": _actual(every.get(code)),
            }
            for text, code in expects
        ],
        "checks": {"must": _checks(report.must), "goals": _checks(report.goals)},
        "metrics": report.metrics,
        "day": {
            "date": day.isoformat(),
            "wake": wake.isoformat(),
            "sleep": sleep.isoformat(),
            "tiers": {str(h): profile.tier(h) for h in range(24)},
            "viewing_hours": sorted(plan.hours),
            "breaks": [
                {"start": datetime.combine(day, a).isoformat(), "end": datetime.combine(day, b).isoformat()}
                for a, b in parse_breaks(senior)
            ],
            "rests": [{"start": a.isoformat(), "end": b.isoformat()} for a, b in plan.rests],
            "stop_after": (s.isoformat() if (s := _stop_after(rules, wake)) else None),
            "entries": [
                {
                    "start": e.start.isoformat(),
                    "end": e.end.isoformat(),
                    "title": e.title,
                    "kind": e.kind,
                    "role": e.role,
                    "channel": e.channel_id if isinstance(e.source, Program) else "LG",
                    "reason": e.reason,
                    "problems": _problems(e, failed),
                }
                for e in plan.entries
            ],
        },
    }


# ───────── 신호등 (표시용) ─────────


def _signal_must(rows: list[dict], rnd: dict | None) -> dict:
    bad = [r["name"] for r in rows if not r["ok"]]
    lines = [f"위반한 사례: {', '.join(bad)}"] if bad else []
    rnd_bad = sum(rnd["must_fail"].values()) if rnd else None
    if rnd is None:
        lines.append("무작위 검사: 측정 안 됨")
    else:
        detail = ", ".join(f"{c} {n}건" for c, n in rnd["must_fail"].items() if n)
        lines.append(f"무작위 {rnd['n']}개: 위반 {rnd_bad}건" + (f" ({detail})" if detail else ""))
    head = f"고정 사례 {len(rows)}명 중 {len(rows) - len(bad)}명 통과"
    if bad or rnd_bad:
        state = "red"
    else:
        state = "green" if rnd is not None else "yellow"
    return {"key": "must", "title": "반드시 지킬 규칙", "state": state, "headline": head, "lines": lines}


def _signal_goals(rows: list[dict], rnd: dict | None) -> dict:
    counts: dict[str, list[str]] = {}
    for r in rows:
        for c in r["checks"]["goals"]:
            if c["ok"] is False:
                counts.setdefault(c["code"], []).append(r["name"])
    total = sum(len(v) for v in counts.values())
    lines = [f"{LABELS.get(c, c)}: {', '.join(names)}" for c, names in counts.items()]
    if rnd is not None:
        n = rnd["n"]
        fails = [f"{LABELS.get(c, c)} {k}건({k / n:.0%})" for c, k in rnd["goal_fail"].items() if k]
        lines.append(f"무작위 {n}개 목표 실패: " + (", ".join(fails) if fails else "없음"))
    head = "고정 사례 목표 전부 통과" if not total else f"목표 못 지킴 {total}건"
    return {
        "key": "goals",
        "title": "목표 규칙",
        "state": "green" if not total else "yellow",
        "headline": head,
        "lines": lines,
    }


def _signal_personal(offline: dict | None) -> dict:
    base = {"key": "personal", "title": "개인화가 기준선보다 나은가"}
    if offline is None:
        return {**base, "state": "gray", "headline": "측정 안 됨", "lines": []}
    rows = offline["rows"]
    if not rows or not all(r.get("fair") for r in rows):
        return {
            **base,
            "state": "gray",
            "headline": "측정 기준 바뀜 — 재측정 필요",
            "lines": [
                "같은 칸 수 비교·상위 2 장르 지표(E-eval2b)로 다시 재야 함",
                "E-eval2b 가 들어온 뒤 --refresh 를 다시 돌리면 채워져요",
            ],
        }
    total = next((r for r in rows if r["kind"] == "전체"), None)
    worse = [r["kind"] for r in rows if r["kind"] != "전체" and not r["better"]]
    if total is None or not total["better"]:
        state, head = "red", "전체 평균이 기준선보다 못함"
    elif worse:
        state, head = "yellow", f"전체는 나음 · 못한 유형 {len(worse)}개"
    else:
        state, head = "green", "모든 유형에서 기준선 이상"
    lines = []
    if total:
        lines.append(
            f"같은 칸 수로 맞힌 비율: 엔진 {_pct(total['engine_hit'])} · 평소 채널 {_pct(total['trunc_hit'])}"
        )
        lines.append(
            f"넣은 방송 중 본 비율: 엔진 {_pct(total['engine_prec'])} · 평소 채널 {_pct(total['trunc_prec'])}"
        )
        lines.append(
            f"좋아하는 장르 상위 2개 맞힘: 엔진 {_pct(total['engine_top2'])} · 첫날 관심사 {_pct(total['seed_top2'])}"
        )
    if worse:
        lines.append("기준선보다 못한 유형: " + ", ".join(worse))
    lines.append("기준(임시, 11/28): 세 가지 모두 기준선 이상이어야 ✔")
    return {**base, "state": state, "headline": head, "lines": lines}


def _pct(v) -> str:
    return "-" if v is None else f"{v:.0%}"


# ───────── 미리 돌려 두는 것 (느림) ─────────


def _offline_rows(summary: dict) -> list[dict]:
    """offline_eval 요약에서 화면에 쓸 숫자만. 같은 칸 수 기준선(usual_trunc)·상위2 장르(top2)는 E-eval2b 부터 있음."""
    rows = []
    for kind, s in summary.items():
        e, f = s["engine"], s["seed_only"]
        t = s.get("usual_trunc")
        rows.append(
            {
                "kind": kind,
                "n": s["n"],
                "fair": t is not None and e.get("top2") is not None,  # 같은 칸 수·상위2 지표가 있나
                "engine_hit": e["hit_rate"],
                "trunc_hit": (t or {}).get("hit_rate"),
                "engine_prec": e["precision"],
                "trunc_prec": (t or {}).get("precision"),
                "engine_top2": e.get("top2"),
                "seed_top2": f.get("top2"),
                "engine_per_day": e["planned_per_day"],
            }
        )
    return rows


def _better(row: dict) -> bool | None:
    """표시용 임시 기준 (11/28 개인화 목표): 같은 칸 수로 자른 평소 채널보다 맞힌 비율·넣은 방송 중 본 비율이
    같거나 높고, 상위 2 장르 일치가 첫날 관심사 이상. 같은 칸 수 지표가 없으면 판단 안 함(None)."""
    if not row.get("fair"):
        return None
    ge = lambda a, b: a is not None and (b is None or a >= b - 1e-9)
    return (
        ge(row["engine_hit"], row["trunc_hit"])
        and ge(row["engine_prec"], row["trunc_prec"])
        and ge(row["engine_top2"], row["seed_top2"])
    )


def _mark(ok) -> str:
    return {True: "✔", False: "✘", None: "·"}.get(ok, "?")


def _compare_changes(old: dict, new: dict) -> tuple[list[dict], str]:
    changes = []
    for name, res in new["cases"].items():
        prev = old["cases"].get(name)
        if prev is None:
            changes.append({"name": name, "text": "새 사례"})
            continue
        if "error" in res or "error" in prev:
            changes.append({"name": name, "text": f"오류: {res.get('error') or prev.get('error')}"})
            continue
        diff = [
            f"{c} {_mark(prev[part].get(c))}→{_mark(res[part].get(c))}"
            for part in ("must", "goals")
            for c in res[part]
            if prev[part].get(c) != res[part].get(c)
        ]
        if diff:
            changes.append({"name": name, "text": ", ".join(diff)})
    ro, rn = old["random"], new["random"]
    rdiff = [
        f"{c} 실패 {ro[part].get(c, 0)}→{rn[part][c]}"
        for part in ("must_fail", "goal_fail")
        for c in rn[part]
        if ro[part].get(c, 0) != rn[part][c]
    ]
    return changes, ", ".join(rdiff)


def refresh(n: int = 200, base: str = "origin/jinhyeok", workers: int | None = None) -> dict:
    """무작위 검사·전후 비교·개인화 비교를 돌려 저장. 무작위 검사 결과는 전후 비교의 '지금' 쪽을 그대로 씀."""
    from . import compare, offline_eval

    now = lambda: datetime.now().isoformat(timespec="seconds")
    old, new, base_name, _ = compare.collect_both(base, None)
    changes, random_text = _compare_changes(old, new)
    summary = offline_eval.run(n, 0, workers=workers)
    data = {
        "random": {**new["random"], "at": now()},
        "compare": {
            "base": base_name,
            "at": now(),
            "judge_changed": compare.judge_changed(base, None),
            "changes": changes,
            "random_text": random_text,
        },
        "offline": {"at": now(), "n": n, "rows": _offline_rows(summary)},
    }
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def load_cache() -> dict:
    try:
        data = json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def build_report() -> dict:
    rows = persona_cases() + sample_cases()
    cache = load_cache()
    rnd, offline = cache.get("random"), cache.get("offline")
    try:
        if offline is not None:  # 기준은 읽을 때 계산 (저장 파일엔 숫자만)
            offline = {**offline, "rows": [{**r, "better": _better(r)} for r in offline["rows"]]}
        signals = [_signal_must(rows, rnd), _signal_goals(rows, rnd), _signal_personal(offline)]
    except (KeyError, TypeError, AttributeError):  # 저장 파일 모양이 옛것·깨짐 → 측정 안 됨으로
        cache, rnd, offline = {}, None, None
        signals = [_signal_must(rows, None), _signal_goals(rows, None), _signal_personal(None)]
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "signals": signals,
        "rows": rows,
        "random": rnd,
        "compare": cache.get("compare"),
        "offline": offline,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="합격표: 느린 검사(무작위·전후 비교·개인화)를 미리 돌려 저장"
    )
    parser.add_argument("--refresh", action="store_true", help="무작위·전후 비교·개인화 비교를 돌려 저장")
    parser.add_argument("--n", type=int, default=200, help="개인화 비교 가상 어르신 수 (기본 200)")
    parser.add_argument("--base", default="origin/jinhyeok", help="전후 비교 기준 버전")
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args()
    if not args.refresh:
        parser.print_help()
        return
    data = refresh(args.n, args.base, args.workers)
    print(f"저장: {CACHE}")
    print(f"무작위 {data['random']['n']}개 M 위반 {sum(data['random']['must_fail'].values())}건")
    print(f"바뀐 사례 {len(data['compare']['changes'])}개")


if __name__ == "__main__":
    main()
