"""추천 모델 학습 시험 (D95): 가상 어르신 수백 명 → 14일 시청 기록 → 순위 모델 학습 → 숨기고 맞히기.

서버 실행에는 쓰지 않는다 (엔진 기본값 그대로). 필요한 도구는 따로 깐다: `uv sync --group ml`

- world.py     편성표(팀 수집본 닷새치를 요일 맞춰 14일로) + 가상 어르신(숨긴 취향·습관·변덕) + 시청 기록
- features.py  "그날 전까지의 기록"으로만 만든 특징 (정답 누수 막기)
- rank.py      기준선(무작위·인기 채널·평소 채널·엔진 점수) · LightGBM 순위 모델 · 천장 비교
- sasrec.py    비교용 딥러닝 순서 모델 (torch 가 깔려 있을 때만)
- plan_eval.py 모델 점수를 하루표 엔진에 꽂았을 때의 적중률 (config.ML_SCORE_MODE)

실행: uv run --group ml python -m app.engine.ml.rank --db <팀 편성표.db> [--n 800] [--deep] [--plan 150]
"""
