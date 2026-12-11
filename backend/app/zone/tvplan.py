"""확인 화면(frontend/preview/zone-flow) 전용: 처음 설정에서 고른 취향 → 팀 엔진 하루표 + ZONE 편성을 한 번에.

GET  /api/zones/{viewer}/tv/setup?date=&per=    처음 설정 2단계 '최근 재미있게 본 프로그램' 후보 (고른 장르마다, 그날 편성표에 있는 것)
GET  /api/zones/{viewer}/tv/setup/search?q=     같은 화면 '말로 찾기' (제목·출연자·장르, 시연일 앞뒤 1주 편성표, setup_search.py)
POST /api/zones/{viewer}/tv/plan           {genres: [처음 설정 장르 이름], series: [series_key], date?, clock?: "HH:MM"}
                                           → 하루표(팀 v2) · ZONE 편성 · 취향 더하기/넓히기 결과 · 조합 ZONE 편성

- 처음 설정만 마친 새 어르신(시청 기록 0, 첫날 정보 seed_prefs = 고른 장르·프로그램)을 이 요청 안에서만 만들어
  팀 v2 엔진에 그대로 넣는다. DB 에는 아무것도 안 쓴다: seniors 줄은 세션에만 올렸다가 빼고(INSERT 없음),
  팀 make_schedule 은 plan_items 를 저장하므로 부르지 않고 같은 계산(load_inputs → build_plan → make_reason)만 부른다.
- DB 는 한 번만 읽는다 (팀 DB 왕복이 느려서): load_inputs 한 번으로 하루표와 ZONE 후보를 같이 만든다.
- 확인 화면 전용이라 API 약속(contracts · openapi) 밖 (include_in_schema=False). 실제 앱은 관심사 저장 + /api/schedules · /api/zones.
"""

import datetime as dt
import hashlib
import json
import random
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from itertools import combinations
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, make_transient_to_detached

from ..api.schedules import DEMO_DATE, get_session  # 팀 하루표 API 의 DB 연결 그대로 (읽기만)
from ..engine.genres import genres_of
from ..engine_v2.content import program_kind
from ..engine_v2.planner import build_plan
from ..engine_v2.profile import build_profile
from ..engine_v2.reason import make_reason
from ..engine_v2.service import load_inputs
from ..models.db import Channel, LgContent, Program, Senior, WatchLog
from . import config, fill, mix, setup_search, taste, vmatch, ytsearch
from .planner import Signal, Slot, build
from .reader import DayView, view_of
from .service import Ref, block_item, change_of, options_of, recent_videos
from .themes import BY_KEY, THEMES, in_theme, themes_of

# 처음 설정 1단계 장르 12개 (확인 화면 GEN 과 같은 이름·순서) → (팀 편성표 장르 칸, ZONE 주제)
# 장르 칸은 seed_prefs.genres 로 팀 엔진에 들어감. 편성표 장르 칸에 없는 취향(여행·기행 등)은 ZONE 주제로만 잡히므로,
# 프로그램을 안 고르면 그 장르 후보 맨 위 2개를 첫날 정보 series 에 대신 넣는다 (TOP_FOR_THEME_ONLY).
SETUP_GENRES: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    # 이름: (편성표 장르 칸, ZONE 주제, 2단계 후보를 고를 때 먼저 볼 제목 낱말)
    "요리·음식": (("요리",), ("food",), ("요리", "밥상", "레시피", "맛")),
    "여행·기행": ((), ("travel",), ("여행", "기행", "세계")),
    "트로트·가요": (("트로트", "가요"), ("memory",), ("트로트", "트롯", "가요", "노래", "콘서트", "무대")),
    "옛 드라마·추억": (
        ("드라마", "사극"),
        ("memory", "drama"),
        ("전원일기", "대장금", "허준", "추억", "명작", "사극"),
    ),
    "동네·사람 이야기": (
        ("다큐",),
        ("travel",),
        ("동네", "마을", "고향", "시장", "이웃", "인간극장", "사람"),
    ),
    "예능": (("예능",), ("variety",), ()),
    "자연·풍경": (("다큐",), ("animal", "travel"), ("자연", "동물", "풍경", "숲", "바다", "산")),
    "전통·민속": (("국악",), ("culture", "travel"), ("국악", "전통", "민속", "역사", "유산", "명인")),
    # 12/11 사용자: 피그마 02.1 처럼 셋째 줄(스포츠·운동·동물·맛집)까지 → 12개, 내리면서 고름
    "스포츠": (("스포츠",), ("sports",), ("야구", "축구", "골프", "씨름", "배구", "농구", "스포츠", "중계")),
    "운동·건강": (("건강",), ("exercise",), ("건강", "체조", "운동", "명의", "생로병사", "걷기")),
    "동물·반려": ((), ("animal",), ("동물", "반려", "강아지", "개는", "고양이", "농장")),
    "맛집·기행": (("요리",), ("food", "travel"), ("백반", "맛집", "기행", "밥", "생생", "식객")),
    # 12/11 사용자: 로맨스도 장르 → 연애 리얼리티·인연 예능(드라마 아님). 고르면 숨김 ZONE '내가 중매 서고 싶네'(love)가 앞줄로
    "로맨스·인연": ((), ("love",), ("연애", "솔로", "신랑", "인연", "커플", "중매", "돌싱", "사랑")),
}
SETUP_PER_GENRE = 16  # 2단계 후보 (장르마다). 12/10 사용자: 여러 개 넣고 스크롤 (전엔 4)
SETUP_PER_MAX = 40
TOP_FOR_THEME_ONLY = 2
MERGE_GAP = timedelta(minutes=10)
SENIOR_PREFIX = "tvplan:"  # 이 요청 안에서만 있는 어르신 id (DB 에 없음)


class TvVideo(BaseModel):
    """이 칸에서 틀 영상 (시연 화면엔 방송 신호가 없음). 칸 제목과 같은 프로그램·같은 결일 때만 붙는다 (vmatch)."""

    id: str = Field(description="유튜브 영상 ID")
    title: str
    channel: str
    start: int = 0
    how: str = Field(
        description="program 같은 프로그램 · topic 같은 갈래(뉴스·클래식) · stand_in LG 샘플 칸에 짝 지은 영상 · search 유튜브에서 찾은 같은 프로그램 · like 같은 프로그램 영상이 없어 같은 주제 영상"
    )


class TvItem(BaseModel):
    program_id: str
    title: str
    series_key: str = ""
    channel_id: str
    channel_number: int | None = None
    start: datetime
    end: datetime
    kind: str = Field(description="pick | fill | lg (팀 v2 하루표 · ZONE 은 ZoneItem.kind 그대로)")
    reason: str = ""
    genres: list[str] = []
    themes: list[str] = Field(default=[], description="이 방송이 드는 ZONE 주제 (theme key)")
    changed: bool = Field(default=False, description="취향 더하기·넓히기로 새로 들어온 칸")
    # ZONE 칸 = 팀 ZONE 자동 편성(service.timeline · fill · ads) 의 ZoneItem 칸 그대로
    source: str = Field(default="live", description="live · lgch · youtube · ad")
    label: str = ""
    embed_url: str | None = None
    watch_url: str | None = None
    sample: bool = False
    video: TvVideo | None = Field(
        default=None,
        description="방송·LG 채널 칸에서 틀 영상. 유튜브·광고 칸은 embed_url 이 제 영상이라 비어 있음",
    )
    swapped: str = Field(
        default="",
        description="맞는 영상이 없어 유튜브 영상 칸으로 바꾼 원래 칸 제목 (화면 밖 기록용, 12/11 사용자: 제목과 화면이 어긋나지 않게)",
    )


class TvTaste(BaseModel):
    direction: str
    facet: str
    say: str
    why: str
    items: list[TvItem]
    pick: TvItem | None = Field(
        default=None,
        description="07 카드 '다음에 볼 프로그램': 바뀐 실시간 칸 → LG 채널 → 실시간 순. 유튜브는 안 고름 (12/11 사용자)",
    )


class TvZone(BaseModel):
    ref: str
    key: str
    name: str
    sub: str
    items: list[TvItem] = Field(
        description="clock 부터 볼 수 있는 편성 (지금 틀 게 없으면 영상 칸으로 앞을 채움)"
    )
    deeper: TvTaste | None = None
    wider: TvTaste | None = None


class TvMix(BaseModel):
    key: str = Field(description="조합 열쇠 (copy.json mixes 키와 같음, 예: memory+travel)")
    items: list[TvItem]


class TvChannel(BaseModel):
    number: int
    channel_id: str
    name: str = Field(description="방송사 이름 (channels.name)")
    now: TvItem | None = Field(description="clock 에 방송 중 (없으면 그 채널의 다음 방송)")
    next: TvItem | None = None


class TvPlanRequest(BaseModel):
    genres: list[str] = Field(default=[], description="처음 설정 1단계에서 고른 장르 이름 (SETUP_GENRES)")
    series: list[str] = Field(default=[], description="처음 설정 2단계에서 고른 프로그램 series_key")
    date: dt.date | None = None
    clock: str | None = Field(
        default=None, pattern=r"^\d{2}:\d{2}$", description="지금 시각 (시연일에 맞춰 씀)"
    )
    days_after: int = Field(
        default=0, ge=0, le=7, description="시연용 빨리 감기: 이만큼 써 본 뒤의 오늘 (가상 시청 기록)"
    )
    watched: list[str] = Field(
        default=[], description="시연 중 실제로 튼 방송의 series_key (빨리 감기 기록의 씨앗)"
    )
    show: list[str] = Field(
        default=[],
        description='말로 취향을 밝혀 앞줄에 꺼낸 ZONE 주제 ("나 로맨스 재밌어해" → love). 숨긴 ZONE 도 맨 앞에 넣음',
    )


class TvLog(BaseModel):
    date: str
    title: str
    series_key: str
    minutes: float
    themes: list[str]


class TvPlanResponse(BaseModel):
    date: str
    at: datetime | None
    seed: dict[str, list[str]] = Field(description="팀 엔진에 넣은 첫날 정보 (seed_prefs)")
    themes: list[str] = Field(description="고른 장르로 정한 ZONE 주제 순서 (홈 타일 순서)")
    day: list[TvItem] = Field(description="팀 v2 하루표 그날 전체")
    now_index: int | None = Field(description="day 에서 clock 에 방송 중인(없으면 다음) 칸")
    zones: list[TvZone]
    mixes: list[TvMix]
    suggest: str | None = Field(description="추천 조합 ZONE 열쇠 (09)")
    channels: list[TvChannel] = Field(description="DB 채널 번호순 + 그 시각 방송 (채널 ▲▼ · 번호로 틀기)")
    history: list[TvLog] = Field(
        default=[], description="빨리 감기로 만든 가상 시청 기록 (days_after > 0 일 때)"
    )


class TvSetupProgram(BaseModel):
    title: str
    series_key: str
    channel_id: str
    genres: list[str]
    themes: list[str]
    why: str = Field(
        default="", description="말로 찾기에서 맞은 곳 (제목 · 출연: 이름 · 장르: 이름). 후보 목록에선 빈 칸"
    )
    thumb: str = Field(
        default="",
        description="그 프로그램 공식 유튜브 영상 ID (vmatch, 같은 프로그램일 때만). 화면이 i.ytimg.com 썸네일로 카드를 채움",
    )


class TvSetupGenre(BaseModel):
    label: str
    genres: list[str]
    themes: list[str]
    programs: list[TvSetupProgram]


class TvSetupResponse(BaseModel):
    date: str
    genres: list[TvSetupGenre]


class TvSearchResponse(BaseModel):
    query: str
    words: list[str] = Field(description="말에서 군말을 걷어 낸 찾을 낱말")
    date_from: str
    date_to: str
    programs: list[TvSetupProgram]
    say: str = Field(description="TV 가 보여 주고 읽을 대답 한 줄")


# ── 처음 설정 후보 ──


def _day_programs(session: Session, day: date) -> list[Program]:
    start = datetime.combine(day, time.min)
    numbered = {c.id for c in session.scalars(select(Channel)) if c.number is not None}
    rows = session.scalars(
        select(Program)
        .where(Program.start >= start, Program.start < datetime.combine(day, time.max))
        .order_by(Program.start, Program.id)
    )
    return [p for p in rows if p.channel_id in numbered]


def _thumb(title: str, day: date, found: dict | None = None) -> str:
    """그 프로그램 자체의 공식 영상 ID: 손 목록(vmatch) → 전에 유튜브 공식 채널에서 찾아 둔 것(ytsearch 캐시).
    갈래로만 맞은 '뉴스'·'야구' 영상은 그 프로그램 그림이 아니라 뺌."""
    pick = vmatch.for_title(title, day)
    if pick and pick.how == "program":
        return pick.id
    hit = ytsearch.cached(title, found)
    return hit.id if hit else ""


SETUP_SPAN = 3  # 처음 설정 카드: 그날만으론 영상 있는 프로그램이 모자라 앞뒤 3일 편성표에서도 고름
WARM_PER_CALL = 12  # 영상 없는 후보를 뒤에서 유튜브로 찾아 두는 수 (ZONE_YOUTUBE=api 일 때만 실제로 찾음, 하루 한도는 ytsearch)


def _warm(titles: list[str]) -> None:
    """영상이 없어 빠진 후보를 뒤에서 찾아 캐시에 넣음 → 다음에 열면 그 프로그램 카드도 나옴 (응답은 안 기다림)."""
    if not titles or not ytsearch.env.real("youtube"):
        return

    def run() -> None:
        for t in titles:
            _, status = ytsearch.find(t)
            if status in ("cap", "off", "error"):
                break

    threading.Thread(target=run, daemon=True).start()


def _candidates(
    programs: list[Program],
    label: str,
    per: int = SETUP_PER_GENRE,
    need_thumb: bool = False,
    missing: list[str] | None = None,
) -> list[TvSetupProgram]:
    """그 장르의 프로그램: 제목 낱말 > 편성표 장르 > ZONE 주제 순으로 맞는 것 먼저, 같으면 그날 여러 번 하는 것.
    need_thumb = 처음 설정 카드 (12/11 사용자: 장르 공용 그림 말고 그 프로그램 그림) → 공식 영상이 있는 프로그램만."""
    genres, keys, words = SETUP_GENRES[label]
    found: dict[str, list[Any]] = {}  # series_key → [맞은 정도, 횟수, 첫 방송]
    for p in programs:
        if setup_search.is_kids(p.title) or setup_search.NOT_SETUP.search(p.title):
            continue
        if {"뉴스", "시사"} & set(genres_of(p)):
            continue
        t = p.title.replace(" ", "")
        hit = (
            4 * any(w in t for w in words)
            + 2 * bool(set(genres_of(p)) & set(genres))
            + any(in_theme(BY_KEY[k], p) for k in keys)
        )
        if not hit:
            continue
        row = found.setdefault(p.series_key, [0, 0, p])
        row[0] = max(row[0], hit)
        row[1] += 1
    ranked = sorted(found.values(), key=lambda r: (-r[0], -r[1], r[2].start, r[2].title))
    found_yt = ytsearch.table()
    out: list[TvSetupProgram] = []
    seen: set[str] = set()  # 같은 프로그램의 시즌·스페셜은 하나만
    for _, _, p in ranked:
        if setup_search.base_title(p.title) in seen:
            continue
        thumb = _thumb(p.title, p.start.date(), found_yt)
        if need_thumb and not thumb:
            if missing is not None:
                missing.append(p.title)
            continue
        seen.add(setup_search.base_title(p.title))
        out.append(
            TvSetupProgram(
                title=p.title,
                series_key=p.series_key,
                channel_id=p.channel_id,
                genres=genres_of(p),
                themes=themes_of(p),
                thumb=thumb,
            )
        )
        if len(out) == per:
            break
    return out


def setup_candidates(session: Session, day: date, per: int = SETUP_PER_GENRE) -> TvSetupResponse:
    programs = [
        p for d in range(-SETUP_SPAN, SETUP_SPAN + 1) for p in _day_programs(session, day + timedelta(days=d))
    ]
    missing: list[str] = []
    genres = [
        TvSetupGenre(
            label=label,
            genres=list(g),
            themes=list(k),
            programs=_candidates(programs, label, per, need_thumb=True, missing=missing),
        )
        for label, (g, k, _) in SETUP_GENRES.items()
    ]
    _warm(list(dict.fromkeys(missing))[:WARM_PER_CALL])
    return TvSetupResponse(date=day.isoformat(), genres=genres)


# ── 하루표 + ZONE ──


@contextmanager
def new_senior(session: Session, senior_id: str, seed: dict[str, list[str]]) -> Iterator[Senior]:
    """처음 설정만 마친 어르신을 세션에만 올린다 (INSERT 없음). 팀 load_inputs 의 session.get 이 이 줄을 찾는다."""
    s = Senior(
        id=senior_id,
        name="처음 설정 어르신",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs=seed,
        family_picks=[],
    )
    make_transient_to_detached(s)  # '이미 저장된 줄'로 취급 → 바뀐 게 없어 flush 때 아무것도 안 씀
    session.add(s)
    try:
        yield s
    finally:
        session.expunge(s)
        session.rollback()


def seed_of(session: Session, req: TvPlanRequest, day: date) -> tuple[dict[str, list[str]], list[str]]:
    """처음 설정 → (팀 엔진 첫날 정보 seed_prefs, ZONE 주제 순서)."""
    labels = [g for g in req.genres if g in SETUP_GENRES]
    genres = list(dict.fromkeys(g for label in labels for g in SETUP_GENRES[label][0]))
    themes = list(dict.fromkeys(k for label in labels for k in SETUP_GENRES[label][1]))
    series = list(dict.fromkeys(req.series))
    theme_only = [label for label in labels if not SETUP_GENRES[label][0]]
    if theme_only and not series:
        programs = _day_programs(session, day)
        for label in theme_only:
            series += [p.series_key for p in _candidates(programs, label)[:TOP_FOR_THEME_ONLY]]
    return {"series": list(dict.fromkeys(series)), "cast": [], "genres": genres}, themes


def _item(
    p: Any, number: int | None, kind: str, reason: str, changed: bool = False, row: Any = None
) -> TvItem:
    """p = 방송(Program) 또는 LG 콘텐츠(장르·주제를 읽음). row = 시각·채널이 있는 줄 (하루표 Entry, 없으면 p)."""
    row = row or p
    return TvItem(
        program_id=getattr(row, "program_id", None) or row.id,
        title=row.title,
        series_key=getattr(p, "series_key", "") or "",
        channel_id=getattr(row, "channel_id", "") or "",
        channel_number=number,
        start=row.start,
        end=row.end,
        kind=kind,
        reason=reason,
        genres=genres_of(p),
        themes=themes_of(p),
        changed=changed,
    )


def _slot_item(s: Slot, changed: bool = False) -> TvItem:
    return _item(s.program, s.cand.channel_number, "pick", s.why, changed)


def _no_overlap(items: list[TvItem]) -> list[TvItem]:
    """팀 v2 하루표가 같은 시각에 고른 칸(pick)과 '채널 유지'(fill) 칸을 겹쳐 내는 때가 있어(샘플 DB 에서 확인),
    화면에 한 줄로 그리려고 고른 칸을 남기고 겹친 칸을 뺀다. 엔진 결과는 그대로 두고 이 응답에서만.
    같은 채널에서 같은 프로그램이 바로 이어지면(고른 칸 뒤 '채널 유지' 칸 등) 한 칸으로 합친다."""
    out: list[TvItem] = []
    for x in sorted(items, key=lambda i: (i.start, i.kind != "pick", i.end)):
        if out and x.start < out[-1].end:
            continue
        last = out[-1] if out else None
        if (
            last
            and x.title == last.title
            and x.channel_id == last.channel_id
            and x.start - last.end <= MERGE_GAP
        ):
            out[-1] = last.model_copy(update={"end": max(last.end, x.end)})
            continue
        out.append(x)
    return out


def _zone_items(
    session: Session,
    view: DayView,
    r: Ref,
    at: datetime | None,
    lg_rows: list[LgContent],
    sig: list[Signal] = (),
    changed: set[str] = frozenset(),
    screen: "Screen | None" = None,
) -> list[TvItem]:
    """팀 ZONE 자동 편성 (service.timeline 과 같은 길: 적합한 실시간 → LG채널·유튜브 채우기 → 광고).
    timeline 은 DB 에 저장된 취향 신호만 읽어서, 더하기·넓히기 미리 보기 신호를 넘기려고 같은 순서를 여기서 부름."""
    sig = list(sig)
    live = build(view, r.parts, sig, None, fit=True)
    out = []
    aired: set[str] = set()  # 오늘 앞서 나간 영상 (지금 틀 게 없을 때 다시 쓸 수 있음)
    for x in fill.compose(view, r.parts, live, lg_rows, sig, recent_videos(session, view, r, lg_rows)):
        if at is not None and (x.program.end if isinstance(x, Slot) else x.end) <= at:
            if not isinstance(x, Slot) and x.source == "youtube":
                aired.add(x.ref_id)
            continue
        if isinstance(x, Slot):
            out.append(_slot_item(x, x.program.id in changed))
            continue
        z = block_item(x)
        out.append(
            TvItem(
                program_id=z.program_id,
                title=z.title,
                series_key=f"{z.source}:{z.program_id}",
                channel_id=z.channel_id,
                start=z.start,
                end=z.end,
                kind=z.kind,
                reason=z.why or z.reason,
                themes=z.themes,
                source=z.source,
                label=z.label,
                embed_url=z.embed_url,
                watch_url=z.watch_url,
                sample=z.sample,
            )
        )
    if screen is None:
        return out
    return cap_youtube(_zone_play(out, r, at, screen, aired))


def _zone_play(
    out: list[TvItem], r: Ref, at: datetime | None, screen: "Screen", aired: set[str]
) -> list[TvItem]:
    keys = [t.key for t in r.parts]
    out = screen.playable(out, keys)
    if at is not None and (not out or out[0].start > at + FRONT_GAP):
        # 지금 볼 게 없음 (첫 칸이 한참 뒤 · 오늘 편성이 끝남) → 앞을 영상 칸으로. 안 나간 영상 먼저, 없으면 오늘 나간 영상 다시
        end = out[0].start - timedelta(seconds=config.AD_RESERVE_SEC) if out else at + FRONT_MAX
        taken = {x.program_id for x in out if x.source == "youtube"}
        taken |= {f"yt:{x.video.id}" for x in out if x.video}
        front = screen.fill(at, end, keys, set(), taken, aired, lg_first=True)
        if not front and out and out[0].source != "live":
            # 채울 영상이 더 없음 (영상이 몇 개뿐인 주제) → 뒤에 잡힌 영상·LG 채널 칸을 지금으로 당김 (언제든 틀 수 있는 것만)
            shift = out[0].start - at
            k = next((i for i, x in enumerate(out) if x.source == "live"), len(out))
            out[:k] = [x.model_copy(update={"start": x.start - shift, "end": x.end - shift}) for x in out[:k]]
        out = front + out
    return out


YT_MIN = 2  # 실시간·LG 채널이 거의 없는 주제도 이만큼은 유튜브로 (빈 ZONE 이 되지 않게)


def cap_youtube(items: list[TvItem]) -> list[TvItem]:
    """12/11 오후 사용자: 유튜브 도배 금지. 유튜브 칸 ≤ 실시간·LG 채널 칸의 절반 (= 전체의 1/3), 최소 YT_MIN.
    앞(지금에 가까운) 것부터 남기고, 빠진 자리 옆에 겹친 광고는 하나만."""
    others = sum(x.source in ("live", "lgch") for x in items)
    room = max(YT_MIN, others // 2)
    out: list[TvItem] = []
    for x in items:
        if x.source == "youtube":
            if room <= 0:
                continue
            room -= 1
        if x.source == "ad" and (not out or out[-1].source == "ad"):
            continue
        out.append(x)
    while out and out[-1].source == "ad":
        out.pop()
    return out


def taste_pick(items: list[TvItem], avoid: str = "") -> TvItem | None:
    """취향 더하기·넓히기 카드에 보일 한 칸: 그 선택으로 바뀐 실시간 칸 → LG 채널 → 실시간. 유튜브는 이유를 말할 수 없어 안 고름."""
    for ok in (
        lambda x: x.changed and x.source == "live",
        lambda x: x.source == "lgch",
        lambda x: x.source == "live",
    ):
        hit = next((x for x in items if ok(x) and x.title != avoid), None)
        if hit:
            return hit
    return None


# ── 칸 제목 = 나오는 영상 (12/11 사용자) ──
# 방송·LG 채널 칸은 ① 같은 프로그램 영상 ② 결이 같은 영상(갈래 이름·손으로 짝 지은 것)이 있을 때만 그대로 두고 그 영상을 붙인다.
# ③ 없으면 그 칸을 유튜브 영상 칸으로 바꾼다 (제목 = 그 영상 제목). 팀 엔진·ZONE API 결과는 그대로이고 이 응답에서만.
SWAP_MIN_MIN = 4  # 이보다 짧은 자리는 안 채움 (목록에서 가장 짧은 영상이 4분쯤)
SWAP_MAX_ITEMS = 4  # 바꾼 자리 하나에 영상 최대 개수
FRONT_GAP = timedelta(minutes=5)  # ZONE 첫 칸이 이보다 뒤에 시작하면 그 앞을 영상으로 채움
FRONT_MAX = timedelta(hours=3)  # 남은 편성이 없을 때 채우는 길이
FACET_ALIAS = {"드라마": "옛드라마", "사극": "옛드라마", "가요": "옛가요"}


# 칸 장르 → 비슷한 주제 영상 목록 (fill.youtube_pool 의 키)
GENRE_THEME = {
    "뉴스": "news", "시사": "news", "경제": "news", "보도": "news", "드라마": "drama", "예능": "variety",
    "오락": "variety", "스포츠": "sports", "건강": "exercise", "운동": "exercise", "요리": "food", "음식": "food",
    "여행": "travel", "기행": "travel", "음악": "memory", "트로트": "memory", "가요": "memory", "동물": "animal",
    "교양": "culture", "다큐": "culture", "어린이": "culture", "영화": "drama",
}  # fmt: skip


# 제목에 나오는 나라·지역 (12/11 사용자: 결만 비슷하면 되지만 '이탈리아 남부' 칸에 '프랑스' 영상처럼 대놓고 다른 곳은 안 됨)
PLACES = re.compile(
    r"이탈리아|프랑스|아일랜드|영국|스페인|포르투갈|독일|스위스|오스트리아|그리스|튀르키예|터키|체코|헝가리|폴란드|러시아|노르웨이|스웨덴|핀란드|덴마크|"
    r"네덜란드|벨기에|크로아티아|아이슬란드|미국|캐나다|멕시코|쿠바|페루|브라질|아르헨티나|칠레|볼리비아|일본|중국|대만|홍콩|몽골|베트남|태국|라오스|"
    r"캄보디아|미얀마|필리핀|인도네시아|말레이시아|싱가포르|인도|네팔|부탄|스리랑카|이란|이집트|모로코|튀니지|케냐|탄자니아|남아공|에티오피아|"
    r"호주|뉴질랜드|하와이|알래스카|두바이|파리|런던|로마|도쿄|오사카|교토|홋카이도|오키나와|베이징|상하이|"
    r"서울|부산|인천|대구|대전|광주|울산|제주|강원|충북|충남|전북|전남|경북|경남|강릉|속초|여수|통영|남해|안동|경주|전주|목포|포항|거제|"
    r"지리산|설악산|한라산|울릉도|독도|섬진강|DMZ|히말라야|알프스|아마존|사하라|시베리아|안데스"
)


# 제목에 나오는 음식 (12/11 사용자: "제목은 피자인데 영상은 짜장면" 같은 것만 아니면 됨)
FOODS = re.compile(
    r"피자|파스타|스테이크|햄버거|짜장면|짬뽕|탕수육|만두|라면|국수|냉면|칼국수|우동|소바|초밥|스시|생선회|김치|된장|청국장|"
    r"비빔밥|불고기|갈비|삼겹살|족발|보쌈|치킨|닭갈비|떡볶이|순대|김밥|빈대떡|잡채|나물|곰탕|설렁탕|해장국|"
    r"감자탕|삼계탕|추어탕|매운탕|육개장|미역국|찌개|전골|게장|전복|대게|꽃게|새우|오징어|문어|낙지|고등어|갈치|조기|"
    r"한우|돼지|오리|빵|케이크|커피|카레|쌀국수|딤섬|훠궈|타코|커리|순두부|두부|젓갈|장어|과메기|홍어|막국수|떡국"
)


def places(title: str) -> set[str]:
    return set(PLACES.findall(title or ""))


def foods(title: str) -> set[str]:
    return set(FOODS.findall(title or ""))


def place_clash(slot: str, video: str) -> bool:
    """칸 제목에 곳·음식이 있는데 영상 제목엔 다른 곳·음식만 나오면 True (대놓고 다른 것)."""
    for got in (places, foods):
        a, b = got(slot), got(video)
        if a and b and not (a & b):
            return True
    return False


def _hash(t: str) -> int:
    return int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)


class Screen:
    """응답 하나 안에서 칸마다 틀 영상을 정함. 같은 제목은 같은 영상, 다른 제목은 다른 영상."""

    def __init__(self, day: date, themes: list[str]):
        self.day = day
        self.themes = [
            k for k in themes if k in fill.youtube_pool()
        ]  # 바꿀 때 먼저 볼 주제 (그분이 고른 순서)
        self.used: set[str] = set()
        self.by_title: dict[str, vmatch.Pick | None] = {}
        self.turn = 0
        self.found = ytsearch.table()
        self.liked: dict[str, Any] = {}
        self.used_like: set[str] = set()

    def video(self, x: TvItem, listed: set[str] = frozenset()) -> TvVideo | None:
        """listed = 같은 목록에 이미 유튜브 칸으로 있는 영상 (한 목록에 같은 영상을 두 번 틀지 않음)."""
        if x.source in ("youtube", "ad"):
            return None
        if x.source == "lgch" or x.kind == "lg":
            pick = vmatch.for_lg(x.program_id)
        else:
            if x.title not in self.by_title:
                self.by_title[x.title] = vmatch.for_title(
                    x.title, self.day, self.used, x.channel_id
                ) or ytsearch.cached(x.title, self.found)  # 손 목록에 없으면 전에 유튜브에서 찾아 둔 것
            pick = self.by_title[x.title]
        if pick and pick.id not in listed and not place_clash(x.title, pick.title):
            return TvVideo(id=pick.id, title=pick.title, channel=pick.channel, start=pick.start, how=pick.how)
        return self.like(x, listed)

    def like(self, x: TvItem, listed: set[str] = frozenset()) -> TvVideo | None:
        """12/11 사용자: "그림만 나오는 칸은 단 하나도 없어야 해" → 같은 프로그램 영상이 없으면 같은 주제의 공식 영상 (how=like).
        칸(방송 이름·채널)은 그대로 두고 트는 영상만. 주제 = 칸의 ZONE 주제 → 장르 → 그분이 고른 주제. 같은 제목은 같은 영상."""
        if x.title in self.liked:
            v = self.liked[x.title]
        else:
            pool = fill.youtube_pool()
            keys = [k for k in x.themes if k in pool]
            keys += [GENRE_THEME[g] for g in (x.genres or []) if GENRE_THEME.get(g) in pool]
            keys += self.themes + ["culture"]
            facets = set(x.genres or [])
            v = None
            for k in dict.fromkeys(keys):
                cands = [
                    c
                    for c in pool.get(k, ())
                    if c.source == "youtube"
                    and c.embed_url
                    and c.id.removeprefix("yt:") not in listed
                    and not place_clash(x.title, c.title)
                ]
                if not places(x.title):  # 곳이 없는 칸엔 특정 곳 영상보다 곳 없는 영상 먼저
                    cands = [c for c in cands if not places(c.title)] or cands
                if cands:
                    fresh = [c for c in cands if c.id not in self.used_like] or cands
                    best = [c for c in fresh if set(c.facets) & facets] or fresh
                    v = best[_hash(x.title) % len(best)]
                    self.used_like.add(v.id)
                    break
            self.liked[x.title] = v
        if v is None:
            return None
        return TvVideo(id=v.id.removeprefix("yt:"), title=v.title, channel=v.channel, start=0, how="like")

    def fill(
        self,
        start: datetime,
        end: datetime,
        themes: list[str],
        facets: set[str],
        taken: set[str],
        aired: set[str] = frozenset(),
        swapped: str = "",
        lg_first: bool = False,
    ) -> list[TvItem]:
        """[start, end) 를 유튜브 영상 칸으로 (들어가는 것 중 긴 것부터, 최대 SWAP_MAX_ITEMS).

        themes = 이 주제 안에서만 (ZONE). 비어 있으면 그분이 고른 주제를 돌아가며 (하루표).
        facets = 원래 칸의 장르·세부 주제 (같은 결을 먼저: 트로트 칸엔 트로트 무대).
        taken = 이 목록에 이미 있는 영상(여기서 늘어남) · aired = 오늘 앞서 나간 영상(안 나간 것 다음에 씀).
        """
        pool = fill.youtube_pool()
        keys = [k for k in themes if k in pool] if themes else self.themes
        if not keys and not themes:
            keys = [t.key for t in THEMES if t.featured and t.key in pool]
        out: list[TvItem] = []
        cursor = start
        while keys and len(out) < SWAP_MAX_ITEMS:
            room = (end - cursor).total_seconds() / 60
            if room < SWAP_MIN_MIN:
                break
            turn = 0 if themes else self.turn % len(keys)
            order = keys[turn:] + keys[:turn]
            lg = [v for v in fill.lg_samples() if lg_first and set(v.themes) & set(order)]
            cands = [
                (v, i)
                for i, k in enumerate(order)
                for v in [*(x for x in lg if k in x.themes), *pool.get(k, ())]
                if v.source in ("youtube", "lgch") and v.id not in taken and v.minutes <= room
            ]
            if not cands:
                break
            v, i = min(
                cands,
                key=lambda c: (
                    c[0].source
                    != "lgch",  # lg_first: LG 채널 먼저 (12/11 오후 사용자: 대표 추천은 실시간·LG 채널)
                    c[0].id in aired,
                    not (set(c[0].facets) & facets),
                    c[1],
                    -c[0].minutes,
                    c[0].id,
                ),
            )
            taken.add(v.id)
            self.turn += 1
            stop = cursor + timedelta(seconds=round(v.minutes * 60))
            out.append(
                TvItem(
                    program_id=v.id,
                    title=v.title,
                    series_key=f"{v.source}:{v.id}",
                    channel_id=v.channel,
                    start=cursor,
                    end=stop,
                    kind="fill",
                    reason="같은 주제의 영상이에요",
                    themes=[order[i]],
                    source=v.source,
                    label="LG 채널" if v.source == "lgch" else "유튜브",
                    sample=v.sample,
                    embed_url=v.embed_url,
                    watch_url=v.watch_url,
                    swapped=swapped,
                )
            )
            cursor = stop + timedelta(seconds=config.AD_RESERVE_SEC)  # 팀원 ZONE 채우기와 같은 광고 자리
        # LG 채널 칸도 틀 영상을 붙임 (그림만 나오는 칸 없음)
        return [x.model_copy(update={"video": self.video(x)}) if x.source == "lgch" else x for x in out]

    def playable(self, items: list[TvItem], themes: list[str]) -> list[TvItem]:
        """목록의 칸마다 영상을 붙이고, 맞는 영상이 없는 방송·LG 채널 칸은 그 자리를 유튜브 영상 칸으로 바꿈.
        themes = 바꿀 때 쓸 주제 (ZONE 은 그 ZONE 주제만, 하루표는 비워서 그분이 고른 주제)."""
        taken = {x.program_id for x in items if x.source == "youtube"}
        listed = {x.program_id.removeprefix("yt:") for x in items if x.source == "youtube"}
        out: list[TvItem] = []
        for x in items:
            if x.source in ("youtube", "ad"):
                out.append(x)
                continue
            v = self.video(x, listed)
            if v:
                listed.add(v.id)
                taken.add(f"yt:{v.id}")
                out.append(x.model_copy(update={"video": v}))
                continue
            out.append(
                x
            )  # 12/11 오후 사용자: 셋톱 방송은 그대로 (영상이 없으면 화면이 이름·그림). 유튜브로 안 바꿈
        while out and out[0].source == "ad":  # 앞 칸이 빠져 맨 앞에 남은 광고
            out.pop(0)
        while out and out[-1].source == "ad":
            out.pop()
        return out


def _now_index(items: list[TvItem], at: datetime | None) -> int | None:
    if at is None or not items:
        return 0 if items else None
    for i, x in enumerate(items):
        if x.start <= at < x.end or x.start > at:
            return i
    return None


def _zone(
    session: Session, view: DayView, key: str, at: datetime | None, lg_rows: list[LgContent], screen: "Screen"
) -> TvZone:
    t = BY_KEY[key]
    r = Ref(f"theme:{key}", t.name, t.sub, "theme", [t])
    items = _zone_items(session, view, r, at, lg_rows, screen=screen)
    if not items and at is not None:
        at = None  # 채울 영상도 없는 주제 (영상 목록이 없음) → 그날 전체
        items = _zone_items(session, view, r, at, lg_rows, screen=screen)
    out = TvZone(ref=r.ref, key=key, name=t.name, sub=t.sub, items=items)
    now = build(view, r.parts, (), at, fit=True)
    for opt in options_of(view, r, build(view, r.parts, fit=True)):
        sig = [Signal(opt.facet, opt.direction, view.day)]
        after = build(view, r.parts, sig, at, fit=True)
        change, changed = change_of(opt.direction, opt.facet, now, after)
        taste = TvTaste(
            direction=opt.direction,
            facet=opt.facet,
            say=opt.say,
            why=change.why,
            items=(items := _zone_items(session, view, r, at, lg_rows, sig, changed, screen)),
            pick=taste_pick(items),
        )
        setattr(out, opt.direction, taste)
    d, w = out.deeper, out.wider
    if d and w and d.pick and w.pick and d.pick.title == w.pick.title:
        w.pick = taste_pick(w.items, d.pick.title)  # 두 카드가 같은 방송이면 넓히기는 다른 것 (12/11 사용자)
    return out


def channels_at(session: Session, programs: list[Program], at: datetime | None) -> list[TvChannel]:
    """DB 채널(번호 있는 것)마다 그 시각 방송·다음 방송. 시각이 없으면 그날 첫 방송."""
    by: dict[str, list[Program]] = {}
    for p in programs:
        by.setdefault(p.channel_id, []).append(p)
    out = []
    for c in session.scalars(
        select(Channel).where(Channel.number.is_not(None)).order_by(Channel.number, Channel.id)
    ):
        ps = sorted(by.get(c.id, []), key=lambda p: p.start)
        i = next((k for k, p in enumerate(ps) if at is None or p.end > at), None)
        now = ps[i] if i is not None else None
        nxt = ps[i + 1] if i is not None and i + 1 < len(ps) else None
        out.append(
            TvChannel(
                number=c.number,
                channel_id=c.id,
                name=c.name or c.id,
                now=_item(now, c.number, "live", "") if now else None,
                next=_item(nxt, c.number, "live", "") if nxt else None,
            )
        )
    return out


def _suggest(themes: list[str], zones: list[TvZone]) -> str:
    """09 추천 조합: 고른 주제 중 조합 재료 앞 두 개. 하나면 남은 편성이 가장 많은 기본 ZONE 과. 없으면 추억+여행(시안)."""
    picked = [k for k in themes if k in mix.MIX_KEYS]
    if len(picked) >= 2:
        return mix.mix_key(picked[:2])
    if picked:
        rest = [z for z in zones if z.key != picked[0] and BY_KEY[z.key].featured]
        partner = max(rest, key=lambda z: len(z.items)).key if rest else "travel"
        return mix.mix_key([picked[0], partner])
    return "memory+travel"


# ── 시연용 빨리 감기 (12/10 사용자): 고른 취향 + 방금 본 방송을 씨앗으로 며칠치 가상 시청 기록 ──
# LLM·미리 만든 고정 데이터가 아니라 규칙으로 즉석 생성. 같은 입력이면 같은 기록 (씨앗 고정).
# 그날(시연일) 실제 편성을 하루 전·이틀 전… 으로 옮겨 '그 방송을 그때 봤다'로 만든다 (DB 에 다른 날 편성이 없어도 됨).
# 기록은 메모리에만 두고 팀 load_inputs 와 같은 식(build_profile)으로 취향을 다시 계산 → DB 에 안 씀.
FF_TASTE_PER_DAY = 4  # 고른 취향 방송 (25~55분)
FF_OTHER_PER_DAY = 1  # 다른 장르 맛보기 (8~20분)
# 가상 기록에 안 넣는 학습·외국어 방송 (팀 엔진 KIDS_EDU_WORDS 에 없는 것 보충)
STUDY = re.compile(r"EBSe|EBS ?English|중학|고등|수능|특강|강의|파닉스|영어|회화|일본어|중국어")
# EBS 어린이 만화·인형극 (편성표 장르가 '교양'이라 팀 엔진 낱말 거름을 지나감. 12/11 배포 실측: 번개맨·파이어로보Z·미니특공대).
# 다른 채널의 'VJ특공대' 같은 어른 방송이 걸리지 않게 EBS 채널에서만 봄
KIDS_EBS = re.compile(
    r"특공대|수호대|탐험대|로보|번개맨|공주|티니핑|또봇|캐치|요정|동화|만화|애니|딩동댕|보니하니|뚝딱|꼬마|다이노|코코|모여라|펭수|포텐|만점왕"
)


def _fits(p: Program, seed: dict[str, list[str]], themes: list[str]) -> bool:
    if p.series_key in seed["series"] or set(genres_of(p)) & set(seed["genres"]):
        return True
    return any(in_theme(BY_KEY[k], p) for k in themes if k in BY_KEY)


def _unfit(p: Program, extra: Any = None) -> bool:
    """어린이·학습·외국어·성인 방송 (팀 엔진 판정 + 처음 설정과 같은 어린이 규칙)."""
    return bool(program_kind(p, extra)) or _kids(p)


def _kids(p: Program) -> bool:
    """어린이·학생 방송 (처음 설정 어린이 규칙 + 학습 + EBS 만화)."""
    ebs = (p.channel_id or "").upper().startswith("EBS")
    return (
        setup_search.is_kids(p.title)
        or bool(STUDY.search(p.title))
        or (ebs and bool(KIDS_EBS.search(p.title)))
    )


def fake_history(
    programs: list[Program],
    senior_id: str,
    seed: dict[str, list[str]],
    themes: list[str],
    watched: list[str],
    days: int,
    day: date,
    rnd: random.Random,
    extra: Any = None,
) -> list[WatchLog]:
    wake, sleep = datetime.combine(day, time(6)), datetime.combine(day, time(22))
    # 12/11 사용자: 빨리 감기 뒤 하루표에 TV 유치원·EBSe 초등 같은 어린이·학습·외국어 방송이 '새로' 들어감.
    # 원인 = 가상 기록이 그런 방송을 5분 넘게 '본' 것으로 남겨 팀 엔진의 부적합 거름(unfit_ok)이 풀림 → 가상 기록에서 뺌
    pool = [p for p in programs if wake <= p.start < sleep and p.end > p.start and not _unfit(p, extra)]
    fits = {p.id: _fits(p, seed, themes) for p in pool}
    taste_pool = [p for p in pool if fits[p.id]]
    other = [p for p in pool if not fits[p.id]]
    first: dict[str, Program] = {}
    for p in pool:
        first.setdefault(p.series_key, p)
    logs: list[WatchLog] = []
    for k in range(days, 0, -1):
        taken: list[tuple[Program, float]] = []

        def take(p: Program, lo: float, hi: float, taken=taken) -> None:
            if any(p.start < q.end and q.start < p.end for q, _ in taken):
                return
            mins = (p.end - p.start).total_seconds() / 60
            taken.append((p, round(min(mins, rnd.uniform(lo, hi)), 1)))

        for key in watched:  # 시연 중 직접 튼 방송 = 매일 챙겨 봄
            if key in first:
                take(first[key], 40, 60)
        for key in seed["series"]:  # 처음 설정에서 고른 프로그램 = 사흘 중 이틀꼴
            if key in first and rnd.random() < 0.7:
                take(first[key], 30, 55)
        goal = len(taken) + FF_TASTE_PER_DAY
        for p in rnd.sample(taste_pool, min(len(taste_pool), FF_TASTE_PER_DAY * 3)):
            if len(taken) >= goal:
                break
            take(p, 25, 55)
        for p in rnd.sample(other, min(len(other), FF_OTHER_PER_DAY * 3))[:FF_OTHER_PER_DAY]:
            take(p, 8, 20)
        for p, mins in sorted(taken, key=lambda t: t[0].start):
            logs.append(
                WatchLog(
                    senior_id=senior_id,
                    channel_id=p.channel_id,
                    series_key=p.series_key,
                    genre=p.genre,
                    genres=genres_of(p),
                    cast=list(p.cast or []),
                    started_at=p.start - timedelta(days=k),
                    watched_min=mins,
                    feedback="none",
                    how_started="chosen",
                    cancelled=False,
                )
            )
    return logs


@contextmanager
def loaded(session: Session, viewer: str, req: TvPlanRequest) -> Iterator[SimpleNamespace]:
    """처음 설정 어르신을 세션에만 올리고 팀 엔진 입력을 한 번 읽음 (tv/plan · tv/make · tv/search 가 같이 씀).
    돌려주는 것: x(팀 load_inputs) · view(ZONE 후보) · day · at · seed · themes · history · lg_rows."""
    day = req.date or DEMO_DATE
    at = datetime.combine(day, time.fromisoformat(req.clock)) if req.clock else None
    seed, themes = seed_of(session, req, day)
    with new_senior(session, SENIOR_PREFIX + viewer, seed) as senior:
        x = load_inputs(session, senior.id, day)
        history: list[WatchLog] = []
        if req.days_after:
            key = json.dumps(
                [sorted(req.genres), req.series, req.watched, req.days_after], ensure_ascii=False
            )
            rnd = random.Random(hashlib.sha256(key.encode()).hexdigest())
            history = fake_history(
                x.programs, senior.id, seed, themes, req.watched, req.days_after, day, rnd, x.extra
            )
            # 팀 load_inputs 와 같은 식으로 취향만 다시 (기록을 DB 에 넣지 않고)
            profile = build_profile(history, x.senior, day, x.extra.channels, x.extra.links)
            x = replace(x, logs=history, profile=profile)
        view = view_of(session, x, day)
        lg_rows = list(
            session.scalars(select(LgContent).order_by(LgContent.id))
        )  # service.timeline 과 같은 목록
        yield SimpleNamespace(
            x=x, view=view, day=day, at=at, seed=seed, themes=themes, history=history, lg_rows=lg_rows
        )


def tv_plan(session: Session, viewer: str, req: TvPlanRequest) -> TvPlanResponse:
    with loaded(session, viewer, req) as ctx:
        x, view, day, at = ctx.x, ctx.view, ctx.day, ctx.at
        seed, themes, history, lg_rows = ctx.seed, ctx.themes, ctx.history, ctx.lg_rows
        # 12/11 사용자: 빨리 감기 뒤 어린이·학습 방송이 '새로' 들어감 → 하루표 후보에서만 뺌 (채널 ▲▼ 편성표는 그대로)
        progs = [p for p in x.programs if not _kids(p)]
        entries = build_plan(progs, x.lg, x.senior, x.profile, x.rules, day, x.extra)
        day_items = [
            _item(e.source, x.numbers.get(e.channel_id), e.kind, make_reason(e, x.profile), row=e)
            for e in entries
        ]
        day_items = _no_overlap(day_items)
        order = themes + [t.key for t in THEMES if t.featured and t.key not in themes]
        screen = Screen(day, themes)
        day_items = screen.playable(day_items, [])  # 맞는 영상이 없는 칸은 그분이 고른 주제의 영상 칸으로
        shown = list(dict.fromkeys(k for k in req.show if k in BY_KEY))  # 꺼낸 것 맨 앞 (모르는 이름은 버림)
        if history:  # 써 본 뒤엔 ZONE 순서 = 요즘 본 무게 (service.ordered 와 같은 taste.by_theme)
            w = taste.by_theme(view.logs, day)
            order = sorted(order, key=lambda k: (-round(w.get(k, 0.0), 6), order.index(k)))
        order = shown + [k for k in order if k not in shown]
        zones = [_zone(session, view, k, at, lg_rows, screen) for k in order]
        channels = channels_at(session, x.programs, at)
        for c in channels:  # 채널 ▲▼ · 번호로 틀기: 같은 프로그램 영상이 있을 때만 (없으면 화면이 그림으로)
            c.now = c.now and c.now.model_copy(update={"video": screen.video(c.now)})
            c.next = c.next and c.next.model_copy(update={"video": screen.video(c.next)})
        mixes = []
        for parts in combinations(mix.MIX_KEYS, 2):
            slots = build(view, mix.themes(tuple(sorted(parts))), (), at) or build(view, mix.themes(parts))
            mixes.append(
                TvMix(
                    key=mix.mix_key(parts),
                    items=screen.playable([_slot_item(s) for s in slots], list(parts)),
                )
            )  # 조합 제안은 실시간만 (맞는 영상이 없는 칸은 그 주제 영상 칸으로)
        suggest = _suggest(themes, zones)
        if history:
            got = mix.suggest(view, set(), {}, at)
            suggest = mix.mix_key(got.parts) if got else suggest
        titles = {p.series_key: p.title for p in x.programs}  # 세션을 닫기 전에 (닫으면 다시 읽음)
    return TvPlanResponse(
        date=day.isoformat(),
        at=at,
        seed=seed,
        themes=order,
        day=day_items,
        now_index=_now_index(day_items, at),
        zones=zones,
        mixes=mixes,
        suggest=suggest,
        channels=channels,
        history=[
            TvLog(
                date=lg.started_at.date().isoformat(),
                title=titles.get(lg.series_key, lg.series_key),
                series_key=lg.series_key,
                minutes=lg.watched_min,
                themes=themes_of(
                    SimpleNamespace(title=titles.get(lg.series_key, ""), genre=lg.genre, genres=lg.genres)
                ),
            )
            for lg in history
        ],
    )


router = APIRouter()
DB = Annotated[Session, Depends(get_session)]


@router.get("/{viewer}/tv/setup", response_model=TvSetupResponse, include_in_schema=False)
def get_setup(
    viewer: str,
    session: DB,
    day: Annotated[date | None, Query(alias="date")] = None,
    per: Annotated[int, Query(ge=1, le=SETUP_PER_MAX)] = SETUP_PER_GENRE,
) -> TvSetupResponse:
    return setup_candidates(session, day or DEMO_DATE, per)


def search_setup(session: Session, q: str, day: date) -> TvSearchResponse:
    words = setup_search.words_of(q)
    labels = {label: g for label, (g, _, _) in SETUP_GENRES.items()}
    found = setup_search.search(setup_search.pool(session, day), words, labels) if words else []
    span = timedelta(days=setup_search.SEARCH_DAYS)
    said = " ".join(words)
    if not words:
        reply = "찾을 프로그램 이름이나 출연자를 말씀해 주세요. 예: “동물농장”, “임영웅 나오는 거”"
    elif found:
        reply = f"‘{said}’ 프로그램을 {len(found)}개 찾았어요. 보신 걸 골라 주세요."
    else:
        reply = f"편성표에서 ‘{said}’ 프로그램을 못 찾았어요. 다른 이름으로 말씀해 보세요."
    return TvSearchResponse(
        query=q,
        words=words,
        date_from=(day - span).isoformat(),
        date_to=(day + span).isoformat(),
        programs=[
            TvSetupProgram(
                title=r.title,
                series_key=r.series_key,
                channel_id=r.channel_id,
                genres=r.genres,
                themes=r.themes,
                why=why,
                thumb=_thumb(r.title, day),
            )
            for r, why in found
        ],
        say=reply,
    )


@router.get("/{viewer}/tv/setup/search", response_model=TvSearchResponse, include_in_schema=False)
def get_setup_search(
    viewer: str,
    session: DB,
    q: Annotated[str, Query(max_length=100)] = "",
    day: Annotated[date | None, Query(alias="date")] = None,
) -> TvSearchResponse:
    return search_setup(session, q, day or DEMO_DATE)


@router.post("/{viewer}/tv/plan", response_model=TvPlanResponse, include_in_schema=False)
def post_plan(viewer: str, req: TvPlanRequest, session: DB) -> TvPlanResponse:
    bad = [g for g in req.genres if g not in SETUP_GENRES]
    if bad:
        raise HTTPException(422, f"모르는 장르예요: {', '.join(bad)}")
    return tv_plan(session, viewer, req)


class TvFindResponse(BaseModel):
    title: str
    status: str = Field(description="cached · found · none · off(찾기 꺼짐) · cap(오늘 한도) · error")
    video: TvVideo | None = None


@router.get("/{viewer}/tv/find", response_model=TvFindResponse, include_in_schema=False)
def get_find(
    viewer: str,
    title: Annotated[str, Query(min_length=1, max_length=120)],
    channel: Annotated[str, Query(max_length=40)] = "",
) -> TvFindResponse:
    """틀 영상이 없는 칸을 틀었을 때 화면이 부름: 그 프로그램 영상을 유튜브 공식 채널에서 찾아 봄 (ytsearch.py).
    못 찾으면 video 없음 → 화면은 방송 이름·그림 그대로 (다른 영상으로 메우지 않음)."""
    pick, status = ytsearch.find(title, own=channel)
    video = pick and TvVideo(
        id=pick.id, title=pick.title, channel=pick.channel, start=pick.start, how=pick.how
    )
    return TvFindResponse(title=title, status=status, video=video)
