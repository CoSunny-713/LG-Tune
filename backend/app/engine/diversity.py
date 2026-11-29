"""다양성 검사 (기준표 S2·S4): 한 장르 도배, 같은 장르 연속을 찾는다.

planner 는 여기서 찾은 장르·칸의 배치 무게를 깎아(× REPLAN_PENALTY) 다시 배치한다.
"""

from collections import defaultdict

from . import config
from .preference import Profile
from .selection import Candidate

EPS = 1e-9


def genre_cap(genre: str, profile: Profile) -> float:
    """한 장르가 차지할 수 있는 비율 = max(50%, 그분이 실제로 그 장르를 보는 비율)."""
    return max(config.GENRE_SHARE_MAX, profile.genre_watch_share.get(genre, 0.0))


def genre_minutes_share(items: list) -> dict[str, float]:
    """칸 목록(시간이 있고 genre 를 알 수 있는 것)의 장르별 시간 비율."""
    minutes: dict[str, float] = defaultdict(float)
    for it in items:
        minutes[_genre(it)] += it.minutes
    total = sum(minutes.values())
    return {g: m / total for g, m in minutes.items()} if total else {}


def over_share_genres(counted: list[Candidate], profile: Profile, n_counted: int | None = None) -> list[str]:
    """비율 상한을 넘은 장르 (이름순). 세는 칸이 GENRE_SHARE_MIN_COUNT(3) 개 미만이면 '해당 없음' → 빈 목록.
    n_counted: '3칸' 셀 때의 칸 수 (새로 추천은 빼고 셈, D72). 없으면 len(counted)."""
    if (len(counted) if n_counted is None else n_counted) < config.GENRE_SHARE_MIN_COUNT:
        return []
    shares = genre_minutes_share(counted)
    return sorted(g for g, s in shares.items() if s > genre_cap(g, profile) + EPS)


def streak_exempt(genre: str, profile: Profile) -> bool:
    """그 장르를 실제로 2/3(STREAK_MAX/(STREAK_MAX+1)) 넘게 보는 분은 그 장르 3연속을 막지 않음 (11/29 D71).
    S2 상한이 실제 시청 비율까지 올라가므로, 이때 3연속을 막으면 S2 가 허락한 칸을 채울 수 없음."""
    return profile.genre_watch_share.get(genre, 0.0) > config.STREAK_MAX / (config.STREAK_MAX + 1) + EPS


def long_runs(picks_in_order: list, profile: Profile | None = None) -> int:
    """같은 장르가 STREAK_MAX 칸을 넘게 이어진 줄의 개수 (고정 칸 포함 — 위반 여부 판단용). 예외 장르(streak_exempt) 줄은 안 셈."""
    count, run = 0, 0
    for prev, cur in zip([None, *picks_in_order], picks_in_order):
        run = run + 1 if prev is not None and _genre(prev) == _genre(cur) else 1
        exempt = profile is not None and streak_exempt(_genre(cur), profile)
        count += run == config.STREAK_MAX + 1 and not exempt
    return count


def streak_breakers(
    picks_in_order: list[Candidate], fixed_keys: set[str], profile: Profile | None = None
) -> list[Candidate]:
    """같은 장르가 STREAK_MAX 칸을 넘게 이어진 줄의 칸들 (고정 칸은 못 바꾸므로 제외, 예외 장르 줄도 제외).
    3칸째만 깎으면 "가운데를 다른 장르로 바꾸는" 답을 못 찾기 때문에 줄 전체를 감점한다."""
    out: list[Candidate] = []
    run: list[Candidate] = []
    for c in [*picks_in_order, None]:
        if c is not None and run and _genre(c) == _genre(run[-1]):
            run.append(c)
            continue
        exempt = bool(run) and profile is not None and streak_exempt(_genre(run[0]), profile)
        if len(run) > config.STREAK_MAX and not exempt:
            out += [x for x in run if x.key not in fixed_keys]
        run = [c] if c is not None else []
    return out


def _genre(item) -> str:
    return item.genre if isinstance(item, Candidate) else item.source.genre
