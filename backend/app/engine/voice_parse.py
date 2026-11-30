"""음성 명령 해석 (설계/음성_기억_설계.md 3·4절, 결정 D74).

말(음성 인식 결과 문장) → Intent 하나. 기본은 규칙 해석(네트워크 없음 = fake 구현).
LLM 은 규칙이 '잡담'으로 본 말에만 한 번 더 물어보는 보조 (llm_classify, 실패·시간 초과면 규칙 결과 그대로).

| kind | 예 | 하는 일 |
| exclude | "이거 이제 안 볼래" · "트로트 이제 안 볼래" | 앞으로 빼기 (확인 질문) |
| pin | "이거 매일 챙겨 줘" | 항상 넣기 (확인 질문) |
| skip_today | "다른 거 틀어 줘" | 지금 방송 오늘만 빼기 |
| rest_day | "오늘은 그만 볼래" | 지금부터 오늘 하루표 비움 |
| undo | "방금 거 취소" | 마지막 규칙·메모 끄기 |
| change_channel | "KBS 틀어 줘" · "9번 틀어 줘" | 채널 이동 (하루표 안 바뀜) + 전환 명령 (D79) |
| play | "가요무대 틀어 줘" · "트로트 틀어 줘" | 제목·장르로 찾아 전환 명령 (D79) |
| back | "원래대로" · "아까 채널로" | 마이모드가 바꾼 채널 되돌리기 = 헬프 (D79) |
| answer | (전환 물음 뒤) "응" · "나중에" · "안 볼래" | parse_answer — 그 칸 수락·다음에·됐다 (D79) |
| prefer | "아침엔 뉴스 보고 싶어" | 시간대 장르 규칙 (D70) |
| memo | "나 요리 좋아해" · "12시 반에 약 먹어" · "딸 이름은 지은이야" | 기억(메모)만, 하루표 직접 안 바뀜 |
| question | "지금 뭐 해?" · "우리 딸 이름이 뭐였지?" | 답하기 (근거 없으면 말 안 함) |
| sound | "대사가 잘 안 들려" · "소리 키워 줘" · "이전 설정으로 되돌려 줘" | 소리 명령 (D82, slots.op = clarity·up·down·restore) |
| chat | 그 외 | 대화 원문만 30일 보관, 기억 안 함 |

context (D82): 'schedule_change'(편성 변경 버튼 뒤) 면 "아침에 뉴스"·"드라마 넣어 줘" 같은 짧은 말도 편성 바꾸는 말로,
'ask'(도우미 직접 질문) 면 명령이 아닌 말을 질문으로 봄. 보통 해석 결과가 잡담일 때만 바뀜 (다른 명령은 그대로).
"""

import asyncio
import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from ..models.sample import SAMPLE_DIR

# 시간대 말 → (시작, 끝) HH:MM. 끝 미포함, 00:00 은 다음 날 자정
TIME_WORDS: dict[str, tuple[str, str]] = {
    "새벽": ("04:00", "06:00"),
    "아침": ("06:00", "09:00"),
    "오전": ("09:00", "12:00"),
    "점심": ("11:00", "14:00"),
    "낮": ("11:00", "14:00"),
    "오후": ("14:00", "18:00"),
    "저녁": ("18:00", "21:00"),
    "밤": ("21:00", "00:00"),
}
# 말에 쓰기엔 너무 흔하거나 영어인 동의어는 장르로 안 봄
_SKIP_SYNONYMS = {
    "정보",
    "생활",
    "쇼",
    "news",
    "drama",
    "movie",
    "sports",
    "documentary",
    "경제",
    "강연",
    "극장",
    "레저",
}
_EXTRA_GENRES = {
    "여행": "여행",
    "운동": "운동",
    "가요": "가요",
    "클래식": "클래식",
    "국악": "국악",
    "자연": "자연·동물",
    "동물": "자연·동물",
}
CHANNEL_WORDS = [  # (말, 채널 id) — 긴 말 먼저
    ("케이비에스2", "KBS2"), ("kbs2", "KBS2"), ("케이비에스1", "KBS1"), ("kbs1", "KBS1"),
    ("케이비에스", "KBS1"), ("kbs", "KBS1"), ("엠비씨", "MBC"), ("mbc", "MBC"), ("에스비에스", "SBS"),
    ("sbs", "SBS"), ("이비에스", "EBS1"), ("ebs", "EBS1"), ("티비조선", "TVC"), ("tv조선", "TVC"),
]  # fmt: skip
HEALTH_WORDS = (  # 민감정보(건강): 대화 원문에서도 가림 (설계 10-3)
    "고혈압", "저혈압", "혈압", "당뇨", "치매", "관절염", "관절", "골다공증", "심장", "뇌졸중", "중풍",
    "우울증", "파킨슨", "디스크", "갑상선", "콜레스테롤", "암 ",
)  # fmt: skip
RELATIONS = (
    "딸",
    "아들",
    "손주",
    "손녀",
    "손자",
    "며느리",
    "사위",
    "남편",
    "아내",
    "영감",
    "할멈",
    "언니",
    "동생",
    "형",
)
_PHONE = re.compile(r"\d{2,3}[- ]?\d{3,4}[- ]?\d{4}")


@dataclass
class Intent:
    kind: str
    genre: str = ""  # exclude(장르)·prefer·memo(taste)
    from_time: str = ""  # prefer
    to_time: str = ""
    channel_id: str = ""  # change_channel (이름으로)
    channel_number: int | None = None  # change_channel (번호로)
    this: bool = False  # "이거" — 지금 보는 방송이 대상
    query: str = ""  # play — 제목을 찾을 말 ("틀어 줘" 같은 꼬리 뺀 것)
    memo_kind: str = ""  # taste | routine | person
    slots: dict[str, Any] = field(default_factory=dict)


@cache
def genre_words() -> list[tuple[str, str]]:
    """(말, 표준 장르) — 공통 장르 사전(data/sample/genre_map.json) 재사용. 긴 말 먼저."""
    data = json.loads((Path(SAMPLE_DIR) / "genre_map.json").read_text(encoding="utf-8"))["genres"]
    out = {g: g for g in data}
    for g, v in data.items():
        for s in v.get("synonyms", []):
            if s not in _SKIP_SYNONYMS and "/" not in s:
                out.setdefault(s, g)
    out.update(_EXTRA_GENRES)
    return sorted(out.items(), key=lambda kv: -len(kv[0]))


def mask(text: str) -> tuple[str, bool]:
    """건강 단어·전화번호를 가린다. (가린 문장, 가렸나)"""
    out = _PHONE.sub("[번호]", text)
    for w in HEALTH_WORDS:
        out = out.replace(w.strip(), "[건강]")
    return out, out != text


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _has(t: str, *words: str) -> bool:
    return any(w in t for w in words)


def _genre(t: str) -> str:
    for w, g in genre_words():
        if w in t:
            return g
    return ""


def _clock(t: str) -> tuple[str, str] | None:
    """'7시', '7시 반', '오후 3시', '12시 반' → (시작, 한 시간 뒤)."""
    m = re.search(r"(오전|오후|저녁|밤|아침|새벽)?\s*(\d{1,2})\s*시\s*(반|(\d{1,2})\s*분)?", t)
    if not m:
        return None
    h = int(m.group(2))
    mi = 30 if m.group(3) == "반" else int(m.group(4) or 0)
    if m.group(1) in ("오후", "저녁", "밤") and h < 12:
        h += 12
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    end = (h + 1) % 24
    return f"{h:02d}:{mi:02d}", f"{end:02d}:{mi:02d}"


def _window(t: str) -> tuple[str, str] | None:
    c = _clock(t)
    if c:
        return c
    for w, span in TIME_WORDS.items():
        if w in t:
            return span
    return None


def _channel(t: str) -> tuple[str, int | None] | None:
    m = re.search(r"(\d{1,3})\s*번", t)
    if m:
        return "", int(m.group(1))
    compact = t.replace(" ", "")
    for w, ch in CHANNEL_WORDS:
        if w in compact:
            return ch, None
    return None


def parse(text: str, context: str | None = None) -> Intent:
    """규칙 해석 + 화면 문맥. 보통 해석이 잡담(또는 '순서 바꿔 줘' 같은 엉뚱한 틀어 줘)일 때만 문맥으로 다시 봄."""
    it = _parse(text)
    t = _norm(text)
    if context == "ask" and it.kind == "chat":
        return Intent("question")
    if context == "schedule_change":
        if it.kind == "play" and it.query in _NOT_TITLES:
            return Intent("chat", slots={"help": True})
        if it.kind == "chat":
            genre, win = _genre(t), _window(t)
            if genre and win:
                return Intent("prefer", genre=genre, from_time=win[0], to_time=win[1])
            if _has(t, "넣어", "추가"):
                q = re.sub(r"\s*(좀|도|을|를)?\s*(더|많이)?\s*(넣어|추가).*$", "", t).strip()
                if genre:  # 언제 넣을지 모르면 지금 채널을 돌리지 않고 되물음 ("저녁엔 드라마" 로 다시)
                    return Intent("chat", slots={"help": True, "ask_when": genre})
                if len(q) >= 2:
                    return Intent("play", query=q)
            return Intent("chat", slots={"help": True})
    return it


_NOT_TITLES = (
    "순서",
    "편성",
    "편성표",
    "하루표",
    "시간",
    "시간표",
)  # '편성 변경' 뒤 "순서 바꿔 줘" 는 제목이 아님
_SOUND_WORDS = ("소리", "볼륨", "음량")


def _sound(t: str) -> Intent | None:
    """소리 말 (D82). '되돌려'·'원래대로' 가 들어가도 소리 얘기면 소리 되돌리기 (취소·채널 되돌리기보다 먼저 봄)."""
    op = ""
    if _has(t, "이전 설정", "전 설정", "설정 되돌", "설정 원래") or (
        _has(t, *_SOUND_WORDS) and _has(t, "원래", "되돌")
    ):
        op = "restore"
    elif _has(t, "시끄러") or (_has(t, *_SOUND_WORDS) and _has(t, "줄여", "작게", "내려", "낮춰", "낮게")):
        op = "down"
    elif _has(t, *_SOUND_WORDS) and _has(t, "키워", "크게", "올려", "높여", "높게"):
        op = "up"
    elif _has(t, "안 들려", "안들려", "안 들리", "안들리", "못 알아듣", "뭐라는지", "웅얼", "또렷"):
        op = "clarity"
    return Intent("sound", slots={"op": op}) if op else None


_ZONE_WORD = re.compile(r"(zone|(?<![가-힣])존|[가-힣]{2,}존(?![가-힣]))")
_ZONE_GO = ("틀어", "켜", "보여", "가 줘", "가줘", "가자", "열어", "이동", "으로", "바꿔", "넘겨", "넘어")


def _zone_move(t: str) -> Intent | None:
    """ZONE 이동 말 (D85): '다음 존'·'이전 ZONE'·'여행 ZONE 틀어 줘'. 어느 ZONE 인지는 총괄(agents/main_agent.move)이 정함.
    'ZONE 에 뭐 있어?' 같은 질문은 여기 안 걸림."""
    if not _ZONE_WORD.search(t) or _is_question(t):
        return None
    if _has(t, "다음", "뒤"):
        return Intent("zone", slots={"dir": "next"})
    if _has(t, "이전", "앞", "전 "):
        return Intent("zone", slots={"dir": "prev"})
    return Intent("zone", slots={"dir": None}) if _has(t, *_ZONE_GO) else None


def _parse(text: str) -> Intent:
    """규칙 해석. 순서가 곧 우선순위 (소리 → 취소 → 그만 → 다른 거 → 안 볼래 → 챙겨 → 채널 → 질문 → 시간대 장르 → 메모 → 잡담)."""
    t = _norm(text)
    snd = _sound(t)
    if snd:
        return snd
    if _has(t, "취소", "되돌려", "없던 걸로", "없던 일로"):
        return Intent("undo")
    zone = _zone_move(t)
    if zone:
        return zone
    if _has(t, *SAVE_WORDS):  # 찜 (D84). "찜한 거 뭐 있어?" 는 여기 안 걸리고 질문으로 감
        return Intent("save")
    if _has(t, "그만 볼래", "그만볼래", "그만 볼게", "그만 보자", "그만 봐야", "이제 잘래", "이제 잘게"):
        return Intent("rest_day")
    if _has(
        t,
        "다른 거",
        "다른거",
        "딴 거",
        "딴거",
        "다른 걸",
        "다른 방송",
        "이거 말고",
        "이건 말고",
        "이거말고",
        "넘겨",
        "넘어가",
        "건너뛰",
    ):
        return Intent("skip_today", this=True)
    if _has(t, "다음 거", "다음거", "다음 걸", "다음 방송", "다음 프로") and _has(t, *PLAY_VERBS):
        return Intent("skip_today", this=True)  # "다음 거 틀어 줘" = 지금 칸 넘기고 다음으로 (D79)
    if _has(t, *BACK_WORDS):
        return Intent("back")
    genre = _genre(t)
    if _has(t, "안 볼래", "안볼래", "안 볼게", "보기 싫", "빼 줘", "빼줘", "안 나오게", "안 보여"):
        return Intent("exclude", genre=genre, this=not genre)
    if _has(t, "챙겨", "매일 보여", "꼭 넣어", "매일 넣어"):
        if genre and not _has(t, "이거", "이 방송", "이 프로"):
            win = _window(t)
            if win:
                return Intent("prefer", genre=genre, from_time=win[0], to_time=win[1])
            return Intent("memo", genre=genre, memo_kind="taste", slots={"genre": genre, "like": True})
        return Intent("pin", this=True)
    ch = _channel(t)
    if ch and _has(t, "틀어", "돌려", "켜", "바꿔", "보여", "보자"):
        return Intent("change_channel", channel_id=ch[0], channel_number=ch[1])
    if _has(t, *PLAY_VERBS) and not _window(t) and not _is_question(t):
        q = _play_query(t)
        if q or genre:
            return Intent("play", genre=genre, query=q)
    if _is_question(t):
        return Intent("question")
    win = _window(t)
    if (
        genre
        and win
        and _has(
            t, "보고 싶", "보고싶", "볼래", "보여 줘", "보여줘", "틀어", "봐야", "보자", "보면", "좋", "엔 "
        )
    ):
        return Intent("prefer", genre=genre, from_time=win[0], to_time=win[1])
    routine = _routine(t)
    if routine:
        return routine
    person = _person(t)
    if person:
        return person
    if genre and _has(t, "좋아", "좋더라", "재밌", "재미있"):
        return Intent("memo", genre=genre, memo_kind="taste", slots={"genre": genre, "like": True})
    if genre and _has(t, "싫어", "싫더라", "재미없", "지겨"):
        return Intent("memo", genre=genre, memo_kind="taste", slots={"genre": genre, "like": False})
    m = re.search(
        r"([가-힣]{2,4})\s*(씨|님)?\s*(노래|나오는 거|나오는 것|나오는 방송)?\s*(를|을|이|가)?\s*(정말 |참 |너무 )?좋아",
        t,
    )
    if m and m.group(1) not in ("그거", "이거", "저거", "나는", "제가", "내가", "정말", "너무"):
        return Intent("memo", memo_kind="taste", slots={"cast": m.group(1), "like": True})
    return Intent("chat")


SAVE_WORDS = ("찜해", "찜 해", "찜할", "저장해", "저장 해", "담아 줘", "담아줘", "담아 둬", "담아둬")
PLAY_VERBS = ("틀어", "켜 줘", "켜줘", "보여 줘", "보여줘", "보고 싶", "보고싶", "볼래", "보자", "바꿔")
BACK_WORDS = (
    "원래대로",
    "원래 채널",
    "원래 보던",
    "아까 채널",
    "아까 보던",
    "전 채널",
    "이전 채널",
    "돌아가",
)
_PLAY_TAIL = re.compile(
    r"\s*(좀|지금|당장|어서)?\s*(을|를|이|가|으로|로)?\s*"
    r"(틀어|켜|보여|보고 ?싶|볼래|보자|바꿔).*$"
)


def _is_question(t: str) -> bool:
    return t.endswith("?") or _has(
        t,
        "뭐",
        "언제",
        "몇 시",
        "몇시",
        "무슨",
        "어디",
        "누구",
        "했지",
        "했더라",
        "였지",
        "였더라",
        "알려",
        "남았",
        "멀었",
        "몇 번",
        "몇번",
        "누가 나",
    )


def _play_query(t: str) -> str:
    """'가요무대 좀 틀어 줘' → '가요무대'. 앞의 '그', '그거' 같은 말도 뗌."""
    q = _PLAY_TAIL.sub("", t).strip(" .,!~")
    q = re.sub(r"^(그거|이거|저거|그|저|나)\s+", "", q)
    q = re.sub(r"(을|를)$", "", q).strip()
    return "" if q in ("", "그거", "이거", "저거", "티비", "tv", "테레비") else q


_ANSWER_KEEP = ("이제", "앞으로", "다시는", "매일")  # 이 말이 있으면 대답이 아니라 규칙 명령 (exclude·pin)
_ANSWER_WORDS = (  # (대답, 말) — 순서 = 우선순위 ("안 볼래" 가 "볼래" 보다 먼저)
    ("later", ("나중에", "이따", "다음에", "있다가")),
    (
        "no",
        (
            "안 볼래",
            "안볼래",
            "안 봐",
            "안봐",
            "싫어",
            "싫다",
            "됐어",
            "됐다",
            "아니",
            "그냥 둬",
            "그대로",
            "괜찮아",
        ),
    ),
    (
        "yes",
        (
            "응",
            "어 ",
            "그래",
            "네",
            "예",
            "좋아",
            "좋지",
            "틀어",
            "바꿔",
            "볼래",
            "보자",
            "오케이",
            "알았어",
            "그럼",
        ),
    ),
)


def parse_answer(text: str) -> str | None:
    """전환 물음 뒤 대답 → yes | later | no. 규칙 명령('이제 안 볼래')이나 알 수 없는 말이면 None (보통 해석으로)."""
    t = _norm(text) + " "
    if _has(t, *_ANSWER_KEEP) or _channel(t):
        return None
    for ans, words in _ANSWER_WORDS:
        if _has(t, *words):
            return ans
    return None


def _routine(t: str) -> Intent | None:
    """'12시 반에 약 먹어' · '6시에 저녁 먹어' · '10시에 자' → 시간만 기억 (약 이름·병명은 저장 안 함)."""
    c = _clock(t)
    if not c:
        return None
    what = ""
    if "약" in t:
        what = "약"
    elif _has(t, "밥", "식사", "먹어", "먹는다", "먹지", "먹을"):
        what = "식사"
    elif _has(t, "자 ", "잠", "잔다", "자요", "자지", "잘게", "주무") or t.rstrip(".!~ ").endswith("자"):
        what = "잠"
    if not what:
        return None
    hh, mm = map(int, c[0].split(":"))
    if what == "잠" and 7 <= hh < 12 and not _has(t, "오전", "아침"):
        hh += 12  # "10시에 자" = 밤 10시
    return Intent("memo", memo_kind="routine", slots={"time": f"{hh:02d}:{mm:02d}", "what": what})


def _person(t: str) -> Intent | None:
    """'딸 이름은 지은이야' → 이름·관계만 (연락처·주소 X)."""
    for rel in RELATIONS:
        pat = rf"{rel}\s*이름(은|이)\s*([가-힣]{{1,4}}?)(이야|야|이에요|예요|입니다|이라고|라고|이고)?$"
        m = re.search(pat, t.rstrip(".!~ "))
        if m:
            return Intent("memo", memo_kind="person", slots={"relation": rel, "name": m.group(2)})
    return None


# ── LLM 보조 (규칙이 잡담으로 본 말만) ──

LLM_SYSTEM = (
    "너는 시니어 TV 음성 명령 분류기다. 사용자 말을 아래 JSON 하나로만 답한다. 다른 글자 금지.\n"
    '{"kind": "exclude|pin|skip_today|rest_day|undo|change_channel|prefer|memo|question|chat", '
    '"genre": "", "from_time": "HH:MM", "to_time": "HH:MM"}\n'
    "확실하지 않으면 chat."
)
_KINDS = {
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
}


def llm_classify(text: str, llm: Any, timeout_s: float) -> Intent | None:
    """LLM 에 한 번 물어 Intent. 실패·시간 초과·이상한 답이면 None (규칙 결과를 그대로 씀).
    메모·채널은 LLM 결과로 만들지 않음 (근거 없는 기억 방지) → question·prefer·rest_day 같은 단순한 것만 받음."""
    from ..llm.base import Message

    async def ask() -> str:
        return await asyncio.wait_for(llm.reply(LLM_SYSTEM, [Message("user", text)]), timeout_s)

    try:
        raw = asyncio.run(ask())
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except Exception:  # noqa: BLE001 — 어떤 실패든 규칙 결과로 돌아감
        return None
    kind = data.get("kind")
    if kind not in _KINDS or kind in ("memo", "change_channel", "chat"):
        return None
    genre = data.get("genre") or ""
    if kind == "prefer":
        a, b = data.get("from_time", ""), data.get("to_time", "")
        ok = re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", a or "") and re.fullmatch(
            r"([01]\d|2[0-3]):[0-5]\d", b or ""
        )
        if not (genre and ok and a != b):
            return None
        return Intent("prefer", genre=genre, from_time=a, to_time=b)
    if kind == "exclude":
        return Intent("exclude", genre=genre, this=not genre)
    return Intent(kind, this=kind in ("pin", "skip_today"))
