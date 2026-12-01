"""시리즈 묶기(series.py): 채널 무관 핵심 제목으로 묶기, 흔한 제목은 채널 계열별. 메모리 DB·가상 값만."""

from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.data.collect_db import (
    Series,
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.series import assign_series, compare_key, series_key


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        s.add_all(
            [
                SrcChannel(source="uplus", src_id="1", number=9, name="가상1"),
                SrcChannel(source="uplus", src_id="2", number=9, name="대전 가상1"),  # 지역 방송
                SrcChannel(source="uplus", src_id="3", number=40, name="가상재방"),  # 재방 채널
                SrcChannel(source="uplus", src_id="4", number=50, name="가상뉴스채널"),
            ]
        )
        s.commit()
        yield s


def add(s, ch, hour, raw_title):
    s.add(
        SrcProgram(
            source="uplus",
            src_channel_id=ch,
            start=datetime(2026, 12, 1, hour),
            raw_title=raw_title,
            title=raw_title,
            extra={"resolution": "HD"},
        )
    )


def series_of(s, ch, hour):
    p = s.scalar(
        select(SrcProgram).where(
            SrcProgram.src_channel_id == ch, SrcProgram.start == datetime(2026, 12, 1, hour)
        )
    )
    return s.get(Series, p.series_id)


def test_compare_key_ignores_spaces_and_punctuation():
    assert compare_key("가상 자연인이다!") == compare_key("가상자연인이다") == "가상자연인이다"


def test_same_program_on_regional_and_rerun_channels_is_one_series(collect):
    add(collect, "1", 7, "가상 자연인이다 (12회)")
    add(collect, "2", 7, "가상 자연인이다 (12회)")
    add(collect, "3", 21, "[자막] 가상 자연인이다 [산속 집]<재>")
    collect.commit()
    st = assign_series(collect)

    assert st.series == 1
    s = series_of(collect, "3", 21)
    assert (s.series_key, s.title) == ("title:가상자연인이다", "가상 자연인이다")
    p = collect.scalar(select(SrcProgram).where(SrcProgram.src_channel_id == "3"))
    # 다시 정리하면서 뗀 부분은 extra 에, 화질 같은 칸은 그대로
    assert p.extra == {"resolution": "HD", "rerun": True, "subtitle": "산속 집", "labels": ["자막"]}


def test_generic_title_is_split_by_channel_family(collect):
    add(collect, "1", 6, "뉴스")
    add(collect, "2", 6, "뉴스")  # 지역 방송 → 같은 계열 '가상1'
    add(collect, "4", 6, "뉴스")  # 다른 채널 → 따로
    collect.commit()
    st = assign_series(collect)

    assert st.series == st.split_generic == 2
    assert series_of(collect, "1", 6).series_key == series_of(collect, "2", 6).series_key == "ch:가상1:뉴스"
    assert series_of(collect, "4", 6).series_key == "ch:가상뉴스채널:뉴스"


def test_short_title_is_split_too():
    assert series_key("동행", "가상1") == "ch:가상1:동행"
    assert series_key("가상 인간극장", "가상1") == "title:가상인간극장"


def test_unknown_lead_label_is_kept_in_series(collect):
    add(collect, "1", 20, "[가상트롯3] 가상가수의 여정")
    add(collect, "3", 20, "가상가수의 여정")
    collect.commit()
    st = assign_series(collect)
    assert st.series == 2  # 꼬리표 뜻을 모르니 합치지 않음
    assert st.unknown_label == 1


def test_old_caption_flag_moves_to_closed_caption(collect):
    # #30 때는 자막방송 여부를 extra["subtitle"] = True 로 저장했음
    collect.add(
        SrcProgram(
            source="uplus",
            src_channel_id="1",
            start=datetime(2026, 12, 1, 9),
            raw_title="가상 아침 드라마 [두 번째 봄]",
            title="가상 아침 드라마 [두 번째 봄]",
            extra={"subtitle": True, "resolution": "HD"},
        )
    )
    collect.commit()
    assign_series(collect)
    p = collect.scalar(select(SrcProgram).where(SrcProgram.start == datetime(2026, 12, 1, 9)))
    assert p.extra == {"resolution": "HD", "closed_caption": True, "subtitle": "두 번째 봄"}


def test_assign_is_idempotent(collect):
    add(collect, "1", 7, "가상 자연인이다")
    collect.commit()
    assign_series(collect)
    assign_series(collect)
    assert collect.scalar(select(func.count()).select_from(Series)) == 1


def test_series_result_is_recorded_on_run(collect):
    from app.data.collect_db import CollectRun

    run_row = CollectRun(day="2026-12-01", counts={"programs": 1})
    collect.add(run_row)
    add(collect, "1", 7, "가상 자연인이다")
    collect.commit()
    st = assign_series(collect, run_id=run_row.id)
    assert st.unlinked == 0
    counts = collect.get(CollectRun, run_row.id).counts
    assert counts["programs"] == 1 and counts["series"]["series"] == 1
