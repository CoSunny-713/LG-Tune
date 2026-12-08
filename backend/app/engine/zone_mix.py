"""취향을 조합한 ZONE (D105 → D106, 12/8 사용자).

사용자 설명(12/8): "사용자 편성표에 따라 취향이 있을 거 아니야. 장르, 최근 자주 본 방송, 요청하고 오래 머무르면서 본 방송 —
그런 취향들을 조합해서 요리+추억+여행 → 백반여행 ZONE 처럼 각자의 취향을 만드는 ZONE 방식".

1. 취향 점수 (기본 ZONE 마다, 최근 ZONE_SUGGEST_DAYS 일 기록. 5분 미만·취소 뺌)
   - 장르·세부 주제: 그 ZONE 에 드는 기록의 머문 시간 (한 편 30분까지)
   - 요청: 직접 고른(chosen) 방송은 × MIX_W_CHOSEN
   - 오래 머묾: 30분 이상 또는 끝까지 본 방송은 × MIX_W_LONG
   - 자주 본 방송: 같은 프로그램을 MIX_FREQ_DAYS 일 이상 본 것은 × MIX_W_FREQ
   좋아하는 ZONE = 점수 ≥ MIX_MIN_MINUTES 이고 본 날 ≥ MIX_MIN_DAYS
2. 조합: 좋아하는 ZONE 이 셋 이상이면 3개 조합부터, 아니면 2개. 음악+추억은 옛가요가 겹쳐 같이 안 묶음.
   조합 안의 가장 약한 ZONE 점수가 큰 순서로 시도
3. 내놓는 조건 (지어내지 않음): 오늘 조합 편성이 MIX_MIN_ITEMS 편 이상, 모든 ZONE 방송이 1편 이상,
   3개 조합은 두 ZONE 이상에 걸치는 방송(다리 방송)이 1편 이상. 못 맞추면 다음 조합(3개 → 2개)
4. 이름: 그분이 본 방송 중 조합의 두 ZONE 이상에 걸치는 것(가장 많이 본 것)을 '이어 주는 방송'으로 삼아 그 이름에서 따옴
   ('식객 허영만의 백반기행' → '백반여행 ZONE'). 없으면 오늘 편성의 다리 방송, 그것도 없으면 config.MIX_PAIRS·기본 이름
5. 편성: 조합 ZONE 주제의 합집합. 다리 방송 먼저(걸친 ZONE 수만큼), 한쪽이 적으면 올림 (zone.build_zone_plan)
6. 저장: zones 표 그대로, origin = "mix:cooking+memory+travel" (새 표·칸 없음). 엔진 v1·v2 어느 쪽이든 (zone_core)
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from itertools import combinations

from ..models.db import WatchLog
from . import config, zone_recent
from .zone import ZoneTopic, build_zone_plan, category_topic

ORIGIN = "mix:"


def mix_key(keys) -> str:
    return "+".join(sorted(keys))


def pair_key(a: str, b: str) -> str:  # 예전 이름 (D105)
    return mix_key((a, b))


def parts_of(key: str) -> tuple[str, ...] | None:
    """조합 열쇠('cooking+memory+travel') → 기본 ZONE 키들. 못 묶는 조합이면 None."""
    parts = tuple(sorted(dict.fromkeys(key.split("+"))))
    if not 2 <= len(parts) <= 3 or not set(parts) <= set(config.MIX_KEYS):
        return None
    if any(set(bad) <= set(parts) for bad in config.MIX_NEVER):
        return None
    return parts


pair_of = parts_of  # D105 이름 그대로 쓰는 곳용


def category(key: str) -> dict:
    return next(c for c in config.CATEGORY_ZONES if c["key"] == key)


def default_name(parts: tuple[str, ...]) -> str:
    if parts in config.MIX_PAIRS:
        return config.MIX_PAIRS[parts]
    return "·".join(category(k)["name"] for k in parts) + " ZONE"


def topic_of(key: str, name: str | None = None, ref: str = "") -> ZoneTopic:
    """조합 열쇠 → 합친 주제. 주제 칸의 합집합 + parts (다리 방송 찾기·한쪽 올리기용)."""
    parts = parts_of(key)
    if parts is None:
        raise KeyError(key)
    ts = [category_topic(category(k)) for k in parts]
    join = lambda attr: tuple(dict.fromkeys(x for t in ts for x in getattr(t, attr)))
    return ZoneTopic(
        name=name or default_name(parts),
        genres=join("genres"),
        keywords=join("keywords"),
        tags=join("tags"),
        ref=ref,
        parts=tuple(ts),
    )


def origin_of(key: str) -> str:
    return ORIGIN + key


def key_of_origin(origin: str | None) -> str | None:
    return origin[len(ORIGIN) :] if origin and origin.startswith(ORIGIN) else None


def _title(lg: WatchLog) -> str:
    return zone_recent._title(lg)


def _hits(lg: WatchLog, topics: dict[str, ZoneTopic]) -> set[str]:
    keys = zone_recent.log_keys(lg)
    return {k for k, t in topics.items() if keys & (set(t.genres) | set(t.tags))}


@dataclass
class Taste:
    score: dict[str, float]  # 기본 ZONE → 취향 점수 (가중 머문 시간)
    days: dict[str, int]
    anchors: dict[str, float]  # 두 ZONE 이상에 걸친 프로그램 제목 → 가중 머문 시간
    anchor_hits: dict[str, set[str]]  # 그 프로그램이 걸친 ZONE


def taste_of(logs: list[WatchLog], today: date) -> Taste:
    """취향 점수 — 장르·세부 주제 + 요청 + 오래 머묾 + 자주 본 방송 (위 1번)."""
    topics = {k: category_topic(category(k)) for k in config.MIX_KEYS}
    ok = [
        lg
        for lg in logs
        if not lg.cancelled
        and lg.watched_min >= config.MIN_WATCH_MIN
        and 0 < (today - lg.started_at.date()).days <= config.ZONE_SUGGEST_DAYS
    ]
    seen_days: dict[str, set] = defaultdict(set)
    for lg in ok:
        seen_days[lg.series_key].add(lg.started_at.date())
    score: dict[str, float] = defaultdict(float)
    days: dict[str, set] = defaultdict(set)
    anchors: dict[str, float] = defaultdict(float)
    anchor_hits: dict[str, set[str]] = {}
    for lg in ok:
        hit = _hits(lg, topics)
        if not hit:
            continue
        w = min(lg.watched_min, config.ZONE_RECENT_CAP_MIN)
        if lg.how_started == "chosen":
            w *= config.MIX_W_CHOSEN
        if lg.watched_min >= config.ZONE_RECENT_CAP_MIN or (lg.end_reason or "completed") == "completed":
            w *= config.MIX_W_LONG
        if len(seen_days[lg.series_key]) >= config.MIX_FREQ_DAYS:
            w *= config.MIX_W_FREQ
        for k in hit:
            score[k] += w
            days[k].add(lg.started_at.date())
        if len(hit) >= 2:
            anchors[_title(lg)] += w
            anchor_hits[_title(lg)] = hit
    return Taste(dict(score), {k: len(v) for k, v in days.items()}, dict(anchors), anchor_hits)


def liked_combos(t: Taste) -> list[str]:
    """시도할 조합 (3개 → 2개, 각 크기 안에선 가장 약한 ZONE 점수가 큰 순)."""
    liked = sorted(
        k for k in t.score if t.score[k] >= config.MIX_MIN_MINUTES and t.days.get(k, 0) >= config.MIX_MIN_DAYS
    )
    out = []
    for n in (3, 2):
        combos = [c for c in combinations(liked, n) if parts_of(mix_key(c))]
        combos.sort(key=lambda c: (-min(t.score[k] for k in c), c))
        out += [mix_key(c) for c in combos]
    return out


def _core(title: str) -> str:
    """프로그램 이름 → ZONE 이름의 앞부분 (마지막 낱말, '기행' → '여행')."""
    word = re.sub(r"[\[\]()<>「」『』'\"!?·,.]", " ", title).split()
    core = word[-1] if word else title
    if core.endswith("기행"):
        core = core[: -len("기행")] + "여행"
    return core


def name_from(anchor: str | None, parts: tuple[str, ...]) -> str:
    if not anchor:
        return default_name(parts)
    core = _core(anchor)
    if "travel" in parts and not core.endswith("여행"):
        core += " 여행"
    return f"{core} ZONE"


@dataclass
class MixSuggestion:
    key: str
    name: str
    parts: tuple[str, ...]
    items: int
    bridge: int  # 두 ZONE 이상에 걸친 방송 수
    preview: list  # 오늘 조합 편성 앞 몇 칸 (Entry)
    anchor: str | None = None  # 이름을 따온 '이어 주는 방송'
    anchor_from: str = "none"  # watched(그분이 본 방송) | today(오늘 편성) | none(기본 이름)
    scores: dict | None = None  # 조합 ZONE 별 취향 점수 (반올림)


def part_hits(topic: ZoneTopic, item) -> int:
    return sum(t.matches(item) for t in topic.parts)


def side_counts(topic: ZoneTopic, entries) -> tuple[int, ...]:
    """(ZONE 마다 그 ZONE 에 드는 칸 수 …, 두 ZONE 이상에 걸친 칸 수)."""
    per = [sum(1 for e in entries if t.matches(e.source)) for t in topic.parts]
    return (*per, sum(1 for e in entries if part_hits(topic, e.source) >= 2))


def suggest(
    i, logs: list[WatchLog], have_keys: set[str], rejected: dict[str, date], now: datetime
) -> MixSuggestion | None:
    """오늘의 조합 ZONE 제안 하나 (없으면 None). i = zone_core.load 결과."""
    t = taste_of(logs, i.day)
    for key in liked_combos(t):
        if key in have_keys or (key in rejected and (i.day - rejected[key]).days < config.ZONE_REJECT_DAYS):
            continue
        parts = parts_of(key)
        topic = topic_of(key)
        plan = build_zone_plan(i, topic, now)
        *per, bridge = side_counts(topic, plan.entries)
        if len(plan.entries) < config.MIX_MIN_ITEMS or min(per) == 0 or (len(parts) == 3 and bridge == 0):
            continue  # 콘텐츠 부족 → 이 조합은 오늘 안 냄
        watched = [(w, a) for a, w in t.anchors.items() if len(t.anchor_hits[a] & set(parts)) >= 2]
        if watched:
            anchor, how = max(watched)[1], "watched"
        else:
            today = [e for e in plan.entries if part_hits(topic, e.source) >= 2]
            anchor, how = (today[0].title, "today") if today else (None, "none")
        return MixSuggestion(
            key,
            name_from(anchor, parts),
            parts,
            len(plan.entries),
            bridge,
            plan.entries[:3],
            anchor,
            how,
            {k: round(t.score[k]) for k in parts},
        )
    return None


# D105 이름 호환 (평가·옛 테스트)
def taste_by_category(logs: list[WatchLog], today: date) -> dict[str, tuple[float, int]]:
    t = taste_of(logs, today)
    return {k: (t.score[k], t.days.get(k, 0)) for k in t.score}
