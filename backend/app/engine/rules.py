"""④ 음성 명령 규칙 모음. 점수가 아니라 규칙이라 반드시 지켜진다.

| kind | 어르신 말 | 기간 |
| exclude | "이거 이제 안 볼래" | 항상 (취소 전까지) |
| pin | "이거 매일 챙겨 줘" | 항상 |
| skip_today | "다른 거 틀어 줘" | 그날만 |
| rest_day | "오늘은 그만 볼래" | 그날 from_time 이후 |
| prefer | "아침엔 뉴스" | 항상 (그 시간대에 시작하는 그 장르 1편, D70) |
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ..models.db import UserRule
from .breaks import parse_hhmm


@dataclass(frozen=True)
class PreferWindow:
    """ "아침엔 뉴스" — 그날 start 이상 end 미만에 시작하는 genre 방송 1편."""

    genre: str
    start: datetime
    end: datetime

    def holds(self, start: datetime, genres: list[str]) -> bool:
        return self.genre in genres and self.start <= start < self.end


def prefer_window(day: date, genre: str, from_time: str, to_time: str) -> PreferWindow | None:
    """시간대 → 날짜+시각. 끝이 시작보다 이르거나 같으면 다음 날 그 시각 (예 23:00~01:00). 시각이 깨져 있으면 None (규칙 무시)."""
    ta, tb = parse_hhmm(from_time), parse_hhmm(to_time)
    if ta is None or tb is None:
        return None
    a, b = datetime.combine(day, ta), datetime.combine(day, tb)
    return PreferWindow(genre, a, b if b > a else b + timedelta(days=1))


class RuleSet:
    def __init__(
        self,
        rules: list[UserRule],
        day: date,
        wake_time: str | None = None,
        not_before: datetime | None = None,
        locked_series: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        """wake_time: 그날 기상 시각(HH:MM). '그만 볼래' 시각이 이보다 이르면 다음 날 그 시각 (wake_and_sleep 과 같은 규칙).
        not_before·locked_series: 지금 칸 고정(D60) — 이 시각 전에는 새로 시작하지 않고, 이미 고정된 칸의 시리즈는 다시 안 넣음."""
        today = day.isoformat()
        self.rows = list(rules)  # 원래 규칙 행 (기준표 판정이 엔진 함수 없이 직접 계산할 때 씀)
        on = [r for r in rules if r.active]
        blocking = [r for r in on if r.kind == "exclude" or (r.kind == "skip_today" and r.date == today)]
        self._blocked_series = {r.target for r in blocking if r.target_type == "series"} | set(locked_series)
        self._blocked_genres = {r.target for r in blocking if r.target_type == "genre"}
        self._pinned = {r.target for r in on if r.kind == "pin" and r.target_type == "series"}
        rest = [r.from_time for r in on if r.kind == "rest_day" and r.date == today and r.from_time]
        moments = [m for m in (rest_moment(day, t, wake_time) for t in rest) if m is not None]
        self._rest_from = min(moments, default=None)  # 시각이 깨진 '그만 볼래'는 무시
        self.not_before = not_before
        prefers = [
            r for r in on if r.kind == "prefer" and r.target_type == "genre" and r.from_time and r.to_time
        ]
        windows = {prefer_window(day, r.target, r.from_time, r.to_time) for r in prefers}
        self.prefers = sorted(
            (w for w in windows if w is not None),
            key=lambda w: (w.start, w.end, w.genre),
        )

    def blocks(self, series_key: str | None, genres: list[str]) -> bool:
        """뺀 시리즈이거나, 장르 목록 중 하나라도 뺀 장르면 막는다."""
        return (series_key in self._blocked_series) or any(g in self._blocked_genres for g in genres)

    def drop_prefers_met(self, items: list[tuple[datetime, list[str]]]) -> None:
        """이미 고정된 칸(시작, 장르들)으로 채워진 시간대 규칙은 더 안 넣음 (지금 칸 고정 뒤 다시 짤 때)."""
        self.prefers = [w for w in self.prefers if not any(w.holds(s, g) for s, g in items)]

    def is_pinned(self, series_key: str) -> bool:
        return series_key in self._pinned and series_key not in self._blocked_series

    def allows_start(self, start: datetime) -> bool:
        """'오늘은 그만 볼래' 이후 시작하는 건 안 넣음. 날짜+시각으로 비교 (취침이 다음 날이면 자정 넘은 방송도 막음).
        not_before 가 있으면 그 전 시작도 안 넣음 (지금 칸 고정)."""
        if self.not_before is not None and start < self.not_before:
            return False
        return self._rest_from is None or start < self._rest_from


def rest_moment(day: date, from_time: str, wake_time: str | None = None) -> datetime | None:
    """'그만 볼래' 시각 → 날짜+시각. 기상 시각보다 이르면 다음 날 (예: 기상 06:00, 00:30 → 다음 날 00:30).
    시각이 깨져 있으면 None. 기상 시각이 깨져 있으면 기본 06:00 (wake_and_sleep 과 같음)."""
    t = parse_hhmm(from_time)
    if t is None:
        return None
    at = datetime.combine(day, t)
    wake = (parse_hhmm(wake_time) or time(6, 0)) if wake_time is not None else None
    if wake is not None and at.time() < wake:
        at += timedelta(days=1)
    return at
