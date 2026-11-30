"""데이터 수집 pipeline: 가짜 출처(값 전부 가상, 네트워크 없음)로 끝까지 돌아 두 DB에 들어가는지."""

from datetime import date, datetime

import pytest
from sqlalchemy import func, select

from app.data.collect_db import (
    CollectRun,
    RawResponse,
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.pipeline import run
from app.data.sources.fake import FakeSkylifeSource, FakeUplusSource
from app.models.db import Channel, Program, init_db, make_engine, make_session_factory

DAY = date(2026, 12, 1)


@pytest.fixture
def session():
    engine = make_engine(":memory:")
    init_db(engine)
    with make_session_factory(engine)() as s:
        yield s


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        yield s


def test_pipeline_runs_end_to_end_with_fake_sources(session, collect):
    result = run(DAY, session, collect, FakeUplusSource(), FakeSkylifeSource())

    assert result.used == "uplus+skylife"
    # 공통 DB: 채널 번호 = U+ 채널 번호
    assert session.get(Channel, "VCH1").number == 101
    # U+ 는 시작 시각만 → 끝 = 다음 방송 시작, 마지막 방송은 day_end
    progs = session.scalars(select(Program).where(Program.channel_id == "VCH1").order_by(Program.start)).all()
    assert [p.end for p in progs] == [datetime(2026, 12, 1, h) for h in (7, 8, 9)]
    # 장르는 표준 장르로 ("보도" → "뉴스"), 회차는 series_key 에서 뗌
    assert progs[0].genre == "뉴스"
    assert progs[1].series_key == "VCH1:가상 마을 이야기"

    # 수집 DB: 원본·출처별 표·실행 기록
    assert collect.scalar(select(func.count()).select_from(RawResponse)) == 2  # uplus, skylife
    ch = collect.scalar(select(SrcChannel).where(SrcChannel.src_id == "VCH1"))
    assert (ch.number, ch.genre) == (101, "가상지상파")
    ep = collect.scalar(select(SrcProgram).where(SrcProgram.raw_title == "가상 마을 이야기 3회"))
    assert (ep.title, ep.episode, ep.rating, ep.end) == ("가상 마을 이야기", 3, "12세", None)
    run_row = collect.get(CollectRun, result.run_id)
    assert (run_row.status, run_row.used) == ("ok", "uplus+skylife")
    assert run_row.finished_at is not None


def test_running_twice_overwrites_instead_of_duplicating(session, collect):
    run(DAY, session, collect, FakeUplusSource(), FakeSkylifeSource())
    run(DAY, session, collect, FakeUplusSource(), FakeSkylifeSource())

    assert collect.scalar(select(func.count()).select_from(RawResponse)) == 2
    assert collect.scalar(select(func.count()).select_from(SrcProgram)) == 5
    assert session.scalar(select(func.count()).select_from(Program)) == 5
    # 실행 기록은 덮어쓰지 않고 쌓임
    assert collect.scalar(select(func.count()).select_from(CollectRun)) == 2


def test_failed_run_is_recorded(session, collect):
    with pytest.raises(NotImplementedError):
        run(DAY, session, collect, FakeUplusSource(fail=True), FakeSkylifeSource(fail=True))
    run_row = collect.scalars(select(CollectRun)).one()
    assert run_row.status == "failed"
    assert "전날 저장본" in run_row.error
