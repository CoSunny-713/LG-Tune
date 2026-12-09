"""하루표 API 를 여러 번 불러 '요청마다 걸린 시간·새 DB 접속 수·SQL 수'를 잰다.

DB 는 backend/.env 설정 그대로 (ENGINE_DB_SCHEMA=a_dev 면 팀 DB, 비면 로컬 SQLite).
서버를 따로 켤 필요 없음. 서버 켤 때 하는 일(lifespan)도 같이 잰다.

    uv run python scripts/bench_schedule_api.py                     # /api/schedules/s1/view 5번
    uv run python scripts/bench_schedule_api.py --path /api/schedules/s1 --n 10
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import Pool

from app.main import app

count = {"connect": 0, "sql": 0}


@event.listens_for(Pool, "connect")
def _on_connect(*_a) -> None:
    count["connect"] += 1


@event.listens_for(Engine, "before_cursor_execute")
def _on_sql(*_a) -> None:
    count["sql"] += 1


def snap() -> tuple[float, int, int]:
    return time.perf_counter(), count["connect"], count["sql"]


def line(label: str, before: tuple[float, int, int], extra: str = "") -> None:
    t, c, s = snap()
    print(f"{label:<10} {t - before[0]:7.2f}초  새 접속 {c - before[1]:3}  SQL {s - before[2]:4}  {extra}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default="/api/schedules/s1/view")
    ap.add_argument("--n", type=int, default=5)
    a = ap.parse_args()
    t0 = snap()
    with TestClient(app) as client:  # with = 서버 켜기·끄기(lifespan)까지 실행
        line("서버 켜기", t0)
        for i in range(1, a.n + 1):
            b = snap()
            r = client.get(a.path)
            line(f"요청 {i}", b, f"(HTTP {r.status_code})")


if __name__ == "__main__":
    main()
