"""테마 ZONE 과 방송 주제 표시.

테마 = 모두에게 같은 방송국 틀 (오늘 뭐 먹지? · 훌쩍 떠나고 싶은 오후 · 그 시절 우리가 사랑한 방송 · 주말에 뭐 배워볼까?). 안의 방송·순서는 사람마다 다름 (팀 v2 개인 점수).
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


# 12/8 밤 사용자 기준: 감성 ZONE 이름 + 추천 4개(콘텐츠 범위 · 주요 개인화 데이터 표). 순서 = 그 표 순서.
# 트로트 ZONE 은 '추억·음악·드라마' 에 합침. 생활운동·여가('오늘도 가볍게 움직여볼까?'), 스포츠·팬덤('우리 팀 응원하는 날')은
# 이름만 정해졌고 이번엔 안 만듦 (사용자: "일단 이렇게 구현").
THEMES: tuple[Theme, ...] = (
    Theme(
        "food",
        "오늘 뭐 먹지? ZONE",
        "요리 · 맛집 · 식문화 · 음식 여행",
        genres=("요리",),
        keywords=("요리", "밥상", "집밥", "맛집", "먹방", "레시피", "셰프", "반찬", "백반", "식탁", "미식"),
        facets=("집밥", "맛집", "향토음식", "시장"),
        mixable=True,
        short="요리",
        extra={"personal": "선호 음식 · 요리 방식 · 지역 · 출연자"},
    ),
    Theme(
        "travel",
        "훌쩍 떠나고 싶은 오후 ZONE",
        "여행 · 자연 · 지역문화 · 역사",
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
        mixable=True,
        short="여행",
        extra={"personal": "선호 지역 · 여행 방식 · 관심 주제"},
    ),
    Theme(
        "memory",
        "그 시절 우리가 사랑한 방송 ZONE",
        "추억의 음악 · 드라마 · 예능 · 시대문화",
        genres=("트로트", "가요"),
        keywords=("추억", "그시절", "복고", "7080", "고전", "명작", "레트로", "트로트", "가요", "노래"),
        facets=("옛드라마", "옛가요", "옛이야기", "트로트"),
        mixable=True,
        short="추억",
        extra={"personal": "선호 시대 · 가수 · 배우 · 프로그램"},
    ),
    Theme(
        "culture",
        "주말에 뭐 배워볼까? ZONE",
        "생활 교양 · 원예 · 취미 · 문화예술",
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
        mixable=True,
        short="배움",
        extra={"personal": "학습 · 취미 관심사"},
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
}

TAGS_FILE = Path(__file__).parent / "tags.json"


def norm(text: str | None) -> str:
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


def in_theme(theme: Theme, item: Any) -> bool:
    if set(genres_of(item)) & set(theme.genres):
        return True
    if set(facets_of(item)) & set(theme.facets):
        return True
    t = norm(title_of(item))
    return any(norm(k) in t for k in theme.keywords)


def themes_of(item: Any) -> list[str]:
    return [t.key for t in THEMES if in_theme(t, item)]
