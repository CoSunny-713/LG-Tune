"""실제 편성표 스냅샷 (D68): 데이터 모양 + 샘플 위에 덮었을 때 필수 규칙(M) 위반 0 + 카테고리 ZONE 이 다 참."""

from datetime import date, datetime, timedelta
from itertools import pairwise

import pytest
from fastapi.testclient import TestClient

from app.engine import config
from app.engine.epg_snapshot import apply_snapshot, read_snapshot
from app.engine.epg_snapshot.classify import classify
from app.engine.service import plan_day
from app.models.db import LgContent, Program, init_db, make_engine, make_session_factory
from app.models.sample import load_sample

DAYS = [date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)]


@pytest.fixture(scope="module")
def data():
    return read_snapshot()


@pytest.fixture
def session(tmp_path):
    engine = make_engine(tmp_path / "e.db")
    init_db(engine)
    with make_session_factory(engine)() as s:
        load_sample(s)
        apply_snapshot(s)
        yield s


def test_snapshot_shape(data):
    chans = {c["id"] for c in data["channels"]}
    by_ch: dict[str, list] = {}
    for p in data["programs"]:
        assert p["channel_id"] in chans
        assert p["genres"][0] == p["genre"]
        assert p["genre_basis"]
        assert datetime.fromisoformat(p["start"]) < datetime.fromisoformat(p["end"])
        by_ch.setdefault(p["channel_id"], []).append(p)
    for items in by_ch.values():
        items.sort(key=lambda p: p["start"])
        for a, b in pairwise(items):
            assert a["end"] <= b["start"], f"같은 채널 겹침 {a['id']} {b['id']}"
    assert not any("방송 시간이 아닙니다" in p["title"] for p in data["programs"])
    assert all(c["source"] == "LG채널" and c["id"].startswith("lgch-") for c in data["lg_contents"])


def test_sports_channels_and_bracket_titles_kept(data):
    """스포츠 채널 5개 + 대진표처럼 '['로 시작하는 제목도 빠지지 않음."""
    chans = {c["id"] for c in data["channels"]}
    assert {"KBSN", "MBCSPORTS", "SBSSPORTS", "SPOTV", "JTBCSPORTS"} <= chans
    titles = [p["title"] for p in data["programs"]]
    assert any(t.startswith("[") and "K리그" in t for t in titles)
    assert all(t for t in titles)
    for ball in ("야구", "축구", "농구", "배구"):
        assert any(ball in p["genres"] for p in data["programs"]), ball


def test_exercise_and_sports_zones_split():
    """운동(따라 하기)과 스포츠 중계(경기)는 다른 ZONE (D69)."""
    by = {c["key"]: set(c["genres"]) for c in config.CATEGORY_ZONES}
    assert by["exercise"] == {"운동"}
    assert {"스포츠", "야구", "축구", "농구", "배구"} <= by["sports"]
    assert not by["exercise"] & by["sports"]


def test_every_category_zone_has_real_programs(data):
    for c in config.CATEGORY_ZONES:
        if not c["genres"]:
            continue  # 장르가 없는 ZONE(추억)은 프로그램 이름 표시로만 채움 → 아래 테스트
        hits = [p for p in data["programs"] if set(p["genres"]) & set(c["genres"])]
        assert len(hits) >= 20, f"{c['key']} 실제 방송이 너무 적음 ({len(hits)})"


def test_theme_zone_tags_hit_real_programs(data):
    """감성 ZONE 세부 주제(D97)가 실제 편성표 제목에 걸리는지. 추억은 이 21채널 스냅샷에선 얇다 (가요110년사·가요무대뿐)."""
    from app.engine import zone_tags

    seen = {t for p in data["programs"] for t in zone_tags.by_title(p["title"])}
    assert {"국내여행", "해외여행", "집밥", "향토음식", "옛가요"} <= seen
    for c in config.CATEGORY_ZONES:
        if c.get("facets") and not c["genres"]:
            hits = [p for p in data["programs"] if set(zone_tags.by_title(p["title"])) & set(c["facets"])]
            assert hits, f"{c['key']} 표시가 붙은 실제 방송이 하나도 없음"


@pytest.mark.parametrize(
    ("ch", "title", "genre", "tag"),
    [
        ("KBS1", "열린음악회", "예능", "가요"),
        ("KBS1", "가요무대", "트로트", "가요"),
        ("ARTE", "더 마스터피스", "클래식", None),
        ("ARTE", "클래식 온에어 슈트라우스 탄생 200주년 박쥐", "오페라", "클래식"),
        ("GUGAK", "국악무대", "국악", None),
        ("GAYOTV", "신Song 뉴스타쇼", "트로트", "가요"),  # '뉴스'에 걸리면 안 됨
        ("EBS1", "세계테마기행", "다큐", "여행"),
        ("SBS", "TV 동물농장", "교양", "자연·동물"),
        ("SENIORTV", "국가대표와 함께하는 5분 국민체조", "건강", "운동"),
        ("EBS1", "딩동댕 유치원", "어린이", None),
        ("KBSN", "[정관장:IBK기업은행] HK흥국금융 26-27 V-리그", "스포츠", "배구"),
        ("SPOTV", "[인터밀란:제노아] [오늘 경기] 26-27 세리에A", "스포츠", "축구"),
        ("KBSN", "[우리은행:하나은행] KB스타뱅킹 2026-2027 여자프로농구", "스포츠", "농구"),
        ("MBCSPORTS", "우리동네 야구대장", "스포츠", "야구"),
        ("SBSSPORTS", "휴온스 PBA 챔피언십 26-27", "스포츠", None),
    ],
)
def test_classify_examples(ch, title, genre, tag):
    g, tags, _ = classify(ch, title)
    assert g == genre
    assert (tag in tags) if tag else not tags


def test_apply_replaces_fake_programs_and_lg(session):
    titles = {p.title for p in session.query(Program).filter(Program.channel_id == "KBS1")}
    assert "새벽 뉴스" not in titles  # 샘플 가짜 방송은 빠짐
    assert session.get(Program, "ARTE-20261201-1900") is not None
    lg_channel = [c for c in session.query(LgContent) if c.source == "LG채널"]
    assert lg_channel and all(c.id.startswith("lgch-") for c in lg_channel)
    assert apply_snapshot(session)["programs"] == 0  # 두 번 넣지 않음


@pytest.mark.parametrize("day", DAYS)
@pytest.mark.parametrize("sid", ["s1", "s2", "s3"])
def test_real_epg_keeps_must_rules(session, sid, day):
    _, report = plan_day(session, sid, day)
    broken = {k: c.detail for k, c in report.must.items() if c.ok is False}
    assert not broken, broken


def test_category_zone_api_with_real_epg(tmp_path):
    from app.api.schedules import get_session, open_session
    from app.main import app

    def on_tmp():
        yield from open_session(tmp_path / "z.db", with_epg=True)

    app.dependency_overrides[get_session] = on_tmp
    try:
        c = TestClient(app)
        cats = c.get("/api/schedules/s1/zones/categories", params={"at": "2026-12-01T09:00"}).json()[
            "categories"
        ]
        assert all(z["item_count"] > 0 for z in cats), cats
        music = c.get(
            "/api/schedules/s1/zones/categories/music/schedule", params={"at": "2026-12-01T09:00"}
        ).json()["items"]
        assert music
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_zone_short_gaps_filled_by_lg_channel(tmp_path):
    """ZONE 빈 시간이 LG채널 길이(60분)보다 짧아도 관련 LG채널로 그만큼 채움 (D68)."""
    from app.api.schedules import get_session, open_session
    from app.main import app

    def on_tmp():
        yield from open_session(tmp_path / "g.db", with_epg=True)

    app.dependency_overrides[get_session] = on_tmp
    try:
        c = TestClient(app)
        items = c.get(
            "/api/schedules/s1/zones/categories/music/schedule", params={"at": "2026-12-01T13:10"}
        ).json()["items"]
        lg = [i for i in items if i["kind"] == "lg"]
        assert any(
            datetime.fromisoformat(i["end"]) - datetime.fromisoformat(i["start"]) < timedelta(minutes=60)
            for i in lg
        )
        music_lg = {"트롯챔피언", "태군노래자랑", "essential;", "SMTOWN"}
        used = {i["title"] for i in lg}
        for a, b in pairwise(items):
            gap = (datetime.fromisoformat(b["start"]) - datetime.fromisoformat(a["end"])).total_seconds() / 60
            assert gap < config.SHORT_GAP_MIN or music_lg <= used, (a["title"], b["title"], gap)
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_snapshot_leaves_db_alone_when_another_epg_is_loaded(tmp_path):
    """팀이 수집한 편성표(샘플·스냅샷에 없는 채널)가 들어 있는 DB 에는 시연용 스냅샷을 덮지 않는다."""
    from app.models.db import Channel

    engine = make_engine(tmp_path / "team.db")
    init_db(engine)
    with make_session_factory(engine)() as s:
        s.add_all(
            [Channel(id="KBS1", number=9, name="KBS1"), Channel(id="Asia UHD", number=101, name="Asia UHD")]
        )
        s.flush()
        keep = Program(
            id="KBS1-20261201-0900", channel_id="KBS1", title="팀 수집 방송", series_key="title:팀수집방송",
            genre="교양", genres=["교양"], start=datetime(2026, 12, 1, 9), end=datetime(2026, 12, 1, 10),
            cast=[], is_new=False, is_live=False,
        )  # fmt: skip
        s.add(keep)
        s.commit()
        assert apply_snapshot(s) == {"channels": 0, "programs": 0, "removed": 0, "lg_contents": 0}
        assert s.get(Program, "KBS1-20261201-0900") is not None
        assert s.get(Program, "ARTE-20261201-1900") is None
