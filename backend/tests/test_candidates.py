"""후보 채널 고르기(candidates.py): 가상 채널 이름으로 규칙 시험. 메모리 DB, 네트워크 없음."""

from datetime import datetime

import pytest
from sqlalchemy import select

from app.data import candidates as cand
from app.data.candidates import mark_candidates
from app.data.collect_db import (
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)


@pytest.fixture
def collect(monkeypatch):
    # 실제 채널 이름 대신 가상 이름으로 목록을 바꿔 끼운다
    monkeypatch.setattr(cand, "ADULT_CHANNELS", {"가상성인"})
    monkeypatch.setattr(cand, "RELIGION_CHANNELS", {"가상종교"})
    monkeypatch.setattr(cand, "KEEP_CHANNELS", {"가상EBS+1"})
    monkeypatch.setattr(cand, "SEOUL_BY_NUMBER", {9: "가상1"})
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        rows = [
            ("1", 9, "가상1", "지상파/종편"),
            ("2", 9, "대전 가상1", "지상파/종편"),  # 지역 방송
            ("3", 9, "가상지역민방", "지상파/종편"),  # 이름이 달라도 같은 번호면 지역
            ("4", 30, "가상쇼핑", "홈쇼핑"),
            ("5", 40, "가상종교", "공공/종교"),
            ("6", 41, "가상국회", "공공/종교"),  # 공공 채널은 남김
            ("7", 50, "가상키즈", "어린이/교육"),
            ("8", 51, "가상EBS+1", "어린이/교육"),  # 예외 목록
            ("9", 60, "가상성인", "영화"),
            ("10", 61, "가상성인2", ""),  # 장르 없음 = U+ 성인 분류
            ("11", 70, "가상빈채널", "여성/오락"),  # 편성 없음
            ("12", 80, "가상영화", "영화"),
            ("13", 81, "가상영화", "영화"),  # 같은 이름 중복 → ID 작은 12 만
        ]
        for src_id, no, name, genre in rows:
            s.add(SrcChannel(source="uplus", src_id=src_id, number=no, name=name, genre=genre))
            if name != "가상빈채널":
                s.add(
                    SrcProgram(
                        source="uplus",
                        src_channel_id=src_id,
                        start=datetime(2026, 12, 1, 6),
                        raw_title="가상",
                        title="가상",
                    )
                )
        s.commit()
        yield s


def candidates_of(s):
    return sorted(c.name for c in s.scalars(select(SrcChannel).where(SrcChannel.is_candidate.is_(True))))


def test_candidate_rules(collect):
    st = mark_candidates(collect)
    assert candidates_of(collect) == ["가상1", "가상EBS+1", "가상국회", "가상영화"]
    assert st.candidates == 4
    assert st.excluded == {
        "지역 방송": 2,
        "장르: 홈쇼핑": 1,
        "종교": 1,
        "장르: 어린이/교육": 1,
        "성인": 1,
        "장르 없음(성인 분류)": 1,
        "편성 없음": 1,
        "같은 이름 중복": 1,
    }
    kept = collect.scalar(
        select(SrcChannel).where(SrcChannel.name == "가상영화", SrcChannel.is_candidate.is_(True))
    )
    assert kept.src_id == "12"


def test_mark_candidates_is_idempotent(collect):
    a = mark_candidates(collect)
    b = mark_candidates(collect)
    assert (a.candidates, a.excluded) == (b.candidates, b.excluded)


def test_real_lists_cover_decisions():
    # 이슈 #31 결정이 목록에 들어 있는지 (실제 채널 이름 목록 자체를 확인)
    assert "홈쇼핑" in cand.EXCLUDE_GENRES and "어린이/교육" in cand.EXCLUDE_GENRES
    assert "공공/종교" not in cand.EXCLUDE_GENRES
    assert {"EBS+1", "EBS+2"} <= cand.KEEP_CHANNELS
    assert cand.SEOUL_BY_NUMBER == {5: "SBS", 7: "KBS2", 9: "KBS1", 11: "MBC"}


def test_promo_channels_are_excluded():
    class Ch:
        def __init__(self, name):
            self.name, self.genre, self.number = name, "여성/오락", 380

    assert cand.exclude_reason(Ch("가상 월정액"), True) == "홍보·VOD 안내"
    assert cand.exclude_reason(Ch("U+tv 라이브"), True) == "홍보·VOD 안내"
    assert cand.exclude_reason(Ch("가상 오락"), True) == ""
