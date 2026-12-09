"""B · 하루표 API.

GET /api/schedules/{senior_id}?date=YYYY-MM-DD → 엔진(app/engine/service.make_schedule) 결과.
date 를 안 주면 시연일(DEMO_DATE). DB 가 비어 있으면 공통 샘플을 자동으로 넣는다.

GET /api/schedules/{senior_id}/view?date= → 개발용 "엔진 확인 화면"(HTML). 사람이 하루표를 눈으로 검사하는 용도.
API 약속(contracts)에 안 들어가게 include_in_schema=False. 엔진은 고치지 않고 엔진 함수를 불러 계산한다.
"""

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ..contracts.rest import ScheduleResponse
from ..engine.genres import genres_of
from ..engine.planner import candidate_floor, starts_in_day, wake_and_sleep
from ..engine.preference import Profile, build_profile
from ..engine.rules import RuleSet
from ..engine.scoring import score_program
from ..engine.service import SeniorNotFound
from ..engine_v2 import switch
from ..models.db import (
    TEAM_PREFIX,
    Base,
    Program,
    Senior,
    UserRule,
    WatchLog,
    init_db,
    make_engine,
    make_session_factory,
)
from ..models.sample import load_sample
from ..settings import settings

DEMO_DATE = date(2026, 12, 1)  # 시연일


def open_session(db_path: str | Path) -> Iterator[Session]:
    """db_path 의 DB 를 열어 세션을 준다. 표가 없으면 만들고, 어르신이 한 명도 없으면 샘플을 넣는다.
    DB 구조가 바뀐 뒤의 옛날 DB 파일이면 'pnpm sample' 로 다시 만들라고 안내한다.

    팀 DB("team:스키마", 먼 서버)는 엔진(연결 풀)을 한 번만 만들어 계속 쓰고, 표 검사도 그때 한 번만 한다.
    로컬 SQLite 파일은 예전처럼 요청마다 열고 닫는다 (가깝고 빠름, 요청 사이에 파일을 새로 만들 수 있음)."""
    if str(db_path).startswith(TEAM_PREFIX):
        with _team_sessions(str(db_path))() as session:
            yield session
        return
    engine = make_engine(db_path)
    try:
        check_db(engine)
        with make_session_factory(engine)() as session:
            yield session
    finally:
        engine.dispose()  # 요청마다 파일 연결을 닫음 (Windows 파일 잠금 방지)


def check_db(engine: Engine) -> None:
    """표 만들기·옛날 구조 검사·빈 DB 면 샘플 넣기."""
    init_db(engine)
    missing = missing_columns(engine)
    if missing:
        raise HTTPException(
            500,
            f"DB 구조가 옛날 거예요 ({', '.join(missing)} 없음). "
            "루트 폴더에서 `pnpm sample` 로 다시 만들어 주세요 (샘플을 새로 넣음)",
        )
    with make_session_factory(engine)() as session:
        if session.scalar(select(func.count()).select_from(Senior)) == 0:
            load_sample(session)


_team: dict[str, sessionmaker] = {}  # "team:a_dev" → 세션 공장 (엔진·연결 풀은 서버가 꺼질 때까지 유지)
_team_lock = threading.Lock()


def _team_sessions(target: str) -> sessionmaker:
    """팀 DB 엔진을 처음 한 번만 만들고 검사한다. 검사가 실패하면 저장하지 않아 다음 요청 때 다시 한다."""
    with _team_lock:
        factory = _team.get(target)
        if factory is None:
            engine = make_engine(target)
            try:
                check_db(engine)
            except BaseException:
                engine.dispose()
                raise
            factory = _team[target] = make_session_factory(engine)
        return factory


def close_team_engines() -> None:
    with _team_lock:
        for factory in _team.values():
            factory.kw["bind"].dispose()
        _team.clear()


@asynccontextmanager
async def lifespan(_app: object) -> AsyncIterator[None]:
    """서버 켤 때 팀 DB 엔진을 미리 만들고 표를 검사한다 (첫 요청이 그 시간을 안 기다리게).
    실패해도 서버는 켜고, 첫 요청 때 다시 시도한다."""
    if settings.engine_db_schema:
        try:
            await asyncio.to_thread(_team_sessions, f"{TEAM_PREFIX}{settings.engine_db_schema}")
        except Exception as e:  # noqa: BLE001 — 주소가 섞일 수 있어 종류만
            print(f"팀 DB 미리 열기 실패 ({type(e).__name__}) — 첫 요청 때 다시 시도", flush=True)
    yield
    close_team_engines()


def missing_columns(engine: Engine) -> list[str]:
    """DB 파일에 없는 칸 목록 (예: 'programs.genres'). 구조가 바뀐 뒤 옛날 DB 를 그대로 쓰면 생긴다.
    init_db(create_all) 는 없는 표만 만들고 있는 표에 칸을 더하지 않기 때문."""
    db = inspect(engine)
    out = []
    for table in Base.metadata.sorted_tables:
        have = {c["name"] for c in db.get_columns(table.name)}
        out += [f"{table.name}.{c.name}" for c in table.columns if c.name not in have]
    return out


def get_session() -> Iterator[Session]:
    target = (
        f"{TEAM_PREFIX}{settings.engine_db_schema}" if settings.engine_db_schema else settings.mymode_db_path
    )
    yield from open_session(target)


router = APIRouter(prefix="/api/schedules", tags=["schedules"], lifespan=lifespan)


@router.get("/{senior_id}", response_model=ScheduleResponse)
def get_schedule(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> ScheduleResponse:
    try:
        return switch.make_schedule(session, senior_id, day or DEMO_DATE)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None


# ── 개발용 엔진 확인 화면 ──

VIEW_HTML = Path(__file__).parent / "views" / "schedule_view.html"
DATA_SLOT = "__VIEW_DATA__"
MISSED_REASONS = ("겹침", "기상 전·취침 후", "규칙으로 제외", "기준점 미만")


@router.get("/{senior_id}/view", response_class=HTMLResponse, include_in_schema=False)
def view_schedule(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 5,
) -> HTMLResponse:
    day = day or DEMO_DATE
    try:
        schedule = switch.make_schedule(session, senior_id, day)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    if switch.current() == "v2":
        from ..engine_v2.view import build_view_data as v2_view_data

        data = v2_view_data(session, senior_id, day, schedule, limit)
    else:
        data = build_view_data(session, senior_id, day, schedule, limit)
    # JSON 안의 "<" 를 \u003c 로 바꿔 </script> 가 데이터 중간에서 태그를 닫지 못하게 함
    blob = json.dumps(data, ensure_ascii=False).replace("<", r"\u003c")
    return HTMLResponse(VIEW_HTML.read_text(encoding="utf-8").replace(DATA_SLOT, blob))


def build_view_data(
    session: Session, senior_id: str, day: date, schedule: ScheduleResponse, limit: int = 5
) -> dict:
    """화면에 뿌릴 데이터: 어르신 목록, 취향 요약, 하루표, 점수는 높은데 빠진 방송."""
    senior = session.get(Senior, senior_id)
    assert senior is not None  # make_schedule 이 이미 확인함
    day_start = datetime.combine(day, time.min)
    programs = list(
        session.scalars(
            select(Program).where(Program.start >= day_start, Program.start < day_start + timedelta(days=1))
        )
    )
    logs = list(
        session.scalars(
            select(WatchLog).where(WatchLog.senior_id == senior_id, WatchLog.started_at < day_start)
        )
    )
    rules = RuleSet(list(session.scalars(select(UserRule).where(UserRule.senior_id == senior_id))), day)
    profile = build_profile(logs, senior, day)
    series_title = {p.series_key: p.title for p in programs}

    missed, floor = find_missed(programs, senior, profile, rules, day, schedule, limit)
    return {
        "senior": {
            "id": senior.id,
            "name": senior.name,
            "wake": senior.wake_time,
            "sleep": senior.sleep_time,
        },
        "date": day.isoformat(),
        "seniors": [
            {"id": s.id, "name": s.name} for s in session.scalars(select(Senior).order_by(Senior.id))
        ],
        "profile": {
            "series": [{"name": series_title.get(k, k), "value": v} for k, v in _top3(profile.series)],
            "cast": [{"name": k, "value": v} for k, v in _top3(profile.cast)],
            "genre": [{"name": k, "value": v} for k, v in _top3(profile.genre)],
            "timeslot": [{"name": k, "value": v} for k, v in _top3(profile.timeslot)],
            "n_logs": profile.n_logs,
            "history_share": round(profile.history_share, 3),
        },
        "floor": round(floor, 3),
        "items": [i.model_dump(mode="json") for i in schedule.items],
        "missed": missed,
    }


def _top3(d: dict[str, float]) -> list[tuple[str, float]]:
    return [(k, round(v, 3)) for k, v in sorted(d.items(), key=lambda kv: -kv[1]) if v > 0][:3]


def find_missed(
    programs: list[Program],
    senior: Senior,
    profile: Profile,
    rules: RuleSet,
    day: date,
    schedule: ScheduleResponse,
    limit: int = 5,
) -> tuple[list[dict], float]:
    """오늘 편성 중 하루표에 안 들어간 방송을 점수 순으로, 빠진 이유와 함께. (엔진 planner 의 판정 함수를 그대로 씀)"""
    wake, sleep = wake_and_sleep(senior, day)
    family = senior.family_picks or []
    scored = [(p, score_program(p, profile, family)) for p in programs]

    def in_day(p: Program) -> bool:
        return starts_in_day(p, wake, sleep)

    def by_rule(p: Program) -> bool:
        return not rules.allows_start(p.start) or rules.blocks(p.series_key, genres_of(p))

    floor = candidate_floor([s.score for p, s in scored if in_day(p) and not by_rule(p)])

    planned = {i.program_id for i in schedule.items}
    picks = [i for i in schedule.items if i.kind == "pick"]
    out = []
    for p, s in sorted(scored, key=lambda ps: -ps[1].score):
        if p.id in planned:
            continue
        if not in_day(p):
            why = "기상 전·취침 후"
            detail = f"기상 {senior.wake_time} 전" if p.start < wake else f"취침 {senior.sleep_time} 후"
        elif by_rule(p):
            why, detail = "규칙으로 제외", _rule_detail(p, rules)
        elif s.score < floor and not rules.is_pinned(p.series_key):
            why, detail = "기준점 미만", f"기준점 {floor:.3f} 미만"
        else:
            hits = [i.title for i in picks if i.start < p.end and p.start < i.end]
            why = "겹침"
            detail = "겹치는 방송: " + ", ".join(hits) if hits else "배치에서 밀림"
        out.append(
            {
                "program_id": p.id,
                "series_key": p.series_key,
                "channel_id": p.channel_id,
                "title": p.title,
                "start": p.start.isoformat(),
                "end": p.end.isoformat(),
                "score": round(s.score, 3),
                "why": why,
                "detail": detail,
            }
        )
        if len(out) == limit:
            break
    return out, floor


def _rule_detail(p: Program, rules: RuleSet) -> str:
    if not rules.allows_start(p.start):
        return '"오늘은 그만 볼래" 이후'
    if rules.blocks(p.series_key, []):  # 장르 빼고 시리즈만으로도 막히는지
        return f"뺀 프로그램 ({p.series_key})"
    return f"뺀 장르 ({', '.join(g for g in genres_of(p) if rules.blocks(None, [g]))})"
