"""ZONE 흐름 (API 가 부름). 팀 엔진은 reader 로 읽기만, 쓰는 건 ZONE 표뿐."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..engine.service import SeniorNotFound
from ..models.db import LgContent, Program, Senior
from . import config, demo_video, fill, mix, taste
from .contracts import (
    ZoneCard,
    ZoneChange,
    ZoneItem,
    ZoneListResponse,
    ZoneMixSuggestion,
    ZoneOtherResponse,
    ZoneScheduleResponse,
    ZoneSettings,
    ZoneTasteAsk,
    ZoneTasteOption,
)
from .models import Zone, ZoneRejection, ZoneSetting, ZoneSignal
from .planner import Signal, Slot, build, rank
from .reader import DayView, read_day
from .themes import BY_KEY, FACETS, GENRE_FACETS, THEMES, Theme, facets_of, in_theme


class ZoneNotFound(LookupError):
    pass


class BadRequest(ValueError):
    pass


@dataclass
class Ref:
    ref: str
    name: str
    sub: str
    kind: str  # theme | mix
    parts: list[Theme]
    zone: Zone | None = None
    main: str | None = None  # 조합 ZONE 의 주 주제 (12/9 비중 규칙, 옛 조합 ZONE 은 없음)


# ── 찾기 ──


def resolve(session: Session, senior_id: str, ref: str) -> Ref:
    if ref.startswith("theme:") and ref[6:] in BY_KEY:
        t = BY_KEY[ref[6:]]
        return Ref(ref, t.name, t.sub, "theme", [t])
    if ref.startswith("zone:") and ref[5:].isdigit():
        z = session.get(Zone, int(ref[5:]))
        key = mix.key_of_origin(z.origin) if z else None
        parts = mix.parts_of(key) if key else None
        if z and z.active and z.senior_id == senior_id and parts:
            main = mix.main_of(key)
            return Ref(
                ref,
                z.name,
                " + ".join(BY_KEY[k].short for k in sorted(parts, key=lambda k: k != main)),  # 주 주제 먼저
                "mix",
                mix.themes(parts),
                z,
                main,
            )
    raise ZoneNotFound(ref)


def _settings(session: Session, senior_id: str) -> dict[str, bool]:
    """ref → hidden (zone_settings 줄이 있는 테마만). hidden=False 줄 = 직접 고름(앞에 고정)."""
    rows = session.scalars(select(ZoneSetting).where(ZoneSetting.senior_id == senior_id))
    return {r.ref: r.hidden for r in rows if r.ref.startswith("theme:")}


def visibility(session: Session, senior_id: str, liked: set[str]) -> dict[str, str]:
    """테마 ref → featured | liked | pinned | hidden (12/9 사용자: 원하는 것만 앞에, 나머지는 숨겼다가 부르면 나옴).
    직접 숨김·고름(zone_settings)이 먼저, 그다음 기본 4개, 그다음 요즘 즐겨 봄(taste.liked_themes)."""
    rows = _settings(session, senior_id)
    out = {}
    for t in THEMES:
        ref = f"theme:{t.key}"
        if ref in rows:
            out[ref] = "hidden" if rows[ref] else "pinned"
        elif t.featured:
            out[ref] = "featured"
        else:
            out[ref] = "liked" if t.key in liked else "hidden"
    return out


def _mixes(session: Session, senior_id: str) -> list[Ref]:
    zones = session.scalars(
        select(Zone)
        .where(Zone.senior_id == senior_id, Zone.active)
        .order_by(Zone.created_at.desc(), Zone.id.desc())
    )
    mixes = []
    for z in zones:
        try:
            mixes.append(resolve(session, senior_id, f"zone:{z.id}"))
        except ZoneNotFound:
            continue  # 조합이 아닌 옛 ZONE 행은 아직 안 다룸
    return mixes


def my_refs(
    session: Session, senior_id: str, liked: set[str] | None = None, everything: bool = False
) -> list[Ref]:
    """앞에 띄울 ZONE (조합 ZONE 맨 앞 → 테마). everything=True 면 숨긴 테마까지 (음성이 숨긴 ZONE 도 부를 수 있게).
    liked 를 안 주면 숨긴 테마의 '즐겨 봄' 판단은 안 함 (기본 4개·직접 고른 것만)."""
    vis = visibility(session, senior_id, liked or set())
    out = [resolve(session, senior_id, ref) for ref, how in vis.items() if everything or how != "hidden"]
    return _mixes(session, senior_id) + out  # 새로 더한 조합 ZONE 이 맨 앞 (12/8 확인 화면 04)


def signals(session: Session, senior_id: str, ref: str, day: date) -> list[Signal]:
    rows = session.scalars(
        select(ZoneSignal)
        .where(ZoneSignal.senior_id == senior_id, ZoneSignal.ref == ref, ZoneSignal.active)
        .order_by(ZoneSignal.id)
    )
    out = []
    for r in rows:
        d = date.fromisoformat(r.date)
        if r.direction in config.SIGNAL_BOOST and 0 <= (day - d).days < config.SIGNAL_DAYS:
            out.append(Signal(r.facet, r.direction, d))
    return out


# ── 모양 바꾸기 ──


def item(s: Slot, changed: bool = False) -> ZoneItem:
    p = s.program
    return ZoneItem(
        program_id=p.id,
        channel_id=p.channel_id,
        channel_number=s.cand.channel_number,
        title=p.title,
        start=p.start,
        end=p.end,
        score=round(s.score, 3),
        reason=s.why,
        kind="pick",
        themes=s.themes,
        changed=changed,
        why=s.why,
    )


LABELS = {"youtube": "유튜브", "lgch": "LG채널", "ad": "광고"}


def block_item(b: fill.Block) -> ZoneItem:
    """영상·광고 칸. 리모컨 채널 번호는 없음 (지어내지 않음)."""
    label = LABELS[b.source] + (" · 샘플" if b.sample else "")
    return ZoneItem(
        program_id=b.ref_id,
        channel_id=b.channel or LABELS[b.source],
        channel_number=None,
        title=b.title,
        start=b.start,
        end=b.end,
        score=b.score,
        reason=b.why,
        kind="lg" if b.source == "lgch" else "fill",
        themes=b.themes,
        source=b.source,
        label=label,
        embed_url=b.embed_url,
        watch_url=b.watch_url,
        sample=b.sample,
        why=b.why,
    )


def past_days(session: Session, view: DayView) -> list[DayView]:
    """지난 VIDEO_RECOMPUTE_DAYS 일 (편성표가 있는 날만, 옛날 → 어제). 한 요청 안에서는 한 번만 읽음."""
    if view.past is None:
        days = [view.day - timedelta(days=n) for n in range(config.VIDEO_RECOMPUTE_DAYS, 0, -1)]
        read = [read_day(session, view.senior.id, d) for d in days]
        view.past = [v for v in read if v.cands]
    return view.past


def recent_videos(session: Session, view: DayView, r: Ref, lg: list) -> set[str]:
    """지난 날 편성을 같은 방식으로 다시 계산해 그때 나온 영상. 저장하거나 기억하지 않는다."""
    done: dict[date, set[str]] = {}
    for v in past_days(session, view):
        before = set().union(
            *(ids for d, ids in done.items() if (v.day - d).days <= config.VIDEO_REPEAT_DAYS)
        )
        sig = signals(session, v.senior.id, r.ref, v.day)
        live = build(v, r.parts, sig, None, fit=True)
        done[v.day] = fill.video_ids(fill.compose(v, r.parts, live, lg, sig, before))
    return set().union(*done.values())


def timeline(
    session: Session, view: DayView, r: Ref, at: datetime | None, changed: set[str] = frozenset()
) -> list[ZoneItem]:
    """실시간(적합한 것) → 영상 채우기 → 광고. 하루 전체를 짠 뒤 지난 칸만 빼서, 시간이 지나도 편성이 안 흔들림."""
    sig = signals(session, view.senior.id, r.ref, view.day)
    live = build(view, r.parts, sig, None, fit=True)
    lg = list(session.scalars(select(LgContent).order_by(LgContent.id)))
    out = [
        item(x, x.program.id in changed) if isinstance(x, Slot) else block_item(x)
        for x in fill.compose(view, r.parts, live, lg, sig, recent_videos(session, view, r, lg))
    ]
    return [i for i in out if at is None or i.end > at]


def _now_next(items: list[ZoneItem], at: datetime | None) -> tuple[ZoneItem | None, ZoneItem | None]:
    shows = [i for i in items if i.source != "ad"]
    if at is None:
        return None, (shows[0] if shows else None)
    now = next((i for i in items if i.start <= at < i.end), None)
    nxt = next((i for i in shows if i.start > at), None)
    return now, nxt


def plan_of(session: Session, view: DayView, r: Ref, at: datetime | None) -> list[Slot]:
    """실시간 칸만 (적합 기준선 적용)."""
    return build(view, r.parts, signals(session, view.senior.id, r.ref, view.day), at, fit=True)


# ── 목록 · 편성 ──


def rejected_mixes(session: Session, senior_id: str) -> dict[str, date]:
    rows = session.scalars(
        select(ZoneRejection).where(ZoneRejection.senior_id == senior_id, ZoneRejection.kind == "mix")
    )
    out: dict[str, date] = {}
    for r in rows:
        d = date.fromisoformat(r.date)
        out[r.value] = max(d, out.get(r.value, d))
    return out


def suggestion(
    session: Session, view: DayView, refs: list[Ref], at: datetime | None
) -> mix.Suggestion | None:
    have = {mix.mix_key(t.key for t in r.parts) for r in refs if r.kind == "mix"}
    return mix.suggest(view, have, rejected_mixes(session, view.senior.id), at)


def suggestion_out(s: mix.Suggestion) -> ZoneMixSuggestion:
    names = [BY_KEY[k].short for k in s.parts]
    why = (
        f"즐겨 보신 '{s.anchor}'처럼 {'·'.join(names)}이(가) 이어지는 방송을 모았어요."
        if s.anchor_from == "watched"
        else f"자주 보신 {'·'.join(names)} 방송을 한데 모았어요."
    )
    return ZoneMixSuggestion(
        key=s.key,
        name=s.name,
        intro=mix.intro_of(s.parts, s.main),
        main=s.main,
        copy_key=s.copy_key,
        shares={k: round(v * 100) for k, v in s.shares.items()},
        features=mix.features_of(s.parts, s.main),
        parts=list(s.parts),
        part_names=names,
        anchor=s.anchor,
        anchor_from=s.anchor_from,
        why=why,
        count=len(s.slots),
        bridge=s.bridge,
        preview=[item(x) for x in s.slots[:3]],
    )


def ordered(refs: list[Ref], view: DayView) -> list[Ref]:
    """조합 ZONE 은 그대로 맨 앞, 테마 ZONE 은 요즘 많이 본 순 (기록 없으면 화면 순서). 12/8 시험에서 고정 순서라
    '나의 ZONE' 1위가 요리 애호가 말고는 안 맞던 것."""
    w = taste.by_theme(view.logs, view.day)
    mixes = [r for r in refs if r.kind == "mix"]
    themes_ = [r for r in refs if r.kind != "mix"]
    pos = {r.ref: i for i, r in enumerate(themes_)}
    return mixes + sorted(themes_, key=lambda r: (-round(w.get(r.parts[0].key, 0.0), 6), pos[r.ref]))


def _card(session: Session, view: DayView, r: Ref, at: datetime | None, shown: str) -> ZoneCard:
    keys = tuple(t.key for t in r.parts)
    slots = plan_of(session, view, r, at)
    now, nxt = _now_next(timeline(session, view, r, at), at)
    return ZoneCard(
        ref=r.ref,
        name=r.name,
        sub=r.sub,
        kind=r.kind,
        parts=[t.key for t in r.parts],
        count=len(slots),
        now=now,
        next=nxt,
        intro=mix.intro_of(keys, r.main) if r.kind == "mix" else mix.theme_intro(keys[0]),
        shown=shown,
        main=(r.main or "") if r.kind == "mix" else keys[0],
        features=mix.features_of(keys, r.main) if r.kind == "mix" else mix.theme_features(keys[0]),
    )


def zone_list(session: Session, senior_id: str, day: date, at: datetime | None) -> ZoneListResponse:
    view = read_day(session, senior_id, day)
    liked = taste.shown_themes(view.logs, view.day)
    vis = visibility(session, senior_id, liked)
    refs = ordered(my_refs(session, senior_id, liked), view)
    cards = [_card(session, view, r, at, "pinned" if r.kind == "mix" else vis[r.ref]) for r in refs]
    more = [
        _card(session, view, resolve(session, senior_id, ref), at, "hidden")
        for ref, how in vis.items()
        if how == "hidden"
    ]
    s = suggestion(session, view, refs, at)
    return ZoneListResponse(
        senior_id=senior_id,
        date=day.isoformat(),
        zones=cards,
        more=more,
        mix_suggestion=suggestion_out(s) if s else None,
    )


def show(session: Session, senior_id: str, ref: str, day: date) -> ZoneCard:
    """숨긴 테마 ZONE 을 앞에 꺼냄 ('ZONE 더 보기'에서 고름 · 처음 설정에서 장르 고름). 조합 ZONE 은 이미 앞에 있음."""
    r = resolve(session, senior_id, ref)
    view = read_day(session, senior_id, day)
    if r.kind == "theme":
        row = session.scalars(
            select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.ref == ref)
        ).first()
        if row is None:
            session.add(ZoneSetting(senior_id=senior_id, ref=ref, hidden=False))
        else:
            row.hidden = False
        session.commit()
    return _card(session, view, r, None, "pinned")


def schedule_out(
    senior_id: str,
    day: date,
    r: Ref,
    items: list[ZoneItem],
    at: datetime | None,
    change: ZoneChange | None = None,
) -> ZoneScheduleResponse:
    empty = None
    if not items:
        empty = (
            "오늘 남은 시간엔 이 ZONE에 맞는 방송이 없어요." if at else "오늘은 이 ZONE에 맞는 방송이 없어요."
        )
    return ZoneScheduleResponse(
        senior_id=senior_id,
        date=day.isoformat(),
        ref=r.ref,
        name=r.name,
        items=items,
        empty_reason=empty,
        change=change,
    )


def zone_schedule(
    session: Session, senior_id: str, ref: str, day: date, at: datetime | None
) -> ZoneScheduleResponse:
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    return with_today_change(session, view, r, at)


def other(
    session: Session,
    senior_id: str,
    ref: str,
    day: date,
    at: datetime,
    program_id: str | None,
    exclude: list[str],
    exclude_video: list[str] | None = None,
) -> ZoneOtherResponse:
    """'이거 말고 딴 거': 편성은 그대로, 지금 칸만 바꿀 방송을 고른다. 읽기만 — 싫어함으로 배우지 않음 (12/1·12/9 사용자).

    1. 보던 방송이 곧 끝나면(OTHER_SOON_MIN) 바꾸지 않고 다음 ZONE 칸을 알림 (next)
    2. 같은 시각 그 ZONE 테마의 다른 실시간 방송 중 점수 1위 (switch). 남은 시간이 OTHER_MIN_LEFT_MIN 미만이면 제외
    3. 없으면 그 테마의 LG채널·VOD (lg) 4. 그것도 없으면 보던 방송 유지 (none)
    """
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    sig = signals(session, senior_id, r.ref, day)
    plan = build(view, r.parts, sig, at, fit=True)
    by_id = {c.program.id: c.program for c in view.cands}
    cur = by_id.get(program_id or "") or next(
        (s.program for s in plan if s.program.start <= at < s.program.end), None
    )
    skip = {*exclude, *([cur.id] if cur else []), *([program_id] if program_id else [])}
    left = int((cur.end - at).total_seconds() // 60) if cur and cur.end > at else None

    def out(status: str, it: ZoneItem | None, say: str) -> ZoneOtherResponse:
        video = None
        if it is not None:
            keys = [t.key for t in r.parts if t.key in it.themes] or [t.key for t in r.parts]
            video = demo_video.pick(keys, it.title, day, len(exclude), exclude_video)
        return ZoneOtherResponse(status=status, item=it, say=say, left_min=left, video=video)

    if left is not None and left <= config.OTHER_SOON_MIN:
        nxt = next((s for s in plan if s.program.start >= cur.end and s.program.id not in skip), None)
        if nxt is not None and (nxt.program.start - cur.end) <= timedelta(minutes=config.OTHER_SOON_MIN):
            return out("next", item(nxt), f"이 방송은 곧 끝나요. 이어서 ‘{nxt.program.title}’ 틀어 드릴게요.")
    live = [
        s
        for s in rank(view, r.parts, sig, at)
        if s.program.start <= at
        and s.program.end - at >= timedelta(minutes=config.OTHER_MIN_LEFT_MIN)
        and s.program.id not in skip
        and (cur is None or s.program.series_key != cur.series_key)
    ]
    if live:
        best = max(live, key=lambda s: (s.score, -s.cand.channel_number, s.program.id))
        return out("switch", item(best), f"지금 하는 ‘{best.program.title}’(으)로 바꿔 드릴게요.")
    for lg in session.scalars(select(LgContent).order_by(LgContent.id)):
        hit = [t.key for t in r.parts if in_theme(t, lg)]
        if hit and lg.id not in skip:
            it = ZoneItem(
                program_id=lg.id,
                channel_id=lg.source,
                channel_number=None,
                title=fill.sample_title(lg.title),
                start=at,
                end=at + timedelta(minutes=lg.duration_min),
                score=0.0,
                reason="지금 하는 다른 방송이 없어 LG 채널에서 골랐어요",
                kind="lg",
                themes=hit,
                source="lgch",
                label="LG채널 · 샘플",
                sample=True,
                why="지금 하는 다른 방송이 없어 LG 채널에서 골랐어요",
            )
            return out("lg", it, f"지금 하는 다른 방송이 없어서 {lg.source}의 ‘{lg.title}’ 틀어 드릴게요.")
    return out(
        "none", None, "지금은 이 ZONE에 바꿔 드릴 다른 방송이 없어요. 보시던 방송을 그대로 틀어 둘게요."
    )


def zone_videos(
    session: Session, senior_id: str, ref: str, day: date, at: datetime | None
) -> demo_video.DemoSlotsResponse:
    """ZONE 편성 칸마다 시연용 대체 영상 (같은 응답 안에서 안 겹침). 편성 자체는 zone_schedule 과 같음."""
    out = zone_schedule(session, senior_id, ref, day, at)
    prefer = [t.key for t in resolve(session, senior_id, ref).parts]
    live = [i for i in out.items if i.source == "live"]  # 영상·광고 칸에는 대체 영상을 또 붙이지 않음
    got = demo_video.assign([(i.title, i.themes) for i in live], day, prefer)
    by_id = {i.program_id: v for i, v in zip(live, got, strict=True)}
    picks = [by_id.get(i.program_id) for i in out.items]
    return demo_video.DemoSlotsResponse(
        ref=out.ref,
        name=out.name,
        date=out.date,
        items=[
            demo_video.DemoSlot(
                program_id=i.program_id,
                title=i.title,
                start=i.start.isoformat(),
                end=i.end.isoformat(),
                video=v,
            )
            for i, v in zip(out.items, picks, strict=True)
        ],
    )


def _today_choice(session: Session, senior_id: str, ref: str, day: date) -> ZoneSignal | None:
    return session.scalars(
        select(ZoneSignal)
        .where(
            ZoneSignal.senior_id == senior_id,
            ZoneSignal.ref == ref,
            ZoneSignal.active,
            ZoneSignal.date == day.isoformat(),
            ZoneSignal.direction.in_(tuple(config.SIGNAL_BOOST)),
        )
        .order_by(ZoneSignal.id.desc())
    ).first()


def with_today_change(session: Session, view: DayView, r: Ref, at: datetime | None) -> ZoneScheduleResponse:
    """오늘 고른 게 있으면 고르기 전 편성과 비교해 바뀐 칸 표시 + 이유 한 줄 (오프닝 편성표 · 08). 되돌리면 사라짐."""
    after = plan_of(session, view, r, at)
    sig = _today_choice(session, view.senior.id, r.ref, view.day)
    if sig is None:
        return schedule_out(view.senior.id, view.day, r, timeline(session, view, r, at), at)
    keep = [x for x in signals(session, view.senior.id, r.ref, view.day) if x.day != view.day]
    before = build(view, r.parts, keep, at, fit=True)
    change, changed = change_of(sig.direction, sig.facet, before, after)
    return schedule_out(view.senior.id, view.day, r, timeline(session, view, r, at, changed), at, change)


def change_of(
    direction: str, facet: str, before: list[Slot], after: list[Slot]
) -> tuple[ZoneChange, set[str]]:
    """고르기 전·뒤 편성 → 바뀐 이유 한 줄 + 새로 들어온 칸 program_id (08 · 오프닝 '바뀜' 표시)."""
    old, new = {x.program.id for x in before}, {x.program.id for x in after}
    say = FACETS[facet]["say"]
    why = (
        f"'{say}'을(를) 좋아하셔서 비슷한 방송을 더 넣었어요."
        if direction == "deeper"
        else f"'{say}'도 함께 보실 수 있게 넓혔어요."
    )
    change = ZoneChange(
        direction=direction,
        facet=facet,
        say=say,
        why=why,
        added=[x.program.title for x in after if x.program.id not in old],
        removed=[x.program.title for x in before if x.program.id not in new],
    )
    return change, new - old


# ── 취향 더하기(더 깊게) · 넓히기(새롭게) ──


def _facet_titles(view: DayView) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c in view.cands:
        for f in facets_of(c.program):
            titles = out.setdefault(f, [])
            if c.program.title not in titles:
                titles.append(c.program.title)
    return out


def taste_options(session: Session, senior_id: str, ref: str, day: date) -> list[ZoneTasteOption]:
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    return options_of(view, r, plan_of(session, view, r, None))


def options_of(view: DayView, r: Ref, slots: list[Slot]) -> list[ZoneTasteOption]:
    """그날 방송·지금 편성(slots)으로 고를 수 있는 더하기(deeper)·넓히기(wider) 세부 주제. DB 를 안 읽음."""
    today = _facet_titles(view)
    enough = {f for f, ts in today.items() if len(ts) >= config.FORK_MIN_ITEMS}
    mins: dict[str, float] = {}
    for s in slots:
        for f in facets_of(s.program):
            mins[f] = mins.get(f, 0.0) + s.minutes
    own = [f for t in r.parts for f in t.facets]
    # 장르 이름 세부 주제(드라마·예능·뉴스 …)는 그 ZONE 것일 때만 (여행 ZONE 에 '요즘 드라마 더 보기'가 뜨지 않게)
    ranked = sorted(
        (f for f in mins if f in enough and (f not in GENRE_FACETS or f in own)), key=lambda f: (-mins[f], f)
    )
    deeper = ranked[0] if ranked else next((f for f in own if f in enough), None)
    if deeper is None:
        return []
    out = [
        ZoneTasteOption(
            direction="deeper", facet=deeper, say=FACETS[deeper]["say"], examples=today[deeper][:3]
        )
    ]
    wider = next((f for f in FACETS[deeper]["wider"] if f in enough and f != deeper), None)
    if wider:
        out.append(
            ZoneTasteOption(
                direction="wider", facet=wider, say=FACETS[wider]["say"], examples=today[wider][:3]
            )
        )
    return out


def choose_taste(
    session: Session, senior_id: str, ref: str, direction: str, day: date, at: datetime | None
) -> ZoneScheduleResponse:
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    if direction in ("keep", "skip"):  # 편성은 그대로, 그날 묻기 규칙에만 셈
        session.add(
            ZoneSignal(senior_id=senior_id, ref=ref, direction=direction, facet="", date=day.isoformat())
        )
        session.commit()
        return with_today_change(session, view, r, at)
    opt = next((o for o in taste_options(session, senior_id, ref, day) if o.direction == direction), None)
    if opt is None:
        raise BadRequest("오늘은 고를 수 있는 방송이 없어요")
    session.add(
        ZoneSignal(senior_id=senior_id, ref=ref, direction=direction, facet=opt.facet, date=day.isoformat())
    )
    session.commit()
    return with_today_change(session, view, r, at)


# ── 카드가 저절로 뜨는 때 (12/8 밤 사용자 기준) ──


def settings_of(session: Session, senior_id: str) -> ZoneSettings:
    row = session.scalars(
        select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.ref == config.SETTING_ASK)
    ).first()
    return ZoneSettings(ask_taste=not (row and row.hidden))


def save_settings(session: Session, senior_id: str, s: ZoneSettings) -> ZoneSettings:
    if session.get(Senior, senior_id) is None:
        raise SeniorNotFound(senior_id)
    row = session.scalars(
        select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.ref == config.SETTING_ASK)
    ).first()
    if row is None:
        session.add(ZoneSetting(senior_id=senior_id, ref=config.SETTING_ASK, hidden=not s.ask_taste))
    else:
        row.hidden = not s.ask_taste
    session.commit()
    return settings_of(session, senior_id)


def _no(reason: str) -> ZoneTasteAsk:
    return ZoneTasteAsk(ask=False, reason=reason, countdown_sec=config.ASK_COUNTDOWN_SEC)


def should_ask(
    session: Session, senior_id: str, ref: str, program_id: str, watched_min: float, day: date
) -> ZoneTasteAsk:
    """ZONE 방송 하나가 끝났을 때 카드를 띄울지. 화면은 방송이 끝날 때 한 번 부름.

    뜸: ZONE 안 1시간 이상 방송을 끝까지 봄 (고르기는 하루 한 번)
    안 뜸: 설정 '묻지 않기' / 오늘 이미 고름(더 깊게·새롭게 → 유지) / 오늘 '그대로 보기' / 무응답 2번 /
          10분 미만 / 1시간 미만 방송 / 끝까지 안 봄 / 같은 프로그램 다음 편으로 이어짐 / 고를 방송 없음
    """
    view = read_day(session, senior_id, day)
    r = resolve(session, senior_id, ref)
    if not settings_of(session, senior_id).ask_taste:
        return _no("설정에서 '묻지 않기'를 켜셨어요")
    today = session.scalars(
        select(ZoneSignal)
        .where(ZoneSignal.senior_id == senior_id, ZoneSignal.date == day.isoformat())
        .order_by(ZoneSignal.id)
    ).all()
    if any(x.direction in config.SIGNAL_BOOST for x in today):
        return _no("오늘 이미 고르셨어요 (그 선택을 그대로 둠)")
    if any(x.direction == "keep" for x in today):
        return _no("오늘은 '그대로 보기'를 고르셨어요")
    if sum(x.direction == "skip" for x in today) >= config.ASK_MAX_SKIPS:
        return _no("두 번 연속 답이 없으셨어요")
    p = session.get(Program, program_id)
    if p is None:
        raise BadRequest(f"없는 방송이에요: {program_id}")
    if not any(in_theme(t, p) for t in r.parts):
        return _no("이 ZONE 방송이 아니에요")
    minutes = (p.end - p.start).total_seconds() / 60
    if watched_min < config.ASK_SHORT_MIN:
        return _no("짧게 보셨어요")
    if minutes < config.ASK_PROGRAM_MIN:
        return _no("1시간이 안 되는 방송이에요")
    if watched_min < config.ASK_FINISH_SHARE * minutes:
        return _no("끝까지 보지 않으셨어요")
    # 1편 → 2편 연속 방송 (같은 프로그램이 끝나자마자 이어서 시작) 은 이미 이어지는 흐름이라 안 끊음
    if any(
        c.program.series_key == p.series_key
        and c.program.id != p.id
        and timedelta(0) <= c.program.start - p.end <= timedelta(minutes=config.ASK_NEXT_GAP_MIN)
        for c in view.cands
    ):
        return _no("같은 프로그램 다음 편으로 이어져요")
    opts = taste_options(session, senior_id, ref, day)
    if not opts:
        return _no("오늘은 고를 만한 방송이 없어요")
    return ZoneTasteAsk(
        ask=True,
        reason="1시간 넘는 ZONE 방송을 끝까지 보셨어요",
        options=opts,
        countdown_sec=config.ASK_COUNTDOWN_SEC,
    )


def undo_taste(
    session: Session, senior_id: str, ref: str, day: date, at: datetime | None
) -> ZoneScheduleResponse:
    resolve(session, senior_id, ref)
    last = session.scalars(
        select(ZoneSignal)
        .where(
            ZoneSignal.senior_id == senior_id,
            ZoneSignal.ref == ref,
            ZoneSignal.active,
            ZoneSignal.direction.in_(tuple(config.SIGNAL_BOOST)),
        )
        .order_by(ZoneSignal.id.desc())
    ).first()
    if last is None:
        raise BadRequest("되돌릴 변경이 없어요")
    last.active = False
    session.commit()
    return zone_schedule(session, senior_id, ref, day, at)


# ── 조합 ZONE 더하기 · 거절 · 지우기 ──


def add_mix(session: Session, senior_id: str, key: str, name: str | None, day: date) -> ZoneCard:
    parts = mix.parts_of(key)
    if parts is None:
        raise BadRequest(f"조합할 수 없는 열쇠예요: {key}")
    view = read_day(session, senior_id, day)
    refs = my_refs(session, senior_id)
    main = mix.main_of(key)
    key = mix.mix_key(parts)
    if any(r.kind == "mix" and mix.mix_key(t.key for t in r.parts) == key for r in refs):
        raise BadRequest("이미 있는 ZONE이에요")
    s = suggestion(session, view, refs, None)
    if s and s.key == key:
        main = main or s.main  # 오늘 제안을 그대로 더하면 그 비중의 주 주제
    if not name:
        name = mix.default_name(parts, main)
    z = Zone(senior_id=senior_id, name=name, origin=mix.ORIGIN + (mix.copy_key(main, parts) if main else key))
    session.add(z)
    session.commit()
    r = resolve(session, senior_id, f"zone:{z.id}")
    return _card(session, view, r, None, "pinned")


def reject_mix(session: Session, senior_id: str, key: str, day: date) -> None:
    parts = mix.parts_of(key)
    if parts is None:
        raise BadRequest(f"조합할 수 없는 열쇠예요: {key}")
    read_day(session, senior_id, day)  # 없는 어르신이면 SeniorNotFound
    session.add(
        ZoneRejection(senior_id=senior_id, kind="mix", value=mix.mix_key(parts), date=day.isoformat())
    )
    session.commit()


def remove(session: Session, senior_id: str, ref: str, day: date) -> None:
    """조합 ZONE = 지움(기록 보존) + 같은 조합 REJECT_DAYS 일 다시 안 권함. 기본 테마 = 목록에서 숨김."""
    r = resolve(session, senior_id, ref)
    if r.zone is not None:
        r.zone.active = False
        key = mix.mix_key(t.key for t in r.parts)
        session.add(ZoneRejection(senior_id=senior_id, kind="mix", value=key, date=day.isoformat()))
    else:
        row = session.scalars(
            select(ZoneSetting).where(ZoneSetting.senior_id == senior_id, ZoneSetting.ref == ref)
        ).first()
        if row is None:
            session.add(ZoneSetting(senior_id=senior_id, ref=ref, hidden=True))
        else:
            row.hidden = True
    session.commit()
