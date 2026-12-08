"""ZONE 전용 편성표 (Z1, 결정 D58 · 설계/ZONE_설계.md). 관심사 하나(요리·송미란 …)만 모아 '지금 ~ 취침'을 짠다.

하루표와 별개 — 하루표(build_plan)·plan_items 는 건드리지 않고, ZONE 에 들어온 그때 계산해서 보여 준다.
점수·DP·규칙·이유는 하루표 함수를 그대로 쓰고(import 만), 하루표용 장치(대표 방송·장르 비율·새로 추천·배경·
채널 유지·시청 시간대·하루 시간 상한·'오늘은 그만 볼래')는 쓰지 않는다. 직접 들어온 시청이라서.

| 단계 | 규칙 |
| 주제 | 장르·시리즈·출연자·제목 키워드 중 하나라도 맞으면 (합집합) |
| 규칙 | exclude·skip_today 막음 (M2). rest_day 는 무시 (직접 진입이 나중 행동) |
| 시간 | 지금 이후 시작, 이미 시작했으면 이어 보기 조건(gaps.can_join) · 취침 전 시작 · 고정 비움 시간 시작 X |
| 번호 | 채널 번호 없는 방송 X (M8) |
| 배치 | 하루표와 같은 점수, 겹치지 않게 DP (기준점 0, 예산 없음), 같은 회차 1번 |
| 빈 시간 | SHORT_GAP_MIN 이상이면 주제 맞는 LG/VOD 점수 순 (같은 콘텐츠 1번), 더 짧으면 비움 |
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from ..models.db import LgContent, Program, WatchLog
from . import config, zone_core, zone_fav, zone_recent, zone_signal, zone_tags
from .breaks import after_breaks, in_break, parse_breaks
from .gaps import can_join
from .genres import episode_key, genres_of
from .plan import Entry, Plan
from .planner import wake_and_sleep
from .reason import explain
from .selection import Candidate, select_best
from .service import DayInputs

NO_TOPIC = "주제에 맞는 방송·LG 콘텐츠가 없음"
ALL_BLOCKED = "주제 콘텐츠가 전부 규칙('안 볼래'·'다른 거')이나 채널 번호 없음으로 빠짐"
NO_TIME = "취침 전까지 남은 시간에 넣을 주제 콘텐츠가 없음"


@dataclass(frozen=True)
class ZoneTopic:
    """ZONE 주제. 칸이 여럿이면 합집합 (요리 + 송미란 = 요리 전부 + 송미란 나오는 전부). 키워드는 제목에서만."""

    name: str
    genres: tuple[str, ...] = ()
    series: tuple[str, ...] = ()
    cast: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    tags: tuple[
        str, ...
    ] = ()  # 세부 주제 (D97, zone_tags 가 방송마다 붙임). 편성표 장르에 없는 '추억' 같은 주제용
    # 두 취향을 합친 ZONE 이면 그 두 주제 (D105 zone_mix). 둘 다 맞는 방송을 먼저
    parts: tuple["ZoneTopic", ...] = ()
    # 합친 ZONE 에서 (parts 몇 번째, 가산점) — 한쪽이 너무 적을 때 build_zone_plan 이 씀
    lift: tuple[int, float] = (0, 0.0)
    ref: str = ""  # cat:travel | zone:3 — 이 ZONE 에서 고른 방향(zone_signal)을 찾는 열쇠. 미리 보기처럼 저장 안 된 주제는 ""

    def matches(self, item: Program | LgContent) -> bool:
        return (
            any(g in self.genres for g in genres_of(item))
            or (bool(self.tags) and any(t in self.tags for t in zone_tags.tags_of(item)))
            or getattr(item, "series_key", None) in self.series
            or any(c in self.cast for c in item.cast or [])
            or any(k and k in item.title for k in self.keywords)
        )


def category_topic(c: dict) -> ZoneTopic:
    """config.CATEGORY_ZONES 한 줄 → 주제. facets(세부 주제)가 있으면 그 표시가 붙은 방송도 이 ZONE 에 든다."""
    return ZoneTopic(
        name=c["name"],
        genres=tuple(c["genres"]),
        keywords=tuple(c["keywords"]),
        tags=tuple(c.get("facets", ())),
        ref=f"cat:{c['key']}",
    )


def usable_programs(
    i: DayInputs, programs: list[Program], now: datetime
) -> tuple[dict, dict[str, str], bool]:
    """지금 ZONE 에 넣을 수 있는 방송 고르기 (규칙·채널 번호·시간). ZONE 편성과 '만들기 칩'(zone_shelf)이 같이 씀.
    → ({방송 id: (방송, 점수)}, {빠진 방송 id: 이유}, 규칙·번호를 통과한 방송이 하나라도 있었나)"""
    _, sleep = wake_and_sleep(i.senior, i.day)
    breaks = parse_breaks(i.senior)
    numbered = i.numbered_channels
    dropped: dict[str, str] = {}
    allowed_any = False
    scored = {}
    for p in programs:
        if i.rules.blocks(p.series_key, genres_of(p)) or (
            numbered is not None and p.channel_id not in numbered
        ):
            dropped[p.id] = "규칙·채널 번호"
            continue
        allowed_any = True
        begin = max(p.start, now)
        if not can_join(p, now):
            dropped[p.id] = "이미 지남"
        elif not (p.start < sleep and begin < sleep):
            dropped[p.id] = "취침 뒤"
        elif in_break(begin, breaks):
            dropped[p.id] = "고정 비움 시간"
        else:
            scored[p.id] = p
    scores = zone_core.score_programs(i, scored.values())
    return {k: (p, scores[k]) for k, p in scored.items()}, dropped, allowed_any


def usable_lg(i: DayInputs, lgs: list[LgContent]) -> list[LgContent]:
    return [c for c in lgs if not i.rules.blocks(c.id, genres_of(c))]


def build_zone_plan(i: DayInputs, topic: ZoneTopic, now: datetime) -> Plan:
    """지금(now) ~ 취침의 ZONE 편성표. plan_items 에 저장하지 않는다.
    합친 ZONE(topic.parts, D105)은 한쪽 주제가 편성 분의 MIX_SIDE_MIN 보다 적으면 그쪽을 조금씩 올려 다시 짬 (둘 다 보이게)."""
    plan = _build_zone_plan(i, topic, now)
    if len(topic.parts) < 2:
        return plan
    need = config.MIX_SIDE_MIN * 2 / len(topic.parts)  # 2개 조합 30%, 3개 조합 20%
    weak = side_shares(topic, plan)
    if weak is None or weak[1] >= need:
        return plan
    for step in range(1, config.MIX_SIDE_STEPS + 1):
        plan = _build_zone_plan(i, replace(topic, lift=(weak[0], step * config.MIX_SIDE_LIFT)), now)
        if (side_shares(topic, plan, weak[0]) or (0, 0.0))[1] >= need:
            break
    return plan


def side_shares(topic: ZoneTopic, plan: Plan, side: int | None = None) -> tuple[int, float] | None:
    """합친 ZONE 편성에서 (덜 나온 쪽 또는 side, 그쪽 주제가 차지하는 편성 분 비율). 편성이 비면 None."""
    total = sum(e.minutes for e in plan.entries)
    if not total:
        return None
    shares = [sum(e.minutes for e in plan.entries if t.matches(e.source)) / total for t in topic.parts]
    k = side if side is not None else min(range(len(shares)), key=lambda n: (shares[n], n))
    return k, shares[k]


def _build_zone_plan(i: DayInputs, topic: ZoneTopic, now: datetime) -> Plan:
    _, sleep = wake_and_sleep(i.senior, i.day)
    breaks = parse_breaks(i.senior)
    # 이 ZONE 에서 고른 방향 (D97): 그 세부 주제 방송을 먼저 넣고, '새롭게'로 고른 이웃 주제는 ZONE 밖 방송이어도 들인다
    push = zone_signal.weights(i.signals, topic.ref, i.day)

    recent = zone_recent.shares(i.recent_logs, topic, i.day)  # 어제 그 ZONE 안에서 본 것 (D104)

    def pushed(x) -> float:
        return max((push.get(t, 0.0) for t in zone_tags.tags_of(x)), default=0.0) if push else 0.0

    on_topic = sorted(
        (p for p in i.programs if topic.matches(p) or pushed(p)), key=lambda p: (p.start, p.channel_id, p.id)
    )
    lgs = sorted((c for c in i.lg_contents if topic.matches(c) or pushed(c)), key=lambda c: c.id)
    scored, dropped, allowed_any = usable_programs(i, on_topic, now)
    usable_lgs = usable_lg(i, lgs)
    allowed_any = allowed_any or bool(usable_lgs)

    # 좋아한다고 정한 종목·팀·가수가 나오는 방송은 이 ZONE 편성에서 먼저 (D86). 종합 하루표 점수는 그대로
    liked = {p.id: zone_fav.hits(p, i.favorites) for p, _ in scored.values()} if i.favorites else {}

    def bridge(p: Program) -> float:  # 합친 ZONE: 두 주제에 다 드는 방송 먼저 + 덜 나온 쪽 올림 (D105)
        if not topic.parts:
            return 0.0
        hits = [t.matches(p) for t in topic.parts]
        up = topic.lift[1] if hits[topic.lift[0]] else 0.0
        k = sum(hits)  # 걸친 ZONE 수만큼 (2개 조합에서 둘 다 = 다 줌, 3개 조합에서 둘 = 절반)
        return (config.MIX_BRIDGE_BOOST * (k - 1) / (len(hits) - 1) if k >= 2 else 0.0) + up

    def rank(p: Program, s) -> float:
        event = config.ZONE_EVENT_BOOST if zone_fav.big_event(p) else 0.0  # 특별한 대회 생중계만 끼워 넣음
        fav = config.ZONE_FAVORITE_BOOST if liked.get(p.id) else 0.0
        return s.score + event + fav + pushed(p) + zone_recent.boost(recent, p) + bridge(p)

    # 같은 회차는 점수 높은 것 하나만 (같으면 이른 시작 → ID)
    best_of: dict[str, tuple] = {}
    for p, s in sorted(scored.values(), key=lambda ps: (-rank(*ps), ps[0].start, ps[0].id)):
        if episode_key(p) in best_of:
            dropped[p.id] = "같은 회차"
        else:
            best_of[episode_key(p)] = (p, s)
    cands = [
        Candidate(
            key=p.id,
            start=p.start,
            end=p.end,
            score=rank(p, s),
            floor=0.0,
            genre=p.genre,
            series_key=p.series_key,
            episode=p.episode,
            channel_id=p.channel_id,
            payload=(p, s),
        )
        for p, s in best_of.values()
    ]
    chosen = select_best(cands)
    picked = {c.key for c in chosen}
    for c in cands:
        if c.key not in picked:
            dropped[c.key] = "겹침"
    entries = [
        Entry(p.id, p.channel_id, p.title, p.start, p.end, s.score, "pick", scored=s, source=p)
        for p, s in (c.payload for c in chosen)
    ]
    entries += _fill_with_lg(entries, usable_lgs, i, now, sleep, breaks)
    entries.sort(key=lambda e: (e.start, e.program_id))

    favorite = i.profile.favorite_genre()
    knows_taste = i.profile.knows_taste
    for e in entries:
        r = explain(e, knows_taste, favorite)
        e.reason, e.basis = r.text, r.basis
        if liked.get(e.program_id):
            e.reason = f"좋아한다고 정하신 {liked[e.program_id][0][1]} 방송이에요"
        elif e.source is not None and zone_fav.big_event(e.source):
            e.reason = "큰 대회 생중계라 넣었어요"
        elif e.source is not None and pushed(e.source):
            tag = next(t for t in zone_tags.tags_of(e.source) if t in push)
            e.reason = f"더 보고 싶다고 하신 {config.ZONE_FACETS[tag]['say']} 방송이에요"
    notes = {}
    if not entries:
        notes["ZONE"] = NO_TOPIC if not (on_topic or lgs) else (NO_TIME if allowed_any else ALL_BLOCKED)
    return Plan(
        entries=entries,
        floor=0.0,
        budget_min=max(0.0, (sleep - now).total_seconds() / 60),
        hours=set(range(24)),
        knows_taste=knows_taste,
        favorite_genre=favorite,
        scores={p.id: s.score for p, s in scored.values()},
        dropped={k: v for k, v in dropped.items() if k not in picked},
        notes=notes,
        day=i.day,
    )


def _fill_with_lg(
    picks: list[Entry], lgs: list[LgContent], i: DayInputs, now: datetime, sleep: datetime, breaks
) -> list[Entry]:
    """방송 사이 빈 시간(지금 ~ 취침)이 SHORT_GAP_MIN 분 이상이면 주제 LG/VOD 를 점수 순으로 (같은 콘텐츠 1번).
    LG채널(실시간)은 빈 시간이 길이보다 짧아도 들어가고 빈 시간만큼만 봄 (D68, 사용자 11/29: ZONE 빈 시간은 LG채널 관련 분야로).
    점수가 같으면 ID 순. 고정 비움 시간에는 시작하지 않음 (끝난 뒤로 미룸)."""
    out: list[Entry] = []
    used: set[str] = set()
    t = now
    for nxt in [*sorted(picks, key=lambda e: e.start), None]:
        gap_end = min(nxt.start, sleep) if nxt else sleep
        while True:
            t = after_breaks(t, breaks)
            room = (gap_end - t).total_seconds() / 60
            if room < config.SHORT_GAP_MIN:
                break
            fits = [
                (c, zone_core.score_lg(i, c, t))
                for c in lgs
                if c.id not in used and (c.duration_min <= room + 1e-9 or c.source == "LG채널")
            ]
            if not fits:
                break
            c, s = min(fits, key=lambda cs: (-cs[1].score, cs[0].id))
            # LG채널은 계속 트는 실시간 채널이라 빈 시간이 짧으면 그만큼만 봄 (D68). VOD 는 한 편 길이 그대로
            end = t + timedelta(minutes=min(c.duration_min, room))
            out.append(Entry(c.id, c.source, c.title, t, end, s.score, "lg", scored=s, source=c))
            used.add(c.id)
            t = end
        if nxt:
            t = max(t, nxt.end)
    return out


def suggest_zones(
    logs: list[WatchLog],
    existing: list[ZoneTopic],
    today: date,
    rejected: dict[tuple[str, str], date] | None = None,
) -> list[ZoneTopic]:
    """반복 시청 → ZONE 제안 (하루 1개). 최근 ZONE_SUGGEST_DAYS 일 동안 직접 고른(chosen) 기록만 세서,
    장르·출연자별로 본 날 ≥ ZONE_SUGGEST_MIN_DAYS 이고 시청 합 ≥ ZONE_SUGGEST_MIN_MINUTES 인 것 중 합 1위
    (같으면 이름 순). 첫날 관심사·틀어만 놓기·5분 미만·취소는 안 셈. 이미 같은 주제 ZONE 이 있으면 뺌.
    rejected = {(종류 genre|cast, 값): 마지막 거절 날짜} — 거절 뒤 ZONE_REJECT_DAYS 일 동안은 다시 제안 안 함 (Z2)."""
    days: dict[tuple[str, str], set[date]] = {}
    minutes: dict[tuple[str, str], float] = {}
    for lg in logs:
        d = lg.started_at.date()
        if (
            lg.how_started != "chosen"
            or lg.cancelled
            or lg.watched_min < config.MIN_WATCH_MIN
            or not (0 < (today - d).days <= config.ZONE_SUGGEST_DAYS)
        ):
            continue
        keys = [("genre", g) for g in genres_of(lg)] + [("cast", c) for c in lg.cast or []]
        for k in keys:
            days.setdefault(k, set()).add(d)
            minutes[k] = minutes.get(k, 0.0) + lg.watched_min
    have = {("genre", g) for z in existing for g in z.genres} | {
        ("cast", c) for z in existing for c in z.cast
    }
    ok = [
        k
        for k in days
        if len(days[k]) >= config.ZONE_SUGGEST_MIN_DAYS
        and minutes[k] >= config.ZONE_SUGGEST_MIN_MINUTES
        and k not in have
        and not (k in (rejected or {}) and (today - rejected[k]).days < config.ZONE_REJECT_DAYS)
    ]
    if not ok:
        return []
    kind, name = min(ok, key=lambda k: (-minutes[k], k[1], k[0]))
    if kind == "genre":
        return [ZoneTopic(name=f"{name} ZONE", genres=(name,))]
    return [ZoneTopic(name=f"{name} ZONE", cast=(name,))]
