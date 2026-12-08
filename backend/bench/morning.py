"""s1 12/4 아침(12시 전) 하루표를 v1/v2 나란히 (demo 결과 파일에서). uv run python -m bench.morning [파일 이름]"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent / "results"


def main(name: str = "demo", senior: str = "s1", day: str = "2026-12-04", until: str = "12:00") -> None:
    d = json.loads((HERE / f"{name}.json").read_text(encoding="utf-8"))["seniors"][senior]["days"][day]
    cols = {k: [i for i in v if i["start"][11:16] < until] for k, v in d.items() if isinstance(v, list)}
    for k, items in cols.items():
        print(f"[{k}] {senior} {day} {until} 전 {len(items)}칸")
        for i in items:
            print(
                f"  {i['start'][11:16]}-{i['end'][11:16]} {i['channel']:<10} {i['title'][:28]:<28} {i['kind']}"
            )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(*(sys.argv[1:2] or ["demo"]))
