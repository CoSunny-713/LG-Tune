"""변칙 발화 시험: 의도 정확도 · 되묻기 비율 · 오작동(틀리게 실행) 수.

    uv run python -m app.zone.voice_eval            # 규칙만 (무료·네트워크 없음)
    uv run python -m app.zone.voice_eval --fails    # 틀린 문장도 보여 줌
    uv run python -m app.zone.voice_eval --llm      # 규칙이 모르는 말은 LLM 에게 (.env 의 LLM_PROVIDER·키 필요, 유료)

dev = 규칙을 맞출 때 본 문장, held = 규칙을 쓰기 전에 적어 두고 맞출 때 안 본 문장(이 숫자가 진짜에 가깝다).
"""

import argparse
import asyncio
import json
from pathlib import Path

from . import voice
from .themes import THEMES

CASES = Path(__file__).parent / "voice_cases.json"
LLM_CACHE = Path(__file__).parent / "voice_llm_cache.json"  # Claude Haiku 답을 미리 받아 둔 것 (12/9)
ZONES = [voice.ZoneName(f"theme:{t.key}", t.name, (t.key,)) for t in THEMES]


class CachedLLM:
    """미리 받아 둔 LLM 답으로 다시 재기 (없는 문장은 오류 → 규칙 결과로 떨어짐)."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers

    async def reply(self, system: str, messages: list) -> str:
        return self.answers[messages[-1].text]


def label(a: voice.Action) -> str:
    if a.intent == "zone_on":
        return f"zone_on:{a.zone.parts[0] if a.zone else '?'}"
    return f"caption:{a.value}" if a.intent == "caption" else a.intent


def judge(text: str, want: str, llm=None) -> tuple[str, str]:
    """(판정, 엔진 답). 판정 = ok 맞게 실행 · ask_ok 맞게 되물음 · ask_wrong 틀리게 되물음 · miss 못 알아들음 · bad 틀리게 실행"""
    p = asyncio.run(voice.understand(text, ZONES, llm=llm))
    got = "+".join(label(a) for a in p.actions) or "none"
    for old, new in voice.FALLBACK.items():  # 트로트 ZONE 이 따로 없으면 합쳐진 ZONE 이 정답
        if not any(z.parts == (old,) for z in ZONES):
            want = want.replace(f"zone_on:{old}", f"zone_on:{new}")
    if p.status in ("guide", "retry"):
        return ("ok" if want == "none" else "miss"), f"{p.status}"
    if p.status == "confirm":  # 기대값 끝의 ? = 되묻는 게 정답 (돌려 말한 것)
        return ("ask_ok" if got == want.rstrip("?") else "ask_wrong"), f"confirm {got}"
    return ("ok" if got == want.rstrip("?") else "bad"), f"do {got}"


def run(llm=None, show_fails: bool = False, cases: Path = CASES) -> dict:
    data = json.loads(cases.read_text(encoding="utf-8"))
    if isinstance(data, list):  # [{text, want, kind}] 모양도 받음
        groups: dict = {}
        for row in data:
            groups.setdefault(row["kind"], []).append([row["text"], row["want"]])
        data = {cases.stem: groups}
    out = {}
    for split, groups in data.items():
        print(f"\n[{split}]  종류 | 문장 | 맞음 | 되물음(맞게) | 못 알아들음 | 틀리게 되물음 | 오작동")
        total = dict.fromkeys(("n", "ok", "ask_ok", "miss", "ask_wrong", "bad"), 0)
        for kind, rows in groups.items():
            c = dict.fromkeys(total, 0)
            for text, want in rows:
                v, got = judge(text, want, llm)
                c["n"] += 1
                c[v] += 1
                if show_fails and v not in ("ok", "ask_ok"):
                    print(f"    ✗ {v:9} “{text}” 기대 {want} / 답 {got}")
            for k in total:
                total[k] += c[k]
            print(
                f"  {kind} | {c['n']} | {c['ok']} | {c['ask_ok']} | {c['miss']} | {c['ask_wrong']} | {c['bad']}"
            )
        n = total["n"]
        good = total["ok"] + total["ask_ok"]
        print(
            f"  합계 {n}: 정확도 {good / n:.1%} (바로 맞음 {total['ok'] / n:.1%}) · "
            f"되묻기 {(total['ask_ok'] + total['ask_wrong']) / n:.1%} · 못 알아들음 {total['miss']} · 오작동 {total['bad']}"
        )
        out[split] = total
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true")
    ap.add_argument("--fails", action="store_true")
    ap.add_argument("--cases", type=Path, default=CASES)
    ap.add_argument("--llm-cache", type=Path, help="문장→LLM 답 을 미리 받아 둔 json (키 없이 다시 잴 때)")
    args = ap.parse_args()
    llm = None
    if args.llm:
        from ..llm import make_llm
        from ..settings import settings

        llm = make_llm(settings)
    if args.llm_cache:
        llm = CachedLLM(json.loads(args.llm_cache.read_text(encoding="utf-8")))
    run(llm, args.fails, args.cases)
