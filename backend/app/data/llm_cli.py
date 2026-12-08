"""유료 LLM 명령 (python -m app.data 의 --estimate / --trial / --run / --usage-report). 설명은 enrich/llm_run.py."""

import argparse

from app.settings import settings

from .collect_db import init_collect_db, make_collect_engine, make_collect_session_factory
from .enrich.budget import month_spent
from .enrich.judge import Judge
from .enrich.llm import ClaudeAdapter, FakeLLM
from .enrich.llm_run import (
    TASK_BY_NAME,
    TASKS,
    Ctx,
    estimate_all,
    format_estimate,
    format_reports,
    make_counter,
    run_tasks,
    usage_report,
)
from .sources.tmdb import TmdbClient


def wants_llm(args: argparse.Namespace) -> bool:
    return bool(args.estimate or args.trial or args.run or args.usage_report)


def add_llm_args(parser: argparse.ArgumentParser) -> None:
    g = parser.add_argument_group("유료 LLM (견적 → 시험 → 실행 → 기록)")
    g.add_argument("--estimate", action="store_true", help="견적 (스위치 꺼져 있어도 됨, 무료 토큰 세기만)")
    g.add_argument("--trial", type=int, metavar="N", help="작업마다 N개 시험 (--max-cost 필수)")
    g.add_argument(
        "--trial-search", type=int, metavar="N", help="검색 작업(①③④)은 N개만 시험 (기본: --trial 과 같음)"
    )
    g.add_argument(
        "--demo-only",
        help="쉼표로 구분한 작업은 시연일(12/4) 방송 대상만 시험 (예: find_cast,episode_singers)",
    )
    g.add_argument("--run", action="store_true", help="상한 걸고 전체 실행 (--max-cost 필수)")
    g.add_argument("--max-cost", type=float, help="이번 실행 상한 금액(달러). 넘기 전에 멈춤")
    g.add_argument("--task", help="쉼표로 구분한 작업만: " + ", ".join(TASK_BY_NAME))
    g.add_argument("--usage-report", action="store_true", help="LLM 호출 기록 합계 보기")


def check_llm_args(args: argparse.Namespace) -> None:
    if sum(bool(x) for x in (args.estimate, args.trial, args.run, args.usage_report)) > 1:
        raise SystemExit("--estimate / --trial / --run / --usage-report 는 하나만")
    if (args.trial or args.run) and (args.max_cost is None or args.max_cost <= 0):
        raise SystemExit("--trial 과 --run 은 상한 금액 --max-cost N (달러, 0보다 큼) 이 꼭 필요함")
    if args.trial is not None and args.trial <= 0:
        raise SystemExit("--trial 은 1 이상")
    if args.max_cost is not None and not (args.trial or args.run):
        raise SystemExit("--max-cost 는 --trial 또는 --run 과 같이 씀")


def pick_tasks(args: argparse.Namespace):
    if not args.task:
        return TASKS
    names = [n.strip() for n in args.task.split(",") if n.strip()]
    bad = [n for n in names if n not in TASK_BY_NAME]
    if bad:
        raise SystemExit(f"없는 작업: {bad}. 가능: {list(TASK_BY_NAME)}")
    return [TASK_BY_NAME[n] for n in names]


def main_llm(args: argparse.Namespace) -> None:
    check_llm_args(args)
    engine = make_collect_engine()
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as collect:
        if args.usage_report:
            print(usage_report(collect))
            return
        tasks = pick_tasks(args)
        paid = bool(args.trial or args.run)
        if paid:
            if settings.profile == "test":
                raise SystemExit("test 프로필에서는 유료 호출을 하지 않음")
            if not settings.allow_paid_llm:
                raise SystemExit(
                    "ALLOW_PAID_LLM 이 꺼져 있음. 견적을 확인한 뒤 사람이 backend/.env 에서 직접 켜 주세요."
                )
            if settings.data_llm_provider != "claude":
                raise SystemExit("DATA_LLM_PROVIDER=claude 로 설정해야 함 (backend/.env)")
        ctx = Ctx(
            collect, TmdbClient(collect) if paid and any(t.name == "tmdb_pick" for t in tasks) else None
        )
        judge = Judge(FakeLLM(), collect)  # 저장된 판단만 읽는 용 (LLM 안 부름)
        ests, pending = estimate_all(ctx, judge, make_counter(), tasks)
        print(format_estimate(ests, month_spent(collect)))
        if args.estimate:
            return
        if args.run:
            unknown = [e.task.name for e in ests if e.cost is None]
            if unknown:
                raise SystemExit(f"시험 필요: {unknown}. 먼저 --trial 30 --max-cost 5 로 실측하세요.")
            total = sum(e.cost or 0.0 for e in ests)
            if total > args.max_cost:
                raise SystemExit(
                    f"실행 거부: 견적 ${total:,.2f} 이 상한 ${args.max_cost:,.2f} 보다 큼. "
                    "상한을 올리거나 --task 로 나눠서 실행하세요."
                )
        mode = "trial" if args.trial else "run"
        print(f"\n== {'시험' if args.trial else '실행'} 시작 (상한 ${args.max_cost:,.2f}) ==")
        reports, gate = run_tasks(
            ctx,
            mode,
            args.max_cost,
            pending,
            tasks,
            lambda g: ClaudeAdapter(g),
            limit=args.trial,
            search_limit=args.trial_search,
            demo_only=frozenset(n.strip() for n in (args.demo_only or "").split(",") if n.strip()),
        )
        print(format_reports(reports, gate))
        if args.trial:
            print("\n== 시험 결과로 갱신한 견적 ==")
            ests, _ = estimate_all(ctx, Judge(FakeLLM(), collect), make_counter(), tasks)
            print(format_estimate(ests, month_spent(collect)))
            print(
                "\n맞음/틀림은 사람이 위 '예)' 와 llm_judgments 의 답을 보고 정합니다. "
                "(자동으로 알 수 있는 것: 모름·형식 틀림·근거 없어 버림·장르는 규칙과 일치 여부)"
            )
