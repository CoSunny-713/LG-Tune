"""받은 파일(바이트) → 줄 목록. CSV·JSON 둘 다, 인코딩(utf-8·utf-8 BOM·cp949) 자동, 칸 이름 매핑.

칸 이름은 소문자·공백/밑줄/괄호 뺀 모양으로 비교한다 ("시작 시각", "start_time", "StartTime" → 같은 뜻으로 찾음).
여기서 못 찾는 이름은 mapping={원본칸: 표준칸} 으로 직접 알려 주면 된다.
"""

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# 표준칸 → 받아 주는 칸 이름들 (정규화된 모양)
ALIASES: dict[str, tuple[str, ...]] = {
    "senior_id": (
        "seniorid",
        "senior",
        "어르신",
        "어르신id",
        "userid",
        "user",
        "사용자",
        "사용자id",
        "가구",
        "가구id",
        "household",
        "householdid",
        "stb",
        "stbid",
        "셋톱",
        "셋톱id",
        "셋톱박스id",
        "deviceid",
        "단말",
        "단말id",
    ),
    "channel": (
        "channelid",
        "channel",
        "채널",
        "채널id",
        "ch",
        "chid",
        "채널명",
        "channelname",
        "svcid",
        "serviceid",
        "서비스id",
    ),
    "channel_number": ("channelnumber", "channelno", "chno", "채널번호", "번호", "number"),
    "start": (
        "startedat",
        "start",
        "starttime",
        "startdt",
        "시작",
        "시작시각",
        "시작일시",
        "시청시작",
        "시청시작시각",
        "방송시작",
        "방송시작시각",
        "begin",
        "from",
        "starttimestamp",
    ),
    "end": (
        "endedat",
        "end",
        "endtime",
        "enddt",
        "종료",
        "종료시각",
        "종료일시",
        "끝",
        "끝시각",
        "시청종료",
        "시청종료시각",
        "방송종료",
        "방송종료시각",
        "to",
        "endtimestamp",
    ),
    "date": ("date", "날짜", "일자", "시청일", "방송일"),
    "time": ("time", "시각", "시작시간", "방송시간"),
    "watched_min": (
        "watchedmin",
        "minutes",
        "min",
        "durationmin",
        "본분",
        "본시간",
        "시청분",
        "시청시간",
        "시청시간분",
        "duration",
        "길이",
        "길이분",
        "방송길이",
        "러닝타임",
        "runtime",
    ),
    "watched_sec": ("watchedsec", "durationsec", "seconds", "sec", "시청초", "시청시간초"),
    "series_key": ("serieskey", "series", "시리즈", "시리즈키", "프로그램id", "programid"),
    "title": ("title", "제목", "프로그램", "프로그램명", "프로그램이름", "programname", "program", "방송명"),
    "genre": ("genre", "genres", "장르", "장르명", "category", "카테고리"),
    "cast": ("cast", "출연", "출연자", "출연진", "actors", "people"),
    "episode": ("episode", "회차", "ep", "episodeno"),
    "is_new": ("isnew", "new", "신규", "첫방송", "본방"),
    "is_live": ("islive", "live", "생방송", "생방"),
    "how_started": ("howstarted", "how", "시작방식", "시작경로", "진입경로"),
    "end_reason": ("endreason", "끝난이유", "종료이유", "종료사유"),
    "feedback": ("feedback", "반응", "평가"),
}
_LOOKUP = {alias: std for std, names in ALIASES.items() for alias in names}
MAX_BYTES = 20 * 1024 * 1024  # 한 번에 받는 파일 상한 20MB


def norm_name(name: str) -> str:
    return re.sub(r"[\s_\-()\[\]{}./:]", "", str(name)).lower()


class TableError(ValueError):
    """파일 전체를 못 읽음 (빈 파일·깨진 JSON 등). 이유를 사람 말로 담는다."""


@dataclass
class Table:
    rows: list[dict[str, Any]]  # 표준칸 이름으로 바뀐 줄 (원본 줄 번호는 '_row')
    encoding: str
    columns: dict[str, str] = field(default_factory=dict)  # 원본칸 → 표준칸
    unknown_columns: list[str] = field(default_factory=list)  # 못 알아들은 칸 (버리지 않고 알려 줌)


def decode(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8"), "utf-8-sig"
    for enc in ("utf-8", "cp949"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8(깨진 글자 대체)"


def read_table(data: bytes, fmt: str | None = None, mapping: dict[str, str] | None = None) -> Table:
    """fmt: csv | json | None(내용 보고 판단). mapping: {원본칸: 표준칸} — 자동 매핑보다 먼저."""
    if len(data) > MAX_BYTES:
        raise TableError(
            f"파일이 너무 커요 ({len(data) // 1024 // 1024}MB). {MAX_BYTES // 1024 // 1024}MB 이하로 나눠 주세요"
        )
    text, enc = decode(data)
    if not text.strip():
        raise TableError("빈 파일이에요")
    fmt = (fmt or "").lower() or ("json" if text.lstrip()[:1] in "[{" else "csv")
    raw = _read_json(text) if fmt == "json" else _read_csv(text)
    if not raw:
        raise TableError("내용 줄이 없어요 (칸 이름 줄만 있음)")
    user = {norm_name(k): v for k, v in (mapping or {}).items()}
    bad = sorted({v for v in user.values() if v not in ALIASES})
    if bad:
        raise TableError(f"매핑의 표준칸 이름을 모르겠어요: {', '.join(bad)} (가능: {', '.join(ALIASES)})")
    columns: dict[str, str] = {}
    unknown: list[str] = []
    names = list(dict.fromkeys(k for r in raw for k in r))
    for name in names:
        key = norm_name(name)
        std = user.get(key) or _LOOKUP.get(key)
        if std and std not in columns.values():
            columns[name] = std
        elif not name.startswith("_"):
            unknown.append(name)
    rows = []
    for n, r in enumerate(raw, start=1):
        row: dict[str, Any] = {"_row": n}
        for name, std in columns.items():
            v = r.get(name)
            if isinstance(v, str):
                v = v.strip()
            if v not in (None, ""):
                row[std] = v
        rows.append(row)
    return Table(rows, enc, columns, unknown)


def _read_csv(text: str) -> list[dict[str, Any]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        raise TableError("칸 이름 줄을 못 찾았어요")
    return [
        {k: v for k, v in r.items() if k is not None}
        for r in reader
        if any((v or "").strip() for v in r.values() if isinstance(v, str))
    ]


def _read_json(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise TableError(f"JSON 이 깨졌어요 ({e.lineno}번째 줄 근처)") from None
    if isinstance(data, dict):
        data = next(
            (data[k] for k in ("rows", "data", "items", "logs", "programs") if isinstance(data.get(k), list)),
            None,
        )
    if not isinstance(data, list):
        raise TableError('JSON 은 줄 목록([{...}, ...])이거나 {"rows": [...]} 모양이어야 해요')
    return [r for r in data if isinstance(r, dict)]


# ---------- 값 읽기 ----------

KST = ZoneInfo("Asia/Seoul")
_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y.%m.%d %H:%M:%S",
    "%Y.%m.%d %H:%M",
    "%Y%m%d%H%M%S",
    "%Y%m%d%H%M",
    "%Y-%m-%d",
    "%Y%m%d",
)


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name) if name else KST
    except (ZoneInfoNotFoundError, ValueError):
        raise TableError(f"모르는 시간대예요: {name} (예: Asia/Seoul, UTC)") from None


def parse_time(value: Any, tz: ZoneInfo = KST) -> datetime | None:
    """여러 모양의 시각 → 한국 시각(시간대 표기 없음). 시간대가 붙어 있으면 한국 시각으로 바꾼다.
    시간대 없는 값은 tz(기본 한국) 기준으로 본다. 숫자 10자리=유닉스 초, 13자리=밀리초(UTC). 못 읽으면 None."""
    if value is None:
        return None
    s = str(value).strip()
    if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}", s):
        sec = float(s) / (1000 if len(s) == 13 else 1)
        return datetime.fromtimestamp(sec, UTC).astimezone(KST).replace(tzinfo=None)
    dt: datetime | None = None
    try:
        if (
            s.isdigit()
        ):  # 숫자만: 길이로 형식을 정함 (strptime·fromisoformat 은 202611301930 을 19:03 으로 읽음)
            dt = datetime.strptime(s, {8: "%Y%m%d", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}[len(s)])
        else:
            dt = datetime.fromisoformat(s)
    except (ValueError, KeyError):
        if s.isdigit():
            return None
        for f in _FORMATS:
            try:
                dt = datetime.strptime(s, f)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    dt = dt.astimezone(KST).replace(tzinfo=None, microsecond=0)
    return dt if 2000 <= dt.year <= 2100 else None


def parse_minutes(value: Any) -> float | None:
    """'90', '90.5', '1:30'(시:분), '1:30:00'(시:분:초) → 분. 음수·못 읽음 → None."""
    if value is None:
        return None
    s = str(value).strip()
    m = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}))?", s)
    if m:
        h, mi, se = int(m[1]), int(m[2]), int(m[3] or 0)
        return h * 60 + mi + se / 60
    try:
        v = float(s.replace(",", ""))
    except ValueError:
        return None
    return v if 0 <= v < float("inf") else None


def split_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in re.split(r"[,|;/·]", str(value)) if p.strip()]


def parse_bool(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "y", "yes", "o", "예", "네", "true", "신규", "생방송")


def combine_date_time(row: dict[str, Any], tz: ZoneInfo) -> datetime | None:
    """시작 칸이 없고 날짜·시각 칸이 따로 있을 때 (예: 날짜=2026-11-25, 시각=19:30)."""
    if "date" not in row or "time" not in row:
        return None
    t = str(row["time"]).strip()
    if re.fullmatch(r"\d{3,4}", t):  # 1930 → 19:30
        t = f"{t[:-2]}:{t[-2:]}"
    return parse_time(f"{str(row['date']).strip()} {t}", tz)


def minutes_between(a: datetime, b: datetime) -> float:
    return (b - a) / timedelta(minutes=1)
