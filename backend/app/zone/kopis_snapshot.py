"""실제 KOPIS 에서 시니어 인기 가수 공연 일정을 받아 concerts_snapshot.json 에 저장 (시연용 진짜 일정).

키(ZONE_KOPIS_API_KEY)가 있는 PC 에서 한 번 돌리면, 키가 없는 서버도 이 파일로 '실제 공연 일정'을 보여 준다.
    cd backend && uv run python -m app.zone.kopis_snapshot            # 오늘부터 62일
    cd backend && uv run python -m app.zone.kopis_snapshot --days 93  # 더 길게 (31일씩 나눠 물음)
ZONE_CONCERTS 는 fake 여도 된다 (이 명령은 키만 씀). 키 값은 화면·파일에 남기지 않는다.
"""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date, timedelta

from ..data.sources import SourceError
from .adapters import SENIOR_SINGERS, SNAPSHOT_PATH, KopisConcerts
from .features import concert_today


def fetch(start: date, days: int, singers=SENIOR_SINGERS, src: KopisConcerts | None = None) -> dict:
    src = src or KopisConcerts()
    if not src.key:
        raise SystemExit("backend/.env 에 ZONE_KOPIS_API_KEY 가 없어요.")
    found: dict[str, list[dict]] = {}
    errors = 0
    for name in singers:
        shows: dict[str, dict] = {}
        for off in range(0, days, 31):
            try:
                got = src._search(name, start + timedelta(days=off), min(31, days - off), 0)
            except SourceError:
                errors += 1
                continue
            for c in got:
                shows.setdefault(c.id, asdict(c))
        if shows:
            found[name] = sorted(shows.values(), key=lambda c: c["start"])
        print(f"  {name:<6} {len(shows)}건", file=sys.stderr)
    if errors and not found:
        raise SystemExit("KOPIS 에서 하나도 못 받았어요 (키·인터넷 확인). 기존 파일은 그대로 둠.")
    return {
        "fetched": start.isoformat(),
        "source": "KOPIS 공연예술통합전산망 (예술경영지원센터)",
        "window_days": days,
        "artists": found,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=62)
    a = ap.parse_args()
    start = concert_today()
    snap = fetch(start, a.days)
    SNAPSHOT_PATH.write_text(json.dumps(snap, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"\n{start} 부터 {a.days}일, 공연 있는 가수 {len(snap['artists'])}명 → {SNAPSHOT_PATH.name}")
    print("| 가수 | 공연 | 가장 빠른 공연 |")
    print("| --- | --- | --- |")
    for name, cs in snap["artists"].items():
        c = cs[0]
        print(f"| {name} | {len(cs)}건 | {c['start']} {c['title']} ({c['venue']}) |")


if __name__ == "__main__":
    main()
