"""정보 단계(정보 없음 / 설정만 / 1일 / 2일 / 3일)별 지표 표 — 10개 평균이 아니라 단계마다 분리해서.

    uv run python -m bench.scenarios baseline v2_final [있음|지움] [--write]

저장된 두 결과(results/*.json)에서 분할(조정용·검증용)마다, 정보 단계마다, 두 엔진을 나란히 보여 준다.
출연진 있음/지움은 하나만 (기본 있음). --write 면 bench/SCENARIO_TABLE.md 에도 쓴다.
"""

import json
import sys

from .run import RESULTS, STAGES

COLS = [
    ("적중률", "적중"),
    ("좋아할방송분", "좋아할분"),
    ("고유좋아할분", "고유분"),
    ("챙김률시리즈", "챙김(시리즈)"),
    ("챙김률60", "챙김(±60분)"),
    ("낯선방송비율", "낯선"),
    ("최애누락", "최애누락"),
    ("빈시간분", "빈시간"),
    ("선호인물예측", "인물예측"),
]


def stage_rows(name: str, cast: str) -> dict[str, dict[str, dict[str, float | None]]]:
    res = json.loads((RESULTS / f"{name}.json").read_text(encoding="utf-8"))
    out: dict[str, dict[str, dict[str, float | None]]] = {}
    for split, rows in res["summary"].items():
        out[split] = {
            r["stage"]: {k: r.get(k) for k, _ in COLS}
            for r in rows
            if r["cast"] == cast and r["stage"] in STAGES
        }
    return out


def fmt(v: float | None) -> str:
    return "—" if v is None else (f"{v:.3f}".rstrip("0").rstrip(".") if abs(v) < 10 else f"{v:.0f}")


def table(a: str, b: str, cast: str = "있음") -> str:
    ra, rb = stage_rows(a, cast), stage_rows(b, cast)
    lines = [f"출연진 {cast} · 각 칸은 `{a} → {b}`"]
    for split in ra:
        lines.append(f"\n**{split}**\n")
        lines.append("| 정보 단계 | " + " | ".join(label for _, label in COLS) + " |")
        lines.append("|" + " --- |" * (len(COLS) + 1))
        for stage in STAGES:
            if stage not in ra[split] or stage not in rb.get(split, {}):
                continue
            cells = [f"{fmt(ra[split][stage][k])} → {fmt(rb[split][stage][k])}" for k, _ in COLS]
            lines.append(f"| {stage} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(argv: list[str]) -> None:
    args = [x for x in argv if not x.startswith("--")]
    a, b = args[0], args[1]
    cast = args[2] if len(args) > 2 else "있음"
    text = table(a, b, cast)
    print(text)
    if "--write" in argv:
        from pathlib import Path

        out = Path(__file__).parent / "SCENARIO_TABLE.md"
        out.write_text("# 정보 단계별 지표 (baseline vs 현재 v2)\n\n" + text + "\n", encoding="utf-8")
        print(f"\n저장: {out}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
