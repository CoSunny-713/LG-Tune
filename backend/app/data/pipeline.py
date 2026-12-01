"""하루치 편성표 수집 전체 순서 (지금은 U+ → 수집 DB 까지).

받기 → 원본 저장(raw_responses) → 정리 → 출처별 저장(src_channels·src_programs)

- 채널 목록은 하루 1번 저장 (kind="channels", key=날짜)
- 채널별 편성은 채널마다 저장 (kind="schedule", key="날짜:채널ID"), 중복 채널 목록은 뺀 원본
- 한 채널이 실패해도 나머지는 계속. 실패 채널은 collect_runs.counts["failed_channels"] 에 기록
- 같은 채널·같은 날을 다시 받으면 그날 옛 방송 줄을 지우고 새로 넣는다
  (단, 일부 방송의 시작 시각이 없으면 지우지 않고 덮어쓰기만. 요청 날짜와 다른 항목은 넣지 않음)
- 채널별 원본은 정리 전에 먼저 저장 (정리에 실패해도 원인을 볼 수 있게)
- 그 밖의 오류는 실행 기록을 failed 로 닫은 뒤 다시 던진다 (running 으로 남기지 않음)
- 실행마다 collect_runs 에 한 줄 (ok: 전부 성공 / partial: 일부 채널 실패 / failed: 채널 목록부터 실패)

아직 안 함 (다음 이슈):
- 공통 DB(channels·programs) 넣기 — 후보 채널 규칙과 함께 (load.py 는 그대로 둠)
- 스카이라이프 (#29), 짝짓기(merge.py), 보강(enrich/), 실패 시 전날 저장본 대체
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .collect_db import CollectRun, RawResponse, SrcChannel, SrcProgram, upsert
from .normalize import ChannelDraft, ProgramDraft, normalize_uplus_channels, normalize_uplus_schedule
from .raw_store import save_raw
from .sources import SourceError

log = logging.getLogger(__name__)


class ChannelScheduleSource(Protocol):
    """채널 목록 + 채널별 편성을 주는 출처 (U+ 모양). 진짜·가짜 모두 이 모양."""

    name: str

    def fetch_channels(self, day: date) -> dict[str, Any]: ...

    def fetch_schedule(self, channel_id: str, day: date) -> dict[str, Any]: ...


@dataclass
class RunResult:
    day: date
    run_id: int
    status: str  # ok | partial | failed
    channels: int = 0
    programs: int = 0
    empty_channels: list[str] = field(default_factory=list)  # 받았는데 그날 편성이 없는 채널
    # 일부 방송의 시작 시각이 없던 채널: 옛 줄을 지우지 않고 덮어쓰기만 함 (빠진 방송을 잃지 않게)
    incomplete_channels: list[str] = field(default_factory=list)
    other_day_items: int = 0  # 요청 날짜와 다른 날짜라 넣지 않은 항목 수
    failed_channels: list[str] = field(default_factory=list)
    seconds: float = 0.0


def run(
    day: date,
    collect: Session,
    uplus: ChannelScheduleSource,
    progress: Callable[[int, int, ChannelDraft], None] | None = None,
) -> RunResult:
    """그날 U+ 편성표를 받아 수집 DB 에 넣는다."""
    t0 = time.monotonic()
    run_row = CollectRun(day=day.isoformat(), used=uplus.name)
    collect.add(run_row)
    collect.commit()
    result = RunResult(day=day, run_id=run_row.id, status="failed")

    stage = "채널 목록"
    try:
        ch_raw = uplus.fetch_channels(day)
        save_raw(collect, uplus.name, day.isoformat(), ch_raw, kind="channels", run_id=run_row.id)
        collect.commit()  # 정리에 실패해도 원본은 남김
        channels = normalize_uplus_channels(ch_raw)
        save_channels(collect, uplus.name, channels)
        result.channels = len(channels)
        collect.commit()

        stage = "채널별 편성"
        for i, ch in enumerate(channels, start=1):
            if progress:
                progress(i, len(channels), ch)
            try:
                raw = uplus.fetch_schedule(ch.id, day)
            except SourceError as e:
                _channel_failed(result, ch, e)
                continue
            key = f"{day.isoformat()}:{ch.id}"
            save_raw(collect, uplus.name, key, raw, kind="schedule", run_id=run_row.id)
            collect.commit()  # 원본 먼저 저장 → 정리에 실패해도 원인을 볼 수 있음
            try:
                skipped: dict[str, int] = {}
                programs = normalize_uplus_schedule(raw, ch.id, day, stats=skipped)
            except (KeyError, TypeError, ValueError, AttributeError) as e:  # 칸 모양이 이상한 항목
                _channel_failed(result, ch, e)
                continue
            result.other_day_items += skipped.get("other_day", 0)
            if skipped.get("no_start"):
                log.warning(
                    "채널 %s(%s): 시작 시각 없는 방송 %d편 → 옛 줄 유지", ch.id, ch.name, skipped["no_start"]
                )
                result.incomplete_channels.append(ch.id)
                save_programs(collect, uplus.name, programs)
            else:
                replace_programs(collect, uplus.name, ch.id, day, programs)
            collect.commit()  # 채널마다 저장 → 중간에 멈춰도 받은 만큼은 남음
            result.programs += len(programs)
            if not programs:
                result.empty_channels.append(ch.id)
    except Exception as e:
        # 어떤 오류든 실행 기록을 running 으로 남기지 않는다
        collect.rollback()
        result.status = "failed"
        _finish(collect, run_row, result, t0, error=f"{stage} 실패: {e!r}")
        raise

    result.status = "partial" if result.failed_channels else "ok"
    _finish(collect, run_row, result, t0)
    return result


def _channel_failed(result: RunResult, ch: ChannelDraft, err: Exception) -> None:
    log.warning("채널 %s(%s) 실패: %s", ch.id, ch.name, err)
    result.failed_channels.append(ch.id)


def _finish(collect: Session, run_row: CollectRun, result: RunResult, t0: float, error: str = "") -> None:
    result.seconds = round(time.monotonic() - t0, 1)
    run_row.status = result.status
    run_row.error = error
    run_row.finished_at = datetime.now()
    run_row.counts = {
        "channels": result.channels,
        "programs": result.programs,
        "empty_channels": len(result.empty_channels),
        "failed_channels": result.failed_channels,
        "incomplete_channels": result.incomplete_channels,
        "other_day_items": result.other_day_items,
        "seconds": result.seconds,
    }
    collect.commit()


def save_channels(collect: Session, source: str, channels: list[ChannelDraft]) -> None:
    """채널을 출처별 표에 덮어쓰기로 저장한다. channel_id(공통 channels 연결)는 후보 규칙 때 채움."""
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
            }
            for c in channels
        ],
        keys=["source", "src_id"],
    )


@dataclass
class ReparseResult:
    day: date
    channels: int = 0
    programs: int = 0
    failed_channels: list[str] = field(default_factory=list)
    incomplete_channels: list[str] = field(default_factory=list)


def reparse(collect: Session, day: date, source: str = "uplus") -> ReparseResult:
    """저장된 원본(raw_responses)으로 그날 편성을 다시 정리해 넣는다 (네트워크 없음).

    정리 규칙을 고친 뒤 옛 수집분에 적용할 때 쓴다. 원본이 없는 채널(수집 실패)은 그대로 둔다.
    """
    result = ReparseResult(day=day)
    prefix = f"{day.isoformat()}:"
    raws = collect.execute(
        select(RawResponse.key, RawResponse.payload).where(
            RawResponse.source == source, RawResponse.kind == "schedule", RawResponse.key.startswith(prefix)
        )
    ).all()
    for key, raw in raws:
        ch_id = key[len(prefix) :]
        skipped: dict[str, int] = {}
        try:
            programs = normalize_uplus_schedule(raw, ch_id, day, stats=skipped)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            log.warning("다시 정리 실패: 채널 %s %s", ch_id, e)
            result.failed_channels.append(ch_id)
            continue
        if skipped.get("no_start"):
            result.incomplete_channels.append(ch_id)
            save_programs(collect, source, programs)
        else:
            replace_programs(collect, source, ch_id, day, programs)
        result.channels += 1
        result.programs += len(programs)
    collect.commit()
    return result


def replace_programs(
    collect: Session, source: str, channel_id: str, day: date, programs: list[ProgramDraft]
) -> None:
    """그 채널·그날 옛 줄을 지우고 새로 넣는다 (편성이 바뀌어 시작 시각이 달라져도 옛 줄이 남지 않게)."""
    start = datetime.combine(day, datetime.min.time())
    collect.execute(
        delete(SrcProgram).where(
            SrcProgram.source == source,
            SrcProgram.src_channel_id == channel_id,
            SrcProgram.start >= start,
            SrcProgram.start < start + timedelta(days=1),
        )
    )
    save_programs(collect, source, programs)


def save_programs(collect: Session, source: str, programs: list[ProgramDraft]) -> None:
    """방송을 출처별 표에 덮어쓰기로 저장한다.

    end: U+ 는 원본에 끝 시각이 없어 정리 때 계산한 값(다음 방송 시작 또는 안내=공백 시작). 그날 마지막은 None.
    """
    upsert(
        collect,
        SrcProgram,
        [
            {
                "source": source,
                "src_channel_id": p.channel_id,
                "start": p.start,
                "end": p.end,
                "raw_title": p.title,
                "title": p.clean_title or p.title,
                "episode": p.episode,
                "description": p.description,
                "rating": p.rating,
                "genre": p.raw_genre,
                "cast": p.cast,
                "extra": p.extra,
            }
            for p in programs
        ],
        keys=["source", "src_channel_id", "start"],
    )
