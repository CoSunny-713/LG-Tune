"""ZONE 빈 구간 채우기: 실시간(적합한 것만)을 놓고 남는 시간을 LG채널·유튜브 영상으로 개인화해 채운다.

- 영상 후보: video_pool.json 유튜브 (그 테마가 없으면 demo_videos.json) + LG채널 (lg_contents·lgch_samples.json, 전부 가상 샘플
  → sample=True, 채널 번호 없음)
- 영상 점수(그분 기준) = 기본 + 즐겨 본 세부 주제 + 즐겨 본 프로그램 + 고른 더 깊게·새롭게 − 최근 편성 감점 + 사람·날 흔들기
- 구간마다 Σ(점수+FILL_PER_MIN)×분 − 개수·출처 전환 벌점 이 가장 큰 조합 (최대 GAP_MAX_ITEMS). 큰 구간부터
- LG채널은 남는 시간의 LG_SHARE_MAX 까지. 하루 같은 영상 한 번. 모자라면 비워 둠 (되풀이하지 않음)
- 반복 피하기 (저장·기억 없음): ① 영상을 묶음으로 나눠 날마다 다른 묶음을 먼저 ② 지난 날 편성을 같은 방식으로
  다시 계산해 나온 영상을 감점 (service.recent_videos). 지난 날의 지난 날까지는 안 따라가므로 가끔 겹칠 수 있음
광고는 ads.py 가 영상 사이·실시간 직전에 넣는다.
"""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from . import ads, config, demo_video, limits, taste, topic
from .planner import Signal, Slot, keys_of_slot, signal_weight
from .reader import DayView
from .themes import FACETS, Theme, facets_of, norm, themes_of, title_of

POOL_FILE = Path(__file__).parent / "video_pool.json"
LG_SAMPLE_FILE = Path(__file__).parent / "lgch_samples.json"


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
            if r.get("checked") and r.get("duration_sec") and not topic.is_off(r["zone"], r["id"]):
                out[r["zone"]].append(_video(r, r["zone"]))  # 주제 밖으로 고른 영상(topic_off.json)은 뺌
    for theme, rows in demo_video.by_zone().items():
        if theme not in out:
            out[theme] = [_video(v.model_dump(), theme) for v in rows if v.duration_sec]
    return {k: tuple(v) for k, v in out.items()}


@lru_cache(maxsize=1)
def lg_samples() -> tuple[Video, ...]:
    """지어낸 LG채널 샘플 (lgch_samples.json). 실제 콘텐츠가 아니다."""
    if not LG_SAMPLE_FILE.exists():
        return ()
    return tuple(
        Video(
            id=r["id"],
            source="lgch",
            title=r["title"],
            channel="LG채널",
            program="",
            facets=tuple(r.get("facets", ())),
            themes=(r["zone"],),
            minutes=float(r["duration_min"]),
            sample=True,
        )
        for r in json.loads(LG_SAMPLE_FILE.read_text(encoding="utf-8"))["items"]
    )


def sample_title(title: str) -> str:
    """lg_contents 는 가상 샘플 → 화면 제목 앞에 표시 (DB 는 안 고침)."""
    return title if title.startswith("[샘플]") else f"[샘플] {title}"


def lg_videos(rows: list) -> list[Video]:
    """lg_contents(가상 샘플). 재생 경로·채널 번호는 모르므로 비움."""
    return [
        Video(
            id=r.id,
            source="lgch",
            title=sample_title(r.title),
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
    for v in [*lg_videos(lg_rows), *lg_samples()]:
        if set(v.themes) & set(keys):
            out[v.id] = v
    return list(out.values())


# ── 영상 점수 ──


def _jitter(*parts: str) -> float:
    return int(hashlib.sha1("|".join(parts).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def scorer(view: DayView, parts: list[Theme], signals: list[Signal], recent: set[str]):
    """영상 → (그분 점수, 들어온 이유 한 줄)."""
    facet_w: dict[str, float] = defaultdict(float)
    seen: list[tuple[str, str, float]] = []  # (제목, 보여 줄 제목, 무게)
    for lg, w in taste.weights(taste.usable(view.logs, view.day, config.TASTE_DAYS)):
        seen.append((norm(title_of(lg)), title_of(lg), w))
        for f in facets_of(lg):
            facet_w[f] += w
    top = max(facet_w.values(), default=0.0)
    name = parts[0].short or parts[0].name
    memory = any(t.key == "memory" for t in parts)

    def liked_program(v: Video) -> tuple[str, float]:
        """즐겨 본 프로그램의 영상인가 → (프로그램 이름, 0~1). 영상의 program 칸, 없으면 제목에 본 프로그램 이름이 있는지."""
        got: dict[str, float] = defaultdict(float)
        p, title = norm(v.program), norm(v.title)
        for key, shown, w in seen:
            if p and p in key:
                got[v.program] += w
            elif len(key) >= 4 and key in title:
                got[shown] += w
        if not got:
            return "", 0.0
        best = max(got, key=lambda k: got[k])
        return best, min(1.0, got[best] / config.SERIES_FULL)

    def score(v: Video) -> tuple[float, str]:
        """이유는 실제로 점수를 올린 것 순서: 고른 세부 주제 → 즐겨 본 프로그램 → 자주 본 세부 주제 → 테마."""
        s = config.VIDEO_BASE
        chosen = often = ""
        facet = max(v.facets, key=lambda f: facet_w.get(f, 0.0), default=None)
        if facet and top and facet_w.get(facet):
            s += config.VIDEO_FACET_W * facet_w[facet] / top
            often = FACETS[facet]["say"] if facet in FACETS else ""
        program, liked = liked_program(v)
        s += config.VIDEO_SERIES_W * liked
        for sig in signals:
            weight = signal_weight(sig, view.day)
            if sig.facet in v.facets and weight > 0:
                s += config.VIDEO_SIGNAL_W * config.SIGNAL_BOOST[sig.direction] * weight
                chosen = FACETS[sig.facet]["say"] if sig.facet in FACETS else ""
        if memory and limits.is_old(
            v.title, v.program, v.channel, " ".join(f for f in v.facets if f == "옛드라마")
        ):
            s += config.VIDEO_OLD_BONUS  # 추억 ZONE 은 옛 가요·드라마 먼저
        if v.source == "lgch":
            s += config.VIDEO_LG_BONUS
        if chosen:
            why = f"고르신 ‘{chosen}’ 영상이에요"
        elif liked:
            why = f"즐겨 보시는 ‘{program}’ 영상이에요"
        elif often:
            why = f"자주 보신 ‘{often}’ 영상이에요"
        elif v.source == "lgch":
            why = "LG채널에서 골랐어요 (샘플)"
        else:
            why = f"{name} 주제 영상이에요"
        s += config.VIDEO_PERSON_JITTER * _jitter(view.senior.id, v.id)
        s += config.VIDEO_DAY_JITTER * _jitter(view.day.isoformat(), v.id)
        groups = config.VIDEO_REPEAT_DAYS + 1
        today = (
            view.day.toordinal() + int(_jitter(view.senior.id) * 0xFFFFFFFF)
        ) % groups  # 사람마다 다른 순서
        if int(_jitter("group", v.id) * 0xFFFFFFFF) % groups != today:
            s -= config.VIDEO_ROTATE_PENALTY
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


@lru_cache(maxsize=65536)
def keys_of(
    v: Video,
) -> list[tuple[str, str]]:  # 조합마다 다시 물어 기억해 둠 (12/11 첫 편성 속도, 결과는 같음)
    channel = "LG채널" if v.source == "lgch" else v.channel
    return limits.keys(v.program, channel, limits.is_stage(v.title, v.program, v.channel), v.facets)


def _within(combo: tuple, left) -> bool:
    """조합을 넣어도 프로그램·채널·무대 상한을 안 넘는가 (left: 묶음 → 남은 분)."""
    if left is None:
        return True
    used: dict[tuple[str, str], float] = defaultdict(float)
    for v in combo:
        for k in keys_of(v):
            used[k] += v.minutes
    return all(m <= left(k) for k, m in used.items())


def best_combo(
    pool: list[Video], scores: dict, minutes: float, lg_left: float, left=None
) -> tuple[Video, ...]:
    """구간(minutes)에 들어가는 조합 중 값이 가장 큰 것. 영상 사이 광고 자리를 빼고 잼."""
    fit = [
        v
        for v in pool
        if v.minutes <= minutes and (v.source != "lgch" or v.minutes <= lg_left) and _within((v,), left)
    ]
    fit.sort(key=lambda v: (-(scores[v.id][0] + config.FILL_PER_MIN) * v.minutes, v.id))
    short = sorted(fit, key=lambda v: (-scores[v.id][0], v.id))[: config.GAP_POOL // 3]  # 짧아도 점수 높은 것
    top = list({v.id: v for v in [*fit[: config.GAP_POOL], *short]}.values())
    best, best_value = (), 0.0
    for k in range(1, config.GAP_MAX_ITEMS + 1):
        room = minutes - (k - 1) * config.AD_RESERVE_SEC / 60
        for combo in combinations(top, k):
            if sum(x.minutes for x in combo) > room:
                continue
            if sum(x.minutes for x in combo if x.source == "lgch") > lg_left or not _within(combo, left):
                continue
            value = _value(combo, scores)
            if value > best_value:
                best, best_value = combo, value
    # 같은 출처끼리 이어지게, 그 안에서는 점수 순
    lead = {s: max(scores[x.id][0] for x in best if x.source == s) for s in {x.source for x in best}}
    return tuple(sorted(best, key=lambda x: (-lead[x.source], x.source, -scores[x.id][0], x.id)))


def video_ids(entries: list) -> set[str]:
    return {x.ref_id for x in entries if isinstance(x, Block) and x.source != "ad"}


def compose(
    view: DayView,
    parts: list[Theme],
    live: list[Slot],
    lg_rows: list,
    signals: list[Signal] = (),
    recent: frozenset[str] | set[str] = frozenset(),
) -> list[Slot | Block]:
    """하루 전체 편성 = 실시간 칸 + 영상 칸 + 광고 칸 (시작 순)."""
    keys = [t.key for t in parts]
    free = [
        g
        for g in gaps(live, view.wake, view.sleep)
        if (g[1] - g[0]).total_seconds() / 60 >= config.GAP_MIN_MIN
    ]
    pool = candidates(parts, lg_rows)
    score = scorer(view, parts, list(signals), set(recent))
    scores = {v.id: score(v) for v in pool}
    lg_left = config.LG_SHARE_MAX * sum((b - a).total_seconds() / 60 for a, b, _ in free)
    cap = limits.caps(view.wake, view.sleep, any(t.key == "memory" for t in parts))
    spent: dict[tuple[str, str], float] = defaultdict(float)  # 실시간이 먼저 쓴 몫
    for x in live:
        inside = (min(x.program.end, view.sleep) - max(x.program.start, view.wake)).total_seconds() / 60
        for k in keys_of_slot(x):
            spent[k] += max(inside, 0.0)

    def left(k: tuple[str, str]) -> float:
        return cap(k) - spent[k]

    used: set[str] = set()
    picked: dict[datetime, tuple[Video, ...]] = {}
    for a, b, _ in sorted(free, key=lambda g: (-(g[1] - g[0]), g[0])):  # 긴 구간부터
        rest = [v for v in pool if v.id not in used]
        combo = best_combo(rest, scores, (b - a).total_seconds() / 60, lg_left, left)
        picked[a] = combo
        used |= {v.id for v in combo}
        for v in combo:
            for k in keys_of(v):
                spent[k] += v.minutes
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
    return sorted([*live, *blocks], key=lambda x: x.program.start if isinstance(x, Slot) else x.start)
