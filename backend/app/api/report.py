"""합격표 화면 (관리자용): GET /api/schedules/report/scorecard

판정은 engine/report.py 가 quality.py 결과를 모은 것 그대로. 하루표 라우터(schedules.py)에 붙어서 등록됨 (main.py 수정 없음).
"""

import json
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from ..engine.report import build_report

router = APIRouter(prefix="/report")
REPORT_HTML = Path(__file__).parent / "views" / "report_view.html"
DATA_SLOT = "__REPORT_DATA__"


@router.get("/scorecard", response_class=HTMLResponse, include_in_schema=False)
def scorecard() -> HTMLResponse:
    # JSON 안의 "<" 를 < 로 바꿔 </script> 가 데이터 중간에서 태그를 닫지 못하게 함
    blob = json.dumps(build_report(), ensure_ascii=False).replace("<", "\\u003c")
    return HTMLResponse(REPORT_HTML.read_text(encoding="utf-8").replace(DATA_SLOT, blob))
