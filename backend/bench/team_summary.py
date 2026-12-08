"""팀 요약 자료 만들기 — 숫자는 전부 bench 결과 파일(results/*.json)·a_dev 에서 읽어 온다 (추정으로 채우지 않음).

    uv run python -m bench.team_summary            # → bench/out/team_summary.md (Git 에 올리지 않음)
    uv run python -m bench.team_summary --upload   # 위 파일을 a_dev.team_summary(name='team_summary_1208') 에 upsert (a_dev 에만 씀)

결과 파일 이름은 아래 상수. 새로 잰 뒤에는 이름만 바꿔 다시 돌리면 된다.
"""

import json
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from statistics import mean
from typing import Any

from sqlalchemy import text

from . import db
from .run import RESULTS, load_personas, load_programs, unfit_kind

OUT = Path(__file__).parent / "out" / "team_summary.md"
SUMMARY_NAME = "team_summary_1208"
V1, V2 = "v6_v1", "v6_v2"  # 지금 데이터로 다시 잰 v1 / v2(기본 스위치)
SHOW = [("p1", "2026-12-04"), ("p4", "2026-12-06")]  # 시간대별 표에 보여 줄 가상 사용자·날짜
SHOW_STAGES = ["없음", "설정만", "1일"]
BINS = [(6, 9), (9, 12), (12, 15), (15, 18), (18, 21), (21, 24)]


def load(name: str) -> dict[str, Any]:
    return json.loads((RESULTS / f"{name}.json").read_text(encoding="utf-8"))


def overall(name: str, split: str, key: str, cast: str | None = None) -> float | None:
    rows = [r for r in load(name)["summary"].get(split, []) if cast is None or r["cast"] == cast]
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(mean(vals), 3) if vals else None


def stage_value(name: str, split: str, stage: str, key: str) -> float | None:
    rows = [r for r in load(name)["summary"].get(split, []) if r["stage"] == stage and r["cast"] == "있음"]
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(mean(vals), 3) if vals else None


def f(v: float | None, pct: bool = False) -> str:
    if v is None:
        return "—"
    return f"{v * 100:.0f}%" if pct else (f"{v:.0f}" if abs(v) >= 10 else f"{v:.3g}")


def short(t: str, n: int = 16) -> str:
    return t if len(t) <= n else t[: n - 1] + "…"


# ── (1) 예시 사용자 ──


def talk(items: list[str]) -> str:
    return ", ".join(x.removeprefix("title:") for x in items) if items else "(말하지 않음)"


def section_users(engine) -> str:
    per = load_personas()
    out = ["## 1. 예시 사용자\n"]
    out.append(
        "가상 사용자는 컴퓨터가 만든 '시험용 시청자'입니다. 좋아하는 것(정답 상자)을 숨겨 두고, 그 사람이 TV를 보는 모습을 흉내 내서 "
        "시청 기록을 만듭니다. 엔진에는 정답 상자를 알려 주지 않고, 하루표가 정답 상자를 얼마나 잘 맞히는지 채점합니다.\n"
    )
    out.append("| 사용자 | 나이 | 처음 설정에서 말한 것 | 정답 상자(숨긴 취향) | 시청 기록 |")
    out.append("| --- | --- | --- | --- | --- |")
    for pid, _day in SHOW:
        p = per[pid]
        t = p.truth
        says = f"장르 {talk(p.says.get('genres', []))} / 프로그램 {talk(p.says.get('series', []))} / 출연자 {talk(p.says.get('cast', []))}"
        box = f"장르 {', '.join(list(t['genres'])[:5])} / 프로그램 {talk(t['series'])} / 출연자 {', '.join(t['cast'][:4])}"
        out.append(f"| {pid} {p.name} | {p.age}세 | {says} | {box} | 단계별 0일·설정만·1일·2일·3일 |")
    out.append("")
    demo = load("demo")["seniors"]
    with engine.connect() as c:
        out.append(
            "실제 어르신 3명(시연용 데이터)입니다. 정답 상자는 없고, 설정에서 말한 것과 지금까지 본 기록이 전부입니다.\n"
        )
        out.append("| 시연 시청자 | 나이 | 설정에서 말한 것 | 기록(가장 많이 본 프로그램) |")
        out.append("| --- | --- | --- | --- |")
        for sid, s in demo.items():
            top = c.execute(
                text(
                    "select series_key, sum(watched_min) m from watch_logs where senior_id = :s "
                    "group by 1 order by 2 desc limit 3"
                ),
                {"s": sid},
            ).all()
            sp = s["seed_prefs"]
            says = f"장르 {talk(sp.get('genres', []))} / 프로그램 {talk(sp.get('series', []))} / 출연자 {talk(sp.get('cast', []))}"
            lg = s["logs"]
            rec = f"{lg.get('건수')}건, {lg.get('기간')}, 총 {lg.get('본 시간(분)')}분 — " + ", ".join(
                f"{k.removeprefix('title:')}({m}분)" for k, m in top
            )
            out.append(f"| {sid} {s['name']} | {s['age']}세 | {says} | {rec} |")
    return "\n".join(out) + "\n"


# ── (2) 수정 전후 편성표 ──


def section_tables(engine) -> str:
    per = load_personas()
    r1, r2 = load(V1), load(V2)
    idx = {name: {r["key"]: r for r in d["runs"]} for name, d in ((V1, r1), (V2, r2))}
    progs = {p.id: p for ps in load_programs(engine).values() for p in ps}
    day_progs: dict[date, list] = defaultdict(list)
    for p in progs.values():
        day_progs[p.start.date()].append(p)
    with engine.connect() as c:
        origin = dict(
            c.execute(
                text("select series_key, origin_country from series where origin_country is not null")
            ).all()
        )

    def mark(pid: str, persona, day: date, prog_id: str) -> str:
        p = progs.get(prog_id)
        if p is None:
            return ""
        chans, airs = defaultdict(set), Counter()
        for q in day_progs[day]:
            chans[q.series_key].add(q.channel_id)
            airs[q.series_key] += 1
        tags = []
        if persona.likes_strict(p):
            tags.append("✓")
        elif len(chans[p.series_key]) == 1 and airs[p.series_key] <= 2:
            tags.append("✗")
        if unfit_kind(p) == "외국어" or (origin.get(p.series_key) not in (None, "KR")):
            tags.append("외국")
        return "".join(tags)

    out = ["## 2. 수정 전후 편성표 비교\n"]
    out.append(
        "같은 사용자·같은 날짜·같은 정보 단계에서 수정 전(v1)과 수정 후(v2) 하루표를 시간대별로 나란히 놓았습니다. 표시: "
        "**✓** = 정답 상자에 있는(정답 프로그램·정답 출연자, 또는 좋아하는 장르이면서 평소 TV 켜는 시간대) '좋아할 방송', **✗** = '낯선 방송'(그날 한 채널에서 두 번 이하만 하고, 좋아할 방송도 아닌 것), "
        "**외국** = 외국 방송(외국어 채널·한글 없는 제목·제작 국가가 한국이 아닌 것으로 확인된 시리즈). 표시가 없으면 해당 없음. "
        "화담록처럼 한글로 적힌 외국 드라마는 제작 국가를 몰라 '외국'으로 표시되지 않고 ✗ 로만 보일 수 있습니다.\n"
    )
    for pid, day_s in SHOW:
        persona, day = per[pid], date.fromisoformat(day_s)
        for stage in SHOW_STAGES:
            key = f"{pid}|{day_s}|{stage}|있음"
            runs = {n: idx[n].get(key) for n in (V1, V2)}
            if not all(runs.values()):
                continue
            out.append(f"### {pid} {persona.name} · {day_s[5:]} · 정보 단계 '{stage}'\n")
            out.append("| 시간대 | 수정 전 (v1) | 수정 후 (v2) |")
            out.append("| --- | --- | --- |")
            for a, b in BINS:
                cells = []
                for n in (V1, V2):
                    items = [i for i in runs[n]["items"] if a <= datetime.fromisoformat(i["start"]).hour < b]
                    parts = []
                    for i in items:
                        t = datetime.fromisoformat(i["start"])
                        if i["kind"] == "lg":
                            parts.append(f"{t:%H:%M} LG콘텐츠")
                            continue
                        m = mark(pid, persona, day, i["program_id"])
                        parts.append(
                            f"{t:%H:%M} {short(i['title'])} ({short(i['channel_id'], 10)}) {m}".rstrip()
                        )
                    cells.append("<br>".join(parts) or "(비어 있음)")
                out.append(f"| {a:02d}~{b:02d} | {cells[0]} | {cells[1]} |")
            m1, m2 = runs[V1]["metrics"], runs[V2]["metrics"]
            out.append(
                f"\n이 하루표만 보면: 적중률 {f(m1['적중률'], True)} → {f(m2['적중률'], True)}, 낯선 방송 {f(m1['낯선방송비율'], True)} → "
                f"{f(m2['낯선방송비율'], True)}, 빈 시간 {m1['빈시간분']}분 → {m2['빈시간분']}분, 고유 좋아할 분 {m1['고유좋아할분']}분 → {m2['고유좋아할분']}분\n"
            )
    out.append("### 지표 요약 (전체 시나리오 평균)\n")
    out.append(
        "- **적중률**: 하루표 시간 중 정답 상자(좋아하는 것)에 맞는 방송이 차지하는 비율. 높을수록 좋음\n"
        "- **낯선 방송 비율**: 하루표 시간 중 낯선 방송이 차지하는 비율. 낮을수록 좋음\n"
        "- **빈 시간**: 하루표에 아무 방송도 없는 시간(분). 짧을수록 좋음\n"
        "- **고유 좋아할 분**: 서로 다른 회차 기준으로 좋아할 방송을 편성한 시간(분). 같은 회차를 두 번 넣으면 한 번만 셈. 길수록 좋음\n"
        "- **±60분 챙김**: 사용자가 실제로 본 방송을 하루표가 같은 시리즈의 ±60분 안에 넣었는지. 높을수록 좋음\n"
        "- '조정용'은 엔진을 고칠 때 보던 사용자·날짜, '검증용'은 고친 뒤 확인만 한 다른 사용자·날짜(과적합 방지)\n"
    )
    rows = [
        ("적중률", True),
        ("낯선방송비율", True),
        ("빈시간분", False),
        ("고유좋아할분", False),
        ("챙김률60", True),
    ]
    for split in ("조정용", "검증용"):
        out.append(f"**{split}**\n")
        out.append("| 지표 | 수정 전 (v1) | 수정 후 (v2) |")
        out.append("| --- | --- | --- |")
        names = {
            "적중률": "적중률",
            "낯선방송비율": "낯선 방송 비율",
            "빈시간분": "빈 시간(분)",
            "고유좋아할분": "고유 좋아할 분",
            "챙김률60": "±60분 챙김",
        }
        for k, pct in rows:
            out.append(f"| {names[k]} | {f(overall(V1, split, k), pct)} | {f(overall(V2, split, k), pct)} |")
        out.append("")
        out.append("정보 단계별(출연진 있음 기준):\n")
        out.append(
            "| 정보 단계 | 적중률 v1→v2 | 낯선 방송 v1→v2 | 빈 시간(분) v1→v2 | 고유 좋아할 분 v1→v2 |"
        )
        out.append("| --- | --- | --- | --- | --- |")
        for stage in ("없음", "설정만", "1일", "2일", "3일"):
            c = [
                f"{f(stage_value(V1, split, stage, k), p)} → {f(stage_value(V2, split, stage, k), p)}"
                for k, p in (
                    ("적중률", True),
                    ("낯선방송비율", True),
                    ("빈시간분", False),
                    ("고유좋아할분", False),
                )
            ]
            out.append(f"| {stage} | " + " | ".join(c) + " |")
        out.append("")
    return "\n".join(out) + "\n"


# ── (3) 엔진 변경 요약 ──

# (시도, 스위치, 기준 결과, 시도 결과, 되돌린 이유 한 줄)
REVERTED = [
    (
        "인기 교정(서로 다른 채널 수 순위)",
        "POPULARITY_3I",
        "v2_final",
        "v3_s1_pop3i",
        "낯선 방송이 오히려 늘고 ±60분이 나빠짐",
    ),
    (
        "채움 편성 감점",
        "FILLER_MODE=penalty",
        "v2_final",
        "v3_s2_penalty",
        "그 자리를 다른 낯선 방송이 채워 낯선 비율이 늘고 고유 분이 줄어듦",
    ),
    ("채움 편성 제외", "FILLER_MODE=drop", "v2_final", "v3_s2_drop", "위와 같음"),
    (
        "설정 비중 높이기",
        "SEED_ALPHA_MIN=0.9",
        "v2_final",
        "v3_s3_alpha",
        "적중·고유는 오르지만 ±60분과 낯선 방송이 나빠짐",
    ),
    (
        "제작 국가로 외국 판정",
        "FOREIGN_BY_ORIGIN",
        "v2_re3h",
        "v2_final_origin",
        "낯선 방송 비율이 안 내려가고 좋아할 분만 줄어듦",
    ),
    ("싫어함 감점", "DISLIKE", "v2_final", "v2_final_dislike", "모든 지표가 같아 효과 없음"),
    ("평소 본 시각 대체", "HABIT_FALLBACK", "v2_final", "v2_final_habit", "모든 지표가 같아 효과 없음"),
    ("출연자 그래프", "GRAPH", "v2_s4b", "v2_s5", "조정에서만 이득, 검증에서 나빠짐"),
    (
        "아는 정보 없는 방송 제외",
        "KNOWN_ONLY_FALLBACK",
        "v2_final",
        "v4_known",
        "낯선 비율은 그대로, 고유 좋아할 분이 크게 줄어듦",
    ),
    (
        "좁은 외국 의심 규칙(하루 3번↑)",
        "FOREIGN_SUSPECT",
        "v3_final",
        "v5_suspect",
        "낯선 비율이 거의 안 내려가고 한국 작품 오탐이 많음",
    ),
    (
        "좁은 외국 의심 규칙(하루 2번↑)",
        "FOREIGN_SUSPECT",
        "v3_final",
        "v5_suspect2",
        "위와 같음, 조정 고유 분 −4%",
    ),
]


def section_changes(engine) -> str:
    out = ["## 3. 엔진 변경 요약\n"]
    out.append("### 3-1. 문제 → 바꾼 것 → 지표 효과 → 파일\n")
    out.append("수정 전(v1)과 수정 후(v2)의 전체 평균 비교입니다(같은 날 새로 잰 결과).\n")
    out.append("| 지표 | 조정 v1 | 조정 v2 | 검증 v1 | 검증 v2 |")
    out.append("| --- | --- | --- | --- | --- |")
    for k, label, pct in (
        ("낭비분", "낭비 시간(분, 같은 회차를 또 넣은 시간 등)", False),
        ("부적합비율", "어린이·교육·성인·외국어 방송 비율", True),
        ("빈시간분", "빈 시간(분)", False),
        ("같은시리즈중복", "같은 시리즈 중복 편수", False),
        ("고유좋아할분", "고유 좋아할 분", False),
        ("적중률", "적중률", True),
        ("낯선방송비율", "낯선 방송 비율", True),
    ):
        out.append(
            f"| {label} | {f(overall(V1, '조정용', k), pct)} | {f(overall(V2, '조정용', k), pct)} | "
            f"{f(overall(V1, '검증용', k), pct)} | {f(overall(V2, '검증용', k), pct)} |"
        )
    out.append("")
    changes = (Path(__file__).parent / "V2_CHANGES.md").read_text(encoding="utf-8")
    out.append(
        "변경별 문제·바꾼 것·효과·파일 표는 `backend/bench/V2_CHANGES.md` 에 있습니다(측정값을 그 표에 옮겨 적은 것, 단계별 원본은 "
        "`bench/CHANGELOG.md` 와 `bench/results/*.json`). 아래는 그 표의 앞부분입니다.\n"
    )
    out.append(changes.split("## 이번 단계")[0].strip() + "\n")
    out.append("### 3-2. 되돌린 시도와 이유 (검증용 평균, 시도 전 → 시도 후)\n")
    out.append("| 시도 | 스위치 | 낯선 방송 | 고유 좋아할 분 | ±60분 챙김 | 되돌린 이유 |")
    out.append("| --- | --- | --- | --- | --- | --- |")
    for label, sw, a, b, why in REVERTED:
        try:
            cells = [
                f"{f(overall(a, '검증용', k), p)} → {f(overall(b, '검증용', k), p)}"
                for k, p in (("낯선방송비율", True), ("고유좋아할분", False), ("챙김률60", True))
            ]
        except FileNotFoundError:
            continue
        out.append(f"| {label} | {sw} | " + " | ".join(cells) + f" | {why} |")
    out.append(
        "\n채택 기준: 검증용 '고유 좋아할 분'과 '±60분 챙김'이 나빠지면 되돌림. 단 고유 좋아할 분이 2% 이내로 줄어도 낯선 방송 비율이 30% 이상 줄면 채택.\n"
    )

    out.append("### 3-3. 아직 약한 점\n")
    demo = load("demo")["seniors"]["s1"]["days"]["2026-12-04"]
    morning = [i for i in demo["v2"] if i["start"][11:16] < "12:00"]
    out.append("**아침 외국 드라마.** 시연 시청자 s1 의 12/4 아침(12시 전) v2 하루표:\n")
    out.append("| 시각 | 방송 | 채널 |")
    out.append("| --- | --- | --- |")
    for i in morning:
        out.append(f"| {i['start'][11:16]} | {i['title']} | {i['channel']} |")
    out.append("\n한글로 적힌 외국 드라마는 제목·제작 국가 정보로 가려내지 못해 아침 시간을 채웁니다.\n")
    out.append("**설정만 말한 단계** (검증용, 출연진 있음, v1 → v2):\n")
    out.append("| 지표 | v1 | v2 |")
    out.append("| --- | --- | --- |")
    for k, label, p in (
        ("적중률", "적중률", True),
        ("챙김률60", "±60분 챙김", True),
        ("낯선방송비율", "낯선 방송 비율", True),
    ):
        out.append(
            f"| {label} | {f(stage_value(V1, '검증용', '설정만', k), p)} | {f(stage_value(V2, '검증용', '설정만', k), p)} |"
        )
    out.append(
        f"\n**±60분 챙김**(전체 평균, 조정/검증): v1 {f(overall(V1, '조정용', '챙김률60'), True)}/{f(overall(V1, '검증용', '챙김률60'), True)} "
        f"→ v2 {f(overall(V2, '조정용', '챙김률60'), True)}/{f(overall(V2, '검증용', '챙김률60'), True)}. v2 는 낭비를 없애는 대신 사용자가 실제로 본 시각 근처에 넣는 비율은 v1 보다 낮습니다.\n"
    )
    d1, d0, d2 = load("disc_v1"), load("disc_v2_final"), load("disc_v3_final")
    out.append(
        "**발견 감소.** 좋아하는 출연자가 나오지만 본 적 없는 새 시리즈를 하루표에 넣는 비율('발견 챙김', 시리즈 기준):\n"
    )
    out.append("| 정보 단계 | v1 | v2 (발견 슬롯 끔) | v2 (발견 슬롯 1칸, 현재 기본) |")
    out.append("| --- | --- | --- | --- |")
    for stage in ("설정만", "1일", "2일", "3일"):

        def disc(d, stage=stage):
            rows = [r for r in d["summary"]["발견"] if r["stage"] == stage and r["cast"] == "있음"]
            vals = [r["발견챙김"] for r in rows if r.get("발견챙김") is not None]
            return round(mean(vals), 3) if vals else None

        out.append(f"| {stage} | {f(disc(d1), True)} | {f(disc(d0), True)} | {f(disc(d2), True)} |")
    out.append(
        "\n발견 슬롯을 끄면 v2 는 기록이 2일 이상 쌓인 뒤 v1 보다 새 시리즈를 덜 넣습니다. "
        "슬롯 1칸을 켜면 v1 이상이 되지만, 1일 → 3일로 기록이 길어질수록 여전히 줄어듭니다.\n"
    )

    out.append("### 3-4. 시험했으나 보류한 것\n")
    lst = (RESULTS / "foreign_suspect_list.md").read_text(encoding="utf-8")
    head = lst.splitlines()[0]
    tail = [ln for ln in lst.splitlines() if ln.startswith("→ 약")]
    out.append(
        f"- **외국 의심 규칙(FOREIGN_SUSPECT)**: {head}. {tail[0] if tail else ''} — 한국 작품 오탐이 많고(제목을 사람이 훑어 표시한 추정) 낯선 방송 비율이 안 내려가 꺼 둠."
    )
    H, S = load("origin_llm_trial"), load("origin_llm_trial_sonnet")

    def grade(r):
        a, t = r["answer"], r["truth"]
        if a == "모름":
            return "모름"
        if t == "KR":
            return "맞음" if a == "KR" else "틀림"
        if a == "KR":
            return "틀림"
        return "맞음" if (a == t or (a == "기타" and t not in ("JP", "CN", "US"))) else "틀림"

    def tally(D):
        rows = [r for r in D["rows"] if r["group"] != "의심"]
        c = Counter(grade(r) for r in rows)
        hi = sum(1 for r in rows if r["group"] == "비한국" and grade(r) == "맞음" and r["confidence"] >= 0.8)
        use = [r for r in rows if r["confidence"] >= 0.8 and r["answer"] != "모름"]
        return c, hi, len(use), sum(grade(r) == "맞음" for r in use)

    for name, D in (("Haiku 5.5", H), ("Sonnet 5.5(+줄거리·장르·등급)", S)):
        c, hi, nu, nc = tally(D)
        out.append(
            f"- **제작 국가 LLM 분류, {name}** (정답 있는 20건): 맞음 {c['맞음']}·틀림 {c['틀림']}·모름 {c['모름']}, 비한국 10건 중 확신도 0.8↑로 맞힌 수 {hi}, "
            f"0.8↑ 사용 {nu}건 중 {nc}건 맞음, 실제 비용 ${D['spent']:.4f}. 전체 실행은 아직 안 함(비용과 확신도 기준을 팀이 정해야 함)."
        )
    out.append("")
    out.append("### 3-5. 팀이 정할 것\n")
    out.append(
        "1. **기본 엔진 전환**: 기본 엔진은 v2 로 바뀜(이전 엔진은 `ENGINE_VERSION=v1`). 문제가 생기면 v1 로 되돌리는 기준을 정할지\n"
        "2. **RLS(행 단위 접근 제한) 등 DB 접근 규칙**: 개인 스키마(a_dev)와 공용 public 의 권한을 어떻게 나눌지\n"
        "3. **public `programs.is_new`·출연진(`cast`) 채우기**: 지금 public 에는 `is_new` 가 전부 0 이고 출연진이 비어 있어 v1 은 본방 구분·인물 점수를 못 씀. "
        "개인 스키마에서는 보강해 쓰고 있음 (데이터만 채워도 v1 이 좋아짐: bench/V2_CHANGES.md 끝부분)\n"
        "4. **외국 방송 문제**: 제작 국가 LLM 분류를 전체로 돌릴지(비용·확신도 기준), 외국 드라마 목록을 사람이 만들지\n"
    )
    return "\n".join(out) + "\n"


# ── (4) 프론트엔드용 ──


def section_frontend() -> str:
    from . import enrich

    out = ["## 4. 프론트엔드용\n"]
    out.append("### 4-1. API 는 바뀌었나\n")
    out.append(
        "**아니요.** 하루표 API(`GET /api/schedules/{senior_id}` 등)의 주소·응답 필드는 그대로입니다. 엔진만 v1/v2 중 고릅니다. "
        "응답 모양이 같다는 것은 테스트(`test_api_shape_same_with_v2`)가 확인합니다. 자세한 내용은 `docs/엔진v2_프론트엔드_전달.md`.\n"
    )
    out.append("### 4-2. ENGINE_VERSION 설정\n")
    out.append(
        "`backend/.env` 에 `ENGINE_VERSION=v1` 을 쓰면 이전 엔진, 비우거나 `v2` 이면 v2(기본). 서버를 다시 시작해야 반영됩니다.\n"
    )
    out.append("### 4-3. DB 에 추가된 칸 (개인 스키마 a_dev 에만 있음, public 에는 아직 없음)\n")
    out.append(
        "`bench/enrich.py` 의 `DDL` 에서 읽은 목록입니다. 전부 비어 있어도 되는(NULL 허용·기본값) 칸이라 기존 코드가 안 깨집니다.\n"
    )
    for s in enrich.DDL:
        one = " ".join(s.split())
        out.append(f"- `{one}`")
    out.append("")
    out.append("### 4-4. 새 PC 설정 순서\n")
    out.append(
        "1. 저장소 받기: `git clone <저장소 주소>` 후 `git switch <브랜치>`\n"
        "2. `cd backend && uv sync`\n"
        "3. `backend/.env` 만들기(`.env.example` 복사) 후 `TEAM_DB_URL=` 에 팀 DB 주소 넣기 (비밀번호가 들어 있으니 Git·메신저에 올리지 말 것)\n"
        "4. 비교 실행: `uv run python -m bench --engine v2 --compare baseline` (결과 `report.html`)\n"
        "5. `collect.db`(수집 DB)는 **없어도 됩니다**. 비교에 필요한 편성·시청자·기준 결과는 팀 DB 에서 읽습니다. 자세한 내용은 `backend/bench/README.md`.\n"
    )
    return "\n".join(out) + "\n"


def build() -> str:
    engine = db.team_engine()
    try:
        head = (
            f"# 하루표 엔진 v2 팀 요약 ({SUMMARY_NAME})\n\n"
            "> 이 문서의 숫자는 `backend/bench/results/*.json` 과 팀 DB 개인 스키마(a_dev)에서 프로그램이 읽어 온 값입니다. "
            f"v1/v2 비교는 같은 날 새로 잰 `{V1}` / `{V2}` 입니다. 생성: `uv run python -m bench.team_summary`\n\n"
            "실제 방송 제목이 들어 있어 Git 에 올리지 않습니다(`bench/out/` 은 .gitignore 대상).\n\n"
        )
        return (
            head
            + section_users(engine)
            + "\n"
            + section_tables(engine)
            + "\n"
            + section_changes(engine)
            + "\n"
            + section_frontend()
        )
    finally:
        engine.dispose()


def upload(body: str) -> None:
    engine = db.team_engine()
    try:
        with engine.begin() as c:
            c.execute(
                text(
                    'create table if not exists "a_dev".team_summary (name text primary key, body text, created_at timestamptz default now())'
                )
            )
            c.execute(
                text(
                    'insert into "a_dev".team_summary (name, body, created_at) values (:n, :b, now()) '
                    "on conflict (name) do update set body = excluded.body, created_at = now()"
                ),
                {"n": SUMMARY_NAME, "b": body},
            )
            n = c.execute(
                text('select length(body) from "a_dev".team_summary where name = :n'), {"n": SUMMARY_NAME}
            ).scalar_one()
        print(f"a_dev.team_summary '{SUMMARY_NAME}' 저장: {n}자")
    finally:
        engine.dispose()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    OUT.parent.mkdir(exist_ok=True)
    text_ = build()
    OUT.write_text(text_, encoding="utf-8")
    print(f"만듦: {OUT} ({len(text_)}자)")
    if "--upload" in sys.argv:
        upload(text_)
