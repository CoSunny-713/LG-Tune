"""두 취향을 합친 ZONE (D105, 12/8 사용자 "두 취향이 합쳐진 zone 엔진까지 구현").

예: 요리와 여행을 둘 다 즐겨 보는 분 → '맛 따라 떠나는 ZONE' 을 제안 → 승인하면 나의 ZONE 에 생김.

- 언제 제안: 최근 ZONE_SUGGEST_DAYS 일 기록에서 기본 ZONE 두 개를 각각 MIX_MIN_DAYS 일·MIX_MIN_MINUTES 분 이상 봄.
  짝이 여럿이면 두 쪽 중 적은 쪽 시간이 가장 큰 짝 (둘 다 좋아하는 정도). 하루 1개
- 언제 안 함: 이미 같은 짝 ZONE 이 있음 / 거절·삭제 뒤 ZONE_REJECT_DAYS 일 / 오늘 합친 편성이 MIX_MIN_ITEMS 편 미만이거나
  한쪽 방송이 하나도 없음 (콘텐츠 부족 → 지어내지 않음)
- 편성: 두 ZONE 주제의 합집합. 두 주제에 다 드는 방송(다리 방송)을 먼저 (MIX_BRIDGE_BOOST), 한쪽이 MIX_SIDE_MIN 보다
  적으면 그쪽을 끌어올려 둘 다 보이게. 점수는 zone_core (엔진 v1·v2 어느 쪽이든)
- 이름: config.MIX_PAIRS 표 (AI 초안). LLM 이름 짓기는 안 함 — 고정 표라 시연·테스트가 늘 같음
- 저장: zones 표 그대로, origin = "mix:cooking+travel" (새 표·칸 없음)
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime

from ..models.db import WatchLog
from . import config, zone_recent
from .zone import ZoneTopic, build_zone_plan, category_topic

ORIGIN = "mix:"


def pair_key(a: str, b: str) -> str:
    return "+".join(sorted((a, b)))


def pair_of(key: str) -> tuple[str, str] | None:
    parts = tuple(sorted(key.split("+")))
    return parts if len(parts) == 2 and parts in config.MIX_PAIRS else None  # type: ignore[return-value]


def category(key: str) -> dict:
    return next(c for c in config.CATEGORY_ZONES if c["key"] == key)


def topic_of(key: str, name: str | None = None, ref: str = "") -> ZoneTopic:
    """짝 열쇠('cooking+travel') → 합친 주제. 두 주제 칸의 합집합 + parts (다리 방송 찾기용)."""
    pair = pair_of(key)
    if pair is None:
        raise KeyError(key)
    a, b = (category_topic(category(k)) for k in pair)
    return ZoneTopic(
        name=name or config.MIX_PAIRS[pair],
        genres=tuple(dict.fromkeys(a.genres + b.genres)),
        keywords=tuple(dict.fromkeys(a.keywords + b.keywords)),
        tags=tuple(dict.fromkeys(a.tags + b.tags)),
        ref=ref,
        parts=(a, b),
    )


def origin_of(key: str) -> str:
    return ORIGIN + key


def key_of_origin(origin: str | None) -> str | None:
    return origin[len(ORIGIN) :] if origin and origin.startswith(ORIGIN) else None


def taste_bycategory(logs: list[WatchLog], today: date) -> dict[str, tuple[float, int]]:
    """{기본 ZONE 키: (머문 시간 합, 본 날 수)} — 최근 ZONE_SUGGEST_DAYS 일, 5분 미만·취소 뺌, 한 편 30분까지."""
    minutes: dict[str, float] = defaultdict(float)
    days: dict[str, set] = defaultdict(set)
    keys = {k for pair in config.MIX_PAIRS for k in pair}
    topics = {k: category_topic(category(k)) for k in keys}
    for lg in logs:
        d = lg.started_at.date()
        if (
            lg.cancelled
            or lg.watched_min < config.MIN_WATCH_MIN
            or not 0 < (today - d).days <= config.ZONE_SUGGEST_DAYS
        ):
            continue
        hit = zone_recent.log_keys(lg)
        for k, t in topics.items():
            if hit & (set(t.genres) | set(t.tags)):
                minutes[k] += min(lg.watched_min, config.ZONE_RECENT_CAP_MIN)
                days[k].add(d)
    return {k: (minutes[k], len(days[k])) for k in minutes}


def liked_pairs(logs: list[WatchLog], today: date) -> list[str]:
    """제안 후보 짝 (좋아하는 정도 순)."""
    t = taste_bycategory(logs, today)
    ok = {k for k, (m, d) in t.items() if m >= config.MIX_MIN_MINUTES and d >= config.MIX_MIN_DAYS}
    pairs = [p for p in config.MIX_PAIRS if set(p) <= ok]
    return [pair_key(*p) for p in sorted(pairs, key=lambda p: (-min(t[p[0]][0], t[p[1]][0]), p))]


@dataclass
class MixSuggestion:
    key: str
    name: str
    parts: tuple[str, str]
    items: int
    bridge: int  # 두 주제에 다 드는 방송 수
    preview: list  # 오늘 합친 편성 앞 몇 칸 (Entry)


def side_counts(topic: ZoneTopic, entries) -> tuple[int, int, int]:
    """(앞 주제만, 뒤 주제만, 둘 다) 편성 칸 수."""
    a, b = topic.parts
    only_a = only_b = both = 0
    for e in entries:
        x, y = a.matches(e.source), b.matches(e.source)
        both += x and y
        only_a += x and not y
        only_b += y and not x
    return only_a, only_b, both


def suggest(
    i, logs: list[WatchLog], have_keys: set[str], rejected: dict[str, date], now: datetime
) -> MixSuggestion | None:
    """오늘의 합친 ZONE 제안 하나 (없으면 None). i = zone_core.load 결과."""
    for key in liked_pairs(logs, i.day):
        if key in have_keys or (key in rejected and (i.day - rejected[key]).days < config.ZONE_REJECT_DAYS):
            continue
        topic = topic_of(key)
        plan = build_zone_plan(i, topic, now)
        a, b, both = side_counts(topic, plan.entries)
        if len(plan.entries) < config.MIX_MIN_ITEMS or not (a + both and b + both):
            continue  # 콘텐츠 부족 → 이 짝은 오늘 제안 안 함
        return MixSuggestion(key, topic.name, pair_of(key), len(plan.entries), both, plan.entries[:3])
    return None
