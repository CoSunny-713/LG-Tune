"""나들이 계획 근처 밥집 (eats.py). 네트워크 없이 가짜 응답으로."""

import json

import pytest

from app.zone import eats
from app.zone import env as env_mod


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(env_mod.ZoneEnv, "real", lambda self, which: True)
    monkeypatch.setattr(env_mod.env, "tourapi_key", env_mod.SecretStr("TK%2B"))
    monkeypatch.setattr(env_mod.env, "google_places_key", env_mod.SecretStr("GK"))


def test_off_by_default():
    def boom(*a):
        raise AssertionError("네트워크 금지")

    assert eats.near(34.74, 127.74, boom, boom) == []


def test_korea_uses_tourapi_restaurants(on):
    seen = []

    def opener(url, headers, timeout):
        seen.append(url)
        item = [
            {"title": "먼 집", "addr1": "전남 여수시 B", "mapx": "127.75", "mapy": "34.75", "dist": "1500.2"},
            {
                "title": "가까운 집",
                "addr1": "전남 여수시 A",
                "mapx": "127.741",
                "mapy": "34.741",
                "dist": "120",
            },
            {"title": "셋째", "addr1": "", "mapx": "127.76", "mapy": "34.76", "dist": "1900"},
        ]
        return json.dumps({"response": {"body": {"items": {"item": item}}}}).encode()

    got = eats.near(34.74, 127.74, opener)
    assert [e.name for e in got] == ["가까운 집", "먼 집"]
    assert (
        got[0].source == "TourAPI"
        and got[0].dist_m == 120
        and got[0].map_url.startswith("https://map.kakao.com/")
    )
    assert "contentTypeId=39" in seen[0] and "serviceKey=TK%2B" in seen[0] and "mapX=127.740000" in seen[0]


def test_tourapi_single_item_and_empty(on):
    one = json.dumps(
        {"response": {"body": {"items": {"item": {"title": "한 집", "mapx": "127.74", "mapy": "34.74"}}}}}
    )
    assert [e.name for e in eats.near(34.74, 127.74, lambda *a: one.encode())] == ["한 집"]
    empty = json.dumps({"response": {"body": {"items": ""}}})
    assert eats.near(34.74, 127.74, lambda *a: empty.encode()) == []


def test_abroad_uses_google(on):
    sent = {}

    def post(url, headers, timeout, body):
        sent.update(url=url, headers=headers, body=json.loads(body))
        return json.dumps(
            {
                "places": [
                    {
                        "displayName": {"text": "Trattoria"},
                        "formattedAddress": "Roma",
                        "location": {"latitude": 41.9, "longitude": 12.5},
                        "googleMapsUri": "https://maps.google.com/?cid=1",
                    }
                ]
            }
        ).encode()

    got = eats.near(41.9, 12.49, post=post)
    assert got[0].name == "Trattoria" and got[0].source == "Google"
    assert sent["url"] == eats.GOOGLE_URL and sent["headers"]["X-Goog-Api-Key"] == "GK"
    assert sent["body"]["includedTypes"] == ["restaurant"]


def test_failure_is_empty(on):
    def opener(url, headers, timeout):
        raise OSError("down")

    assert eats.near(34.74, 127.74, opener) == []


@pytest.fixture
def snap(tmp_path, monkeypatch):
    f = tmp_path / "eats_snapshot.json"
    f.write_text(
        json.dumps(
            {
                "_설명": "x",
                "여수 오동도": {
                    "lat": 34.74,
                    "lng": 127.76,
                    "eats": [
                        {"name": "가", "address": "전남 여수시", "dist_m": 100, "source": "TourAPI"},
                        {"name": "나", "dist_m": 200, "source": "TourAPI"},
                        {"name": "다", "dist_m": 300, "source": "TourAPI"},
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(eats, "SNAPSHOT", f)
    eats._snap.cache_clear()
    yield f
    eats._snap.cache_clear()


def test_saved_used_when_off(snap):
    def boom(*a):
        raise AssertionError("네트워크 금지")

    got = eats.near(34.74, 127.76, boom, boom, name="여수 오동도")
    assert [e.name for e in got] == ["가", "나"]
    assert eats.near(34.74, 127.76, boom, boom, name="없는 곳") == []
    assert eats.saved("여수 오동도")[0].address == "전남 여수시"


def test_saved_when_live_fails(on, snap):
    def bad(url, headers, timeout):
        raise OSError("down")

    assert [e.name for e in eats.near(34.74, 127.76, bad, name="여수 오동도")] == ["가", "나"]


def test_abroad():
    assert eats.abroad(41.9, 12.5)
    assert not eats.abroad(34.74, 127.76)
    assert eats.abroad(None, None, "일본 규슈")
    assert not eats.abroad(None, None, "전남 여수")
    assert not eats.abroad(None, None, "")


def test_snapshot_run(on, tmp_path, monkeypatch):
    from app.zone import eats_snapshot

    monkeypatch.setattr(
        eats_snapshot,
        "_book",
        lambda: {
            "places": [
                {"name": "여수 오동도", "region": "전남 여수", "lat": 34.74, "lng": 127.76},
                {"name": "통영", "region": "경남 통영"},
                {"name": "로마", "region": "이탈리아", "lat": 41.9, "lng": 12.5},
                {"name": "가야고분군", "region": "영남·호남"},  # 여러 도 → 못 가림
            ]
        },
    )
    seen = []

    def opener(url, headers, timeout):
        seen.append(url)
        if "/searchKeyword2?" in url:
            item = [
                {"title": "거제와 통영의 절경", "addr1": "", "mapx": "128.6", "mapy": "34.9"},  # 주소 없음
                {
                    "title": "통영 국수",
                    "addr1": "경기도 의정부시",
                    "mapx": "127.0",
                    "mapy": "37.7",
                },  # 다른 지역
                {
                    "title": "통영 코스",
                    "addr1": "경상남도 통영시 A",
                    "mapx": "128.42",
                    "mapy": "34.84",
                    "contenttypeid": "25",
                },
                {
                    "title": "통영 중앙시장",
                    "addr1": "경상남도 통영시 B",
                    "mapx": "128.43",
                    "mapy": "34.85",
                    "contenttypeid": "38",
                },
            ]
        elif "radius=2000" in url and "127.76" in url:
            item = []  # 오동도 2km 안에 없음 → 5km 로 다시
        else:
            item = [
                {"title": "밥집", "addr1": "주소", "mapx": "128.431", "mapy": "34.851", "dist": "90"},
                {"title": "바다 카페", "addr1": "주소", "mapx": "128.431", "mapy": "34.851", "dist": "50"},
                {
                    "title": "찻집",
                    "addr1": "주소",
                    "mapx": "128.431",
                    "mapy": "34.851",
                    "dist": "60",
                    "cat3": "A05020900",
                },
            ]
        return json.dumps({"response": {"body": {"items": {"item": item}}}}).encode()

    out = tmp_path / "s.json"
    got = eats_snapshot.run(opener, out)
    assert set(got) == {"_설명", "여수 오동도", "통영"}  # 해외는 안 받음
    assert got["통영"]["lat"] == 34.85 and "중앙시장" in got["통영"]["where"]  # 지역 맞고 코스(25)보다 장소
    assert [e["name"] for e in got["통영"]["eats"]] == ["밥집"]  # 카페·찻집 뺌
    assert got["여수 오동도"]["eats"] and any("radius=5000" in u for u in seen)
    assert (
        sum("/searchKeyword2?" in u for u in seen) == 2
    )  # 통영·가야고분군만 (좌표 있는 오동도는 검색 안 함)
    assert "TK%2B" not in out.read_text(encoding="utf-8")  # 키는 파일에 안 남김
