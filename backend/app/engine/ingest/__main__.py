"""명령줄로 넣기: uv run python -m app.engine.ingest --watch logs.csv [--epg epg.csv] [--plan 2026-12-01] [--dry-run]

DB 는 개발 DB(backend/.env 의 MYMODE_DB_PATH, API 와 같은 것. SQLite 파일 경로나 PostgreSQL 주소). --db 로 바꿀 수 있음. 결과표를 JSON 으로 찍는다.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from fastapi.encoders import jsonable_encoder

from . import import_and_plan


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m app.engine.ingest", description="편성표·시청 기록 넣고 하루표 짜기"
    )
    ap.add_argument("--epg", type=Path, help="편성표 파일 (CSV/JSON)")
    ap.add_argument("--watch", type=Path, help="시청 기록 파일 (CSV/JSON)")
    ap.add_argument("--plan", type=date.fromisoformat, help="넣은 뒤 이 날짜 하루표를 짬 (YYYY-MM-DD)")
    ap.add_argument(
        "--senior", action="append", help="하루표를 짤 어르신 (안 주면 기록이 들어간 어르신 전부)"
    )
    ap.add_argument("--mapping", help='칸 이름 매핑 JSON, 예: {"가구ID":"senior_id"}')
    ap.add_argument("--tz", help="시간대 없는 시각의 기준 (기본 Asia/Seoul)")
    ap.add_argument("--db", help="DB 파일 경로 또는 PostgreSQL 주소 (기본: 개발 DB)")
    ap.add_argument("--dry-run", action="store_true", help="검사·미리보기만, DB 는 그대로")
    ap.add_argument(
        "--create-missing-seniors", action="store_true", help="모르는 어르신 id 면 빈 자리를 만듦"
    )
    a = ap.parse_args(argv)
    if not (a.epg or a.watch):
        ap.error("--epg 나 --watch 중 하나는 있어야 해요")

    from ...api.schedules import get_session, open_session

    sessions = open_session(a.db) if a.db else get_session()
    session = next(sessions)
    try:
        out = import_and_plan(
            session,
            watch=a.watch.read_bytes() if a.watch else None,
            epg=a.epg.read_bytes() if a.epg else None,
            plan_date=a.plan,
            seniors=a.senior,
            mapping=json.loads(a.mapping) if a.mapping else None,
            tz=a.tz,
            dry_run=a.dry_run,
            create_missing_seniors=a.create_missing_seniors,
        )
    finally:
        sessions.close()
    summary = jsonable_encoder(out)
    for sid, sch in (summary.get("schedules") or {}).items():  # 하루표는 칸 수·첫 3칸만 (전체는 API 로)
        if sch:
            summary["schedules"][sid] = {
                "items": len(sch["items"]),
                "first": [f"{i['start'][11:16]} {i['title']} ({i['kind']})" for i in sch["items"][:3]],
            }
    json.dump(summary, sys.stdout, ensure_ascii=False, indent=2)
    print()
    errors = [r.get("error") for k, r in summary.items() if k != "schedules" and isinstance(r, dict)]
    return 1 if any(errors) else 0


if __name__ == "__main__":
    raise SystemExit(main())
