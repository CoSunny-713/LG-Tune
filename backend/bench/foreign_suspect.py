"""FOREIGN_SUSPECT 규칙이 걸러내는 시리즈 전체 목록 (a_dev 12일치, 읽기 전용).

uv run python -m bench.foreign_suspect
"""

import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine_v2.extra import load_extra
from app.engine_v2.planner import foreign_suspects
from app.models.db import Channel, Program

from . import db

# 국내 방송사 계열 채널 (오탐 단서: 이런 채널에서도 방송하면 한국 드라마일 가능성)
DOMESTIC = (
    "KBS",
    "MBC",
    "SBS",
    "tvN",
    "JTBC",
    "ENA",
    "채널A",
    "MBN",
    "TV조선",
    "OCN",
    "Dramax",
    "OBS",
    "EBS",
)


def main() -> int:
    engine = db.team_engine()
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(12)]
    info: dict[str, dict] = defaultdict(
        lambda: {"titles": set(), "ch": Counter(), "max": 0, "genres": Counter(), "days": 0}
    )
    with Session(engine) as s:
        names = {c.id: c.name for c in s.scalars(select(Channel))}
        for d in days:
            start = datetime.combine(d, time.min)
            progs = list(
                s.scalars(
                    select(Program).where(Program.start >= start, Program.start < start + timedelta(days=1))
                )
            )
            extra = load_extra(s, start)
            sus = foreign_suspects(progs, extra)
            per = Counter((p.series_key, p.channel_id) for p in progs)
            for p in progs:
                if p.series_key in sus:
                    i = info[p.series_key]
                    i["titles"].add(p.title)
                    i["ch"][names.get(p.channel_id, p.channel_id)] += 1
                    i["genres"][p.genre] += 1
                    i["max"] = max(i["max"], per[(p.series_key, p.channel_id)])
            for k in sus:
                info[k]["days"] += 1
    engine.dispose()
    rows = sorted(info.items(), key=lambda kv: (-kv[1]["max"], kv[0]))
    print(f"걸러내는 시리즈 {len(rows)}개 (12일 중 한 번이라도 걸린 것)")
    print("| 제목 | 채널(많은 순 3) | 하루 최대 편성(한 채널) | 장르 | 걸린 날 | 국내 방송사 채널 방송 |")
    print("| --- | --- | --- | --- | --- | --- |")
    for k, i in rows:
        chans = [c for c, _ in i["ch"].most_common(3)]
        dom = [c for c in i["ch"] if any(c.startswith(x) or x in c for x in DOMESTIC)]
        print(
            f"| {min(i['titles'])} | {', '.join(chans)} | {i['max']} | {i['genres'].most_common(1)[0][0]} | "
            f"{i['days']} | {'있음: ' + ', '.join(dom[:2]) if dom else ''} |"
        )
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
