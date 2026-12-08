"""ZONE (테마 방송국) — 팀 하루표 엔진 위에 얹는 층.

규칙: 팀 엔진(app/engine, app/engine_v2)·팀 표는 **읽기만** 한다. 고치지도, 거기에 쓰지도 않는다.
- 방송 점수·후보 판정은 팀 v2 의 load_inputs·judge 를 그대로 불러 쓴다 (reader.py 한 곳에서만)
- ZONE 이 쓰는 것은 ZONE 전용 표(models.py)뿐. 하루표(plan_items)는 안 건드림
- 파일: themes(테마·주제 표시) · reader(팀 엔진 읽기) · planner(ZONE 편성) · recent(어제 본 것 따라가기)
  · mix(취향 조합 ZONE) · taste(더 깊게·새롭게) · models · contracts · api
"""
