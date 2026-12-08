"""B · 하루표 API.

GET /api/schedules/{senior_id}?date=YYYY-MM-DD → 엔진(app/engine/service.make_schedule) 결과.
date 를 안 주면 시연일(DEMO_DATE). DB 가 비어 있으면 공통 샘플을 자동으로 넣는다.

GET /api/schedules/{senior_id}/view?date= → 개발용 "엔진 확인 화면"(HTML). 사람이 하루표를 눈으로 검사하는 용도.
API 약속(contracts)에 안 들어가게 include_in_schema=False. 엔진은 고치지 않고 엔진 함수를 불러 계산한다.
"""

import json
from collections.abc import Iterator
from dataclasses import asdict
from datetime import date, datetime, time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse
from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..contracts.rest import (
    FeedbackRequest,
    FeedbackUndoRequest,
    InterestsBody,
    InterestsResponse,
    NowNextResponse,
    PreferRequest,
    ScheduleResponse,
)
from ..engine import config, zone_fav
from ..engine import planner as P
from ..engine.epg_snapshot import apply_snapshot
from ..engine.genres import genres_of
from ..engine.ingest import import_and_plan
from ..engine.ingest.table import MAX_BYTES
from ..engine.plan import Plan
from ..engine.quality import Report, check_plan
from ..engine.rules import RuleSet
from ..engine.service import (
    DayInputs,
    FeedbackRejected,
    NothingToUndo,
    ProgramNotFound,
    RuleNotFound,
    SeniorNotFound,
    clear_prefer,
    load_inputs,
    now_next,
    plan_day_of,
    record_feedback,
    schedule_for_day,
    set_prefer,
    to_items,
    undo_skip,
)
from ..engine.zone import ZoneTopic, build_zone_plan
from ..engine_v2 import switch
from ..models.db import (
    Base,
    PlanVersion,
    Program,
    Senior,
    UserRule,
    close_engine,
    init_db,
    is_shared,
    make_engine,
    make_session_factory,
)
from ..models.sample import load_sample
from ..settings import settings

DEMO_DATE = date(2026, 12, 1)  # 시연일

router = APIRouter(prefix="/api/schedules", tags=["schedules"])


def open_session(db_path: str | Path, with_epg: bool = False) -> Iterator[Session]:
    """db_path(SQLite 파일 경로 또는 PostgreSQL 주소)의 DB 를 열어 세션을 준다.
    표가 없으면 만들고, 어르신이 한 명도 없으면 샘플을 넣는다.
    with_epg 면 실제 편성표 스냅샷(engine/epg_snapshot, D68)을 샘플 위에 덮어 쓴다 (이미 있으면 그대로).
    DB 구조가 바뀐 뒤의 옛날 DB 파일이면 'pnpm sample' 로 다시 만들라고 안내한다."""
    engine = make_engine(db_path)
    try:
        init_db(engine)
        missing = [] if engine in _checked else missing_columns(engine)
        if missing:
            raise HTTPException(
                500,
                f"DB 구조가 옛날 거예요 ({', '.join(missing)} 없음). "
                "루트 폴더에서 `pnpm sample` 로 다시 만들어 주세요 (샘플을 새로 넣음). "
                "팀 공용 PostgreSQL 이면 전부 지워지니 팀에 먼저 알리고 "
                "`cd backend && uv run python scripts/load_sample.py --reset`",
            )
        if is_shared(engine):
            _checked.add(engine)  # 서버 DB 는 켜진 뒤 한 번만 검사 (요청마다 표 14개를 다시 묻지 않게)
        with make_session_factory(engine)() as session:
            if session.scalar(select(func.count()).select_from(Senior)) == 0:
                load_sample(session)
            if with_epg:
                apply_snapshot(session)
            elif config.ZONE_DEMO_EXTRAS:  # 샘플만 쓸 때: ZONE 특화 기능이 보이게 시연용 방송을 덧붙임 (D86)
                zone_fav.add_demo_programs(session)
            yield session
    finally:
        # SQLite 는 요청마다 파일 연결을 닫음 (Windows 파일 잠금 방지), 서버 DB 는 연결을 남겨 다시 씀
        close_engine(engine)


_checked: set[Engine] = set()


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
    """개발·시연 DB. 테스트 프로필이 아니면 실제 편성표 스냅샷을 씀 (테스트는 공통 샘플만)."""
    if settings.engine_db_schema:  # 팀 DB 개인 스키마 (팀원 엔진 v2 실험, d0bc3b6)
        yield from open_session(f"team:{settings.engine_db_schema}")
        return
    yield from open_session(settings.mymode_db_path, with_epg=settings.profile != "test")


FIRST_DAY, LAST_DAY = date(2000, 1, 1), date(2100, 12, 31)  # 이 밖의 날짜는 받지 않음 (레드팀 M1)


def check_day(day: date) -> date:
    if not (FIRST_DAY <= day <= LAST_DAY):
        raise HTTPException(422, f"받을 수 없는 날짜예요: {day}")
    return day


def check_at(at: datetime) -> datetime:
    """가상 시각 검사: 한국 시간·시간대 표기 없음 (명세 1절), 2000~2100년."""
    if at.tzinfo is not None:
        raise HTTPException(422, "시각에 시간대를 붙이지 말아 주세요 (한국 시간, 예: 2026-12-01T19:30:00)")
    check_day(at.date())
    return at


# ---------- 실제 데이터 넣기 (약속 밖 운영용, engine/ingest) ----------
# 파일 내용을 요청 본문에 그대로 담아 보냄 (CSV 또는 JSON). 예:
#   curl -X POST "localhost:8000/api/schedules/import/watch-logs?plan_date=2026-12-01" \
#        -H "Content-Type: text/csv" --data-binary @settop_logs.csv


async def _body(request: Request) -> bytes:
    size = request.headers.get("content-length")
    if size and size.isdigit() and int(size) > MAX_BYTES:
        raise HTTPException(413, f"파일이 너무 커요. {MAX_BYTES // 1024 // 1024}MB 이하로 나눠 주세요")
    return await request.body()


def _fmt(request: Request, fmt: str | None) -> str | None:
    if fmt:
        if fmt not in ("csv", "json"):
            raise HTTPException(422, "format 은 csv 또는 json 이에요")
        return fmt
    ctype = request.headers.get("content-type", "")
    return "json" if "json" in ctype else "csv" if "csv" in ctype else None


def _mapping(raw: str | None) -> dict[str, str] | None:
    if not raw:
        return None
    try:
        m = json.loads(raw)
    except json.JSONDecodeError:
        m = None
    if not isinstance(m, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in m.items()):
        raise HTTPException(
            422, 'mapping 은 {"원본칸": "표준칸"} 모양 JSON 이에요 (예: {"가구ID": "senior_id"})'
        )
    return m


@router.post("/import/epg", include_in_schema=False)
async def import_epg_api(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    fmt: Annotated[str | None, Query(alias="format")] = None,
    tz: str | None = None,
    mapping: str | None = None,
    dry_run: bool = False,
) -> dict:
    """편성표(방송 목록) 넣기. 필수 칸: 채널·제목·시작 (끝 또는 길이 없으면 다음 방송 시작). 결과표를 돌려줌."""
    out = import_and_plan(
        session,
        epg=await _body(request),
        fmt=_fmt(request, fmt),
        mapping=_mapping(mapping),
        tz=tz,
        dry_run=dry_run,
    )
    return jsonable_encoder(out)


@router.post("/import/watch-logs", include_in_schema=False)
async def import_watch_logs_api(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    fmt: Annotated[str | None, Query(alias="format")] = None,
    tz: str | None = None,
    mapping: str | None = None,
    plan_date: date | None = None,
    dry_run: bool = False,
    create_missing_seniors: bool = False,
) -> dict:
    """시청 기록 넣기. 필수 칸: 어르신·채널·시작·(끝 또는 본 시간). plan_date 를 주면 기록이 들어간 어르신의
    그날 하루표까지 바로 짜서 같이 돌려줌. dry_run 이면 검사·미리보기만 하고 DB 는 그대로."""
    if plan_date is not None:
        check_day(plan_date)
    out = import_and_plan(
        session,
        watch=await _body(request),
        plan_date=plan_date,
        fmt=_fmt(request, fmt),
        mapping=_mapping(mapping),
        tz=tz,
        dry_run=dry_run,
        create_missing_seniors=create_missing_seniors,
    )
    return jsonable_encoder(out)


@router.get("/{senior_id}", response_model=ScheduleResponse)
def get_schedule(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
    at: Annotated[
        datetime | None,
        Query(
            description="가상 시각 (선택). 주면 이 시각 전에 시작한 칸은 그대로 둠. 없으면 마지막 반응 시각까지만 고정"
        ),
    ] = None,
) -> ScheduleResponse:
    # 그날 마지막 반응 시각(·at)까지 지금 칸 고정 (레드팀 H1·D64, at 은 D65). 둘 다 없으면 전체 새로 짬
    if at is not None:
        check_at(at)
        senior = session.get(Senior, senior_id)
        if senior is None:
            raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
        if day is not None and plan_day_of(senior, at) != day:
            raise HTTPException(422, f"at({at:%Y-%m-%d %H:%M})이 date({day}) 하루표 시각이 아니에요")
        day = plan_day_of(senior, at)
    try:
        if switch.current() == "v2":  # 팀원 엔진 v2 (ENGINE_VERSION=v2, 기본 꺼짐)
            return switch.make_schedule(session, senior_id, check_day(day or DEMO_DATE))
        return schedule_for_day(session, senior_id, check_day(day or DEMO_DATE), at)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None


@router.get("/{senior_id}/now", response_model=NowNextResponse)
def get_now_next(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    at: Annotated[datetime, Query(description="가상 시각 (필수, 예: 2026-12-01T19:30:00)")],
) -> NowNextResponse:
    """지금·다음 방송: 저장된 하루표에서 꺼내기만 (다시 안 짬)."""
    try:
        return now_next(session, senior_id, check_at(at))
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None


@router.post("/{senior_id}/feedback", response_model=ScheduleResponse)
def post_feedback(
    senior_id: str,
    req: FeedbackRequest,
    session: Annotated[Session, Depends(get_session)],
) -> ScheduleResponse:
    """칸 반응(수락·다음에·됐다·좋아요·싫어요) 기록 → at 전에 시작한 칸은 그대로 두고 뒤만 다시 짠 하루표."""
    check_at(req.at)
    try:
        return record_feedback(session, senior_id, req)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    except FeedbackRejected as e:
        raise HTTPException(422, str(e)) from None
    except ProgramNotFound:
        raise HTTPException(404, f"없는 방송이에요: {req.program_id}") from None


@router.post("/{senior_id}/feedback/undo", response_model=ScheduleResponse)
def post_feedback_undo(
    senior_id: str,
    req: FeedbackUndoRequest,
    session: Annotated[Session, Depends(get_session)],
) -> ScheduleResponse:
    """'다음에'(오늘만 빼기) 되돌리기 → 빼기 전 하루표. 되돌릴 게 없으면 409."""
    check_at(req.at)
    try:
        return undo_skip(session, senior_id, req.program_id, req.at)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    except ProgramNotFound:
        raise HTTPException(404, f"없는 방송이에요: {req.program_id}") from None
    except NothingToUndo as e:
        raise HTTPException(409, str(e)) from None


# ── 관심사 (자녀 폰 → 엔진 첫 취향 seed_prefs) ──

INTEREST_MAX_ITEMS, INTEREST_MAX_LEN = 20, 40  # 칸마다 개수·글자 상한 (ZONE 주제와 같은 기준)


def _clean_interests(values: list[str]) -> list[str]:
    """앞뒤 공백·빈 값·중복 제거 (고른 순서 유지). 상한 넘으면 422."""
    out = list(dict.fromkeys(x.strip() for x in values if x.strip()))
    if len(out) > INTEREST_MAX_ITEMS or any(len(x) > INTEREST_MAX_LEN for x in out):
        raise HTTPException(422, f"관심사는 칸마다 {INTEREST_MAX_ITEMS}개·{INTEREST_MAX_LEN}자까지예요")
    return out


def _interests_response(session: Session, senior: Senior) -> InterestsResponse:
    seed = senior.seed_prefs or {}
    choices = {g for gs in session.scalars(select(Program.genres)) for g in gs or []}
    choices |= set(session.scalars(select(Program.genre).distinct()))
    return InterestsResponse(
        senior_id=senior.id,
        genres=list(seed.get("genres") or []),
        series=list(seed.get("series") or []),
        cast=list(seed.get("cast") or []),
        pref_source=senior.pref_source,
        set_on=seed.get("set_on"),
        genre_choices=sorted(choices),
    )


def _senior_or_404(session: Session, senior_id: str) -> Senior:
    senior = session.get(Senior, senior_id)
    if senior is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    return senior


@router.get("/{senior_id}/interests", response_model=InterestsResponse)
def get_interests(senior_id: str, session: Annotated[Session, Depends(get_session)]) -> InterestsResponse:
    """지금 저장된 관심사 + 고를 수 있는 장르."""
    return _interests_response(session, _senior_or_404(session, senior_id))


@router.put("/{senior_id}/interests", response_model=InterestsResponse)
def put_interests(
    senior_id: str, req: InterestsBody, session: Annotated[Session, Depends(get_session)]
) -> InterestsResponse:
    """관심사 통째로 바꾸기 (언제든). 바꾼 날 하루표부터 반영, 며칠은 고른 장르 맛보기 1칸 (D73).
    다 비우면 기본값 없이 기록만으로."""
    senior = _senior_or_404(session, senior_id)
    try:
        set_on = check_day(date.fromisoformat(req.date)).isoformat()
    except ValueError:
        raise HTTPException(422, f"받을 수 없는 날짜예요: {req.date}") from None
    seed: dict = {k: _clean_interests(getattr(req, k)) for k in ("series", "cast", "genres")}
    picked = any(seed.values())
    senior.pref_source = ("self" if req.by == "senior" else "child") if picked else "none"
    senior.seed_prefs = {**seed, "set_on": set_on}  # 새 dict 로 바꿔 넣어야 JSON 칸 변경이 저장됨
    session.commit()
    return _interests_response(session, senior)


@router.post("/{senior_id}/rules/prefer", response_model=ScheduleResponse)
def post_prefer(
    senior_id: str,
    req: PreferRequest,
    session: Annotated[Session, Depends(get_session)],
) -> ScheduleResponse:
    """시간대 장르 규칙 ("아침엔 뉴스", D69) 저장 → at 전에 시작한 칸은 그대로 두고 뒤만 다시 짠 하루표."""
    check_at(req.at)
    genre = req.genre.strip()
    if not genre:
        raise HTTPException(422, "장르를 말해 주세요")
    if req.from_time == req.to_time:
        raise HTTPException(422, "시작과 끝 시각이 같아요")
    try:
        return set_prefer(session, senior_id, genre, req.from_time, req.to_time, req.at)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None


@router.delete("/{senior_id}/rules/prefer", response_model=ScheduleResponse)
def delete_prefer(
    senior_id: str,
    genre: str,
    at: datetime,
    session: Annotated[Session, Depends(get_session)],
) -> ScheduleResponse:
    """시간대 장르 규칙 끄기 (기록은 남김) → at 뒤만 다시 짠 하루표. 켜진 규칙이 없으면 404."""
    check_at(at)
    try:
        return clear_prefer(session, senior_id, genre.strip(), at)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    except RuleNotFound:
        raise HTTPException(404, f"켜진 시간대 규칙이 없어요: {genre}") from None


# ── 개발용 엔진 확인 화면 ──

VIEW_HTML = Path(__file__).parent / "views" / "schedule_view.html"
DATA_SLOT = "__VIEW_DATA__"
MISSED_REASONS = P.DROP_REASONS
LABELS = {  # 기준표 v3 (backend/app/engine/QUALITY.md)
    "M1": "칸 겹침 없음·시간 순",
    "M2": "'안 볼래' 0 · '챙겨 줘' 100%",
    "M3": "시청 시간대·취침 지킴",
    "M4": "같은 시리즈 하루 1번",
    "M5": "이유 = 실제 근거",
    "M6": "같은 입력 → 같은 하루표",
    "M7": "LG 가 방송을 안 밀어냄",
    "M8": "채널 번호 없는 방송 없음",
    "M9": "빈 하루표 아님 (후보가 있으면)",
    "S1": "오늘의 대표 방송",
    "S2": "한 장르 비율",
    "S3": "하루 시간 상한",
    "S9": "LG 콘텐츠 기준",
    "S10": "LG 칸 < 방송 칸",
    "S8": "채널 전환",
    "S4": "같은 장르 3연속 없음",
    "S5": "새로 추천 1칸",
    "S6": "첫 칸 30분 안",
}


@router.post("/{senior_id}/unpause", include_in_schema=False)
def unpause_series(
    senior_id: str,
    series: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
) -> dict:
    """개발용(약속 밖): 반복 거절로 쉬어가는 시리즈 되돌리기 — 그날까지의 거절은 잊고 다시 후보로 (user_rules unpause)."""
    if session.get(Senior, senior_id) is None:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
    rule = UserRule(
        senior_id=senior_id,
        kind="unpause",
        target_type="series",
        target=series,
        date=(day or DEMO_DATE).isoformat(),
    )
    session.add(rule)
    session.commit()
    return {"ok": True}


@router.get("/{senior_id}/view", response_class=HTMLResponse, include_in_schema=False)
def view_schedule(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    day: Annotated[date | None, Query(alias="date")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 5,
) -> HTMLResponse:
    day = day or DEMO_DATE
    try:
        if switch.current() == "v2":  # 팀원 엔진 v2 확인 화면
            from ..engine_v2.view import build_view_data as v2_view_data

            schedule = switch.make_schedule(session, senior_id, day)
            data = v2_view_data(session, senior_id, day, schedule, limit)
            blob = json.dumps(data, ensure_ascii=False).replace("<", r"\u003c")
            return HTMLResponse(VIEW_HTML.read_text(encoding="utf-8").replace(DATA_SLOT, blob))
        inputs = load_inputs(session, senior_id, day)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    plan, report = check_plan(
        inputs.programs,
        inputs.lg_contents,
        inputs.senior,
        inputs.profile,
        inputs.rules,
        day,
        inputs.numbered_channels,
    )
    schedule = ScheduleResponse(
        senior_id=senior_id, date=day.isoformat(), items=to_items(session, plan)
    )  # 하루 전체를 새로 짠 판정용 결과. 저장은 안 함 (저장본·지금 칸 고정을 깨지 않게, D64)
    data = build_view_data(session, inputs, plan, report, schedule, limit)
    # JSON 안의 "<" 를 \u003c 로 바꿔 </script> 가 데이터 중간에서 태그를 닫지 못하게 함
    blob = json.dumps(data, ensure_ascii=False).replace("<", r"\u003c")
    return HTMLResponse(VIEW_HTML.read_text(encoding="utf-8").replace(DATA_SLOT, blob))


def build_view_data(
    session: Session,
    inputs: DayInputs,
    plan: Plan,
    report: Report,
    schedule: ScheduleResponse,
    limit: int = 5,
) -> dict:
    """화면에 뿌릴 데이터: 기준표 판정, 가치 지표, 취향 요약, 하루표, 빠진 방송과 이유 (엔진 기록 그대로)."""
    senior, profile = inputs.senior, inputs.profile
    series_title = {p.series_key: p.title for p in inputs.programs}
    used = sum((i.end - i.start).total_seconds() / 60 for i in schedule.items)  # 하루표 전체 (기준표 S3)
    return {
        "senior": {
            "id": senior.id,
            "name": senior.name,
            "wake": senior.wake_time,
            "sleep": senior.sleep_time,
        },
        "date": inputs.day.isoformat(),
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
            "pref_source": senior.pref_source,
        },
        "floor": round(plan.floor, 3),
        "budget": {
            "limit_min": round(plan.budget_min),
            "focus_min": round(inputs.profile.focus_budget_min or plan.budget_min),
            "used_min": round(used),
            "lower_min": round(plan.budget_min * P.config.BUDGET_LOWER_RATIO),
        },
        "viewing_hours": hour_ranges(plan.hours),
        "tiers": {h: profile.tier(h) for h in range(24)},
        "pattern_known": profile.pattern_known,
        "rests": [{"start": a.isoformat(), "end": b.isoformat()} for a, b in plan.rests],
        "idle": [{"start": a.isoformat(), "end": b.isoformat(), "why": why} for a, b, why in plan.idle],
        "quality": {
            part: [
                {"code": c, "label": LABELS[c], "ok": chk.ok, "detail": chk.detail}
                for c, chk in checks.items()
            ]
            for part, checks in (("must", report.must), ("goals", report.goals))
        },
        "metrics": report.metrics,
        "hint": "관심사를 고르면 더 잘 맞춰요" if not plan.knows_taste else "",
        "items": [i.model_dump(mode="json") for i in schedule.items],
        "roles": {e.program_id: e.role for e in plan.entries},
        "paused": [
            {"series_key": k, "title": series_title.get(k, k), "until": until.isoformat()}
            for k, until in sorted(profile.paused.items())
        ],
        "fixed_breaks": list(senior.fixed_breaks or []),
        "versions": [
            {
                "version": v.version,
                "at": v.created_at.isoformat(timespec="seconds"),
                "reason": v.reason,
                "changes": v.changes,
            }
            for v in session.scalars(
                select(PlanVersion)
                .where(PlanVersion.senior_id == senior.id, PlanVersion.date == inputs.day.isoformat())
                .order_by(PlanVersion.version.desc())
                .limit(10)
            )
        ],
        "missed": find_missed(inputs, plan, limit),
    }


def hour_ranges(hours: set[int]) -> list[str]:
    """{9, 10, 11, 19, 20} → ["09–12시", "19–21시"] (끝 시각은 그 시각 전까지)."""
    out, run = [], []
    for h in sorted(hours):
        if run and h != run[-1] + 1:
            out.append(f"{run[0]:02d}–{run[-1] + 1:02d}시")
            run = []
        run.append(h)
    if run:
        out.append(f"{run[0]:02d}–{run[-1] + 1:02d}시")
    return out


def _top3(d: dict[str, float]) -> list[tuple[str, float]]:
    return [(k, round(v, 3)) for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0])) if v > 0][:3]


def find_missed(inputs: DayInputs, plan: Plan, limit: int = 5) -> list[dict]:
    """오늘 편성 중 하루표에 없는 방송을 점수 순으로. 빠진 이유는 엔진이 배치하며 남긴 기록(Plan.dropped)."""
    planned = {e.program_id for e in plan.entries}
    out = []
    for p in sorted(inputs.programs, key=lambda p: (-plan.scores.get(p.id, 0.0), p.start, p.id)):
        if p.id in planned:
            continue
        why = plan.dropped.get(p.id, P.OVERLAP)
        out.append(
            {
                "program_id": p.id,
                "series_key": p.series_key,
                "channel_id": p.channel_id,
                "title": p.title,
                "start": p.start.isoformat(),
                "end": p.end.isoformat(),
                "score": round(plan.scores.get(p.id, 0.0), 3),
                "why": why,
                "detail": _detail(why, p, inputs, plan),
            }
        )
        if len(out) == limit:
            break
    return out


def _detail(why: str, p: Program, inputs: DayInputs, plan: Plan) -> str:
    senior = inputs.senior
    if why == P.OUT_OF_DAY:
        wake, _ = P.wake_and_sleep(senior, inputs.day)
        return f"기상 {senior.wake_time} 전" if p.start < wake else f"취침 {senior.sleep_time} 후"
    if why == P.BY_RULE:
        return _rule_detail(p, inputs.rules)
    if why == P.OFF_HOURS:
        return "평소 TV 를 켜는 시각: " + ", ".join(hour_ranges(plan.hours))
    if why == P.BELOW_FLOOR:
        return f"기준점 {plan.floor:.3f} 미만"
    if why in (P.OVERLAP, P.PIN_CLASH):
        hits = [e.title for e in plan.picks() if e.start < p.end and p.start < e.end]
        return "겹치는 방송: " + ", ".join(hits) if hits else "배치에서 밀림"
    return {
        P.NO_TASTE: "취향을 몰라 새 회차·생방송만 골라요",
        P.TOO_SHORT: f"{P.config.MIN_SLOT_MIN}분보다 짧은 방송은 칸으로 안 넣어요",
        P.HIDDEN_CHANNEL: "외국어·학습 채널은 직접 보신 적이 있거나 챙겨 달라고 하신 분에게만",
        P.NO_NUMBER: "리모컨 채널 번호가 없는 채널이라 틀어 드릴 수 없음",
        P.GENRE_SWAP: "다시 배치해도 장르 비율이 상한을 넘어서, 이 칸은 다른 장르 LG 콘텐츠로 바꿈",
        P.FIXED_BREAK: "매일 비우는 시간: " + ", ".join(inputs.senior.fixed_breaks or []),
        P.PAUSED: f"최근 {P.config.REJECT_WINDOW_DAYS}일에 {P.config.REJECT_COUNT}번 건너뛰셔서 "
        f"{inputs.profile.paused.get(p.series_key, inputs.day):%m/%d} 전까지 쉬어 가요",
        P.LEFT_ON: "평소 틀어만 두시는 방송 — 집중 시청 말고 배경 편성 후보",
        P.SAME_SERIES: "같은 시리즈가 이미 하루표에 있어요",
        P.BUDGET: f"하루 시간 상한 {plan.budget_min:.0f}분",
        P.DIVERSITY: "한 장르 비율·같은 장르 연속 조건",
        P.BUDGET_AND_DIVERSITY: f"하루 시간 상한 {plan.budget_min:.0f}분 + 장르 조건",
        P.CHANNEL: "앞 칸과 같은 채널 방송으로 바꿈",
    }.get(why, "")


def _rule_detail(p: Program, rules: RuleSet) -> str:
    if not rules.allows_start(p.start):
        return '"오늘은 그만 볼래" 이후'
    if rules.blocks(p.series_key, []):  # 장르 빼고 시리즈만으로도 막히는지
        return f"뺀 프로그램 ({p.series_key})"
    return f"뺀 장르 ({', '.join(g for g in genres_of(p) if rules.blocks(None, [g]))})"


@router.get("/{senior_id}/zone/view", include_in_schema=False)
def view_zone(
    senior_id: str,
    session: Annotated[Session, Depends(get_session)],
    genres: str = "",
    series: str = "",
    cast: str = "",
    keywords: str = "",
    day: Annotated[date | None, Query(alias="date")] = None,
    now: Annotated[str | None, Query(pattern=r"^\d{2}:\d{2}$")] = None,
) -> dict:
    """개발용(약속 밖): ZONE 편성표 확인 (Z1, D58). 하루표 저장(plan_items)은 안 바뀜. 값은 쉼표로 여러 개."""
    day = day or DEMO_DATE
    try:
        inputs = load_inputs(session, senior_id, day)
    except SeniorNotFound:
        raise HTTPException(404, f"없는 어르신이에요: {senior_id}") from None
    split = lambda text: tuple(x.strip() for x in text.split(",") if x.strip())
    topic = ZoneTopic(
        name="ZONE", genres=split(genres), series=split(series), cast=split(cast), keywords=split(keywords)
    )
    at = datetime.combine(day, time.fromisoformat(now or inputs.senior.wake_time))
    plan = build_zone_plan(inputs, topic, at)
    return {
        "senior_id": senior_id,
        "now": at.isoformat(),
        "topic": asdict(topic),
        "items": [
            {
                "start": e.start.isoformat(),
                "end": e.end.isoformat(),
                "kind": e.kind,
                "program_id": e.program_id,
                "title": e.title,
                "channel_id": e.channel_id,
                "score": round(e.score, 3),
                "reason": e.reason,
            }
            for e in plan.entries
        ],
        "notes": plan.notes,
        "dropped": plan.dropped,
    }


# 합격표 화면 (관리자용, api/report.py): 이 라우터에 붙여서 main.py 를 고치지 않고 등록
from .report import router as report_router

router.include_router(report_router)

# 써 볼수록 바뀌는 하루표 — 가상 어르신 날짜 흐름 (api/journey.py): 같은 방법으로 등록
from .journey import router as journey_router

router.include_router(journey_router)

# ZONE 저장·API (Z2, api/zones.py): 같은 방법으로 등록
from .zones import router as zones_router

router.include_router(zones_router)

# 안내 음성 TTS·목소리 선택 (D75, api/voice.py): 같은 방법으로 등록
from .voice import router as voice_router

router.include_router(voice_router)

# Performance Tracker 고객경험 지표 (api/tracker.py): 같은 방법으로 등록
from .tracker import router as tracker_router

router.include_router(tracker_router)

# AI 시청 도우미 · 소리 설정 · 편성 변경 안내 (D82, api/assistant.py): 같은 방법으로 등록
from .assistant import router as assistant_router

router.include_router(assistant_router)

# ZONE별 AI — 도우미 카드·찜 (D84, api/agents.py): 같은 방법으로 등록
from .agents import router as agents_router

router.include_router(agents_router)
