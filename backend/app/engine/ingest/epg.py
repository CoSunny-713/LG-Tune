"""편성표(방송 목록) 넣기. 과거 편성표도 같은 길로 넣는다 → 장르 노출 보정(D57)·시청 기록 맞추기에 쓰임.

필수 칸: 채널(이름·id·번호 중 하나), 제목, 시작 시각. 끝 시각이 없으면 길이(분) → 그것도 없으면 같은 채널 다음 방송 시작.
같은 채널의 넣는 시간 범위 안 기존 방송은 지우고 새 것으로 바꾼다 (다시 넣어도 두 벌이 안 생김).
출연진은 비어 있어도 됨 (빈 칸은 점수에 손해 없음).
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...models.db import Channel, PlanItem, PlanVersion, Program
from .report import ImportReport, Tally
from .resolve import ChannelIndex, clean_title, series_key_of, standard_genres
from .table import (
    combine_date_time,
    parse_bool,
    parse_minutes,
    parse_time,
    read_table,
    split_list,
    zone,
)

LAST_MIN = 60  # 끝도 길이도 없고 다음 방송도 없는 마지막 방송 → 60분으로 둠 (스냅샷과 같음)
MAX_PROGRAM_MIN = 24 * 60


def import_epg(
    session: Session,
    data: bytes,
    fmt: str | None = None,
    mapping: dict[str, str] | None = None,
    tz: str | None = None,
    dry_run: bool = False,
) -> ImportReport:
    """파일 → programs 표. dry_run 이면 검사만 하고 DB 는 그대로. 파일 자체를 못 읽어도 예외 대신 report.error."""
    from .table import TableError

    report = ImportReport(kind="epg", dry_run=dry_run)
    try:
        table = read_table(data, fmt, mapping)
        zinfo = zone(tz)
    except TableError as e:
        report.error = str(e)
        return report
    report.encoding, report.columns, report.unknown_columns = (
        table.encoding,
        table.columns,
        table.unknown_columns,
    )
    report.received_rows = len(table.rows)
    t = Tally(report)
    missing = [
        need
        for need, keys in (
            ("채널", ("channel", "channel_number")),
            ("제목", ("title",)),
            ("시작 시각", ("start", "date")),
        )
        if not any(k in table.columns.values() for k in keys)
    ]
    if missing:
        report.error = f"꼭 있어야 할 칸이 없어요: {', '.join(missing)} (칸 이름을 못 알아들었으면 mapping 으로 알려 주세요)"
        return report

    index = ChannelIndex(session)
    new_channels: dict[str, Channel] = {}
    per_channel: dict[str, list[tuple[datetime, datetime | None, dict[str, Any]]]] = {}
    for row in table.rows:
        cid, why = index.find(row.get("channel"), row.get("channel_number"))
        if cid is None and why == "모르는 채널":
            cid = _new_channel(row, index, new_channels)
            why = None if cid else "새 채널인데 리모컨 번호가 없음 (channel_number 칸 필요)"
        if cid is None:
            t.skip(row, why or "모르는 채널")
            continue
        if not row.get("title"):
            t.skip(row, "제목이 비어 있음")
            continue
        start = parse_time(row["start"], zinfo) if "start" in row else combine_date_time(row, zinfo)
        if start is None:
            t.skip(row, "시작 시각을 못 읽음")
            continue
        end = parse_time(row["end"], zinfo) if "end" in row else None
        if end is None:
            minutes = parse_minutes(row.get("watched_min"))
            if minutes is None and row.get("watched_sec") is not None:
                sec = parse_minutes(row["watched_sec"])
                minutes = sec / 60 if sec is not None else None
            if minutes is not None:
                end = start + timedelta(minutes=minutes)
            elif "end" in row:
                t.warn("끝 시각을 못 읽어서 다음 방송 시작으로 채움")
        per_channel.setdefault(cid, []).append((start, end, row))

    programs: list[Program] = []
    for cid, items in per_channel.items():
        items.sort(key=lambda x: (x[0], x[2]["_row"]))
        dedup: list[tuple[datetime, datetime | None, dict[str, Any]]] = []
        for it in items:
            if dedup and dedup[-1][0] == it[0]:
                t.skip(dedup[-1][2], "같은 채널·같은 시작 시각 줄이 또 있음 (뒤 줄을 씀)")
                dedup[-1] = it
            else:
                dedup.append(it)
        for k, (start, end, row) in enumerate(dedup):
            nxt = dedup[k + 1][0] if k + 1 < len(dedup) else None
            if end is None:
                if nxt is None:
                    end = start + timedelta(minutes=LAST_MIN)
                    t.inferred("끝 시각(마지막 방송 60분 가정)")
                else:
                    end = nxt
                    t.inferred("끝 시각(다음 방송 시작)")
            elif nxt is not None and end > nxt:
                end = nxt
                t.warn("다음 방송과 겹쳐서 끝 시각을 다음 방송 시작으로 자름")
            if end <= start:
                t.skip(row, "끝 시각이 시작보다 빠르거나 같음")
                continue
            if end - start > timedelta(minutes=MAX_PROGRAM_MIN):
                t.skip(row, "방송 길이가 24시간을 넘음")
                continue
            programs.append(_program(cid, start, end, row, t))

    report.days = sorted({p.start.date().isoformat() for p in programs})
    if not programs:
        return t.finish()
    session.add_all(new_channels.values())
    session.flush()
    replaced = 0
    same = 0
    by_ch: dict[str, list[Program]] = {}
    for p in programs:
        by_ch.setdefault(p.channel_id, []).append(p)
    for cid, ps in by_ch.items():
        lo, hi = min(p.start for p in ps), max(p.end for p in ps)
        window = (Program.channel_id == cid, Program.start >= lo, Program.start < hi)
        old = {o.id: (o.title, o.end, o.genre) for o in session.scalars(select(Program).where(*window))}
        same += sum(1 for p in ps if old.get(p.id) == (p.title, p.end, p.genre))
        replaced += len(old)
        session.execute(delete(Program).where(*window))
    session.flush()
    session.add_all(programs)
    report.written = len(programs) - same
    report.already_there = same
    report.replaced = replaced - same
    if report.written:
        # 지운 방송을 가리키던 저장된 하루표는 버림 (다음 조회 때 새 편성표로 다시 짬, 스냅샷과 같은 규칙)
        session.execute(delete(PlanItem).where(PlanItem.date.in_(report.days)))
        session.execute(delete(PlanVersion).where(PlanVersion.date.in_(report.days)))
    if new_channels:
        t.warn(f"새 채널 {len(new_channels)}개 추가: {', '.join(sorted(new_channels))}")
    return t.finish()


def _new_channel(row: dict[str, Any], index: ChannelIndex, new: dict[str, Channel]) -> str | None:
    raw_no = str(row.get("channel_number", "")).strip()
    name = str(row.get("channel") or "").strip()
    if not raw_no.isdigit():
        if name.isdigit():  # 채널 칸에 번호만 있는 경우
            raw_no, name = name, ""
        else:
            return None
    cid = name or f"CH{raw_no}"
    if cid not in new:
        new[cid] = Channel(id=cid, number=int(raw_no), name=name or f"{raw_no}번")
        index.add(cid, new[cid].name, int(raw_no))
    return cid


def _program(cid: str, start: datetime, end: datetime, row: dict[str, Any], t: Tally) -> Program:
    title = clean_title(str(row["title"]))
    genres, guessed = standard_genres(row.get("genre"), title, cid)
    if guessed:
        t.inferred("장르(제목·채널 규칙)")
    series = str(row.get("series_key") or "").strip()
    if not series:
        series = series_key_of(title)
        t.inferred("시리즈 키(제목에서)")
    return Program(
        id=f"{cid}-{start:%Y%m%d-%H%M}",
        channel_id=cid,
        title=title,
        series_key=series,
        genre=genres[0],
        genres=genres,
        start=start,
        end=end,
        cast=split_list(row.get("cast")),
        cast_roles={},
        episode=str(row["episode"]).strip() if row.get("episode") is not None else None,
        is_new=parse_bool(row["is_new"]) if "is_new" in row else False,
        is_live=parse_bool(row["is_live"]) if "is_live" in row else False,
    )
