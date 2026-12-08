"""비교 보고서 (report.html): 조정용·검증용 지표 표, 바뀐 칸 목록, 시나리오별 전/후 하루표 나란히."""

import json
from html import escape
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
MAX_CHANGE_ROWS = 500  # 바뀐 칸 목록은 앞 500개만 화면에 (개수는 전부 셈)
METRICS = [
    ("좋아할방송분", "하루표에서 좋아할 방송을 보는 시간(분) — 비율 대신 절대 시간", True),
    ("고유좋아할분", "같은 (시리즈, 회차)를 하루에 한 번만 센 좋아할 방송 시간(분)", True),
    ("낭비분", "같은 (시리즈, 회차)가 두 번째 이후로 들어간 시간(분)", False),
    ("하루표분", "하루표가 차지하는 시간(분)", True),
    ("적중률", "하루표 시간 중 좋아할 방송(정답 프로·인물·습관 시간대의 정답 장르) 비율", True),
    ("장르일치율", "하루표 시간 중 정답 장르 방송 비율", True),
    ("챙김률", "평가일에 볼 방송 중 하루표에 든 비율(방송 단위)", True),
    ("챙김률시리즈", "평가일에 볼 방송 중 같은 시리즈가 하루표에 든 비율", True),
    ("챙김률60", "볼 방송과 같은 시리즈가 ±60분 안에 하루표에 든 비율", True),
    (
        "낯선방송비율",
        "그날 한 채널에서만 두 번 이하 방송하는(정답 아닌) 시리즈가 하루표 시간에서 차지하는 비율",
        False,
    ),
    ("발견챙김", "좋아하는 인물이 나오는데 기록에 없는 시리즈를 하루표에 넣은 비율(시리즈 단위)", True),
    ("최애누락", "정답 선호 프로 중 그날 방송이 있는데 하루표에 없는 수", False),
    ("최애편성수", "정답 선호 프로 중 그날 방송이 있는 수(분모)", True),
    ("선호인물예측", "정답 인물 중 엔진 상위 10명에 든 비율", True),
    ("부적합비율", "어린이·교육·외국어·성인 방송이 하루표 시간에서 차지하는 비율", False),
    ("빈시간분", "기상~취침 중 하루표가 비운 시간(분)", False),
    ("취침후분", "취침 뒤로 넘어가는 시간(분)", False),
    ("장르쏠림", "고른 방송 시간 중 한 장르 최대 비율", False),
    ("같은시리즈중복", "하루표 안 같은 시리즈 반복 수", False),
    ("근거없는이유", "기록·설정 근거가 없는 이유 칸 수", False),
    ("이유종류수", "이유 문장 종류 수(평균)", True),
]


def _hm(iso: str) -> str:
    return iso[11:16]


def _cells(run: dict[str, Any]) -> dict[str, tuple[str, str, str]]:
    """시작 시각 → (제목, 종류, 이유)."""
    return {_hm(i["start"]): (i["title"], i["kind"], i["reason"]) for i in run["items"]}


def changed_cells(before: dict[str, Any], after: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """(실행 키, 시각, 전, 후) — 같은 시각 칸의 방송·종류·이유가 다르거나 한쪽에만 있는 칸."""
    b = {r["key"]: r for r in before["runs"]}
    out = []
    for r in after["runs"]:
        old = _cells(b[r["key"]]) if r["key"] in b else {}
        new = _cells(r)
        for t in sorted(set(old) | set(new)):
            if old.get(t) != new.get(t):
                fmt = lambda c: f"{c[0]} ({c[1]})" if c else "—"
                out.append((r["key"], t, fmt(old.get(t)), fmt(new.get(t))))
    for k in sorted(set(b) - {r["key"] for r in after["runs"]}):
        out.append((k, "", "(이 시나리오 있음)", "(없어짐)"))
    return out


def _summary(result: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    s = result["summary"]
    return s if isinstance(s, dict) else {"전체": s}  # 옛 결과 파일은 분할이 없음


def _fmt(v: Any) -> str:
    return "—" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def _delta(a: Any, b: Any, higher_good: bool) -> str:
    if not isinstance(a, int | float) or not isinstance(b, int | float) or a == b:
        return '<span class="same">같음</span>'
    d = b - a
    good = (d > 0) == higher_good
    return f'<span class="{"up" if good else "down"}">{d:+.3f} {"좋아짐" if good else "나빠짐"}</span>'


def _plan_table(run: dict[str, Any] | None) -> str:
    if not run:
        return "<p>(없음)</p>"
    rows = "".join(
        f"<tr><td>{_hm(i['start'])}–{_hm(i['end'])}</td><td>{escape(i['title'])}</td>"
        f"<td>{escape(i['kind'])}</td><td>{escape(i['reason'])}</td></tr>"
        for i in run["items"]
    )
    m = run["metrics"]
    head = " · ".join(f"{k} {_fmt(m.get(k))}" for k, _, _ in METRICS if k in m)
    return (
        f'<p class="m">{escape(head)}</p><table class="plan">'
        f"<tr><th>시각</th><th>방송</th><th>종류</th><th>이유</th></tr>{rows}</table>"
    )


def _metric_table(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> str:
    bs = {s["scenario"]: s for s in before}
    head = "".join(f"<th>{escape(k)}<br><small>{escape(d)}</small></th>" for k, d, _ in METRICS)
    rows = ""
    for s in after:
        o = bs.get(s["scenario"], {})
        cells = "".join(
            f"<td>{_fmt(o.get(k))} → {_fmt(s.get(k))}<br>{_delta(o.get(k), s.get(k), good)}</td>"
            for k, _, good in METRICS
        )
        rows += f"<tr><th>{escape(s['scenario'])}<br><small>n={s['n']}</small></th>{cells}</tr>"
    return f"<table><tr><th>시나리오</th>{head}</tr>{rows}</table>"


def write_report(
    before: dict[str, Any],
    after: dict[str, Any],
    name: str,
    after_name: str = "지금",
    out_name: str = "report.html",
) -> tuple[Path, int]:
    changes = changed_cells(before, after)
    sb, sa = _summary(before), _summary(after)
    tables = "".join(
        f"<h3>{escape(split)}</h3>{_metric_table(sb.get(split, []), rows)}"
        f"<p class='m'>이유 종류(나온 횟수): "
        + escape(
            " / ".join(
                f"{r['scenario']}: {', '.join(f'{k} {v}' for k, v in r['이유종류'].items())}" for r in rows
            )
        )
        + "</p>"
        for split, rows in sa.items()
    )
    change_rows = (
        "".join(
            f"<tr><td>{escape(k)}</td><td>{t}</td><td>{escape(a)}</td><td>{escape(b)}</td></tr>"
            for k, t, a, b in changes[:MAX_CHANGE_ROWS]
        )
        or '<tr><td colspan="4">바뀐 칸 없음</td></tr>'
    )
    b_runs = {r["key"]: r for r in before["runs"]}
    details = ""
    for split, rows in sa.items():
        for s in rows:
            runs = [
                r
                for r in after["runs"]
                if r.get("split", "전체") == split and r["stage"] == s["stage"] and r["cast"] == s["cast"]
            ]
            inner = ""
            for r in runs:
                n_changed = sum(1 for k, *_ in changes if k == r["key"])
                inner += (
                    f"<details><summary>{escape(r['persona'])} · {r['day']} · 기록 {r['logs']}건 · "
                    f"바뀐 칸 {n_changed}</summary><div class='pair'>"
                    f"<div><h4>전 ({escape(name)})</h4>{_plan_table(b_runs.get(r['key']))}</div>"
                    f"<div><h4>후 ({escape(after_name)})</h4>{_plan_table(r)}</div></div></details>"
                )
            details += f"<section><h3>{escape(split)} · {escape(s['scenario'])}</h3>{inner}</section>"

    def who(res: dict[str, Any], label: str) -> str:
        dirty = " (+커밋 안 된 변경)" if res.get("dirty") else ""
        return (
            f"<b>{escape(label)}</b> — 엔진 {escape(res.get('engine', 'v1'))}, "
            f"커밋 <code>{res['commit'][:10]}</code>{dirty}, {escape(res['made_at'])}"
        )

    html = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>엔진 비교 보고서</title>
<style>
body{{font-family:system-ui,'Malgun Gothic',sans-serif;margin:24px;color:#111;background:#fff;line-height:1.45}}
table{{border-collapse:collapse;margin:8px 0 12px}} th,td{{border:1px solid #bbb;padding:4px 8px;text-align:left;vertical-align:top;font-size:14px}}
th{{background:#f2f2f2}} small{{font-weight:normal;color:#444}} .up{{color:#0a6b2d}} .down{{color:#b00020}} .same{{color:#555}}
.pair{{display:grid;grid-template-columns:1fr 1fr;gap:16px}} .m{{font-size:13px;color:#333;margin:4px 0 16px}}
details{{margin:4px 0;border:1px solid #ddd;padding:4px 8px}} summary{{cursor:pointer}} h4{{margin:6px 0}}
</style></head><body>
<h1>엔진 비교 보고서</h1>
<p>전: {who(before, name)}<br>후: {who(after, after_name)}<br>
데이터: 팀 DB 스키마 <code>{escape(after["schema"])}</code> ·
조정용 = 12/4 × p1·p2·p3 / 검증용 = 12/6·12/8 × p4·p5·q1·q2·q3 (검증용은 엔진을 고칠 때 보지 않음)</p>
<h2>지표 (전 → 후)</h2>{tables}
<h2>바뀐 칸 ({len(changes)}개{f", 앞 {MAX_CHANGE_ROWS}개만 표시" if len(changes) > MAX_CHANGE_ROWS else ""})</h2>
<table><tr><th>시나리오(시청자|평가일|단계|출연진)</th><th>시각</th><th>전</th><th>후</th></tr>{change_rows}</table>
<h2>시나리오별 하루표 (전 / 후)</h2>{details}
{_demo_section()}
</body></html>"""
    out = HERE / out_name
    out.write_text(html, encoding="utf-8")
    return out, len(changes)


def _demo_section() -> str:
    """results/demo.json 이 있으면 '실제 시연 시청자' 절 (s1~s3 × 평가일, v1/v2 나란히 + 차이)."""
    path = HERE / "results" / "demo.json"
    if not path.exists():
        return ""
    demo = json.loads(path.read_text(encoding="utf-8"))

    def plan(items: list[dict[str, Any]]) -> str:
        rows = "".join(
            f"<tr><td>{i['start'][11:16]}–{i['end'][11:16]}</td><td>{escape(i['title'])}</td><td>{escape(i['kind'])}</td>"
            f"<td>{escape(i['reason'])}</td></tr>"
            for i in items
        )
        return (
            f"<table class='plan'><tr><th>시각</th><th>방송</th><th>종류</th><th>이유</th></tr>{rows}</table>"
        )

    out = [f"<h2>실제 시연 시청자 (s1~s3) — v1 / v2 나란히 <small>({escape(demo['made_at'])})</small></h2>"]
    for sid, e in demo["seniors"].items():
        lg = e["logs"]
        out.append(
            f"<h3>{escape(sid)} {escape(e['name'])} ({e['age']}세, 기상 {e['wake']} · 취침 {e['sleep']})</h3>"
            f"<p class='m'>설정(seed_prefs): {escape(json.dumps(e['seed_prefs'], ensure_ascii=False))} · "
            f"가족 추천: {escape(', '.join(e['family_picks']) or '없음')} · 규칙: {escape(', '.join(e['rules']) or '없음')}<br>"
            f"시청 기록 {lg['건수']}건 ({escape(lg['기간'])}, {lg['본 시간(분)']}분): "
            f"시리즈 {escape(', '.join(lg['자주 본 시리즈']) or '—')} · 장르 {escape(', '.join(lg['자주 본 장르']) or '—')} · "
            f"인물 {escape(', '.join(lg['자주 나온 인물']) or '—')}</p>"
        )
        for day, v in e["days"].items():
            df = v["diff"]
            out.append(
                f"<details><summary>{day} — 같은 방송 {df['같은 방송 수']} · 들어간 {len(df['들어간'])} · 빠진 {len(df['빠진'])} · "
                f"바뀐 {len(df['바뀐'])}</summary>"
                f"<p class='m'><b>v2 에만 들어간</b>: {escape(', '.join(df['들어간']) or '없음')}<br>"
                f"<b>v1 에만 있고 빠진</b>: {escape(', '.join(df['빠진']) or '없음')}<br>"
                f"<b>같은 시간대에 바뀐</b>: {escape(' / '.join(df['바뀐']) or '없음')}</p>"
                f"<div class='pair'><div><h4>v1</h4>{plan(v['v1'])}</div><div><h4>v2</h4>{plan(v['v2'])}</div></div></details>"
            )
    return "".join(out)
