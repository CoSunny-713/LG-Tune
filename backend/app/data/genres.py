"""표준 장르 정하기 (이슈 #36 결정): U+ 방송 장르 코드 → 제목 키워드 → 채널 장르 → 기타.

- U+ 코드 대응표(UPLUS_CODE)는 공식 이름표가 없어 실제 편성(12/1~12/4)을 보고 추정했다. README 에도 적어 둠
- 코드가 정한 장르 안에서만 제목 키워드로 더 좁힐 수 있다 (REFINE). 예: 드라마(03) + '사극' 키워드 → 사극
  → '고려기프트배 골프', '조선일보 기왕전(바둑)' 처럼 키워드만 맞는 경우가 사극이 되지 않는다
- 코드로 모르면(None) 제목 키워드(사극 제외) → 채널 장르 → 기타
- 같은 시리즈는 장르 하나로 통일 (unify_by_series: 가장 많이 나온 장르)
"""

from collections import Counter, defaultdict

from .normalize import UNKNOWN_GENRE, to_standard_genre

# ── 고칠 수 있는 표 ────────────────────────────────────

# U+ 방송 장르 코드(src_programs.genre) → (표준 장르, 제목 키워드로 좁힐 수 있는 장르). 표준 장르 None = 코드로 모름
UPLUS_CODE: dict[str, tuple[str | None, set[str]]] = {
    "00": ("영화", set()),  # 영화 (실미도, 엘도라도 …)
    "02": ("교양", set()),  # 만화 (페파 피그 …) — 어린이 채널은 후보에서 빠짐
    "03": ("드라마", {"사극"}),  # 드라마 (일일드라마, 전원일기, 야인시대 …)
    "05": ("스포츠", set()),  # 스포츠 중계·프로그램
    "06": ("교양", set()),  # 교육 (EBS 영어·강좌)
    "07": ("교양", set()),  # 어린이 (딩동댕 딩동댕 …)
    "08": ("예능", {"트로트", "요리", "건강"}),  # 예능 (나 혼자 산다, 미스트롯 …)
    "09": ("트로트", set()),  # 음악·가요 (가요무대, 성인가요 콘서트 …) — genre_map 의 트로트 = 음악·가요 포함
    "10": ("취미", set()),  # 게임·e스포츠
    "11": ("다큐", set()),  # 외화 다큐 (동물·자연)
    "12": ("교양", {"뉴스", "시사", "다큐", "건강", "요리", "취미", "트로트"}),  # 교양·정보·다큐 섞임
    "13": (None, set()),  # 기타·VOD 안내 (월정액 등)
    "16": ("시사", set()),  # 경제·부동산
    "31": (None, set()),  # 기타
}

# U+ 채널 장르 → 표준 장르 (코드·제목으로 못 정했을 때). 지상파/종편은 채널만으로 알 수 없어 기타
CHANNEL_GENRE_TO_STANDARD = {
    "뉴스/경제": "뉴스",
    "영화": "영화",
    "스포츠/취미": "스포츠",
    "교양/다큐": "다큐",
    "여성/오락": "예능",
    "공공/종교": "교양",
    "어린이/교육": "교양",
}

# 코드로 모를 때 제목 키워드만으로는 붙이지 않는 장르 (키워드가 너무 넓음)
KEYWORD_ONLY_BLOCKED = {"사극"}

# ── 규칙 ──────────────────────────────────────────────


def standard_genre(title: str, code: str, channel_genre: str) -> str:
    """U+ 코드 → 제목 키워드 → 채널 장르 → 기타."""
    base, refine = UPLUS_CODE.get(code or "", (None, set()))
    keyword = to_standard_genre(None, title)
    if base is not None:
        return keyword if keyword in refine else base
    if keyword != UNKNOWN_GENRE and keyword not in KEYWORD_ONLY_BLOCKED:
        return keyword
    return CHANNEL_GENRE_TO_STANDARD.get(channel_genre, UNKNOWN_GENRE)


def unify_by_series(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """(series_key, 장르) 목록 → series_key 별 장르 하나. 가장 많이 나온 장르, '기타' 는 다른 게 있으면 뒤로.

    같은 수면 이름 순 (정해진 결과).
    """
    by: dict[str, Counter] = defaultdict(Counter)
    for key, genre in pairs:
        by[key][genre] += 1
    out = {}
    for key, cnt in by.items():
        out[key] = min(cnt, key=lambda g: (g == UNKNOWN_GENRE and len(cnt) > 1, -cnt[g], g))
    return out
