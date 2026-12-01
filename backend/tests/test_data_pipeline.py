"""데이터 수집 pipeline: 가짜 U+(실제 응답과 같은 모양, 값은 가상, 네트워크 없음) → 수집 DB."""

import json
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
from app.data.raw_store import load_raw
from app.data.sources import SourceError
from app.data.sources.fake import FAKE_DIR, FakeUplusSource

DAY = date(2026, 12, 1)


def load_fake(name):
    return json.loads((FAKE_DIR / name).read_text(encoding="utf-8").replace("{DATE}", "20261201"))


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        yield s


def count(s, model):
    return s.scalar(select(func.count()).select_from(model))


def test_pipeline_saves_channels_and_programs_and_keeps_going_after_failure(collect):
    r = run(DAY, collect, FakeUplusSource())

    # 채널 4개 중 9003 은 실패, 9004 는 편성 없음 → 일부 실패(partial)
    assert (r.status, r.channels, r.failed_channels, r.empty_channels) == ("partial", 4, ["9003"], ["9004"])
    # 9001: 7편 중 '방송 시간이 아닙니다' 1편 빼고 6편, 9002: 2편
    assert r.programs == 8 == count(collect, SrcProgram)

    ch = collect.scalar(select(SrcChannel).where(SrcChannel.src_id == "9002"))
    assert (ch.source, ch.number, ch.name, ch.genre, ch.is_candidate) == (
        "uplus",
        5,
        "지역 가상방송",
        "지상파/종편",
        False,
    )

    p = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 20, 0)))
    assert (p.title, p.episode, p.rating, p.genre) == ("가상 일일극 별빛 마을", 12, "12세", "03")
    assert p.end == datetime(2026, 12, 1, 23, 0)  # 정리 때 정한 끝(다음 방송 시작)을 저장
    first = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 0, 20)))
    assert first.title == "가상 특집 나의 이웃"
    assert first.extra == {"part": 3, "rerun": True, "resolution": "HD"}

    run_row = collect.get(CollectRun, r.run_id)
    assert (run_row.status, run_row.used) == ("partial", "uplus")
    assert run_row.counts["failed_channels"] == ["9003"]
    assert run_row.finished_at is not None


def test_raw_channel_list_saved_once_and_removed_from_schedule_raw(collect):
    run(DAY, collect, FakeUplusSource())

    ch_raw = load_raw(collect, "uplus", "2026-12-01", kind="channels")
    assert set(ch_raw) == {"brdCntrTvChnlIDtoList", "brdGnreDtoList"}
    sch_raw = load_raw(collect, "uplus", "2026-12-01:9001", kind="schedule")
    assert "brdCntrTvChnlIDtoList" not in sch_raw and "brdGnreDtoList" not in sch_raw
    assert len(sch_raw["brdCntTvSchIDtoList"]) == 7  # 원본은 다듬기 전 그대로 (안내 항목 포함)
    # 채널 목록 1 + 성공한 채널 3 (실패한 9003 은 원본 없음)
    assert count(collect, RawResponse) == 4


def test_running_twice_overwrites_instead_of_duplicating(collect):
    run(DAY, collect, FakeUplusSource())
    run(DAY, collect, FakeUplusSource())

    assert count(collect, SrcChannel) == 4
    assert count(collect, SrcProgram) == 8
    assert count(collect, RawResponse) == 4  # 채널 목록 1 + 채널 3, 덮어써서 그대로
    assert count(collect, CollectRun) == 2  # 실행 기록은 쌓임


def test_channel_list_failure_is_recorded(collect):
    src = FakeUplusSource()
    src.client.opener = lambda url, headers, timeout: (_ for _ in ()).throw(OSError("가짜 연결 실패"))
    with pytest.raises(SourceError):
        run(DAY, collect, src)
    row = collect.scalars(select(CollectRun)).one()
    assert row.status == "failed"
    assert "채널 목록 실패" in row.error


# ── 이상한 응답 (CodeRabbit 리뷰 반영) ─────────────────────


def schedule_body(items) -> bytes:
    return json.dumps({"brdCntTvSchIDtoList": items, "brdCntrTvChnlBrdDt": "20261201"}).encode()


def test_null_schedule_item_fails_only_that_channel_and_keeps_raw(collect):
    good = load_fake("uplus_schedule_9001.json")["brdCntTvSchIDtoList"][:2]
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": schedule_body([good[0], None])}))

    assert r.status == "partial"
    assert set(r.failed_channels) == {"9002", "9003"}
    assert r.programs == 6  # 9001 은 그대로 다 들어감
    # 정리에 실패한 9002 도 원본은 남아 원인을 볼 수 있음
    assert load_raw(collect, "uplus", "2026-12-01:9002", kind="schedule")["brdCntTvSchIDtoList"][1] is None


def test_schedule_response_without_list_is_failure_not_empty(collect):
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": b"{}"}))
    assert "9002" in r.failed_channels
    assert "9002" not in r.empty_channels
    assert r.empty_channels == ["9004"]  # 진짜 빈 편성([])은 실패가 아님


def test_empty_channel_list_response_fails_run(collect):
    with pytest.raises(SourceError):
        run(DAY, collect, FakeUplusSource(bodies={None: b"{}"}))
    row = collect.scalars(select(CollectRun)).one()
    assert (row.status, row.finished_at is not None) == ("failed", True)


def test_bad_channel_item_closes_run_as_failed_not_running(collect):
    body = json.dumps({"brdCntrTvChnlIDtoList": [{"urcBrdCntrTvChnlNo": "5"}], "brdGnreDtoList": []})
    with pytest.raises(TypeError):
        run(DAY, collect, FakeUplusSource(bodies={None: body.encode()}))
    row = collect.scalars(select(CollectRun)).one()
    assert row.status == "failed"
    assert row.error.startswith("채널 목록 실패")
    assert load_raw(collect, "uplus", "2026-12-01", kind="channels") is not None  # 원본은 남음


def test_bad_field_type_fails_only_that_channel(collect):
    bad = {"brdPgmTitNm": 123, "epgStrtTme": "05:00:00", "brdCntrTvChnlBrdDt": "20261201"}
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": schedule_body([bad])}))
    assert r.status == "partial"
    assert "9002" in r.failed_channels
    assert r.programs == 6  # 9001 은 그대로


def test_recollect_removes_old_rows_when_start_time_changes(collect):
    run(DAY, collect, FakeUplusSource())
    other_day = datetime(2026, 12, 2, 19, 0)  # 다른 날짜 줄은 지우면 안 됨
    collect.add(
        SrcProgram(
            source="uplus", src_channel_id="9002", start=other_day, raw_title="가상 내일", title="가상 내일"
        )
    )
    collect.commit()
    moved = load_fake("uplus_schedule_9002.json")
    moved["brdCntTvSchIDtoList"][1]["epgStrtTme"] = "19:10:00"  # 19:00 → 19:10 으로 바뀜
    run(DAY, collect, FakeUplusSource(bodies={"9002": json.dumps(moved).encode()}))

    starts = collect.scalars(select(SrcProgram.start).where(SrcProgram.src_channel_id == "9002")).all()
    assert sorted(starts) == [datetime(2026, 12, 1, 5, 0), datetime(2026, 12, 1, 19, 10), other_day]


def test_items_without_start_time_do_not_wipe_existing_schedule(collect):
    run(DAY, collect, FakeUplusSource())
    broken = [{"brdPgmTitNm": "가상 시각 없음", "brdCntrTvChnlBrdDt": "20261201"}]
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": schedule_body(broken)}))

    assert "9002" in r.failed_channels
    kept = collect.scalars(select(SrcProgram.start).where(SrcProgram.src_channel_id == "9002")).all()
    assert len(kept) == 2  # 지난번 편성 그대로


def test_truly_empty_schedule_is_not_failure(collect):
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": schedule_body([])}))
    assert "9002" in r.empty_channels and "9002" not in r.failed_channels


def test_some_items_without_start_keep_old_rows(collect):
    # #32 Minor: 일부 방송만 시각이 없으면 지우지 않고 덮어쓰기만 (빠진 방송을 잃지 않게)
    run(DAY, collect, FakeUplusSource())
    partial = load_fake("uplus_schedule_9002.json")
    del partial["brdCntTvSchIDtoList"][1]["epgStrtTme"]  # 19:00 방송의 시각이 빠짐
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": json.dumps(partial).encode()}))

    assert r.incomplete_channels == ["9002"] and "9002" not in r.failed_channels
    starts = collect.scalars(select(SrcProgram.start).where(SrcProgram.src_channel_id == "9002")).all()
    assert len(starts) == 2  # 19:00 옛 줄이 남음
    assert collect.get(CollectRun, r.run_id).counts["incomplete_channels"] == ["9002"]


def test_other_day_items_are_not_saved(collect):
    other = load_fake("uplus_schedule_9002.json")
    other["brdCntTvSchIDtoList"][1]["brdCntrTvChnlBrdDt"] = "20261202"
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": json.dumps(other).encode()}))
    assert r.other_day_items == 1
    days = collect.scalars(select(SrcProgram.start).where(SrcProgram.src_channel_id == "9002")).all()
    assert all(d.date() == DAY for d in days)


def test_reparse_rebuilds_day_from_saved_raw_without_network(collect):
    from app.data.pipeline import reparse

    run(DAY, collect, FakeUplusSource())
    # 정리된 줄을 일부러 망가뜨림 (옛 규칙으로 정리된 것처럼)
    p = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 0, 20)))
    p.end = None
    collect.add(
        SrcProgram(
            source="uplus",
            src_channel_id="9001",
            start=datetime(2026, 12, 1, 1, 45),
            raw_title="방송 시간이 아닙니다(5시부터 방송 예정)",
            title="방송 시간이 아닙니다",
        )
    )
    collect.commit()
    r = reparse(collect, DAY)
    assert (r.channels, r.failed_channels) == (3, [])  # 원본이 있는 9001·9002·9004
    p = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 0, 20)))
    assert p.end == datetime(2026, 12, 1, 1, 45)  # 안내 = 방송 공백
    assert collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 1, 45))) is None


def test_other_day_item_without_start_is_not_counted_as_incomplete(collect):
    run(DAY, collect, FakeUplusSource())
    odd = load_fake("uplus_schedule_9002.json")
    odd["brdCntTvSchIDtoList"].append(
        {"brdPgmTitNm": "가상 내일", "brdCntrTvChnlBrdDt": "20261202"}
    )  # 시각 없음
    r = run(DAY, collect, FakeUplusSource(bodies={"9002": json.dumps(odd).encode()}))
    assert r.incomplete_channels == [] and r.other_day_items == 1
