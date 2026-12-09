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
   12/9 사용자: 비중으로 주 주제 1(조합 안 무게 1위) + 부 주제 1~2(각 MIX_SUB_SHARE 이상)를 정하고, 그 열쇠('travel>food+memory')
   마다 하드코딩한 레트로 이름·소개(copy.json ordered 324가지, 12/9 오후 동물 추가 전 224)와 기능(주 주제 2개 + 부 주제마다 1개)을 그대로 냄
   그분이 본 '이어 주는 방송'(두 테마 이상에 걸친 것, 가장 많이 본 것)은 이유 한 줄에 씀 ('백반기행'처럼 …)
"""

import json
from collections import defaultdict
from dataclasses import dataclass, field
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


def split_key(key: str) -> tuple[str | None, tuple[str, ...]]:
    """'travel>food+memory'(주 주제 > 부 주제) 또는 'food+memory+travel'(순서 없음) → (주 주제 | None, 정렬한 재료)."""
    main, _, rest = key.rpartition(">")
    parts = tuple(sorted(dict.fromkeys([*([main] if main else []), *rest.split("+")])))
    return (main or None), parts


def parts_of(key: str) -> tuple[str, ...] | None:
    _, parts = split_key(key)
    if not 2 <= len(parts) <= 3 or not set(parts) <= set(MIX_KEYS):
        return None
    return parts


def main_of(key: str) -> str | None:
    main, parts = split_key(key)
    return main if main in parts and parts_of(key) else None


def copy_key(main: str, parts) -> str:
    """주 주제가 있는 열쇠 (copy.json ordered 의 키): 'travel>food+memory'."""
    return main + ">" + "+".join(sorted(k for k in parts if k != main))


def themes(parts: tuple[str, ...]) -> list[Theme]:
    return [BY_KEY[k] for k in parts]


@lru_cache(maxsize=1)
def copy_table() -> dict:
    """copy.json: 기본 주제 6개 + 2·3개 조합 35가지의 감성 이름·소개 한 줄."""
    return json.loads(COPY_FILE.read_text(encoding="utf-8"))


def _row(parts: tuple[str, ...], main: str | None) -> dict | None:
    t = copy_table()
    return (t["ordered"].get(copy_key(main, parts)) if main else None) or t["mixes"].get(mix_key(parts))


def default_name(parts: tuple[str, ...], main: str | None = None) -> str:
    """주 주제가 있으면 ordered(324가지) 이름, 없으면 순서 없는 120가지 이름."""
    row = _row(parts, main)
    return row["name"] if row else "·".join(BY_KEY[k].short for k in parts) + " ZONE"


def theme_features(key: str) -> list[str]:
    row = copy_table()["features"].get(key)
    return [name for name, _ in row["main"]] if row else []


def features_of(parts: tuple[str, ...], main: str | None) -> list[str]:
    """조합 ZONE 기능 = 주 주제 기능 2개 + 부 주제마다 1개 (copy.json features).
    드라마·예능·뉴스는 기능 없음(12/9 사용자) → 그 주제 몫은 비워 둠."""
    f = copy_table()["features"]
    main = main or parts[0]
    out = theme_features(main)
    return out + [f[k]["sub"][0] for k in parts if k != main and k in f]


def theme_intro(key: str) -> str:
    return copy_table()["themes"].get(key, {}).get("intro", "")


def intro_of(parts: tuple[str, ...], main: str | None = None) -> str:
    row = _row(parts, main)
    return row["intro"] if row else "자주 보신 방송을 한데 모았어요."


def ranked(parts: tuple[str, ...], score: dict[str, float]) -> tuple[str, dict[str, float]]:
    """주 주제(무게 1위, 같으면 MIX_KEYS 순)와 재료마다 비중 (조합 안 무게 합 = 1)."""
    tot = sum(score.get(k, 0.0) for k in parts) or 1.0
    shares = {k: score.get(k, 0.0) / tot for k in parts}
    main = min(parts, key=lambda k: (-score.get(k, 0.0), MIX_KEYS.index(k)))
    return main, shares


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
    main: str = ""
    shares: dict[str, float] = field(default_factory=dict)

    @property
    def copy_key(self) -> str:
        return copy_key(self.main, self.parts)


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
        main, shares = ranked(parts, t.score)
        if (
            min(shares.values()) < config.MIX_SUB_SHARE
        ):  # 부 주제가 너무 작으면 이 조합은 건너뜀 (더 작은 조합이 뒤에 옴)
            continue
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
            default_name(parts, main),
            parts,
            slots,
            bridge,
            anchor,
            how,
            {k: round(t.score[k]) for k in parts},
            main,
            shares,
        )
    return None
