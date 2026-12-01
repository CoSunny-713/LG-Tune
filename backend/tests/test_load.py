"""진열대 넣기(load.py): 후보 채널 편성을 공통 DB 에. 메모리 DB 두 개, 가상 값만, 네트워크 없음."""

from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from app.data import load as load_mod
from app.data.__main__ import build_parser, day_range
from app.data.collect_db import (
    Series,
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.load import load_shelf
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
def session(monkeypatch):
    monkeypatch.setattr(load_mod, "sample_channel_ids", lambda: {"가상샘플"})  # 가짜 샘플 채널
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


def test_day_with_nothing_to_load_is_left_alone(collect, session):
    st = load_shelf(collect, session, date(2026, 12, 3), date(2026, 12, 3))  # 12/3 수집분 없음
    assert st.skipped_days == ["2026-12-03"]
    assert "다른 날 샘플" in session.scalars(select(Program.title)).all()  # 지우지 않음
    assert any("12-03: 수집 기록 없음" in w for w in st.warnings)


def test_other_producers_rows_are_not_deleted(collect, session):
    session.add(Channel(id="다른곳", number=1, name="다른곳"))
    session.add(
        Program(
            id="다른곳-1",
            channel_id="다른곳",
            title="다른 곳 편성",
            series_key="x",
            genre="뉴스",
            start=datetime(2026, 12, 1, 8),
            end=datetime(2026, 12, 1, 9),
        )
    )
    session.commit()
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    assert session.get(Program, "다른곳-1") is not None  # 후보·샘플 채널이 아니면 지우지 않음


def test_stored_end_is_used_first(collect, session):
    p = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 6, 0)))
    p.end = datetime(2026, 12, 1, 6, 40)  # 수집 때 정한 끝 (안내 = 공백 시작)
    collect.commit()
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    assert session.get(Program, "가상1-20261201-0600").end == datetime(2026, 12, 1, 6, 40)


def test_series_genre_is_unified(collect, session):
    sid = collect.scalar(select(Series.id))
    collect.add(
        SrcProgram(
            source="uplus",
            src_channel_id="2",  # 영화 채널 → 혼자면 '영화' 가 되겠지만 같은 시리즈는 '뉴스' 로 통일
            start=datetime(2026, 12, 1, 9),
            raw_title="가상 아침 뉴스 재방",
            title="가상 아침 뉴스 재방",
            series_id=sid,
        )
    )
    collect.add(
        SrcProgram(
            source="uplus",
            src_channel_id="1",
            start=datetime(2026, 12, 1, 12),
            raw_title="가상 아침 뉴스",
            title="가상 아침 뉴스",
            series_id=sid,
        )
    )
    collect.commit()
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    genres = set(session.scalars(select(Program.genre).where(Program.series_key == "title:가상아침뉴스")))
    assert genres == {"뉴스"}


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


def test_fake_and_load_together_are_refused(monkeypatch):
    from app.data import __main__ as cli

    monkeypatch.setattr(cli.settings, "profile", "dev")
    with pytest.raises(SystemExit, match="가짜"):
        cli.check_args(build_parser().parse_args(["--fake", "--load"]))
    monkeypatch.setattr(cli.settings, "profile", "test")
    with pytest.raises(SystemExit):
        cli.check_args(build_parser().parse_args(["--load"]))
    monkeypatch.setattr(cli.settings, "profile", "dev")
    cli.check_args(build_parser().parse_args(["--load"]))  # 진짜 출처면 괜찮음


def test_end_is_capped_by_next_kept_row(collect, session):
    # CodeRabbit #37 Major: 일부 시각이 빠져 옛 줄(07:00)이 남았을 때, 앞 방송(06:00)의 저장된 끝(23:00)이
    # 남은 줄을 넘으면 겹침 → 다음 줄 시작으로 자름
    p = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 6, 0)))
    p.end = datetime(2026, 12, 1, 23, 0)
    collect.commit()
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    assert session.get(Program, "가상1-20261201-0600").end == datetime(2026, 12, 1, 7, 0)


def test_cast_comes_from_tmdb_hosts_and_regulars(collect, session):
    from app.data.collect_db import Person, SeriesPerson

    series = collect.scalar(select(Series))
    series.tmdb_id = 777  # 지금 TMDB 와 '확실' 히 연결된 시리즈만 cast 가 들어감
    sid = series.id
    for tmdb_id, name, role, eps in [
        (1, "가상진행", "host", 50),
        (2, "가상고정", "regular", 40),
        (3, "가상손님", "guest", 1),
    ]:
        p = Person(tmdb_id=tmdb_id, name=name, name_key=name, status="tmdb_verified")
        collect.add(p)
        collect.flush()
        collect.add(SeriesPerson(series_id=sid, person_id=p.id, role=role, source="tmdb", episode_count=eps))
    collect.commit()
    st = load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    assert session.get(Program, "가상1-20261201-0600").cast == ["가상진행", "가상고정"]
    assert session.get(Program, "가상영화-20261201-2000").cast == []  # 연결 안 된 시리즈
    assert st.with_cast == 1


def test_rows_of_channels_dropped_from_candidates_are_removed(collect, session):
    # #38 의 4번: 전에 후보였다가 빠진 채널(가상쇼핑)의 옛 진열대 편성·채널 줄이 남지 않게
    session.add(Channel(id="가상쇼핑", number=30, name="가상쇼핑"))
    session.add(
        Program(
            id="가상쇼핑-1",
            channel_id="가상쇼핑",
            title="옛 홈쇼핑",
            series_key="x",
            genre="기타",
            start=datetime(2026, 12, 1, 9),
            end=datetime(2026, 12, 1, 10),
        )
    )
    session.commit()
    load_shelf(collect, session, date(2026, 12, 1), date(2026, 12, 1))
    assert session.get(Program, "가상쇼핑-1") is None
    assert session.get(Channel, "가상쇼핑") is None
