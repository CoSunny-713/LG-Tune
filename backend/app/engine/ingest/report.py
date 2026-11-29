"""넣기 결과표: 조용히 버리지 않는다. 받은 줄·쓴 줄·버린 줄과 이유, 추정한 값 수를 그대로 돌려준다."""

from collections import Counter
from typing import Any

from pydantic import BaseModel, Field

MAX_EXAMPLES = 20


class ImportReport(BaseModel):
    kind: str  # watch_logs | epg
    dry_run: bool = False
    encoding: str = ""
    received_rows: int = 0  # 파일의 내용 줄 수
    used_rows: int = 0  # 하나라도 기록/방송으로 쓴 줄
    skipped_rows: int = 0  # 버린 줄 (received = used + skipped)
    written: int = 0  # 새로 DB 에 넣은 건수 (시청 기록은 방송 단위로 쪼개져서 줄 수보다 많을 수 있음)
    already_there: int = 0  # 같은 것이 이미 있어서 안 넣은 건수 (다시 넣어도 안전)
    replaced: int = 0  # (편성표) 같은 채널·시간대의 기존 방송을 지우고 바꾼 수
    skip_reasons: dict[str, int] = Field(default_factory=dict)
    warnings: dict[str, int] = Field(default_factory=dict)  # 쓰긴 했지만 고쳐서 쓴 것
    inferred: dict[str, int] = Field(default_factory=dict)  # 파일에 없어서 추정한 값 (예: how_started)
    examples: list[dict[str, Any]] = Field(default_factory=list)  # 버린 줄 예시 {row, reason}
    columns: dict[str, str] = Field(default_factory=dict)  # 원본칸 → 표준칸
    unknown_columns: list[str] = Field(default_factory=list)
    seniors: list[str] = Field(default_factory=list)  # 기록이 들어간 어르신
    days: list[str] = Field(default_factory=list)  # 기록·방송이 들어간 날
    error: str | None = None  # 파일 전체를 못 읽었을 때 이유


class Tally:
    """결과표 채우는 도우미."""

    def __init__(self, report: ImportReport):
        self.r = report
        self.skips: Counter[str] = Counter()
        self.warns: Counter[str] = Counter()
        self.infer: Counter[str] = Counter()
        self.skipped: set[int] = set()

    def skip(self, row: dict[str, Any], reason: str) -> None:
        n = row.get("_row", 0)
        if n in self.skipped:
            return
        self.skipped.add(n)
        self.skips[reason] += 1
        if len(self.r.examples) < MAX_EXAMPLES:
            self.r.examples.append({"row": n, "reason": reason})

    def warn(self, msg: str, n: int = 1) -> None:
        self.warns[msg] += n

    def inferred(self, what: str, n: int = 1) -> None:
        self.infer[what] += n

    def finish(self) -> ImportReport:
        self.r.skipped_rows = len(self.skipped)
        self.r.used_rows = self.r.received_rows - self.r.skipped_rows
        self.r.skip_reasons = dict(self.skips.most_common())
        self.r.warnings = dict(self.warns.most_common())
        self.r.inferred = dict(self.infer.most_common())
        return self.r
