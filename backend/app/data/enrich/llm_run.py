"""유료 LLM 작업 실행: 견적 → 시험 → (승인) → 상한 걸고 실행 → 기록.

    uv run python -m app.data --estimate                      # 견적 (스위치 꺼져 있어도 됨, 무료 토큰 세기만)
    uv run python -m app.data --trial 30 --max-cost 5         # 작업마다 30개 시험, 합계 $5 넘으면 즉시 멈춤
    uv run python -m app.data --run --max-cost 20             # 상한 걸고 전체 실행 (견적이 상한보다 크면 거부)
    uv run python -m app.data --usage-report                  # 호출 기록 합계

- trial·run 은 backend/.env 의 ALLOW_PAID_LLM=true 와 DATA_LLM_PROVIDER=claude 일 때만 (값은 사람이 직접 바꿈)
- 이미 판단한 항목은 건너뛴다 → 상한에 닿아 멈춰도 같은 명령으로 이어서. 시연일(12/4) 방송부터 처리
- 결과는 llm_judgments 에 저장만 한다 (진열대 반영은 시험 정확도를 본 뒤 따로)
"""

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.settings import settings

from ..collect_db import LlmCall
from ..sources import SourceError
from . import llm_tasks as T
from . import search_tasks as S
from .budget import CallGate, CostCapReached, PaidLlmDisabled, month_spent, task_averages
from .judge import Judge, SearchBudgetExceeded
from .llm import ClaudeRejected, LLMAdapter
from .pricing import CHECKED_ON, price_lines, token_cost

SCHEMA_OVERHEAD_TOKENS = 150  # 호출마다 붙는 JSON 형식 안내 (시험 전 추정)
TOKENS_PER_CHAR = 1.0  # 토큰 세기를 못 할 때 보수적 추정 (1글자 = 1토큰)
SAMPLES_FOR_COUNT = 4  # 토큰 세기 호출 수 (작업마다 몇 개 샘플로 비율을 구해 전체에 곱함)
MAX_FAILS_IN_A_ROW = 3  # 연달아 요청이 실패하면 그 작업은 멈춤


@dataclass
class Ctx:
    collect: Session
    tmdb: Any = None  # TmdbClient (tmdb_pick 실행에만 필요)


@dataclass
class Item:
    payload: dict[str, Any]
    priority: tuple  # (시연일 방송 0/1, ...) 작은 것부터
    prompt: str = ""  # 견적용 질문 글 (검색 없는 건별 작업만)
    extra: Any = None  # 실행에 필요한 것 (SeriesInfo·SeriesMatch 등)


@dataclass
class Task:
    name: str  # llm_judgments.kind
    label: str
    uses: str  # judge(검색 없음) | search
    build: Callable[[Ctx, Judge], list[Item]]  # 아직 판단 안 한 것만, 우선순위 순
    out_per_item: int = 40  # 시험 전 출력 토큰 추정 (항목당)
    batch: tuple | None = None  # (prompt_fn, schema, validate_fn) — 묶음 작업
    run_one: Callable[[Ctx, Judge, Item], Any] | None = None  # 건별 작업


# ── 대상 만들기 (이미 판단한 건 제외) ──


def _build_pick(ctx: Ctx, judge: Judge) -> list[Item]:
    infos = T.series_infos(ctx.collect)
    air = S._airings(ctx.collect)
    out = []
    for info, m in T.ambiguous_targets(ctx.collect, infos):
        ids = sorted({c["id"] for c in m.candidates[:5]})
        if (
            judge.saved_answer("tmdb_pick", {"series_key": info.series.series_key, "candidates": ids})
            is not None
        ):
            continue
        light = [  # 견적용: TMDB 상세(tv) 호출 없이 검색 결과에 있는 것만 + 상세가 붙을 몫은 글자 수로 더함
            {
                "id": c["id"],
                "이름": c.get("name"),
                "원제": c.get("original_name"),
                "첫_방송": c.get("first_air_date"),
            }
            for c in m.candidates[:5]
        ]
        prompt = T.pick_prompt(info, light) + "가" * (150 * len(light))
        demo = 0 if air.get(info.series.id, {}).get("demo") else 1
        out.append(
            Item(
                {"series_key": info.series.series_key},
                (demo, -info.count, info.series.series_key),
                prompt,
                (info, m),
            )
        )
    return out


def _pick_run(ctx: Ctx, judge: Judge, item: Item) -> Any:
    info, m = item.extra
    return T.run_tmdb_pick(judge, ctx.tmdb, info, m)


def _batch_builder(kind: str, make_items: Callable[[Ctx], list[tuple[dict[str, Any], tuple]]]):
    """묶음 작업 대상. 묶음(BATCH 개)은 전체 목록을 우선순위 순으로 잘라 정하므로 실행 때마다 똑같다
    (이미 판단한 항목이 빠져도 묶음 구성이 안 바뀌어야 저장된 답을 다시 찾을 수 있다)."""

    def build(ctx: Ctx, judge: Judge) -> list[Item]:
        pairs = make_items(ctx)
        payloads = [p for p, _ in pairs]
        todo = {p["id"] for p in T.pending_batch_items(judge, kind, payloads)}
        out = []
        for i in range(0, len(pairs), T.BATCH):
            chunk = pairs[i : i + T.BATCH]
            if not any(p["id"] in todo for p, _ in chunk):
                continue
            prio = min(pr for _, pr in chunk)  # 묶음은 통째로 같은 우선순위
            group = [p for p, _ in chunk]
            out += [Item(p, prio, extra=group) for p, _ in chunk if p["id"] in todo]
        return out

    return build


def _genre_items(ctx: Ctx) -> list[tuple[dict[str, Any], tuple]]:
    air = S._airings(ctx.collect)
    out = []
    for sid, info in T.series_infos(ctx.collect).items():
        demo = 0 if air.get(sid, {}).get("demo") else 1
        payload = {"id": sid, "제목": info.series.title, "채널": info.channels[:3], "장르_규칙": info.genre}
        out.append((payload, (demo, -info.count, info.series.title)))
    return sorted(out, key=lambda x: x[1])


def _label_items(ctx: Ctx) -> list[tuple[dict[str, Any], tuple]]:
    return [(p, (1, p["id"])) for p in T.unknown_labels(ctx.collect, 10**6)]


def _name_items(ctx: Ctx) -> list[tuple[dict[str, Any], tuple]]:
    return [(p, (1, p["id"])) for p in T.romanized_people(ctx.collect, 10**6)]


def _search_builder(
    kind: str, targets: Callable[[Session], list[dict[str, Any]]], keyfn: Callable[[dict], dict]
):
    def build(ctx: Ctx, judge: Judge) -> list[Item]:
        out = []
        for t in sorted(targets(ctx.collect), key=lambda t: t["priority"]):
            if judge.saved_answer(kind, keyfn(t)) is None:
                out.append(Item(t, t["priority"]))
        return out

    return build


def _search_runner(kind: str, keyfn, prompt_fn, roles):
    def run(ctx: Ctx, judge: Judge, item: Item) -> Any:
        return S.run_search_task(judge, kind, keyfn(item.payload), prompt_fn(item.payload), roles)

    return run


def _skey(t: dict[str, Any]) -> dict[str, Any]:
    return {"series_key": t["series_key"]}


def _ekey(t: dict[str, Any]) -> dict[str, Any]:
    return {"series_key": t["series_key"], "day": t["day"]}


TASKS: list[Task] = [
    Task("episode_singers", "④ 트로트 회차별 출연 가수 (검색)", "search",
         _search_builder("episode_singers", S.episode_targets, _ekey),
         run_one=_search_runner("episode_singers", _ekey, S.episode_prompt, S.EPISODE_ROLES)),
    Task("check_cast", "① '확인 필요' 시리즈 지금 진행·고정 (검색)", "search",
         _search_builder("check_cast", S.check_targets, _skey),
         run_one=_search_runner("check_cast", _skey, S.check_prompt, S.CAST_ROLES)),
    Task("find_cast", "③ TMDB 에 없는 시리즈 출연진 (검색)", "search",
         _search_builder("find_cast", S.find_targets, _skey),
         run_one=_search_runner("find_cast", _skey, S.find_prompt, S.CAST_ROLES)),
    Task("tmdb_pick", "② TMDB '애매' 고르기", "judge", _build_pick, out_per_item=70, run_one=_pick_run),
    Task("genre_keywords", "⑤ 장르 검증·키워드", "judge",
         _batch_builder("genre_keywords", _genre_items), out_per_item=45,
         batch=(T.genre_prompt, T.GENRE_SCHEMA, T.validate_genre)),
    Task("label_role", "⑤ 뜻 모를 꼬리표", "judge",
         _batch_builder("label_role", _label_items), out_per_item=14,
         batch=(T.label_prompt, T.LABEL_SCHEMA, T.validate_label)),
    Task("korean_name", "⑤ 로마자 이름 → 한글", "judge",
         _batch_builder("korean_name", _name_items), out_per_item=22,
         batch=(T.name_prompt, T.NAME_SCHEMA, T.validate_name)),
]  # fmt: skip
TASK_BY_NAME = {t.name: t for t in TASKS}


def model_of(task: Task) -> str:
    return settings.claude_search_model if task.uses == "search" else settings.claude_judge_model


def execute(ctx: Ctx, judge: Judge, task: Task, items: list[Item]) -> tuple[Counter, list[str]]:
    """항목들을 실제로 처리. (결과 종류별 개수, 답한 것 예시) 를 돌려준다. 상한·스위치 예외는 그대로 올림."""
    kinds: Counter = Counter()
    samples: list[str] = []
    if task.batch:
        prompt_fn, schema, validate_fn = task.batch
        groups: dict[tuple, list[dict[str, Any]]] = {}
        for i in items:
            groups.setdefault(tuple(p["id"] for p in i.extra), i.extra)
        merged: dict[str, Any] = {}
        for group in groups.values():
            merged |= T.run_batches(judge, task.name, group, prompt_fn, schema, validate_fn)
        by_id = {str(i.payload["id"]): i.payload for i in items}
        for key, payload in by_id.items():
            val = merged.get(key)
            kinds[_classify_batch(val)] += 1
            if task.name == "genre_keywords" and isinstance(val, dict) and val.get("genre") != "모름":
                kinds[
                    "규칙 장르와 같음" if val["genre"] == payload["장르_규칙"] else "규칙 장르와 다름(확인)"
                ] += 1
            if val not in (None, "모름") and len(samples) < 6 and _is_answer(val):
                samples.append(
                    f"{payload.get('제목') or payload.get('꼬리표') or payload.get('로마자_이름')} → {val}"
                )
        return kinds, samples
    fails = 0
    assert task.run_one is not None
    for item in items:
        try:
            ans = task.run_one(ctx, judge, item)
        except ClaudeRejected:
            raise
        except SourceError:
            fails += 1
            kinds["요청 실패"] += 1
            if fails >= MAX_FAILS_IN_A_ROW:
                break
            continue
        fails = 0
        kinds[_classify_one(ans)] += 1
        if ans and ans.get("dropped_no_evidence"):
            kinds["근거 없어 버린 이름(개)"] += len(ans["dropped_no_evidence"])
            kinds["근거 없어 버린 이름이 있는 항목"] += 1
        if ans and ans.get("status") not in (None, "모름") and len(samples) < 6:
            samples.append(f"{item.payload.get('title') or item.payload.get('series_key')} → {_short(ans)}")
    return kinds, samples


def _classify_one(ans: dict[str, Any] | None) -> str:
    if ans is None:
        return "형식 틀림(저장 안 함)"
    return "모름" if ans.get("status") == "모름" else "답함"


def _classify_batch(val: Any) -> str:
    if val is None:
        return "빠짐(다음에 다시)"
    return "모름" if _is_unknown(val) else "답함"


def _is_unknown(val: Any) -> bool:
    if isinstance(val, dict):
        return val.get("genre") == "모름" or val.get("korean_name") == "모름"
    return val == "모름"


def _is_answer(val: Any) -> bool:
    return not _is_unknown(val)


def _short(ans: dict[str, Any]) -> str:
    if "people" in ans:
        return ", ".join(f"{p['name']}({p['role']})" for p in ans["people"][:5])
    return f"선택 {ans.get('choice_id')} (확신 {ans.get('confidence')})"


# ── 견적 ──


@dataclass
class Estimate:
    task: Task
    pending: int
    calls: int = 0
    input_tokens: float | None = None
    output_tokens: float | None = None
    searches: float | None = None
    cost: float | None = None
    basis: str = ""
    notes: list[str] = field(default_factory=list)


Counter_ = Callable[[str, str], int]


def estimate_task(task: Task, items: list[Item], avg: Any, count: Counter_ | None) -> Estimate:
    n = len(items)
    est = Estimate(task, n)
    if n == 0:
        est.cost, est.input_tokens, est.output_tokens, est.searches, est.basis = 0.0, 0, 0, 0, "할 일 없음"
        return est
    est.calls = -(-n // T.BATCH) if task.batch else n
    if task.uses == "search":
        est.calls = n * 2  # 검색 호출 + 정리 호출
    if avg is not None and avg.items > 0:  # 시험·실행 실측 평균
        est.input_tokens = avg.per("input_tokens") * n
        est.output_tokens = avg.per("output_tokens") * n
        est.searches = avg.per("searches") * n
        est.cost = avg.per("cost") * n
        est.basis = f"시험 실측 {avg.items}개 평균"
        return est
    if task.uses == "search":
        est.basis = "시험 필요"  # 검색은 결과 글 길이를 미리 셀 수 없다
        return est
    prompts = (
        [task.batch[0]([i.payload for i in items[k : k + T.BATCH]]) for k in range(0, n, T.BATCH)]
        if task.batch
        else [i.prompt for i in items]
    )
    chars = sum(len(p) for p in prompts)
    ratio, how = TOKENS_PER_CHAR, "글자 수 추정"
    if count is not None:
        step = max(1, len(prompts) // SAMPLES_FOR_COUNT)
        sample = prompts[::step][:SAMPLES_FOR_COUNT]
        tok = sum(count(model_of(task), p) for p in sample)
        ratio, how = tok / max(1, sum(len(p) for p in sample)), "토큰 세기(무료) 샘플 비율"
    est.input_tokens = chars * ratio + est.calls * SCHEMA_OVERHEAD_TOKENS
    est.output_tokens = n * task.out_per_item + est.calls * 30
    est.cost = token_cost(model_of(task), int(est.input_tokens), int(est.output_tokens))
    est.basis = f"입력 {how}, 출력은 항목당 {task.out_per_item}토큰 가정(시험 전)"
    return est


def estimate_all(
    ctx: Ctx, judge: Judge, count: Counter_ | None, only: list[Task] | None = None
) -> tuple[list[Estimate], dict[str, list[Item]]]:
    avgs = task_averages(ctx.collect)
    pending: dict[str, list[Item]] = {}
    out = []
    for t in only or TASKS:
        pending[t.name] = t.build(ctx, judge)
        out.append(estimate_task(t, pending[t.name], avgs.get(t.name), count))
    return out, pending


def _k(x: float | None) -> str:
    return "—" if x is None else f"{x:,.0f}"


def format_estimate(ests: list[Estimate], spent_month: float) -> str:
    budget = settings.llm_monthly_budget
    lines = ["작업 | 처리할 개수 | 호출 | 입력 토큰 | 출력 토큰 | 검색 | 예상 금액 | 월 예산 대비 | 근거"]
    total = 0.0
    unknown = False
    for e in ests:
        pct = "—" if e.cost is None or budget <= 0 else f"{100 * e.cost / budget:.1f}%"
        cost = "시험 필요" if e.cost is None else f"${e.cost:,.2f}"
        lines.append(
            f"{e.task.label} [{model_of(e.task)}] | {e.pending:,} | {e.calls:,} | {_k(e.input_tokens)} | "
            f"{_k(e.output_tokens)} | {_k(e.searches)} | {cost} | {pct} | {e.basis}"
        )
        if e.cost is None:
            unknown = True
        else:
            total += e.cost
    pct_all = (
        "월 예산 미설정(LLM_MONTHLY_BUDGET)"
        if budget <= 0
        else f"월 예산 ${budget:,.2f} 의 {100 * total / budget:.1f}%"
    )
    lines.append(
        f"합계(견적 낼 수 있는 것만): ${total:,.2f} — {pct_all}"
        + (" (시험 필요한 작업 제외)" if unknown else "")
    )
    lines.append(f"이번 달 이미 쓴 금액(기록): ${spent_month:,.2f}")
    lines += price_lines([model_of(e.task) for e in ests])
    lines.append(
        f"스위치 ALLOW_PAID_LLM: {'켜짐' if settings.allow_paid_llm else '꺼짐'} (사람이 backend/.env 에서 바꿈)"
    )
    return "\n".join(lines)


def make_counter() -> Counter_ | None:
    """무료 토큰 세기 함수. 키가 없거나 test 프로필이면 None (글자 수 추정)."""
    if settings.profile == "test" or not settings.anthropic_api_key:
        return None
    from .llm import ClaudeAdapter

    return ClaudeAdapter(None).count_tokens


# ── 시험·실행 ──


def sample_spread(items: list, n: int) -> list:
    """우선순위 순 목록에서 n 개를 고르게 뽑는다 (앞쪽만 보면 치우치므로)."""
    if len(items) <= n:
        return items
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def choose_for_trial(task: Task, items: list[Item], n: int) -> list[Item]:
    """시험 대상 n 개. 묶음 작업은 호출 수가 늘지 않게 묶음 단위로 고른다."""
    if not task.batch:
        return sample_spread(items, n)
    groups: dict[tuple, list[Item]] = {}
    for i in items:
        groups.setdefault(tuple(p["id"] for p in i.extra), []).append(i)
    picked = sample_spread(list(groups.values()), max(1, -(-n // T.BATCH)))
    return [i for g in picked for i in g]


@dataclass
class Report:
    task: Task
    processed: int = 0
    kinds: Counter = field(default_factory=Counter)
    samples: list[str] = field(default_factory=list)
    spent: float = 0.0
    stopped: str = ""


def run_tasks(
    ctx: Ctx,
    mode: str,
    cap: float,
    pending: dict[str, list[Item]],
    tasks: list[Task],
    make_adapter: Callable[[CallGate], LLMAdapter],
    limit: int | None = None,
    search_limit: int | None = None,
    demo_only: frozenset[str] = frozenset(),
) -> tuple[list[Report], CallGate]:
    """상한 안에서 처리. 시연일 방송(우선순위 첫 칸 0)을 먼저 모든 작업에서, 그다음 나머지."""
    gate = CallGate(ctx.collect, mode, cap)
    judge = Judge(make_adapter(gate), ctx.collect)
    reports = {t.name: Report(t) for t in tasks}

    def pick(t: Task) -> list[Item]:
        items = [i for i in pending[t.name] if i.priority[0] == 0] if t.name in demo_only else pending[t.name]
        n = search_limit if t.uses == "search" and search_limit else limit
        return choose_for_trial(t, items, n) if n else items

    chosen = {t.name: pick(t) for t in tasks}
    try:
        for first in (0, 1):
            for t in tasks:
                items = [i for i in chosen[t.name] if i.priority[0] == first]
                if not items:
                    continue
                gate.task = t.name
                before = gate.by_task.get(t.name, 0.0)
                rep = reports[t.name]
                try:
                    kinds, samples = execute(ctx, judge, t, items)
                except ClaudeRejected:
                    raise
                except SourceError:  # 묶음 작업에서 요청이 실패: 이 작업은 건너뛰고 다음 작업으로
                    kinds, samples = Counter({"요청 실패": 1}), []
                finally:
                    rep.spent += gate.by_task.get(t.name, 0.0) - before
                rep.kinds += kinds
                rep.samples += samples[: 6 - len(rep.samples)]
                rep.processed += len(items)
    except (CostCapReached, PaidLlmDisabled, SearchBudgetExceeded, ClaudeRejected) as e:
        for r in reports.values():
            r.stopped = str(e)
    return list(reports.values()), gate


def format_reports(reports: list[Report], gate: CallGate) -> str:
    lines = []
    for r in reports:
        if not r.processed and not r.kinds:
            continue
        counts = ", ".join(f"{k} {v}" for k, v in r.kinds.items()) or "처리 못 함"
        lines.append(f"{r.task.label}: {counts} — 쓴 금액 ${r.spent:.4f}")
        lines += [f"    예) {s}" for s in r.samples]
    stop = next((r.stopped for r in reports if r.stopped), "")
    lines.append(
        f"이번 실행 합계 ${gate.spent:.4f} (호출 {gate.calls}번)" + (f" — 멈춤: {stop}" if stop else "")
    )
    if stop:
        lines.append("같은 명령을 다시 실행하면 이미 판단한 건 건너뛰고 이어서 합니다.")
    return "\n".join(lines)


# ── 기록 보기 ──


def usage_report(collect: Session) -> str:
    rows = collect.execute(
        select(
            LlmCall.created_at, LlmCall.task, LlmCall.model, LlmCall.run_mode, LlmCall.input_tokens,
            LlmCall.output_tokens, LlmCall.cache_read_tokens, LlmCall.cache_write_tokens,
            LlmCall.web_searches, LlmCall.cost_usd,
        )
    ).all()  # fmt: skip
    if not rows:
        return "유료 LLM 호출 기록 없음"

    def agg(keyfn):
        d: dict[Any, list[float]] = defaultdict(lambda: [0, 0, 0, 0.0])
        for r in rows:
            a = d[keyfn(r)]
            a[0] += 1
            a[1] += r[4] + r[6] + r[7] + r[5]
            a[2] += r[8]
            a[3] += r[9]
        return d

    def table(title: str, d) -> list[str]:
        out = [f"[{title}] 호출 | 토큰(입력+출력) | 검색 | 금액"]
        for k in sorted(d):
            c, tok, se, cost = d[k]
            out.append(f"  {k}: {c:,} | {tok:,} | {se:,} | ${cost:,.4f}")
        return out

    total = sum(r[9] for r in rows)
    lines = [f"전체 {len(rows):,}번 호출, 합계 ${total:,.4f} (이번 달 ${month_spent(collect):,.4f})"]
    lines += table("월별", agg(lambda r: r[0].strftime("%Y-%m")))
    lines += table("날짜별", agg(lambda r: r[0].strftime("%Y-%m-%d")))
    lines += table("작업별", agg(lambda r: r[1]))
    lines += table("모델별", agg(lambda r: r[2]))
    lines += table("시험/실행", agg(lambda r: r[3]))
    lines.append(f"(단가 확인일 {CHECKED_ON})")
    return "\n".join(lines)
