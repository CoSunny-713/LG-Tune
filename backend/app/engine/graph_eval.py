"""그래프 개인화(D77) 채택 판정용 비교: 같은 사람·같은 편성으로 '기존 / 그래프만 / 섞은 것'을 숨기고 맞히기로 잼.

- offline_eval.run 을 설정만 바꿔 여러 번 부름 (평가 프로세스 안에서만 config.GRAPH_* 를 바꾸고 되돌림 — 엔진 기본값은 그대로)
- 실행: cd backend && uv run python -m app.engine.graph_eval [--n 200] [--epg real] [--loyalty 높음|낮음|둘다]
  [--blends 0.3,0.5,1.0]
"""

import sys

from .offline_eval import pct, run
from .sim import LOYALTY, TYPES


def configs(blends: list[float]) -> list[tuple[str, dict]]:
    out = [("기존 (그래프 끔)", {"GRAPH_MODE": "off"})]
    for b in blends:
        name = "그래프만" if b >= 1.0 else f"섞음 λ={b:g}"
        out.append((name, {"GRAPH_MODE": "ppr", "GRAPH_BLEND": b}))
    return out


def compare(n: int, seed: int, epg: str, loyalty: str, blends: list[float], workers: int | None = None):
    rows = {}
    for name, cfg in configs(blends):
        rows[name] = run(n, seed, history_days=(21,), workers=workers, loyalty=loyalty, epg=epg, graph=cfg)
    return rows


def table(rows: dict) -> list[str]:
    names = list(rows)
    head = "| 유형 | " + " | ".join(f"{x} 적중 / 정밀 / 칸" for x in names) + " | ①평소 채널(같은 칸) 적중 |"
    lines = [head, "|" + "---|" * (len(names) + 2)]
    for kind in [*TYPES, "전체"]:
        cells = []
        for x in names:
            e = rows[x][kind]["engine"]
            cells.append(f"{pct(e['hit_rate'])} / {pct(e['precision'])} / {e['planned_per_day']:.1f}")
        trunc = rows[names[0]][kind]["usual_trunc"]
        lines.append(f"| {kind} | " + " | ".join(cells) + f" | {pct(trunc['hit_rate'])} |")
    return lines


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]

    def value(name: str, default: str) -> str:
        return args[args.index(name) + 1] if name in args else default

    n, seed, epg = int(value("--n", "200")), int(value("--seed", "0")), value("--epg", "real")
    loyalty = value("--loyalty", "둘다")
    blends = [float(x) for x in value("--blends", "0.3,0.5,1.0").split(",")]
    workers = int(value("--workers", "0")) or None
    for lo in list(LOYALTY) if loyalty == "둘다" else [loyalty]:
        print(f"\n## 채널 충성도 {lo} · {n}명 · 편성 {epg} · 기록 21일 → 22~28일\n")
        print("\n".join(table(compare(n, seed, epg, lo, blends, workers))))


if __name__ == "__main__":
    main()
