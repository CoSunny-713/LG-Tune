"""비교에 필요한 시청자 정의·기준 결과를 팀 DB 개인 스키마(a_dev)에 올리고, 로컬 파일이 없으면 거기서 읽는다.

    uv run python -m bench --upload-bench      # personas*.json → a_dev.bench_personas, 기준 결과 → a_dev.bench_baselines

새 PC 에서는 TEAM_DB_URL 만 있으면 된다: 로컬 파일(personas*.json, results/*.json)이 없을 때만 a_dev 에서 읽는다 (로컬 파일이 있으면 그것이 우선).
a_dev 에만 쓴다 (public 은 건드리지 않음).
"""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from . import db

HERE = Path(__file__).parent
PERSONA_FILES = ("personas", "personas_valid", "personas_discovery")
BASELINES = ("baseline", "v6_v1", "v6_v2", "v3_final")  # v1 기준, v1·v2 현재, v2 최종 (이름 → 같은 이름 파일)


def ensure_tables(engine: Engine) -> None:
    schema = db.schema_name()
    with engine.begin() as c:
        c.execute(
            text(
                f'create table if not exists "{schema}".bench_personas '
                "(name text primary key, body text not null, created_at timestamptz default now())"
            )
        )
        c.execute(
            text(
                f'create table if not exists "{schema}".bench_baselines '
                "(name text primary key, body text not null, created_at timestamptz default now())"
            )
        )


def upload(engine: Engine) -> dict[str, list[str]]:
    """로컬 파일 → a_dev (있으면 덮어씀). 올린 이름 목록."""
    schema = db.schema_name()
    ensure_tables(engine)
    done: dict[str, list[str]] = {"bench_personas": [], "bench_baselines": []}
    sets = (
        ("bench_personas", [(n, HERE / f"{n}.json") for n in PERSONA_FILES]),
        ("bench_baselines", [(n, HERE / "results" / f"{n}.json") for n in BASELINES]),
    )
    with engine.begin() as c:
        for table, files in sets:
            for name, path in files:
                if not path.exists():
                    continue
                c.execute(
                    text(
                        f'insert into "{schema}".{table} (name, body, created_at) values (:n, :b, now()) '
                        "on conflict (name) do update set body = excluded.body, created_at = now()"
                    ),
                    {"n": name, "b": path.read_text(encoding="utf-8")},
                )
                done[table].append(name)
    return done


def fetch(table: str, name: str, engine: Engine | None = None) -> Any | None:
    """a_dev.{table} 에서 name 의 JSON. 못 읽으면(접속 없음·표 없음·행 없음) None."""
    own = engine is None
    try:
        engine = engine or db.team_engine()
        with engine.connect() as c:
            row = c.execute(
                text(f'select body from "{db.schema_name()}".{table} where name = :n'), {"n": name}
            ).first()
        return json.loads(row[0]) if row else None
    except Exception:  # noqa: BLE001 — 접속·권한·표 없음: 호출한 쪽이 '없음'으로 처리 (오류 글에 주소가 섞일 수 있어 안 보임)
        return None
    finally:
        if own and engine is not None:
            engine.dispose()
