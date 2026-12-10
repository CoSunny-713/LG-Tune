"""변칙 발화 시험: 의도 정확도 · 되묻기 비율 · 오작동(틀리게 실행) 수.

    uv run python -m app.zone.voice_eval            # 규칙만 (무료·네트워크 없음)
    uv run python -m app.zone.voice_eval --fails    # 틀린 문장도 보여 줌
    uv run python -m app.zone.voice_eval --llm      # 진짜 LLM 포함 (.env 의 LLM_PROVIDER·키 필요, 유료). 끝에 호출 성공·오류 수가 나옴
    uv run python -m app.zone.voice_eval --llm --fails --save-llm voice_llm_real.json   # 진짜 LLM 답을 파일로 남김
    uv run python -m app.zone.voice_eval --only fresh2   # 한 묶음만

fresh2 = 12/9 에 규칙·지시문을 안 본 채 따로 쓴 200문장 (맞추는 데 쓰지 않음).
stt = 12/9, 브라우저 받아쓰기가 잘못 들었을 법한 글자(비슷한 소리의 다른 낱말)로 따로 쓴 묶음 (맞추는 데 쓰지 않음).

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
LLM_REAL = (
    Path(__file__).parent / "voice_llm_real.json"
)  # 진짜 Claude API(claude-haiku-5-5) 답, 12/9 사용자 PC (지금 지시문 기준 2차)
ZONES = [voice.ZoneName(f"theme:{t.key}", t.name, (t.key,)) for t in THEMES]


class CachedLLM:
    """미리 받아 둔 LLM 답으로 다시 재기 (없는 문장은 오류 → 규칙 결과로 떨어짐)."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers

    async def reply(self, system: str, messages: list) -> str:
        return self.answers[messages[-1].text]


class Watch:
    """진짜 LLM 호출을 세고 답을 적어 둔다. voice.understand 는 실패를 조용히 넘기므로, 잴 때는 여기서 드러낸다.

    제한 시간(서비스와 같은 3초)은 여기서 재고, 요청 한도(429·과부하)에 걸리면 기다렸다 다시 한다(측정에서만).
    """

    def __init__(self, llm, timeout_s: float = 3.0) -> None:
        self.llm, self.timeout_s = llm, timeout_s
        self.ok = self.late = self.odd = self.waits = 0
        self.errors: list[str] = []
        self.answers: dict[str, str] = {}  # 문장 → 답 (실패면 "!종류")

    async def reply(self, system: str, messages: list) -> str:
        text = messages[-1].text
        for attempt in range(6):
            try:
                answer = await asyncio.wait_for(self.llm.reply(system, messages), self.timeout_s)
                break
            except TimeoutError:
                self.late += 1
                self.answers[text] = "!늦음"
                raise
            except Exception as e:
                name = type(e).__name__
                if attempt < 5 and ("RateLimit" in name or "Overloaded" in name or "529" in str(e)):
                    self.waits += 1
                    await asyncio.sleep(10 * (attempt + 1))
                    continue
                self.errors.append(f"{name}: {str(e)[:300]}")
                self.answers[text] = f"!오류 {name}"
                raise
        self.answers[text] = answer
        if voice.from_llm(answer, ZONES) is None:  # 이름표가 아닌 답 (가짜 LLM 이거나 지시를 안 따름)
            self.odd += 1
        else:
            self.ok += 1
        return answer

    def report(self) -> None:
        bad = len(self.errors) + self.late + self.odd
        print(
            f"\nLLM 호출 {self.ok + bad}: 성공 {self.ok} · 오류 {len(self.errors)} · "
            f"늦음({self.timeout_s:g}초 넘김) {self.late} · 못 쓰는 답 {self.odd} · 한도로 기다림 {self.waits}번"
        )
        if bad:
            print("  ⚠ 오류·늦음·못 쓰는 답인 문장은 Claude 판단 없이 답한 것(규칙이 본 뜻을 되묻기만 함).")
        for e in list(dict.fromkeys(self.errors))[:3]:
            print(f"  오류 예: {e}")


_LOOP: asyncio.AbstractEventLoop | None = None


def _run(coro):
    """한 이벤트 루프를 계속 쓴다 (문장마다 새 루프를 만들면 LLM 연결이 닫힌 루프에 묶여 오류가 난다)."""
    global _LOOP
    if _LOOP is None:
        _LOOP = asyncio.new_event_loop()
    return _LOOP.run_until_complete(coro)


def label(a: voice.Action) -> str:
    if a.intent == "zone_on":
        return f"zone_on:{a.zone.parts[0] if a.zone else '?'}"
    if a.intent == "channel" and a.number is not None:
        return f"channel:{a.number}"
    return f"{a.intent}:{a.value}" if a.value else a.intent


def judge(text: str, want: str, llm=None) -> tuple[str, str]:
    """(판정, 엔진 답). 판정 = ok 맞게 실행 · ask_ok 맞게 되물음 · ask_wrong 틀리게 되물음 · miss 못 알아들음 · bad 틀리게 실행"""
    # Watch 는 제한 시간을 스스로 잰다 (한도에 걸려 기다리는 동안 끊기지 않게 바깥 제한은 길게)
    p = _run(voice.understand(text, ZONES, llm=llm, timeout_s=600 if isinstance(llm, Watch) else 3.0))
    got = "+".join(label(a) for a in p.actions) or "none"
    for old, new in voice.FALLBACK.items():  # 트로트 ZONE 이 따로 없으면 합쳐진 ZONE 이 정답
        if not any(z.parts == (old,) for z in ZONES):
            want = want.replace(f"zone_on:{old}", f"zone_on:{new}")
    if p.status in ("guide", "retry"):
        return ("ok" if want == "none" else "miss"), f"{p.status}"
    if p.status == "confirm":  # 기대값 끝의 ? = 되묻는 게 정답 (돌려 말한 것)
        return ("ask_ok" if got == want.rstrip("?") else "ask_wrong"), f"confirm {got}"
    same = sorted(got.split("+")) == sorted(
        want.rstrip("?").split("+")
    )  # 두 명령은 순서가 달라도 한 일은 같음
    return ("ok" if same else "bad"), f"do {got}"


def run(llm=None, show_fails: bool = False, cases: Path = CASES, only: str | None = None) -> dict:
    data = json.loads(cases.read_text(encoding="utf-8"))
    if isinstance(data, list):  # [{text, want, kind}] 모양도 받음
        groups: dict = {}
        for row in data:
            groups.setdefault(row["kind"], []).append([row["text"], row["want"]])
        data = {cases.stem: groups}
    out = {}
    for split, groups in data.items():
        if only and split != only:
            continue
        print(f"\n[{split}]  종류 | 문장 | 맞음 | 되물음(맞게) | 못 알아들음 | 틀리게 되물음 | 오작동")
        total = dict.fromkeys(("n", "ok", "ask_ok", "miss", "ask_wrong", "bad"), 0)
        for kind, rows in groups.items():
            c = dict.fromkeys(total, 0)
            for text, want in rows:
                v, got = judge(text, want, llm)
                c["n"] += 1
                c[v] += 1
                if show_fails and v not in ("ok", "ask_ok"):
                    said = getattr(llm, "answers", {}).get(text)
                    why = f" / LLM {said}" if said is not None else ""
                    print(f"    ✗ {v:9} “{text}” 기대 {want} / 답 {got}{why}")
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
    ap.add_argument("--only", help="이 묶음만 (dev·held·blind·fresh·fresh2·stt)")
    ap.add_argument("--save-llm", type=Path, help="진짜 LLM 이 한 답을 이 json 에 적어 둠 (문장→답)")
    ap.add_argument("--llm-cache", type=Path, help="문장→LLM 답 을 미리 받아 둔 json (키 없이 다시 잴 때)")
    args = ap.parse_args()
    llm = None
    if args.llm:
        from ..llm import make_llm
        from ..settings import settings

        llm = Watch(make_llm(settings))
        print(
            f"LLM_PROVIDER={settings.llm_provider} · 모델 {settings.claude_realtime_model} · "
            f"키 {'있음' if settings.anthropic_api_key else '없음'} · 어댑터 {type(llm.llm).__name__}"
        )
    if args.llm_cache:
        llm = CachedLLM(json.loads(args.llm_cache.read_text(encoding="utf-8")))
    run(llm, args.fails, args.cases, args.only)
    if isinstance(llm, Watch):
        llm.report()
        if args.save_llm:
            args.save_llm.write_text(json.dumps(llm.answers, ensure_ascii=False, indent=0), encoding="utf-8")
            print(f"LLM 답 {len(llm.answers)}개를 {args.save_llm} 에 적었어요.")
