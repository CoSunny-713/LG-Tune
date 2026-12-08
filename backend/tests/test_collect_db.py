"""수집 DB(A 내부용): 덮어쓰기, 인물 같은 사람 판단, LLM 판단 저장. 메모리 DB·가상 값만, 네트워크 없음."""

from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.data.collect_db import (
    LlmJudgment,
    Person,
    RawResponse,
    Series,
    SeriesPerson,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
    normalize_name,
    upsert,
    upsert_person,
)
from app.data.enrich.judge import Judge
from app.data.raw_store import load_raw, save_raw
from app.data.sources.fake import FakeJudgeLLM


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        yield s


def count(s, model):
    return s.scalar(select(func.count()).select_from(model))


def test_raw_same_source_and_date_is_overwritten(collect):
    save_raw(collect, "uplus", "2026-12-01", {"v": 1})
    save_raw(collect, "uplus", "2026-12-01", {"v": 2})
    save_raw(collect, "skylife", "2026-12-01", {"v": 9})
    save_raw(collect, "uplus", "2026-12-02", {"v": 3})

    assert count(collect, RawResponse) == 3
    assert load_raw(collect, "uplus", "2026-12-01") == {"v": 2}
    assert load_raw(collect, "uplus", "2026-12-09") is None


def test_raw_overwrite_updates_fetched_at(collect):
    first, second = datetime(2026, 12, 1, 4, 0), datetime(2026, 12, 2, 4, 0)
    save_raw(collect, "uplus", "2026-12-03", {"v": 1}, fetched_at=first)
    save_raw(collect, "uplus", "2026-12-03", {"v": 2}, fetched_at=second)
    row = collect.scalars(select(RawResponse)).one()
    assert (row.payload, row.fetched_at) == ({"v": 2}, second)


def test_series_upsert_by_series_key(collect):
    upsert(
        collect,
        Series,
        [{"series_key": "VCH1:가상극", "title": "가상극", "keywords": ["가상"]}],
        ["series_key"],
    )
    upsert(
        collect, Series, [{"series_key": "VCH1:가상극", "title": "가상극", "tmdb_id": 9001}], ["series_key"]
    )
    s = collect.scalars(select(Series)).one()
    assert (s.tmdb_id, s.keywords) == (9001, ["가상"])
    assert isinstance(s.updated_at, datetime)


def test_normalize_name():
    assert normalize_name("가상 배우가(가수)") == "가상배우가"
    assert normalize_name("Ga Sang") == "gasang"


def test_name_only_person_is_found_by_normalized_name(collect):
    a = upsert_person(collect, "가상배우가")
    b = upsert_person(collect, "가상 배우가")
    assert a.id == b.id
    assert (a.status, a.tmdb_id) == ("name_only", None)
    assert a.aliases == ["가상 배우가"]


def test_name_only_person_is_upgraded_when_tmdb_confirms(collect):
    upsert_person(collect, "가상배우가")
    p = upsert_person(collect, "가상배우가", tmdb_id=9001, birth="1950-01-01")
    assert count(collect, Person) == 1
    assert (p.status, p.tmdb_id, p.birth) == ("tmdb_verified", 9001, "1950-01-01")


def test_same_name_different_tmdb_ids_are_different_people(collect):
    upsert_person(collect, "가상동명", tmdb_id=9001)
    upsert_person(collect, "가상동명", tmdb_id=9002)
    upsert_person(collect, "가상동명", tmdb_id=9001, known_for=["가상극"])
    assert count(collect, Person) == 2


def test_ambiguous_status_can_be_set(collect):
    p = upsert_person(collect, "가상애매", status="ambiguous")
    assert p.status == "ambiguous"


def test_series_people_role_and_source(collect):
    upsert(collect, Series, [{"series_key": "VCH1:가상극", "title": "가상극"}], ["series_key"])
    series = collect.scalars(select(Series)).one()
    person = upsert_person(collect, "가상진행자")
    row = {"series_id": series.id, "person_id": person.id, "role": "host", "source": "schedule"}
    upsert(collect, SeriesPerson, [row], ["series_id", "person_id"])
    upsert(
        collect, SeriesPerson, [{**row, "source": "tmdb", "episode_count": 12}], ["series_id", "person_id"]
    )
    sp = collect.scalars(select(SeriesPerson)).one()
    assert (sp.role, sp.source, sp.episode_count) == ("host", "tmdb", 12)


def test_llm_judgment_is_saved_and_not_asked_again(collect):
    llm = FakeJudgeLLM()
    judge = Judge(llm, collect)
    q = {"title": "가상 마을 이야기 3회"}

    first = judge.ask("series_key", q)
    second = judge.ask("series_key", q)

    assert first is not None and second is not None
    assert second.value == "가상답"
    assert llm.calls == 1
    row = collect.scalars(select(LlmJudgment)).one()
    assert (row.kind, row.confidence, row.model) == ("series_key", 1.0, "fake")


def test_invalid_llm_answer_is_rejected_and_not_saved(collect):
    llm = FakeJudgeLLM(answer='{"value": "가상답", "confidence": 3}')  # 0~1 밖
    assert Judge(llm, collect).ask("genre", {"title": "가상"}) is None
    assert count(collect, LlmJudgment) == 0
