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

그래서 점수는 처음부터 '목록 한꺼번에'(score_programs)로 받는다.

D103 (12/8 팀 main d0bc3b6 합침): ENGINE_VERSION=v2 면 아래처럼 v2 를 쓴다.
- 입력은 그대로 우리 DayInputs (ZONE 전용 favorites·signals 가 v2 엔 없음) + i.v2 에 v2 Inputs 를 같이 실음
- 방송 점수 = v2 score_all 을 '그날 방송 전체'로 한 번 내고 ZONE 후보만 꺼냄 (평균·사전값이 하루표와 같아짐)
- LG 콘텐츠 점수 = v2 하루표가 빈 칸 채울 때 쓰는 것과 같은 옛 엔진 score_lg(v2 profile.base)
- v2 Scored → 우리 Scored: 점수·parts(칸 이름 같음)·top_cast·top_genre 그대로, timeslot_seen = 시간대 근거가 기록일 때
"""

from collections.abc import Iterable
from datetime import date, datetime

from sqlalchemy.orm import Session

from ..models.db import LgContent, Program
from ..settings import settings
from . import zone_recent
from .scoring import Scored
from .scoring import score_lg as _score_lg
from .scoring import score_program as _score_program
from .service import DayInputs
from .service import load_inputs as _load_inputs


def engine() -> str:
    """지금 쓰는 하루표 엔진 (v1 | v2). settings.engine_version 을 따른다."""
    return settings.engine_version


def load(session: Session, senior_id: str, day: date) -> DayInputs:
    """그날 ZONE 계산에 들어갈 입력 (편성·LG 콘텐츠·취향·규칙·번호 있는 채널). 없는 어르신이면 SeniorNotFound."""
    i = _load_inputs(session, senior_id, day)
    i.recent_logs = zone_recent.load(
        session, senior_id, day
    )  # ZONE 만 쓰는 '어제 본 것' (D104, 엔진 입력 아님)
    if engine() == "v2":
        from ..engine_v2.service import load_inputs as v2_load

        i.v2 = _V2(v2_load(session, senior_id, day))
    return i


def score_programs(i: DayInputs, programs: Iterable[Program]) -> dict[str, Scored]:
    """방송 목록 점수 {방송 id: Scored}. .score 가 클수록 그분 취향 (reason.explain 이 parts·top_cast 를 씀)."""
    if i.v2 is not None:
        return i.v2.score_programs(list(programs))
    family = i.senior.family_picks or []
    return {p.id: _score_program(p, i.profile, family) for p in programs}


def score_lg(i: DayInputs, c: LgContent, when: datetime) -> Scored:
    """LG 콘텐츠 점수 (그 시각 기준)."""
    if i.v2 is not None:
        return i.v2.score_lg(c, when)
    return _score_lg(c, i.profile, when)


class _V2:
    """v2 입력 + 그날 점수 캐시. ZONE 후보만 넣어 점수를 내면 평균이 달라지므로 늘 그날 전체와 함께 계산."""

    def __init__(self, x) -> None:
        self.x = x
        self._cache: dict[str, Scored] = {}

    def score_programs(self, programs: list[Program]) -> dict[str, Scored]:
        if any(p.id not in self._cache for p in programs):
            from ..engine_v2.scoring import score_all

            day = {p.id: p for p in self.x.programs}
            day.update((p.id, p) for p in programs if p.id not in day)
            raw = score_all(
                list(day.values()), self.x.profile, self.x.senior.family_picks or [], self.x.extra
            )
            self._cache = {pid: _from_v2(s) for pid, s in raw.items()}
        return {p.id: self._cache[p.id] for p in programs}

    def score_lg(self, c: LgContent, when: datetime) -> Scored:
        from ..engine_legacy.scoring import score_lg as legacy_lg

        s = legacy_lg(c, self.x.profile.base, when)
        return Scored(s.score, dict(s.parts), s.top_cast, s.top_genre)


def _from_v2(s) -> Scored:
    return Scored(
        s.score,
        dict(s.parts),
        s.top_cast,
        s.top_genre,
        timeslot_seen=s.evidence.get("timeslot") == "log",
    )
