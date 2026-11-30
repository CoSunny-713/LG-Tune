"""Performance Tracker (고객경험 지표, 심사 11번): 계산은 engine/tracker.py.

GET /api/schedules/tracker/metrics?from=&to=&senior_id=&demo=  → 지표 JSON
GET /api/schedules/tracker/dashboard?(같은 값)                  → 눈으로 확인하는 화면
demo=true 면 메모리 DB 의 시연용 가상 기록 (실제 고객 결과 아님, 개발 DB 안 건드림).
하루표 라우터(schedules.py)에 붙어서 등록 (main.py 수정 없음). 엔진 품질 합격표(report.py)와 따로.
"""

import json
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..engine.tracker import DEMO_FROM, DEMO_LABEL, DEMO_TO, LIVE_LABEL, compute_tracker, demo_session
from ..models.db import Senior
from .schedules import (  # schedules.py 맨 끝에서 이 파일을 붙임 (그때 이미 정의됨)
    DEMO_DATE,
    check_day,
    get_session,
)

router = APIRouter(prefix="/tracker")
VIEW_HTML = Path(__file__).parent / "views" / "tracker_view.html"
DATA_SLOT = "__TRACKER_DATA__"
MAX_DAYS = 92  # 한 번에 보는 기간 상한


def _build(session: Session, senior_id: str | None, start: date | None, end: date | None, demo: bool) -> dict:
    if demo:
        start, end = start or DEMO_FROM, end or DEMO_TO
    else:
        start, end = start or DEMO_DATE, end or start or DEMO_DATE
    check_day(start), check_day(end)
    if end < start:
        raise HTTPException(422, "to 가 from 보다 앞이에요")
    if (end - start).days >= MAX_DAYS:
        raise HTTPException(422, f"기간은 {MAX_DAYS}일까지예요")

    def run(s: Session) -> dict:
        if senior_id and s.get(Senior, senior_id) is None:
            raise HTTPException(404, f"없는 어르신이에요: {senior_id}")
        return compute_tracker(s, senior_id, start, end)

    if demo:
        with demo_session() as s:
            out = run(s)
    else:
        out = run(session)
    return {**out, "source": "demo" if demo else "live", "source_label": DEMO_LABEL if demo else LIVE_LABEL}


@router.get("/metrics", include_in_schema=False)
def metrics(
    session: Annotated[Session, Depends(get_session)],
    senior_id: str | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    demo: bool = False,
) -> dict:
    return _build(session, senior_id, start, end, demo)


@router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
def dashboard(
    session: Annotated[Session, Depends(get_session)],
    senior_id: str | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    demo: bool = False,
) -> HTMLResponse:
    # JSON 안의 "<" 를 이스케이프해 </script> 가 데이터 중간에서 태그를 닫지 못하게 함 (report.py 와 같음)
    blob = json.dumps(_build(session, senior_id, start, end, demo), ensure_ascii=False).replace(
        "<", "\\u003c"
    )
    return HTMLResponse(VIEW_HTML.read_text(encoding="utf-8").replace(DATA_SLOT, blob))
