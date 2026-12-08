"""시나리오 실행 → 지표 → 결과 저장 / 기준판과 비교.

과적합 방지 분할
- 조정용: 평가일 12/4 × 시청자 p1·p2·p3          (엔진을 고칠 때 보는 것)
- 검증용: 평가일 12/6·12/8 × p4·p5 + q1·q2·q3     (고친 뒤 확인만. q 는 다른 난수로 만든 시청자)
시나리오 = 정보 단계 5(없음/설정만/1일/2일/3일) × 출연진(있음/지움)
- 정보 단계: 설정만 = says, 1~3일 = says + 평가일 바로 앞 N일 시뮬레이션 기록
- 출연진 지움: 표는 그대로, 실행할 때만 방송을 읽어 올 때 cast 를 비우고 시청 기록에도 cast 를 안 넣음
- 엔진은 app.engine_v2.switch.make_schedule (settings.engine_version 또는 --engine) 로 부른다.
  가상 시청자·기록은 a_dev 안 트랜잭션에 넣고, 하루표를 만든 뒤 전부 되돌린다 → a_dev 는 늘 복사본 그대로
"""

import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from statistics import mean
from typing import Any

from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.engine_v2 import switch
from app.models.db import Program, Senior, WatchLog

from . import db
from .sim import Persona, Prog, simulate_day, will_watch

HERE = Path(__file__).parent
RESULTS = HERE / "results"
SPLITS = {
    "조정용": {"personas": ["p1", "p2", "p3"], "days": [date(2026, 12, 4)]},
    "검증용": {"personas": ["p4", "p5", "q1", "q2", "q3"], "days": [date(2026, 12, 6), date(2026, 12, 8)]},
    # 발견: 좋아하는 인물이 기록에 없는 새 시리즈에도 나오는 경우. 기본 실행에는 안 들어가고 --splits 발견 으로만
    "발견": {"personas": ["d1", "d2", "d3"], "days": [date(2026, 12, 6), date(2026, 12, 8)]},
}
ACTIVE_SPLITS = ["조정용", "검증용"]  # 기본으로 돌리는 분할 (--splits 로 바꿈)
STAGES = ["없음", "설정만", "1일", "2일", "3일"]
CAST_MODES = ["있음", "지움"]
HISTORY_DAYS = {"없음": 0, "설정만": 0, "1일": 1, "2일": 2, "3일": 3}
METRIC_KEYS = [
    "적중률",
    "장르일치율",
    "좋아할방송분",
    "고유좋아할분",
    "낭비분",
    "하루표분",
    "챙김률",
    "챙김률시리즈",
    "챙김률60",
    "낯선방송비율",
    "최애누락",
    "최애편성수",
    "발견챙김",
    "발견챙김방송",
    "발견수",
    "선호인물예측",
    "부적합비율",
    "빈시간분",
    "취침후분",
    "장르쏠림",
    "같은시리즈중복",
    "근거없는이유",
    "이유종류수",
]

# ── 부적합 콘텐츠 (bench 자체 판정. 엔진 v2 의 판정과 따로 적었지만 둘 다 제목·채널 규칙이라 비슷함) ──
HANGUL = re.compile("[가-힣]")
KIDS_EDU = re.compile(
    r"키즈|어린이|유아|동요|뽀로로|타요|핑크퐁|아기상어|로보카|초등|중학|고등|수능|교과서|강좌|파닉스|만점왕|시험대비|왕초보 영어"
)
KIDS_EDU_CHANNELS = {"EBS English", "EBS+1", "EBS+2", "EBS2", "방송대학TV", "육아방송", "대교 뉴이프Plus"}
ADULT = re.compile(r"19금|에로|성인 ?(?:영화|채널)")


def unfit_kind(p: Prog) -> str | None:
    """채널 분류·시청 등급이 우선, 제목 규칙은 보조 (3g). a_dev 보강 칸이 없으면 제목·채널 이름 규칙만."""
    if (
        p.chan_kids
        or p.chan_category == "어린이/교육"
        or p.channel_id in KIDS_EDU_CHANNELS
        or KIDS_EDU.search(p.title)
    ):
        return "어린이·교육"
    if p.rating == "19세" or ADULT.search(p.title):
        return "성인"
    if p.chan_foreign or not HANGUL.search(p.title):
        return "외국어"
    return None


# ── 출연진 지움 (실행 중에만): 방송을 읽어 올 때 cast 를 비운다. set_committed_value 라 DB 에는 안 써짐 ──
_hide_cast = False
_hide_new = False  # --no-new: 방송을 읽어 올 때 is_new 를 모두 False 로 (본방 표시의 가치를 재는 비교용, DB 는 안 바뀜)
OVERRIDES: dict[str, object] = {}  # --set KEY=VALUE 로 이번 실행에서만 바꾼 엔진 설정 (결과 파일에 기록)
NO_EXTRA = False  # --no-extra: 보강된 칸(회차·재방송·등급·채널 분류)을 엔진에 안 보여 줌 (그 칸들의 가치를 재는 비교용)


@event.listens_for(Program, "load")
def _maybe_hide_cast(target: Program, _ctx: Any) -> None:
    if _hide_cast:
        set_committed_value(target, "cast", [])
    if _hide_new:
        set_committed_value(target, "is_new", False)


def load_personas() -> dict[str, Persona]:
    """가상 시청자. 로컬 personas*.json 이 있으면 그것을, 없으면 a_dev.bench_personas 에서 (새 PC: TEAM_DB_URL 만으로)."""
    from . import store

    out = {}
    for stem in store.PERSONA_FILES:
        path = HERE / f"{stem}.json"
        data = (
            json.loads(path.read_text(encoding="utf-8"))
            if path.exists()
            else store.fetch("bench_personas", stem)
        )
        for p in (data or {}).get("personas", []):
            out[p["id"]] = Persona(**p)
    return out


def load_programs(engine: Engine) -> dict[date, list[Prog]]:
    """시뮬레이터용 편성 (search_path = 개인 스키마). 시작 날짜별로."""
    out: dict[date, list[Prog]] = defaultdict(list)
    # 순서를 고정해야 시뮬레이터 난수 결과가 DB 안 행 순서(UPDATE 뒤 바뀜)와 상관없이 같다
    q = (
        'select p.id, p.channel_id, p.title, p.series_key, p.genre, p.genres, p.start, p."end", p."cast", '
        "p.rating, c.category, c.is_foreign, c.is_kids, p.episode "
        "from programs p left join channels c on c.id = p.channel_id order by p.start, p.id"
    )
    with engine.connect() as c:
        for r in c.execute(text(q)):
            p = Prog(
                r[0], r[1], r[2], r[3], r[4], tuple(r[5] or []), r[6], r[7], tuple(r[8] or []),
                r[9], r[10], bool(r[11]), bool(r[12]), r[13],
            )  # fmt: skip
            out[p.start.date()].append(p)
    return out


REASON_KINDS = [
    ("함께 나온", "인물 연결"),
    ("님이 나와요", "인물"),
    ("좋아하신다고 한 프로그램", "시리즈"),
    ("자주 보시는 프로그램", "시리즈"),
    ("좋아하시는", "장르"),
    ("이 시간에", "시간대"),
    ("자주 보시는 채널", "채널 습관"),
    ("많은 분이", "집단 인기"),
    ("에서 하는", "채널 등급"),
    ("생방송", "새 회차·생방송"),
    ("새로 하는", "새 회차·생방송"),
    ("가족이", "가족 추천"),
    ("채널을 그대로", "채널 유지"),
    ("빈 시간에", "LG 빈 시간"),
    ("매일 챙겨", "챙김 규칙"),
    ("오늘 볼 만한", "기본"),
]


def reason_kind(reason: str) -> str:
    for key, kind in REASON_KINDS:
        if key in reason:
            return kind
    return "기타"


def grounded(reason: str, p: Prog | None, start: datetime, seed: dict, logs: list[WatchLog]) -> bool:
    """이유 문장이 실제로 근거(설정 또는 5분 이상 본 기록)가 있는가."""
    kept = [lg for lg in logs if lg.watched_min >= 5 and not lg.cancelled]
    kind = reason_kind(reason)
    if kind == "인물 연결":
        return True  # 출연자 연결(series_people)에서 온 문장 — 데이터 사실이라 근거 있음으로 침
    if kind == "인물":
        name = reason.split(" 님이")[0]
        return name in (seed.get("cast") or []) or any(name in (lg.cast or []) for lg in kept)
    if kind == "시리즈":
        key = p.series_key if p else None
        return key in (seed.get("series") or []) or any(lg.series_key == key for lg in kept)
    if kind == "장르":
        genres = set(seed.get("genres") or []) | {g for lg in kept for g in (lg.genres or [lg.genre])}
        return any(g in reason for g in genres)
    if kind == "시간대":
        minute = start.hour * 60 + start.minute
        return any(abs(lg.started_at.hour * 60 + lg.started_at.minute - minute) <= 90 for lg in kept)
    if kind == "채널 습관":
        return p is not None and any(lg.channel_id == p.channel_id for lg in kept)
    return kind != "가족 추천"  # bench 시청자는 가족 추천이 없음


def _minutes(a: datetime, b: datetime) -> float:
    return max(0.0, (b - a).total_seconds() / 60)


def measure(
    items: list[dict[str, Any]],
    persona: Persona,
    day: date,
    progs: dict[str, Prog],
    watch_ids: list[str],
    top_cast: list[str],
    seed: dict | None = None,
    logs: list[WatchLog] | None = None,
    day_progs: list[Prog] | None = None,
    history_series: set[str] | None = None,
) -> dict[str, Any]:
    seed, logs = seed or {}, logs or []
    wake = datetime.combine(day, time.fromisoformat(persona.wake))
    sleep = datetime.combine(day, time.fromisoformat(persona.sleep))
    clip = lambda i: (max(wake, i["start"]), min(sleep, i["end"]))
    total = sum(_minutes(*clip(i)) for i in items)
    tv = [i for i in items if i["kind"] in ("pick", "fill") and i["program_id"] in progs]  # 실제 방송 칸
    picks = [i for i in items if i["kind"] == "pick"]

    def share(cond) -> float:
        return (
            round(sum(_minutes(*clip(i)) for i in tv if cond(progs[i["program_id"]])) / total, 3)
            if total
            else 0.0
        )

    truth_genres = persona.truth["genres"]
    covered, cur = 0.0, wake
    for s, e in sorted(clip(i) for i in items):
        s = max(s, cur)
        if e > s:
            covered += _minutes(s, e)
            cur = e
    genre_min: Counter[str] = Counter()
    for i in picks:
        p = progs.get(i["program_id"])
        if p:
            genre_min[p.genre] += _minutes(*clip(i))
    series = [progs[i["program_id"]].series_key for i in picks if i["program_id"] in progs]
    pick_ids = {i["program_id"] for i in picks}
    pick_series = {progs[i["program_id"]].series_key for i in picks if i["program_id"] in progs}
    watch_series = [progs[w].series_key for w in watch_ids if w in progs]
    # 최애 누락: 정답 선호 프로 중 그날 (기상~취침에 시작하는) 방송이 있는데 하루표 pick 에 없는 수
    awake = {p.series_key for p in (day_progs or []) if wake <= p.start < sleep}
    favs_today = [k for k in persona.truth["series"] if k in awake]
    truth_cast = persona.truth["cast"]
    # 발견: 좋아하는 인물이 나오는데 시청 기록에 없는 시리즈의 방송 (기상~취침에 시작). 하루표 pick 에 든 비율
    seen_series = history_series or set()
    discover = [
        p
        for p in (day_progs or [])
        if wake <= p.start < sleep and set(p.cast) & set(truth_cast) and p.series_key not in seen_series
    ]
    discover_series = {p.series_key for p in discover}

    # 고유 좋아할 분 / 낭비 분: 같은 (시리즈, 회차)는 하루에 한 번만 센다 (회차를 모르면 시리즈 하나로 봄)
    seen: set[tuple[str, str]] = set()
    unique_liked = waste = 0.0
    for i in sorted(tv, key=lambda i: i["start"]):
        p = progs[i["program_id"]]
        key = (p.series_key, p.episode or "?")
        m = _minutes(*clip(i))
        if key in seen:
            waste += m
        else:
            seen.add(key)
            if persona.likes_strict(p):
                unique_liked += m
    # 챙김률60: 볼 방송과 같은 시리즈가 ±60분 안에 하루표 pick 에 있으면 챙김
    pick_starts: dict[str, list[datetime]] = defaultdict(list)
    for i in picks:
        if i["program_id"] in progs:
            pick_starts[progs[i["program_id"]].series_key].append(i["start"])
    caught60 = [
        any(
            abs((st - progs[w].start).total_seconds()) <= 3600
            for st in pick_starts.get(progs[w].series_key, [])
        )
        for w in watch_ids
        if w in progs
    ]
    # 낯선 방송: 그날 한 채널에서만, 두 번 이하 방송하는 시리즈 (정답 선호는 제외) — 인기·친숙 신호가 낮은 방송
    chans_of: dict[str, set[str]] = defaultdict(set)
    airs_of: Counter[str] = Counter()
    for p in day_progs or []:
        chans_of[p.series_key].add(p.channel_id)
        airs_of[p.series_key] += 1

    def minutes_of(cond) -> int:
        return round(sum(_minutes(*clip(i)) for i in tv if cond(progs[i["program_id"]])))

    return {
        "좋아할방송분": minutes_of(persona.likes_strict),
        "고유좋아할분": round(unique_liked),
        "낭비분": round(waste),
        "챙김률60": round(sum(caught60) / len(caught60), 3) if caught60 else None,
        "낯선방송비율": share(
            lambda p: (
                len(chans_of.get(p.series_key, ())) == 1
                and airs_of.get(p.series_key, 0) <= 2
                and not persona.likes_strict(p)
            )
        ),
        "하루표분": round(total),
        "적중률": share(persona.likes_strict),
        "장르일치율": share(lambda p: any(g in truth_genres for g in (p.genres or (p.genre,)))),
        "챙김률": round(len(set(watch_ids) & pick_ids) / len(watch_ids), 3) if watch_ids else None,
        "챙김률시리즈": round(sum(k in pick_series for k in watch_series) / len(watch_series), 3)
        if watch_series
        else None,
        "최애누락": sum(k not in pick_series for k in favs_today),
        "최애편성수": len(favs_today),
        "발견수": len(discover_series),
        "발견챙김": round(len(discover_series & pick_series) / len(discover_series), 3)
        if discover_series
        else None,
        "발견챙김방송": round(sum(p.id in pick_ids for p in discover) / len(discover), 3)
        if discover
        else None,
        "선호인물예측": round(len(set(top_cast[:10]) & set(truth_cast)) / len(truth_cast), 3),
        "부적합비율": share(lambda p: unfit_kind(p) is not None and p.genre not in truth_genres),
        "빈시간분": round(_minutes(wake, sleep) - covered),
        "취침후분": round(sum(_minutes(max(sleep, i["start"]), i["end"]) for i in items)),
        "장르쏠림": round(max(genre_min.values()) / sum(genre_min.values()), 3) if genre_min else 0.0,
        "쏠린장르": genre_min.most_common(1)[0][0] if genre_min else "",
        "같은시리즈중복": len(series) - len(set(series)),
        "근거없는이유": sum(
            1 for i in items if not grounded(i["reason"], progs.get(i["program_id"]), i["start"], seed, logs)
        ),
        "이유종류": sorted({reason_kind(i["reason"]) for i in items}),
        "하루표칸": len(items),
        "볼방송수": len(watch_ids),
    }


def _logs_for(views: list, senior_id: str, hide_cast: bool) -> list[WatchLog]:
    return [
        WatchLog(
            senior_id=senior_id,
            channel_id=v.prog.channel_id,
            series_key=v.prog.series_key,
            genre=v.prog.genre,
            genres=list(v.prog.genres),
            cast=[] if hide_cast else list(v.prog.cast),
            started_at=v.started_at,
            watched_min=round(v.minutes, 1),
            feedback=v.feedback,
            how_started=v.how,
            cancelled=False,
        )
        for v in views
    ]


def plan_runs(personas: dict[str, Persona]) -> list[tuple[str, Persona, date]]:
    return [
        (split, personas[pid], d)
        for split, s in SPLITS.items()
        if split in ACTIVE_SPLITS
        for pid in s["personas"]
        for d in s["days"]
    ]


def run_all(engine: Engine, version: str) -> dict[str, Any]:
    global _hide_cast
    if NO_EXTRA and version == "v2":
        from app.engine_v2 import service as v2_service
        from app.engine_v2.extra import Extra

        v2_service.load_extra = lambda *_a, **_k: Extra()  # 이 실행 안에서만
    personas = load_personas()
    by_day = load_programs(engine)
    by_id = {p.id: p for ps in by_day.values() for p in ps}
    sims: dict[tuple[str, date], list] = {}

    def sim(persona: Persona, d: date) -> list:
        if (persona.id, d) not in sims:
            sims[(persona.id, d)] = simulate_day(persona, d, by_day.get(d, []))
        return sims[(persona.id, d)]

    runs = []
    for split, persona, day in plan_runs(personas):
        watch_ids = will_watch(sim(persona, day))
        for stage in STAGES:
            hist = [day - timedelta(days=k) for k in range(HISTORY_DAYS[stage], 0, -1)]
            views = [v for d in hist for v in sim(persona, d)]
            seed = {} if stage == "없음" else dict(persona.says)
            for cast_mode in CAST_MODES:
                hide = cast_mode == "지움"
                sid = f"bench_{persona.id}"
                with engine.connect() as conn:
                    outer = conn.begin()
                    try:
                        session = Session(
                            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
                        )
                        senior = Senior(
                            id=sid,
                            name=persona.name,
                            age=persona.age,
                            wake_time=persona.wake,
                            sleep_time=persona.sleep,
                            pref_source="self" if seed else "none",
                            seed_prefs=seed,
                            family_picks=[],
                        )
                        logs = _logs_for(views, sid, hide)
                        session.add(senior)
                        session.add_all(logs)
                        session.flush()
                        _hide_cast = hide
                        resp = switch.make_schedule(session, sid, day, version)
                        top = switch.cast_ranking(logs, senior, day, version, session)[:10]
                    finally:
                        _hide_cast = False
                        outer.rollback()  # 시청자·기록·plan_items 모두 되돌림
                items = [
                    {
                        "program_id": i.program_id,
                        "channel_id": i.channel_id,
                        "title": i.title,
                        "start": i.start,
                        "end": i.end,
                        "kind": i.kind,
                        "reason": i.reason,
                        "score": i.score,
                    }
                    for i in resp.items
                ]
                m = measure(
                    items,
                    persona,
                    day,
                    by_id,
                    watch_ids,
                    top,
                    seed,
                    logs,
                    by_day.get(day, []),
                    {v.prog.series_key for v in views},
                )
                runs.append(
                    {
                        "key": f"{persona.id}|{day.isoformat()}|{stage}|{cast_mode}",
                        "split": split,
                        "persona": persona.id,
                        "day": day.isoformat(),
                        "stage": stage,
                        "cast": cast_mode,
                        "logs": len(views),
                        "top_cast": top,
                        "items": [
                            {**i, "start": i["start"].isoformat(), "end": i["end"].isoformat()} for i in items
                        ],
                        "metrics": m,
                    }
                )
        print(f"  [{split}] {persona.id} {day} 끝", flush=True)
    return {"runs": runs, "summary": summarize(runs)}


def summarize(runs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """분할(조정용·검증용)별, 시나리오(정보 단계 × 출연진)별 평균."""
    out: dict[str, list[dict[str, Any]]] = {}
    for split in dict.fromkeys(r.get("split", "전체") for r in runs):
        rows = []
        for stage in STAGES:
            for cast_mode in CAST_MODES:
                rs = [
                    r["metrics"]
                    for r in runs
                    if r.get("split", "전체") == split and r["stage"] == stage and r["cast"] == cast_mode
                ]
                if not rs:
                    continue

                def avg(k: str, rs: list = rs) -> float | None:
                    vals = [x[k] for x in rs if x.get(k) is not None]
                    return round(mean(vals), 3) if vals else None

                row = {
                    "scenario": f"{stage} / 출연진 {cast_mode}",
                    "stage": stage,
                    "cast": cast_mode,
                    "n": len(rs),
                }
                row.update({k: avg(k) for k in METRIC_KEYS if k != "이유종류수"})
                row["이유종류수"] = round(mean(len(x["이유종류"]) for x in rs), 2)
                row["이유종류"] = dict(Counter(k for x in rs for k in x["이유종류"]).most_common())
                rows.append(row)
        out[split] = rows
    return out


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], check=False, capture_output=True, text=True, cwd=HERE
        ).stdout.strip()

    return {
        "commit": git("rev-parse", "HEAD"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(git("status", "--porcelain", "--", "../app")),  # 엔진·앱 코드에 커밋 안 된 변경이 있나
    }


def execute(engine: Engine, version: str) -> dict[str, Any]:
    n = len(plan_runs(load_personas())) * len(STAGES) * len(CAST_MODES)
    print(f"엔진 {version} · 시나리오 {n}개 실행 (스키마 {db.schema_name()})")
    state = git_state()  # 돌리기 시작할 때의 코드 상태를 기록 (도중에 파일을 고쳐도 섞이지 않게)
    result = run_all(engine, version)
    return {
        "made_at": datetime.now().isoformat(timespec="seconds"),
        "engine": version,
        "overrides": dict(OVERRIDES),
        "schema": db.schema_name(),
        **state,
        **result,
    }


def _write(name: str, result: dict[str, Any]) -> Path:
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _read(name: str) -> dict[str, Any] | None:
    """저장된 결과. 로컬 results/NAME.json 이 있으면 그것을, 없으면 a_dev.bench_baselines 에서."""
    from . import store

    path = RESULTS / f"{name}.json"
    return (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else store.fetch("bench_baselines", name)
    )


def save(engine: Engine, name: str, version: str) -> int:
    result = execute(engine, version)
    path = _write(name, result)
    print(
        f"저장: {path} (엔진 {version}, 커밋 {result['commit'][:10]}{' + 커밋 안 된 변경' if result['dirty'] else ''})"
    )
    print_summary(result["summary"])
    return 0


def compare(engine: Engine, name: str, version: str, keep: str | None = None) -> int:
    from .report import write_report

    before = _read(name)
    if before is None:
        print(
            f"기준판이 없어요: {RESULTS / name}.json 도, 팀 DB(a_dev.bench_baselines)에도 없음 → 먼저 --save {name} 또는 --upload-bench"
        )
        return 1
    after = execute(engine, version)
    _write("current", after)
    if keep:
        _write(keep, after)
        print(f"이번 결과를 results/{keep}.json 으로도 저장")
    out, changed = write_report(before, after, name, "지금")
    print_summary(after["summary"])
    print(f"바뀐 하루표 칸 {changed}개 → {out}")
    return 0


def report_only(a: str, b: str, out_name: str) -> int:
    """저장된 두 결과로 보고서만 (다시 돌리지 않음)."""
    from .report import write_report

    before, after = _read(a), _read(b)
    if before is None or after is None:
        print(f"결과 파일이 없어요: {a if before is None else b}")
        return 1
    out, changed = write_report(before, after, a, b, out_name)
    print(f"{a} → {b}: 바뀐 하루표 칸 {changed}개 → {out}")
    return 0


def print_summary(summary: dict[str, list[dict[str, Any]]]) -> None:
    for split, rows in summary.items():
        print(f"[{split}] 시나리오 | " + " | ".join(METRIC_KEYS))
        for s in rows:
            print(f"{s['scenario']} | " + " | ".join(str(s.get(c)) for c in METRIC_KEYS))
