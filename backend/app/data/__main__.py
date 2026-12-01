"""실행 입구: cd backend && uv run python -m app.data --date 2026-12-01

결과: 수집 DB(backend/data/collect.db, A 내부용)의 raw_responses·src_channels·src_programs·collect_runs.
공통 DB(channels·programs) 넣기는 후보 채널 규칙과 함께 다음 이슈에서 켠다.
매일 새벽 자동으로 돌리는 방법(작업 스케줄러 / 서버 안 타이머)은 나중에 정한다.

--fake: 네트워크 없이 가짜 출처 (test 프로필이면 항상 가짜)
--series-only: 받지 않고, 저장된 방송으로 제목 정리·시리즈 묶기만 다시 (네트워크 없음)
--interval: 요청 사이 간격(초). 사이트 부담 때문에 1초보다 줄이지 않는다
"""

import argparse
import logging
import math
from datetime import date

from app.settings import settings

from .collect_db import init_collect_db, make_collect_engine, make_collect_session_factory
from .pipeline import run
from .series import assign_series
from .sources.fake import FakeUplusSource
from .sources.http import PoliteClient
from .sources.uplus import UplusSource

MIN_INTERVAL_S = 1.0
MAX_INTERVAL_S = 60.0


def interval_arg(text: str) -> float:
    """--interval 값: 1~60초의 유한한 숫자만 (nan·inf·음수 거부)."""
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"숫자가 아님: {text}") from None
    if not math.isfinite(v) or not MIN_INTERVAL_S <= v <= MAX_INTERVAL_S:
        raise argparse.ArgumentTypeError(f"{MIN_INTERVAL_S:g}~{MAX_INTERVAL_S:g}초 사이여야 함: {text}")
    return v


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="하루치 U+ 편성표 수집 → 수집 DB")
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--fake", action="store_true", help="가짜 출처 사용 (네트워크 없음)")
    parser.add_argument("--series-only", action="store_true", help="받지 않고 제목 정리·시리즈 묶기만 다시")
    parser.add_argument(
        "--interval", type=interval_arg, default=MIN_INTERVAL_S, help="요청 사이 간격(초), 1~60"
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    if args.fake or settings.profile == "test":
        uplus = FakeUplusSource()
    else:
        uplus = UplusSource(PoliteClient(interval_s=args.interval))

    def progress(i: int, total: int, ch) -> None:
        if i == 1 or i % 25 == 0 or i == total:
            print(f"  {i}/{total} {ch.name}", flush=True)

    engine = make_collect_engine()
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as collect:
        if not args.series_only:
            r = run(args.date, collect, uplus, progress=progress)
            print(
                f"{r.day} 수집 {r.status}: 채널 {r.channels}개, 방송 {r.programs}편, "
                f"편성 없는 채널 {len(r.empty_channels)}개, 실패 채널 {len(r.failed_channels)}개 "
                f"{r.failed_channels[:20]}, {r.seconds}초, 요청 {getattr(uplus, 'requests', '?')}번"
            )
        st = assign_series(collect)
        print(
            f"시리즈 묶기: 방송 {st.programs}편 → 시리즈 {st.series}개 "
            f"(흔한/짧은 제목이라 채널별로 나눈 것 {st.split_generic}개, 뜻 모를 앞 꼬리표 {st.unknown_label}편)"
        )


if __name__ == "__main__":
    main()
