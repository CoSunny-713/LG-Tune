"""돈 안 드는 단계: 제목·채널 규칙으로 장르·태그 붙이기.

- '모름' = 장르 칸이 비었거나 뭉뚱그린 값(교양·기타). U+ 편성표의 장르 코드 12 는 뉴스·강의·종교·주식을 한 값으로 줘서
  수집기가 교양으로 넣는다 → 엔진엔 정보가 없는 것과 같다. 모름인 방송만 장르를 바꾸고, 아는 장르는 그대로 둔다.
- 태그(여행·요리·운동 …)는 ZONE 이 쓰는 값이라 장르를 아는 방송에도 붙인다.
- 채널 규칙은 채널 이름만으로 분명한 것만 적는다 (모르는 채널은 안 적음 → LLM 단계로 넘어감).
"""

from dataclasses import dataclass

from ..epg_snapshot.classify import GLOBAL_RULES, Rule

UNKNOWN_GENRES = ("", "교양", "기타", "정보")

# 엔진이 아는 장르·태그 (LLM 답도 이 안에서만 받는다). 표준 장르(data/sample/genre_map.json) + 스냅샷이 따로 두는 것 + 교육
GENRES = (
    "뉴스",
    "시사",
    "드라마",
    "사극",
    "예능",
    "트로트",
    "교양",
    "다큐",
    "건강",
    "요리",
    "스포츠",
    "영화",
    "취미",
    "어린이",
    "교육",
    "클래식",
    "국악",
    "종교",
)
TAGS = ("여행", "자연·동물", "요리", "운동", "가요", "클래식", "국악", "경제", "외국어")

# 제목 규칙 (스냅샷 규칙보다 먼저). 여러 채널이 돌려 트는 프로그램·제목만으로 분명한 것
TITLE_RULES: list[Rule] = [
    (("수능", "만점왕", "올림포스", "교과서 진도", "강좌", "중학영어", "매일 10분 영어"), "교육", ()),
    (("주식", "종목", "증시", "투자", "상한가", "재테크", "마켓"), "시사", ("경제",)),
    (("요가", "홈트레이닝", "바디핏", "체조", "스트레칭"), "건강", ("운동",)),
    (("오지:객", "오지객", "트립 인 코리아", "둘레길", "유람기", "세계 도시를 걷다"), "다큐", ("여행",)),
    (
        ("인간극장", "사노라면", "코리아 헌터", "코리아헌터", "아시아 헌터", "아시아헌터", "극한 직업"),
        "다큐",
        (),
    ),
    (("클래식",), "클래식", ()),
]

_교육 = ("교육", ())
_외국뉴스 = ("뉴스", ("외국어",))
_경제 = ("시사", ("경제",))
_자연 = ("다큐", ("자연·동물",))
_클래식 = ("클래식", ())

# 채널 규칙: 그 채널의 '모름' 방송에 주는 기본값 (채널 이름 = channels.name)
CHANNEL_RULES: dict[str, tuple[str, tuple[str, ...]]] = {
    **dict.fromkeys(("EBS English", "EBS+1", "EBS+2", "EBS2", "방송대학TV"), _교육),
    **dict.fromkeys(("CGTN", "BBC News", "CNN International", "CNN US", "블룸버그", "CNBC"), _외국뉴스),
    **dict.fromkeys(
        (
            "연합뉴스경제TV",
            "서울경제TV",
            "토마토TV",
            "팍스경제TV",
            "MTN 머니투데이방송",
            "한국경제TV",
            "이데일리TV",
            "매일경제TV",
            "딜사이트 경제TV",
            "SBS Biz",
        ),
        _경제,
    ),
    **dict.fromkeys(("BBC Earth", "LOVE NATURE", "Animal Planet"), _자연),
    **dict.fromkeys(("디스커버리", "히스토리", "YTN사이언스"), ("다큐", ())),
    **dict.fromkeys(("토마토클래식", "ORFEO", "한경arteTV"), _클래식),
}


@dataclass(frozen=True)
class Guess:
    genre: str
    tags: tuple[str, ...]
    basis: str  # rule_title | rule_channel
    detail: str  # 걸린 키워드·채널


def by_title(title: str) -> Guess | None:
    for keys, genre, tags in (*TITLE_RULES, *GLOBAL_RULES):
        hit = next((k for k in keys if k in title), None)
        if hit:
            return Guess(genre, tags, "rule_title", hit)
    return None


def by_channel(channels: list[str]) -> Guess | None:
    """그 프로그램이 나오는 채널이 전부 같은 규칙일 때만 (여러 채널이 돌려 트는 프로그램엔 안 씀)."""
    found = {CHANNEL_RULES.get(c) for c in channels}
    if len(found) != 1 or None in found:
        return None
    genre, tags = found.pop()
    return Guess(genre, tags, "rule_channel", channels[0])


def is_unknown(genre: str | None) -> bool:
    return (genre or "") in UNKNOWN_GENRES
