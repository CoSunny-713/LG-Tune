"""YouTube Data API v3 부르기 (build_video_pool.py 전용).

키 = 환경 변수 YOUTUBE_API_KEY, 없으면 backend/.env. 키는 주소가 아니라 헤더로 보내고, 어떤 출력·오류에도 넣지 않는다.
쓴 할당량 단위를 센다 (list 계열 1, search 100).
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

ENV = Path(__file__).resolve().parents[1] / ".env"
BASE = "https://www.googleapis.com/youtube/v3/"
COST = {"search": 100}
USED: Counter = Counter()  # 자원 이름 → 쓴 단위


class ApiError(RuntimeError):
    pass


def key() -> str:
    got = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not got and ENV.exists():
        for line in ENV.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "YOUTUBE_API_KEY":
                got = value.split(" #")[0].strip().strip("\"'")
    if not got:
        raise ApiError("YOUTUBE_API_KEY 가 없어요 (환경 변수 또는 backend/.env)")
    return got


def call(resource: str, **params) -> dict:
    url = BASE + resource + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-Goog-Api-Key": key()})
    USED[resource] += COST.get(resource, 1)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e)["error"]
            reason = (err.get("errors") or [{}])[0].get("reason") or err.get("status", "")
        except Exception:  # noqa: BLE001
            reason = ""
        raise ApiError(f"HTTP {e.code} {reason}") from None
    except urllib.error.URLError as e:
        raise ApiError(f"연결 실패: {type(e.reason).__name__}") from None
