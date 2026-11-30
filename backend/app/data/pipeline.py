"""하루치 편성표 수집 전체 순서.

받기 → 원본 저장(raw_responses) → 정리 → 출처별 저장(src_channels·src_programs) → 짝짓기 → 보강 → 공통 DB 넣기

- 세션 두 개: collect(수집 DB, A 내부용) / session(공통 DB, 엔진이 보는 channels·programs)
- 실행마다 collect_runs 에 한 줄 기록

실패 시:
- U+ 실패 → 스카이라이프만으로 (TODO: normalize_skylife)
- 둘 다 실패 → 전날 저장본으로 (TODO: raw_store.latest_before)
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy.orm import Session

from . import load as loader
from . import merge as merger
from .collect_db import CollectRun, SrcChannel, SrcProgram, upsert
from .enrich import cast
from .normalize import ChannelDraft, ProgramDraft, normalize_uplus
from .raw_store import save_raw
from .sources import ScheduleSource, SourceError

log = logging.getLogger(__name__)


@dataclass
class RunResult:
    day: date
    used: str  # "uplus+skylife" | "uplus" | "skylife" | "previous"
    run_id: int
    counts: dict[str, int] = field(default_factory=dict)


def run(
    day: date,
    session: Session,
    collect: Session,
    uplus: ScheduleSource,
    skylife: ScheduleSource,
) -> RunResult:
    """그날 편성표를 받아 수집 DB 와 공통 DB 에 넣는다."""
    run_row = CollectRun(day=day.isoformat())
    collect.add(run_row)
    collect.commit()
    try:
        u_raw = _try_fetch(uplus, day, collect, run_row.id)
        s_raw = _try_fetch(skylife, day, collect, run_row.id)

        if u_raw is None:
            if s_raw is None:
                raise NotImplementedError("둘 다 실패 → 전날 저장본 대체는 아직 구현 전")
            raise NotImplementedError("U+ 실패 → 스카이라이프만 쓰기는 아직 구현 전")

        channels, programs = normalize_uplus(u_raw)
        save_sources(collect, "uplus", channels, programs)
        used = "uplus"
        if s_raw is not None:
            programs = merger.merge(programs, [])  # TODO: normalize_skylife(s_raw) 결과로 짝짓기
            used = "uplus+skylife"
        programs = cast.add_cast(programs)
        counts = loader.load(session, channels, programs)
    except Exception as e:
        run_row.status, run_row.error, run_row.finished_at = "failed", repr(e), datetime.now()
        collect.commit()
        raise

    run_row.status = "ok" if used == "uplus+skylife" else "partial"
    run_row.used, run_row.counts, run_row.finished_at = used, counts, datetime.now()
    collect.commit()
    return RunResult(day=day, used=used, run_id=run_row.id, counts=counts)


def save_sources(
    collect: Session, source: str, channels: list[ChannelDraft], programs: list[ProgramDraft]
) -> None:
    """정리한 채널·방송을 출처별 표에 덮어쓰기로 저장한다."""
    upsert(
        collect,
        SrcChannel,
        [
            {
                "source": source,
                "src_id": c.id,
                "name": c.name,
                "number": c.number,
                "genre": c.genre,
                "is_candidate": c.is_candidate,
                "channel_id": c.id,
            }
            for c in channels
        ],
        keys=["source", "src_id"],
    )
    upsert(
        collect,
        SrcProgram,
        [
            {
                "source": source,
                "src_channel_id": p.channel_id,
                "start": p.start,
                "end": None if source == "uplus" else p.end,  # U+ 원본에는 끝 시각이 없음
                "raw_title": p.title,
                "title": p.clean_title or p.title,
                "episode": p.episode,
                "description": p.description,
                "rating": p.rating,
                "genre": p.raw_genre,
                "cast": p.cast,
            }
            for p in programs
        ],
        keys=["source", "src_channel_id", "start"],
    )
    collect.commit()


def _try_fetch(source: ScheduleSource, day: date, collect: Session, run_id: int) -> dict | None:
    """받아서 원본을 저장한다. 실패하면 기록만 남기고 None."""
    try:
        raw = source.fetch(day)
    except (SourceError, NotImplementedError) as e:
        log.warning("%s 수집 실패: %s", source.name, e)
        return None
    save_raw(collect, source.name, day.isoformat(), raw, run_id=run_id)
    collect.commit()
    return raw
