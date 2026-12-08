"""저장된 결과들의 분할별 요약 (시나리오 10개 평균). CHANGELOG 한 줄 쓸 때 씀.

uv run python -m bench.brief baseline v2_s1 v2_s2
"""

import json
import sys
from statistics import mean

from .run import METRIC_KEYS, RESULTS

SHORT = {
    "좋아할방송분": "좋아할분",
    "고유좋아할분": "고유좋아할분",
    "낭비분": "낭비분",
    "하루표분": "하루표분",
    "적중률": "적중",
    "장르일치율": "장르일치",
    "챙김률": "챙김",
    "챙김률시리즈": "챙김(시리즈)",
    "챙김률60": "챙김(±60분)",
    "낯선방송비율": "낯선방송",
    "최애누락": "최애누락",
    "발견챙김": "발견챙김",
    "발견챙김방송": "발견(방송)",
    "발견수": "발견수",
    "최애편성수": "최애편성",
    "선호인물예측": "인물",
    "부적합비율": "부적합",
    "빈시간분": "빈시간",
    "취침후분": "취침후",
    "장르쏠림": "쏠림",
    "같은시리즈중복": "중복",
    "근거없는이유": "근거없음",
    "이유종류수": "이유종류",
}


def brief(name: str) -> dict[str, dict[str, float | None]]:
    res = json.loads((RESULTS / f"{name}.json").read_text(encoding="utf-8"))
    out = {}
    for split, rows in res["summary"].items():
        out[split] = {}
        for k in METRIC_KEYS:
            vals = [r[k] for r in rows if r.get(k) is not None]
            out[split][k] = round(mean(vals), 3) if vals else None  # 옛 결과에 없는 지표는 None
    return out


def main(names: list[str]) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for split in ("조정용", "검증용"):
        print(f"[{split}] " + " | ".join(["결과", *(SHORT[k] for k in METRIC_KEYS)]))
        for n in names:
            b = brief(n)[split]
            print(f"{n} | " + " | ".join("—" if b[k] is None else str(b[k]) for k in METRIC_KEYS))


if __name__ == "__main__":
    main(sys.argv[1:])
