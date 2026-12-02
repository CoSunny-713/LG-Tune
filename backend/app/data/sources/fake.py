"""테스트용 가짜 출처. 네트워크를 쓰지 않고, 채널·방송 이름은 전부 가상이다.

- U+: fake_data/uplus_*.json 은 실제 U+ 응답과 **같은 칸 이름·모양**에 값만 가상.
  진짜 UplusSource 에 가짜 요청기(opener)를 끼워서, 원본 다듬기까지 진짜 코드로 시험한다.
  가상 채널 9001·9002(같은 번호 5), 9003(실패시킬 채널), 9004(그날 편성 없음)
- 응답 안의 "{DATE}" 는 요청한 날짜(YYYYMMDD)로 바뀐다.
"""

import json
import urllib.error
import urllib.parse
from pathlib import Path

from .http import PoliteClient
from .uplus import UplusSource

FAKE_DIR = Path(__file__).resolve().parent / "fake_data"


def fake_uplus_opener(
    fail_channels: set[str] = frozenset(),
    fail_times: int | None = None,
    bodies: dict[str | None, bytes] | None = None,
):
    """U+ 주소를 흉내 내는 요청기.

    fail_channels 는 항상 실패, fail_times 면 처음 N번만 실패,
    bodies 는 {채널ID(목록은 None): 응답 바이트} 로 응답을 바꿔치기 (이상한 응답 시험용).
    """
    calls = {"n": 0}

    def opener(url: str, headers: dict[str, str], timeout: float) -> bytes:
        calls["n"] += 1
        if fail_times is not None and calls["n"] <= fail_times:
            raise urllib.error.URLError("가짜 일시 실패")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        ch, day = q.get("urcBrdCntrTvChnlId"), q.get("brdCntrTvChnlBrdDt", "20261201")
        if bodies and ch in bodies:
            return bodies[ch]
        if ch in fail_channels:
            raise urllib.error.URLError(f"가짜 실패: {ch}")
        path = FAKE_DIR / (f"uplus_schedule_{ch}.json" if ch else "uplus_channels.json")
        if not path.exists():
            raise urllib.error.HTTPError(url, 404, "없는 가짜 채널", {}, None)
        return path.read_text(encoding="utf-8").replace("{DATE}", day).encode("utf-8")

    opener.calls = calls
    return opener


class FakeUplusSource(UplusSource):
    """가짜 U+. 기본으로 9003 채널은 실패한다 (한 채널 실패해도 계속하는지 보려고)."""

    def __init__(
        self,
        fail_channels: set[str] = frozenset({"9003"}),
        bodies: dict[str | None, bytes] | None = None,
    ):
        opener = fake_uplus_opener(set(fail_channels), bodies=bodies)
        client = PoliteClient(interval_s=0, opener=opener, sleep=lambda s: None)
        super().__init__(client)


class FakeJudgeLLM:
    """가짜 LLM: 질문을 받으면 정해 둔 JSON 문자열을 돌려준다. 몇 번 불렸는지 센다."""

    def __init__(self, answer: str = '{"value": "가상답", "confidence": 1.0}'):
        self.answer = answer
        self.calls = 0

    name = "fake"

    def ask_json(self, prompt: str, schema: dict | None = None) -> str:
        self.calls += 1
        return self.answer


# ── 가짜 TMDB (값 전부 가상) ───────────────────────────

FAKE_TMDB: dict[str, dict] = {
    "search:가상 마을 이야기": {
        "results": [
            {
                "id": 9001,
                "name": "가상 마을 이야기",
                "original_name": "가상 마을 이야기",
                "origin_country": ["KR"],
                "original_language": "ko",
                "first_air_date": "2020-01-01",
            },
            {
                "id": 9002,
                "name": "가상 마을 이야기",
                "original_name": "Virtual Village",
                "origin_country": ["US"],
                "original_language": "en",
                "first_air_date": "2019-01-01",
            },
        ]
    },
    "search:가상 트롯쇼 4": {"results": []},
    "search:가상 트롯쇼": {
        "results": [
            {"id": 9101, "name": "가상 트롯쇼", "original_name": "가상 트롯쇼", "origin_country": ["KR"]},
        ]
    },
    "search:가상극": {  # 짧은 제목, 같은 이름 작품 둘
        "results": [
            {"id": 9201, "name": "가상극", "origin_country": ["KR"]},
            {"id": 9202, "name": "가상극", "origin_country": ["JP"]},
        ]
    },
    "search:가상 다른국": {
        "results": [
            {"id": 9301, "name": "가상 다른국", "origin_country": ["KR"], "first_air_date": "2021-05-05"}
        ]
    },
    "tv:9001": {"id": 9001, "networks": [{"name": "KBS2"}], "number_of_episodes": 100},
    "tv:9101": {"id": 9101, "networks": [{"name": "TV Chosun"}], "number_of_episodes": 10},
    "tv:9301": {"id": 9301, "networks": [{"name": "MBC"}], "number_of_episodes": 20},
    "credits:9001": {
        "cast": [
            {
                "id": 501,
                "name": "가상진행",
                "known_for_department": "Acting",
                "total_episode_count": 90,
                "roles": [{"character": "진행", "episode_count": 90}],
            },
            {
                "id": 502,
                "name": "Gasang Baeu",
                "known_for_department": "Acting",
                "total_episode_count": 80,
                "roles": [{"character": "가상 주인공", "episode_count": 80}],
            },
            {
                "id": 503,
                "name": "가상손님",
                "known_for_department": "Acting",
                "total_episode_count": 2,
                "roles": [{"character": "본인", "episode_count": 2}],
            },
        ]
    },
    "credits:9101": {"cast": []},
    # 시즌 여러 개: 최신 시즌(2)엔 가상새진행만 → 가상옛진행은 former
    "search:가상 여행 2": {"results": []},
    "search:가상 여행": {"results": [{"id": 9501, "name": "가상 여행", "origin_country": ["KR"]}]},
    "tv:9501": {
        "id": 9501,
        "networks": [{"name": "KBS2"}],
        "number_of_episodes": 40,
        "in_production": True,
        "seasons": [
            {"season_number": 0, "air_date": "2019-01-01", "episode_count": 2},
            {"season_number": 1, "air_date": "2020-01-01", "episode_count": 20},
            {"season_number": 2, "air_date": "2024-01-01", "episode_count": 20},
        ],
    },
    "credits:9501": {
        "cast": [
            {
                "id": 601,
                "name": "가상옛진행",
                "total_episode_count": 20,
                "roles": [{"character": "진행", "episode_count": 20}],
            },
            {
                "id": 602,
                "name": "가상새진행",
                "total_episode_count": 20,
                "roles": [{"character": "진행", "episode_count": 20}],
            },
        ]
    },
    "season_credits:9501:2": {
        "cast": [
            {
                "id": 602,
                "name": "가상새진행",
                "total_episode_count": 20,
                "roles": [{"character": "MC", "episode_count": 20}],
            }
        ]
    },
    # 시즌 하나로 오래 계속 방송 중: 진행은 check(확인 필요)
    "search:가상 노래자랑": {
        "results": [
            {"id": 9601, "name": "가상 노래자랑", "origin_country": ["KR"], "first_air_date": "1990-01-01"}
        ]
    },
    "tv:9601": {
        "id": 9601,
        "networks": [{"name": "KBS1"}],
        "number_of_episodes": 2000,
        "in_production": True,
        "first_air_date": "1990-01-01",
        "seasons": [{"season_number": 1, "air_date": "1990-01-01", "episode_count": 2000}],
    },
    "credits:9601": {
        "cast": [
            {
                "id": 701,
                "name": "가상옛사회",
                "total_episode_count": 1500,
                "roles": [{"character": "진행", "episode_count": 1500}],
            },
            {
                "id": 702,
                "name": "가상지금사회",
                "total_episode_count": 100,
                "roles": [{"character": "진행", "episode_count": 100}],
            },
        ]
    },
    # 오래 방송 중인 일일드라마: 고정 출연은 그대로 regular
    "search:가상 일일극": {"results": [{"id": 9701, "name": "가상 일일극", "origin_country": ["KR"]}]},
    "tv:9701": {
        "id": 9701,
        "networks": [{"name": "KBS2"}],
        "number_of_episodes": 120,
        "in_production": True,
        "first_air_date": "2026-06-01",
        "seasons": [{"season_number": 1, "air_date": "2026-06-01", "episode_count": 120}],
    },
    "credits:9701": {
        "cast": [
            {"id": 801, "name": "가상주연", "total_episode_count": 110, "roles": [{"character": "가상 엄마"}]}
        ]
    },
    # 최신 시즌 출연진이 빈 작품: 시즌 하나처럼 판단 (오래 방송 중 → check)
    "search:가상 맛집": {"results": [{"id": 9801, "name": "가상 맛집", "origin_country": ["KR"]}]},
    "tv:9801": {
        "id": 9801,
        "networks": [{"name": "MBC"}],
        "number_of_episodes": 500,
        "in_production": True,
        "first_air_date": "2015-01-01",
        "seasons": [
            {"season_number": 1, "air_date": "2015-01-01", "episode_count": 480},
            {"season_number": 2, "air_date": "2026-01-01", "episode_count": 20},
        ],
    },
    "credits:9801": {
        "cast": [{"id": 901, "name": "가상먹방", "total_episode_count": 450, "roles": [{"character": "MC"}]}]
    },
    "season_credits:9801:2": {"cast": []},
    "person:501": {
        "id": 501,
        "name": "가상진행",
        "also_known_as": ["Gasang Jinhaeng"],
        "birthday": "1960-01-01",
        "known_for_department": "Acting",
    },
    "person:502": {
        "id": 502,
        "name": "Gasang Baeu",
        "also_known_as": ["가상배우", "GB"],
        "birthday": "1970-02-02",
        "known_for_department": "Acting",
    },
}
for _pid, _name in [
    (601, "가상옛진행"),
    (602, "가상새진행"),
    (701, "가상옛사회"),
    (702, "가상지금사회"),
    (801, "가상주연"),
    (901, "가상먹방"),
]:
    FAKE_TMDB[f"person:{_pid}"] = {
        "id": _pid,
        "name": _name,
        "also_known_as": [],
        "known_for_department": "Acting",
    }


def fake_tmdb_opener(data: dict[str, dict] = FAKE_TMDB):
    """TMDB 주소를 흉내 내는 요청기. 받은 머리글은 seen_headers 에 남겨 인증 시험에 쓴다."""
    seen: list[dict[str, str]] = []

    def opener(url: str, headers: dict[str, str], timeout: float) -> bytes:
        seen.append(dict(headers))
        parts = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(parts.query))
        path = parts.path.removeprefix("/3/")
        if path == "search/tv":
            key = f"search:{q.get('query', '')}"
        elif "/season/" in path and path.endswith("/aggregate_credits"):
            parts = path.split("/")
            key = f"season_credits:{parts[1]}:{parts[3]}"
        elif path.endswith("/aggregate_credits"):
            key = f"credits:{path.split('/')[1]}"
        elif path.startswith("tv/"):
            key = f"tv:{path.split('/')[1]}"
        elif path.startswith("person/"):
            key = f"person:{path.split('/')[1]}"
        else:
            key = path
        if key.startswith("search:") and key not in data:
            return b'{"results": []}'
        if key not in data:
            raise urllib.error.HTTPError(url, 404, "없는 가짜 TMDB", {}, None)
        return json.dumps(data[key], ensure_ascii=False).encode("utf-8")

    opener.seen_headers = seen
    return opener
