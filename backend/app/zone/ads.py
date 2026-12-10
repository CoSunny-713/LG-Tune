"""광고 자리: 영상↔영상 사이와 영상→실시간 직전에만 (실시간 방송 도중엔 안 넣음).

한 번에 AD_BREAK_MAX_ITEMS 개(15~60초), 시각 기준 한 시간에 AD_BREAKS_PER_HOUR_MAX 번까지. 빈 시간 안에서만 차지한다.
후보 = ad_pool.json (LG전자 공식 채널). ZONE 테마에 맞는 광고 먼저. 파일이 없으면 '샘플 광고' 자리만.
"""

import hashlib
import json
from collections import Counter
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from . import config

POOL_FILE = Path(__file__).parent / "ad_pool.json"


@lru_cache(maxsize=1)
def pool() -> tuple[dict, ...]:
    if not POOL_FILE.exists():
        return ()
    rows = json.loads(POOL_FILE.read_text(encoding="utf-8"))["ads"]
    return tuple(
        r for r in rows if r.get("checked") and config.AD_MIN_SEC <= r["duration_sec"] <= config.AD_MAX_SEC
    )


class Breaks:
    """하루치 광고 자리. 시간당 횟수와 광고 순서를 기억한다."""

    def __init__(self, senior_id: str, day: date, themes: list[str]):
        seed = int(hashlib.sha1(f"{senior_id}|{day}".encode()).hexdigest()[:8], 16)
        rows = pool()
        mine = [r for r in rows if set(r.get("zones", ())) & set(themes)]
        rest = [r for r in rows if r not in mine]
        self.queue = [*(mine[seed % len(mine) :] + mine[: seed % len(mine)] if mine else []), *rest]
        self.per_hour: Counter = Counter()
        self.n = 0

    def take(self, start: datetime, room_sec: float) -> list:
        """start 부터 room_sec 안에 들어가는 광고 칸들 (없으면 빈 것)."""
        from .fill import Block  # 서로 부르는 것을 피함

        hour = start.replace(minute=0, second=0, microsecond=0)
        if room_sec < config.AD_MIN_SEC or self.per_hour[hour] >= config.AD_BREAKS_PER_HOUR_MAX:
            return []
        chosen: list[dict] = []
        left = room_sec
        for r in self.queue:
            if len(chosen) == config.AD_BREAK_MAX_ITEMS:
                break
            same = r.get("product") and r["product"] in {c.get("product") for c in chosen}
            if r["duration_sec"] <= left and not same:  # 한 번에 같은 제품 두 번은 안 함
                chosen.append(r)
                left -= r["duration_sec"]
        if not self.queue:  # 목록이 없을 때: 자리만
            if room_sec < config.AD_SAMPLE_SEC:
                return []
            chosen = [
                {"id": "sample", "title": "샘플 광고", "duration_sec": config.AD_SAMPLE_SEC, "sample": True}
            ]
        if not chosen:
            return []
        self.per_hour[hour] += 1
        out, t = [], start
        for r in chosen:
            if r in self.queue:  # 쓴 광고는 맨 뒤로
                self.queue.remove(r)
                self.queue.append(r)
            self.n += 1
            end = t + timedelta(seconds=r["duration_sec"])
            out.append(
                Block(
                    t, end, "ad", f"ad:{r['id']}:{self.n}", r["title"], r.get("channel", "광고"), [], 0.0,
                    "광고", r.get("embed_url"), None, r.get("sample", False),
                )
            )  # fmt: skip
            t = end
        return out
