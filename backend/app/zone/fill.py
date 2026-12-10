"""ZONE 빈 구간 채우기: 실시간(적합한 것만)을 놓고 남는 시간을 LG채널·유튜브 영상으로 개인화해 채운다.

- 영상 후보: video_pool.json 유튜브 (그 테마가 없으면 demo_videos.json) + lg_contents(LG채널, 가상 샘플 → sample=True, 채널 번호 없음)
- 영상 점수(그분 기준) = 기본 + 즐겨 본 세부 주제 + 즐겨 본 프로그램 + 고른 더 깊게·새롭게 − 최근 편성 감점 + 사람·날 흔들기
- 구간마다 Σ(점수+FILL_PER_MIN)×분 − 개수·출처 전환 벌점 이 가장 큰 조합 (최대 GAP_MAX_ITEMS). 큰 구간부터
- LG채널은 남는 시간의 LG_SHARE_MAX 까지. 하루 같은 영상 한 번. 모자라면 비워 둠 (되풀이하지 않음)
- '최근 편성'은 서버 메모리에만 기억한다 (DB 안 바꿈, 서버를 다시 켜면 잊음)
광고는 ads.py 가 영상 사이·실시간 직전에 넣는다.
"""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from . import ads, config, demo_video, taste
from .planner import Signal, Slot, signal_weight
from .reader import DayView
from .themes import FACETS, Theme, facets_of, norm, themes_of, title_of

POOL_FILE = Path(__file__).parent / "video_pool.json"


@dataclass(frozen=True)
class Video:
    id: str  # "yt:<영상 ID>" 또는 lg_contents.id
    source: str  # youtube | lgch
    title: str
    channel: str
    program: str
    facets: tuple[str, ...]
    themes: tuple[str, ...]
    minutes: float
    embed_url: str | None = None
    watch_url: str | None = None
    sample: bool = False


@dataclass
class Block:
    """편성표의 영상·광고 칸 (실시간 칸은 planner.Slot)."""

    start: datetime
    end: datetime
    source: str  # youtube | lgch | ad
    ref_id: str
    title: str
    channel: str
    themes: list[str]
    score: float
    why: str
    embed_url: str | None = None
    watch_url: str | None = None
    sample: bool = False

    @property
    def minutes(self) -> float:
        return (self.end - self.start).total_seconds() / 60


def _video(row: dict, theme: str) -> Video:
    vid = row["id"]
    return Video(
        id=f"yt:{vid}",
        source="youtube",
        title=row["title"],
        channel=row.get("channel", ""),
        program=row.get("program", ""),
        facets=tuple(row.get("facets", ())),
        themes=(theme,),
        minutes=row["duration_sec"] / 60,
        embed_url=row.get("embed_url") or f"https://www.youtube.com/embed/{vid}?rel=0",
        watch_url=row.get("watch_url") or f"https://www.youtube.com/watch?v={vid}",
    )


@lru_cache(maxsize=1)
def youtube_pool() -> dict[str, tuple[Video, ...]]:
    """테마 → 영상. video_pool.json 이 먼저, 거기 없는 테마(또는 파일이 없을 때)는 demo_videos.json."""
    out: dict[str, list[Video]] = defaultdict(list)
    if POOL_FILE.exists():
        for r in json.loads(POOL_FILE.read_text(encoding="utf-8"))["videos"]:
            if r.get("checked") and r.get("duration_sec"):
                out[r["zone"]].append(_video(r, r["zone"]))
    for theme, rows in demo_video.by_zone().items():
        if theme not in out:
            out[theme] = [_video(v.model_dump(), theme) for v in rows if v.duration_sec]
    return {k: tuple(v) for k, v in out.items()}


def lg_videos(rows: list) -> list[Video]:
    """lg_contents(가상 샘플). 재생 경로·채널 번호는 모르므로 비움."""
    return [
        Video(
            id=r.id,
            source="lgch",
            title=r.title,
            channel=r.source,
            program="",
            facets=facets_of(r),
            themes=tuple(themes_of(r)),
            minutes=float(r.duration_min),
            sample=True,
        )
        for r in rows
        if r.duration_min
    ]


def candidates(parts: list[Theme], lg_rows: list) -> list[Video]:
    keys = [t.key for t in parts]
    out: dict[str, Video] = {}
    for k in keys:
        for v in youtube_pool().get(k, ()):
            out.setdefault(v.id, v)
    for v in lg_videos(lg_rows):
        if set(v.themes) & set(keys):
            out[v.id] = v
    return list(out.values())


# ── 최근 편성한 영상 (메모리) ──
_HISTORY: dict[tuple[str, str], dict[date, frozenset[str]]] = {}


def recent_ids(senior_id: str, key: str, day: date) -> set[str]:
    got: set[str] = set()
    for d, ids in _HISTORY.get((senior_id, key), {}).items():
        if 0 < (day - d).days <= config.VIDEO_REPEAT_DAYS:
            got |= ids
    return got


def remember(senior_id: str, key: str, day: date, ids: set[str]) -> None:
    _HISTORY.setdefault((senior_id, key), {})[day] = frozenset(ids)


def forget() -> None:
    _HISTORY.clear()


# ── 영상 점수 ──


def _jitter(*parts: str) -> float:
    return int(hashlib.sha1("|".join(parts).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def scorer(view: DayView, parts: list[Theme], signals: list[Signal], recent: set[str]):
    """영상 → (그분 점수, 들어온 이유 한 줄)."""
    facet_w: dict[str, float] = defaultdict(float)
    seen: list[tuple[str, float]] = []
    for lg, w in taste.weights(taste.usable(view.logs, view.day, config.TASTE_DAYS)):
        seen.append((norm(title_of(lg)), w))
        for f in facets_of(lg):
            facet_w[f] += w
    top = max(facet_w.values(), default=0.0)
    name = parts[0].short or parts[0].name

    def score(v: Video) -> tuple[float, str]:
        s, why = config.VIDEO_BASE, f"{name} 주제 영상이에요"
        facet = max(v.facets, key=lambda f: facet_w.get(f, 0.0), default=None)
        if facet and top and facet_w.get(facet):
            s += config.VIDEO_FACET_W * facet_w[facet] / top
            if facet in FACETS:
                why = f"자주 보신 ‘{FACETS[facet]['say']}’ 영상이에요"
        if v.program:
            p = norm(v.program)
            liked = min(1.0, sum(w for t, w in seen if p in t) / config.SERIES_FULL)
            if liked:
                s += config.VIDEO_SERIES_W * liked
                why = f"즐겨 보신 ‘{v.program}’ 영상이에요"
        for sig in signals:
            if sig.facet in v.facets:
                s += config.VIDEO_SIGNAL_W * config.SIGNAL_BOOST[sig.direction] * signal_weight(sig, view.day)
                if sig.facet in FACETS and signal_weight(sig, view.day) > 0:
                    why = f"고르신 ‘{FACETS[sig.facet]['say']}’ 영상이에요"
        if v.source == "lgch":
            s += config.VIDEO_LG_BONUS
            why = "LG채널에서 골랐어요 (샘플)"
        s += config.VIDEO_PERSON_JITTER * _jitter(view.senior.id, v.id)
        s += config.VIDEO_DAY_JITTER * _jitter(view.day.isoformat(), v.id)
        if v.id in recent:
            s -= config.VIDEO_REPEAT_PENALTY
        return max(s, 0.01), why

    return score


# ── 빈 구간 ──


def gaps(live: list[Slot], start: datetime, end: datetime) -> list[tuple[datetime, datetime, bool]]:
    """[(시작, 끝, 바로 뒤가 실시간 방송인가)]."""
    out, t = [], start
    for x in live:
        a, b = max(x.program.start, start), min(x.program.end, end)
        if b <= a:
            continue
        if a > t:
            out.append((t, a, True))
        t = max(t, b)
    if end > t:
        out.append((t, end, False))
    return out


def _value(combo: tuple, scores: dict) -> float:
    v = sum((scores[x.id][0] + config.FILL_PER_MIN) * x.minutes for x in combo)
    sources = len({x.source for x in combo})
    return v - config.SWITCH_PENALTY * (len(combo) - 1) - config.SOURCE_PENALTY * (sources - 1)


def best_combo(pool: list[Video], scores: dict, minutes: float, lg_left: float) -> tuple[Video, ...]:
    """구간(minutes)에 들어가는 조합 중 값이 가장 큰 것. 영상 사이 광고 자리를 빼고 잼."""
    fit = [v for v in pool if v.minutes <= minutes and (v.source != "lgch" or v.minutes <= lg_left)]
    fit.sort(key=lambda v: (-(scores[v.id][0] + config.FILL_PER_MIN) * v.minutes, v.id))
    short = sorted(fit, key=lambda v: (-scores[v.id][0], v.id))[: config.GAP_POOL // 3]  # 짧아도 점수 높은 것
    top = list({v.id: v for v in [*fit[: config.GAP_POOL], *short]}.values())
    best, best_value = (), 0.0
    for k in range(1, config.GAP_MAX_ITEMS + 1):
        room = minutes - (k - 1) * config.AD_RESERVE_SEC / 60
        for combo in combinations(top, k):
            if sum(x.minutes for x in combo) > room:
                continue
            if sum(x.minutes for x in combo if x.source == "lgch") > lg_left:
                continue
            value = _value(combo, scores)
            if value > best_value:
                best, best_value = combo, value
    # 같은 출처끼리 이어지게, 그 안에서는 점수 순
    lead = {s: max(scores[x.id][0] for x in best if x.source == s) for s in {x.source for x in best}}
    return tuple(sorted(best, key=lambda x: (-lead[x.source], x.source, -scores[x.id][0], x.id)))


def compose(
    view: DayView, parts: list[Theme], live: list[Slot], lg_rows: list, signals: list[Signal] = ()
) -> list[Slot | Block]:
    """하루 전체 편성 = 실시간 칸 + 영상 칸 + 광고 칸 (시작 순)."""
    key = "+".join(sorted(t.key for t in parts))
    keys = [t.key for t in parts]
    free = [
        g
        for g in gaps(live, view.wake, view.sleep)
        if (g[1] - g[0]).total_seconds() / 60 >= config.GAP_MIN_MIN
    ]
    pool = candidates(parts, lg_rows)
    score = scorer(view, parts, list(signals), recent_ids(view.senior.id, key, view.day))
    scores = {v.id: score(v) for v in pool}
    lg_left = config.LG_SHARE_MAX * sum((b - a).total_seconds() / 60 for a, b, _ in free)
    used: set[str] = set()
    picked: dict[datetime, tuple[Video, ...]] = {}
    for a, b, _ in sorted(free, key=lambda g: (-(g[1] - g[0]), g[0])):  # 긴 구간부터
        combo = best_combo(
            [v for v in pool if v.id not in used], scores, (b - a).total_seconds() / 60, lg_left
        )
        picked[a] = combo
        used |= {v.id for v in combo}
        lg_left -= sum(v.minutes for v in combo if v.source == "lgch")
    breaks = ads.Breaks(view.senior.id, view.day, keys)
    blocks: list[Block] = []
    for a, b, live_after in free:
        cursor = a
        combo = picked.get(a, ())
        for i, v in enumerate(combo):
            end = cursor + timedelta(seconds=round(v.minutes * 60))
            s, why = scores[v.id]
            blocks.append(
                Block(
                    cursor, end, v.source, v.id, v.title, v.channel, [t for t in v.themes if t in keys],
                    round(s, 3), why, v.embed_url, v.watch_url, v.sample,
                )
            )  # fmt: skip
            cursor = end
            if i + 1 < len(combo):  # 영상 ↔ 영상
                rest = sum(round(x.minutes * 60) for x in combo[i + 1 :])
                room = (b - cursor).total_seconds() - rest
                got = breaks.take(cursor, min(room, config.AD_RESERVE_SEC))
                blocks += got
                cursor = got[-1].end if got else cursor
            elif live_after:  # 영상 → 실시간 직전
                idle = (b - cursor).total_seconds()
                got = breaks.take(cursor, idle)
                if got and idle <= config.AD_SNAP_MIN * 60:
                    shift = b - got[-1].end
                    for x in got:
                        x.start, x.end = x.start + shift, x.end + shift
                blocks += got
    remember(view.senior.id, key, view.day, used)
    return sorted([*live, *blocks], key=lambda x: x.program.start if isinstance(x, Slot) else x.start)
