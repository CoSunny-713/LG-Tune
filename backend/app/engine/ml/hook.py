"""밖에서 학습한 모델 점수를 하루표 엔진에 꽂는 자리 (D95, 기본 끔: config.ML_SCORE_MODE = "off").

엔진의 기준점·상한·다양성 규칙은 '0~1 엔진 점수'에 맞춰져 있다. 그래서 모델 점수를 그대로 넣지 않고
순서만 빌린다: 그날 방송들의 엔진 점수를 큰 순서로 늘어놓고, 모델이 매긴 순서대로 다시 나눠 준다.
→ 점수 분포(몇 개가 기준점을 넘는지)는 그대로, 어떤 방송이 높은 점수를 받는지만 모델이 정함.
numpy·lightgbm 없이 돈다 (서버는 점수 표만 받음).
"""

from dataclasses import replace


def remap(scored: list, ml_scores: dict[str, float]) -> list:
    """scored = [(방송, Scored)]. 모델 점수가 있는 방송끼리만 엔진 점수를 모델 순서대로 다시 나눔."""
    have = [i for i, (p, _) in enumerate(scored) if p.id in ml_scores]
    if len(have) < 2:
        return scored
    by_model = sorted(have, key=lambda i: (-ml_scores[scored[i][0].id], scored[i][0].id))
    values = sorted((scored[i][1].score for i in have), reverse=True)
    out = list(scored)
    for i, v in zip(by_model, values, strict=True):
        p, s = scored[i]
        out[i] = (p, replace(s, score=v))
    return out
