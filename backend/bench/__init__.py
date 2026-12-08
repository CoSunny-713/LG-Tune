"""엔진 비교 틀 (실험 브랜치 experiment/engine-playground). 엔진 점수 코드는 고치지 않고, 엔진을 불러서 잰다.

    uv run python -m bench --setup              # 팀 DB 에 a_dev 스키마 만들고 공통 표 복사 + 검증 (처음 한 번)
    uv run python -m bench --save baseline      # 지금 엔진으로 기준판 저장 (results/baseline.json)
    uv run python -m bench --compare baseline   # 지금 엔진 vs 기준판 → report.html

데이터: backend/.env 의 TEAM_DB_URL + 스키마(ENGINE_DB_SCHEMA, 없으면 a_dev). public 은 읽기만.
"""
