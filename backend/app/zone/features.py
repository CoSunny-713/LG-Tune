"""ZONE 기능 (12/9 사용자 결정, 기획서 11-3). 드라마·예능·뉴스는 기능 없음.

| ZONE | 기능 | 자료 |
| 여행 | 여기 어디야(방송 속 장소) · 가고 싶은 곳 지도 저장 · 나들이 계획 짜 주기 · 내 폰으로 보내기 | 회차 정보(episode.py) · 좌표(Nominatim) |
| 요리 | 방송 음식 · 인원수별 레시피 · 장보기 목록 내 폰으로 | 회차 정보 · AI '일반 요리법' |
| 추억 | 최애 모음(자주 본 옛 방송 + 7일 방송) · 좋아하는 가수 공연 일정 내 폰으로 (예매는 추후 연동) | 시청 기록 · 편성 · KOPIS |
| 배움 | 취미 가이드 · 문화 탐방 노트(방송 속 유적·전시) | AI · 회차 정보 |
| 응원 | 팬 캘린더 (응원 팀 경기·시작 알림) | 편성 |
| 운동 | 아침·저녁 운동 방송 · 따라 본 기록 (기기 연동 없음) | 편성 · 시청 기록 |

AI 가 방송 속 음식·장소를 지어내지 않게: 회차 정보는 출처가 있는 이름만, 레시피는 늘 '일반 요리법' 표시.
보내기는 본문(share_text)만 만든다. 12/10 사용자: 'LG 버디로 보내면 내 폰에 도착' (가족 카카오톡 아님).
시연에서는 TV 화면이 중계(relay.py)로 폰 리모컨에 실제로 보낸다 (buddy.note). 실제 LG 버디 연동은 자리만.
"""

import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, time, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..data.sources import SourceError
from ..engine.service import SeniorNotFound
from ..models.db import Channel, Program, Senior, WatchLog
from . import eats, episode, pointbook, taste
from .adapters import (
    SAMPLES,
    SENIOR_SINGERS,
    Concert,
    Concerts,
    DemoConcerts,
    FakeConcerts,
    Guide,
    guide_named,
    make_ai,
    make_concerts,
    make_geocoder,
    snapshot_concerts,
)
from .contracts import (
    AnimalGroup,
    AnimalsResponse,
    ConcertItem,
    ConcertsResponse,
    ExerciseDay,
    ExerciseRecord,
    ExerciseResponse,
    ExerciseSlot,
    FanCalendarResponse,
    FavoriteAiring,
    FavoriteItem,
    FavoritesResponse,
    FeatureAnswer,
    FeatureDish,
    FeatureEpisode,
    FeaturePlace,
    FeaturePrefs,
    GameItem,
    HobbyGuide,
    Ingredient,
    OutingEat,
    OutingResponse,
    OutingStop,
    PlaceSaveRequest,
    PlacesResponse,
    ProgramAbout,
    RecipeRequest,
    RecipeResponse,
    SavedPlace,
    ThemeAiring,
)
from .env import env
from .models import ZonePlace, ZonePref
from .reader import logs_with_titles
from .themes import BY_KEY, in_theme, norm

CULTURE_KINDS = ("유적", "전시", "공연장", "박물관", "미술관")
OSM_CREDIT = "© OpenStreetMap contributors (ODbL)"
KOPIS_CREDIT = "자료: KOPIS 공연예술통합전산망 (예술경영지원센터)"
NO_INFO = "방송 정보에 없어요."
NO_RECIPE = "이 음식의 요리법은 아직 준비하지 못했어요."
NO_GUIDE = "이 방송에 맞는 취미 가이드는 아직 준비하지 못했어요."
NO_GUIDE_HEALTH = (
    "건강 방송은 따라 하기 가이드를 만들지 않아요. 몸 상태에 맞는 방법은 병원에서 확인해 주세요."
)
# 건강·병 이야기 제목 (배움 ZONE 에 건강 방송이 많음). 이런 제목으로는 '따라 해 보기'를 만들지 않음
HEALTH = re.compile(
    r"건강|명의|생로|피곤|질환|질병|증후군|통증|디스크|당뇨|혈압|혈관|심장|척추|관절|오십견|요실금|치매|비만|위암|전립선|발암"
    r"|파킨슨|두통|수술|치료|환자|병원|검진|백신|흡연|내장지방|뱃살|노화|체중|다이어트|허리|화병|예민"
)


def image_for(name: str) -> str:
    """음식·장소 이름 → 예시 사진 ('sample:<이름>', 확인 화면에 든 사진). 없으면 빈 글자 → 화면이 주제 그림으로.

    실제 서비스는 이 자리에 식약처 레시피 DB 완성 사진·TourAPI 사진 주소를 넣음 (방송 화면 캡처는 안 씀).
    """
    key = SAMPLES.get("images", {}).get(name.strip())
    return f"sample:{key}" if key else ""


def hobby_image(topic: str) -> str:
    key = next((v for k, v in SAMPLES.get("hobby_images", {}).items() if k in topic), "")
    return f"sample:{key}" if key else ""


class ProgramNotFound(LookupError):
    pass


def _senior(session: Session, sid: str) -> None:
    if session.get(Senior, sid) is None:
        raise SeniorNotFound(sid)


# 편성표에 없는 방송(확인 화면 예시 등)을 이름으로 부를 때 쓰는 id: title:<주제>:<날짜>:<이름>
TITLE_ID = "title:"
GENRE_OF = {"food": "요리", "travel": "여행", "culture": "취미"}


def _program(session: Session, pid: str) -> Program:
    if pid.startswith(TITLE_ID):
        theme, day, title = (pid[len(TITLE_ID) :].split(":", 2) + ["", ""])[:3]
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise ProgramNotFound(pid) from None
        return program_by_title(session, title, theme, d)
    p = session.get(Program, pid)
    if p is None:
        raise ProgramNotFound(pid)
    return p


def program_by_title(session: Session, title: str, theme: str, day: date) -> Program:
    """이름으로 방송 찾기. 편성표에 있으면 그날(없으면 가장 가까운 앞) 회차, 없으면 저장 안 하는 임시 방송.

    임시 방송은 주제(theme)로 장르만 붙여 회차 정보 찾기에만 쓴다 (DB 에 안 넣음).
    """
    t = episode.base_title(title)
    if not t:
        raise ProgramNotFound(title)
    rows = [
        p
        for p in session.scalars(
            select(Program).where(Program.title.like(f"{t}%")).order_by(Program.start.desc())
        )
        if episode.base_title(p.title) == t
    ]
    if rows:
        return next((p for p in rows if p.start.date() <= day), rows[-1])
    # 12/10 화면 속 질문(ask)은 어느 주제든 → 테마 표의 첫 장르로
    g = GENRE_OF.get(theme) or (BY_KEY[theme].genres[0] if theme in BY_KEY and BY_KEY[theme].genres else "")
    if not g:
        raise ProgramNotFound(title)
    start = datetime.combine(day, time(12))
    return Program(
        id=f"{TITLE_ID}{theme}:{day.isoformat()}:{t}",
        channel_id="",
        title=t,
        series_key=t,
        genre=g,
        genres=[g],
        start=start,
        end=start + timedelta(hours=1),
        cast=[],
    )


def _programs(session: Session, start: datetime, end: datetime) -> list[Program]:
    return list(
        session.scalars(
            select(Program)
            .where(Program.start >= start, Program.start < end)
            .order_by(Program.start, Program.id)
        )
    )


def _day0(d: date) -> datetime:
    return datetime.combine(d, time.min)


def _when(t: datetime) -> str:
    """'12월 1일 19시 30분' (윈도에서 안 되는 %-m 대신)."""
    return f"{t.month}월 {t.day}일 {t.hour}시 {t.minute:02d}분"


# ---------------------------------------------------------------- 설정 (응원 팀·가수·식구 수)


def who(session: Session, sid: str) -> dict:
    """화면이 쓸 어르신 id: 그 id 가 있으면 그대로, 없으면(시연 화면 demo1 등) DB 첫 어르신."""
    s = session.get(Senior, sid) or session.scalars(select(Senior).order_by(Senior.id)).first()
    if s is None:
        raise SeniorNotFound(sid)
    return {"senior_id": s.id, "name": s.name, "asked": sid, "same": s.id == sid}


def get_prefs(session: Session, sid: str) -> FeaturePrefs:
    _senior(session, sid)
    rows = {
        r.key: list(r.value or []) for r in session.scalars(select(ZonePref).where(ZonePref.senior_id == sid))
    }
    servings = rows.get("servings") or ["2"]
    return FeaturePrefs(
        teams=rows.get("teams", []),
        artists=rows.get("artists", []),
        servings=int(servings[0]) if str(servings[0]).isdigit() else 2,
    )


def put_prefs(session: Session, sid: str, p: FeaturePrefs) -> FeaturePrefs:
    _senior(session, sid)
    clean = lambda xs: list(dict.fromkeys(x.strip() for x in xs if x and x.strip()))[:10]
    want = {"teams": clean(p.teams), "artists": clean(p.artists), "servings": [str(p.servings)]}
    have = {r.key: r for r in session.scalars(select(ZonePref).where(ZonePref.senior_id == sid))}
    for k, v in want.items():
        if k in have:
            have[k].value = v
        else:
            session.add(ZonePref(senior_id=sid, key=k, value=v))
    session.commit()
    return get_prefs(session, sid)


# ---------------------------------------------------------------- 회차 정보 (여행·요리·배움 공통)


def episode_of(session: Session, sid: str, pid: str, kinds: tuple[str, ...] | None = None) -> FeatureEpisode:
    _senior(session, sid)
    return _episode(session, _program(session, pid), kinds)


def episode_by_title(
    session: Session, sid: str, title: str, theme: str, day: date, kinds: tuple[str, ...] | None = None
) -> FeatureEpisode:
    """제목으로 회차 정보. 없으면(유튜브·LG 채널 칸 등) 제목에 나온 곳·음식으로 (pointbook, 샘플은 안 붙임)."""
    _senior(session, sid)
    ep = _episode(session, program_by_title(session, title, theme, day), kinds)
    if ep.status != "found" and kinds is None:
        hit = pointbook.find(title, "", theme)
        if hit:
            return _point_episode(hit, ep, ep.title)
    return ep


def ask_of(session: Session, sid: str, pid: str, question: str) -> FeatureAnswer:
    """화면 속 질문 (ask.py). 편성표 방송 id 로."""
    from . import ask

    _senior(session, sid)
    return ask.answer(session, _program(session, pid), question)


def ask_by_title(
    session: Session, sid: str, title: str, theme: str, day: date, question: str
) -> FeatureAnswer:
    from . import ask

    _senior(session, sid)
    return ask.answer(
        session, program_by_title(session, title, theme if theme in BY_KEY else "culture", day), question
    )


def _about(session: Session, p: Program) -> ProgramAbout | None:
    """편성표에 있는 방송이면 채널·장르·시각·출연자 (임시 방송은 없음)."""
    ch = session.get(Channel, p.channel_id) if p.channel_id else None
    if ch is None:
        return None
    return ProgramAbout(
        channel=ch.name,
        number=ch.number,
        genre=p.genre or "",
        start=p.start.strftime("%H:%M"),
        end=p.end.strftime("%H:%M"),
        cast=[c for c in (p.cast or []) if c][:3],
        live=bool(p.is_live),
        rerun=bool(episode.RERUN.search(p.title or "")),
    )


def _ida(word: str) -> str:
    """'…이에요/…예요' (받침 있으면 이에요). 한글이 아니면 이에요."""
    c = (word or " ")[-1]
    if "가" <= c <= "힣":
        return "이에요" if (ord(c) - 0xAC00) % 28 else "예요"
    return "이에요"


def _clock(hm: str) -> str:
    h, m = (int(x) for x in hm.split(":"))
    ampm = "오전" if h < 12 else "오후"
    h12 = h % 12 or 12
    return f"{ampm} {h12}시" + (f" {m}분" if m else "")


def say_about(title: str, a: ProgramAbout) -> str:
    """'저게 뭐야?' 첫 대답 한 줄 (TV 가 읽음). 편성표 사실만."""
    what = "재방송" if a.rerun else "생방송" if a.live else ""
    name = f"{a.channel} ‘{title}’"
    line = f"지금 보시는 건 {name} {what}{_ida(what)}." if what else f"지금 보시는 건 {name}{_ida(title)}."
    if a.genre:
        line += f" {a.genre} 방송이고, {_clock(a.end)}까지 해요."
    else:
        line += f" {_clock(a.end)}까지 해요."
    if a.cast:
        line += f" {', '.join(a.cast)} 님이 나와요."
    return line


def _episode(session: Session, p: Program, kinds: tuple[str, ...] | None) -> FeatureEpisode:
    ep = episode.ensure(session, p)
    title = episode.base_title(p.title)
    about = _about(session, p)
    base = {"program_id": p.id, "title": title, "air_date": p.start.date().isoformat(), "about": about}

    def none(status: str) -> FeatureEpisode:
        # 회차 정보가 없어도 편성표에 있는 방송이면 '무슨 방송인지'는 답함. 방송 속 곳·음식은 지어내지 않음
        if about is None:
            return FeatureEpisode(**base, status=status, say=NO_INFO)
        tail = " 오늘 나온 곳·음식은 방송 정보에 없어요." if status != "not_topic" else ""
        return FeatureEpisode(**base, status=status, say=say_about(title, about) + tail)

    if ep is None:
        return none("none" if episode.wanted(p) else "not_topic")
    places = [
        FeaturePlace(**{**x, "image": x.get("image") or image_for(x.get("name", ""))})
        for x in ep.places
        if not kinds or x.get("kind") in kinds
    ]
    dishes = [
        FeatureDish(**{**x, "image": x.get("image") or image_for(x.get("name", ""))}) for x in ep.dishes
    ]
    found = ep.status == "found" and bool(places or (dishes and not kinds))
    if not found:
        return none("none" if ep.status != "error" else "error")
    return FeatureEpisode(
        **base,
        status="found",
        places=places,
        dishes=[] if kinds else dishes,
        sample=ep.sample,
        say=_say_episode(places, [] if kinds else dishes),
    )


def _say_episode(places: list[FeaturePlace], dishes: list[FeatureDish]) -> str:
    if places:
        more = f" 외 {len(places) - 1}곳" if len(places) > 1 else ""
        last = more or places[0].name
        ga = "이" if _ida(last) == "이에요" else "가"
        return f"‘{places[0].name}’{more}{ga} 나왔어요. 가고 싶은 곳 지도에 저장할까요?"
    names = "·".join(d.name for d in dishes[:2])
    return f"오늘 방송 음식은 {names}{_ida(names)}. 몇 인분으로 정리해 드릴까요?"


def point(session: Session, sid: str, pid: str | None, title: str, video: str, theme: str) -> FeatureEpisode:
    """My Point 한 장 (12/11): 회차 정보에 곳·음식이 있으면 그것, 없으면 '제목에 나온 곳·음식'(pointbook).

    유튜브·LG 채널 칸처럼 편성표에 없는 칸도 받음 (pid 없음). 제목에도 없으면 표시 붙은 시연 샘플,
    그것도 없으면 회차 조회 결과(무슨 방송인지) 그대로. 방송 장면을 알아보는 게 아니라 제목이 말한 것만 답함.
    """
    _senior(session, sid)
    base: FeatureEpisode | None = None
    if pid:
        try:
            base = _episode(session, _program(session, pid), None)
        except ProgramNotFound:
            base = None
    if base and base.status == "found":
        return base
    # 시연 샘플은 편성표 방송 칸이고 다른 영상이 나오는 중이 아닐 때만 (영상 제목과 어긋나는 곳·음식을 붙이지 않음)
    hit = pointbook.find(
        video, title or (base.title if base else ""), theme, sample_ok=bool(pid) and not video
    )
    name = episode.base_title(title or video)
    if not hit:
        return base or FeatureEpisode(program_id="", title=name, air_date="", status="not_topic", say=NO_INFO)
    return _point_episode(hit, base, name)


def _point_episode(hit: pointbook.Point, base: FeatureEpisode | None, name: str) -> FeatureEpisode:
    """pointbook 이 찾은 곳·음식을 회차 정보 모양으로. base = 편성표 회차 조회 결과(있으면 방송 사실을 그대로 둠)."""
    places = [FeaturePlace(**x) for x in hit.places]
    dishes = [FeatureDish(**{**x, "image": image_for(x["name"])}) for x in hit.dishes]
    if places:
        say = f"{places[0].lead or places[0].name} 가고 싶은 곳 지도에 저장할까요?"
    else:
        names = "·".join(d.name for d in dishes[:2])
        head = "이 방송의 음식은" if hit.sample else "제목에 나온 음식은"
        say = f"{head} {names}{_ida(names)}. 몇 인분으로 정리해 드릴까요?"
    return FeatureEpisode(
        program_id=base.program_id if base else "",
        title=base.title if base else name,
        air_date=base.air_date if base else "",
        status="found",
        places=places,
        dishes=dishes,
        sample=hit.sample,
        say=say,
        about=base.about if base else None,
    )


def culture_note(session: Session, sid: str, pid: str) -> FeatureEpisode:
    """문화 탐방 노트 = 방송 속 유적·전시만."""
    return episode_of(session, sid, pid, kinds=CULTURE_KINDS)


# ---------------------------------------------------------------- 여행: 가고 싶은 곳 지도


def _saved(r: ZonePlace) -> SavedPlace:
    src = [{"url": r.source_url, "title": r.program_title}] if r.source_url else []
    return SavedPlace(
        id=r.id,
        name=r.name,
        region=r.region,
        kind=r.kind,
        lat=r.lat,
        lng=r.lng,
        sources=src,
        program_title=r.program_title,
        air_date=r.air_date,
        sample=r.sample,
        image=image_for(r.name),
    )


def places(session: Session, sid: str) -> PlacesResponse:
    _senior(session, sid)
    rows = session.scalars(
        select(ZonePlace)
        .where(ZonePlace.senior_id == sid, ZonePlace.active.is_(True))
        .order_by(ZonePlace.saved_at)
    ).all()
    out = [_saved(r) for r in rows]
    lines = ["[가고 싶은 곳]"] + [
        f"· {p.name}"
        + (f" ({p.region})" if p.region else "")
        + (f" — {p.program_title}에서" if p.program_title else "")
        for p in out
    ]
    return PlacesResponse(
        places=out,
        share_text="\n".join(lines) if out else "",
        map_credit=OSM_CREDIT if env.real("geocoder") else "",
    )


def save_place(session: Session, sid: str, req: PlaceSaveRequest) -> SavedPlace:
    _senior(session, sid)
    name = req.name.strip()
    if not name:
        raise ValueError("장소 이름이 비어 있어요")
    dup = session.scalars(
        select(ZonePlace).where(
            ZonePlace.senior_id == sid, ZonePlace.name == name, ZonePlace.active.is_(True)
        )
    ).first()
    if dup:
        return _saved(dup)
    row = ZonePlace(senior_id=sid, name=name, region=req.region, kind=req.kind)
    if req.program_id:
        p = _program(session, req.program_id)
        ep = episode.ensure(session, p)
        hit = next((x for x in (ep.places if ep else []) if x.get("name") == name), None)
        row.program_title = episode.base_title(p.title)
        row.air_date = p.start.date().isoformat()
        if hit:
            row.region, row.kind = hit.get("region", ""), hit.get("kind", "")
            row.lat, row.lng = hit.get("lat"), hit.get("lng")
            row.source_url = next((s.get("url", "") for s in hit.get("sources", []) if s.get("url")), "")
            row.sample = bool(ep and ep.sample)
    known = pointbook.place_named(name)
    if known and not row.region:  # 제목에 나온 곳(My Point 사전): 지역·종류·그 곳 좌표
        row.region, row.kind = known.get("region", ""), row.kind or known.get("kind", "")
        row.lat, row.lng = known.get("lat"), known.get("lng")
    if row.lat is None:
        got = make_geocoder().locate(name, row.region)
        row.lat, row.lng = got if got else (None, None)
    session.add(row)
    session.commit()
    return _saved(row)


OUTING_MAX = 3  # 하루에 도는 곳 (어르신 걸음에 맞춘 우리 규칙)
OUTING_TIPS = [
    "여는 날과 시간은 가기 전에 전화나 누리집으로 확인해 주세요.",
    f"한 곳에서 넉넉히 쉬어 가시라고 하루 {OUTING_MAX}곳까지만 넣었어요.",
    "폰에서 지도 주소를 누르면 가는 길이 나와요.",
]


def _exact(r: ZonePlace) -> bool:
    """그 곳 자체의 좌표인가. 시연 샘플 좌표(시군청 근처 대략값)는 그 곳 위치가 아니라서 거리·길찾기에 안 씀."""
    if r.lat is None or r.lng is None:
        return False
    return not any(
        abs(r.lat - la) < 1e-4 and abs(r.lng - lo) < 1e-4 for la, lo in SAMPLES["regions"].values()
    )


def _km(a: ZonePlace, b: ZonePlace) -> float | None:
    """두 곳의 직선거리(km). 어느 한쪽이라도 그 곳 좌표가 아니면 None."""
    if not (_exact(a) and _exact(b)):
        return None
    p, q = math.radians(a.lat), math.radians(b.lat)
    h = (
        math.sin((q - p) / 2) ** 2
        + math.cos(p) * math.cos(q) * math.sin(math.radians(b.lng - a.lng) / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _map_url(r: ZonePlace) -> str:
    name = quote(r.name.replace(",", " "))
    if not _exact(r):
        return f"https://map.kakao.com/link/search/{name}"
    return f"https://map.kakao.com/link/to/{name},{r.lat:.5f},{r.lng:.5f}"


def outing(session: Session, sid: str, region: str | None = None) -> OutingResponse:
    """나들이 계획: 담아 둔 곳 중 한 지역을 골라(안 주면 가장 최근에 담은 곳의 지역) 가까운 곳부터 이어 3곳까지.

    AI 를 쓰지 않는다. 순서는 좌표 직선거리로만 정하고, 여는 시간·걸리는 시간은 만들지 않는다."""
    _senior(session, sid)
    rows = session.scalars(
        select(ZonePlace)
        .where(ZonePlace.senior_id == sid, ZonePlace.active.is_(True))
        .order_by(ZonePlace.saved_at, ZonePlace.id)
    ).all()
    regions = list(dict.fromkeys(r.region for r in rows if r.region))
    if not rows:
        return OutingResponse(
            region="",
            stops=[],
            share_text="",
            say="가고 싶은 곳을 먼저 담아 주세요. 여행 방송을 보다가 “담아 줘”라고 하시면 돼요.",
        )
    pick = region if region in regions else rows[-1].region
    left = [r for r in rows if r.region == pick]
    route = [left.pop(0)]  # 먼저 담은 곳에서 출발, 다음은 가장 가까운 곳 (좌표 없는 곳은 담은 순서로 뒤에)
    while left and len(route) < OUTING_MAX:
        far = [(d, i) for i, r in enumerate(left) if (d := _km(route[-1], r)) is not None]
        route.append(left.pop(min(far)[1] if far else 0))

    def stop(i: int, r: ZonePlace, prev: ZonePlace | None) -> OutingStop:
        km = _km(prev, r) if prev is not None else None
        km = None if km is None else round(km, 1) if km < 10 else float(round(km))
        # 샘플 대략 좌표로는 실시간으로 안 찾음 (엉뚱한 동네 가게가 붙지 않게) → 받아 둔 자료(곳 이름)만
        exact = _exact(r)
        found = eats.near(r.lat, r.lng, name=r.name) if exact else eats.saved(r.name)
        far = eats.abroad(r.lat if exact else None, r.lng if exact else None, r.region)
        return OutingStop(
            eats=[OutingEat(**vars(e)) for e in found],
            eats_note=eats.ABROAD_NOTE if far and not found else "",
            order=i + 1,
            name=r.name,
            region=r.region,
            kind=r.kind,
            program_title=r.program_title,
            image=image_for(r.name),
            from_prev_km=km,
            map_url=_map_url(r),
            sample=r.sample,
        )

    stops, lines = [], [f"[나들이 계획] {pick}".rstrip()]
    for i, r in enumerate(route):
        stops.append(stop(i, r, route[i - 1] if i else None))
        km = stops[-1].from_prev_km
        note = [f"‘{r.program_title}’에 나온 곳"] if r.program_title else []
        note += [f"앞 곳에서 직선거리 약 {km:g}km"] if km is not None else []
        lines += [
            f"{i + 1}. {r.name}" + (f" — {', '.join(note)}" if note else ""),
            f"   지도: {stops[-1].map_url}",
        ]
        lines += [
            f"   근처 밥집: {e.name}" + (f" ({e.address})" if e.address else "") + f" · 자료 {e.source}"
            for e in stops[-1].eats
        ]
        lines += [f"   근처 밥집: {stops[-1].eats_note}"] if stops[-1].eats_note else []
    later = [r.name for r in left]
    if later:
        lines.append("다음에 갈 곳: " + ", ".join(later))
    # 둘째 날 (화면용): 미룬 곳을 같은 방식으로 한 번 더 이음. 보내는 글은 그대로 '다음에 갈 곳' 한 줄
    second: list[ZonePlace] = [left.pop(0)] if left else []
    while left and len(second) < OUTING_MAX:
        far = [(d, i) for i, r in enumerate(left) if (d := _km(second[-1], r)) is not None]
        second.append(left.pop(min(far)[1] if far else 0))
    days = [stops] + (
        [[stop(i, r, second[i - 1] if i else None) for i, r in enumerate(second)]] if second else []
    )
    lines.append("· " + OUTING_TIPS[0])
    where = f"{pick} " if pick else ""
    return OutingResponse(
        region=pick,
        stops=stops,
        days=days,
        later=later,
        regions=regions,
        tips=OUTING_TIPS,
        share_text="\n".join(lines),
        say=f"{where}나들이 계획을 {len(stops)}곳으로 짰어요. 내 폰으로 보내 드릴까요?",
        sample=any(r.sample for r in route),
    )


def delete_place(session: Session, sid: str, place_id: int) -> None:
    _senior(session, sid)
    row = session.get(ZonePlace, place_id)
    if row is None or row.senior_id != sid or not row.active:
        raise ProgramNotFound(f"place:{place_id}")
    row.active = False
    session.commit()


# ---------------------------------------------------------------- 요리: 인원수별 레시피 · 장보기

_recipes: dict[tuple[str, str, int], RecipeResponse] = {}
_guides: dict[tuple[str, str], HobbyGuide] = {}


def recipe(session: Session, sid: str, req: RecipeRequest) -> RecipeResponse:
    prefs = get_prefs(session, sid)
    dish = req.dish.strip()
    if not dish:
        raise ValueError("음식 이름이 비어 있어요")
    n = req.servings or prefs.servings
    url = ""
    if req.program_id:
        ep = episode.ensure(session, _program(session, req.program_id))
        url = next((d.get("recipe_url", "") for d in (ep.dishes if ep else []) if d.get("name") == dish), "")
    ai = make_ai()
    key = (getattr(ai, "name", ""), dish, n)
    if key not in _recipes:
        r = ai.recipe(dish, n)
        shop = r.shopping or [i["name"] for i in r.ingredients]
        amount = {i["name"]: i["amount"] for i in r.ingredients}
        _recipes[key] = RecipeResponse(
            dish=dish,
            servings=n,
            ingredients=[Ingredient(**i) for i in r.ingredients],
            steps=r.steps,
            shopping=shop,
            # 재료·순서가 비면(사전에 없는 음식 + AI 꺼짐) 빈 틀 대신 없다고 알림
            label="일반 요리법 (방송 레시피 그대로가 아니에요)" if r.steps else NO_RECIPE,
            # 내 폰으로 가는 장보기 글에는 분량도 (얼마나 살지 알 수 있게)
            share_text="\n".join(
                [f"[장보기] {dish} {n}인분"] + [f"· {x} {amount.get(x, '')}".rstrip() for x in shop]
            )
            if shop
            else "",
            appliance=list(getattr(r, "cook", []) or []),
        )
    return _recipes[key].model_copy(update={"recipe_url": url, "image": image_for(dish)})


# ---------------------------------------------------------------- 배움: 취미 가이드


HOBBY_NAME_MAX = 30  # 이보다 길면 취미 이름이 아니라 영상 제목으로 봄


def _book_guide(topic: str) -> Guide:
    g = guide_named(topic)
    if not g:
        return Guide(topic=topic, steps=[], prep=[], record_tip="")
    return Guide(topic=g["name"], steps=list(g["steps"]), prep=list(g["prep"]), record_tip=g["record_tip"])


def hobby(session: Session, sid: str, topic: str) -> HobbyGuide:
    """취미 가이드. 건강·병 이야기 방송은 따라 하기를 만들지 않고(12/10: 건강은 답 대신 안내), 모르는 주제는 없다고 알림."""
    _senior(session, sid)
    topic = topic.strip()
    if HEALTH.search(topic):
        return HobbyGuide(topic=topic, steps=[], prep=[], record_tip="", label=NO_GUIDE_HEALTH)
    ai = make_ai()
    key = (getattr(ai, "name", ""), topic)
    if key not in _guides:
        # 긴 글 = 영상 제목 → AI 에게 '이 제목을 취미로 시작하는 법'을 시키지 않고 사전(guides.json)에서만 찾음
        g = ai.hobby_guide(topic) if len(topic) <= HOBBY_NAME_MAX else _book_guide(topic)
        _guides[key] = HobbyGuide(
            topic=g.topic,
            steps=g.steps,
            prep=g.prep,
            record_tip=g.record_tip,
            image=hobby_image(g.topic),
            **({} if g.steps else {"label": NO_GUIDE}),
        )
    return _guides[key]


# ---------------------------------------------------------------- 추억: 최애 모음 · 공연 일정


def _logs(session: Session, sid: str, day: date, days: int):
    rows = session.scalars(
        select(WatchLog).where(
            WatchLog.senior_id == sid,
            WatchLog.started_at >= _day0(day) - timedelta(days=days),
            WatchLog.started_at < _day0(day),
        )
    ).all()
    return logs_with_titles(session, list(rows))


HANGUL_NAME = re.compile(r"^[가-힣]{2,5}$")


def _people(programs: list[Program], n: int = 3) -> list[str]:
    """편성표 출연자 칸에 적힌 이름 중 많이 나오는 순 (한글 이름만). 지어낸 이름을 보기로 내놓지 않으려고."""
    count: dict[str, int] = defaultdict(int)
    for p in programs:
        for a in dict.fromkeys(p.cast or []):
            if HANGUL_NAME.match(a or ""):
                count[a] += 1
    return [a for a, _ in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


# 시연 편성표의 날짜와 실제 공연일은 별개다.
def concert_today() -> date:
    return datetime.now(ZoneInfo("Asia/Seoul")).date()


_concert_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="kopis")


def _concerts_by_artist(
    src: Concerts, names: list[str], day: date, days: int
) -> tuple[dict[str, list[Concert]], bool]:
    """조회 순서와 관계없이 방송 출연 순위를 지키고, 일부 실패해도 확인한 일정은 남긴다."""
    tasks = {name: _concert_pool.submit(src.search, name, day, days) for name in names}
    if not tasks:
        return {}, False
    done, pending = wait(tasks.values(), timeout=4)
    for task in pending:
        task.cancel()
    found = {}
    failed = bool(pending)
    for name, task in tasks.items():
        if task in done:
            try:
                if shows := task.result():
                    found[name] = shows
            except SourceError:
                failed = True
    return found, failed


def demo_artists(day: date, days: int = 31) -> list[str]:
    """좋아하는 가수를 안 골랐을 때 보여 줄 가수: 설정값 → 받아 둔 실제 일정이 있는 분 → 후보 목록."""
    first = [env.demo_artist] if env.demo_artist else []
    out = first + [a for a in snapshot_concerts().artists(day, days) or SENIOR_SINGERS[:3] if a not in first]
    return out


def find_concerts(names: list[str], day: date, days: int) -> tuple[dict[str, list[Concert]], str, bool]:
    """실제 KOPIS → 받아 둔 KOPIS 일정 → 시연 샘플. 시연에서 '없어요'로 끝나지 않게 (12/14 사용자).

    돌려주는 출처: kopis | snapshot | sample. sample 은 응답 sample=true 로 남겨 실제 일정으로 오해되지 않게.
    """
    failed = False
    live = make_concerts()
    if not isinstance(live, FakeConcerts):
        found, failed = _concerts_by_artist(live, names, day, days)
        if found:
            return found, "kopis", failed
    snap = snapshot_concerts()
    found = {n: got for n in names if (got := snap.search(n, day, days))}
    if found:
        return found, "snapshot", failed
    demo = DemoConcerts()
    found = {n: got for n in names[:1] if (got := demo.search(n, day, days))}
    return found, "sample", failed


def favorites(session: Session, sid: str, day: date, at: datetime | None = None) -> FavoritesResponse:
    """자주 본 추억 방송(최근 14일 무게) + 좋아하는 가수·배우가 나오는 방송 → 앞으로 7일 방송 시각.

    12/10: 끝난 방송은 '다음 방송'에서 뺌(at). 모을 게 없으면 빈 화면 대신 오늘 남은 추억 방송을 보여 줌."""
    prefs = get_prefs(session, sid)
    memory = BY_KEY["memory"]
    logs = [lg for lg in _logs(session, sid, day, 14) if in_theme(memory, lg)]
    weight = taste.by_series(logs, day)
    titles = {lg.series_key: lg.title for lg in logs}
    ahead = [
        p
        for p in _programs(session, _day0(day), _day0(day) + timedelta(days=7))
        if in_theme(memory, p) and (at is None or p.end > at)
    ]
    candidates = [a for a in _people(ahead, 12) if a not in prefs.artists]
    people = candidates[:3]
    if not prefs.artists:
        # 고를 보기 = 공연 일정을 보여 줄 수 있는 분 (실제 KOPIS 로 확인된 방송 출연자 → 받아 둔 일정의 가수)
        matched: list[str] = []
        src = make_concerts()
        if candidates and not isinstance(src, FakeConcerts):
            matched = list(_concerts_by_artist(src, candidates, concert_today(), 31)[0])
        people = list(dict.fromkeys(matched + demo_artists(concert_today())))[:3]
    items: dict[str, FavoriteItem] = {}
    for p in ahead:  # 좋아하는 분이 나오는 방송이 먼저 (직접 고른 것)
        who = next((a for a in prefs.artists if a in (p.title or "") or a in " ".join(p.cast or [])), "")
        if who and p.series_key not in items:
            items[p.series_key] = FavoriteItem(
                title=episode.base_title(p.title), series_key=p.series_key, reason=f"좋아하는 {who} 나옴"
            )
    for key, _w in sorted(weight.items(), key=lambda kv: -kv[1])[:5]:
        if key not in items:
            items[key] = FavoriteItem(
                title=episode.base_title(titles[key]), series_key=key, reason="요즘 자주 보신 방송"
            )
    fallback = not items
    for p in ahead:  # 세 칸이 안 차면 오늘 남은 추억 방송으로 채움 (시작 순, 프로그램당 한 칸)
        if p.start >= _day0(day) + timedelta(days=1) or len(items) >= 3:
            break
        if p.series_key not in items:
            items[p.series_key] = FavoriteItem(
                title=episode.base_title(p.title), series_key=p.series_key, reason="오늘 하는 추억 방송"
            )
    for p in ahead:
        if p.series_key in items and len(items[p.series_key].airings) < 3:
            items[p.series_key].airings.append(
                FavoriteAiring(program_id=p.id, title=p.title, start=p.start, channel_id=p.channel_id)
            )
    out = list(items.values())
    if not out:
        return FavoritesResponse(items=[], people=people, say="오늘 남은 추억 방송이 편성표에 없어요.")
    nxt = min((a for it in out for a in it.airings), key=lambda a: a.start, default=None)
    head = (
        "아직 자주 보신 방송이 없어서, 오늘 하는 추억 방송을 모았어요."
        if fallback
        else f"최애 방송 {len(out)}개를 모았어요."
    )
    if nxt and at is not None and nxt.start <= at:
        say = head + f" 지금 ‘{nxt.title}’ 하고 있어요."
    else:
        say = head + (f" 다음은 {_when(nxt.start)} ‘{nxt.title}’예요." if nxt else "")
    return FavoritesResponse(items=out, people=people, say=say)


WEEKDAY = "월화수목금토일"


def _show_when(c: ConcertItem, day: date) -> str:
    first = date.fromisoformat(c.start.replace(".", "-"))
    if first <= day:
        return "지금 공연 중"
    return f"{first.month}월 {first.day}일 {WEEKDAY[first.weekday()]}요일에"


def concerts(session: Session, sid: str, day: date, days: int = 31) -> ConcertsResponse:
    """좋아하는 가수 공연 일정. 안 골랐으면 시연 기본 가수 한 분으로 먼저 보여 줌 (12/14 사용자: '이때 있어요'가 보여야)."""
    prefs = get_prefs(session, sid)
    picked = bool(prefs.artists)
    names = prefs.artists[:5] if picked else demo_artists(day, days)[:3]
    by_artist, source, failed = find_concerts(names, day, days)
    if not picked:  # 기본 가수는 한 분만
        by_artist = dict(list(by_artist.items())[:1])
    found: dict[str, ConcertItem] = {}
    for got in by_artist.values():
        for c in got:
            found.setdefault(c.id, ConcertItem(**c.__dict__))
    out = sorted(found.values(), key=lambda c: c.start)
    lines = []
    for c in out:
        lines += [f"[공연] {c.title}", f"· {c.venue} ({c.area}) {c.start}~{c.end}"]
        if c.times:
            lines.append(f"· {c.times}")
        lines += [f"· 예매처: {s.name} {s.url}".rstrip() for s in c.sellers]  # 예매 대신 해 주기는 추후 연동
    who = ", ".join(list(by_artist)[:2] or names[:2])
    if out:
        say = f"{who} 공연이 {_show_when(out[0], day)} 있어요."
        say += " 내 폰으로 보내 드릴까요?" if picked else " 좋아하는 가수를 고르시면 그분 공연을 찾아 드려요."
    elif failed:
        say = "지금은 공연 일정을 확인하기 어려워요. 잠시 후 다시 시도해 주세요."
    else:
        say = "좋아하는 가수를 알려 주시면 공연 일정을 찾아 드릴게요."
    credit = {
        "kopis": KOPIS_CREDIT,
        "snapshot": f"{KOPIS_CREDIT} · {snapshot_concerts().fetched} 받아 둔 일정",
    }
    return ConcertsResponse(
        artists=list(by_artist) if not picked else prefs.artists,
        picked=picked,
        concerts=out,
        sample=source == "sample",
        source=source,
        share_text="\n".join(lines),
        say=say,
        credit=credit.get(source, ""),
    )


# ---------------------------------------------------------------- 응원: 팬 캘린더


# 경기 방송 = 제목 맨 앞 '[팀:팀]'·'[선수vs선수]'. U+ 편성표의 스포츠 2,377편 중 경기는 이 꼴뿐 (12/10 확인).
MATCH = re.compile(r"^\s*\[\s*([^\[\]:：]{1,12}?)\s*(?:[:：]|vs|VS)\s*([^\[\]:：]{1,12}?)\s*\]")
# 대진이 붙어 있어도 경기 그 자체가 아닌 방송
NOT_MATCH = (
    "하이라이트",
    "다이제스트",
    "리뷰",
    "프리뷰",
    "돌아보기",
    "다시 보는",
    "다시보는",
    "명경기",
    "타임머신",
)
NOT_MATCH += ("리마스터", "클래식", "classic", "rewind", "매거진", "스페셜")
LEAD_TAG = re.compile(r"^\s*(?:\[[^\]]*\]|\(생\)|\(재\))\s*")
YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")


def match_of(title: str, day: date) -> tuple[list[str], str, bool] | None:
    """경기 방송이면 (대진 두 쪽, 대회 이름, 생중계) · 아니면 None. 지난 시즌 경기 재방송도 None."""
    m = MATCH.match(title or "")
    if not m or any(w in title.lower() for w in NOT_MATCH):
        return None
    years = [int(y) for y in YEAR.findall(title)]
    if years and max(years) < day.year - (1 if day.month <= 2 else 0):
        return None
    league = title
    while (cut := LEAD_TAG.sub("", league, count=1)) != league:
        league = cut
    return [m.group(1).strip(), m.group(2).strip()], league.strip(), "(생)" in title


def fan_calendar(
    session: Session, sid: str, day: date, days: int = 7, at: datetime | None = None
) -> FanCalendarResponse:
    """앞으로 7일 경기 방송 (시작 순). 응원 팀이 있으면 그 팀이 대진에 있는 경기만.

    12/10: 스포츠 방송 전부가 아니라 경기 방송만 · 끝난 것은 뺌(at) · 같은 경기 재방은 가장 이른 한 번만."""
    prefs = get_prefs(session, sid)
    sports = BY_KEY["sports"]
    games, seen = [], set()
    for p in _programs(session, _day0(day), _day0(day) + timedelta(days=days)):
        if (at is not None and p.end <= at) or not in_theme(sports, p):
            continue
        found = match_of(p.title, day)
        if not found:
            continue
        sides, league, live = found
        team = next((t for t in prefs.teams if t in sides), "")
        if (prefs.teams and not team) or (key := (*sides, norm(league))) in seen:
            continue
        seen.add(key)
        games.append(
            GameItem(
                program_id=p.id,
                title=p.title,
                start=p.start,
                end=p.end,
                channel_id=p.channel_id,
                team=team,
                sides=sides,
                league=league,
                live=live,
                alert=f"{_when(p.start)} ‘{' 대 '.join(sides)}’ 시작 10분 전에 알려 드려요.",
            )
        )
    if not games:
        say = (
            f"앞으로 {days}일 안에 {', '.join(prefs.teams[:2])} 경기 방송이 편성표에 없어요."
            if prefs.teams
            else f"앞으로 {days}일 안에 경기 방송이 편성표에 없어요."
        )
    else:
        g = games[0]
        name = " 대 ".join(g.sides)
        say = (
            f"지금 ‘{name}’ 경기 방송을 하고 있어요."
            if at is not None and g.start <= at
            else f"다음 경기 방송은 {_when(g.start)} ‘{name}’예요."
        )
    return FanCalendarResponse(teams=prefs.teams, games=games, say=say)


# ---------------------------------------------------------------- 운동: 아침·저녁 운동 방송 · 따라 본 기록


def exercise(session: Session, sid: str, day: date, at: datetime | None = None) -> ExerciseResponse:
    """오늘 남은 운동 방송 + 최근 7일 따라 본 기록. 12/10: 끝난 방송은 뺌(at), 자동으로 틀지 않으니 '틀어 드릴게요' 안 함."""
    _senior(session, sid)
    ex = BY_KEY["exercise"]

    def when(t: datetime) -> str:
        return "morning" if 5 <= t.hour < 11 else ("evening" if 17 <= t.hour < 22 else "other")

    def clock(t: datetime) -> str:  # '아침 6시 00분' · '저녁 5시 30분' · '오후 2시 00분'
        head = {"morning": "아침", "evening": "저녁"}.get(when(t), "오전" if t.hour < 12 else "오후")
        return f"{head} {t.hour % 12 or 12}시 {t.minute:02d}분"

    def slots_of(d: date) -> list[ExerciseSlot]:
        return [
            ExerciseSlot(
                program_id=p.id,
                title=p.title,
                start=p.start,
                end=p.end,
                channel_id=p.channel_id,
                when=when(p.start),
            )
            for p in _programs(session, _day0(d), _day0(d) + timedelta(days=1))
            if in_theme(ex, p) and (at is None or p.end > at)
        ]

    slots = slots_of(day)
    logs = [
        lg
        for lg in _logs(session, sid, day, 7)
        if in_theme(ex, lg) and not lg.cancelled and lg.watched_min >= 5
    ]
    by_day: dict[date, float] = defaultdict(float)
    for lg in logs:
        by_day[lg.started_at.date()] += lg.watched_min
    rec = ExerciseRecord(
        days=len(by_day),
        minutes=int(sum(by_day.values())),
        titles=list(dict.fromkeys(episode.base_title(lg.title) for lg in logs))[:5],
        week=[
            ExerciseDay(day=d, minutes=int(by_day.get(d, 0)))
            for d in (day - timedelta(days=k) for k in range(7, 0, -1))
        ],
    )
    picks = [s for s in slots if s.when != "other"] or slots
    if picks:
        s = picks[0]
        say = (
            f"지금 ‘{s.title}’ 하고 있어요. 같이 따라 해 보세요."
            if at is not None and s.start <= at
            else f"{clock(s.start)}에 ‘{s.title}’ 해요."
        )
    elif at is not None and (tomorrow := slots_of(day + timedelta(days=1))):
        s = next((x for x in tomorrow if x.when == "morning"), tomorrow[0])
        say = f"오늘 운동 방송은 끝났어요. 내일 {clock(s.start)}에 ‘{s.title}’ 해요."
    else:
        say = "오늘 운동 방송은 끝났어요." if at is not None else "오늘은 운동 방송이 없어요."
    if rec.days:
        say += f" 이번 주 {rec.days}일, {rec.minutes}분 따라 하셨어요."
    return ExerciseResponse(slots=slots, record=rec, say=say)


# ---------------------------------------------------------------- 동물 (12/10): 편성표 사실만

# 제목(띄어쓰기 뺀 글자)에 이 말이 있으면 그 동물. 위에서부터 먼저 맞는 것. 없으면 '여러 동물'
ANIMAL_WORDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("강아지", "animal_dog", ("강아지", "반려견", "개는훌륭", "나쁜개는", "애견", "멍멍", "꿀펫")),
    ("고양이", "animal_cat", ("고양이", "반려묘", "냥이")),
    ("새", "animal_bird", ("철새", "조류", "새들의", "독수리", "펭귄")),
    ("물속 친구", "animal_sea", ("고래", "물고기", "바닷속", "바다동물", "상어", "돌고래")),
    ("야생 동물", "animal_wild", ("야생", "왕국", "사파리", "맹수", "이색동물", "최강자")),
)
ANIMAL_REST = ("여러 동물", "animal_farm")


def _today(session: Session, theme_key: str, day: date, at: datetime | None) -> list[Program]:
    """그 주제의 오늘 방송 중 아직 안 끝난 것 (시작 순)."""
    th = BY_KEY[theme_key]
    return [
        p
        for p in _programs(session, _day0(day), _day0(day) + timedelta(days=1))
        if in_theme(th, p) and (at is None or p.end > at)
    ]


def _airing(session: Session, p: Program, names: dict) -> ThemeAiring:
    if p.channel_id not in names:
        names[p.channel_id] = session.get(Channel, p.channel_id)
    ch = names[p.channel_id]
    return ThemeAiring(
        program_id=p.id,
        title=episode.base_title(p.title),
        channel=ch.name if ch else p.channel_id,
        number=ch.number if ch else None,
        start=p.start,
        end=p.end,
    )


def _first_say(a: ThemeAiring, at: datetime | None) -> str:
    on = at is not None and a.start <= at
    return f"지금 {a.channel}에서 ‘{a.title}’ 하고 있어요." if on else (
        f"{_clock(a.start.strftime('%H:%M'))}에 {a.channel}에서 ‘{a.title}’ 해요."
    )  # fmt: skip


def animals(session: Session, sid: str, day: date, at: datetime | None = None) -> AnimalsResponse:
    """동물 ZONE: 오늘 남은 동물 방송을 제목에 적힌 동물로 묶음. 방송 속에 어떤 동물이 나오는지는 짐작하지 않음."""
    _senior(session, sid)
    names: dict = {}
    found: dict[str, list[ThemeAiring]] = {}
    image = {name: img for name, img, _ in ANIMAL_WORDS} | {ANIMAL_REST[0]: ANIMAL_REST[1]}
    for p in _today(session, "animal", day, at):
        t = norm(p.title)
        name = next((n for n, _, words in ANIMAL_WORDS if any(w in t for w in words)), ANIMAL_REST[0])
        found.setdefault(name, []).append(_airing(session, p, names))
    # 이름이 적힌 동물 먼저(편수 많은 순), '여러 동물'은 맨 뒤
    order = sorted(found, key=lambda n: (n == ANIMAL_REST[0], -len(found[n]), found[n][0].start))
    groups = [
        AnimalGroup(animal=n, image=f"sample:{image[n]}", count=len(found[n]), airings=found[n][:3])
        for n in order
    ]
    if not groups:
        return AnimalsResponse(date=day, groups=[], say="오늘 남은 동물 방송이 없어요.")
    g = groups[0]
    say = f"오늘 {g.animal} 방송이 {g.count}편 있어요. " + _first_say(g.airings[0], at)
    return AnimalsResponse(date=day, groups=groups, say=say)


def reset_caches() -> None:
    _recipes.clear()
    _guides.clear()
