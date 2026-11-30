"""원본 응답 저장소: 수집 DB 의 raw_responses 표.

- 받은 그대로 저장한다 (나중에 정리 규칙을 고쳐도 다시 받지 않고 재처리하려고).
- 같은 출처·종류·키(날짜 또는 TMDB ID)면 최신으로 덮어쓴다.
- 둘 다 실패한 날은 가장 최근 저장본으로 진행한다 (pipeline.py).
"""

from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .collect_db import RawResponse, upsert

REPO_ROOT = Path(__file__).resolve().parents[3]


def save_raw(
    session: Session,
    source: str,
    key: str,
    payload: dict[str, Any],
    kind: str = "schedule",
    run_id: int | None = None,
    fetched_at: datetime | None = None,
) -> None:
    """원본 하나를 저장한다 (덮어쓰기). 편성표는 key = 날짜 YYYY-MM-DD.

    다시 받아 덮어쓸 때도 fetched_at 을 새 수집 시각으로 바꾼다 (안 주면 지금 시각).
    """
    upsert(
        session,
        RawResponse,
        [
            {
                "source": source,
                "kind": kind,
                "key": key,
                "payload": payload,
                "run_id": run_id,
                "fetched_at": fetched_at or datetime.now(),
            }
        ],
        keys=["source", "kind", "key"],
    )


def load_raw(session: Session, source: str, key: str, kind: str = "schedule") -> dict[str, Any] | None:
    """저장된 원본. 없으면 None."""
    row = session.scalar(
        select(RawResponse).where(
            RawResponse.source == source, RawResponse.kind == kind, RawResponse.key == key
        )
    )
    return row.payload if row else None


def latest_before(session: Session, day: date) -> tuple[date, dict[str, dict[str, Any]]] | None:
    """day 보다 앞선 날 중 가장 최근 편성표 저장본 {출처: 원본}. 없으면 None.

    TODO: 전날 저장본의 날짜를 오늘로 옮겨 쓰는 규칙 (5일치라 오늘 분이 들어 있을 수 있음) 정하기.
    """
    raise NotImplementedError("전날 저장본 대체는 아직 구현 전")
