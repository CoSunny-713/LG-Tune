"""ZONE 기능 (12/9): 회차 정보·가고 싶은 곳 지도·레시피·최애 모음·공연·팬 캘린더·운동. 네트워크 없음 (가짜 어댑터)."""

import json
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.schedules import get_session, open_session
from app.data.enrich.budget import PaidLlmDisabled
from app.data.enrich.llm import SearchResult, Source
from app.main import app
from app.models.db import WatchLog
from app.zone import adapters, episode, features
from app.zone.models import ZoneEpisode, ZonePlace

DAY = date(2026, 12, 1)
D = DAY.isoformat()
BAPSANG_RE = "MBC-20261201-1000"  # 시골 밥상 (재) — 시연 샘플 있음
BAPSANG = "MBC-20261201-1730"
KIHAENG = "EBS1-20261201-1100"  # 한국 기행 — 장소만 (명소·시장)
HISTORY = "TVC-20261201-1530"  # 역사 이야기 — 유적·전시
WORLD = "EBS1-20261201-0500"  # 세계 테마 여행 — 여행이지만 샘플 없음
NEWS = "KBS1-20261201-0500"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "f.db"
    next(open_session(path)).close()  # 빈 DB → 팀 샘플
    features.reset_caches()
    return path


@pytest.fixture
def session(db):
    s = next(open_session(db))
    yield s
    s.close()


@pytest.fixture
def client(db):
    app.dependency_overrides[get_session] = lambda: (yield from open_session(db))
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def url(path, sid="s1"):
    return f"/api/zones/{sid}/features/{path}"


def test_where_finds_sample_once_per_episode(client, session):
    """회차당 한 번만 찾고(재방송도 같은 회차) 출처 있는 이름만. 가짜는 시연 샘플 → sample=true."""
    r = client.get(url("where"), params={"program_id": BAPSANG_RE}).json()
    assert r["status"] == "found" and r["sample"] and r["title"] == "시골 밥상"
    assert [p["name"] for p in r["places"]] == ["평창 오일장"] and r["places"][0]["lat"] == pytest.approx(
        37.37, 0.01
    )
    assert {d["name"] for d in r["dishes"]} == {"곤드레 나물밥", "감자 옹심이"}
    assert r["say"].startswith("‘평창 오일장’이 나왔어요")
    again = client.get(url("where", "s2"), params={"program_id": BAPSANG}).json()  # 다른 어르신·본방
    assert again["places"] == r["places"]
    assert session.scalar(select(func.count()).select_from(ZoneEpisode)) == 1


def test_where_no_info_is_said_not_invented(client):
    r = client.get(url("where"), params={"program_id": WORLD}).json()
    assert r["status"] == "none" and r["places"] == [] and r["dishes"] == []
    # 12/10 '저게 뭐야?': 곳·음식은 없어도 무슨 방송인지(편성표 사실만)는 답함
    assert r["about"]["channel"] and r["say"].startswith(
        f"지금 보시는 건 {r['about']['channel']} ‘{r['title']}’"
    )
    assert r["say"].endswith("오늘 나온 곳·음식은 방송 정보에 없어요.")
    n = client.get(url("where"), params={"program_id": NEWS}).json()
    assert n["status"] == "not_topic" and n["places"] == [] and "방송 정보에 없어요" not in n["say"]
    assert n["say"].startswith("지금 보시는 건") and n["about"]["end"][2] == ":"
    assert client.get(url("where"), params={"program_id": "없음"}).status_code == 404
    assert client.get(url("where", "nobody"), params={"program_id": NEWS}).status_code == 404


def test_culture_note_only_heritage_and_exhibits(client):
    r = client.get(url("culture-note"), params={"program_id": HISTORY}).json()
    assert (
        r["status"] == "found" and {p["kind"] for p in r["places"]} == {"유적", "전시"} and r["dishes"] == []
    )
    k = client.get(url("culture-note"), params={"program_id": KIHAENG}).json()
    assert k["status"] == "none"  # 명소·시장만 나온 회차


def test_places_map_save_share_delete(client):
    a = client.post(url("places"), json={"name": "여수 오동도", "program_id": KIHAENG})
    assert a.status_code == 201
    p = a.json()
    assert p["region"] == "전남 여수" and p["lat"] and p["program_title"] == "한국 기행" and p["sample"]
    assert client.post(url("places"), json={"name": "여수 오동도"}).json()["id"] == p["id"]  # 같은 곳 두 번 X
    b = client.post(url("places"), json={"name": "어딘가", "region": "충남 공주"}).json()
    assert b["lat"] == pytest.approx(36.45, 0.01) and b["program_title"] == ""
    lst = client.get(url("places")).json()
    assert [x["name"] for x in lst["places"]] == ["여수 오동도", "어딘가"]
    assert lst["share_text"].startswith("[가고 싶은 곳]") and "한국 기행에서" in lst["share_text"]
    assert client.delete(url(f"places/{p['id']}", "s2")).status_code == 404  # 남의 장소
    assert client.delete(url(f"places/{p['id']}")).status_code == 204
    assert [x["name"] for x in client.get(url("places")).json()["places"]] == ["어딘가"]
    assert client.post(url("places"), json={"name": "  "}).status_code == 422


def test_prefs_and_recipe_by_household_size(client):
    p = client.put(
        url("prefs"), json={"teams": [" LG ", "LG", ""], "artists": ["송미란"], "servings": 4}
    ).json()
    assert p == {"teams": ["LG"], "artists": ["송미란"], "servings": 4}
    r = client.post(url("recipe"), json={"dish": "곤드레 나물밥", "program_id": BAPSANG}).json()
    assert r["servings"] == 4 and r["label"].startswith("일반 요리법") and r["steps"]
    assert r["share_text"].startswith("[장보기] 곤드레 나물밥 4인분") and r["recipe_url"] == ""
    assert client.post(url("recipe"), json={"dish": "된장찌개", "servings": 2}).json()["servings"] == 2
    assert client.put(url("prefs"), json={"servings": 0}).status_code == 422


def test_favorites_from_logs_and_artists(client, session):
    for d in range(1, 5):
        session.add(
            WatchLog(
                senior_id="s1",
                channel_id="TVC",
                series_key="tvc-star",
                genre="트로트",
                genres=["트로트"],
                started_at=datetime(2026, 12, 1, 21) - timedelta(days=d),
                watched_min=60,
                how_started="chosen",
            )
        )
    session.commit()
    r = client.get(url("favorites"), params={"date": D}).json()
    star = next(x for x in r["items"] if x["series_key"] == "tvc-star")
    assert star["reason"] == "요즘 자주 보신 방송" and star["airings"]
    assert "최애 방송" in r["say"] and "%" not in r["say"]


def test_outing_plan_orders_saved_places_by_distance(client, session):
    """12/10 사용자: 나들이 계획을 대신 짜 줌. 담아 둔 곳을 지역으로 묶어 가까운 순서로 3곳까지.

    여는 시간·걸리는 시간은 자료가 없어 만들지 않고, 거리는 좌표로 계산한 직선거리만."""
    r = client.get(url("outing")).json()
    assert r["stops"] == [] and "담아 주세요" in r["say"] and r["share_text"] == ""

    def add(name, region, lat, lng, title="동네 한 바퀴"):
        session.add(
            ZonePlace(senior_id="s1", name=name, region=region, lat=lat, lng=lng, program_title=title)
        )
        session.commit()

    add("여수 수산시장", "전남 여수", 34.7380, 127.7370)
    add("오동도", "전남 여수", 34.7440, 127.7660)
    add("여수 낭만포차 거리", "전남 여수", 34.7390, 127.7420)
    add("향일암", "전남 여수", 34.5920, 127.8020)
    add("이름만 아는 곳", "전남 여수", None, None, "")
    add("전주 한옥마을", "전북 전주", 35.8150, 127.1530)
    r = client.get(url("outing"), params={"region": "전남 여수"}).json()
    assert [s["name"] for s in r["stops"]] == [
        "여수 수산시장",
        "여수 낭만포차 거리",
        "오동도",
    ]  # 가까운 곳부터
    assert r["stops"][0]["from_prev_km"] is None and 0.3 < r["stops"][1]["from_prev_km"] < 0.7
    assert r["later"] == ["향일암", "이름만 아는 곳"] and r["regions"] == ["전남 여수", "전북 전주"]
    assert (
        r["stops"][2]["map_url"].startswith("https://map.kakao.com/link/to/")
        and "127.76600" in r["stops"][2]["map_url"]
    )
    assert "[나들이 계획] 전남 여수" in r["share_text"] and "직선거리 약" in r["share_text"]
    assert "다음에 갈 곳: 향일암" in r["share_text"] and "확인해 주세요" in r["share_text"]
    assert not any(w in r["share_text"] + " ".join(r["tips"]) for w in ("분 걸", "시간 걸", "입장료"))
    assert "3곳" in r["say"] and "내 폰으로" in r["say"]
    # 12/11 화면용 날짜별 묶음: 첫날 = stops, 미룬 곳은 둘째 날 (보내는 글은 '다음에 갈 곳' 한 줄 그대로)
    assert r["days"][0] == r["stops"] and [s["name"] for s in r["days"][1]] == ["향일암", "이름만 아는 곳"]
    assert r["days"][1][0]["order"] == 1 and r["days"][1][0]["from_prev_km"] is None
    assert r["days"][1][1]["from_prev_km"] is None  # 좌표 없는 곳은 거리를 말하지 않음
    # 시연 샘플 좌표(시군청 근처 대략값)는 그 곳 위치가 아님 → 거리 안 말하고 지도는 이름 검색으로
    la, lo = features.SAMPLES["regions"]["전남 여수"]
    add("돌산공원", "전남 순천", la, lo)
    add("순천만", "전남 순천", 34.8850, 127.5090)
    r2 = client.get(url("outing"), params={"region": "전남 순천"}).json()
    assert r2["stops"][1]["from_prev_km"] is None and "직선거리" not in r2["share_text"]
    assert r2["stops"][0]["map_url"].startswith("https://map.kakao.com/link/search/")
    session.query(ZonePlace).filter(ZonePlace.region == "전남 순천").delete()
    session.commit()
    # 지역을 안 주면 가장 최근에 담은 곳의 지역
    assert client.get(url("outing")).json()["region"] == "전북 전주"


def test_outing_abroad_says_premium_instead_of_shops(client, session):
    """12/11 사용자: 해외 맛집(Google Places)은 유료라 지금은 안 부르고 '프리미엄 준비 중' 한 줄. 가게를 지어내지 않음."""
    session.add(ZonePlace(senior_id="s1", name="로마", region="이탈리아", lat=41.9, lng=12.5))
    session.add(ZonePlace(senior_id="s1", name="후쿠오카", region="일본 규슈"))
    session.add(ZonePlace(senior_id="s1", name="통영", region="경남 통영"))
    session.commit()
    r = client.get(url("outing"), params={"region": "이탈리아"}).json()
    assert r["stops"][0]["eats"] == [] and "프리미엄" in r["stops"][0]["eats_note"]
    r = client.get(url("outing"), params={"region": "일본 규슈"}).json()
    assert "프리미엄" in r["stops"][0]["eats_note"]
    r = client.get(url("outing"), params={"region": "경남 통영"}).json()
    assert r["stops"][0]["eats_note"] == ""  # 국내는 받아 둔 TourAPI 자료가 있으면 그걸, 없으면 아무 말 안 함


@pytest.fixture(autouse=True)
def _no_snapshot(monkeypatch, tmp_path):
    """저장소에 받아 둔 KOPIS 일정(concerts_snapshot.json)이 바뀌어도 시험 결과가 안 바뀌게 빈 파일로."""
    empty = adapters.SnapshotConcerts(tmp_path / "none.json")
    monkeypatch.setattr(features, "snapshot_concerts", lambda: empty)
    monkeypatch.setattr(features.env, "demo_artist", "")


def test_concerts_always_show_a_date_for_demo(client):
    """12/14 사용자: 시연에서 '없어요'가 아니라 '이때 공연 있어요'. 안 고르면 기본 가수, 실제 일정이 없으면 샘플(표시 남김)."""
    r = client.get(url("concerts"), params={"date": D}).json()
    assert r["picked"] is False and r["artists"] == ["임영웅"] and len(r["concerts"]) == 1
    assert r["sample"] and r["source"] == "sample" and r["credit"] == ""
    assert "12월 12일 토요일에 있어요" in r["say"] and "없" not in r["say"]  # D=12/1(화) → 다음 주 토요일
    assert r["concerts"][0]["sellers"] == []  # 예매처는 지어내지 않음
    client.put(url("prefs"), json={"artists": ["별의 노래"]})
    r = client.get(url("concerts"), params={"date": D}).json()
    assert r["picked"] and r["sample"] and r["concerts"][0]["title"] == "별의 노래 콘서트"
    assert "내 폰으로" in r["say"] and "카카오톡" not in r["say"]  # 12/10: 보내기 = LG 버디로 내 폰에
    assert r["share_text"].startswith("[공연] 별의 노래 콘서트")


def test_concerts_use_saved_kopis_snapshot_before_sample(client, monkeypatch, tmp_path):
    p = tmp_path / "snap.json"
    show = {"id": "PF9", "title": "2026 송가인 콘서트", "venue": "세종문화회관", "area": "서울",
            "start": "2026.12.05", "end": "2026.12.06", "cast": "송가인",
            "sellers": [{"name": "예매처A", "url": "https://a"}]}  # fmt: skip
    old = {**show, "id": "PF8", "start": "2026.11.01", "end": "2026.11.02"}
    p.write_text(json.dumps({"fetched": "2026-11-30", "artists": {"장윤정": [old], "송가인": [show]}}))
    snap = adapters.SnapshotConcerts(p)
    monkeypatch.setattr(features, "snapshot_concerts", lambda: snap)
    monkeypatch.setattr(features, "concert_today", lambda: DAY)
    assert snap.artists(date.fromisoformat(D), 31) == ["송가인"]  # 지난 공연만 있는 분은 뺌
    r = client.get(url("concerts"), params={"date": D}).json()
    assert r["artists"] == ["송가인"] and r["source"] == "snapshot" and not r["sample"]
    assert "2026-11-30 받아 둔 일정" in r["credit"] and "12월 5일 토요일에 있어요" in r["say"]
    fav = client.get(url("favorites"), params={"date": D}).json()
    assert fav["people"][0] == "송가인"
    client.put(url("prefs"), json={"artists": ["장윤정"]})  # 받아 둔 일정에 없음 → 샘플
    r = client.get(url("concerts"), params={"date": D}).json()
    assert r["source"] == "sample" and r["concerts"][0]["title"] == "장윤정 콘서트"


def test_demo_concert_date_stays_in_window():
    demo = adapters.DemoConcerts()
    sat = demo.search("가수", date(2026, 12, 14), 31)[0]  # 월요일 → 그 주 토요일 (5일 뒤)
    assert (sat.start, sat.end) == ("2026.12.19", "2026.12.20")
    assert demo.search("가수", date(2026, 12, 18), 31)[0].start == "2026.12.26"  # 금요일 → 다음 주
    assert demo.search("가수", date(2026, 12, 18), 3)[0].start == "2026.12.19"  # 짧은 기간 안
    assert demo.search("", date(2026, 12, 18), 31) == []


def test_kopis_snapshot_fetch_keeps_only_singers_with_shows():
    from app.zone import kopis_snapshot

    k = adapters.KopisConcerts.__new__(adapters.KopisConcerts)
    k.key = "KEY"
    k.open = lambda u, *_: (
        DETAIL_XML if "/pblprfr/PF1" in u else (LIST_XML if "%EC%86%A1%EB%AF%B8%EB%9E%80" in u else b"<dbs/>")
    )
    snap = kopis_snapshot.fetch(DAY, 62, ("김가수", "송미란"), k)
    assert list(snap["artists"]) == ["송미란"] and snap["artists"]["송미란"][0]["id"] == "PF1"
    assert "KEY" not in json.dumps(snap)


def test_fan_calendar_shows_only_real_matches_from_now(client, session):
    """팬 캘린더(12/10): 제목 앞 '[팀:팀]' 인 이번 시즌 경기 방송만, 지금(at) 뒤 것만, 같은 경기 재방은 한 번.

    전엔 스포츠 방송 전부를 '경기'로 세고 0시 것부터 보여 줘서 시각이 전부 0:00, 하이라이트가 '다음 경기'로 떴다."""
    g = client.get(url("fan-calendar"), params={"date": D}).json()
    assert (
        g["games"] == [] and "경기" in g["say"]
    )  # 팀 샘플엔 '스포츠 하이라이트'·'스포츠 매거진'뿐 = 경기 아님
    live = "[LG:정관장] (생)2026-2027 KCC 프로농구"
    _add(session, "g-past", "[DB:SK] 2026-2027 KCC 프로농구", 9, genre="스포츠")
    _add(session, "g-live", live, 19, genre="스포츠")
    _add(session, "g-high", "[LG:정관장] 26-27 KBL 하이라이트", 23, genre="스포츠")
    _add(session, "g-old", "[김가영:김민영] 2024-2025 NH농협카드 LPBA 챔피언십", 20, genre="스포츠")
    _add(session, "g-show", "프로 VS 아마9 SURVIVAL", 20, genre="스포츠")
    _add(session, "g-wkbl", "[BNK 썸:삼성생명] KB스타뱅킹 2026-2027 여자프로농구", 22, genre="스포츠")
    _add(session, "g-next", "[KCC:삼성] 2026-2027 KCC 프로농구", 14, genre="스포츠", day=2)
    _add(session, "g-rerun", "[KCC:삼성] 2026-2027 KCC 프로농구", 9, genre="스포츠", day=3)
    _add(session, "g-baduk", "[신진서vs강유택] 제49기 SG배 한국일보 명인전", 10, genre="스포츠", day=2)
    g = client.get(url("fan-calendar"), params={"date": D, "at": f"{D}T13:30:00"}).json()
    assert [x["program_id"] for x in g["games"]] == ["g-live", "g-wkbl", "g-baduk", "g-next"]
    first = g["games"][0]
    assert (
        first["sides"] == ["LG", "정관장"] and first["live"] and first["league"] == "2026-2027 KCC 프로농구"
    )
    assert first["start"] == f"{D}T19:00:00" and g["games"][2]["sides"] == ["신진서", "강유택"]
    assert g["say"].startswith("다음 경기 방송은 12월 1일 19시 00분 ‘LG 대 정관장’")
    on = client.get(url("fan-calendar"), params={"date": D, "at": f"{D}T19:10:00"}).json()
    assert on["games"][0]["program_id"] == "g-live" and on["say"].startswith("지금 ‘LG 대 정관장’")
    client.put(
        url("prefs"), json={"teams": ["삼성"]}
    )  # 팀 이름은 대진 칸과 똑같을 때만 — '삼성생명'은 다른 팀
    g = client.get(url("fan-calendar"), params={"date": D, "at": f"{D}T13:30:00"}).json()
    assert [(x["program_id"], x["team"]) for x in g["games"]] == [("g-next", "삼성")]
    client.put(url("prefs"), json={"teams": ["없는팀"]})
    g = client.get(url("fan-calendar"), params={"date": D}).json()
    assert g["games"] == [] and "없는팀" in g["say"]


def test_exercise_tells_only_what_is_still_ahead(client, session):
    """운동(12/10): 지금(at) 뒤 방송만. 전엔 오후에도 '아침 6시에 틀어 드릴게요'라고 했다."""
    session.add(
        WatchLog(
            senior_id="s1",
            channel_id="EBS1",
            series_key="ebs-exercise",
            genre="건강",
            genres=["건강", "운동"],
            started_at=datetime(2026, 11, 30, 6),
            watched_min=20,
            how_started="chosen",
        )
    )
    session.commit()
    e = client.get(url("exercise"), params={"date": D}).json()
    assert e["slots"][0]["title"] == "어르신 체조" and e["slots"][0]["when"] == "morning"
    assert "6시 00분" in e["say"] and "틀어 드릴게요" not in e["say"]  # 자동으로 틀지 않으니 약속하지 않음
    assert "1일, 20분" in e["say"]
    first = datetime.fromisoformat(e["slots"][0]["start"])
    now = client.get(
        url("exercise"), params={"date": D, "at": (first + timedelta(minutes=5)).isoformat()}
    ).json()
    assert now["slots"][0]["program_id"] == e["slots"][0]["program_id"] and now["say"].startswith("지금 ")
    last = max(datetime.fromisoformat(x["end"]) for x in e["slots"])
    done = client.get(url("exercise"), params={"date": D, "at": last.isoformat()}).json()
    assert done["slots"] == [] and done["say"].startswith("오늘 운동 방송은 끝났어요")
    assert all(datetime.fromisoformat(x["end"]) > datetime(2026, 12, 1, 13, 30) for x in client.get(
        url("exercise"), params={"date": D, "at": f"{D}T13:30:00"}
    ).json()["slots"])  # fmt: skip


def test_favorites_first_open_and_people_from_schedule(client, session):
    """최애(12/10): 기록이 없어도 빈 화면이 아니라 오늘 남은 추억 방송. 고를 이름은 편성표 출연자 칸에 있는 이름만."""
    _add(session, "m-1", "가요무대", 15, cast=["김가수", "Lee Singer"], genre="음악")
    _add(session, "m-2", "가요무대", 21, cast=["김가수"], genre="음악")
    _add(session, "m-0", "전원일기", 8, cast=["박배우"], genre="드라마")
    r = client.get(url("favorites", "s2"), params={"date": D, "at": f"{D}T13:30:00"}).json()
    assert r["items"] and all(it["reason"] == "오늘 하는 추억 방송" for it in r["items"])
    assert 1 <= len(r["items"]) <= 3 and "전원일기" not in [it["title"] for it in r["items"]]  # 8시 것은 끝남
    assert all(a["start"][:10] == D and a["start"] > f"{D}T11:30" for it in r["items"] for a in it["airings"])
    assert r["say"].startswith("아직 자주 보신 방송이 없어서")
    # 12/14: 고를 보기 = 공연 일정을 보여 줄 수 있는 분 (KOPIS 를 안 켰으면 출연자 칸 이름이 아니라 시연 가수 후보)
    assert r["people"] == ["임영웅", "송가인", "이찬원"]
    client.put(url("prefs", "s2"), json={"artists": ["김가수"]})
    r = client.get(url("favorites", "s2"), params={"date": D, "at": f"{D}T13:30:00"}).json()
    assert r["items"][0]["title"] == "가요무대" and r["items"][0]["reason"] == "좋아하는 김가수 나옴"
    assert [a["program_id"] for a in r["items"][0]["airings"]] == ["m-1", "m-2"]
    assert len(r["items"]) == 3 and {it["reason"] for it in r["items"][1:]} == {
        "오늘 하는 추억 방송"
    }  # 빈 칸 채움
    c = client.get(url("concerts", "s2"), params={"date": D}).json()  # 실제 일정 없음 → 샘플, '없어요' 안 함
    assert c["sample"] and c["concerts"][0]["cast"] == "김가수" and "없어요" not in c["say"]


def test_collect_day_skips_done(session):
    ai = adapters.FakeAI()
    first = episode.collect(session, DAY, ai=ai)
    assert first["targets"] >= 5 and first["found"] >= 4 and first["error"] == 0
    calls = ai.calls
    assert episode.collect(session, DAY, ai=ai)["targets"] == 0 and ai.calls == calls


class StubLLM:
    def __init__(self, result, answer):
        self.result, self.answer = result, answer

    def search(self, prompt):
        return self.result

    def ask_json(self, prompt, schema):
        return json.dumps(self.answer, ensure_ascii=False)


def test_claude_keeps_only_names_backed_by_sources():
    """AI 가 검색 결과에 없는 장소를 덧붙여도 버림 (출처 문장에 이름이 있어야 저장)."""
    res = SearchResult(
        "이번 회는 여수 오동도를 찾았다.",
        [Source("https://example.kr/ep", "회차 소개")],
        [("이번 회는 여수 오동도를 찾았다.", [0])],
    )
    answer = {
        "matched": True,
        "places": [
            {"name": "여수 오동도", "region": "전남 여수", "kind": "명소", "note": ""},
            {"name": "지어낸 식당", "region": "전남 여수", "kind": "식당", "note": ""},
        ],
        "dishes": [{"name": "지어낸 요리", "recipe_url": ""}],
    }
    ai = adapters.ClaudeAI.__new__(adapters.ClaudeAI)
    ai.gate, ai.llm, ai.name = adapters.ZoneGate(1.0), StubLLM(res, answer), "claude:test"
    got = ai.find_episode("한국 기행", "EBS1", D, ["travel"])
    assert [p["name"] for p in got.places] == ["여수 오동도"] and got.dishes == []
    assert got.places[0]["sources"] == [{"url": "https://example.kr/ep", "title": "회차 소개"}]
    nothing = SearchResult("못 찾았어요.", [], [])
    ai.llm = StubLLM(nothing, answer)
    assert not ai.find_episode("한국 기행", "EBS1", D, ["travel"]).matched


def test_gate_needs_paid_switch_and_cap(monkeypatch):
    gate = adapters.ZoneGate(0.05)
    monkeypatch.setattr(adapters.settings, "allow_paid_llm", False)
    with pytest.raises(PaidLlmDisabled):
        gate.before(0.01)
    monkeypatch.setattr(adapters.settings, "allow_paid_llm", True)
    gate.before(0.04)
    with pytest.raises(adapters.CostCap):
        gate.before(0.06)


LIST_XML = b"""<dbs><db><mt20id>PF1</mt20id><prfnm>x</prfnm></db></dbs>"""
DETAIL_XML = """<dbs><db><mt20id>PF1</mt20id><prfnm>송미란 콘서트</prfnm><poster>http://www.kopis.or.kr/upload/pfmPoster/PF1.gif</poster><prfpdfrom>2026.12.20</prfpdfrom>
<prfpdto>2026.12.20</prfpdto><fcltynm>시민회관</fcltynm><area>대구</area><prfcast>송미란</prfcast>
<dtguidance>토요일(15:00)</dtguidance><pcseguidance>전석 50,000원</pcseguidance>
<relates><relate><relatenm>예매처A</relatenm><relateurl>https://ticket.example/1</relateurl></relate></relates>
</db></dbs>""".encode()


def test_kopis_reads_list_then_detail_with_sellers():
    k = adapters.KopisConcerts.__new__(adapters.KopisConcerts)
    seen = []

    def opener(u, headers, timeout):
        seen.append(u)
        return DETAIL_XML if "/pblprfr/PF1" in u else LIST_XML

    k.key, k.open = "KEY", opener
    got = k.search("송미란", DAY, 40)
    assert got[0].title == "송미란 콘서트" and got[0].sellers == [
        {"name": "예매처A", "url": "https://ticket.example/1"}
    ]
    assert "eddate=20261231" in seen[0] and "shprfnm=" in seen[0]  # 기간 최대 31일
    assert got[0].poster.endswith("PF1.gif")  # 공연 카드 포스터


@pytest.mark.parametrize(
    "old,new",
    [
        ("2026.12.20", "2026.11.30"),
        ("2026.12.20", "2027.01.01"),
        ("2026.12.20", "2026.11.31"),
        ("<prfpdto>2026.12.20", "<prfpdto>2026.12.19"),
        ("<prfpdto>2026.12.20", "<prfpdto>"),
        ("<db>", "<db><prfstate>공연완료</prfstate>"),
        ("<db>", "<db><prfstate>취소</prfstate>"),
        ("<db>", "<db><prfstate>연기</prfstate>"),
        ("시민회관", ""),
        ("송미란", "김송미란"),
    ],
)
def test_kopis_rejects_unconfirmed_schedule(old, new):
    k = adapters.KopisConcerts.__new__(adapters.KopisConcerts)
    bad = DETAIL_XML.decode().replace(old, new).encode()
    k.key, k.open = "KEY", lambda u, *_: bad if "/pblprfr/PF1" in u else LIST_XML
    assert not k.search("송미란", DAY, 31)


def test_kopis_mismatched_id_or_missing_key_is_not_a_sample():
    k = adapters.KopisConcerts.__new__(adapters.KopisConcerts)
    k.key, k.open = "", lambda *_: pytest.fail("키 없이 조회")
    with pytest.raises(adapters.SourceError):
        k.search("송미란", DAY, 31)
    k.key, k.open = (
        "KEY",
        lambda u, *_: DETAIL_XML.replace(b"PF1", b"PF2") if "/pblprfr/PF1" in u else LIST_XML,
    )
    with pytest.raises(adapters.SourceError):
        k.search("송미란", DAY, 31)


def test_kopis_partial_outage_and_ongoing_show():
    k = adapters.KopisConcerts.__new__(adapters.KopisConcerts)

    def opener(url, *_):
        if "/pblprfr/PF0" in url:
            raise TimeoutError
        if "/pblprfr/PF1" in url:
            return DETAIL_XML.replace(b"2026.12.20", b"2026.11.30", 1)
        return LIST_XML.replace(b"<dbs>", b"<dbs><db><mt20id>PF0</mt20id></db>")

    k.key, k.open = "KEY", opener
    assert [c.id for c in k.search("송미란", DAY, 31)] == ["PF1"]


def test_kopis_first_choices_match_concerts_without_changing_preferences(client, session, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    _add(session, "m-show", "가요무대", 15, cast=["김가수", "나가수", "다가수", "송미란"], genre="음악")
    k = adapters.KopisConcerts.__new__(adapters.KopisConcerts)
    seen = []

    def opener(u, *_):
        if "/pblprfr/PF1" in u:
            return DETAIL_XML
        qs = parse_qs(urlsplit(u).query)
        seen.append(qs["shprfnm"][0])
        assert qs["stdate"] == ["20261213"] and qs["eddate"] == ["20270112"]
        if qs["shprfnm"] == ["김가수"]:
            raise TimeoutError
        return LIST_XML if qs["shprfnm"] == ["송미란"] else b"<dbs/>"

    k.key, k.open = "KEY", opener
    monkeypatch.setattr(features, "make_concerts", lambda: k)
    monkeypatch.setattr(features, "concert_today", lambda: date(2026, 12, 13))
    r = client.get(url("favorites", "s2"), params={"date": D}).json()
    assert r["people"] == ["송미란", "임영웅", "송가인"]  # KOPIS 확인 출연자 먼저
    assert client.get(url("prefs", "s2")).json()["artists"] == []
    client.put(url("prefs", "s2"), json={"artists": ["송미란"]})
    con = client.get(url("concerts", "s2")).json()
    assert [c["id"] for c in con["concerts"]] == ["PF1"]
    assert "송미란 콘서트" in con["share_text"] and "KOPIS" in con["credit"]
    assert seen.count("송미란") == 1
    client.put(url("prefs", "s2"), json={"artists": ["김가수"]})
    err = client.get(url("concerts", "s2")).json()  # KOPIS 실패 → 샘플로 채우되 표시
    assert err["sample"] and err["source"] == "sample" and "없어요" not in err["say"]


def test_who_falls_back_to_first_senior_for_demo_screen(client):
    assert client.get(url("who")).json() == {"senior_id": "s1", "name": "김영숙", "asked": "s1", "same": True}
    r = client.get(url("who", "demo1")).json()  # 확인 화면은 demo1 로 부름 → DB 첫 어르신
    assert r["senior_id"] == "s1" and r["same"] is False


def test_where_by_title_for_screen_examples(client, session):
    """확인 화면 예시 방송은 편성표에 없음 → 이름+주제로 부르고, 받은 id 로 저장·레시피까지 이어짐."""
    r = client.get(url("where"), params={"title": "동네 한 바퀴", "theme": "travel", "date": D}).json()
    assert r["status"] == "found" and r["sample"] is True
    assert r["program_id"] == f"title:travel:{D}:동네 한 바퀴"
    assert [p["name"] for p in r["places"]] == ["여수 낭만포차 거리", "오동도"]
    assert r["places"][0]["lat"] is not None
    saved = client.post(url("places"), json={"name": "오동도", "program_id": r["program_id"]}).json()
    assert saved["program_title"] == "동네 한 바퀴" and saved["sample"] is True and saved["lat"] is not None
    share = client.get(url("places")).json()["share_text"]
    assert "오동도 (전남 여수) — 동네 한 바퀴에서" in share

    f = client.get(url("where"), params={"title": "한국인의 밥상", "theme": "food"}).json()
    assert [d["name"] for d in f["dishes"]] == ["시래기 된장국", "고등어 무조림"]
    rec = client.post(url("recipe"), json={"dish": "시래기 된장국", "program_id": f["program_id"]}).json()
    assert rec["share_text"].startswith("[장보기] 시래기 된장국")
    # 편성표에 있는 이름이면 그 회차(진짜 id)를 씀
    k = client.get(url("where"), params={"title": "한국 기행", "theme": "travel", "date": D}).json()
    assert k["program_id"].startswith("EBS1-20261201-")  # 그날 회차 (title: id 아님)
    # 샘플 없는 방송·주제 모름
    none = client.get(url("where"), params={"title": "처음 보는 기행", "theme": "travel"}).json()
    assert (
        none["status"] == "none" and none["say"] == features.NO_INFO and none["about"] is None
    )  # 편성표에 없는 방송
    assert client.get(url("where"), params={"title": "처음 보는 방송"}).status_code == 404
    assert client.get(url("where")).status_code == 422
    assert (
        session.scalar(select(func.count()).select_from(ZoneEpisode).where(ZoneEpisode.channel_id == "")) >= 2
    )


def test_feature_cards_carry_sample_images_and_week(client, session):
    """12/10 화면 카드용: 음식·장소·취미에 예시 사진 이름, 저장한 곳도 사진, 운동 기록은 최근 7일 도장 줄."""
    f = client.get(url("where"), params={"title": "한국인의 밥상", "theme": "food"}).json()
    assert [d["image"] for d in f["dishes"]] == [
        "sample:dish_siraegi_doenjangguk",
        "sample:dish_godeungeo_mujorim",
    ]
    t = client.get(url("where"), params={"title": "동네 한 바퀴", "theme": "travel"}).json()
    assert t["places"][1]["image"] == "sample:place_lighthouse"
    saved = client.post(url("places"), json={"name": "오동도", "program_id": t["program_id"]}).json()
    assert saved["image"] == "sample:place_lighthouse"
    assert client.get(url("places")).json()["places"][0]["image"] == "sample:place_lighthouse"
    # 사진 없는 이름은 빈 글자 (화면이 주제 그림으로 대신)
    assert client.post(url("places"), json={"name": "처음 듣는 곳"}).json()["image"] == ""

    rec = client.post(url("recipe"), json={"dish": "시래기 된장국", "servings": 1}).json()
    assert rec["image"] == "sample:dish_siraegi_doenjangguk" and rec["label"].startswith("일반 요리법")
    assert {"name": "삶은 시래기", "amount": "75g"} in rec["ingredients"]  # 2인분 샘플 → 1인분
    assert {"name": "두부", "amount": "¼모"} in rec["ingredients"] and len(rec["steps"]) == 4

    h = client.post(url("hobby"), json={"topic": "주말 텃밭 교실"}).json()
    assert h["image"] == "sample:hobby_garden" and "상추 모종" in h["prep"]

    session.add(
        WatchLog(
            senior_id="s1",
            channel_id="EBS1",
            series_key="ebs-exercise",
            genre="건강",
            genres=["건강", "운동"],
            started_at=datetime(2026, 11, 30, 6),
            watched_min=20,
            how_started="chosen",
        )
    )
    session.commit()
    week = client.get(url("exercise"), params={"date": D}).json()["record"]["week"]
    assert [w["day"] for w in week] == [(DAY - timedelta(days=k)).isoformat() for k in range(7, 0, -1)]
    assert [w["minutes"] for w in week] == [0, 0, 0, 0, 0, 0, 20]


def test_scale_amount():
    s = adapters.scale_amount
    assert s("300g", 1.5) == "450g" and s("½모", 2) == "1모" and s("1마리", 0.5) == "½마리"
    assert s("적당량", 2) == "적당량" and s("3큰술", 1) == "3큰술" and s("1대", 1.5) == "1½대"


def test_say_about_reads_schedule_facts_only():
    a = features.ProgramAbout(
        channel="TV조선", number=19, genre="트로트", start="09:00", end="10:50", rerun=True
    )
    assert (
        features.say_about("트로트 쇼", a)
        == "지금 보시는 건 TV조선 ‘트로트 쇼’ 재방송이에요. 트로트 방송이고, 오전 10시 50분까지 해요."
    )
    b = features.ProgramAbout(channel="KBS1", start="21:00", end="22:00", cast=["가수1", "가수2"])
    assert (
        features.say_about("가요무대", b)
        == "지금 보시는 건 KBS1 ‘가요무대’예요. 오후 10시까지 해요. 가수1, 가수2 님이 나와요."
    )


def test_ask_answers_from_schedule_episode_or_says_not_found(client):
    """12/10 화면 속 질문: 편성표 사실 → 회차 정보 → (가짜는 검색 안 함) 못 찾음. 지어내지 않음."""
    from app.zone import ask

    ask._CACHE.clear()
    w = client.get(url("ask"), params={"program_id": NEWS, "q": "이거 언제 끝나"}).json()
    assert (w["kind"], w["status"]) == ("when", "schedule") and "까지 해요" in w["say"]
    c = client.get(url("ask"), params={"program_id": NEWS, "q": "이 방송 몇 번 채널이야"}).json()
    assert (c["kind"], c["status"]) == ("channel", "schedule") and w["about"]["channel"] in c["say"]
    f = client.get(url("ask"), params={"program_id": BAPSANG, "q": "저 음식 이름이 뭐야"}).json()
    assert (f["kind"], f["status"]) == ("food", "found") and f["episode"]["dishes"] and f["sample"]
    s = client.get(url("ask"), params={"program_id": WORLD, "q": "지금 나오는 노래 제목이 뭐야"}).json()
    assert (s["kind"], s["status"], s["names"]) == ("song", "none", [])
    assert s["say"].startswith("지금 보시는 건") and s["say"].endswith(
        "나온 노래는 방송 정보에서 찾지 못했어요."
    )
    d = client.get(
        url("ask"), params={"title": "강아지 대모험", "theme": "animal", "q": "저 강아지 무슨 종이야"}
    )
    assert d.status_code == 200 and d.json()["kind"] == "animal" and d.json()["status"] == "none"
    assert client.get(url("ask"), params={"program_id": NEWS}).status_code == 422  # 질문 없음
    assert client.get(url("ask"), params={"q": "누구야"}).status_code == 422  # 방송 없음


def test_ask_kinds():
    from app.zone.ask import kind_of

    want = {
        "저 사람 누구야": "who",
        "저 가수 이름이 뭐야": "who",
        "이 노래 제목이 뭐야": "song",
        "저 강아지 무슨 종이야": "animal",
        "줄거리 좀 알려줘": "story",
        "이거 언제 끝나": "when",
        "몇 번 채널이야": "channel",
        "저기 어디야": "place",
        "저 반찬 뭐야": "food",
    }
    assert {t: kind_of(t) for t in want} == want


def test_claude_answer_dropped_when_a_name_is_not_backed():
    """질문 답에 검색 근거 없는 이름이 하나라도 있으면 답을 버림 (지어낸 이름 막기)."""
    res = SearchResult(
        "이번 회에는 가수 진성이 출연해 안동역에서를 불렀다.",
        [Source("https://example.kr/ep", "회차 소개")],
        [("이번 회에는 가수 진성이 출연해 안동역에서를 불렀다.", [0])],
    )
    ai = adapters.ClaudeAI.__new__(adapters.ClaudeAI)
    ai.gate, ai.name = adapters.ZoneGate(1.0), "claude:test"
    good = {"matched": True, "answer": "진성 님이 ‘안동역에서’를 불렀어요.", "names": ["진성", "안동역에서"]}
    ai.llm = StubLLM(res, good)
    got = ai.ask_episode("가요무대", "KBS1", D, "저 노래 뭐야", "song")
    assert (
        got.matched
        and got.names == ["진성", "안동역에서"]
        and got.sources[0]["url"] == "https://example.kr/ep"
    )
    bad = {"matched": True, "answer": "진성 님이 ‘보릿고개’를 불렀어요.", "names": ["진성", "보릿고개"]}
    ai.llm = StubLLM(res, bad)
    got = ai.ask_episode("가요무대", "KBS1", D, "저 노래 뭐야", "song")
    assert not got.matched and got.answer == "" and got.names == []
    ai.llm = StubLLM(res, {"matched": True, "answer": "좋은 노래예요.", "names": []})
    assert not ai.ask_episode(
        "가요무대", "KBS1", D, "저 노래 뭐야", "song"
    ).matched  # 이름을 묻는데 이름이 없음


# ── 12/10 동물 ZONE 기능: 편성표 사실만 (제목·시각·채널·출연자 칸) ──


def _add(session, pid, title, hour, cast=(), genre="예능", ch="KBS2", day=1):
    from app.models.db import Program

    start = datetime(2026, 12, day, hour, 0)
    session.add(
        Program(
            id=pid,
            channel_id=ch,
            title=title,
            series_key=title,
            genre=genre,
            genres=[genre],
            start=start,
            end=start + timedelta(hours=1),
            cast=list(cast),
        )
    )
    session.commit()


def test_animals_groups_todays_shows_by_the_animal_in_the_title(client, session):
    """동물 ZONE: 오늘 남은 동물 방송을 '제목에 적힌 동물'로 묶음. 제목에 동물 이름이 없으면 '여러 동물'. 지어내지 않음."""
    _add(session, "x-dog", "개는 훌륭하다", 14, genre="교양")
    _add(session, "x-dog2", "세상에 나쁜 개는 없다 (재)", 20, genre="교양")
    _add(session, "x-cat", "고양이 서점", 15, genre="교양")
    _add(session, "x-wild", "야생의 왕국", 16, genre="다큐")
    _add(session, "x-kid", "어린이 동물티비", 16, genre="어린이")
    r = client.get(url("animals"), params={"date": D, "at": f"{D}T13:00:00"})
    assert r.status_code == 200
    j = r.json()
    by = {g["animal"]: g for g in j["groups"]}
    assert by["강아지"]["count"] == 2 and [a["title"] for a in by["강아지"]["airings"]] == [
        "개는 훌륭하다",
        "세상에 나쁜 개는 없다",
    ]
    assert by["고양이"]["count"] == 1 and by["야생 동물"]["count"] == 1
    assert by["강아지"]["image"] == "sample:animal_dog" and by["강아지"]["airings"][0]["channel"]
    titles = [a["title"] for g in j["groups"] for a in g["airings"]]
    assert "어린이 동물티비" not in titles  # 어린이 방송은 동물 ZONE 에 안 넣음
    assert all(a["end"] > f"{D}T13:00:00" for g in j["groups"] for a in g["airings"])  # 끝난 방송은 뺌
    assert "강아지" in j["say"]
    # 밤늦게는 남은 방송이 없음 → 없다고 말함
    late = client.get(url("animals"), params={"date": D, "at": f"{D}T23:59:00"}).json()
    assert late["groups"] == [] and "없어요" in late["say"]


def test_ask_falls_back_to_general_knowledge_without_naming_the_animal(client, monkeypatch):
    """12/11 사용자: "이 고양이 무슨 종이야"에 방송 정보가 없으면 Claude 가 일반 상식으로라도 답.
    화면 속 대상은 단정하지 않음 (UNSURE·영어·반말 답은 버리고 원래 안내)."""
    from app.zone import ask

    seen = []

    class FakeLLM:
        def __init__(self, text):
            self.text = text

        async def reply(self, system, messages):
            seen.append((system, messages[-1].text))
            return self.text

    ask._CACHE.clear()
    monkeypatch.setattr(
        ask,
        "_llm",
        lambda: FakeLLM("고양이 품종은 털 무늬와 얼굴 모양으로 구별해요. 우리나라엔 코리안 숏헤어가 흔해요."),
    )
    q = {"title": "고양이 대모험", "theme": "animal", "q": "이 고양이 무슨 종이야"}
    g = client.get(url("ask"), params=q).json()
    assert g["status"] == "general" and "찾지 못했어요." in g["say"] and "코리안 숏헤어" in g["say"]
    assert "단정" in seen[0][0] and "고양이 대모험" in seen[0][1]
    for bad in ("UNSURE", "This is a Persian cat", "그건 페르시안이야"):
        ask._CACHE.clear()
        monkeypatch.setattr(ask, "_llm", lambda bad=bad: FakeLLM(bad))
        n = client.get(url("ask"), params=q).json()
        assert n["status"] == "none" and n["say"].endswith("찾지 못했어요.")


def test_ask_unrelated_price_question_gets_one_polite_sentence(client):
    """12/11 사용자: "구구콘 가격이 얼마야"에 멈추거나 '못 찾았어요'로 끝내지 않음. 값은 지어내지 않음."""
    from app.zone import ask, smalltalk

    ask._CACHE.clear()
    g = client.get(url("ask"), params={"program_id": NEWS, "q": "구구콘 가격이 얼마야"}).json()
    assert g["status"] == "general" and g["say"] == smalltalk.SAY_PRICE
