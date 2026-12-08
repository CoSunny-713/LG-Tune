"""사이트 부담을 줄이는 공통 요청기 (표준 라이브러리 urllib).

- 요청 사이 간격(interval_s): 앞 요청이 끝난 뒤 최소 이만큼 쉬고 다음 요청
- 시간 제한(timeout_s), 실패하면 재시도 2번 (조금씩 더 쉬었다가)
- User-Agent 는 브라우저로 꾸미지 않고 정체를 밝힌다
- 테스트는 opener·sleep 을 가짜로 바꿔 끼워 네트워크 없이 돈다
"""

import json
import logging
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from . import SourceError

log = logging.getLogger(__name__)

USER_AGENT = "LG-Tune student project (non-commercial TV schedule research)"

# (url, headers, timeout) → 응답 바이트. 실패하면 예외
Opener = Callable[[str, dict[str, str], float], bytes]
# (url, headers, timeout, 보낼 바이트) → 응답 바이트. POST 용
PostOpener = Callable[[str, dict[str, str], float, bytes], bytes]


def urllib_opener(url: str, headers: dict[str, str], timeout: float) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def urllib_post_opener(url: str, headers: dict[str, str], timeout: float, body: bytes) -> bytes:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


class PoliteClient:
    def __init__(
        self,
        interval_s: float = 1.0,
        timeout_s: float = 10.0,
        retries: int = 2,
        user_agent: str = USER_AGENT,
        opener: Opener = urllib_opener,
        post_opener: PostOpener = urllib_post_opener,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not math.isfinite(interval_s) or interval_s < 0:
            raise ValueError(f"interval_s 는 0 이상의 유한한 숫자여야 함: {interval_s}")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError(f"timeout_s 는 0 보다 큰 유한한 숫자여야 함: {timeout_s}")
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.retries = retries
        self.user_agent = user_agent
        self.opener = opener
        self.post_opener = post_opener
        self.sleep = sleep
        self.clock = clock
        self._last: float | None = None
        self.requests = 0  # 실제로 보낸 요청 수 (재시도 포함)

    def get_json(
        self,
        url: str,
        params: dict[str, str] | None = None,
        referer: str = "",
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """JSON 하나를 받는다. 재시도까지 다 실패하면 SourceError.

        headers 는 인증 등 추가 머리글. 값은 로그·오류 메시지에 남기지 않는다 (주소만 남김).
        """
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        extra = headers or {}
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if referer:
            headers["Referer"] = referer
        headers.update(extra)
        return self._request(url, headers, lambda h: self.opener(url, h, self.timeout_s))

    def post_json(
        self, url: str, payload: dict[str, Any], headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """JSON 을 보내고 JSON 을 받는다 (간격·재시도 규칙은 get_json 과 같음). headers 값은 로그에 안 남김."""
        h = {"User-Agent": self.user_agent, "Accept": "application/json", "Content-Type": "application/json"}
        h.update(headers or {})
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._request(url, h, lambda hh: self.post_opener(url, hh, self.timeout_s, body))

    def _request(
        self, url: str, headers: dict[str, str], send: Callable[[dict[str, str]], bytes]
    ) -> dict[str, Any]:
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            self._wait(extra=attempt * self.interval_s)  # 재시도일수록 조금 더 쉼
            try:
                self.requests += 1
                try:
                    body = send(headers)
                finally:
                    self._last = self.clock()  # 요청이 끝난 시각부터 간격을 잰다
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise TypeError("JSON 객체가 아님")
                return data
            except urllib.error.HTTPError as e:
                last_err = e
                if 400 <= e.code < 500 and e.code != 429:
                    break  # 주소·요청이 틀린 것 → 다시 해도 같음
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError) as e:
                last_err = e
            log.warning("요청 실패 (%d/%d): %s — %s", attempt + 1, self.retries + 1, url, last_err)
        raise SourceError(f"{url}: {last_err!r}")

    def _wait(self, extra: float = 0.0) -> None:
        if self._last is not None:
            remain = self.interval_s + extra - (self.clock() - self._last)
            if remain > 0:
                self.sleep(remain)
