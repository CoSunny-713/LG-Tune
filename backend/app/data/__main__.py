"""실행 입구 (cd backend)

    uv run python -m app.data                                  # 오늘 하루 수집 → 시리즈 묶기 → 후보 채널 고르기
    uv run python -m app.data --from 2026-12-01 --to 2026-12-05  # 여러 날 수집
    uv run python -m app.data --from 2026-12-01 --to 2026-12-05 --load   # + 진열대(공통 DB) 넣기
    uv run python -m app.data --series-only --load --from 2026-12-01 --to 2026-12-05  # 받지 않고 다시 묶고 넣기

결과: 수집 DB(backend/data/collect.db, A 내부용). --load 를 주면 그 날짜들의 후보 채널 편성을
공통 DB(settings.mymode_db_path)의 channels·programs 에 넣는다 (그 날짜 programs 만 바꿈, 다른 표는 그대로).
매일 새벽 자동으로 돌리는 방법(작업 스케줄러 / 서버 안 타이머)은 나중에 정한다.

--fake: 네트워크 없이 가짜 출처 (test 프로필이면 항상 가짜)
--series-only: 받지 않고, 저장된 방송으로 제목 정리·시리즈 묶기·후보 고르기만 다시 (네트워크 없음)
--reparse: 받지 않고, 저장된 원본(raw_responses)으로 그 날짜들 편성을 다시 정리 (정리 규칙을 고친 뒤)
--tmdb: 그 날짜들에 3편 이상 나온 대상 시리즈를 TMDB 와 짝짓고 출연진을 채운다 (키: backend/.env TMDB_API_KEY)
--load 는 --fake(또는 test 프로필)와 같이 쓸 수 없다 (가짜 편성이 진열대에 들어가지 않게)
유료 LLM (견적 → 시험 → 실행 → 기록, 자세히는 enrich/llm_run.py):
    --estimate / --trial 30 --max-cost 5 / --run --max-cost N / --usage-report  (--task 이름,이름 으로 일부만)
--interval: 요청 사이 간격(초). 사이트 부담 때문에 1초보다 줄이지 않는다
"""

import argparse
import logging
import math
from datetime import date, timedelta

from app.models.db import init_db, make_engine, make_session_factory
from app.settings import settings

from .candidates import mark_candidates
from .collect_db import init_collect_db, make_collect_engine, make_collect_session_factory
from .enrich.cast import fill_cast
from .llm_cli import add_llm_args, main_llm, wants_llm
from .load import load_shelf
from .pipeline import reparse, run
from .series import assign_series
from .sources.fake import FakeUplusSource
from .sources.http import PoliteClient
from .sources.tmdb import TmdbClient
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
    parser = argparse.ArgumentParser(description="U+ 편성표 수집 → 수집 DB (→ --load 로 진열대)")
    parser.add_argument("--date", type=date.fromisoformat, default=None, help="하루만 (기본 오늘)")
    parser.add_argument("--from", dest="first", type=date.fromisoformat, default=None, help="범위 시작일")
    parser.add_argument("--to", dest="last", type=date.fromisoformat, default=None, help="범위 끝일")
    parser.add_argument("--load", action="store_true", help="후보 채널 편성을 공통 DB 에 넣기")
    parser.add_argument("--fake", action="store_true", help="가짜 출처 사용 (네트워크 없음)")
    parser.add_argument("--series-only", action="store_true", help="받지 않고 제목 정리·시리즈 묶기만 다시")
    parser.add_argument(
        "--tmdb", action="store_true", help="대상 시리즈를 TMDB 와 짝짓고 출연진 채우기 (받은 응답은 캐시)"
    )
    parser.add_argument(
        "--reparse",
        action="store_true",
        help="받지 않고 저장된 원본으로 그 날짜 편성을 다시 정리 (네트워크 없음)",
    )
    parser.add_argument(
        "--interval", type=interval_arg, default=MIN_INTERVAL_S, help="요청 사이 간격(초), 1~60"
    )
    add_llm_args(parser)
    return parser


def day_range(args: argparse.Namespace) -> list[date]:
    """--date 또는 --from/--to → 날짜 목록. 아무것도 없으면 오늘 하루."""
    if args.date and (args.first or args.last):
        raise SystemExit("--date 와 --from/--to 는 같이 쓸 수 없음")
    first = args.first or args.date or date.today()
    last = args.last or args.date or first
    if last < first:
        raise SystemExit(f"날짜 범위가 거꾸로임: {first} ~ {last}")
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def check_args(args: argparse.Namespace) -> None:
    """같이 쓰면 안 되는 옵션 거부."""
    if args.load and (args.fake or settings.profile == "test"):
        raise SystemExit(
            "--load 는 가짜 출처(--fake 또는 test 프로필)와 같이 쓸 수 없음: 가짜 편성이 진열대에 들어감"
        )
    if args.tmdb and (args.fake or settings.profile == "test"):
        raise SystemExit("--tmdb 는 가짜 출처(--fake 또는 test 프로필)와 같이 쓸 수 없음: 네트워크를 씀")
    if args.reparse and args.series_only:
        raise SystemExit("--reparse 와 --series-only 는 같이 쓸 수 없음 (--reparse 도 받지 않음)")


def main() -> None:
    args = build_parser().parse_args()
    if wants_llm(args):  # 유료 LLM 명령은 수집과 따로 (견적·시험·실행·기록)
        return main_llm(args)
    check_args(args)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    if args.fake or settings.profile == "test":
        uplus = FakeUplusSource()
    else:
        uplus = UplusSource(PoliteClient(interval_s=args.interval))

    def progress(i: int, total: int, ch) -> None:
        if i == 1 or i % 25 == 0 or i == total:
            print(f"  {i}/{total} {ch.name}", flush=True)

    days = day_range(args)
    engine = make_collect_engine()
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as collect:
        run_id = None
        if args.reparse:
            for day in days:
                rp = reparse(collect, day)
                print(
                    f"{day} 다시 정리: 채널 {rp.channels}개, 방송 {rp.programs}편, "
                    f"실패 {len(rp.failed_channels)}개, 일부 시각 없음 {len(rp.incomplete_channels)}개"
                )
        elif not args.series_only:
            for day in days:
                r = run(day, collect, uplus, progress=progress)
                run_id = r.run_id
                print(
                    f"{r.day} 수집 {r.status}: 채널 {r.channels}개, 방송 {r.programs}편, "
                    f"편성 없는 채널 {len(r.empty_channels)}개, 실패 채널 {len(r.failed_channels)}개 "
                    f"{r.failed_channels[:20]}, 일부 시각 없음 {len(r.incomplete_channels)}개, "
                    f"{r.seconds}초, 누적 요청 {getattr(uplus, 'requests', '?')}번"
                )
        st = assign_series(collect, run_id=run_id)
        print(
            f"시리즈 묶기: 방송 {st.programs}편 → 시리즈 {st.series}개 "
            f"(흔한/짧은 제목이라 채널별로 나눈 것 {st.split_generic}개, 뜻 모를 앞 꼬리표 {st.unknown_label}편)"
        )
        if st.unlinked:
            print(f"경고: 시리즈 연결이 빈 방송 {st.unlinked}편 → --series-only 로 다시 돌려 주세요")
        cs = mark_candidates(collect)
        print(
            f"후보 채널 {cs.candidates}개 {dict(cs.by_genre.most_common())}, 뺀 이유 {dict(cs.excluded.most_common())}"
        )

        if args.tmdb:

            def tmdb_progress(i: int, total: int, series, m) -> None:
                if i == 1 or i % 50 == 0 or i == total:
                    print(f"  TMDB {i}/{total} {series.title} → {m.status}", flush=True)

            tmdb = TmdbClient(collect)
            ts = fill_cast(collect, tmdb, days[0], days[-1], progress=tmdb_progress)
            print(
                f"TMDB: 대상 {ts.targets}개 → {dict(ts.by_status)}, 인물 연결 {ts.links}건, "
                f"실패 {len(ts.failed)}개, 요청 {tmdb.requests}번 (캐시 {tmdb.cache_hits}번)"
            )
            print(
                f"  지금 기준 역할: '확인 필요' 시리즈 {len(ts.check_series)}개·연결 {ts.check_people}건, "
                f"'지난 출연' 연결 {ts.former_people}건 (둘 다 진열대 cast 에서 빠짐)"
            )
            for g, cnt in sorted(ts.by_genre.items(), key=lambda x: -sum(x[1].values())):
                n = sum(cnt.values())
                print(
                    f"  {g}: {n}개 — 확실 {cnt['confident']} ({100 * cnt['confident'] / n:.0f}%), "
                    f"애매 {cnt['ambiguous']}, 없음 {cnt['none']}"
                )

        if args.load:
            common = make_engine(settings.mymode_db_path)
            init_db(common)
            with make_session_factory(common)() as session:
                ls = load_shelf(collect, session, days[0], days[-1])
            other = ls.genres.get("기타", 0)
            print(
                f"진열대 {days[0]} ~ {days[-1]}: 채널 {ls.channels}개, 방송 {ls.programs}편 {ls.programs_by_day}, "
                f"장르 '기타' {other}편 ({100 * other / max(ls.programs, 1):.1f}%), 끝 시각 추정 {ls.estimated_end}편, "
                f"출연진 있음 {ls.with_cast}편 ({100 * ls.with_cast / max(ls.programs, 1):.1f}%)"
            )
            if ls.skipped_days:
                print(f"넣을 방송이 없어 건드리지 않은 날짜: {ls.skipped_days}")
            for w in ls.warnings:
                print(f"경고: {w}")


if __name__ == "__main__":
    main()
