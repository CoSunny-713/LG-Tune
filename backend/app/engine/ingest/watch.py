"""시청 기록 넣기. 셋톱 로그처럼 '누가·채널·언제부터·얼마나'만 있어도 된다.

1. 칸 읽기 (필수: 어르신, 채널, 시작 시각, 끝 시각 또는 본 시간)
2. 한 줄(채널을 튼 한 구간)을 편성표와 맞춰 방송 단위로 쪼갬 → 방송마다 시리즈·장르·출연자를 붙임
   (파일에 시리즈/제목이 이미 있으면 편성표 없이 그대로 씀)
3. 없는 값 추정 (결과표 inferred 에 건수):
   - how_started: 한 구간의 두 번째 방송부터 = continued(채널 그대로 다음 방송으로 넘어감)
     첫 방송 = 바로 앞 구간과 채널이 다르면 chosen(직접 돌림), 같으면 continued(껐다 켰는데 그 채널 그대로)
   - end_reason: 방송 끝까지 봄 = completed / 2분 안에 다른 채널 = channel_change / 그 뒤 기록 없음 = power_off
     (셋톱 로그로는 '거절(skipped)'을 알 수 없어서 쉬어가기 셈에 들어가는 값은 추정하지 않음)
4. 같은 기록이 이미 있으면 안 넣음 → 같은 파일을 두 번 넣어도 두 벌이 안 생김
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models.db import Program, Senior, WatchLog
from .report import ImportReport, Tally
from .resolve import ChannelIndex, clean_title, series_key_of, standard_genres
from .table import (
    TableError,
    combine_date_time,
    minutes_between,
    parse_minutes,
    parse_time,
    read_table,
    split_list,
    zone,
)

ZAP_GAP = timedelta(minutes=2)  # 이 안에 다음 구간이 시작하면 '채널을 돌렸다'로 봄
MIN_PIECE_MIN = 1.0  # 방송 조각이 이보다 짧으면 뺌 (엔진은 5분 미만을 어차피 무시)
MAX_SESSION = timedelta(hours=24)

HOW_WORDS = {
    "chosen": ("chosen", "직접", "선택", "리모컨", "음성", "manual", "user", "select", "zap", "tune"),
    "continued": ("continued", "이어짐", "이어서", "연속", "그대로", "자동", "auto", "continue", "next"),
    "plan": ("plan", "추천", "하루표", "편성표", "recommend", "recommended", "schedule"),
}
END_WORDS = {
    "completed": ("completed", "끝까지", "완료", "종료", "end", "finish", "finished"),
    "channel_change": ("channel_change", "채널변경", "채널전환", "채널", "zap", "change", "switch"),
    "power_off": ("power_off", "전원", "전원끔", "꺼짐", "끔", "off", "poweroff"),
    "skipped": ("skipped", "넘김", "건너뜀", "skip"),
    "help_cancel": ("help_cancel",),
}
FEEDBACKS = ("none", "next", "help", "like", "dislike")


def _word(value: Any, table: dict[str, tuple[str, ...]]) -> str | None:
    s = str(value).strip().lower().replace(" ", "")
    return next((k for k, words in table.items() if s in words), None)


@dataclass
class Session_:  # 채널을 튼 한 구간 (파일 한 줄)
    row: dict[str, Any]
    senior: str
    channel: str
    start: datetime
    end: datetime
    pieces: list[WatchLog] = field(default_factory=list)


def import_watch_logs(
    session: Session,
    data: bytes,
    fmt: str | None = None,
    mapping: dict[str, str] | None = None,
    tz: str | None = None,
    dry_run: bool = False,
    create_missing_seniors: bool = False,
) -> ImportReport:
    report = ImportReport(kind="watch_logs", dry_run=dry_run)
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
    cols = set(table.columns.values())
    missing = [
        need
        for need, keys in (
            ("어르신", ("senior_id",)),
            ("채널", ("channel", "channel_number")),
            ("시작 시각", ("start", "date")),
            ("끝 시각 또는 본 시간", ("end", "watched_min", "watched_sec")),
        )
        if not cols & set(keys)
    ]
    if missing:
        report.error = f"꼭 있어야 할 칸이 없어요: {', '.join(missing)} (칸 이름을 못 알아들었으면 mapping 으로 알려 주세요)"
        return report
    t = Tally(report)
    index = ChannelIndex(session)
    seniors = {s for s in session.scalars(select(Senior.id))}
    created: list[str] = []

    # 1. 줄 → 구간
    spans: list[Session_] = []
    seen: dict[tuple, int] = {}
    for row in table.rows:
        sid = str(row.get("senior_id", "")).strip()
        if not sid:
            t.skip(row, "어르신 칸이 비어 있음")
            continue
        if sid not in seniors:
            if not create_missing_seniors:
                t.skip(row, "모르는 어르신 (먼저 등록하거나 create_missing_seniors=true)")
                continue
            session.add(Senior(id=sid, name=sid, age=0, pref_source="none", seed_prefs={}))
            seniors.add(sid)
            created.append(sid)
        cid, why = index.find(row.get("channel"), row.get("channel_number"))
        if cid is None:
            t.skip(row, why or "모르는 채널")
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
            if minutes is None:
                t.skip(row, "끝 시각·본 시간을 못 읽음 (빈 값·음수·글자)")
                continue
            end = start + timedelta(minutes=minutes)
        if end <= start:
            t.skip(row, "본 시간이 0 이하 (끝이 시작보다 빠르거나 같음)")
            continue
        if end - start > MAX_SESSION:
            t.skip(row, "한 줄이 24시간을 넘음")
            continue
        key = (sid, cid, start, end)
        if key in seen:
            t.skip(row, f"똑같은 줄 중복 ({seen[key]}번째 줄과 같음)")
            continue
        seen[key] = row["_row"]
        spans.append(Session_(row, sid, cid, start, end))

    # 2. 어르신별 시간순, 겹치면 앞 구간을 자름 (TV 한 대는 한 번에 한 채널)
    by_senior: dict[str, list[Session_]] = {}
    for s in spans:
        by_senior.setdefault(s.senior, []).append(s)
    for items in by_senior.values():
        items.sort(key=lambda s: (s.start, s.row["_row"]))
        keep: list[Session_] = []
        for s in items:
            if keep and keep[-1].end > s.start:
                keep[-1].end = s.start
                t.warn("같은 어르신 기록이 겹쳐서 앞 줄의 끝을 뒤 줄 시작으로 자름")
                if keep[-1].end <= keep[-1].start:
                    t.skip(keep.pop().row, "같은 시각에 시작한 다른 줄과 완전히 겹침")
            keep.append(s)
        items[:] = keep

    # 3. 편성표와 맞춰 방송 단위로 쪼개기 + 추정
    airing = _programs_by_channel(session, [s for items in by_senior.values() for s in items])
    for items in by_senior.values():
        for k, s in enumerate(items):
            prev = items[k - 1] if k else None
            nxt = items[k + 1] if k + 1 < len(items) else None
            _split(s, prev, nxt, airing.get(s.channel, []), t)

    # 4. 이미 있는 기록 빼고 넣기
    logs = [p for items in by_senior.values() for s in items for p in s.pieces]
    have = _existing(session, logs)
    fresh = [lg for lg in logs if (lg.senior_id, lg.started_at, lg.channel_id, lg.series_key) not in have]
    report.already_there = len(logs) - len(fresh)
    report.written = len(fresh)
    session.add_all(fresh)
    report.seniors = sorted({lg.senior_id for lg in logs})
    report.days = sorted({lg.started_at.date().isoformat() for lg in logs})
    if created:
        t.warn(
            f"새 어르신 자리 {len(created)}명 만듦 (이름·나이 비어 있음, 가족 화면에서 채우기): {', '.join(created)}"
        )
    return t.finish()


def _programs_by_channel(session: Session, spans: list[Session_]) -> dict[str, list[Program]]:
    out: dict[str, list[Program]] = {}
    by_ch: dict[str, list[Session_]] = {}
    for s in spans:
        if not (s.row.get("series_key") or s.row.get("title")):
            by_ch.setdefault(s.channel, []).append(s)
    for cid, ss in by_ch.items():
        lo, hi = min(s.start for s in ss), max(s.end for s in ss)
        out[cid] = list(
            session.scalars(
                select(Program)
                .where(Program.channel_id == cid, Program.start < hi, Program.end > lo)
                .order_by(Program.start, Program.id)
            )
        )
    return out


def _split(
    s: Session_, prev: Session_ | None, nxt: Session_ | None, programs: list[Program], t: Tally
) -> None:
    row = s.row
    zapped_after = nxt is not None and nxt.start - s.end <= ZAP_GAP
    pieces: list[tuple[datetime, datetime, dict[str, Any], datetime | None]] = []  # (시작, 끝, 내용, 방송 끝)
    if row.get("series_key") or row.get("title"):  # 파일에 내용이 이미 있음 → 편성표 없이
        title = clean_title(str(row.get("title") or row.get("series_key")))
        genres, guessed = standard_genres(row.get("genre"), title, s.channel)
        if guessed:
            t.inferred("장르(제목·채널 규칙)")
        series = str(row.get("series_key") or "").strip() or series_key_of(title)
        pieces.append(
            (
                s.start,
                s.end,
                {"series_key": series, "genres": genres, "cast": split_list(row.get("cast"))},
                None,
            )
        )
    else:
        covered = 0.0
        for p in programs:
            a, b = max(s.start, p.start), min(s.end, p.end)
            if b <= a:
                continue
            covered += minutes_between(a, b)
            if minutes_between(a, b) < MIN_PIECE_MIN:
                if minutes_between(s.start, s.end) >= MIN_PIECE_MIN:
                    t.warn("1분 미만 방송 조각은 뺌")
                continue
            info = {
                "series_key": p.series_key,
                "genres": list(p.genres or [p.genre]),
                "cast": list(p.cast or []),
            }
            pieces.append((a, b, info, p.end))
        gap = minutes_between(s.start, s.end) - covered
        if pieces and gap >= MIN_PIECE_MIN:
            t.warn("편성표가 비어 있는 시간은 기록에서 뺌")
        if not pieces:
            if covered > 0:  # 편성표는 있는데 너무 짧음 → 채널 돌리다 잠깐 (다음 줄 추정엔 그대로 씀)
                t.skip(row, "1분 미만 시청 (채널 돌리다 잠깐 — 다음 줄 how_started 추정에는 씀)")
            else:
                t.skip(row, "그 채널·시각에 편성표 방송이 없음 (그 기간 편성표를 먼저 넣어 주세요)")
            return
        t.inferred("시리즈·장르·출연자(편성표에서)", len(pieces))

    given_how = _word(row["how_started"], HOW_WORDS) if "how_started" in row else None
    if "how_started" in row and given_how is None:
        t.warn(f"how_started 값을 모름 ('{row['how_started']}') → 추정으로 바꿈")
    given_end = _word(row["end_reason"], END_WORDS) if "end_reason" in row else None
    if "end_reason" in row and given_end is None:
        t.warn(f"end_reason 값을 모름 ('{row['end_reason']}') → 추정으로 바꿈")
    feedback = str(row.get("feedback", "none")).strip().lower()
    if feedback not in FEEDBACKS:
        t.warn(f"feedback 값을 모름 ('{row.get('feedback')}') → none")
        feedback = "none"

    for i, (a, b, info, prog_end) in enumerate(pieces):
        if i == 0 and given_how:
            how = given_how
        else:
            if i > 0:
                how = "continued"
            elif prev is not None and prev.channel == s.channel and s.start - prev.end <= timedelta(hours=12):
                how = "continued"  # 껐다 켰는데 채널 그대로 (직접 고른 게 아님)
            else:
                how = "chosen"
            t.inferred(f"how_started={how}")
        last = i == len(pieces) - 1
        if not last:
            reason = "completed"
            t.inferred("end_reason=completed")
        elif given_end:
            reason = given_end
        else:
            if prog_end is not None and b >= prog_end - timedelta(minutes=1):
                reason = "completed"
            elif zapped_after:
                reason = "channel_change"
            elif prog_end is None:
                reason = "completed"
            else:
                reason = "power_off"
            t.inferred(f"end_reason={reason}")
        genres = info["genres"]
        s.pieces.append(
            WatchLog(
                senior_id=s.senior,
                channel_id=s.channel,
                series_key=info["series_key"],
                genre=genres[0],
                genres=genres,
                cast=info["cast"],
                started_at=a,
                watched_min=round(minutes_between(a, b), 1),
                feedback=feedback if i == 0 else "none",
                how_started=how,
                cancelled=False,
                end_reason=reason,
            )
        )


def _existing(session: Session, logs: list[WatchLog]) -> set[tuple]:
    out: set[tuple] = set()
    by_senior: dict[str, list[datetime]] = {}
    for lg in logs:
        by_senior.setdefault(lg.senior_id, []).append(lg.started_at)
    for sid, times in by_senior.items():
        rows = session.execute(
            select(WatchLog.senior_id, WatchLog.started_at, WatchLog.channel_id, WatchLog.series_key).where(
                WatchLog.senior_id == sid,
                WatchLog.started_at >= min(times),
                WatchLog.started_at <= max(times),
            )
        )
        out |= {tuple(r) for r in rows}
    return out
