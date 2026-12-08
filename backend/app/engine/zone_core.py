"""ZONE ↔ 하루표 엔진 연결 지점 (D101). 엔진(입력 읽기·점수)을 바꿀 땐 이 파일만 고친다.

ZONE 코드(zone*.py, agents/, api/zones·zone_manage·agents)는 엔진의 '취향 읽기'와 '점수'를 여기서만 가져온다.
tests/test_zone_core.py 가 다른 경로로 직접 부르는 곳이 생기면 실패한다.

엔진과 같이 쓰되 여기를 거치지 않는 것 (팀원 엔진 v2 도 v1 것을 그대로 가져다 씀): 규칙 RuleSet, 기상·취침
planner.wake_and_sleep, 장르 genres, 고정 비움 breaks, 끼어들기 gaps, 저장된 하루표 읽기(service.saved_items_response·
now_next·plan_day_of — v2 make_schedule 도 같은 plan_items 표에 저장).

팀원 엔진 v2 (lgax-team2 experiment/engine-playground, 12/8 8d8aba8 기준)로 바꿀 때 맞출 것:

| ZONE 이 쓰는 것 | v1 (지금) | v2 |
| --- | --- | --- |
| 입력 묶음 | service.DayInputs | engine_v2.service.Inputs |
| LG 콘텐츠 | DayInputs.lg_contents | Inputs.lg |
| 번호 있는 채널 | numbered_channels (set) | numbers 에서 값이 None 아닌 키 |
| 취향 | profile (v1 Profile) | profile.base (v2 Profile 이 v1 Profile 을 감쌈) — reason.explain 이 v1 Profile 을 받음 |
| ZONE 전용 | favorites·signals | 없음 → 지금처럼 ZONE 쪽에서 채움 |
| 방송 점수 | score_program 한 편씩 | scoring.score_all(방송 목록, profile, family, extra) 한꺼번에 (평균·사전값을 목록으로 계산) |

그래서 점수는 처음부터 '목록 한꺼번에'(score_programs)로 받는다. v2 로 바꾸면 ZONE 후보 목록 기준 평균이라
같은 방송도 하루표 점수와 조금 다를 수 있다 → 바꿀 때 v2 점수를 하루 전체로 한 번 내고 ZONE 후보만 꺼내 쓰는 게 안전.
"""

from collections.abc import Iterable
from datetime import date, datetime

from sqlalchemy.orm import Session

from ..models.db import LgContent, Program
from .scoring import Scored
from .scoring import score_lg as _score_lg
from .scoring import score_program as _score_program
from .service import DayInputs
from .service import load_inputs as _load_inputs

ENGINE = "v1"


def load(session: Session, senior_id: str, day: date) -> DayInputs:
    """그날 ZONE 계산에 들어갈 입력 (편성·LG 콘텐츠·취향·규칙·번호 있는 채널). 없는 어르신이면 SeniorNotFound."""
    return _load_inputs(session, senior_id, day)


def score_programs(i: DayInputs, programs: Iterable[Program]) -> dict[str, Scored]:
    """방송 목록 점수 {방송 id: Scored}. .score 가 클수록 그분 취향 (reason.explain 이 parts·top_cast 를 씀)."""
    family = i.senior.family_picks or []
    return {p.id: _score_program(p, i.profile, family) for p in programs}


def score_lg(i: DayInputs, c: LgContent, when: datetime) -> Scored:
    """LG 콘텐츠 점수 (그 시각 기준)."""
    return _score_lg(c, i.profile, when)
