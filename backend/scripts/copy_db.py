"""DB 한 곳의 내용을 다른 DB 로 그대로 옮긴다 (SQLite 파일 ↔ PostgreSQL, 어느 방향이든).

예) 내 PC 의 SQLite 파일을 팀 PostgreSQL 로 올리기 (backend 폴더에서):
    uv run python scripts/copy_db.py --from data/mymode.db --to "postgresql://아이디:비밀번호@주소:5432/DB이름"
    uv run python scripts/copy_db.py --from data/mymode.db --to "postgresql://…" --only channels,programs   # 편성표만
    uv run python scripts/copy_db.py --from "postgresql://…" --to data/backup.db                             # 내려받아 보관

- --to 를 안 주면 backend/.env 의 MYMODE_DB_PATH
- 받는 쪽 표에 이미 줄이 있으면 멈춘다. 지우고 덮어쓰려면 --replace (고른 표만 지움)
- 한 번에 전부 성공하거나 전부 취소된다 (중간에 실패하면 받는 쪽은 그대로)
- 보내는 쪽이 옛 구조(새 칸·새 표 없음)여도 된다: 없는 표는 건너뛰고 없는 칸은 기본값. 받는 쪽은 늘 최신 구조
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, func, insert, inspect, select, text

from app.models.db import Base, close_engine, describe, is_url, make_engine
from app.settings import settings

BATCH = 2000


def copy(
    src_target: str, dst_target: str, only: list[str] | None = None, replace: bool = False
) -> dict[str, int]:
    """표별로 옮긴 줄 수를 돌려준다."""
    tables = [t for t in Base.metadata.sorted_tables if not only or t.name in only]  # 참조되는 표 먼저
    unknown = set(only or []) - {t.name for t in tables}
    if unknown:
        raise SystemExit(f"없는 표예요: {', '.join(sorted(unknown))}")
    if not is_url(src_target) and not Path(src_target).exists():
        raise SystemExit(f"보내는 쪽 DB 파일이 없어요: {src_target}")
    src, dst = make_engine(src_target), make_engine(dst_target)
    counts: dict[str, int] = {}
    try:
        Base.metadata.create_all(dst)
        # 보내는 쪽이 옛 구조일 수 있다 (팀원이 만든 파일): 있는 표·있는 칸만 읽는다
        src_cols = {
            n: {c["name"] for c in inspect(src).get_columns(n)} for n in inspect(src).get_table_names()
        }
        tables = [t for t in tables if t.name in src_cols]
        for t in tables:
            lost = [
                c.name
                for c in t.c
                if c.name not in src_cols[t.name]
                and not (c.nullable or c.default is not None or c.server_default is not None)
            ]
            if lost:
                raise SystemExit(f"보내는 쪽 {t.name} 표에 꼭 필요한 칸이 없어요: {', '.join(lost)}")
        with src.connect() as s, dst.begin() as d:
            if replace:
                for t in reversed(tables):
                    d.execute(delete(t))
            else:
                full = [t.name for t in tables if d.scalar(select(func.count()).select_from(t))]
                if full:
                    raise SystemExit(
                        f"받는 쪽 표에 이미 줄이 있어요: {', '.join(full)}. 지우고 덮어쓰려면 --replace 를 붙여 주세요."
                    )
            for t in tables:
                n = 0
                rows = s.execute(select(*[c for c in t.c if c.name in src_cols[t.name]])).mappings()
                while chunk := rows.fetchmany(BATCH):
                    d.execute(insert(t), [dict(r) for r in chunk])
                    n += len(chunk)
                counts[t.name] = n
                # PostgreSQL: id 를 직접 넣었으니 "다음 번호"를 맞춰 둔다 (안 하면 다음에 넣을 때 번호가 겹침)
                if dst.dialect.name == "postgresql" and "id" in t.c and t.c.id.autoincrement is True:
                    d.execute(
                        text(
                            f"select setval(pg_get_serial_sequence('{t.name}', 'id'), "
                            f"coalesce((select max(id) from {t.name}), 0) + 1, false)"
                        )
                    )
    finally:
        close_engine(src)
        close_engine(dst)
    return counts


def main() -> int:
    ap = argparse.ArgumentParser(description="DB 내용을 다른 DB 로 옮기기 (SQLite 파일 ↔ PostgreSQL)")
    ap.add_argument(
        "--from", dest="src", required=True, help="보내는 쪽: SQLite 파일 경로 또는 PostgreSQL 주소"
    )
    ap.add_argument(
        "--to", dest="dst", default=settings.mymode_db_path, help="받는 쪽 (기본: MYMODE_DB_PATH)"
    )
    ap.add_argument("--only", help="옮길 표만 쉼표로 (예: channels,programs). 안 주면 전부")
    ap.add_argument("--replace", action="store_true", help="받는 쪽의 해당 표를 지우고 넣음")
    a = ap.parse_args()
    counts = copy(a.src, a.dst, a.only.split(",") if a.only else None, a.replace)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
    print(f"{describe(a.src)} → {describe(a.dst)}")
    for name, n in counts.items():
        print(f"  {name}: {n}줄")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
