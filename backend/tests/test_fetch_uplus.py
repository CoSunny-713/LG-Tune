"""U+ 받기·정리: 제목 정리, 실제 모양 정리, 요청 간격·재시도. 가상 값만, 네트워크 없음."""

import argparse
import json
import urllib.error
from datetime import date, datetime

import pytest

from app.data.__main__ import build_parser, interval_arg
from app.data.normalize import clean_title, is_not_on_air, normalize_uplus_channels, normalize_uplus_schedule
from app.data.sources import SourceError
from app.data.sources.fake import FAKE_DIR, fake_uplus_opener
from app.data.sources.http import USER_AGENT, PoliteClient
from app.data.sources.uplus import UplusSource

DAY = date(2026, 12, 1)


def load(name):
    return json.loads((FAKE_DIR / name).read_text(encoding="utf-8").replace("{DATE}", "20261201"))


@pytest.mark.parametrize(
    ("raw", "title", "episode", "part", "rerun"),
    [
        ("가상 특집 나의 이웃 [3부]<재>", "가상 특집 나의 이웃", None, 3, True),
        ("가상 모닝쇼 (1부)", "가상 모닝쇼", None, 1, False),
        ("가상 일일극 별빛 마을 (12회)", "가상 일일극 별빛 마을", 12, None, False),
        ("가상 장터 이야기 7회<재>", "가상 장터 이야기", 7, None, True),
        ("가상 드라마 [5회] [2부]", "가상 드라마", 5, 2, False),
        ("가상 노래 경연 2 [2부]", "가상 노래 경연 2", None, 2, False),  # 제목 속 숫자 '2' 는 남김
        ("가상 인생 2막<재>", "가상 인생 2막", None, None, True),
        ("가상 아침 뉴스", "가상 아침 뉴스", None, None, False),
    ],
)
def test_clean_title(raw, title, episode, part, rerun):
    ct = clean_title(raw)
    assert (ct.title, ct.episode, ct.part, ct.rerun) == (title, episode, part, rerun)


def test_not_on_air_notice():
    assert is_not_on_air("방송 시간이 아닙니다(5시부터 방송 예정)")
    assert not is_not_on_air("가상 아침 뉴스")


def test_normalize_uplus_channels_names_genres():
    chs = normalize_uplus_channels(load("uplus_channels.json"))
    assert [(c.id, c.number, c.name, c.genre) for c in chs[:2]] == [
        ("9001", 5, "가상방송", "지상파/종편"),
        ("9002", 5, "지역 가상방송", "지상파/종편"),
    ]


def test_normalize_uplus_schedule_end_is_next_start_and_last_is_unknown():
    progs = normalize_uplus_schedule(load("uplus_schedule_9001.json"), "9001", DAY)
    assert len(progs) == 6  # '방송 시간이 아닙니다' 제외
    assert progs[0].start == datetime(2026, 12, 1, 0, 20)
    # 00:20 방송 다음에 01:45 '방송 시간이 아닙니다' → 안내 = 방송 공백, 앞 방송은 안내 시작에서 끝남
    assert progs[0].end == datetime(2026, 12, 1, 1, 45)
    assert progs[1].start == datetime(2026, 12, 1, 5, 0) and progs[1].end == datetime(2026, 12, 1, 6, 0)
    assert progs[-1].end is None
    assert progs[1].rating == "전체" and progs[1].extra == {"resolution": "SD"}
    assert progs[2].series_key == progs[3].series_key == "9001:가상 모닝쇼"  # 1부·2부는 같은 묶음


def test_uplus_source_trims_duplicated_channel_list():
    src = UplusSource(PoliteClient(interval_s=0, opener=fake_uplus_opener(), sleep=lambda s: None))
    raw = src.fetch_schedule("9002", DAY)
    assert "brdCntrTvChnlIDtoList" not in raw
    assert raw["brdCntTvSchIDtoList"][0]["brdCntrTvChnlBrdDt"] == "20261201"


class FakeClock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def clock(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(round(s, 2))
        self.now += s


def make_client(opener, clock):
    return PoliteClient(interval_s=1.0, retries=2, opener=opener, sleep=clock.sleep, clock=clock.clock)


def test_requests_are_spaced_and_send_honest_user_agent():
    seen = []

    def opener(url, headers, timeout):
        seen.append((headers["User-Agent"], timeout))
        return b"{}"

    clock = FakeClock()
    client = make_client(opener, clock)
    client.get_json("https://example.invalid/a")
    client.get_json("https://example.invalid/b")
    assert clock.sleeps == [1.0]  # 두 번째 요청 전에 1초 쉼
    assert seen[0] == (USER_AGENT, 10.0)
    assert "Mozilla" not in USER_AGENT


def test_retries_twice_then_succeeds():
    opener = fake_uplus_opener(fail_times=2)
    clock = FakeClock()
    client = make_client(opener, clock)
    assert "brdCntrTvChnlIDtoList" in client.get_json("https://example.invalid/x")
    assert opener.calls["n"] == 3
    assert clock.sleeps == [2.0, 3.0]  # 재시도마다 조금 더 쉼


def test_gives_up_after_two_retries():
    opener = fake_uplus_opener(fail_times=99)
    client = make_client(opener, FakeClock())
    with pytest.raises(SourceError):
        client.get_json("https://example.invalid/x")
    assert opener.calls["n"] == 3  # 처음 1번 + 재시도 2번


def test_client_error_is_not_retried():
    calls = []

    def opener(url, headers, timeout):
        calls.append(url)
        raise urllib.error.HTTPError(url, 404, "없음", {}, None)

    with pytest.raises(SourceError):
        make_client(opener, FakeClock()).get_json("https://example.invalid/x")
    assert len(calls) == 1


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "0.5", "61", "abc"])
def test_interval_arg_rejects_non_finite_and_out_of_range(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        interval_arg(bad)


def test_interval_arg_default_and_valid():
    assert build_parser().parse_args([]).interval == 1.0
    assert build_parser().parse_args(["--interval", "2.5"]).interval == 2.5


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0])
def test_client_rejects_bad_interval(bad):
    with pytest.raises(ValueError):
        PoliteClient(interval_s=bad)


def test_normalize_rejects_items_all_without_start_time():
    with pytest.raises(ValueError):
        normalize_uplus_schedule({"brdCntTvSchIDtoList": [{"brdPgmTitNm": "가상"}]}, "9001", DAY)
    # 안내 항목만 있는 건 정상적인 빈 편성
    notice = [{"brdPgmTitNm": "방송 시간이 아닙니다(5시부터 방송 예정)"}]
    assert normalize_uplus_schedule({"brdCntTvSchIDtoList": notice}, "9001", DAY) == []


def test_normalize_rejects_non_dict_items():
    with pytest.raises(TypeError):
        normalize_uplus_schedule({"brdCntTvSchIDtoList": [None]}, "9001", DAY)
    with pytest.raises(TypeError):
        normalize_uplus_channels({"brdCntrTvChnlIDtoList": [{"urcBrdCntrTvChnlNo": "5"}]})


def test_normalize_skips_items_from_other_day_and_counts():
    raw = load("uplus_schedule_9002.json")
    raw["brdCntTvSchIDtoList"][1]["brdCntrTvChnlBrdDt"] = "20261202"  # 다른 날짜 항목
    raw["brdCntTvSchIDtoList"].append({"brdPgmTitNm": "가상 시각 없음", "brdCntrTvChnlBrdDt": "20261201"})
    stats = {}
    progs = normalize_uplus_schedule(raw, "9002", DAY, stats=stats)
    assert [p.title for p in progs] == ["지역 가상 뉴스"]
    assert stats == {"no_start": 1, "other_day": 1}
