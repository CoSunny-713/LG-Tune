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
