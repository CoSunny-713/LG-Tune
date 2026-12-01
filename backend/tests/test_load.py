"""진열대 넣기(load.py): 후보 채널 편성을 공통 DB 에. 메모리 DB 두 개, 가상 값만, 네트워크 없음."""

from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from app.data.__main__ import build_parser, day_range
from app.data.collect_db import (
    Series,
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.load import load_shelf, standard_genre
from app.models.db import Channel, Program, Senior, init_db, make_engine, make_session_factory


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        s.add_all(
            [
                SrcChannel(
                    source="uplus", src_id="1", number=9, name="가상1", genre="지상파/종편", is_candidate=True
                ),
                SrcChannel(
                    source="uplus", src_id="2", number=41, name="가상영화", genre="영화", is_candidate=True
                ),
                SrcChannel(
                    source="uplus", src_id="3", number=30, name="가상쇼핑", genre="홈쇼핑", is_candidate=False
                ),
                Series(series_key="title:가상아침뉴스", title="가상 아침 뉴스"),
            ]
        )
        s.flush()
        sid = s.scalar(select(Series.id))

        def prog(ch, d, h, m, title, **extra):
            s.add(
                SrcProgram(
                    source="uplus",
                    src_channel_id=ch,
                    start=datetime(2026, 12, d, h, m),
                    raw_title=title,
                    title=title,
                    series_id=sid if title == "가상 아침 뉴스" else None,
                    extra=extra,
                )
            )

        prog("1", 1, 6, 0, "가상 아침 뉴스")
        prog("1", 1, 7, 0, "가상 생방송 쇼", tags=["생"])
        prog("1", 1, 23, 0, "가상 심야 이야기")
        prog("1", 2, 0, 30, "가상 새벽 이야기")  # 범위 다음 날: 12/1 23:00 의 끝 시각 계산에만 씀
        prog("2", 1, 20, 0, "가상 결투")  # 다음 방송 모름 → 끝 추정
        prog("2", 1, 2, 0, "가상 새벽 영화")
        prog("2", 1, 3, 0, "성인 유료 채널")  # 안내 항목: 넣지 않음, 앞 방송 끝은 03:00
        prog("3", 1, 9, 0, "가상 홈쇼핑")  # 후보 아님
        s.commit()
        yield s


@pytest.fixture
def session():
    engine = make_engine(":memory:")
    init_db(engine)
    with make_session_factory(engine)() as s:
        s.add(Channel(id="가상샘플", number=99, name="가상샘플"))
        s.add_all(
            [  # 샘플 편성: 범위 안(12/1)은 바뀌고, 범위 밖(12/3)은 그대로여야 함
                Program(
                    id="가상샘플-1",
                    channel_id="가상샘플",
                    title="샘플 편성",
                    series_key="s",
                    genre="뉴스",
                    start=datetime(2026, 12, 1, 6),
                    end=datetime(2026, 12, 1, 7),
                ),
                Program(
                    id="가상샘플-3",
                    channel_id="가상샘플",
                    title="다른 날 샘플",
                    series_key="s",
                    genre="뉴스",
                    start=datetime(2026, 12, 3, 6),
                    end=datetime(2026, 12, 3, 7),
                ),
            ]
        )
        s.add(Senior(id="s1", name="가상 어르신", age=75))
        s.commit()
        yield s


def test_load_shelf_replaces_only_the_range(collect, session):
    st = load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))

    assert st.channels == 2
    assert st.programs_by_day == {"2026-12-01": 5}
    assert "성인 유료 채널" not in session.scalars(select(Program.title)).all()
    assert session.get(Program, "가상영화-20261201-0200").end == datetime(2026, 12, 1, 3, 0)
    titles = session.scalars(select(Program.title).order_by(Program.start)).all()
    assert "샘플 편성" not in titles and "다른 날 샘플" in titles  # 범위 안만 바꿈
    assert "가상 홈쇼핑" not in titles and "가상 새벽 이야기" not in titles
    assert session.get(Senior, "s1") is not None  # 다른 표는 그대로
    assert session.get(Channel, "가상1").number == 9  # channels.id = U+ 채널 이름


def test_program_fields(collect, session):
    st = load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    news = session.get(Program, "가상1-20261201-0600")
    assert (news.series_key, news.genre, news.genres, news.cast) == (
        "title:가상아침뉴스",
        "뉴스",
        ["뉴스"],
        [],
    )
    assert news.end == datetime(2026, 12, 1, 7, 0)  # 다음 방송 시작
    late = session.get(Program, "가상1-20261201-2300")
    assert late.end == datetime(2026, 12, 2, 0, 30)  # 다음 날 첫 방송까지 봄
    movie = session.get(Program, "가상영화-20261201-2000")
    assert (movie.end, movie.genre) == (datetime(2026, 12, 1, 21, 0), "영화")  # 추정 + 채널 장르
    assert st.estimated_end == 1
    assert session.get(Program, "가상1-20261201-0700").is_live is True
    assert news.is_new is False


def test_load_twice_gives_same_result(collect, session):
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    assert session.scalar(select(func.count()).select_from(Program)) == 6  # 5 + 범위 밖 샘플 1


def test_duplicate_candidate_names_are_refused(collect, session):
    collect.add(SrcChannel(source="uplus", src_id="9", number=1, name="가상1", is_candidate=True))
    collect.commit()
    with pytest.raises(ValueError):
        load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))


def test_standard_genre_order():
    assert standard_genre("가상 9 뉴스", "여성/오락") == "뉴스"  # 제목 키워드가 먼저
    assert standard_genre("가상 결투", "영화") == "영화"  # 채널 장르
    assert standard_genre("가상 결투", "지상파/종편") == "기타"  # 모름


def test_day_range_args():
    p = build_parser()
    assert day_range(p.parse_args(["--from", "2026-12-01", "--to", "2026-12-03"])) == [
        date(2026, 12, 1),
        date(2026, 12, 2),
        date(2026, 12, 3),
    ]
    assert day_range(p.parse_args(["--date", "2026-12-02"])) == [date(2026, 12, 2)]
    with pytest.raises(SystemExit):
        day_range(p.parse_args(["--from", "2026-12-03", "--to", "2026-12-01"]))
