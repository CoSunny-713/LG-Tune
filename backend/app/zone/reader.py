"""팀 하루표 엔진 읽기 — ZONE 이 팀 엔진을 부르는 유일한 곳 (읽기 전용).

팀 v2 의 load_inputs(DB 읽기만) → judge(점수·후보 판정)를 그대로 불러, 그날 방송마다
(점수, 빠진 이유)를 얻는다. 팀 엔진이 바뀌어도 이 파일만 맞추면 된다. 아무것도 저장하지 않는다.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..engine.planner import wake_and_sleep
from ..engine.service import SeniorNotFound  # noqa: F401  (API 가 같은 예외를 잡음)
from ..engine_v2.planner import judge
from ..engine_v2.service import Inputs, load_inputs
from ..models.db import Program, Senior, WatchLog
from . import config


@dataclass
class Cand:
    program: Program
    score: float  # 팀 v2 점수 (시각·본방 보정 뒤)
    channel_number: int | None


@dataclass
class DayView:
    senior: Senior
    day: date
    wake: datetime
    sleep: datetime
    cands: list[Cand]  # ZONE 에 넣을 수 있는 방송 (하드 제외 뺌, 시작 순)
    logs: list["Log"]  # 그날 전 시청 기록 (팀 v2 가 읽은 것 + 프로그램 이름)
    past: list["DayView"] | None = None  # 지난 며칠 (영상 반복 피하기용, service 가 필요할 때 채움)


@dataclass
class Log:
    """시청 기록 한 줄 + 프로그램 이름 (기록엔 제목 칸이 없어 같은 series_key 방송에서 찾음 — 주제 표시용)."""

    series_key: str
    title: str
    genre: str
    genres: list[str]
    started_at: datetime
    watched_min: float
    how_started: str
    cancelled: bool


def hard_out(why: str | None) -> bool:
    return why is not None and (why in config.HARD_OUT or why.startswith(config.HARD_OUT_PREFIX))


def read_day(session: Session, senior_id: str, day: date) -> DayView:
    """없는 어르신이면 SeniorNotFound (팀 엔진 것)."""
    return view_of(session, load_inputs(session, senior_id, day), day)


def view_of(session: Session, x: Inputs, day: date) -> DayView:
    """팀 v2 입력(load_inputs 결과) → ZONE 후보. 하루표도 같이 만드는 곳(tvplan)이 DB 를 두 번 안 읽게 나눔."""
    judged, _ = judge(x.programs, x.senior, x.profile, x.rules, day, x.extra)
    cands = [
        Cand(j.program, j.score, x.numbers.get(j.program.channel_id))
        for j in judged
        if not hard_out(j.why_out) and x.numbers.get(j.program.channel_id) is not None
    ]
    cands.sort(key=lambda c: (c.program.start, c.program.channel_id, c.program.id))
    wake, sleep = wake_and_sleep(x.senior, day)
    return DayView(x.senior, day, wake, sleep, cands, logs_with_titles(session, x.logs))


def logs_with_titles(session: Session, logs: list[WatchLog]) -> list[Log]:
    keys = {lg.series_key for lg in logs}
    titles: dict[str, str] = {}
    if keys:
        rows = session.execute(
            select(Program.series_key, Program.title)
            .where(Program.series_key.in_(keys))
            .order_by(Program.start)
        )
        for key, title in rows:
            titles.setdefault(key, title)
    out = []
    for lg in logs:
        key = lg.series_key or ""
        title = titles.get(key) or (key.split(":", 1)[1] if key.startswith("title:") else key)
        out.append(
            Log(
                key,
                title,
                lg.genre,
                list(lg.genres or []),
                lg.started_at,
                lg.watched_min,
                lg.how_started,
                lg.cancelled,
            )
        )
    return out
