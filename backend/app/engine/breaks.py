"""고정 비움 시간: 식사·약처럼 매일 반복해서 TV 칸을 두지 않는 시간 (가족이 입력, seniors.fixed_breaks).

그 사이에 "시작"하는 칸은 없다 (이미 이어지고 있는 칸은 그대로). 방송·채널 유지·LG 모두 같음.
"""

from datetime import datetime, time, timedelta

from ..models.db import Senior

Break = tuple[time, time]
DAY_END = time.max  # 자정 넘는 비움 시간의 앞부분 끝 (23:30-00:30 → 23:30~자정 + 00:00~00:30)
MAX_WRAP_MIN = (
    6 * 60
)  # 자정 넘는 비움으로 볼 최대 길이. 더 길면(예 12:00-11:00 = 23시간) 입력 실수로 보고 무시


def parse_hhmm(text: object) -> time | None:
    """'HH:MM' → 시각. 가족·외부 입력 실수도 받아 줌: 한 자리 시(6:00), 초(06:00:00), 24:00(=00:00).
    읽을 수 없으면 None (부르는 쪽이 기본값을 쓰거나 그 값을 무시)."""
    if not isinstance(text, str):
        return None
    parts = text.strip().split(":")
    if len(parts) not in (2, 3) or not all(x.isdigit() for x in parts):
        return None
    h, m, sec = (int(x) for x in [*parts, "0"][:3])
    if (h, m, sec) == (24, 0, 0):
        return time(0, 0)
    if not (0 <= h <= 23 and 0 <= m <= 59 and 0 <= sec <= 59):
        return None
    return time(h, m, sec)


def parse_breaks(senior: Senior) -> list[Break]:
    """["12:00-12:30", ...] → [(12:00, 12:30), ...]. 형식이 틀린 값은 무시.
    끝이 시작보다 이르면 자정을 넘는 비움 시간 (예 23:30-00:30 밤 약) → 두 조각으로 나눔. 단 6시간 넘으면 실수로 보고 무시."""
    out = []
    for text in getattr(senior, "fixed_breaks", None) or []:
        if not isinstance(text, str) or text.count("-") != 1:
            continue
        a, b = (parse_hhmm(x) for x in text.split("-"))
        if a is None or b is None or a == b:
            continue
        if a < b:
            out.append((a, b))
        elif (24 * 60 - (a.hour * 60 + a.minute)) + (b.hour * 60 + b.minute) <= MAX_WRAP_MIN:
            out.append((a, DAY_END))
            if b > time(0, 0):
                out.append((time(0, 0), b))
    return sorted(out)


def in_break(dt: datetime, breaks: list[Break]) -> bool:
    """dt 가 고정 비움 시간 [시작, 끝) 안인가."""
    return any(a <= dt.time() < b for a, b in breaks)


def after_breaks(dt: datetime, breaks: list[Break]) -> datetime:
    """dt 가 비움 시간 안이면 그 비움 시간이 끝나는 시각으로 미룸 (자정 넘는 비움은 다음 날 조각 끝까지)."""
    for _ in range(len(breaks) + 1):  # 이어 붙은 비움 시간(12:00-12:30, 12:30-13:00)도 끝까지
        hit = next(((a, b) for a, b in breaks if a <= dt.time() < b), None)
        if hit is None:
            return dt
        b = hit[1]
        dt = (
            datetime.combine(dt.date() + timedelta(days=1), time(0, 0))
            if b == DAY_END
            else datetime.combine(dt.date(), b)
        )
    return dt
