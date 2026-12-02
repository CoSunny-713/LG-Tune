"""기대 시청 (D78): 방송마다 '그 사람이 그 방송을 직접 골라 볼 기대 횟수'를 잰다. 배치 무게로 씀 (selection.py).

기대 횟수 = Σ(방송 중 10분마다) 그 시각 '직접 고르는 횟수/분'(기록) × 10분 × 그 방송 몫
그 방송 몫 = 내용 취향^γ ÷ 같은 시각 방송 중인 모든 방송의 내용 취향^γ 합 (여러 채널 중 하나를 고르는 선택 모형)
- 내용 취향 = 점수에서 시간대 습관 몫을 뺀 것 (시각은 '고르는 횟수'가 이미 담음 → 두 번 세지 않게)
- 왜: 예전 무게 (점수 − 기준점) × 길이는 '그 시각에 실제로 TV 를 고르는지'와 '같은 시각 경쟁 방송'을 못 봄.
  천장 재기(offline_ceiling)에서 정답 엔진과의 차이가 여기서 가장 컸음
- 기록이 없거나 켜짐 패턴을 모르면(pick_rate 비어 있음) 쓰지 않음 → 예전 무게 그대로
"""

import math
from bisect import bisect_right
from collections import defaultdict
from datetime import timedelta

from ..models.db import Program
from . import config
from .preference import Profile
from .scoring import Scored

STEP_MIN = 10


def content_pref(s: Scored) -> float:
    return max(s.score - s.parts.get("timeslot", 0.0), 0.0) ** config.EXPECT_PREF_POWER


def expected_picks(scored: list[tuple[Program, Scored]], profile: Profile) -> dict[str, float]:
    """방송 ID → 기대 시청 횟수. profile.pick_rate 가 비면 빈 dict."""
    if not profile.pick_rate or not scored:
        return {}
    progs = sorted(scored, key=lambda ps: ps[0].start)
    starts = [p.start for p, _ in progs]
    pref = {p.id: content_pref(s) for p, s in progs}
    model = profile.choice
    first = min(starts).replace(minute=0, second=0, microsecond=0)
    last = max(p.end for p, _ in progs)
    out: dict[str, float] = defaultdict(float)
    t = first + timedelta(minutes=STEP_MIN / 2)
    while t < last:
        rate = profile.pick_rate.get(t.hour, 0.0) * STEP_MIN
        if rate > 0:
            airing = [p for p, _ in progs[: bisect_right(starts, t)] if p.end > t]
            if (
                model is not None
            ):  # 배운 선택 모형 (D78): 몫 = exp(효용) (시각에 따라 바뀌는 특징이 있어 칸마다)
                us = [model.utility(p, t) for p in airing]
                top = max(us, default=0.0)
                share = {p.id: math.exp(u - top) for p, u in zip(airing, us, strict=True)}
            else:
                share = {p.id: pref[p.id] for p in airing}
            total = sum(share.values())
            if total > 0:
                for p in airing:
                    out[p.id] += rate * share[p.id] / total
        t += timedelta(minutes=STEP_MIN)
    return dict(out)
