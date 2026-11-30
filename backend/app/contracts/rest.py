"""REST 계약 v1 (요청·응답 모양)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class SetupRequest(BaseModel):
    """자녀 폰 첫 설정."""

    call_name: str = Field(description="AI 친구가 부를 호칭 (예: '어머니', '영숙 님')")
    wake_time: str = Field("06:30", pattern=r"^\d{2}:\d{2}$")
    sleep_time: str = Field("22:00", pattern=r"^\d{2}:\d{2}$")
    favorite_genres: list[str] = Field(default_factory=list, description="예: ['트로트', '사극']")
    favorite_people: list[str] = Field(default_factory=list, description="좋아하는 가수·배우")
    religion: Literal["none", "christian", "catholic", "buddhist"] = "none"


class SetupResponse(BaseModel):
    ok: bool = True


class BreakSegment(BaseModel):
    start_s: float
    end_s: float
    kind: Literal["ad", "credits"]


class EpgProgram(BaseModel):
    program_id: str
    channel: str
    title: str
    start: datetime
    end: datetime
    genre: str
    cast: list[str] = Field(default_factory=list)
    breaks: list[BreakSegment] = Field(
        default_factory=list, description="광고·엔딩 구간 (AI 친구가 말해도 되는 틈)"
    )
    video_url: str | None = None


class PlanItem(BaseModel):
    item_id: str
    start: datetime
    end: datetime
    channel: str
    program_id: str
    title: str
    reason: str = Field(description="고른 이유 (화면 표시용, 예: '트로트 좋아하셔서')")
    status: Literal["planned", "reminded", "accepted", "declined", "playing", "done", "skipped"] = "planned"


class PlanResponse(BaseModel):
    date: str
    items: list[PlanItem]


class ScheduleItem(BaseModel):
    """하루표의 한 칸 (마이모드)."""

    program_id: str
    channel_id: str = Field(description="예: 'KBS1'. LG 콘텐츠면 'LG채널' 또는 'LG VOD'")
    channel_number: int | None = Field(default=None, description="리모컨 채널 번호 (LG 콘텐츠는 없음)")
    title: str
    start: datetime = Field(description="한국 시간, 시간대 표기 없음")
    end: datetime
    score: float = Field(description="엔진 점수 (fill 이면 0)")
    reason: str = Field(description="화면에 보여 줄 고른 이유")
    kind: Literal["pick", "fill", "lg"] = Field(
        description="pick = 점수로 고름, fill = 짧은 빈 시간 채널 유지, lg = 긴 빈 시간에 LG채널·VOD"
    )


class ScheduleResponse(BaseModel):
    senior_id: str
    date: str = Field(description="YYYY-MM-DD")
    items: list[ScheduleItem] = Field(description="시작 시각 순, 서로 겹치지 않음")
    empty_reason: str | None = Field(
        default=None, description="ZONE 편성표가 비었을 때만: 어르신께 보여 줄 이유 (하루표에선 항상 null)"
    )


class NowNextResponse(BaseModel):
    """지금·다음 방송 (저장된 하루표에서 꺼내기만, 다시 안 짬)."""

    senior_id: str
    at: datetime = Field(description="가상 시각 (요청 그대로)")
    now: ScheduleItem | None = Field(description="at 에 방송 중인 칸. 칸 사이 빈 시간이면 null")
    next: ScheduleItem | None = Field(description="at 뒤에 시작하는 첫 칸. 없으면 null")
    upcoming: list[ScheduleItem] = Field(description="next 다음 칸들 (최대 2개)")


class FeedbackRequest(BaseModel):
    """하루표 칸에 대한 반응 (TV 화면에서 보냄)."""

    program_id: str = Field(description="칸의 program_id (방송 또는 LG 콘텐츠)")
    action: Literal["accept", "later", "no", "like", "dislike"] = Field(
        description="accept = 추천대로 봄, later = 다음에(오늘만 빼기), no = 됐다, like·dislike = 평가"
    )
    at: datetime = Field(description="가상 시각. 이 시각 전에 시작한 칸은 다시 짜도 안 바뀜")
    watched_min: float | None = Field(default=None, ge=0, description="본 시간(분). 모르면 비움")


HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class PreferRequest(BaseModel):
    """시간대 장르 규칙 ("아침엔 뉴스", D70): from_time~to_time 에 시작하는 그 장르 방송 1편을 매일 넣음.
    같은 장르를 다시 보내면 시간대만 바뀜."""

    genre: str = Field(min_length=1, max_length=20, description="장르 (예: '뉴스')")
    from_time: str = Field(pattern=HHMM, description="시작 HH:MM (포함)")
    to_time: str = Field(pattern=HHMM, description="끝 HH:MM (미포함). 시작보다 이르면 다음 날 그 시각")
    at: datetime = Field(description="가상 시각. 이 시각 전에 시작한 칸은 다시 짜도 안 바뀜")


CommandKind = Literal[
    "exclude",
    "pin",
    "skip_today",
    "rest_day",
    "undo",
    "change_channel",
    "prefer",
    "memo",
    "question",
    "chat",
    "play",
    "back",
    "answer",
    "sound",
]


class CommandRequest(BaseModel):
    """음성 명령 (D74). 음성 인식(C 담당 voice)이 만든 문장을 보냄. 리모컨 마이크 버튼 → 말 → 이 요청."""

    senior_id: str
    text: str = Field(min_length=1, max_length=200, description="음성 인식 결과 문장")
    at: datetime = Field(description="가상 시각 (시간대 표기 없음)")
    confidence: float = Field(
        default=1.0, ge=0, le=1, description="음성 인식 신뢰도. 낮으면 실행 전에 되묻기"
    )
    program_id: str | None = Field(
        default=None, description="'이거'가 가리키는 지금 방송. 없으면 하루표 지금 칸"
    )
    confirm: bool = Field(
        default=False, description="되물음·확인 질문에 '네' 하고 같은 문장을 다시 보낼 때 true"
    )
    answer_to: str | None = Field(
        default=None,
        description="전환 물음(GET switch-prompt)에 대한 대답이면 그 물음의 program_id. '응'·'나중에'·'안 볼래'를 이 칸에 대한 답으로 봄",
    )
    context: Literal["schedule_change", "ask"] | None = Field(
        default=None,
        description="어느 화면에서 들은 말인지 (D82). schedule_change = '편성 변경' 버튼 뒤 → 짧은 말도 편성 바꾸는 말로 봄 / "
        "ask = 도우미 '직접 질문하기' → 명령이 아니면 질문으로 봄. 없으면 보통 해석",
    )


class ChannelTarget(BaseModel):
    channel_id: str
    channel_number: int | None = None


class SwitchCommand(BaseModel):
    """채널 전환 명령 (D79). 엔진은 '무엇으로 바꿀지'까지만 정하고, 실제로 바꾸는 손은 TV(C).
    route 별 손: broadcast = 셋톱이면 IR 블래스터로 채널 번호 · 안테나면 TV 가 직접 / lg_channel·vod = TV 앱.
    실제 셋톱 자동 전환은 아직 미확인 → 시연은 시뮬레이션."""

    action: Literal["tune", "back"] = Field(
        description="tune = 아래 대상으로 바꿈, back = 마이모드가 바꿔 놓은 채널을 직전 채널로 되돌림 (안 바꿨으면 그대로)"
    )
    route: Literal["broadcast", "lg_channel", "vod"] | None = Field(
        default=None, description="back 이면 null"
    )
    channel_id: str | None = None
    channel_number: int | None = Field(default=None, description="broadcast 일 때 리모컨 번호")
    program_id: str | None = None
    title: str | None = None
    when: datetime | None = Field(
        default=None, description="바꿀 시각. 요청 시각보다 늦으면 그때 바꿈 (예고)"
    )


class SwitchPrompt(BaseModel):
    """TV 가 1분마다 부르는 전환 안내 (D79, 11/30 기획 최종 방향). 물어보지 않고 편성표대로 바꾼다.
    on = TV 켬 → 지금 칸 바로 재생 / slot = 칸이 바뀜 → switch.when 10초 전부터 상단 글자 띠(show_sec),
    띠가 떠 있는 동안 "싫어" 면 취소 (POST /api/commands answer_to=program_id). 대답 없으면 when 에 TV 가 바꿈.
    음성 예고는 옵션(voice, 기본 꺼짐). none = 할 일 없음 (paused_until 이 있으면 직접 고른 방송 보는 중이라 멈춤)."""

    senior_id: str
    at: datetime
    kind: Literal["on", "slot", "none"]
    text: str = Field(default="", description="글자 띠 문구 (voice=true 면 읽어 줌)")
    voice: bool = Field(default=False, description="음성으로도 읽을지 (요청 그대로, 기본 꺼짐)")
    show_sec: int = Field(default=10, description="글자 띠를 띄울 초 (when 직전)")
    program_id: str | None = None
    switch: SwitchCommand | None = None
    paused_until: datetime | None = Field(
        default=None, description="직접 채널을 바꿔 자동 편성이 멈춘 끝 시각 (그 다음 칸 시작부터 다시)"
    )


class ManualChange(BaseModel):
    """리모컨·가족이 직접 채널을 바꿨을 때 TV 가 알림 (D79). 그 방송이 끝나고 다음 칸까지 자동 편성 멈춤.
    '싫어함'으로 학습하지 않음 (시청 기록·평가 안 남김)."""

    at: datetime
    channel_id: str | None = None
    channel_number: int | None = None


AssistantLevel = Literal["low", "mid", "high"]


class RelatedItem(BaseModel):
    """답과 같이 권하는 오늘 방송 (같은 출연자 > 같은 장르). say 를 그대로 POST /api/commands 에 보내면 틀어 줌."""

    program_id: str
    title: str
    start: datetime
    channel_id: str
    channel_number: int | None = None
    why: str = Field(description="예: '송미란 님이 나와요' · '같은 트로트 방송이에요'")
    say: str = Field(description="이 방송을 틀 때 보낼 말 (예: '가요무대 틀어 줘')")


class AssistantAnswer(BaseModel):
    """AI 시청 도우미의 답 (D82, 피그마 18). 편성표·기억에서 바로 나오면 LLM 을 안 씀.
    known=false 면 '확인할 수 없어요' — 지어내지 않음."""

    question: str
    text: str
    known: bool
    via: Literal["data", "memory", "llm", "none"] = Field(
        description="data = 편성표에서 바로 / memory = 어르신이 말해 준 기억 / llm = 편성표 정보를 AI 가 정리 / none = 모름"
    )
    sources: list[str] = Field(default_factory=list, description="화면 '출처' 줄. 예 ['편성표 출연자 정보']")
    program_id: str | None = Field(default=None, description="무슨 방송에 대한 답인지")
    related: list[RelatedItem] = Field(default_factory=list, description="더 알아보기 (최대 2개)")


class SoundCommand(BaseModel):
    """소리 설정 명령 (D82, 피그마 21). 엔진은 '무엇을 얼마로'까지만 정하고 실제 조정은 TV(C).
    dialogue_clarity: 0 기본 · 1 또렷하게 · 2 아주 또렷하게 (value = 바꿀 값). volume: 지금 음량에서 delta 칸 (엔진은 음량 숫자를 모름)."""

    action: Literal["set", "restore"] = Field(description="restore = 직전 설정으로 되돌림")
    setting: Literal["dialogue_clarity", "volume"]
    value: int = Field(default=0, description="dialogue_clarity 의 새 값")
    previous: int = Field(default=0, description="dialogue_clarity 의 바꾸기 전 값")
    delta: int = Field(default=0, description="volume 일 때 올릴(+)·내릴(-) 칸 수")


class SoundState(BaseModel):
    senior_id: str
    dialogue_clarity: int = Field(ge=0, le=2)
    can_undo: bool = Field(description="'이전 설정으로 되돌리기' 버튼을 보여 줄지")


class SoundUndoResponse(BaseModel):
    reply: str
    sound: SoundCommand | None = Field(default=None, description="되돌릴 게 없으면 null")


class AssistantSettings(BaseModel):
    """AI 시청 도우미 설정 (D82, 피그마 16). 꺼도 자동 편성·ZONE·기본 음성 조작·편성표로 답하는 질문은 그대로."""

    senior_id: str
    enabled: bool
    level: AssistantLevel = Field(
        description="low = 물을 때만 / mid = + 방송이 바뀔 때 다음 편성을 소리로 안내 / high = + 관련 방송·질문을 먼저 제안"
    )
    announce_next: bool = Field(description="전환 안내를 소리로도 읽을지 (켜짐 + mid 이상)")
    suggest: bool = Field(description="질문·관련 방송을 먼저 띄울지 (켜짐 + high)")


class AssistantSettingsUpdate(BaseModel):
    enabled: bool | None = None
    level: AssistantLevel | None = None


class AssistantQuestions(BaseModel):
    """지금 방송에서 물어볼 만한 질문 (피그마 17). 전부 편성표로 답이 나오는 것만 (막다른 질문 없음)."""

    senior_id: str
    at: datetime
    enabled: bool
    level: AssistantLevel
    proactive: bool = Field(description="true 면 어르신이 안 눌러도 화면이 먼저 띄워도 됨 (high)")
    program_id: str | None = None
    title: str | None = None
    questions: list[str] = Field(description="그대로 POST /api/commands text 로 보내면 됨 (context='ask')")


class ChangeExample(BaseModel):
    say: str
    does: str = Field(description="이 말을 하면 생기는 일")
    kind: CommandKind


class ChangePrompt(BaseModel):
    """'편성 변경' 버튼을 누르면 띄울 안내 (D82). 버튼 뒤 들은 말은 context 를 붙여 POST /api/commands 로."""

    senior_id: str
    at: datetime
    prompt: str = Field(description="TV 가 보여 주거나 읽어 줄 한 문장")
    context: Literal["schedule_change"] = "schedule_change"
    examples: list[ChangeExample]


class CommandResponse(BaseModel):
    """reply 는 TV 가 읽어 줄 한 문장. needs_confirm 이면 아무것도 안 바뀜 (확인 후 confirm=true 로 다시)."""

    kind: CommandKind
    reply: str
    needs_confirm: bool = False
    schedule: ScheduleResponse | None = Field(default=None, description="하루표가 바뀌었으면 바뀐 하루표")
    channel: ChannelTarget | None = None
    switch: SwitchCommand | None = Field(default=None, description="채널을 바꿔야 하면 전환 명령 (D79)")
    memo_ids: list[int] = Field(default_factory=list, description="저장했거나 답에 쓴 기억")
    answer: AssistantAnswer | None = Field(default=None, description="질문이면 도우미 답 (D82)")
    sound: SoundCommand | None = Field(default=None, description="소리를 바꿔야 하면 소리 명령 (D82)")
    turn_id: int
    steps: list[str] = Field(
        default_factory=list,
        description="실행 그래프가 지나간 단계 (D79). 예 ['듣기', '이해:규칙', '갈래:전환', '필수규칙:통과', '실행:play', '답하기']",
    )


class MemoEvidence(BaseModel):
    turn: int
    at: str = Field(description="말한 가상 시각 YYYY-MM-DDTHH:MM")


class Memo(BaseModel):
    """어르신 기억 한 줄 (가족 화면용). kind=proposal 은 밤 정리가 만든 제안 (승인하면 관심사·고정 비움에 반영)."""

    id: int
    kind: Literal["taste", "routine", "person", "request", "qa", "proposal"]
    text: str
    slots: dict = Field(default_factory=dict)
    evidence: list[MemoEvidence] = Field(default_factory=list)
    status: Literal["active", "proposed", "applied", "deleted"]
    source: Literal["voice", "family", "consolidation"]
    pinned: bool = False
    created_at: datetime


class MemoListResponse(BaseModel):
    senior_id: str
    memos: list[Memo]


class ZoneTopicBody(BaseModel):
    """ZONE 주제: 4칸 중 하나라도 맞으면 후보 (합집합)."""

    name: str = Field(min_length=1, max_length=40, description="예: '요리 ZONE'")
    genres: list[str] = Field(default_factory=list)
    series: list[str] = Field(default_factory=list, description="series_key")
    cast: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list, description="제목에서만 찾음")


class ZoneCreate(ZoneTopicBody):
    origin: Literal["user", "suggested"] = Field("user", description="suggested = 제안을 받아들여 만듦")


class ZoneUpdate(BaseModel):
    """보낸 칸만 바꿈. 주제 칸을 바꾼 뒤에도 4칸 중 하나는 남아야 함."""

    name: str | None = Field(default=None, min_length=1, max_length=40)
    favorite: bool | None = None
    genres: list[str] | None = None
    series: list[str] | None = None
    cast: list[str] | None = None
    keywords: list[str] | None = None


class ZoneFill(BaseModel):
    """ZONE 이 at ~ 취침에 얼마나 채워지는지. 못 채우면 status·reason 으로 이유를 꼭 알려 줌 (D82)."""

    status: Literal["ok", "not_today", "blocked", "no_content"] = Field(
        description="ok=칸 있음 / not_today=오늘 남은 방송 없음(next_date 에 있으면 그날) / "
        "blocked='안 볼래'·채널 번호 없음으로 전부 빠짐 / no_content=편성표에 이 주제가 아예 없음"
    )
    item_count: int = Field(description="at ~ 취침 편성 칸 수")
    minutes: int = Field(description="편성 칸 시간 합 (분)")
    taste: float = Field(description="편성 칸 평균 취향 점수 (칸 없으면 0)")
    reason: str | None = Field(default=None, description="칸이 없을 때 어르신께 보여 줄 이유")
    next_date: str | None = Field(default=None, description="오늘은 없지만 이날 방송이 있음 (YYYY-MM-DD)")


class Zone(ZoneTopicBody):
    id: int
    origin: Literal["user", "suggested"]
    favorite: bool
    fill: ZoneFill | None = Field(default=None, description="만들 때 at 을 주면 채워짐 정보, 아니면 null")


class ZoneTopicIn(BaseModel):
    """이름 없는 주제 (미리 보기용). 4칸 중 하나는 있어야 함."""

    genres: list[str] = Field(default_factory=list)
    series: list[str] = Field(default_factory=list)
    cast: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)


class ZonePreview(BaseModel):
    fill: ZoneFill
    items: list[ScheduleItem] = Field(description="앞에서부터 몇 칸 (최대 3)")


class MyZone(BaseModel):
    """나의 ZONE 한 칸: 기본(카테고리) ZONE 또는 만든 ZONE."""

    ref: str = Field(description="'cat:music'(기본) | 'zone:3'(만든 것). 숨기기·순서·편성표 경로에 씀")
    kind: Literal["basic", "custom"]
    name: str
    genres: list[str]
    series: list[str]
    cast: list[str]
    keywords: list[str]
    hidden: bool
    favorite: bool = Field(description="만든 ZONE 만 (기본 ZONE 은 항상 false)")
    fill: ZoneFill


class MyZoneListResponse(BaseModel):
    senior_id: str
    at: datetime
    ordered: bool = Field(description="직접 정한 순서가 있음. false 면 전부 자동 순서")
    hidden_count: int
    zones: list[MyZone] = Field(
        description="직접 정한 순서 먼저 → 나머지는 자동(즐겨찾기 → 평균 취향 점수 높은 순 → 빈 ZONE 맨 뒤)"
    )


class ZoneSettingUpdate(BaseModel):
    hidden: bool


class ZoneSettingOut(BaseModel):
    ref: str
    hidden: bool


class ZoneOrder(BaseModel):
    refs: list[str] = Field(max_length=40, description="앞에 둘 순서대로. 빈 목록 = 자동 순서로 되돌림")


class ZoneChip(BaseModel):
    value: str
    count: int = Field(description="at ~ 취침에 볼 수 있는 방송·LG 콘텐츠 수 (1 이상)")
    taste: float = Field(description="그분 취향 점수 0~1 (순서 기준)")


class ZoneOptionsResponse(BaseModel):
    """만들기 화면 칩. 오늘 실제로 방송이 있는 것만, 그분 취향 순 (정해 둔 기본 장르 없음)."""

    senior_id: str
    at: datetime
    genres: list[ZoneChip]
    cast: list[ZoneChip]


class ZoneCandidate(BaseModel):
    """추가할 만한 ZONE. 그대로 POST /zones 에 보내면 만들어짐."""

    name: str
    genres: list[str]
    cast: list[str]
    basis: Literal["watched", "taste"] = Field(
        description="watched=최근 반복해서 직접 골라 봄 / taste=취향 점수가 높은데 아직 ZONE 이 없음"
    )
    fill: ZoneFill


class ZoneExploreResponse(BaseModel):
    senior_id: str
    at: datetime
    hidden: list[MyZone] = Field(description="숨겨 둔 ZONE (다시 보이기 할 수 있음)")
    candidates: list[ZoneCandidate] = Field(description="오늘 채워지는 것만")


class ZoneListResponse(BaseModel):
    senior_id: str
    zones: list[Zone] = Field(description="즐겨찾기 먼저, 그다음 만든 순")
    suggestion: ZoneTopicBody | None = Field(description="오늘의 ZONE 제안 (하루 1개, 없으면 null)")


class ZoneRejectRequest(BaseModel):
    kind: Literal["genre", "cast"]
    value: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="거절한 날 (가상 날짜)")


class InterestsBody(BaseModel):
    """관심사 → 엔진 취향(seed_prefs). 칸 전부 비어도 됨 (기본 장르 없음). 바꾼 뒤 며칠은 고른 장르 맛보기 1칸 (D73)."""

    genres: list[str] = Field(default_factory=list, description="예: ['트로트']. 고르지 않으면 []")
    series: list[str] = Field(default_factory=list, description="series_key")
    cast: list[str] = Field(default_factory=list, description="좋아하는 가수·배우")
    by: Literal["family", "senior"] = Field(
        "family", description="바꾼 사람. senior(어르신 본인)면 맛보기가 family(가족)보다 오래 감"
    )
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="바꾼 날 (가상 날짜). 이날 하루표부터 반영")


class InterestsResponse(BaseModel):
    senior_id: str
    genres: list[str]
    series: list[str]
    cast: list[str]
    pref_source: str = Field(description="child = 가족이 고름, self = 어르신이 고름, none = 아무것도 안 고름")
    set_on: str | None = Field(description="마지막으로 바꾼 날. 없으면 null")
    genre_choices: list[str] = Field(description="고를 수 있는 장르 (편성표에 있는 것, 이름순). 기본값 아님")


class CategoryZone(BaseModel):
    """카테고리 기본 ZONE 하나 (음악·여행·운동 …). 오늘 편성은 at 때 새로 짬."""

    key: str = Field(description="예: 'music'. 편성표 요청 경로에 씀")
    name: str = Field(description="예: '음악'")
    item_count: int = Field(description="at ~ 취침 편성 칸 수")
    minutes: int = Field(description="편성 칸 시간 합 (분)")
    taste: float = Field(description="편성 칸 평균 취향 점수 (순서 기준, 칸 없으면 0)")
    empty_reason: str | None = Field(default=None, description="칸이 없을 때 이유")


class CategoryZoneListResponse(BaseModel):
    senior_id: str
    at: datetime
    categories: list[CategoryZone] = Field(
        description="취향 순 (평균 점수 높은 순, 칸 없는 카테고리는 맨 뒤)"
    )


class VoiceInfo(BaseModel):
    """안내 목소리 1개 (D75). usable=false 면 why 에 이유 (동의·계약·녹음 없음)."""

    voice_id: str
    name: str
    kind: Literal["basic", "own", "licensed"]
    price_won: int = Field(0, description="판매가. 0 = 무료. 결제 기능은 아직 없음")
    limited: bool = Field(False, description="한정판 표시")
    usable: bool
    why: str | None = None


class VoiceListResponse(BaseModel):
    senior_id: str
    selected: str = Field(description="이 어르신 안내에 쓰는 목소리")
    voices: list[VoiceInfo]


class VoiceSelectRequest(BaseModel):
    voice_id: str = Field(min_length=1, max_length=64)


class TtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=200, description="읽을 안내 문장")
    voice_id: str | None = Field(None, max_length=64, description="비우면 어르신이 고른 목소리")


class TtsResponse(BaseModel):
    text: str
    voice_id: str
    audio_url: str = Field(description="WAV 파일 경로 (GET)")
    cached: bool = Field(description="같은 문장·목소리로 만든 파일을 다시 씀")


class ChatRequest(BaseModel):
    """글자로 AI 친구에게 말 걸기 (음성 연결 전 1단계)."""

    text: str = Field(min_length=1, max_length=500, description="사용자가 한 말")


class ChatResponse(BaseModel):
    reply: str = Field(description="AI 친구의 답")
    fallback: bool = Field(description="true = AI가 제때 답하지 못해 고정 멘트로 답함")


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    profile: str
    llm: str
    stt: str
    tts: str
