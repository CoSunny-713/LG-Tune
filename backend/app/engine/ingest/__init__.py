"""실제 데이터 넣는 통로: 편성표·시청 기록 파일(CSV·JSON) → DB → 바로 하루표.

    from app.engine.ingest import import_and_plan
    out = import_and_plan(session, watch=open("logs.csv","rb").read(), epg=..., plan_date=date(2026,12,1))

API: POST /api/schedules/import/epg · POST /api/schedules/import/watch-logs (schedules.py)
명령줄: uv run python -m app.engine.ingest --watch logs.csv [--epg epg.csv] [--plan 2026-12-01] [--dry-run]
순서는 항상 편성표 먼저 → 시청 기록 (기록을 편성표와 맞춰 시리즈·장르를 붙이므로).
"""

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from ...contracts.rest import ScheduleResponse
from ..planner import build_plan
from ..service import SeniorNotFound, load_inputs, make_schedule, to_items
from .epg import import_epg
from .report import ImportReport
from .watch import import_watch_logs

__all__ = ["ImportReport", "import_and_plan", "import_epg", "import_watch_logs"]


def import_and_plan(
    session: Session,
    watch: bytes | None = None,
    epg: bytes | None = None,
    plan_date: date | None = None,
    seniors: list[str] | None = None,
    fmt: str | None = None,
    mapping: dict[str, str] | None = None,
    tz: str | None = None,
    dry_run: bool = False,
    create_missing_seniors: bool = False,
) -> dict[str, Any]:
    """편성표 → 시청 기록 순으로 넣고, plan_date 를 주면 기록이 들어간 어르신(또는 seniors)의 그날 하루표를 바로 짠다.
    dry_run 이면 끝에 전부 되돌림 (하루표도 '이렇게 나온다'를 보여 주기만). 파일이 깨져도 예외 대신 결과표에 이유."""
    out: dict[str, Any] = {}
    try:
        if epg is not None:
            out["epg"] = import_epg(session, epg, fmt, mapping, tz, dry_run)
            session.flush()
        if watch is not None:
            out["watch_logs"] = import_watch_logs(
                session, watch, fmt, mapping, tz, dry_run, create_missing_seniors
            )
            session.flush()
        if plan_date is not None:
            who = (
                seniors if seniors is not None else (out["watch_logs"].seniors if "watch_logs" in out else [])
            )
            out["schedules"] = {}
            for sid in who:
                try:
                    out["schedules"][sid] = (
                        _preview(session, sid, plan_date)
                        if dry_run
                        else make_schedule(session, sid, plan_date, reason="데이터 넣은 뒤")
                    )
                except SeniorNotFound:
                    out["schedules"][sid] = None
        if dry_run:
            session.rollback()
        else:
            session.commit()
    except Exception:
        session.rollback()
        raise
    return out


def _preview(session: Session, senior_id: str, day: date) -> ScheduleResponse:
    """저장 없이 하루표만 계산 (dry_run 용 — make_schedule 은 저장·commit 함)."""
    i = load_inputs(session, senior_id, day)
    plan = build_plan(i.programs, i.lg_contents, i.senior, i.profile, i.rules, i.day, i.numbered_channels)
    return ScheduleResponse(senior_id=senior_id, date=day.isoformat(), items=to_items(session, plan))
