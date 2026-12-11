"""편성 칸과 같은 프로그램 영상을 유튜브에서 찾기 (ytsearch.py). 네트워크 없이 가짜 응답으로."""

import json
from datetime import date

import pytest

from app.zone import env as env_mod
from app.zone import ytsearch


def _item(vid, title, channel):
    return {"id": {"videoId": vid}, "snippet": {"title": title, "channelTitle": channel}}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(ytsearch, "CACHE", tmp_path / "found.db.json")
    return tmp_path / "found.db.json"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(env_mod.env, "youtube", "api")
    monkeypatch.setattr(env_mod.env, "youtube_api_key", env_mod.SecretStr("k"))
    monkeypatch.setattr(env_mod.ZoneEnv, "real", lambda self, which: True)


def test_base_drops_tail():
    assert ytsearch.base("인간극장 스페셜") == "인간극장"
    assert ytsearch.base("6시 내고향 (재)") == "6시 내고향"
    assert ytsearch.base("극한직업 2부") == "극한직업"


def test_pick_needs_official_channel_and_program_name():
    items = [
        _item("a", "나는 자연인이다 리뷰 모음", "아무개 채널"),  # 공식 아님
        _item("b", "겨울 산 다큐", "EBS 다큐"),  # 이름 없음
        _item("c", "[나는 자연인이다] 산속의 겨울", "MBN Entertainment"),
    ]
    assert ytsearch.pick(items, "나는 자연인이다")["id"] == "c"
    assert ytsearch.pick(items[:2], "나는 자연인이다") is None


def test_off_by_default_no_network(cache):
    def boom(*a):
        raise AssertionError("네트워크 금지")

    pick, status = ytsearch.find("기분 좋은 날", opener=boom)
    assert (pick, status) == (None, "off")


def test_found_then_cached(cache, on):
    calls = []

    def opener(url, headers, timeout):
        calls.append(url)
        return json.dumps({"items": [_item("x1", "기분 좋은 날 - 겨울 건강", "MBCentertainment")]}).encode()

    pick, status = ytsearch.find("기분 좋은 날", date(2026, 12, 11), opener)
    assert status == "found" and pick.id == "x1" and pick.how == "search"
    assert "key=k" in calls[0]
    pick2, status2 = ytsearch.find("기분 좋은 날", date(2026, 12, 11), opener)
    assert status2 == "cached" and pick2.id == "x1" and len(calls) == 1
    assert ytsearch.cached("기분 좋은 날 (재)").id == "x1"


def test_none_is_remembered_and_cap(cache, on, monkeypatch):
    calls = []

    def opener(url, headers, timeout):
        calls.append(url)
        return b'{"items": []}'

    assert ytsearch.find("없는 방송", date(2026, 12, 11), opener) == (None, "none")
    assert ytsearch.find("없는 방송", date(2026, 12, 11), opener) == (None, "cached")
    monkeypatch.setattr(ytsearch, "DAILY_CAP", 1)
    assert ytsearch.find("다른 방송", date(2026, 12, 11), opener) == (None, "cap")
    assert len(calls) == 1


def test_error_does_not_leak_key(cache, on):
    def opener(url, headers, timeout):
        raise OSError("boom")

    assert ytsearch.find("동행", date(2026, 12, 11), opener) == (None, "error")


def test_find_endpoint_off_in_test(cache):
    from fastapi.testclient import TestClient

    from app.main import app

    r = TestClient(app).get("/api/zones/demo1/tv/find", params={"title": "기분 좋은 날"})
    assert r.status_code == 200
    body = r.json()
    assert body == {"title": "기분 좋은 날", "status": "off", "video": None}


def test_own_channel_counts_and_old_miss_is_tried_once_more(cache, on):
    """12/11: 케이블 방송(국회방송·실버아이TV 등)은 OFFICIAL 에 없어 못 찾음 → 그 칸의 채널 이름이 든 유튜브 채널도 인정.
    예전에 못 찾아 남긴 제목은 채널 이름을 처음 받을 때 한 번만 다시 찾음."""
    items = [_item("n1", "국회의원 25시 다시 보기", "NATV 국회방송")]
    assert ytsearch.pick(items, "국회의원 25시") is None
    assert ytsearch.pick(items, "국회의원 25시", own="국회방송")["id"] == "n1"
    calls = []

    def opener(url, headers, timeout):
        calls.append(url)
        return json.dumps({"items": items}).encode()

    today = date(2026, 12, 11)
    assert ytsearch.find("국회의원 25시", today, opener) == (None, "none")
    pick, status = ytsearch.find("국회의원 25시", today, opener, own="국회방송")
    assert status == "found" and pick.id == "n1"
    assert ytsearch.find("국회의원 25시", today, opener, own="국회방송")[1] == "cached"
    assert len(calls) == 2
    calls.clear()
    assert ytsearch.find("없는 방송", today, lambda *a: b'{"items": []}') == (None, "none")
    assert ytsearch.find("없는 방송", today, lambda *a: b'{"items": []}', own="복지TV") == (None, "none")
    assert ytsearch.find("없는 방송", today, opener, own="복지TV") == (None, "cached")  # 다시 찾기는 한 번만
