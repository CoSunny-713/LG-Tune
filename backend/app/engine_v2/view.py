"""확인 화면(/api/schedules/{id}/view) 데이터를 v2 판정으로 만든다. 모양은 v1 화면과 같다."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import ScheduleResponse
from ..models.db import Senior
from .planner import judge
from .service import load_inputs


def _top3(d: dict[str, float]) -> list[tuple[str, float]]:
    return [(k, round(v, 3)) for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0])) if v > 0][:3]


def build_view_data(
    session: Session, senior_id: str, day: date, schedule: ScheduleResponse, limit: int = 5
) -> dict:
    x = load_inputs(session, senior_id, day)
    judged, floor = judge(x.programs, x.senior, x.profile, x.rules, day, x.extra)
    series_title = {p.series_key: p.title for p in x.programs}
    planned = {i.program_id for i in schedule.items}
    picks = [i for i in schedule.items if i.kind == "pick"]
    missed = []
    for j in sorted(judged, key=lambda j: (-j.score, j.program.start, j.program.id)):
        p = j.program
        if p.id in planned:
            continue
        why = j.why_out or "겹침"
        if why == "겹침":
            hits = [i.title for i in picks if i.start < p.end and p.start < i.end]
            detail = "겹치는 방송: " + ", ".join(hits) if hits else "배치에서 밀림"
        else:
            detail = why
        missed.append(
            {
                "program_id": p.id,
                "series_key": p.series_key,
                "channel_id": p.channel_id,
                "title": p.title,
                "start": p.start.isoformat(),
                "end": p.end.isoformat(),
                "score": round(j.score, 3),
                "why": why,
                "detail": detail,
            }
        )
        if len(missed) == limit:
            break
    base = x.profile.base
    return {
        "senior": {
            "id": x.senior.id,
            "name": x.senior.name,
            "wake": x.senior.wake_time,
            "sleep": x.senior.sleep_time,
        },
        "date": day.isoformat(),
        "seniors": [
            {"id": s.id, "name": s.name} for s in session.scalars(select(Senior).order_by(Senior.id))
        ],
        "profile": {
            "series": [{"name": series_title.get(k, k), "value": v} for k, v in _top3(base.series)],
            "cast": [{"name": k, "value": v} for k, v in _top3(x.profile.cast_scores())],
            "genre": [{"name": k, "value": v} for k, v in _top3(base.genre)],
            "timeslot": [{"name": k, "value": v} for k, v in _top3(base.timeslot)],
            "n_logs": x.profile.n_logs,
            "history_share": round(base.history_share, 3),
        },
        "floor": round(floor, 3),
        "items": [i.model_dump(mode="json") for i in schedule.items],
        "missed": missed,
        "engine": "v2",
    }
