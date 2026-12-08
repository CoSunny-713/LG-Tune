"""uv run python -m bench --setup | --save NAME | --compare NAME [--keep AS] | --report A B  [--engine v1|v2]"""

import argparse
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description="엔진 비교 틀")
    ap.add_argument("--setup", action="store_true", help="a_dev 스키마 만들기·복사·검증")
    ap.add_argument("--enrich", action="store_true", help="수집 DB → a_dev 데이터 보강 (public 은 안 건드림)")
    ap.add_argument("--save", metavar="NAME", help="지금 엔진으로 돌려 results/NAME.json 저장")
    ap.add_argument("--compare", metavar="NAME", help="지금 엔진 vs results/NAME.json → report.html")
    ap.add_argument("--keep", metavar="AS", help="--compare 결과를 results/AS.json 으로도 저장")
    ap.add_argument("--report", nargs=2, metavar=("A", "B"), help="저장된 두 결과로 보고서만 (다시 안 돌림)")
    ap.add_argument("--out", default="report.html", help="--report 보고서 파일 이름")
    ap.add_argument("--engine", choices=["v1", "v2"], help="엔진 (기본: settings.engine_version)")
    ap.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="이번 실행에서만 엔진 v2 설정 바꾸기 (예: FOREIGN_3H=False)",
    )
    ap.add_argument(
        "--demo",
        action="store_true",
        help="실제 시연 시청자 s1~s3 × 12/4·12/6·12/8 하루표를 v1/v2 로 만들어 저장",
    )
    ap.add_argument(
        "--upload-bench",
        action="store_true",
        help="시청자 정의(personas*.json)·기준 결과를 a_dev 에 올림 (새 PC 용)",
    )
    ap.add_argument("--splits", help="돌릴 분할 (쉼표로). 기본: 조정용,검증용. 예: --splits 발견")
    ap.add_argument(
        "--no-new", action="store_true", help="엔진에 is_new 를 모두 False 로 보여 줌 (그 칸의 가치 재기)"
    )
    ap.add_argument(
        "--no-extra", action="store_true", help="v2 에 a_dev 보강 칸을 안 보여 줌 (그 칸의 가치 재기)"
    )
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from app.engine_v2.switch import current

    if a.splits:
        from . import run as bench_run

        bench_run.ACTIVE_SPLITS = a.splits.split(",")
    if a.set:
        import ast

        from app.engine_v2 import config as v2config

        from . import run as bench_run

        for item in a.set:
            key, _, raw = item.partition("=")
            if not hasattr(v2config, key):
                raise SystemExit(f"없는 설정이에요: {key}")
            value = ast.literal_eval(raw)
            setattr(v2config, key, value)
            bench_run.OVERRIDES[key] = value
    if a.no_new:
        from . import run as bench_run

        bench_run._hide_new = True
    if a.no_extra:
        from . import run as bench_run

        bench_run.NO_EXTRA = True

    version = current(a.engine)
    if a.report:
        from .run import report_only

        return report_only(a.report[0], a.report[1], a.out)
    from . import db

    engine = db.team_engine()
    try:
        if a.setup:
            print("복사:", db.setup(engine))
            ok, lines = db.verify(engine)
            print("\n".join(lines))
            print("검증:", "public 과 같음" if ok else "다름!")
            return 0 if ok else 1
        if a.upload_bench:
            from . import store

            print("올림:", store.upload(engine))
            return 0
        if a.demo:
            from .demo import run as demo_run

            return demo_run(engine)
        if a.enrich:
            from .enrich import main as enrich_main

            return enrich_main(engine)
        from .run import compare, save

        if a.save:
            return save(engine, a.save, version)
        if a.compare:
            return compare(engine, a.compare, version, a.keep)
        ap.print_help()
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
