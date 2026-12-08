"""실제 시연 시청자(s1~s3, a_dev 의 seniors·시청 기록·규칙) × 12/4·12/6·12/8 하루표를 v1/v2 로 만들어 저장.

    uv run python -m bench --demo        # → bench/results/demo.json (report.html 의 '시연 시청자' 절에 쓰임)

가상 시청자(bench/personas*.json)가 아니라 공통 DB 의 어르신 3명 그대로: seed_prefs·family_picks·user_rules·시청 기록.
하루표는 만든 뒤 되돌려서(롤백) a_dev 는 그대로 둔다.
"""

import json
import os
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.engine_v2 import switch
from app.models.db import Program, Senior, UserRule, WatchLog

from . import db

OUT = Path(os.environ.get("BENCH_DEMO_OUT") or Path(__file__).parent / "results" / "demo.json")
SENIORS = ["s1", "s2", "s3"]
DAYS = [date(2026, 12, 4), date(2026, 12, 6), date(2026, 12, 8)]


def _plan(session: Session, senior_id: str, day: date, version: str) -> list[dict[str, Any]]:
    resp = switch.make_schedule(session, senior_id, day, version)
    return [
        {
            "program_id": i.program_id,
            "title": i.title,
            "channel": i.channel_id,
            "start": i.start.isoformat(),
            "end": i.end.isoformat(),
            "kind": i.kind,
            "reason": i.reason,
        }
        for i in resp.items
    ]


def summarize_logs(logs: list[WatchLog]) -> dict[str, Any]:
    series = Counter(lg.series_key for lg in logs)
    genres = Counter(g for lg in logs for g in (lg.genres or [lg.genre]))
    cast = Counter(c for lg in logs for c in (lg.cast or []))
    days = sorted({lg.started_at.date().isoformat() for lg in logs})
    return {
        "건수": len(logs),
        "기간": f"{days[0]} ~ {days[-1]}" if days else "없음",
        "본 시간(분)": round(sum(lg.watched_min for lg in logs)),
        "자주 본 시리즈": [f"{k.split(':', 1)[-1]} ×{n}" for k, n in series.most_common(5)],
        "자주 본 장르": [f"{k} ×{n}" for k, n in genres.most_common(4)],
        "자주 나온 인물": [f"{k} ×{n}" for k, n in cast.most_common(5)],
    }


def diff(v1: list[dict], v2: list[dict]) -> dict[str, list[str]]:
    """들어간(v2 에만)/빠진(v1 에만)/바뀐(같은 시각대에 다른 방송) 방송. 시리즈 이름 기준."""
    pick1 = [i for i in v1 if i["kind"] == "pick"]
    pick2 = [i for i in v2 if i["kind"] == "pick"]
    t1 = {i["title"] for i in pick1}
    t2 = {i["title"] for i in pick2}
    changed = []
    for b in pick2:
        a = next((x for x in pick1 if x["start"][:13] == b["start"][:13] and x["title"] != b["title"]), None)
        if a and b["title"] not in t1 and a["title"] not in t2:
            changed.append(f"{b['start'][11:16]} {a['title']} → {b['title']}")
    return {
        "들어간": sorted(t2 - t1),
        "빠진": sorted(t1 - t2),
        "바뀐": changed,
        "같은 방송 수": len(t1 & t2),
    }


def run(engine: Engine) -> int:
    out: dict[str, Any] = {"made_at": datetime.now().isoformat(timespec="seconds"), "seniors": {}}
    with engine.connect() as conn:
        outer = conn.begin()
        try:
            session = Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
            for sid in SENIORS:
                senior = session.get(Senior, sid)
                logs = list(session.scalars(select(WatchLog).where(WatchLog.senior_id == sid)))
                rules = list(session.scalars(select(UserRule).where(UserRule.senior_id == sid)))
                entry: dict[str, Any] = {
                    "name": senior.name,
                    "age": senior.age,
                    "wake": senior.wake_time,
                    "sleep": senior.sleep_time,
                    "seed_prefs": senior.seed_prefs,
                    "family_picks": senior.family_picks,
                    "rules": [f"{r.kind} {r.target_type}:{r.target} {r.date or ''}".strip() for r in rules],
                    "logs": summarize_logs(logs),
                    "days": {},
                }
                for day in DAYS:
                    v1 = _plan(session, sid, day, "v1")
                    v2 = _plan(session, sid, day, "v2")
                    entry["days"][day.isoformat()] = {"v1": v1, "v2": v2, "diff": diff(v1, v2)}
                out["seniors"][sid] = entry
            _ = (Program, time, timedelta)
        finally:
            outer.rollback()
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"저장: {OUT}")
    for sid, e in out["seniors"].items():
        for d, v in e["days"].items():
            df = v["diff"]
            print(
                f"{sid} {d}: v1 {sum(i['kind'] == 'pick' for i in v['v1'])}편 v2 {sum(i['kind'] == 'pick' for i in v['v2'])}편 | "
                f"들어간 {len(df['들어간'])} 빠진 {len(df['빠진'])} 바뀐 {len(df['바뀐'])} 같은 {df['같은 방송 수']}"
            )
    return 0


def main() -> int:
    engine = db.team_engine()
    try:
        return run(engine)
    finally:
        engine.dispose()
