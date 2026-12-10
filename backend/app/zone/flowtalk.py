"""피그마 새 화면을 말로 여는 뜻 4개 (12/10 밤). 기존 9개 명령 분류(voice.py)는 건드리지 않고 그 앞에서 먼저 본다.

zone_make    "새 ZONE 만들어 줘" · "노래랑 드라마로 ZONE 만들어 줘"(query = 그 말)   → 말로 새 ZONE 만들기 (tv/make)
zone_list    "나의 ZONE 보여줘" · "ZONE 목록"                                        → ZONE 사이드 드로어
search       "가요무대 찾아 줘"(query = 가요무대)                                    → 오늘 편성표에서 찾기 (tv/search)
singer_like  "나훈아 좋아해" · "가수 ○○○ 좋아해" · "○○○ 팬이야"(query = 이름)       → 좋아하는 가수에 넣음 (공연 일정)
             "○○○ 이제 안 좋아해"(value off) → 뺌

원칙: 낱말이 또렷할 때만 잡는다. 찾기·가수는 기존 분류가 아무 뜻도 못 찾았을 때만 (기존 명령을 가로채지 않게).
가수 이름은 널리 알려진 이름 목록(SINGERS)에 있거나 '가수'·'팬'·'콘서트'라는 말이 같이 있을 때만, 목록 밖 이름은 되묻는다.
"""

import re
from dataclasses import dataclass

from . import voice, wish

INTENTS = ("zone_make", "zone_list", "search", "singer_like")
GROUP = {
    "zone_make": "내 편성 맞추기",
    "zone_list": "틀기·바꾸기",
    "search": "틀기·바꾸기",
    "singer_like": "내 편성 맞추기",
}
# 어르신들이 즐겨 찾는 널리 알려진 가수 이름 (일반 상식. 방송 내용이 아님). 여기 있으면 "○○○ 좋아해"만으로 알아들음
SINGERS = frozenset(
    [
        "나훈아",
        "남진",
        "이미자",
        "조용필",
        "임영웅",
        "송가인",
        "장윤정",
        "주현미",
        "설운도",
        "태진아",
        "송대관",
        "현철",
        "김연자",
        "심수봉",
        "패티김",
        "영탁",
        "이찬원",
        "정동원",
        "장민호",
        "김호중",
        "박서진",
        "양지은",
        "홍진영",
        "김용임",
        "하춘화",
        "최진희",
        "김수희",
        "혜은이",
        "이선희",
        "인순이",
        "이문세",
        "전영록",
        "노사연",
        "양희은",
        "송창식",
        "윤형주",
        "김세환",
        "조영남",
        "배호",
        "남인수",
        "김추자",
        "문주란",
        "박상철",
        "박현빈",
        "금잔디",
        "진해성",
        "안성훈",
        "박지현",
        "손태진",
        "김희재",
        "전유진",
        "김다현",
        "정서주",
        "오유진",
        "최백호",
        "김국환",
        "현숙",
        "김혜연",
        "서주경",
        "유지나",
        "조항조",
    ]
)
R_ZONE = r"(존|zone|방송국)"
R_MAKE = rf"{R_ZONE}(을|를|이|도|으로|로)?(하나|좀|새로|새로하나)*(만들|맹글|맨들|짜줘|짜주|추가해|추가하)|새(로운)?{R_ZONE}"
R_LIST = (
    rf"(나의|내|우리|만든)?{R_ZONE}(이|은|는|들)?(목록|전체|전부|다|리스트|모음)(을|를|좀)?(보여|보기|보자|볼래|알려|$)"
    rf"|^(나의|내|내가만든){R_ZONE}(좀)?(보여|보자|볼래|열어|$)"
)
R_FIND = r"^\s*(?P<q>.+?)\s*(을|를|좀|이|가)?\s*(좀\s*)?(찾아|검색)\s*(해)?\s*(줘|주세요|줄래|주라|봐|봐줘|봐라|보자|라|$)"
R_FIND_TAIL = r"\s*(이|가)?\s*(나오는|나온|하는|출연하는|출연한)\s*(거|것|방송|프로|프로그램)?\s*$"
R_FIND_NOT = r"리모컨|리모콘|안경|전화기|핸드폰|휴대폰|지갑|열쇠|사람|손주|손자|아들|딸|우리집|화장실|보청기|틀니|사진|파일|번호|주소|비밀번호"  # 방송이 아니라 물건·사람을 찾는 말
R_FIND_ONLY = r"^(내|우리|제)?(약|집|길|전화|돈|차|신발|옷|가방|모자)$"
R_NAME = r"(?P<n>[가-힣]{2,4}?)"
R_LIKING = r"(너무|참|제일|엄청|정말|진짜|많이)?\s*(좋아|팬|보고\s*싶|듣고\s*싶|가고\s*싶)"
R_SINGER_MARK = rf"가수\s*{R_NAME}\s*(을|를|이|가|의|는|은|도)?\s*(노래|공연|콘서트|무대)?\s*(를|을|가|이|도)?\s*{R_LIKING}"
R_SINGER_NOT = r"누가|누구|뭐야|뭐예요|이름|중에|어디|언제부터|몇살"  # 가수를 묻는 말 (좋아한다는 말이 아님)
NOT_NAMES = frozenset(
    [
        "노래",
        "가수",
        "트로트",
        "가요",
        "음악",
        "무대",
        "공연",
        "방송",
        "이런",
        "그런",
        "저런",
        "요즘",
        "옛날",
        "우리",
        "이거",
        "저거",
    ]
)
R_SINGER_FAN = rf"{R_NAME}\s*(의)?\s*(왕)?팬(이야|이에요|이여|입니다|이다|이거든|이지|임|$)"
R_SINGER_SHOW = rf"{R_NAME}\s*(의)?\s*(콘서트|공연|리사이틀|디너쇼)"
R_OFF = r"안\s*좋아|싫어|이제\s*안|빼\s*(줘|주|라)|지워"


@dataclass
class Hit:
    status: str  # do | confirm | cancel
    intent: str
    say: str
    query: str | None = None
    value: str | None = None


def _josa(word: str, a: str, b: str) -> str:
    """받침이 있으면 a, 없으면 b (을/를 · 이/가)."""
    c = ord(word[-1]) if word and "가" <= word[-1] <= "힣" else 0
    return a if c and (c - 0xAC00) % 28 else b


def _singer(text: str) -> tuple[str, bool] | None:
    """(이름, 또렷한가). 또렷 = 알려진 가수 이름이거나 '가수 ○○○' 라고 함."""
    t = text.strip()
    if re.search(R_SINGER_NOT, t):
        return None
    for name in sorted(
        SINGERS, key=len, reverse=True
    ):  # 알려진 이름이 말에 있고, 좋아함·팬·공연 말이 같이 있을 때
        if name in t.replace(" ", "") and re.search(r"좋아|팬|콘서트|공연|디너쇼|싫어|빼\s*(줘|주|라)", t):
            return name, True
    m = re.search(R_SINGER_MARK, t)
    if m and m.group("n") not in NOT_NAMES:
        return m.group("n"), True
    m = re.search(R_SINGER_FAN, t) or re.search(R_SINGER_SHOW, t)
    if m and m.group("n") not in NOT_NAMES and not wish.topics(m.group("n")):
        return m.group("n"), False
    return None


def say_singer(name: str, off: bool) -> str:
    if off:
        return f"알겠어요. ‘{name}’{_josa(name, '을', '를')} 좋아하는 가수에서 뺄게요."
    return f"‘{name}’{_josa(name, '을', '를')} 좋아하시는군요. 공연 소식이 있으면 챙겨 드릴게요."


def match(text: str, zones: list[voice.ZoneName], pending=None) -> Hit | None:
    """새 뜻이면 Hit, 아니면 None (기존 분류로 넘김). pending = 바로 앞 되물음 (intent·query·value 가 있는 것)."""
    if pending is not None and getattr(pending, "intent", None) in INTENTS:
        yn = voice.yes_no(text)
        if yn is True:
            q = pending.query or ""
            say = say_singer(q, pending.value == "off") if pending.intent == "singer_like" else ""
            return Hit("do", pending.intent, say, pending.query, pending.value)
        if yn is False:
            return Hit("cancel", pending.intent, "알겠어요. 그대로 둘게요.")
    if voice.is_noise(text):
        return None
    c = voice.compact(text)
    if re.search(R_MAKE, c):
        rest = re.sub(R_MAKE, "", c)
        if wish.topics(rest):
            return Hit("do", "zone_make", "말씀하신 방송으로 ZONE을 만들어 볼게요.", text.strip())
        return Hit("do", "zone_make", "어떤 방송을 보고 싶으신지 말씀해 주세요.")
    if re.search(R_LIST, c):
        return Hit("do", "zone_list", "나의 ZONE을 보여 드릴게요.")
    acts, _ = voice.classify(text, zones)
    if acts and not (len(acts) == 1 and acts[0].intent == "zone_like" and _singer(text)):
        return None  # 기존 명령이 먼저 ("나훈아 노래 좋아해"만 예외: 추억 ZONE 올리기보다 가수로)
    s = _singer(text)
    if s:
        name, clear = s
        off = bool(re.search(R_OFF, text))
        if clear:
            return Hit("do", "singer_like", say_singer(name, off), name, "off" if off else "on")
        return Hit(
            "confirm",
            "singer_like",
            f"가수 ‘{name}’ 말씀이세요? 좋아하는 가수에 넣어 둘까요?",
            name,
            "on",
        )
    m = re.match(R_FIND, text.strip())
    if m:
        q = re.sub(R_FIND_TAIL, "", m.group("q")).strip(" ,.?!")
        q = re.sub(r"^(혹시|좀|그|저기)\s+", "", q)
        cq = voice.compact(q)
        if len(cq) >= 2 and not re.search(R_FIND_NOT, cq) and not re.match(R_FIND_ONLY, cq):
            return Hit("do", "search", f"‘{q}’{_josa(q, '을', '를')} 오늘 편성표에서 찾아볼게요.", q)
    return None
