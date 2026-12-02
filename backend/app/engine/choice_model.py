"""선택 모형 학습 (D78, 가벼운 머신러닝): "그 시각 방송 중이던 것 중 실제로 무엇을 직접 골랐나"를 그분 기록으로 배운다.

- 모형: 조건부 로짓 (여러 채널 중 하나를 고르는 확률 = exp(β·특징) ÷ 같은 시각 방송들의 합). 딥러닝 아님, 특징 십여 개
- 특징: 장르마다 하나(그 시각 무엇이 방송 중이었는지 같이 보므로 '편성에 많아서 많이 본 것'이 저절로 걸러짐),
  그 시리즈를 전에 직접 골라 본 횟수, 새 회차·생방송, 방송 시작 직후인가
- 정답 누수 막기: 시리즈 횟수는 그 선택 '전날까지' 기록으로만 셈
- 안전장치: 배울 선택이 MIN_EVENTS 보다 적으면 학습 안 함(None) → 손으로 정한 가중치 그대로.
  출발점(장르 모두 같음)으로 당기는 규제(RIDGE)를 둠 → 기록이 적을수록 덜 치우침
- 필수 규칙(M)·기준표는 학습 대상이 아님. 학습 결과는 '같은 시각 방송끼리 나누는 몫'(expect.py)에만 씀
- 순수 파이썬 뉴턴법 (특징 십여 개라 numpy 없이 충분히 빠름)
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import config
from .genres import genres_of

BASE = ("series_seen", "fresh", "just_started")  # + 장르마다 하나 (genre:이름)


@dataclass(frozen=True)
class ChoiceModel:
    genres: tuple[str, ...]  # 장르 특징 순서
    beta: tuple[float, ...]  # BASE + 장르
    n_events: int
    series_seen: dict  # 시리즈 → 지금까지 직접 골라 본 횟수 (예측할 때 특징)

    def utility(self, p, when: datetime) -> float:
        x = features(p, when, self.series_seen, self.genres)
        return sum(b * v for b, v in zip(self.beta, x, strict=True))


def features(p, when: datetime, series_seen: dict, genres: tuple[str, ...]) -> tuple[float, ...]:
    """방송 p 를 시각 when 에 고를 때의 특징. 시리즈는 '그 전까지 직접 골라 본 횟수'(로그) — 그 뒤 기록은 안 씀."""
    own = set(genres_of(p))
    return (
        math.log1p(series_seen.get(p.series_key, 0)) if p.series_key else 0.0,
        1.0 if (p.is_new or p.is_live) else 0.0,
        1.0 if timedelta(0) <= when - p.start < timedelta(minutes=config.CHOICE_JUST_STARTED_MIN) else 0.0,
        *(1.0 if g in own else 0.0 for g in genres),
    )


def prior_beta(n_genres: int) -> list[float]:
    """출발점: 시리즈 다시 보기 CHOICE_PRIOR_SERIES, 나머지 0 (장르는 모두 같음 = 모름)."""
    return [config.CHOICE_PRIOR_SERIES, 0.0, 0.0] + [0.0] * n_genres


def fit(
    events: list[tuple[int, list[tuple[float, ...]]]], genres: tuple[str, ...], series_seen: dict
) -> ChoiceModel | None:
    """events = [(고른 방송 번호, 그 시각 방송들의 특징 목록)]. 적으면 None (손 규칙)."""
    events = [(k, xs) for k, xs in events if len(xs) >= 2]
    if len(events) < config.CHOICE_MIN_EVENTS:
        return None
    d = len(BASE) + len(genres)
    b0 = prior_beta(len(genres))
    beta = list(b0)
    lam = config.CHOICE_RIDGE
    for _ in range(config.CHOICE_NEWTON_STEPS):
        grad = [-lam * (beta[j] - b0[j]) for j in range(d)]
        hess = [[(-lam if i == j else 0.0) for j in range(d)] for i in range(d)]
        for k, xs in events:
            us = [sum(b * v for b, v in zip(beta, x, strict=True)) for x in xs]
            top = max(us)
            es = [math.exp(u - top) for u in us]
            z = sum(es)
            ps = [e / z for e in es]
            mean = [sum(p * x[j] for p, x in zip(ps, xs, strict=True)) for j in range(d)]
            for j in range(d):
                grad[j] += xs[k][j] - mean[j]
            for i in range(d):
                for j in range(i, d):
                    cov = sum(p * x[i] * x[j] for p, x in zip(ps, xs, strict=True)) - mean[i] * mean[j]
                    hess[i][j] -= cov
                    if i != j:
                        hess[j][i] -= cov
        step = _solve([[-h for h in row] for row in hess], grad)
        beta = [b + s for b, s in zip(beta, step, strict=True)]
        if max(abs(s) for s in step) < 1e-4:
            break
    return ChoiceModel(genres, tuple(round(b, 6) for b in beta), len(events), dict(series_seen))


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """가우스 소거 (a 는 양의 정부호: 규제 덕분)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[piv] = m[piv], m[c]
        for r in range(n):
            if r != c and m[c][c]:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c], strict=True)]
    return [m[i][n] / m[i][i] if m[i][i] else 0.0 for i in range(n)]
