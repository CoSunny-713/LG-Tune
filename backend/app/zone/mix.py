"""취향을 조합한 ZONE (jinhyeok D106 을 옮김, 12/8 사용자).

사용자 설명(12/8): "장르, 최근 자주 본 방송, 요청하고 오래 머무르면서 본 방송 — 그런 취향들을 조합해서
요리+추억+여행 → 백반여행 ZONE 처럼 각자의 취향을 만드는 ZONE". 12/8 밤: 이름은 감성 이름 기준(copy.json).

1. 취향 점수 (조합 재료 테마마다, 최근 SUGGEST_DAYS 일, 5분 미만·취소 뺌)
   머문 시간(한 편 30분까지) × 직접 골라 봄 W_CHOSEN × 30분 이상 W_LONG × 같은 프로그램 FREQ_DAYS 일 이상 W_FREQ
   좋아하는 테마 = 점수 ≥ MIX_MIN_MINUTES 이고 본 날 ≥ MIX_MIN_DAYS 이고, 그 테마만인 방송으로 본 무게가 MIX_OWN_SHARE 이상
   (요리·여행에 걸친 방송만 보는 요리 애호가에게 여행 조합을 권하지 않게)
2. 조합: 3개부터, 그다음 2개. 조합 안 가장 약한 점수가 큰 순
3. 내놓는 조건 (지어내지 않음): 오늘 조합 편성 MIX_MIN_ITEMS 편 이상, 테마마다 1편 이상,
   3개 조합은 두 테마 이상에 걸친 '다리 방송' 1편 이상
4. 이름: 감성 이름 copy.json (12/8 밤 사용자 네이밍 기준, 예: 주말에 옛 동네로 떠나는 날).
   그분이 본 '이어 주는 방송'(두 테마 이상에 걸친 것, 가장 많이 본 것)은 이유 한 줄에 씀 ('백반기행'처럼 …)
"""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from . import config
from .planner import Slot, build
from .reader import DayView, Log
from .themes import BY_KEY, THEMES, Theme, in_theme, title_of

ORIGIN = "mix:"
COPY_FILE = Path(__file__).parent / "copy.json"
MIX_KEYS = tuple(t.key for t in THEMES if t.mixable)


def mix_key(keys) -> str:
    return "+".join(sorted(keys))


def parts_of(key: str) -> tuple[str, ...] | None:
    parts = tuple(sorted(dict.fromkeys(key.split("+"))))
    if not 2 <= len(parts) <= 3 or not set(parts) <= set(MIX_KEYS):
        return None
    return parts


def themes(parts: tuple[str, ...]) -> list[Theme]:
    return [BY_KEY[k] for k in parts]


@lru_cache(maxsize=1)
def copy_table() -> dict:
    """copy.json: 기본 주제 6개 + 2·3개 조합 35가지의 감성 이름·소개 한 줄."""
    return json.loads(COPY_FILE.read_text(encoding="utf-8"))


def default_name(parts: tuple[str, ...]) -> str:
    row = copy_table()["mixes"].get(mix_key(parts))
    return row["name"] if row else "·".join(BY_KEY[k].short for k in parts) + " ZONE"


def theme_intro(key: str) -> str:
    return copy_table()["themes"].get(key, {}).get("intro", "")


def intro_of(parts: tuple[str, ...]) -> str:
    row = copy_table()["mixes"].get(mix_key(parts))
    return row["intro"] if row else "자주 보신 방송을 한데 모았어요."


def key_of_origin(origin: str | None) -> str | None:
    return origin[len(ORIGIN) :] if origin and origin.startswith(ORIGIN) else None


@dataclass
class Taste:
    score: dict[str, float]
    days: dict[str, int]
    anchors: dict[str, float]  # 두 테마 이상에 걸친 프로그램 이름 → 가중 머문 시간
    anchor_hits: dict[str, set[str]]
    own: dict[str, float]  # 그 테마'만'인 방송(다른 조합 재료 테마 아님)으로 본 무게


def taste_of(logs: list[Log], today: date) -> Taste:
    ok = [
        lg
        for lg in logs
        if not lg.cancelled
        and lg.watched_min >= config.MIN_WATCH_MIN
        and 0 < (today - lg.started_at.date()).days <= config.SUGGEST_DAYS
    ]
    seen_days: dict[str, set] = defaultdict(set)
    for lg in ok:
        seen_days[lg.series_key].add(lg.started_at.date())
    score: dict[str, float] = defaultdict(float)
    days: dict[str, set] = defaultdict(set)
    anchors: dict[str, float] = defaultdict(float)
    anchor_hits: dict[str, set[str]] = {}
    own: dict[str, float] = defaultdict(float)
    for lg in ok:
        hit = {k for k in MIX_KEYS if in_theme(BY_KEY[k], lg)}
        if not hit:
            continue
        w = min(lg.watched_min, config.CAP_MIN)
        if lg.how_started == "chosen":
            w *= config.W_CHOSEN
        if lg.watched_min >= config.CAP_MIN:
            w *= config.W_LONG
        if len(seen_days[lg.series_key]) >= config.FREQ_DAYS:
            w *= config.W_FREQ
        for k in hit:
            score[k] += w
            days[k].add(lg.started_at.date())
        if len(hit) == 1:
            own[next(iter(hit))] += w
        if len(hit) >= 2:
            anchors[title_of(lg)] += w
            anchor_hits[title_of(lg)] = hit
    return Taste(dict(score), {k: len(v) for k, v in days.items()}, dict(anchors), anchor_hits, dict(own))


def liked_combos(t: Taste) -> list[str]:
    liked = sorted(
        k
        for k in t.score
        if t.score[k] >= config.MIX_MIN_MINUTES
        and t.days.get(k, 0) >= config.MIX_MIN_DAYS
        and t.own.get(k, 0.0) >= config.MIX_OWN_SHARE * t.score[k]
    )
    out = []
    for n in (3, 2):
        combos = sorted(combinations(liked, n), key=lambda c: (-min(t.score[k] for k in c), c))
        out += [mix_key(c) for c in combos]
    return out


@dataclass
class Suggestion:
    key: str
    name: str
    parts: tuple[str, ...]
    slots: list[Slot]
    bridge: int
    anchor: str | None
    anchor_from: str  # watched | today | none
    scores: dict[str, int]


def suggest(
    view: DayView, have: set[str], rejected: dict[str, date], now: datetime | None = None
) -> Suggestion | None:
    t = taste_of(view.logs, view.day)
    for key in liked_combos(t):
        if any(set(key.split("+")) <= set(h.split("+")) for h in have) or (
            key in rejected and (view.day - rejected[key]).days < config.REJECT_DAYS
        ):
            continue
        parts = parts_of(key)
        slots = build(view, themes(parts), now=now)
        per = [sum(1 for s in slots if k in s.themes) for k in parts]
        bridge = sum(1 for s in slots if len(s.themes) >= 2)
        if len(slots) < config.MIX_MIN_ITEMS or min(per) == 0 or (len(parts) == 3 and bridge == 0):
            continue
        watched = [(w, a) for a, w in t.anchors.items() if len(t.anchor_hits[a] & set(parts)) >= 2]
        if watched:
            anchor, how = max(watched)[1], "watched"
        else:
            today = [s for s in slots if len(s.themes) >= 2]
            anchor, how = (today[0].program.title, "today") if today else (None, "none")
        return Suggestion(
            key,
            default_name(parts),
            parts,
            slots,
            bridge,
            anchor,
            how,
            {k: round(t.score[k]) for k in parts},
        )
    return None
