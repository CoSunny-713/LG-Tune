"""ZONE API 모양. 칸 모양은 팀 하루표 칸(ScheduleItem)을 그대로 이어받아 화면이 같은 부품을 쓰게 함.

팀 contracts/rest.py 는 고치지 않으려고 여기 둔다 (openapi 에는 그대로 실림 → pnpm gen 으로 화면 타입 생성).
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from ..contracts.rest import ScheduleItem
from .demo_video import DemoVideo


class ZoneItem(ScheduleItem):
    themes: list[str] = Field(
        default_factory=list,
        description="이 방송이 드는 테마 키 (food·travel·memory·culture·news·drama·variety·sports·exercise)",
    )
    changed: bool = Field(
        default=False,
        description="오늘 취향 더하기·넓히기로 새로 들어온 칸 (오프닝 편성표에서 색 + '바뀜' 글자로 구분)",
    )

    source: Literal["live", "lgch", "youtube", "ad"] = Field(
        default="live", description="live 실시간 방송 · lgch LG채널 · youtube 유튜브 영상 · ad 광고"
    )
    label: str = Field(
        default="", description="화면에 붙일 표시: 유튜브 · LG채널 · 광고 · 샘플 (실시간은 빈 글자)"
    )
    embed_url: str | None = Field(default=None, description="재생 경로 (유튜브 퍼가기 주소). 모르면 null")
    watch_url: str | None = Field(default=None, description="원본 보기 주소 (출처)")
    sample: bool = Field(default=False, description="true = 가상 샘플 (실제 콘텐츠 아님)")
    why: str = Field(default="", description="이 칸이 들어온 이유 한 줄")


class ZoneCard(BaseModel):
    ref: str = Field(description="theme:food (기본 테마) | zone:3 (조합 ZONE)")
    name: str
    sub: str = Field(description="타일 아래 줄")
    kind: Literal["theme", "mix"]
    parts: list[str] = Field(description="테마 키. 기본 테마는 1개, 조합 ZONE 은 2~3개")
    count: int = Field(description="오늘(또는 at 뒤) 편성 칸 수")
    now: ZoneItem | None = Field(default=None, description="at 에 방송 중인 칸")
    next: ZoneItem | None = Field(default=None, description="at 뒤 첫 칸")
    intro: str = Field(default="", description="소개 한 줄 (copy.json)")
    shown: Literal["featured", "liked", "pinned", "hidden"] = Field(
        default="featured",
        description="앞에 나온 까닭: featured 기본 4개 · liked 요즘 즐겨 봄 · pinned 직접 고름(또는 조합 ZONE) · hidden 숨김(더 보기 목록)",
    )
    main: str = Field(default="", description="주 주제 (테마 ZONE 은 그 테마, 조합 ZONE 은 비중 1위)")
    features: list[str] = Field(default_factory=list, description="이 ZONE 기능 (copy.json features)")


class ZoneMixSuggestion(BaseModel):
    key: str = Field(description="조합 열쇠, 예: food+memory+travel")
    name: str = Field(description="감성 이름, 예: 주말에 옛 동네로 떠나는 날 (copy.json)")
    intro: str = Field(description="ZONE 만들기 화면 소개 한 줄 (copy.json)")
    main: str = Field(default="", description="주 주제 = 조합 안 최근 14일 무게 1위 (12/9 비중 규칙)")
    copy_key: str = Field(
        default="", description="이름표 열쇠 '주>부+부', 예: travel>food+memory (copy.json ordered)"
    )
    shares: dict[str, int] = Field(default_factory=dict, description="재료마다 비중 % (합 100)")
    features: list[str] = Field(
        default_factory=list,
        description="이 ZONE 에서 쓸 기능 (주 주제 2개 + 부 주제마다 1개, copy.json features)",
    )
    parts: list[str]
    part_names: list[str]
    anchor: str | None = Field(default=None, description="이름을 따온 방송")
    anchor_from: Literal["watched", "today", "none"]
    why: str = Field(description="어르신께 보일 한 줄")
    count: int
    bridge: int = Field(description="두 테마 이상에 걸친 방송 수")
    preview: list[ZoneItem]


class ZoneListResponse(BaseModel):
    senior_id: str
    date: str
    zones: list[ZoneCard] = Field(description="앞에 띄울 ZONE (조합 ZONE → 요즘 많이 본 순)")
    more: list[ZoneCard] = Field(
        default_factory=list,
        description="숨겨 둔 ZONE ('ZONE 더 보기' 메뉴). 말로 부르거나 POST …/{ref}/show 로 앞에 꺼냄",
    )
    mix_suggestion: ZoneMixSuggestion | None = None


class ZoneChange(BaseModel):
    direction: Literal["deeper", "wider"]
    facet: str
    say: str
    why: str = Field(description="바뀐 이유 한 줄 (08 화면)")
    added: list[str] = Field(description="새로 들어온 방송 제목")
    removed: list[str] = Field(description="빠진 방송 제목")


class ZoneScheduleResponse(BaseModel):
    senior_id: str
    date: str
    ref: str
    name: str
    items: list[ZoneItem]
    empty_reason: str | None = Field(default=None, description="칸이 없을 때 어르신께 보일 이유")
    change: ZoneChange | None = Field(default=None, description="취향 더하기·넓히기 직후에만")


class ZoneOtherResponse(BaseModel):
    """'이거 말고 딴 거': 편성은 그대로 두고 지금 칸만 바꿀 방송. 아무것도 저장하지 않음 (싫어함으로 배우지 않음)."""

    status: Literal["switch", "lg", "next", "none"] = Field(
        description="switch 같은 시각 그 ZONE 의 다른 실시간 방송 · lg 실시간 후보가 없어 LG채널·VOD · "
        "next 보던 방송이 곧 끝나 다음 ZONE 칸을 기다림 · none 바꿀 방송 없음(보던 방송 유지)"
    )
    item: ZoneItem | None = Field(
        default=None, description="바꿀 방송 (next 면 곧 시작할 다음 칸, none 이면 없음)"
    )
    say: str = Field(description="어르신께 보이고 읽어 줄 한 줄")
    left_min: int | None = Field(
        default=None, description="보던 방송이 끝나기까지 남은 분 (program_id 를 알 때)"
    )
    video: DemoVideo | None = Field(default=None, description="시연용 대체 영상 (실제 방송 아님)")


class ZoneTasteOption(BaseModel):
    direction: Literal["deeper", "wider"]
    facet: str
    say: str = Field(description="예: 우리나라 여행")
    examples: list[str] = Field(description="오늘 그 주제 방송 제목 몇 개")


class ZoneTasteResponse(BaseModel):
    ref: str
    options: list[ZoneTasteOption] = Field(description="비면 오늘은 고를 게 없음 (카드 안 띄움)")


class ZoneTasteAsk(BaseModel):
    ask: bool = Field(description="true 면 지금 취향 더하기·넓히기 카드를 띄움")
    reason: str = Field(description="띄우거나 안 띄우는 이유 (관리자 확인용, 어르신 화면엔 안 띄움)")
    options: list[ZoneTasteOption] = Field(default_factory=list, description="ask=true 일 때 고를 것")
    countdown_sec: int = Field(description="건너뛰기 버튼이 차오르는 시간. 다 차면 direction=skip 으로 보냄")


class ZoneSettings(BaseModel):
    ask_taste: bool = Field(default=True, description="false = 설정의 '묻지 않기' (카드가 저절로 안 뜸)")


class ZoneTasteRequest(BaseModel):
    direction: Literal["deeper", "wider", "keep", "skip"] = Field(
        description="keep = '그대로 보기', skip = 무응답·건너뛰기 (편성은 그대로, 그날 묻기 횟수에만 셈)"
    )
    date: str | None = Field(default=None, description="YYYY-MM-DD (없으면 시연일)")
    at: datetime | None = None


class ZoneMixRequest(BaseModel):
    key: str = Field(description="food+memory+travel 또는 주 주제를 붙인 travel>food+memory")
    name: str | None = Field(default=None, description="비우면 오늘 제안 이름")
    date: str | None = None


class ZoneRejectRequest(BaseModel):
    key: str
    date: str | None = None


# ── 12/9 ZONE 기능 (/api/zones/{senior_id}/features/…) ──
class FeatureSource(BaseModel):
    url: str = ""
    title: str = ""


class FeaturePlace(BaseModel):
    name: str
    region: str = ""
    kind: str = Field(default="", description="마을·시장·식당·명소·유적·전시")
    note: str = ""
    lat: float | None = None
    lng: float | None = None
    sources: list[FeatureSource] = Field(
        default_factory=list, description="이 이름이 나온 출처 (없으면 저장 안 함)"
    )
    image: str = Field(
        default="",
        description="사진: 'sample:<이름>' = 확인 화면에 든 예시 사진(실제 그곳·그 음식 사진 아님), 아니면 주소",
    )
    lead: str = Field(
        default="", description="그 곳을 한 문장으로 (My Point 굵은 줄). 비면 화면이 지역·종류·이름으로 만듦"
    )
    sights: list[str] = Field(
        default_factory=list,
        description="그 곳의 널리 알려진 볼거리 (방송에 나온 일정 아님). 나들이 계획의 '둘러볼 곳'",
    )
    image_credit: str = Field(default="", description="사진 출처 표시 (실제 사진일 때 화면에 같이 띄움)")


class FeatureDish(BaseModel):
    name: str
    recipe_url: str = Field(default="", description="방송사가 공개한 레시피 주소 (출처에 있을 때만)")
    sources: list[FeatureSource] = Field(default_factory=list)
    image: str = Field(
        default="",
        description="사진: 'sample:<이름>' = 확인 화면에 든 예시 사진(실제 그곳·그 음식 사진 아님), 아니면 주소",
    )


class ProgramAbout(BaseModel):
    """'저게 뭐야?' 의 첫 대답 = 편성표에 적힌 사실만 (AI 가 지어내지 않음)."""

    channel: str = Field(description="방송사(채널 이름)")
    number: int | None = Field(default=None, description="리모컨 채널 번호")
    genre: str = ""
    start: str = Field(description="HH:MM")
    end: str = Field(description="HH:MM")
    cast: list[str] = Field(default_factory=list, description="출연자 (편성표에 있을 때만, 최대 3명)")
    live: bool = False
    rerun: bool = Field(default=False, description="제목에 (재) 가 붙은 재방송")


class FeatureEpisode(BaseModel):
    program_id: str
    title: str
    air_date: str
    status: Literal["found", "none", "error", "not_topic"] = Field(
        description="found 찾음 · none 방송 정보에 없음 · error 찾다 실패 · not_topic 요리·여행·배움 방송 아님"
    )
    places: list[FeaturePlace] = Field(default_factory=list)
    dishes: list[FeatureDish] = Field(default_factory=list)
    sample: bool = Field(default=False, description="시연 샘플 (방송 내용 아님) — 화면 밖에 '샘플' 표시")
    say: str = Field(description="TV 가 읽어 줄 한 줄")
    about: ProgramAbout | None = Field(
        default=None, description="무슨 방송인지 (편성표에 있는 방송만). 회차 정보가 없어도 이걸로 답함"
    )


class FeatureAnswer(BaseModel):
    """화면 속 질문 하나의 답 (12/10 사용자: 음식뿐 아니라 많은 질문이 들어올 텐데 다 대처).
    답의 근거 = 편성표 사실(채널·시각·장르·출연자) → 회차 정보(곳·음식) → 그 회차 웹 검색(근거 문장에 나온 이름만).
    못 찾으면 지어내지 않고 '방송 정보에서 찾지 못했어요'."""

    program_id: str
    title: str
    air_date: str
    question: str
    kind: Literal["when", "channel", "who", "song", "food", "place", "animal", "story", "other"] = Field(
        description="질문 종류: 언제·채널·사람·노래·음식·장소·동물·줄거리·그 밖"
    )
    status: Literal["found", "schedule", "none", "error", "general"] = Field(
        description="found 회차 정보·웹 검색 근거로 답함 · schedule 편성표 사실로 답함 · none 못 찾음 · error 찾다 실패 · "
        "general 방송 정보엔 없어 AI 가 일반 상식으로 답함 (화면 속 대상은 단정 안 함)"
    )
    say: str = Field(description="TV 가 읽어 줄 대답")
    names: list[str] = Field(default_factory=list, description="답에 나온 이름 (출처 문장에 나온 것만)")
    sources: list[FeatureSource] = Field(default_factory=list)
    about: ProgramAbout | None = None
    episode: FeatureEpisode | None = Field(
        default=None, description="음식·장소 질문이면 회차 정보 (지도·레시피 버튼에 씀)"
    )
    sample: bool = False


class FeaturePrefs(BaseModel):
    teams: list[str] = Field(default_factory=list, description="응원 팀 (팬 캘린더)")
    artists: list[str] = Field(default_factory=list, description="좋아하는 가수·배우 (최애 모음·공연 일정)")
    servings: int = Field(default=2, ge=1, le=10, description="식구 수 (레시피 인원수 기본값)")


class SavedPlace(FeaturePlace):
    id: int
    program_title: str = ""
    air_date: str = ""
    sample: bool = False


class FeatureWho(BaseModel):
    senior_id: str = Field(description="기능 API 에 쓸 어르신 id")
    name: str
    asked: str = Field(description="화면이 물은 id")
    same: bool = Field(description="false 면 물은 id 가 DB 에 없어 첫 어르신으로 대신함")


class PlaceSaveRequest(BaseModel):
    name: str
    program_id: str | None = Field(
        default=None, description="그 방송에서 찾은 장소면 넣음 (좌표·출처를 그대로 씀)"
    )
    region: str = ""
    kind: str = ""


class PlacesResponse(BaseModel):
    places: list[SavedPlace]
    share_text: str = Field(description="내 폰으로 보내기 본문 (LG 버디 연동 자리)")
    map_credit: str = Field(default="", description="지도 자료 출처 표시 (OpenStreetMap 이면 필수)")


class OutingEat(BaseModel):
    name: str
    address: str = ""
    dist_m: int | None = Field(default=None, description="그 곳에서 직선거리(m)")
    source: str = Field(description="TourAPI(한국관광공사) · Google — 받은 자료 그대로, AI 가 만든 이름 아님")
    map_url: str = ""


class OutingStop(BaseModel):
    order: int
    name: str
    region: str = ""
    kind: str = ""
    program_title: str = Field(default="", description="이 곳이 나온 방송 (저장할 때 적힌 것)")
    image: str = ""
    from_prev_km: float | None = Field(
        default=None,
        description="앞 곳에서 직선거리(km). 좌표로 계산한 값이고 길 거리·걸리는 시간이 아님. 좌표 없으면 null",
    )
    map_url: str = Field(description="폰에서 여는 지도 주소 (카카오맵 길찾기, 좌표 없으면 이름 검색)")
    sample: bool = False
    eats: list[OutingEat] = Field(
        default_factory=list,
        description="근처 실제 음식점 (국내 = TourAPI 실시간 또는 받아 둔 자료 eats_snapshot.json, 해외 = Google 키 있을 때만)",
    )
    eats_note: str = Field(
        default="", description="가게 대신 보일 한 줄 (해외 곳: 프리미엄 Google 연동 준비 중)"
    )


class OutingResponse(BaseModel):
    """나들이 계획 (12/10 사용자: 자식에게 부탁하던 일을 대신). 담아 둔 곳을 지역으로 묶고 가까운 순서로 잇기만 함.

    여는 시간·걸리는 시간·입장료는 자료가 없어 만들지 않는다 (tips 에 '가기 전에 확인' 안내)."""

    region: str = Field(description="이번 나들이 지역 (없으면 빈 글자)")
    stops: list[OutingStop] = Field(description="도는 순서. 하루 3곳까지")
    days: list[list[OutingStop]] = Field(
        default_factory=list,
        description="날마다 도는 순서 (첫째 날 = stops, 미룬 곳이 있으면 둘째 날까지. 피그마 13 DAY 1·DAY 2)",
    )
    later: list[str] = Field(default_factory=list, description="같은 지역인데 다음으로 미룬 곳")
    regions: list[str] = Field(
        default_factory=list, description="담아 둔 곳의 지역들 (?region= 으로 다시 짜기)"
    )
    tips: list[str] = Field(default_factory=list)
    share_text: str = Field(description="내 폰으로 보내기 본문 (지도 주소 포함)")
    say: str
    sample: bool = False


class RecipeRequest(BaseModel):
    dish: str
    servings: int | None = Field(default=None, ge=1, le=10, description="없으면 식구 수 설정")
    program_id: str | None = None


class Ingredient(BaseModel):
    name: str
    amount: str


class RecipeResponse(BaseModel):
    dish: str
    servings: int
    ingredients: list[Ingredient]
    steps: list[str]
    shopping: list[str]
    label: str = Field(description="'일반 요리법' — 방송 레시피 그대로가 아님을 화면에 표시")
    recipe_url: str = Field(default="", description="방송사 공개 레시피가 있으면 그 주소")
    share_text: str = Field(description="장보기 목록 카카오톡으로 보내기 본문")
    appliance: list[str] = Field(
        default_factory=list,
        description="LG 스마트 가전으로 보낼 때의 불 세기·시간 제안 (ThinQ 연동 자리 — 실제 가전을 움직이지 않음). 비면 없음",
    )
    image: str = Field(
        default="",
        description="사진: 'sample:<이름>' = 확인 화면에 든 예시 사진(실제 그곳·그 음식 사진 아님), 아니면 주소",
    )


class FavoriteAiring(BaseModel):
    program_id: str
    title: str
    start: datetime
    channel_id: str


class FavoriteItem(BaseModel):
    title: str
    series_key: str
    reason: str = Field(description="'요즘 자주 보신 방송' · '좋아하는 ○○ 나옴'")
    airings: list[FavoriteAiring] = Field(default_factory=list, description="앞으로 7일 방송")


class FavoritesResponse(BaseModel):
    items: list[FavoriteItem]
    people: list[str] = Field(
        default_factory=list,
        description="좋아하는 분 고르기 보기 — 공연 일정을 보여 줄 수 있는 분 (KOPIS 확인 출연자 → 받아 둔 일정 가수, 3명)",
    )
    say: str


class ConcertSeller(BaseModel):
    name: str
    url: str = ""


class ConcertItem(BaseModel):
    id: str
    title: str
    venue: str
    area: str
    start: str
    end: str
    cast: str = ""
    times: str = ""
    price: str = ""
    sellers: list[ConcertSeller] = Field(default_factory=list, description="예매처 (KOPIS 상세 relates)")
    poster: str = Field(default="", description="공연 포스터 주소 (KOPIS 상세 poster, 샘플이면 빈 글자)")


class ConcertsResponse(BaseModel):
    artists: list[str] = Field(description="일정을 찾은 가수. picked=false 면 시연 기본 가수 한 분")
    picked: bool = Field(
        default=True, description="어르신이 고른 가수인지 (false = 안 골라서 기본 가수로 보여 줌)"
    )
    concerts: list[ConcertItem]
    sample: bool = Field(default=False, description="true = 지어낸 시연 샘플 일정 (화면 밖·응답에 표시)")
    source: Literal["kopis", "snapshot", "sample"] = Field(
        default="kopis", description="kopis 실시간 / snapshot 실제 KOPIS 에서 받아 둔 일정 / sample 시연 샘플"
    )
    share_text: str = Field(description="공연 일정·예매처 카카오톡으로 보내기 본문")
    say: str
    credit: str = Field(default="", description="자료 출처 표시 (KOPIS)")


class HobbyRequest(BaseModel):
    topic: str = Field(
        min_length=1,
        max_length=200,
        description="취미·방송 이름 또는 영상 제목 (긴 제목은 AI 에 안 보내고 사전에서만 찾음)",
    )


class HobbyGuide(BaseModel):
    topic: str
    steps: list[str]
    prep: list[str]
    record_tip: str
    label: str = Field(default="AI 정리", description="화면 표시용")
    image: str = Field(
        default="",
        description="사진: 'sample:<이름>' = 확인 화면에 든 예시 사진(실제 그곳·그 음식 사진 아님), 아니면 주소",
    )


class GameItem(BaseModel):
    program_id: str
    title: str
    start: datetime
    end: datetime | None = None
    channel_id: str
    team: str = Field(default="", description="맞은 응원 팀 (없으면 빈 글자)")
    sides: list[str] = Field(default_factory=list, description="대진 두 쪽 — 제목 앞 '[팀:팀]' 그대로")
    league: str = Field(default="", description="대회 이름 (제목에서 대진·(생) 표시를 뗀 것)")
    live: bool = Field(default=False, description="제목에 (생) = 생중계")
    alert: str = Field(description="시작 알림 문구")


class FanCalendarResponse(BaseModel):
    teams: list[str]
    games: list[GameItem]
    say: str


class ThemeAiring(BaseModel):
    """편성표의 방송 한 편 (동물 ZONE 기능 카드). 전부 편성표 칸 그대로."""

    program_id: str
    title: str = Field(description="재방송 표시를 뗀 제목")
    channel: str = Field(description="채널 이름")
    number: int | None = Field(default=None, description="채널 번호")
    start: datetime
    end: datetime


class AnimalGroup(BaseModel):
    animal: str = Field(
        description="제목에 적힌 동물로 묶은 이름 (강아지·고양이·야생 동물·새·물속 친구·여러 동물)"
    )
    image: str = Field(default="", description="사진: 'sample:<이름>' = 확인 화면에 든 예시 사진")
    count: int = Field(description="오늘 남은 방송 편수")
    airings: list[ThemeAiring] = Field(default_factory=list, description="시작 순, 최대 3편")


class AnimalsResponse(BaseModel):
    date: date
    groups: list[AnimalGroup]
    say: str


class ExerciseSlot(BaseModel):
    program_id: str
    title: str
    start: datetime
    end: datetime
    channel_id: str
    when: Literal["morning", "evening", "other"]


class ExerciseDay(BaseModel):
    day: date
    minutes: int = Field(description="그날 따라 본 운동 방송 분 (5분 미만 시청은 뺌, 안 본 날 0)")


class ExerciseRecord(BaseModel):
    days: int = Field(description="최근 7일 중 운동 방송을 따라 본 날")
    minutes: int
    titles: list[str]
    week: list[ExerciseDay] = Field(default_factory=list, description="최근 7일 날짜순 (도장 줄)")


class ExerciseResponse(BaseModel):
    slots: list[ExerciseSlot]
    record: ExerciseRecord
    say: str
