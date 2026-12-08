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


class FeedbackUndoRequest(BaseModel):
    """'다음에'(오늘만 빼기) 되돌리기 (화면 03 편성표의 되돌리기)."""

    program_id: str = Field(description="뺀 칸의 program_id")
    at: datetime = Field(description="가상 시각. 이 시각 전에 시작한 칸은 그대로")


class ScheduleResponse(BaseModel):
    senior_id: str
    date: str = Field(description="YYYY-MM-DD")
    items: list[ScheduleItem] = Field(description="시작 시각 순, 서로 겹치지 않음")
    empty_reason: str | None = Field(
        default=None, description="ZONE 편성표가 비었을 때만: 어르신께 보여 줄 이유 (하루표에선 항상 null)"
    )


LineupState = Literal["airing", "nothing_now", "empty", "info_unavailable"]


class NowNextResponse(BaseModel):
    """지금·다음 방송 (저장된 하루표에서 꺼내기만, 다시 안 짬)."""

    senior_id: str
    at: datetime = Field(description="가상 시각 (요청 그대로)")
    now: ScheduleItem | None = Field(description="at 에 방송 중인 칸. 칸 사이 빈 시간이면 null")
    next: ScheduleItem | None = Field(description="at 뒤에 시작하는 첫 칸. 없으면 null")
    upcoming: list[ScheduleItem] = Field(description="next 다음 칸들 (최대 2개)")
    state: LineupState = Field(
        default="airing",
        description="airing = 지금 칸 있음 / nothing_now = 지금은 없고 이따 있음 / empty = 오늘 남은 칸 없음 / "
        "info_unavailable = 그날 편성 정보 자체가 없음 (방송이 없는 것과 다름, D90)",
    )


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
    "save",
    "zone",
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
    request_id: str | None = Field(
        default=None,
        max_length=64,
        description="화면이 붙이는 요청 번호 (D90). 응답에 그대로 돌려줌 → 취소했거나 ZONE·방송을 바꾼 뒤 늦게 온 답을 화면이 버림",
    )
    zone: str | None = Field(
        default=None,
        description="어느 ZONE 화면에서 들은 말인지 (D84). `cat:music`·`zone:3` (나의 ZONE 의 ref). "
        "있으면 총괄이 질문·찜을 그 ZONE 의 콘텐츠 생성 에이전트로 보냄. 없으면 말 속 ZONE 이름으로 정하고, 그것도 없으면 총괄이 답함",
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
    switch_id: str | None = Field(
        default=None,
        description="전환 번호표 (D90). 같은 전환은 같은 값 → TV 는 같은 번호표를 한 번만 실행하고, "
        "결과를 POST switch-result 에 이 값으로 알림. back 이면 null",
    )


SwitchHold = Literal["panel_open", "same_channel", "changed", "sent", "failed", "unknown", "manual"]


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
    hold: SwitchHold | None = Field(
        default=None,
        description="전환을 안 내는 이유 (D90, kind=none 일 때). panel_open = 더 보기·질문·편성표가 열려 있어 미룸 / "
        "same_channel = 이미 그 채널 / changed = 편성이 바뀜(결방·시간 변경) / sent = 이미 보냄·확인 중 / "
        "failed = 못 바꿈 / unknown = 바뀌었는지 모름 / manual = 직접 고른 방송 보는 중",
    )
    status: SwitchStatus | None = Field(default=None, description="이 칸 전환의 상태 (D90)")
    zone: str | None = Field(
        default=None, description="어느 편성표 기준인지. null = 하루표(추천), 아니면 ZONE ref"
    )


SwitchStatus = Literal["requested", "sent", "confirmed", "failed", "unknown"]


class SwitchResult(BaseModel):
    """TV 가 전환 결과를 알림 (D90). sent = 셋톱·앱에 보냄 / confirmed = 실제 채널을 봄 (channel_id 필수 — 없으면 sent 로 적음,
    목표와 다르면 failed) / failed = 못 바꿈. 시연(시뮬레이션)은 confirmed 를 바로 보내면 됨."""

    switch_id: str
    status: Literal["sent", "confirmed", "failed"]
    at: datetime
    channel_id: str | None = Field(default=None, description="실제로 틀려 있는 채널 (봤을 때만)")


class SwitchState(BaseModel):
    """지금 전환 하나의 상태 (D90). '바꾸라고 함'과 '실제로 바뀜'을 따로 본다.
    requested → sent → confirmed | failed. sent 뒤 SWITCH_CONFIRM_SEC 동안 확인이 없으면 unknown (성공으로 치지 않음)."""

    senior_id: str
    at: datetime
    switch_id: str | None = None
    status: SwitchStatus | None = None
    target_channel_id: str | None = Field(default=None, description="바꾸려던 채널")
    program_id: str | None = None
    seen_channel_id: str | None = Field(default=None, description="마지막으로 실제로 본 채널")
    seen_at: datetime | None = None
    stale: bool = Field(
        default=False, description="알려 온 번호표가 지금 전환이 아님 (앞 전환의 늦은 결과) → 상태는 안 바뀜"
    )
    text: str = Field(default="", description="failed·unknown 일 때 어르신께 보여 줄 한 줄")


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


class Recipe(BaseModel):
    """일반 요리법 (D86). **방송에 나온 레시피가 아님** — 요리 이름만 보고 AI 가 쓴 흔한 가정식 요리법.
    화면은 notice 를 반드시 같이 보여 줌. 건강·식단 조언은 담지 않음."""

    dish: str
    dish_source: Literal["said", "data", "sample"] = Field(
        description="요리 이름을 어디서 알았나: said = 어르신이 말함 / data = 편성표 / sample = 시연용 샘플"
    )
    ingredients: list[str]
    steps: list[str]
    source: Literal["general"] = "general"
    notice: str = Field(description="화면에 그대로: '방송에 나온 레시피가 아니라 일반 요리법이에요'")


class AssistantAnswer(BaseModel):
    """AI 시청 도우미의 답 (D82, 피그마 18). 편성표·기억에서 바로 나오면 LLM 을 안 씀.
    known=false 면 '확인할 수 없어요' — 지어내지 않음."""

    question: str
    text: str
    known: bool
    via: Literal["data", "memory", "llm", "general", "none"] = Field(
        description="data = 편성표에서 바로 / memory = 어르신이 말해 준 기억 / llm = 편성표 정보를 AI 가 정리 / "
        "general = 방송 내용이 아닌 일반 정보를 AI 가 씀 (D86, 요리 ZONE 의 일반 요리법) / none = 모름"
    )
    sources: list[str] = Field(default_factory=list, description="화면 '출처' 줄. 예 ['편성표 출연자 정보']")
    program_id: str | None = Field(default=None, description="무슨 방송에 대한 답인지")
    related: list[RelatedItem] = Field(default_factory=list, description="더 알아보기 (최대 2개)")
    sample: bool = Field(
        default=False, description="답에 시연용 샘플 정보가 들어 있음 (D85). 화면에 '예시' 표시"
    )
    sample_note: str | None = Field(
        default=None,
        description="sample=true 일 때 표시용 문구. **text(어르신이 듣는 말)에는 샘플 안내가 없음** — 화면이 TV 밖 안내 줄에 표시",
    )
    recipe: Recipe | None = Field(default=None, description="via=general 일 때만: 일반 요리법 (D86)")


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


class Playing(BaseModel):
    """실제로 틀려 있는 채널과 그 채널의 지금 방송 (D90). 선택한 ZONE·전환하려는 방송과 따로 본다."""

    channel_id: str
    channel_number: int | None = None
    program_id: str | None = None
    title: str | None = None


class ZoneMove(BaseModel):
    """옮겨 간 곳 (D85·D86) — 채널 ▲▼처럼 다음·이전, 또는 이름으로. 순서는 매번 같음: 추천 → 요리 → 여행 → 음악 → 스포츠
    (config.ZONE_NAV_ORDER, 거기 없는 ZONE 은 뒤에). kind=recommend 는 추천(종합 하루표)이고 schedule 이 하루표 그대로다.
    하루표·자동 편성은 안 바꿈. now 는 그 편성에서 지금 하는 칸 (없으면 null)."""

    kind: Literal["recommend", "zone"] = "zone"
    ref: str
    zone_name: str
    name: str = Field(description="예: '여행 ZONE 에이전트'")
    position: int = Field(description="목록에서 몇 번째 (1부터)")
    total: int
    schedule: ScheduleResponse
    now: ScheduleItem | None = None
    card_path: str | None = Field(default=None, description="ZONE 카드 경로. 추천이면 null")
    state: LineupState = Field(
        default="airing",
        description="이 편성의 지금 상태 (D90). airing 이 아니면 now=null·switch=null — 보던 방송을 그대로 두고, "
        "그 방송을 이 ZONE 방송처럼 부르지 않음 (playing 으로 따로)",
    )
    next: ScheduleItem | None = Field(default=None, description="at 뒤에 시작하는 첫 칸 (없으면 null)")
    switch: SwitchCommand | None = Field(
        default=None, description="now 로 바꾸는 전환 명령. 이미 그 채널이거나 now 가 없으면 null"
    )
    playing: Playing | None = Field(
        default=None,
        description="실제로 틀려 있는 방송 (요청의 current_channel 기준). 안 알려 주면 null — 짐작하지 않음",
    )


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
    sample: bool = Field(
        default=False, description="reply 가 시연용 예시 정보에 기댐 (질문 답·찜). reply 문장에는 안내가 없음"
    )
    sample_note: str | None = Field(
        default=None, description="sample=true 일 때 TV 밖 안내 줄에 보여 줄 문구"
    )
    sound: SoundCommand | None = Field(default=None, description="소리를 바꿔야 하면 소리 명령 (D82)")
    agent: str = Field(
        default="총괄",
        description="누가 답했나 (D84) = agent_layer 의 이름. '총괄'·'추천 편성표 에이전트'·'음악 ZONE 편성표 생성 에이전트'·'음악 ZONE 에이전트'",
    )
    agent_layer: Literal["main", "recommend", "zone_schedule", "zone_content"] = Field(
        default="main",
        description="이 응답을 마지막으로 만든 층 (D84). main = 총괄 메인 / recommend = 추천 편성표(하루표를 다시 짬) / "
        "zone_schedule = ZONE 편성표 생성(ZONE 편성을 다시 냄) / zone_content = ZONE 콘텐츠 생성. agent 는 이 층의 이름",
    )
    agent_layers: list[Literal["main", "recommend", "zone_schedule", "zone_content"]] = Field(
        default_factory=lambda: ["main"],
        description="실제로 일한 층 전부, 일한 순서 (D84). 결과가 응답에 있을 때만 적음: recommend ↔ schedule, zone_schedule ↔ zone_schedule",
    )
    zone_move: ZoneMove | None = Field(
        default=None, description="ZONE 이동 말('다음 존'·'여행 ZONE 틀어 줘')이면 옮겨 갈 ZONE (D85)"
    )
    zone_schedule: ScheduleResponse | None = Field(
        default=None,
        description="ZONE 화면(zone)에서 한 말로 규칙이 바뀌어 다시 짠 그 ZONE 편성표 (D84). 그 밖에는 null",
    )
    routed_zone: str | None = Field(
        default=None,
        description="총괄이 이 말을 보낸 ZONE 의 ref (D84). 화면의 zone 또는 말 속 ZONE 이름으로 정함",
    )
    turn_id: int
    request_id: str | None = Field(default=None, description="요청의 request_id 그대로 (D90)")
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
    kind: Literal["taste", "routine", "person", "request", "qa", "proposal", "saved"]
    text: str
    slots: dict = Field(default_factory=dict)
    evidence: list[MemoEvidence] = Field(default_factory=list)
    status: Literal["active", "proposed", "applied", "deleted"]
    source: Literal["voice", "family", "consolidation", "button"]
    pinned: bool = False
    created_at: datetime


class MemoListResponse(BaseModel):
    senior_id: str
    memos: list[Memo]


class ZoneTag(BaseModel):
    """방송에 붙는 관심 정보 한 개 (D85). source=sample 은 시연용으로 손으로 붙인 것 — 화면에 '예시'로 표시해야 함."""

    kind: Literal["place", "dish", "artist", "genre", "sport", "team"]
    name: str
    source: Literal["data", "sample"] = Field(description="data = 편성표에서 읽음 / sample = 시연용 샘플")
    basis: str = Field(default="", description="어디서 알았나: 제목 · 출연자 · 장르 · 시연용 샘플")
    lat: float | None = Field(
        default=None, description="place 만: 그 지역의 대표 지점 위도 (지도는 화면이 그림)"
    )
    lng: float | None = None


class ZoneInterest(BaseModel):
    """그 ZONE 안 관심 (본인 시청 기록, 최근 ZONE_SUGGEST_DAYS 일): 가수·장르·종목·여행지별 본 시간."""

    kind: Literal["place", "dish", "artist", "genre", "sport", "team"]
    name: str
    minutes: int
    source: Literal["data", "sample"]


class ZonePick(RelatedItem):
    """ZONE 도우미가 권하는 방송 (D84). 그 ZONE 방송 중 그분 취향 점수 순, 찜한 방송 먼저."""

    end: datetime
    saved: bool = Field(default=False, description="찜해 둔 방송인가")
    in_schedule: bool = Field(default=False, description="오늘 하루표에 이미 들어 있나")
    save_say: str = Field(description="찜할 때 보낼 말 (예: '가요무대 찜해 줘')")
    tags: list[ZoneTag] = Field(
        default_factory=list, description="이 방송의 관심 정보 (여행지·요리·가수·종목, D85)"
    )


class ZoneFocus(BaseModel):
    """그 ZONE 안에서 가장 오래 본 것 (본인 시청 기록, 최근 ZONE_SUGGEST_DAYS 일)."""

    kind: Literal["genre", "cast"]
    value: str
    minutes: int
    text: str


class SavedItem(BaseModel):
    """찜 한 줄 (D84). what=program 은 방송, info 는 도우미가 알려 준 답. 하루표는 안 바꿈."""

    id: int
    what: Literal["program", "info"]
    zone: str | None = Field(default=None, description="담긴 ZONE 의 ref. 맞는 ZONE 이 없으면 null")
    text: str
    title: str | None = None
    program_id: str | None = None
    channel_id: str | None = None
    start: datetime | None = None
    question: str | None = Field(default=None, description="what=info 일 때 물었던 말")
    tags: list[ZoneTag] = Field(
        default_factory=list, description="찜할 때의 관심 정보 — 여행 ZONE 이면 여행지 이름·좌표 (D85)"
    )
    saved_at: datetime


class SavedPlace(BaseModel):
    """지도에 찍을 북마크 한 곳 (D86): 같은 여행지를 찜한 방송을 한 곳으로 묶음. 지도 그리기는 화면 몫."""

    name: str
    lat: float | None = Field(
        default=None, description="지역 대표 지점. 좌표를 모르는 곳은 null (목록에만 표시)"
    )
    lng: float | None = None
    source: Literal["data", "sample"] = Field(description="sample 이면 화면에 '예시' 표시")
    count: int = Field(description="이 여행지로 찜한 방송 수")
    saved: list[SavedItem] = Field(description="그 찜들 (최근 것 먼저). 북마크 빼기 = DELETE saved/{id}")


class MapBounds(BaseModel):
    south: float
    west: float
    north: float
    east: float


class SavedPlacesResponse(BaseModel):
    """찜한 여행지 지도 (D86). places 는 최근에 찜한 곳 먼저."""

    senior_id: str
    places: list[SavedPlace]
    bounds: MapBounds | None = Field(default=None, description="좌표 있는 곳을 다 담는 범위. 없으면 null")
    without_place: list[SavedItem] = Field(
        default_factory=list, description="여행 ZONE 에 찜했지만 여행지를 모르는 방송 (지도에 못 찍음)"
    )


class ZoneFavorite(BaseModel):
    """ZONE 에서 좋아한다고 정한 것 하나 (D86). 스포츠 = sport(종목)·team(팀), 음악 = artist(가수)·genre(장르)."""

    kind: Literal["sport", "team", "artist", "genre"]
    name: str = Field(min_length=1, max_length=30)


class ZoneFavoriteOption(ZoneFavorite):
    programs: int = Field(description="앞으로 편성에 이게 나오는 방송 수")
    source: Literal["data", "sample"]
    chosen: bool = False
    watched_min: int = Field(default=0, description="본인이 최근에 본 시간(분). 후보를 추리는 기준")


class ZoneUpcoming(BaseModel):
    """좋아하는 것이 나오는 앞으로의 방송 한 편 (다음 경기 일정 · 좋아하는 가수 방송)."""

    program_id: str
    title: str
    start: datetime
    end: datetime
    channel_id: str
    channel_number: int | None = None
    form: Literal["game", "highlight", "program"] = Field(
        description="game = 경기(제목에 [팀:팀]) / highlight = 하이라이트·리뷰 / program = 그 밖"
    )
    live: bool = Field(description="편성표의 생방송 표시. false 면 녹화·재방송일 수 있음")
    matched: list[ZoneTag] = Field(description="무엇 때문에 골랐나 (source=sample 이면 '예시')")
    sample: bool = Field(
        default=False, description="시연용으로 넣은 방송이거나 예시 정보로 고름. 화면에 '예시'"
    )
    lead: bool = Field(
        default=False,
        description="가장 먼저 권하는 방송 = text 가 말하는 방송 = 목록의 첫 줄 (언제나 upcoming[0]). 나머지는 시각 순",
    )
    why: Literal["chosen", "asked", "event", "watch", "zone"] = Field(
        description="왜 골랐나: chosen = 정한 것 / asked = 물어본 것 / event = 큰 대회 생중계(제목에 월드컵·올림픽 등) / "
        "watch = 많이 본 것 / zone = 이 ZONE 방송. 생중계라는 이유만으로는 앞세우지 않음"
    )
    why_text: str = Field(description="화면에 그대로. 예: '많이 보신 야구'")
    when: str = Field(description="예: '오늘 19:00' · '내일 14:00' · '12월 3일 19:00'")
    in_zone_schedule: bool = Field(description="오늘 이 ZONE 편성에 들어가 있음")


class ZoneAnytime(BaseModel):
    """LG 채널·LG VOD 에서 언제든 볼 수 있는 것 (방송 시각 없음). 앞으로의 방송이 모자랄 때만 채움."""

    content_id: str
    title: str
    source: str = Field(description="LG채널 | LG VOD")
    duration_min: int
    matched: list[ZoneTag] = Field(
        default_factory=list, description="고른 것·많이 본 것 중 이 콘텐츠에 맞은 것"
    )
    why: Literal["chosen", "asked", "watch", "zone"]
    why_text: str


class ZoneFavorites(BaseModel):
    """ZONE 의 '좋아하는 것' (D86). 정하면 ① 그 ZONE 편성에 먼저 들어가고 ② upcoming 에 다음 방송이 모임.
    종합 하루표는 안 바뀜. 경기 결과·순위는 편성표에 없어 없음."""

    senior_id: str
    ref: str
    kinds: list[str] = Field(description="이 ZONE 에서 정할 수 있는 종류. 비면 정하기 없음")
    max: int
    items: list[ZoneFavorite]
    basis: Literal["chosen", "asked", "event", "watch", "zone", "none"] = Field(
        description="upcoming 을 무엇으로 채웠나 (맨 앞 방송 기준): chosen = 정한 것 / asked = 말로 물어본 이름 / "
        "안 골랐을 때는 event(많이 보는 종목의 큰 대회 생중계) → watch(많이 본 것) → zone(이 ZONE 방송. 정규 경기 → 하이라이트) / "
        "none = 앞으로 편성에 방송이 없음"
    )
    upcoming: list[ZoneUpcoming] = Field(default_factory=list)
    anytime: list[ZoneAnytime] = Field(
        default_factory=list,
        description="upcoming 이 모자랄 때(5편 미만)만 그만큼 채우는 LG 채널·VOD 콘텐츠. 시각이 없어 upcoming 과 따로 옴",
    )
    suggested: list[ZoneFavoriteOption] = Field(
        default_factory=list,
        description="화면에 내놓을 고르기 후보 몇 개 (정한 것 → 많이 본 것 → 편성에 많은 것). 고르기는 선택 사항",
    )
    options: list[ZoneFavoriteOption] = Field(
        default_factory=list,
        description="고를 수 있는 보기 전부 (앞으로 편성에 나오는 것만). 카드 응답에서는 비움",
    )
    text: str = Field(description="한 줄 요약. 예: '다음 한화 경기는 내일 18:30 9번 KBS1 이에요.'")


class ZoneFavoritesRequest(BaseModel):
    items: list[ZoneFavorite]


class ZoneCard(BaseModel):
    """ZONE 마다 한 장뿐인 AI 콘텐츠 카드 (D86). 여행 = map / 스포츠 = games / 요리 = recipe / 음악 = collection."""

    kind: Literal["map", "games", "recipe", "collection"]
    title: str
    text: str
    path: str | None = Field(default=None, description="카드 내용을 받는 GET 경로")
    say: str | None = Field(default=None, description="말로 여는 법 (POST /api/commands 에 zone 과 같이)")
    uses_llm: bool = Field(description="recipe 만 true (일반 요리법). 나머지는 편성표·기록 계산")


class SavedListResponse(BaseModel):
    senior_id: str
    items: list[SavedItem]


class PremiumRequest(BaseModel):
    """My Point 의 고급 AI 기능 버튼 (12/8 사용자, 화면 09). 지금 보는 방송에서 여행지·요리 이름을 읽음."""

    program_id: str | None = Field(default=None, description="지금 보는 방송. 비우면 찜·시청 기록만으로")
    dish: str | None = Field(
        default=None, max_length=20, description="레시피 정리: 요리 이름을 직접 말했을 때"
    )


class TripDay(BaseModel):
    title: str = Field(description="예: '1일차 · 제주 동쪽'")
    stops: list[str] = Field(description="들를 곳·할 일 한 줄씩 (일반 안내, 방송 내용 아님)")


class TripPlan(BaseModel):
    """AI 가 쓴 일반 여행 안내. **방송에 나온 일정이 아님**. 요금·운영 시간·예약은 담지 않음 (바뀌는 정보라)."""

    place: str
    days: list[TripDay]
    prepare: list[str] = Field(description="챙길 것")
    notice: str = Field(description="화면에 그대로: '방송 내용이 아니라 AI 가 쓴 일반 안내예요 …'")


class PremiumTrip(BaseModel):
    places: list[SavedPlace] = Field(description="지금 보는 방송의 여행지(있으면 맨 앞) + 찜한 여행지")
    related: list[ZonePick] = Field(description="그 여행지가 나오는 오늘 남은 방송 (편성표 제목 기준)")
    plan: TripPlan | None = Field(default=None, description="일반 일정 안내. LLM 이 없거나 실패하면 null")


class PremiumRecipe(BaseModel):
    dish: str | None = Field(description="요리 이름 (말한 것 → 지금 방송). 모르면 null")
    recipe: Recipe | None = Field(default=None, description="일반 요리법. LLM 이 없거나 실패하면 null")
    related: list[ZonePick] = Field(description="그 요리가 나오는 오늘 남은 방송")


class FavoriteShow(BaseModel):
    title: str
    series_key: str
    minutes: int = Field(description="최근에 본 시간(분). basis=zone 이면 0")
    next: ZonePick | None = Field(default=None, description="오늘 남은 다음 방송. 없으면 null")


class PremiumCollection(BaseModel):
    basis: Literal["watch", "zone", "none"] = Field(
        description="watch = 이 ZONE 에서 오래 본 방송 / zone = 기록이 없어 오늘 이 ZONE 방송 / none = 둘 다 없음"
    )
    shows: list[FavoriteShow]
    cast: list[ZoneInterest] = Field(default_factory=list, description="그 방송들에서 오래 본 출연자")
    saved: list[SavedItem] = Field(default_factory=list, description="이 ZONE 에 찜한 것")


class ZonePremium(BaseModel):
    """My Point 고급 AI 기능 결과 (D99). 요리 = 레시피 정리, 여행 = 여행 플래너, 추억 = 최애 모음.
    데이터 부분(편성표·찜·시청 기록)은 늘 있고, LLM 일반 정보 부분은 켜져 있고 성공했을 때만 들어감."""

    senior_id: str
    ref: str
    kind: Literal["recipe", "trip", "collection"]
    title: str = Field(description="버튼 이름 (예: 'AI 여행 플래너')")
    text: str = Field(description="어르신께 보일 한 줄")
    uses_llm: bool = Field(description="이 기능이 LLM 을 쓸 수 있나 (최애 모음은 false)")
    general: bool = Field(description="이번 결과에 LLM 일반 정보가 실제로 들어갔나")
    sample: bool = Field(default=False, description="시연용 예시 정보에 기댐 → 화면 밖에 안내")
    recipe: PremiumRecipe | None = None
    trip: PremiumTrip | None = None
    collection: PremiumCollection | None = None
    tickets_left: int | None = Field(
        default=None, description="이번에 쓰고 남은 1회 이용권 (구독 중이면 null, D102)"
    )


class PassOption(BaseModel):
    """이용 방식 하나 (화면 12)."""

    how: Literal["ad", "buy", "subscribe"]
    title: str
    line: str
    note: str = Field(description="아래 작은 글 (금액·조건은 사업 확정 전이라 '별도 안내')")


class PassRequest(BaseModel):
    """이용 방식 고르기. ad = 광고를 끝까지 봄(가짜 어댑터는 늘 성공), buy = 1회 구매, subscribe = ZONE+ 구독."""

    how: Literal["ad", "buy", "subscribe"]
    ad_id: str | None = Field(default=None, max_length=64, description="본 광고 id (가짜 어댑터는 안 봄)")


class PremiumPass(BaseModel):
    """고급 기능 이용권 상태 (D102). 결제·광고는 가짜 어댑터 — 진짜 결제가 붙으면 receipt 만 진짜가 됨."""

    senior_id: str
    tickets: int = Field(description="남은 1회 이용권")
    subscribed: bool
    sub_until: datetime | None = None
    can_use: bool = Field(description="지금 고급 기능을 쓸 수 있나 (구독 중이거나 이용권 1장 이상)")
    options: list[PassOption]
    receipt: str | None = Field(default=None, description="방금 고른 것의 영수증 id (가짜는 fake- 로 시작)")


class SaveRequest(BaseModel):
    """찜 버튼 (말 없이)."""

    program_id: str
    at: datetime = Field(description="가상 시각 (시간대 표기 없음)")
    zone: str | None = Field(default=None, description="비우면 방송에 맞는 기본 ZONE 에 담음")


class ZoneNeighbor(BaseModel):
    ref: str
    name: str
    households: int = Field(description="이 ZONE 도 즐겨 보는 집 수")
    share: float = Field(description="households ÷ 기준 ZONE 을 즐겨 보는 집 수 (0~1)")
    text: str


class ZoneNeighbors(BaseModel):
    """'이 ZONE 을 즐겨 보는 집은 저 ZONE 도 봐요' (D84). 여러 집 기록이 모자라면 만들지 않음 (status=not_enough).
    virtual=true 는 가상 가구로 만든 예시 — 실제 고객 결과가 아님."""

    status: Literal["ok", "not_enough"]
    virtual: bool = False
    households: int = Field(description="기준 ZONE 을 즐겨 보는 다른 집 수")
    min_households: int
    note: str
    items: list[ZoneNeighbor] = Field(default_factory=list)


class ZoneScheduleAgent(BaseModel):
    """구조도의 'ZONE 편성표 생성 에이전트' (D84). 그 ZONE 의 오늘 편성 상태 — 계산이라 LLM 을 안 씀. 칸은 schedule_path 에서."""

    name: str = Field(description="예: '요리 ZONE 편성표 생성 에이전트'")
    uses_llm: bool = False
    status: Literal["ok", "not_today", "blocked", "no_content"]
    item_count: int
    minutes: int
    reason: str | None = Field(default=None, description="칸이 없을 때 어르신께 보여 줄 이유")
    next_date: str | None = None
    first_start: datetime | None = Field(default=None, description="첫 칸 시작 시각")
    schedule_path: str = Field(description="이 ZONE 편성표 (?at= 을 붙여 GET)")


class ZoneContentAgent(BaseModel):
    """구조도의 'ZONE 콘텐츠 생성 에이전트' (D84). 방송 영상이나 사실을 만들어 내지 않는다 — 그 ZONE 방송을 더 깊게 보게 하는
    읽을거리(취향 제안 · 물어볼 만한 질문 · 찜 · 다음 ZONE)를 편성표·시청 기록에서 만든다."""

    name: str = Field(description="예: '요리 ZONE 콘텐츠 생성 에이전트'")
    greeting: str
    focus: ZoneFocus | None = None
    interests: list[ZoneInterest] = Field(
        default_factory=list, description="이 ZONE 안 관심 (가수·장르·종목·여행지), 오래 본 순 (D85)"
    )
    explore: ZonePick | None = Field(
        default=None,
        description="맛보기 하나 (D85): 이 ZONE 에서 아직 안 본 종목·가수·여행지의 오늘 방송. 없으면 null",
    )
    picks: list[ZonePick] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list, description="전부 편성표·찜으로 답이 나오는 질문")
    saved: list[SavedItem] = Field(default_factory=list)
    cannot: str = Field(description="방송 내용 데이터가 없어 아직 못 알려 드리는 것 (예: '레시피·재료')")
    card: ZoneCard | None = Field(default=None, description="이 ZONE 의 AI 콘텐츠 카드 한 장 (D86)")
    favorites: ZoneFavorites | None = Field(
        default=None, description="좋아하는 종목·팀·가수와 다음 방송 (정할 수 있는 ZONE 만, D86)"
    )
    next_zones: ZoneNeighbors


class ZoneAgentCard(BaseModel):
    """구조도의 'OO ZONE 에이전트' 한 칸 (D84): 편성표 생성 에이전트 + 콘텐츠 생성 에이전트."""

    senior_id: str
    at: datetime
    ref: str
    zone_name: str
    name: str = Field(description="예: '요리 ZONE 에이전트'")
    schedule: ZoneScheduleAgent
    content: ZoneContentAgent


class RecommendAgent(BaseModel):
    """구조도의 '추천 편성표 에이전트': 사용자 맞춤 종합 추천 편성표(하루표) 하나. 하루표 엔진 그대로."""

    name: str = "추천 편성표 에이전트"
    uses_llm: bool = False
    now_title: str | None = Field(default=None, description="하루표 지금 칸")
    next_title: str | None = None
    schedule_path: str = Field(description="하루표 (?at= 을 붙여 GET)")


class MainAgent(BaseModel):
    """구조도의 '총괄 메인 에이전트': 말을 듣고 추천 편성표·ZONE·확장 기능으로 나눠 보냄 (음성 실행 그래프)."""

    name: str = "총괄 메인 에이전트"
    voice_path: str = Field(default="/api/commands", description="말은 전부 여기로 — 총괄이 나눔")


class ZoneContentBrief(BaseModel):
    name: str
    cannot: str
    card_path: str = Field(description="콘텐츠 생성 에이전트 전체 (?at= 을 붙여 GET)")


class ZoneUnit(BaseModel):
    ref: str
    zone_name: str
    name: str = Field(description="예: '요리 ZONE 에이전트'")
    schedule: ZoneScheduleAgent
    content: ZoneContentBrief


class ExtensionFeature(BaseModel):
    """구조도의 '기타 연동/확장 기능' 한 줄. status=planned 는 아직 안 만든 것 (있는 척하지 않음)."""

    key: str
    name: str
    status: Literal["ready", "planned"]
    does: str
    paths: list[str] = Field(default_factory=list)


class AgentOverview(BaseModel):
    """에이전트 구조도 그대로 (D84): 총괄 메인 → 추천 편성표 · ZONE 들(편성표 생성 + 콘텐츠 생성) · 기타 연동/확장."""

    senior_id: str
    at: datetime
    main: MainAgent
    recommend: RecommendAgent
    zones: list[ZoneUnit]
    extensions: list[ExtensionFeature]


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
    origin: Literal["user", "suggested", "mix"] = Field(
        description="mix = 두 취향을 합친 ZONE 제안을 승인해 만듦 (D105)"
    )
    mix: list[str] = Field(
        default_factory=list, description="합친 ZONE 이면 두 기본 ZONE 키 (예: ['cooking','travel'])"
    )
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
    theme_name: str | None = Field(
        default=None, description="화면에 보일 감성 이름 (예: '오늘 뭐 먹지?'). 없으면 name 을 씀 (D97)"
    )
    facets: list[str] = Field(default_factory=list, description="이 ZONE 을 이루는 세부 주제 (D97)")


class ZoneForkCard(BaseModel):
    """취향 갈림길 카드 한 장 (D97). examples 는 오늘 편성표에 실제로 있는 방송 제목."""

    direction: Literal["deeper", "wider"]
    title: str = Field(description="'더 깊게' | '새롭게'")
    tag: str = Field(description="세부 주제. 고를 때 그대로 돌려보냄")
    label: str = Field(description="어르신께 보일 말 (예: '우리나라 여행')")
    count: int = Field(description="지금부터 취침까지 틀 수 있는 그 주제 방송 수")
    examples: list[str] = Field(description="방송 제목 (최대 3)")


class ZoneFork(BaseModel):
    """ZONE 의 취향 갈림길 (D97). 카드가 둘 다 없으면 화면에 띄우지 않는다."""

    senior_id: str
    at: datetime
    zone_ref: str
    zone_name: str
    theme_name: str | None = None
    question: str
    offer: bool = Field(
        description="화면이 먼저 띄워도 되나: 카드가 있고 최근에 답한 적이 없음. 어르신이 직접 부르면 false 여도 보여 줌"
    )
    deeper: ZoneForkCard | None = None
    wider: ZoneForkCard | None = None
    keep_label: str = Field(description="'그대로 볼래요' (항상 있음. 고르면 편성 안 바뀜)")


class ZoneForkChoice(BaseModel):
    direction: Literal["deeper", "wider", "keep"]
    tag: str | None = Field(
        default=None, max_length=40, description="보여 준 카드의 tag (비우면 지금 다시 정함)"
    )
    program_id: str | None = Field(default=None, max_length=200, description="방금 본 방송 (비워도 됨)")


class ZoneChangedItem(BaseModel):
    program_id: str
    channel_id: str
    title: str
    start: datetime
    end: datetime


class ZoneChange(BaseModel):
    """ZONE 편성이 고른 방향 때문에 달라진 것 (D97). 따로 화면을 만들지 않고 ZONE 편성표 위에 한 줄로 보여 주는 용도."""

    senior_id: str
    at: datetime
    zone_ref: str
    direction: Literal["deeper", "wider"] | None = Field(
        description="지금 편성을 밀고 있는 방향. 없으면 null"
    )
    tag: str | None = None
    label: str | None = None
    summary: str | None = Field(
        description="화면에 보일 한 줄 (예: '시장 이야기 방송을 추가했어요.'). 없으면 null"
    )
    changed: bool = Field(description="칸이 실제로 달라졌나 (added·removed 가 있나)")
    can_undo: bool = Field(description="되돌리기 버튼을 보여 줘도 되나")
    added: list[ZoneChangedItem] = Field(description="'추가됨' 표시를 붙일 칸")
    removed: list[ZoneChangedItem] = Field(description="그 때문에 빠진 칸")
    schedule: ScheduleResponse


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


class ZoneMixPreview(BaseModel):
    title: str
    start: datetime
    both: bool = Field(description="두 ZONE 이상에 걸친 방송 (예: 백반기행 = 요리+여행)")


class ZoneMixSuggestion(BaseModel):
    """취향을 조합한 ZONE 제안 (D105·D106). 승인 = POST /zones/mix, 거절 = POST /zones/mix/reject."""

    key: str = Field(description="조합 열쇠, 예 'cooking+memory+travel' (2~3개)")
    name: str = Field(
        description="제안 이름. 이어 주는 방송에서 따옴 ('백반여행 ZONE'), 없으면 기본 이름. 승인할 때 바꿀 수 있음"
    )
    parts: list[str] = Field(description="기본 ZONE 키 2~3개")
    part_names: list[str] = Field(description="기본 ZONE 이름 (예: ['요리','추억','여행'])")
    anchor: str | None = Field(default=None, description="이름을 따온 '이어 주는 방송' 제목")
    anchor_from: Literal["watched", "today", "none"] = Field(
        default="none",
        description="watched = 그분이 본 방송, today = 오늘 편성의 다리 방송, none = 기본 이름",
    )
    why: str = Field(
        description="어르신께 보일 한 줄. 예 '요리와 여행 방송을 둘 다 자주 보셔서 하나로 모았어요'"
    )
    items: int = Field(description="오늘 합친 편성 칸 수")
    bridge: int = Field(description="그중 두 ZONE 이상에 걸친 방송 수")
    preview: list[ZoneMixPreview] = Field(description="오늘 합친 편성 앞 3칸")


class ZoneListResponse(BaseModel):
    senior_id: str
    zones: list[Zone] = Field(description="즐겨찾기 먼저, 그다음 만든 순")
    suggestion: ZoneTopicBody | None = Field(description="오늘의 ZONE 제안 (하루 1개, 없으면 null)")
    mix_suggestion: ZoneMixSuggestion | None = Field(
        default=None, description="두 취향을 합친 ZONE 제안 (하루 1개, 없으면 null, D105)"
    )


class ZoneMixRequest(BaseModel):
    key: str = Field(description="조합 열쇠, 예 'cooking+travel' 또는 'cooking+memory+travel'")
    name: str | None = Field(default=None, min_length=1, max_length=40, description="안 주면 제안 이름")
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="승인·거절한 날 (가상 날짜)")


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
