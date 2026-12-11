"""테마 ZONE 과 방송 주제 표시.

테마 = 모두에게 같은 방송국 틀. 안의 방송·순서는 사람마다 다름 (팀 v2 개인 점수).
12/10 사용자: 기본 장르 5개를 앞에 내세움 = 음식 '금강산도 식후경' · 여행 '리모컨 들고 세계 일주' · 추억 '추억의 테레비 극장' ·
배움 '어디 나도 한번 해볼까!' · 동물 '말은 못 해도 다 아는 녀석들' (이름·아래 줄 = 사용자 표).
사랑 '내가 중매 서고 싶네' 는 같은 날 오후 숨김 ZONE 으로 (featured=False, 기능 카드 없음 · 방송 내용은 물어보면 features/ask 가 찾음).
12/9 사용자: 시니어가 보는 장르는 전부 ZONE 으로 만들어 두고(뉴스·드라마·예능·스포츠·운동, 12/9 오후 동물), 앞에는 기본 4개 + 그분이 고르거나
즐겨 보는 것만 띄움. 나머지는 숨겨 두었다가 말하거나(“뉴스 틀어줘”) 'ZONE 더 보기'에서 고르면 바로 나옴 (featured=False).
어린이 방송은 만들지 않음 (시니어 서비스).
방송이 어느 테마에 드나 = 장르 OR 제목 낱말 OR 프로그램 이름 목록(tags.json) 중 하나라도.
- 제목 낱말 규칙은 팀 ZONE 설계안(backend/docs/zone_engine_design.md §2) 초안과 같은 낱말에서 시작
- 추억은 장르·낱말로 못 가려서(개그콘서트·금융시장 같은 오탐) 프로그램 이름 목록이 주력
- 프로그램 이름 목록(tags.json)은 12/1~5 U+ 수집본의 실제 프로그램 82개, AI 초안(사람 확인 전)
- 읽을 때만 붙인다: programs 표를 안 고침
"""

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engine.genres import genres_of  # 팀 엔진 (읽기만)


@dataclass(frozen=True)
class Theme:
    key: str  # ref = "theme:<key>" (팀 설계안 §5 의 zone_settings.ref 모양)
    name: str
    sub: str  # 화면 타일 아래 줄
    genres: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()  # 제목에 이 낱말이 있으면 (띄어쓰기 무시)
    facets: tuple[str, ...] = ()  # 세부 주제 (tags.json · 장르 이름과 같은 글자)
    mixable: bool = False  # 취향 조합 ZONE 재료 (12/8 사용자: 요리+추억+여행, 밤: 배움도 — 이름표 copy.json)
    short: str = ""  # 짧은 말 (조합 ZONE 아래 줄 '요리 + 추억 + 여행', 이유 한 줄)
    extra: dict = field(default_factory=dict)
    not_genres: tuple[str, ...] = ()  # 이 장르가 붙은 방송은 빼기 (요가·체조 = 건강+운동 → 운동 ZONE 으로만)
    featured: bool = (
        True  # 기본으로 앞에 띄움. False 면 숨겨 두고 즐겨 보거나 고르거나 말하면 나옴 (service.visibility)
    )
    not_keywords: tuple[str, ...] = ()  # 제목에 이 말이 있으면 빼기 (낱말이 우연히 겹치는 것)
    not_channels: tuple[str, ...] = ()  # 이 채널 방송은 빼기 (channel_id = 채널 이름)
    not_events: tuple[str, ...] = ()  # 스포츠 장르이면서 제목에 이 말(대회 이름)이 있으면 빼기
    sports_words: tuple[str, ...] = ()  # 있으면: 스포츠 장르는 제목에 이 말이 있을 때만 (트레킹·낚시 …)


# 12/8 밤 사용자 기준: 감성 ZONE 이름 + 추천 4개(콘텐츠 범위 · 주요 개인화 데이터 표). 순서 = 그 표 순서.
# 트로트 ZONE 은 '추억·음악·드라마' 에 합침. 생활운동·여가('오늘도 가볍게 움직여볼까?'), 스포츠·팬덤('우리 팀 응원하는 날')은
# 12/9 에 뉴스·드라마·예능과 함께 숨겨 두는 ZONE 으로 만듦 (아래).
THEMES: tuple[Theme, ...] = (
    Theme(
        "food",
        "금강산도 식후경 ZONE",
        "요리 · 맛집 · 음식 여행",
        genres=("요리",),
        not_genres=("스포츠",),  # 12/10: 후원사 이름의 '미식' 때문에 당구 대회가 들어오던 것
        not_keywords=("성공레시피",),  # 12/11: 창업 정보 방송 '찾아라 성공레시피' (요리 아님)
        keywords=("요리", "밥상", "집밥", "맛집", "먹방", "레시피", "셰프", "반찬", "백반", "식탁", "미식"),
        facets=("집밥", "맛집", "향토음식", "시장"),
        mixable=True,
        short="요리",
        extra={"personal": "선호 음식 · 요리 방식 · 지역 · 출연자"},
    ),
    Theme(
        "travel",
        "리모컨 들고 세계 일주 ZONE",
        "여행 · 자연 · 지역 이야기",
        genres=("여행",),
        keywords=(
            "여행",
            "기행",
            "트레킹",
            "캠핑",
            "명소",
            "오지",
            "탐방",
            "한바퀴",
            "역사",
            "고장",
            "마을",
            "동네",
            "풍경",
            "유산",
        ),
        facets=("국내여행", "해외여행", "문화유산"),
        # 12/10: '풍경·마을'이 든 음악 프로그램·드라마, 시사가 들어오던 것
        not_genres=("드라마", "트로트", "시사"),
        not_events=("대회", "결승", "챔피언", "리그", "컵"),  # 트레킹·낚시는 남김
        sports_words=(
            "여행",
            "트레킹",
            "트래블",
            "캠핑",
            "기행",
            "낚시",
            "등산",
            "산행",
            "걷기",
            "탐방",
            "오지",
        ),
        mixable=True,
        short="여행",
        extra={"personal": "선호 지역 · 여행 방식 · 관심 주제"},
    ),
    Theme(
        "memory",
        "추억의 테레비 극장 ZONE",
        "그 시절 노래 · 드라마 · 예능",
        genres=("트로트", "가요"),
        keywords=("추억", "그시절", "복고", "7080", "고전", "명작", "레트로", "트로트", "가요", "노래"),
        facets=("옛드라마", "옛가요", "옛이야기", "트로트"),
        # 12/10: 클래식 전문 채널이 음악 장르(=트로트)로 묶여 추억의 3분의 1을 차지하던 것
        not_channels=("한경arteTV", "토마토클래식", "STINGRAY cmusic", "ORFEO"),
        not_keywords=("누가누가잘하나",),  # 어린이 노래 대회
        mixable=True,
        short="추억",
        extra={"personal": "선호 시대 · 가수 · 배우 · 프로그램"},
    ),
    Theme(
        "culture",
        "어디 나도 한번 해볼까! ZONE",
        "교양 · 원예 · 취미 · 문화예술",
        genres=("취미", "건강", "클래식", "국악", "오페라"),
        keywords=(
            "원예",
            "정원",
            "텃밭",
            "화초",
            "취미",
            "공예",
            "서예",
            "그림",
            "미술",
            "배우기",
            "강좌",
            "지혜",
            "건강",
            "음악회",
            "박물관",
        ),
        facets=("취미", "건강", "클래식", "국악"),
        # 12/9: 요가·체조는 '오늘도 가볍게 움직여볼까?' ZONE 몫 (건강+운동 장르가 함께 붙어 옴). 12/10: 시사
        # 12/10: 트로트·가요 프로그램('건강' 이 든 노래 방송)·게임(e스포츠)도 배움이 아님
        not_genres=("운동", "시사", "트로트", "가요", "게임"),
        # e스포츠는 장르가 '취미' 로 와서 채널·낱말로도 거름
        not_channels=("OGN",),
        not_keywords=(
            "국정원",
            "스타크래프트",
            "스타리그",
            "프로리그2012",
            "스타프로리그",
            "e스포츠",
            "LCK",
        ),  # '국정원' 속 '정원'
        mixable=True,
        short="배움",
        extra={"personal": "학습 · 취미 관심사"},
    ),
    # ── 12/9: 숨겨 두는 ZONE (featured=False). 이름은 사용자 표(운동·응원) + AI 초안(뉴스·드라마·예능) ──
    Theme(
        "news",
        "밤새 별일 없었나? ZONE",
        "뉴스 · 시사 · 세상 소식",
        genres=("뉴스", "시사"),
        keywords=("뉴스", "시사", "토론", "브리핑", "특파원", "news"),
        facets=("뉴스", "시사"),
        short="뉴스",  # 그날그날 바뀌는 방송이라 조합 재료로 안 씀
        extra={"personal": "선호 채널 · 시간대 · 관심 소식"},
        featured=False,
    ),
    Theme(
        "drama",
        "오늘도 출생의 비밀 ZONE",
        "요즘 드라마 · 연속극 · 사극",
        genres=("드라마", "사극"),
        keywords=("드라마", "연속극", "일일극", "주말극", "사극", "시트콤"),
        facets=("드라마", "사극"),
        mixable=True,
        short="드라마",
        extra={"personal": "보던 드라마 · 배우 · 시대"},
        featured=False,
    ),
    Theme(
        "variety",
        "배꼽 도둑 ZONE",
        "예능 · 토크쇼 · 웃음",
        genres=("예능",),
        keywords=("예능", "토크쇼", "코미디", "개그", "버라이어티"),
        facets=("예능",),
        mixable=True,
        short="예능",
        extra={"personal": "좋아하는 출연자 · 프로그램"},
        featured=False,
    ),
    Theme(
        "sports",
        "우리 팀 응원하는 날 ZONE",
        "야구 · 축구 · 배구 · 농구 · 경기 소식",
        # '경기'(경기도)·'중계'(문화가중계)는 오탐이 많아 제목 낱말에서 뺌 — 장르가 주력
        genres=("스포츠", "야구", "축구", "배구", "농구"),
        keywords=(
            "스포츠",
            "스포타임",
            "리그",
            "야구",
            "축구",
            "배구",
            "농구",
            "골프",
            "씨름",
            "월드컵",
            "올림픽",
            "아시안게임",
        ),
        facets=("야구", "축구", "배구", "농구"),
        mixable=True,
        short="응원",
        extra={"personal": "응원하는 팀 · 종목 · 선수"},
        featured=False,
    ),
    Theme(
        "exercise",
        "오늘도 가볍게 움직여볼까? ZONE",
        "체조 · 요가 · 걷기 · 생활 운동",
        genres=("운동",),
        keywords=(
            "체조",
            "스트레칭",
            "걷기",
            "필라테스",
            "홈트",
            "맨손",
        ),  # '요가'는 '가요가 좋다' 오탐 → 장르로
        facets=("운동",),
        mixable=True,
        short="운동",
        extra={"personal": "운동 강도 · 시간대 · 관심 운동"},
        featured=False,
    ),
    # 12/9 사용자 "동물 관련도 많이 보잖아": TV 동물농장 같은 동물 방송 → ZONE. 12/10 기본 6개로 앞에 띄움, 이름 '말은 못 해도 다 아는 녀석들'
    # (12/9 이름 '멍 때리기 좋은 멍멍 ZONE'
    # (12/9 사용자가 후보 중 고름. 처음 이름 '바둑아, 이리 온! ZONE' 은 음성 별칭으로만 남김). U+ 스냅샷(11/29~12/2)의 '자연·동물' 장르 316편(동물농장·개는 훌륭하다·동물의 왕국·해외 자연 다큐)이 주재료
    Theme(
        "animal",
        "말은 못 해도 다 아는 녀석들 ZONE",
        "동물 이야기 · 반려동물 · 훈련",
        genres=("자연·동물", "동물"),
        keywords=(
            "동물",
            "애니멀",
            "반려견",
            "반려묘",
            "반려동물",
            "강아지",
            "고양이",
            "야생",
            "개는훌륭",
            "나쁜개는",
            "꿀펫",
        ),
        facets=("동물",),
        not_genres=("어린이",),  # 어린이 동물 방송은 안 넣음 (시니어 서비스)
        mixable=True,
        short="동물",
        extra={"personal": "좋아하는 동물 · 반려동물 · 자연 다큐"},
    ),
    # 12/10 사용자: 사랑 = 연애 리얼리티·인연 예능 (드라마 아님). 처음엔 기본 6개로 앞에 띄웠다가 같은 날 오후 숨김으로(이름은 둠).
    # U+ 스냅샷 실제 제목: 나는 SOLO 그 후·돌싱N모솔 연애기숙학교·솔로라서·신랑수업·내 새끼의 연애·계약결혼·님과 함께 등.
    # 장르 칸은 '예능' 이라 장르로는 못 가림 → 제목 낱말만. '사랑'·'결혼'·'솔로' 낱말 하나만으로는 트로트(사랑의 콜센타)·
    # 상담(결혼지옥·이혼숙려캠프)·여행(일본 솔로 캠핑)이 섞여서 안 씀
    Theme(
        "love",
        "내가 중매 서고 싶네 ZONE",
        "연애 리얼리티 · 인연 예능",
        keywords=(
            "나는솔로",
            "나는solo",
            "솔로라서",
            "돌싱",
            "연애",
            "신랑수업",
            "계약결혼",
            "님과함께",
            "중매",
            "소개팅",
            "맞선",
            "하트시그널",
            "커플",
            "짝찾",
        ),
        facets=("연애",),
        # 연애 드라마·영화는 드라마 ZONE 몫 (12/10 사용자: 사랑은 드라마가 아니라 연애 리얼리티), 어린이 제외
        not_genres=("드라마", "영화", "애니", "어린이", "스포츠"),
        not_keywords=("이혼", "자연애"),  # 조선팔도 자연애 산다
        featured=False,  # 12/10 오후 사용자: 앞에 내세우지 않음. 이름·편성은 두고 부르면("중매 방송 틀어줘") 나옴. 기능 카드 없음
        mixable=True,
        short="사랑",
        extra={"personal": "좋아하는 출연자 · 프로그램 · 사연"},
    ),
)
BY_KEY = {t.key: t for t in THEMES}

# 세부 주제: say = 어르신께 보일 말, wider = '새롭게'로 권할 이웃 주제 (오늘 방송이 있는 첫 번째)
FACETS: dict[str, dict] = {
    "집밥": {"say": "집밥 요리법", "wider": ("맛집", "향토음식")},
    "맛집": {"say": "맛집 나들이", "wider": ("향토음식", "시장", "국내여행")},
    "향토음식": {"say": "고장의 맛", "wider": ("시장", "국내여행", "맛집")},
    "시장": {"say": "시장 이야기", "wider": ("향토음식", "국내여행")},
    "국내여행": {"say": "우리나라 여행", "wider": ("시장", "향토음식", "문화유산")},
    "해외여행": {"say": "세계 여행", "wider": ("국내여행", "향토음식")},
    "문화유산": {"say": "문화유산 이야기", "wider": ("국내여행", "옛이야기")},
    "옛드라마": {"say": "그 시절 드라마", "wider": ("옛가요", "옛이야기")},
    "옛가요": {"say": "그 시절 노래", "wider": ("옛드라마", "옛이야기")},
    "옛이야기": {"say": "그 시절 이야기", "wider": ("옛가요", "옛드라마", "문화유산")},
    "트로트": {"say": "트로트 무대", "wider": ("옛가요", "옛드라마")},
    "취미": {"say": "취미 배우기", "wider": ("건강", "클래식")},
    "건강": {"say": "건강 상식", "wider": ("취미",)},
    "클래식": {"say": "클래식 공연", "wider": ("국악", "취미")},
    "국악": {"say": "우리 소리", "wider": ("클래식", "옛가요")},
    # 12/9 새 ZONE 세부 주제 = 장르 이름 그대로 (방송 표의 장르 칸에서 바로 붙음)
    "뉴스": {"say": "그날그날 뉴스", "wider": ("시사",)},
    "시사": {"say": "시사 토론", "wider": ("뉴스",)},
    "드라마": {"say": "요즘 드라마", "wider": ("사극", "옛드라마")},
    "사극": {"say": "사극", "wider": ("드라마", "옛드라마", "문화유산")},
    "예능": {"say": "웃음 가득 예능", "wider": ("트로트", "옛가요")},
    "야구": {"say": "야구 경기", "wider": ("축구", "배구", "농구")},
    "축구": {"say": "축구 경기", "wider": ("야구", "배구", "농구")},
    "배구": {"say": "배구 경기", "wider": ("농구", "야구", "축구")},
    "농구": {"say": "농구 경기", "wider": ("배구", "야구", "축구")},
    "운동": {"say": "따라 하는 운동", "wider": ("건강",)},
    "동물": {"say": "동물 이야기", "wider": ("해외여행", "국내여행")},
    "연애": {"say": "인연 찾는 이야기", "wider": ("예능",)},
}
# 장르 이름이 곧 세부 주제인 것 — 다른 ZONE 의 '더 깊게' 후보로는 안 씀 (여행 ZONE 에 '요즘 드라마 더 보기'가 뜨지 않게)
GENRE_FACETS = frozenset(
    {"뉴스", "시사", "드라마", "사극", "예능", "야구", "축구", "배구", "농구", "운동", "동물", "연애"}
)

TAGS_FILE = Path(__file__).parent / "tags.json"


@lru_cache(maxsize=65536)
def norm(text: str | None) -> str:
    """띄어쓰기 빼고 소문자. 같은 제목·낱말을 하루 편성마다 수백만 번 다시 계산해서 기억해 둠 (결과는 같음)."""
    return "".join((text or "").split()).lower()


@lru_cache(maxsize=1)
def _table() -> tuple[tuple[str, tuple[str, ...]], ...]:
    rows = json.loads(TAGS_FILE.read_text(encoding="utf-8"))["programs"]
    table = [(norm(r["title"]), tuple(r["tags"])) for r in rows]
    return tuple(sorted(table, key=lambda r: (-len(r[0]), r[0])))  # 긴 이름 먼저


@lru_cache(maxsize=20000)
def tags_by_title(title: str) -> tuple[str, ...]:
    """제목이 목록의 프로그램 이름으로 시작하면 그 세부 주제."""
    t = norm(title)
    return next((tags for key, tags in _table() if t.startswith(key)), ())


def title_of(item: Any) -> str:
    """방송·LG 콘텐츠는 title, 시청 기록은 series_key('title:…' 면 뒤쪽)."""
    t = getattr(item, "title", None)
    if t:
        return t
    key = getattr(item, "series_key", "") or ""
    return key.split(":", 1)[1] if key.startswith("title:") else key


def facets_of(item: Any) -> tuple[str, ...]:
    """한 편의 세부 주제 (이름 목록 + 장르가 세부 주제 이름과 같은 것)."""
    known = [g for g in genres_of(item) if g in FACETS]
    return tuple(dict.fromkeys([*tags_by_title(title_of(item)), *known]))


def keys_of(item: Any) -> set[str]:
    """장르 + 세부 주제 (최근 따라가기·조합 점수가 이 단위로 셈)."""
    return set(genres_of(item)) | set(facets_of(item))


def _match(theme: Theme, title: str, channel_id: Any, genres: tuple[str, ...]) -> bool:
    g = set(genres)
    if theme.not_genres and g & set(theme.not_genres):
        return False
    if channel_id in theme.not_channels:
        return False
    t = norm(title)
    if any(norm(k) in t for k in theme.not_keywords):
        return False
    if "스포츠" in g:
        if any(k in title for k in theme.not_events):
            return False
        if theme.sports_words and not any(k in title for k in theme.sports_words):
            return False
    if g & set(theme.genres):
        return True
    facets = [x for x in genres if x in FACETS]
    if set(theme.facets) & {*tags_by_title(title), *facets}:
        return True
    return any(norm(k) in t for k in theme.keywords)


@lru_cache(maxsize=262144)
def _match_known(key: str, title: str, channel_id: Any, genres: tuple[str, ...]) -> bool:
    return _match(BY_KEY[key], title, channel_id, genres)


def in_theme(theme: Theme, item: Any) -> bool:
    """방송이 그 테마에 드나. 같은 방송을 조합·ZONE 마다 다시 물어서(편성 한 번에 30만 번) 기억해 둠 (12/10, 결과는 같음)."""
    args = (title_of(item), getattr(item, "channel_id", None), tuple(genres_of(item)))
    try:
        if BY_KEY.get(theme.key) is theme:
            return _match_known(theme.key, *args)
    except TypeError:  # 해시 못 하는 값이 섞인 드문 경우
        pass
    return _match(theme, *args)


def themes_of(item: Any) -> list[str]:
    return [t.key for t in THEMES if in_theme(t, item)]
