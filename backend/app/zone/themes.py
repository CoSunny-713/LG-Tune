"""테마 ZONE 과 방송 주제 표시.

테마 = 모두에게 같은 방송국 틀 (요리·트로트·여행·교양·추억). 안의 방송·순서는 사람마다 다름 (팀 v2 개인 점수).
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
    mixable: bool = False  # 취향 조합 ZONE 재료 (12/8 사용자: 요리+추억+여행)
    extra: dict = field(default_factory=dict)


# 순서 = 화면 순서 (12/8 피그마 리뉴얼 메인 홈: 요리·트로트·여행·교양). 추억은 조합 재료 + 목록 끝
THEMES: tuple[Theme, ...] = (
    Theme(
        "food",
        "요리 ZONE",
        "요리 대결 · 레시피",
        genres=("요리",),
        keywords=("요리", "밥상", "집밥", "맛집", "먹방", "레시피", "셰프", "반찬", "백반", "식탁", "미식"),
        facets=("집밥", "맛집", "향토음식", "시장"),
        mixable=True,
    ),
    Theme(
        "trot",
        "트로트 ZONE",
        "공연 · 인기 가수",
        genres=("트로트", "가요"),
        keywords=("트로트", "가요", "노래"),
        facets=("옛가요",),
    ),
    Theme(
        "travel",
        "여행 ZONE",
        "세계 여행 · 음식 탐방",
        genres=("여행",),
        keywords=("여행", "기행", "트레킹", "캠핑", "명소", "오지", "탐방", "한바퀴"),
        facets=("국내여행", "해외여행", "문화유산"),
        mixable=True,
    ),
    Theme(
        "culture",
        "교양 ZONE",
        "역사 · 자연 · 다큐",
        genres=("다큐", "역사"),
        keywords=("다큐", "역사", "자연", "동물"),
        facets=("문화유산",),
    ),
    Theme(
        "memory",
        "추억 ZONE",
        "그 시절 드라마 · 노래",
        keywords=("추억", "그시절", "복고", "7080", "고전", "명작", "레트로"),
        facets=("옛드라마", "옛가요", "옛이야기"),
        mixable=True,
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
