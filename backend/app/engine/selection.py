"""배치 DP: 겹치지 않고, 총 시간이 예산 안이면서, 배치 무게 합이 최대인 방송 조합을 고른다.

배치 무게 = (점수 − 기준점) × min(길이, 60분) × 감점(다양성 때문에 깎인 비율, 기본 1).
기준점을 겨우 넘은 방송은 무게가 0 에 가까워서, 여러 개를 합쳐도 겹치는 최애를 밀어내지 못한다.
"""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import config


@dataclass
class Candidate:
    key: str  # program_id
    start: datetime
    end: datetime
    score: float
    floor: float = 0.0  # 기준점. 무게는 기준점을 넘은 만큼으로만 잰다
    factor: float = 1.0  # 다양성 감점 (넘친 장르·3연속이면 0.7 씩 곱해짐)
    genre: str = ""  # 대표 장르
    series_key: str = ""
    episode: str | None = None  # 회차 (같은 회차 하루 1번 — genres.same_episode)
    channel_id: str = ""
    payload: Any = None  # (Program, Scored)
    expect: float | None = None  # 기대 시청 횟수 (D78, expect.py). 있으면 이걸로 무게

    @property
    def minutes(self) -> int:
        return round((self.end - self.start).total_seconds() / 60)

    @property
    def base_weight(self) -> float:
        """감점 전 무게 = (점수 − 기준점) × min(길이, 60분). 기대 시청(D78)이 있으면 기대 횟수 (+ 예전 무게 아주 조금, 동점 가르기)."""
        old = (self.score - self.floor) * min(self.minutes, config.LENGTH_CAP_MIN)
        if self.expect is None:
            return old
        return self.expect + config.EXPECT_TIEBREAK * old

    @property
    def weight(self) -> float:
        return self.base_weight * self.factor


def overlaps(a: Any, b: Any) -> bool:
    """start·end 가 있는 두 칸이 겹치는가 (끝 = 다음 시작이면 안 겹침)."""
    return a.start < b.end and b.start < a.end


def _best_without_budget(cands: list[Candidate], before: list[int], gain: list) -> list[Candidate]:
    """예산이 없을 때: 시간 칸 없이 '앞에서 j 개만 볼 때 최대 (무게 합, 이른 정도 합)' 한 줄만 채운다.
    겹치지 않는 방송들의 시간 합은 하루 길이를 못 넘으므로, 예산 표의 '충분히 큰 시간' 칸과 값이 같고 고르는 것도 같음
    (같을 땐 안 넣는 쪽 · 거꾸로 따라갈 땐 손해 없으면 넣기 — select_best 와 같은 규칙). 예전엔 후보 시간 전부를
    표 크기로 써서 채널이 많으면 수만 칸 × 수백 후보였음 (독립 리뷰 H3)."""
    best = [(0.0, 0)]
    for j, c in enumerate(cands):
        prev = best[j]
        if c.weight < 0:
            best.append(prev)
            continue
        w, e = best[before[j]]
        got = (round(w + gain[j][0], 9), e + gain[j][1])
        best.append(max(prev, got))
    chosen, j = [], len(cands)
    while j > 0:
        c = cands[j - 1]
        w, e = best[before[j - 1]]
        if c.weight >= 0 and (round(w + gain[j - 1][0], 9), e + gain[j - 1][1]) >= best[j - 1]:
            chosen.append(c)
            j = before[j - 1]
        else:
            j -= 1
    return sorted(chosen, key=lambda c: c.start)


def _earliness(c: Candidate) -> int:
    """동점 가르기 값: 시작이 이를수록 큼 (하루 1440분 기준)."""
    return 24 * 60 - (c.start.hour * 60 + c.start.minute)


def select_best(cands: list[Candidate], budget_min: float | None = None) -> list[Candidate]:
    """겹치지 않으면서 무게 합이 최대인 조합 (시작 순). budget_min 을 주면 총 시간(분)도 그 안으로.

    쉬운 설명 (DP = 작은 문제의 답을 표에 적어 두고 키워 가기):
    끝나는 시각 순으로 줄 세운 뒤, "앞에서 j 개만 보고 시간을 t 분까지 쓸 때 얻는 최대 무게"를 표 best[j][t] 에 채운다.
    j 번째 방송은 (안 넣기) best[j-1][t] 와 (넣기) 무게 + best[그 방송 전에 끝나는 개수][t − 길이] 중 큰 쪽.
    표를 다 채운 뒤 거꾸로 따라가며 "넣기"를 고른 방송을 모은다.
    무게가 같으면 시작이 이른 방송 쪽: 표의 값 = (무게 합, 이른 정도 합) — 무게를 먼저 비교하고 같을 때만 이른 정도.
    """
    cands = sorted(cands, key=lambda c: (c.end, c.start, c.key))
    ends = [c.end for c in cands]
    before = [bisect_right(ends, c.start, 0, j) for j, c in enumerate(cands)]  # c 시작 전에 끝나는 후보 수
    gain = [
        (round(c.weight, 9), _earliness(c)) for c in cands
    ]  # 반올림: 같은 무게가 계산 순서 탓에 갈리지 않게
    if budget_min is None:
        return _best_without_budget(cands, before, gain)
    limit = max(0, int(budget_min))
    best = [[(0.0, 0)] * (limit + 1)]

    minutes = [c.minutes for c in cands]  # 표를 채우며 수백만 번 쓰므로 미리 계산 (결과는 같음)
    usable = [c.weight >= 0 for c in cands]

    def take(j: int, t: int) -> tuple[float, int] | None:
        """j 번째 후보를 넣었을 때 값 (못 넣으면 None)."""
        m = minutes[j]
        if m > t or not usable[j]:
            return None
        w, e = best[before[j]][t - m]
        return (round(w + gain[j][0], 9), e + gain[j][1])

    for j in range(len(cands)):  # 표 채우기: take() 와 같은 계산을 칸마다 함수 호출 없이 (결과는 같음)
        prev, m = best[j], minutes[j]
        if not usable[j] or m > limit:
            best.append(prev)  # 넣을 수 없으면 앞 줄 그대로 (줄은 고치지 않으니 같이 써도 됨)
            continue
        base, (gw, ge) = best[before[j]], gain[j]
        row = prev[:m]
        for t in range(m, limit + 1):
            w, e = base[t - m]
            got = (round(w + gw, 9), e + ge)
            row.append(max(prev[t], got))  # 같으면 안 넣는 쪽 (max 와 같음)
        best.append(row)
    chosen, j, t = [], len(cands), limit
    while j > 0:
        got = take(j - 1, t)
        if got is not None and got >= best[j - 1][t]:
            chosen.append(cands[j - 1])  # 무게 0 은 손해가 없을 때만 들어감
            t -= minutes[j - 1]
            j = before[j - 1]
        else:
            j -= 1
    return sorted(chosen, key=lambda c: c.start)
