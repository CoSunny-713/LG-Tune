"""로컬 진열대(mymode.db) → 팀 공용 DB(Supabase PostgreSQL) 동기화. 추가만 한다.

    # 미리 보기 (읽기 전용, 넣지 않음)
    uv run --with "psycopg[binary]" python -m app.data.team_sync --from 2026-12-06 --to 2026-12-08 --dry-run
    # 넣기
    uv run --with "psycopg[binary]" python -m app.data.team_sync --from 2026-12-06 --to 2026-12-08
    # 비교만 (읽기 전용): channels·programs·seniors 해시 + programs 날짜별 행 수
    uv run --with "psycopg[binary]" python -m app.data.team_sync --compare

지키는 것
- 주소는 settings.team_db_url(backend/.env 의 TEAM_DB_URL)에서만 읽고 출력하지 않는다. 오류에도 안 찍히게 종류만 보여 줌
- 그 날짜들의 programs 만 `INSERT ... ON CONFLICT (id) DO NOTHING`. 기존 행 수정·삭제, 다른 표 변경 없음 (UPDATE·DELETE 문 자체가 없음)
- 팀 DB 에 없는 채널의 방송은 넣지 않고 보고만 (채널은 추가하지 않음)
- 팀 DB 의 cast_roles 는 NOT NULL·기본값 없음 → {} , episode 는 NULL
- 한 트랜잭션. 넣기 전후 날짜별 행 수를 보여 주고, 기대와 다르면 롤백
- --dry-run·--compare 는 읽기 전용 연결 (SET SESSION ... READ ONLY)
- test 프로필(CI)에서는 실행 거부 — 테스트는 메모리 SQLite 만 쓴다
- 드라이버(psycopg)는 의존성에 넣지 않았다. 실행할 때만 `uv run --with "psycopg[binary]"`

해시 방식 (팀원과 맞춘 것): 기본키(id)를 UTF-8 바이트 순으로 정렬하고, 각 줄을 \\n 으로 이어 UTF-8 md5.
줄 = channels `id|number`, programs `id|channel_id|title`, seniors `id` (빈 값은 빈 문자열)
"""

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app.settings import settings

HASH_COLUMNS = {"channels": ["id", "number"], "programs": ["id", "channel_id", "title"], "seniors": ["id"]}
PROGRAM_COLUMNS = [
    "id",
    "channel_id",
    "title",
    "series_key",
    "genre",
    "genres",
    "start",
    "end",
    "cast",
    "is_new",
    "is_live",
]
INSERT_SQL = (
    'insert into public.programs (id, channel_id, title, series_key, genre, genres, start, "end", "cast", '
    "cast_roles, episode, is_new, is_live) "
    "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, %s) on conflict (id) do nothing"
)


class SyncError(Exception):
    """멈춰야 하는 상황 (롤백함)."""


# ── 계산 (네트워크 없음, 테스트 대상) ──


@dataclass
class Plan:
    rows: list[tuple[Any, ...]]  # 넣을 방송 (PROGRAM_COLUMNS 순서)
    skipped: list[tuple[Any, ...]] = field(default_factory=list)  # 팀 DB 에 없는 채널이라 뺀 방송
    new_channels: list[str] = field(default_factory=list)
    already: int = 0  # 팀 DB 에 같은 id 가 이미 있는 방송 (ON CONFLICT 로 건너뜀)
    expected: dict[str, int] = field(default_factory=dict)  # 날짜 → 실제로 늘어날 행 수


def day_of(start: Any) -> str:
    return str(start)[:10]


def make_plan(rows: list[tuple[Any, ...]], team_channels: set[str], existing_ids: set[str]) -> Plan:
    """로컬 방송을 '넣을 것 / 채널이 없어 뺄 것' 으로 나누고, 날짜별로 늘어날 행 수를 계산한다."""
    new_channels = sorted({r[1] for r in rows} - team_channels)
    ok = [r for r in rows if r[1] in team_channels]
    fresh = [r for r in ok if r[0] not in existing_ids]
    return Plan(
        rows=ok,
        skipped=[r for r in rows if r[1] not in team_channels],
        new_channels=new_channels,
        already=len(ok) - len(fresh),
        expected=dict(sorted(Counter(day_of(r[6]) for r in fresh).items())),
    )


def expected_after(before: dict[str, int], add: dict[str, int]) -> dict[str, int]:
    out = dict(before)
    for d, n in add.items():
        out[d] = out.get(d, 0) + n
    return dict(sorted(out.items()))


def check_rows(rows: list[tuple[Any, ...]]) -> None:
    """팀 DB 에서 NOT NULL 인 is_new·is_live 가 빈 방송이 있으면 멈춘다."""
    bad = [r[0] for r in rows if r[9] is None or r[10] is None]
    if bad:
        raise SyncError(f"is_new/is_live 가 빈 방송 {len(bad)}건 (예: {bad[:3]})")


def insert_params(r: tuple[Any, ...], json_wrap: Any) -> tuple[Any, ...]:
    """로컬 한 줄 → INSERT 값. JSON 칸은 읽은 값으로 다시 감싸고, 날짜는 시간대 없는 datetime 그대로."""

    def as_json(v: Any) -> Any:
        return json_wrap(json.loads(v) if isinstance(v, str) else v)

    def as_dt(v: Any) -> datetime:
        return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))

    return (r[0], r[1], r[2], r[3], r[4], as_json(r[5]), as_dt(r[6]), as_dt(r[7]), as_json(r[8]),
            json_wrap({}), bool(r[9]), bool(r[10]))  # fmt: skip


def table_hash(rows: list[tuple[Any, ...]]) -> tuple[int, str]:
    """(행 수, md5). 첫 칸(id)을 UTF-8 바이트 순으로 정렬, 줄은 칸을 | 로, 줄 사이는 \\n."""
    text = "\n".join(
        "|".join("" if v is None else str(v) for v in r)
        for r in sorted(rows, key=lambda r: str(r[0]).encode())
    )
    return len(rows), hashlib.md5(text.encode("utf-8")).hexdigest()


# ── 접속 ──


def check_target(url: str, profile: str, local_path: str) -> None:
    if profile == "test":
        raise SyncError("test 프로필에서는 팀 DB 에 접속하지 않음 (CI 는 메모리 SQLite 만)")
    if not url:
        raise SyncError("backend/.env 에 TEAM_DB_URL 이 없음")
    if url.split("://", 1)[0] not in ("postgres", "postgresql", "postgresql+psycopg"):
        raise SyncError("TEAM_DB_URL 이 PostgreSQL 주소가 아님")
    if "://" in local_path:
        raise SyncError("MYMODE_DB_PATH 가 주소임 — 로컬 진열대는 SQLite 파일이어야 함")


def connect(url: str, read_only: bool) -> Any:
    try:
        import psycopg
    except ImportError:
        raise SyncError(
            'psycopg 가 없음: uv run --with "psycopg[binary]" python -m app.data.team_sync ...'
        ) from None
    dsn = "postgresql://" + url.split("://", 1)[1]
    try:
        # Supabase Session pooler 는 prepared statement 를 쓰지 않는 편이 안전
        conn = psycopg.connect(dsn, connect_timeout=20, prepare_threshold=None)
    except psycopg.Error as e:  # 오류 글에 주소가 섞일 수 있어 종류만
        raise SyncError(f"팀 DB 접속 실패: {type(e).__name__}") from None
    if read_only:
        conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        conn.commit()
    return conn


def team_counts(conn: Any) -> dict[str, int]:
    rows = conn.execute("select start::date, count(*) from public.programs group by 1 order by 1").fetchall()
    return {str(d): n for d, n in rows}


def local_rows(local: sqlite3.Connection, first: date, last: date) -> list[tuple[Any, ...]]:
    cols = ", ".join(f"[{c}]" for c in PROGRAM_COLUMNS)
    q = f"select {cols} from programs where date(start) between ? and ? order by id"
    return local.execute(q, (first.isoformat(), last.isoformat())).fetchall()


def open_local(path: str) -> sqlite3.Connection:
    if not Path(path).exists():
        raise SyncError(f"로컬 진열대 파일이 없음: {path}")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


# ── 명령 ──


def sync(first: date, last: date, dry_run: bool) -> None:
    check_target(settings.team_db_url, settings.profile, settings.mymode_db_path)
    rows = local_rows(open_local(settings.mymode_db_path), first, last)
    print(f"로컬 {first} ~ {last} 방송: {dict(Counter(day_of(r[6]) for r in rows))} 합계 {len(rows)}")
    if not rows:
        raise SyncError("로컬 진열대에 그 날짜 방송이 없음")
    check_rows(rows)
    conn = connect(settings.team_db_url, read_only=dry_run)
    import psycopg  # connect 가 성공했으면 있음

    try:
        before = team_counts(conn)
        print(f"넣기 전 날짜별: {before}")
        team_channels = {r[0] for r in conn.execute("select id from public.channels").fetchall()}
        ids = [r[0] for r in rows]
        existing = {
            r[0] for r in conn.execute("select id from public.programs where id = any(%s)", (ids,)).fetchall()
        }
        plan = make_plan(rows, team_channels, existing)
        if plan.new_channels:
            print(
                f"팀 DB 에 없는 채널 {len(plan.new_channels)}개 → 그 방송 {len(plan.skipped)}편은 넣지 않음: {plan.new_channels}"
            )
        print(f"넣을 대상 {len(plan.rows)}편, 이미 같은 id 있음 {plan.already}편, 늘어날 행 {plan.expected}")
        if dry_run:
            print("(--dry-run: 넣지 않음)")
            conn.rollback()
            return
        from psycopg.types.json import Json

        with conn.cursor() as cur:
            cur.executemany(INSERT_SQL, [insert_params(r, Json) for r in plan.rows])
        after = team_counts(conn)
        print(f"넣은 뒤 날짜별: {after}")
        want = expected_after(before, plan.expected)
        if after != want:
            raise SyncError(f"넣은 뒤 행 수가 기대와 다름 (기대 {want})")
        conn.commit()
        print(f"커밋 완료. 추가: {plan.expected}")
    except SyncError:
        conn.rollback()
        raise
    except psycopg.Error as e:
        conn.rollback()
        raise SyncError(f"오류 → 롤백: {type(e).__name__}: {str(e)[:200]}") from None
    finally:
        conn.close()


def compare() -> bool:
    """해시·날짜별 행 수를 로컬과 팀 DB 에서 각각 계산해 비교 (읽기 전용). 모두 같으면 True."""
    check_target(settings.team_db_url, settings.profile, settings.mymode_db_path)
    local = open_local(settings.mymode_db_path)
    conn = connect(settings.team_db_url, read_only=True)
    same = True
    try:
        print("표 | 로컬 행 | 로컬 md5 | 팀DB 행 | 팀DB md5 | 결과")
        for t, cols in HASH_COLUMNS.items():
            a = table_hash(local.execute(f"select {', '.join(cols)} from {t}").fetchall())
            b = table_hash(conn.execute(f"select {', '.join(cols)} from public.{t}").fetchall())
            same &= a == b
            print(f"{t} | {a[0]} | {a[1]} | {b[0]} | {b[1]} | {'일치' if a == b else '다름'}")
        ld = dict(local.execute("select date(start), count(*) from programs group by 1").fetchall())
        td = team_counts(conn)
        print("날짜 | 로컬 | 팀DB | 결과")
        for d in sorted(set(ld) | set(td)):
            same &= ld.get(d) == td.get(d)
            print(f"{d} | {ld.get(d, 0)} | {td.get(d, 0)} | {'같음' if ld.get(d) == td.get(d) else '다름'}")
        conn.rollback()
    finally:
        conn.close()
    return same


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="로컬 진열대 → 팀 DB 동기화 (programs 추가만)")
    ap.add_argument("--from", dest="first", type=date.fromisoformat)
    ap.add_argument("--to", dest="last", type=date.fromisoformat)
    ap.add_argument("--dry-run", action="store_true", help="읽기 전용으로 미리 보기 (넣지 않음)")
    ap.add_argument("--compare", action="store_true", help="해시·날짜별 행 수 비교만 (읽기 전용)")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
    try:
        if a.compare:
            return 0 if compare() else 1
        if not (a.first and a.last) or a.last < a.first:
            ap.error("--from 과 --to 를 바른 순서로 주세요")
        sync(a.first, a.last, a.dry_run)
        return 0
    except SyncError as e:
        print(f"멈춤: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
