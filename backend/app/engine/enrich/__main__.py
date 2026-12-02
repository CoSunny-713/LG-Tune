"""명령줄: uv run python -m app.engine.enrich [--dry-run] [--llm --max-calls 5 --max-usd 0.05] [--db 경로]

DB 는 개발 DB(backend/.env 의 MYMODE_DB_PATH). 결과 숫자를 JSON 으로 찍는다.
LLM 은 --llm 을 줘야만 부른다. backend/.env 에 LLM_PROVIDER=claude 와 ANTHROPIC_API_KEY 가 있어야 진짜로 묻는다.
"""

import argparse
import json
import sys
from dataclasses import asdict

from . import MIN_CONFIDENCE, run
from .llm import BATCH


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m app.engine.enrich", description="빠진 방송 정보(장르·태그) 채우기"
    )
    ap.add_argument("--db", help="DB 파일 경로 또는 PostgreSQL 주소 (기본: 개발 DB)")
    ap.add_argument("--dry-run", action="store_true", help="숫자만 본다. DB 그대로, LLM 안 부름")
    ap.add_argument("--llm", action="store_true", help="규칙으로 안 된 것만 LLM 에 묻는다 (돈 듦)")
    ap.add_argument("--max-calls", type=int, default=5, help="한 번 실행에 LLM 을 부를 최대 횟수 (기본 5)")
    ap.add_argument("--max-usd", type=float, default=0.05, help="한 번 실행에 쓸 최대 금액, 달러 (기본 0.05)")
    ap.add_argument("--batch", type=int, default=BATCH, help=f"한 번에 묻는 프로그램 수 (기본 {BATCH})")
    ap.add_argument(
        "--min-confidence", type=float, default=MIN_CONFIDENCE, help="이 확신 미만인 LLM 답은 안 입힘"
    )
    ap.add_argument("--all-hours", action="store_true", help="새벽에만 나오는 프로그램도 LLM 에 묻는다")
    a = ap.parse_args(argv)

    from ...api.schedules import get_session, open_session

    sessions = open_session(a.db) if a.db else get_session()
    session = next(sessions)
    try:
        rep = run(
            session,
            dry_run=a.dry_run,
            use_llm=a.llm,
            max_calls=a.max_calls,
            max_usd=a.max_usd,
            batch=a.batch,
            min_confidence=a.min_confidence,
            day_only=not a.all_hours,
        )
    finally:
        sessions.close()
    json.dump(asdict(rep), sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
