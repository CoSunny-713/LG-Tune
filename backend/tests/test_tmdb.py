"""TMDB 보강: 가짜 TMDB 응답(값 전부 가상)으로, 네트워크 없이."""

from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.data.collect_db import (
    Person,
    RawResponse,
    Series,
    SeriesMatch,
    SeriesPerson,
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.enrich.cast import cast_names, classify_role, fill_cast, korean_name, target_series
from app.data.enrich.tmdb_match import match_series, queries_for
from app.data.sources import SourceError
from app.data.sources.fake import FAKE_TMDB, fake_tmdb_opener
from app.data.sources.http import PoliteClient
from app.data.sources.tmdb import TmdbClient

TOKEN = "가짜토큰-절대-저장되면-안됨"


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        yield s


def client(collect, opener=None, token=TOKEN):
    opener = opener or fake_tmdb_opener()
    return TmdbClient(
        collect, PoliteClient(interval_s=0, opener=opener, sleep=lambda s: None), token=token
    ), opener


def test_token_is_sent_but_never_saved(collect):
    tmdb, opener = client(collect)
    tmdb.search_tv("가상 마을 이야기")
    assert opener.seen_headers[0]["Authorization"] == f"Bearer {TOKEN}"
    raw = collect.scalars(select(RawResponse)).one()
    assert (raw.source, raw.kind, raw.key) == ("tmdb", "search", "가상 마을 이야기")
    assert TOKEN not in str(raw.payload)


def test_cached_response_is_not_asked_again(collect):
    tmdb, opener = client(collect)
    tmdb.tv(9001)
    tmdb.tv(9001)
    assert (tmdb.requests, tmdb.cache_hits, len(opener.seen_headers)) == (1, 1, 1)


def test_empty_token_refuses(collect):
    tmdb, _ = client(collect, token="")
    with pytest.raises(SourceError, match="TMDB_API_KEY"):
        tmdb.search_tv("가상")


def test_queries_strip_prefix_season_and_subtitle():
    assert queries_for("일일드라마 가상 마을 이야기") == ["가상 마을 이야기", "일일드라마 가상 마을 이야기"]
    assert queries_for("가상 트롯쇼 4")[:2] == ["가상 트롯쇼 4", "가상 트롯쇼"]
    assert "가상 질주" in queries_for("가상 질주2 : 분노의 길")


def test_match_confident_with_network(collect):
    tmdb, _ = client(collect)
    m = match_series(tmdb, "가상 마을 이야기", ["KBS2", "KBS Story"])
    assert (m.status, m.tmdb_id) == ("confident", 9001)  # 미국 작품(9002)은 제외


def test_match_ambiguous_when_network_differs(collect):
    tmdb, _ = client(collect)
    m = match_series(tmdb, "가상 다른국", ["KBS1"])  # TMDB 방송사는 MBC
    assert m.status == "ambiguous" and "방송사" in m.reason
    assert m.candidates and m.candidates[0]["id"] == 9301


def test_match_season_number_stripped(collect):
    tmdb, _ = client(collect)
    m = match_series(tmdb, "가상 트롯쇼 4", ["TV조선3"])
    assert (m.status, m.tmdb_id, m.query) == ("confident", 9101, "가상 트롯쇼")


def test_match_conservative_without_broadcaster_and_common_title(collect):
    tmdb, _ = client(collect)
    m = match_series(tmdb, "가상극", ["가상케이블"])  # 방송사 모름 + 짧은 제목 + 같은 이름 작품 둘
    assert m.status == "ambiguous"


def test_match_none(collect):
    tmdb, _ = client(collect)
    assert match_series(tmdb, "가상 없는 프로", ["KBS1"]).status == "none"


def test_classify_role_and_korean_name():
    assert classify_role({"roles": [{"character": "MC"}]}, 10) == "host"
    assert classify_role({"total_episode_count": 6, "roles": [{"character": "가상"}]}, 10) == "regular"
    assert classify_role({"total_episode_count": 1, "roles": [{"character": "가상"}]}, 10) == "guest"
    assert classify_role({"total_episode_count": 1, "roles": []}, None) == "unknown"
    assert korean_name("Gasang Baeu", ["GB", "가상배우"]) == "가상배우"
    assert korean_name("가상진행", ["Gasang"]) == "가상진행"


@pytest.fixture
def with_series(collect):
    collect.add_all(
        [
            SrcChannel(
                source="uplus", src_id="1", number=7, name="KBS2", genre="지상파/종편", is_candidate=True
            ),
            SrcChannel(
                source="uplus", src_id="2", number=50, name="가상뉴스", genre="뉴스/경제", is_candidate=True
            ),
            Series(series_key="title:가상마을이야기", title="가상 마을 이야기"),
            Series(series_key="title:가상뉴스", title="가상 뉴스"),
        ]
    )
    collect.flush()
    drama, news = collect.scalars(select(Series).order_by(Series.id)).all()
    for d in range(1, 4):
        collect.add(
            SrcProgram(
                source="uplus",
                src_channel_id="1",
                start=datetime(2026, 12, d, 20),
                raw_title="가상 마을 이야기",
                title="가상 마을 이야기",
                genre="03",
                series_id=drama.id,
            )
        )
        collect.add(
            SrcProgram(
                source="uplus",
                src_channel_id="2",
                start=datetime(2026, 12, d, 9),
                raw_title="가상 뉴스",
                title="가상 뉴스",
                genre="12",
                series_id=news.id,
            )
        )
    collect.commit()
    return collect


def test_target_series_skips_news_and_rare(with_series):
    got = target_series(with_series, date(2026, 12, 1), date(2026, 12, 5))
    assert [(s.title, g) for s, g, _ in got] == [("가상 마을 이야기", "드라마")]


def test_fill_cast_end_to_end(with_series):
    opener = fake_tmdb_opener()
    tmdb, _ = client(with_series, opener)
    st = fill_cast(with_series, tmdb, date(2026, 12, 1), date(2026, 12, 5))

    assert (st.targets, dict(st.by_status), st.links) == (1, {"confident": 1}, 3)
    series = with_series.scalar(select(Series).where(Series.title == "가상 마을 이야기"))
    assert series.tmdb_id == 9001
    assert with_series.scalars(select(SeriesMatch)).one().status == "confident"

    roles = dict(
        with_series.execute(
            select(Person.name, SeriesPerson.role).join(SeriesPerson, SeriesPerson.person_id == Person.id)
        ).all()
    )
    assert roles == {"가상진행": "host", "가상배우": "regular", "가상손님": "guest"}
    actor = with_series.scalar(select(Person).where(Person.tmdb_id == 502))
    assert (actor.birth, actor.department, actor.status) == ("1970-02-02", "Acting", "tmdb_verified")
    assert {"Gasang Baeu", "GB"} <= set(actor.aliases)
    # 게스트는 인물 상세를 묻지 않음
    assert (
        with_series.scalar(select(RawResponse).where(RawResponse.kind == "person", RawResponse.key == "503"))
        is None
    )

    assert cast_names(with_series) == {series.id: ["가상진행", "가상배우"]}  # 진행·고정만, 회차 많은 순


def test_fill_cast_again_uses_cache(with_series):
    tmdb, _ = client(with_series)
    fill_cast(with_series, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    first = tmdb.requests
    fill_cast(with_series, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    assert tmdb.requests == first  # 다시 돌려도 새 요청 없음
    assert len(with_series.scalars(select(SeriesPerson)).all()) == 3  # 중복 없음


def test_cli_refuses_tmdb_with_fake(monkeypatch):
    from app.data import __main__ as cli

    monkeypatch.setattr(cli.settings, "profile", "dev")
    with pytest.raises(SystemExit, match="네트워크"):
        cli.check_args(cli.build_parser().parse_args(["--fake", "--tmdb"]))


def test_too_many_same_title_candidates_stay_ambiguous(collect):
    data = dict(FAKE_TMDB)
    data["search:가상 같은 이름"] = {
        "results": [{"id": 9400 + i, "name": "가상 같은 이름", "origin_country": ["KR"]} for i in range(4)]
    }
    for i in range(4):
        data[f"tv:{9400 + i}"] = {"networks": [{"name": "KBS2" if i in (0, 3) else "MBC"}]}
    tmdb, _ = client(collect, fake_tmdb_opener(data))
    m = match_series(tmdb, "가상 같은 이름", ["KBS2"])
    assert m.status == "ambiguous" and "확인하지 않은" in m.reason


def test_old_cast_is_dropped_when_match_changes(with_series):
    tmdb, _ = client(with_series)
    fill_cast(with_series, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    series = with_series.scalar(select(Series).where(Series.title == "가상 마을 이야기"))
    assert cast_names(with_series)[series.id]

    # 같은 시리즈가 다음 실행에서 '애매' 로 바뀜 (방송사가 안 맞는 채널로만 나왔다고 가정)
    data = dict(FAKE_TMDB)
    data["tv:9001"] = {"id": 9001, "networks": [{"name": "MBC"}], "number_of_episodes": 100}
    with_series.query(RawResponse).filter(RawResponse.source == "tmdb").delete()
    with_series.commit()
    tmdb2, _ = client(with_series, fake_tmdb_opener(data))
    fill_cast(with_series, tmdb2, date(2026, 12, 1), date(2026, 12, 5))

    assert series.tmdb_id is None
    assert with_series.scalars(select(SeriesPerson).where(SeriesPerson.series_id == series.id)).all() == []
    assert cast_names(with_series) == {}


def add_series(collect, title, channel_name, channel_id, number, code="08"):
    collect.add(
        SrcChannel(
            source="uplus",
            src_id=channel_id,
            number=number,
            name=channel_name,
            genre="지상파/종편",
            is_candidate=True,
        )
    )
    sr = Series(series_key=f"title:{title}", title=title)
    collect.add(sr)
    collect.flush()
    for d in range(1, 4):
        collect.add(
            SrcProgram(
                source="uplus",
                src_channel_id=channel_id,
                start=datetime(2026, 12, d, 10),
                raw_title=title,
                title=title,
                genre=code,
                series_id=sr.id,
            )
        )
    collect.commit()
    return sr


def roles_of(collect, series_id):
    return dict(
        collect.execute(
            select(Person.name, SeriesPerson.role)
            .join(SeriesPerson, SeriesPerson.person_id == Person.id)
            .where(SeriesPerson.series_id == series_id)
        ).all()
    )


def test_latest_season_decides_current_host(collect):
    sr = add_series(collect, "가상 여행 2", "KBS2", "1", 7)
    tmdb, _ = client(collect)
    st = fill_cast(collect, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    assert roles_of(collect, sr.id) == {"가상새진행": "host", "가상옛진행": "former"}
    assert st.former_people == 1
    assert cast_names(collect) == {sr.id: ["가상새진행"]}  # 지난 진행자는 진열대에서 빠짐


def test_long_running_single_season_hosts_need_check(collect):
    sr = add_series(collect, "가상 노래자랑", "KBS1", "2", 9)
    tmdb, _ = client(collect)
    st = fill_cast(collect, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    assert roles_of(collect, sr.id) == {"가상옛사회": "check", "가상지금사회": "check"}
    assert (len(st.check_series), st.check_people) == (1, 2)
    assert cast_names(collect) == {}  # 확인 필요는 진열대에 안 넣음


def test_long_running_daily_drama_keeps_regular_cast(collect):
    sr = add_series(collect, "가상 일일극", "KBS2", "3", 7, code="03")  # 드라마
    tmdb, _ = client(collect)
    fill_cast(collect, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    assert roles_of(collect, sr.id) == {"가상주연": "regular"}  # 드라마 출연진은 안 바뀜 → 확인 필요 아님


def test_empty_latest_season_falls_back_to_single_season_rule(collect):
    sr = add_series(collect, "가상 맛집", "MBC", "4", 11)
    tmdb, _ = client(collect)
    fill_cast(collect, tmdb, date(2026, 12, 1), date(2026, 12, 5))
    assert roles_of(collect, sr.id) == {"가상먹방": "check"}  # 전원 '지난 출연' 이 되지 않음


def test_empty_season_credits_are_not_cached_and_refetched(collect):
    from app.data.raw_store import load_raw, save_raw

    tmdb, opener = client(collect)
    assert tmdb.season_credits(9801, 2) == {"cast": []}
    assert load_raw(collect, "tmdb", "9801:2", kind="season_credits") is None  # 빈 응답은 저장 안 함
    tmdb.season_credits(9801, 2)
    assert len(opener.seen_headers) == 2  # 다시 물어봄

    # 예전에 저장된 빈 응답이 있어도 다시 받고, 출연진이 생겼으면 그걸 저장
    save_raw(collect, "tmdb", "9801:2", {"cast": []}, kind="season_credits")
    collect.commit()
    data = dict(FAKE_TMDB)
    data["season_credits:9801:2"] = {
        "cast": [{"id": 901, "name": "가상먹방", "roles": [{"character": "MC"}]}]
    }
    tmdb2, _ = client(collect, fake_tmdb_opener(data))
    assert tmdb2.season_credits(9801, 2)["cast"]
    assert load_raw(collect, "tmdb", "9801:2", kind="season_credits")["cast"]
