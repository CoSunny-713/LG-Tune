"""프로그램(시리즈)별로 채운 값 저장 — 한 번 알아낸 건 다시 안 묻는다.

편성표(programs)는 수집기가 매일 다시 쓰므로, 채운 값은 여기 따로 두고 명령을 돌릴 때마다 programs 에 다시 입힌다 (돈 안 듦).
basis 로 값이 어디서 왔는지 구분한다: source(출처 있는 값) > rule_title·rule_channel(규칙) > llm(추정).
"""

from datetime import datetime

from sqlalchemy import DateTime, Float, String
from sqlalchemy.orm import Mapped, mapped_column

from ...models.db import Base

BASIS_RANK = {"source": 3, "rule_title": 2, "rule_channel": 2, "llm": 1}


class SeriesInfo(Base):
    __tablename__ = "series_info"

    series_key: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String, default="")
    genre: Mapped[str] = mapped_column(String, default="")  # "" = 물어봤지만 모름 (다시 안 물음)
    tags: Mapped[list[str]] = mapped_column(default=list)
    basis: Mapped[str] = mapped_column(String, index=True)  # source | rule_title | rule_channel | llm
    detail: Mapped[str] = mapped_column(String, default="")  # 출처 이름·걸린 키워드
    model: Mapped[str] = mapped_column(String, default="")  # llm 일 때 모델 이름
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)  # llm 일 때 0~1
    updated_at: Mapped[datetime] = mapped_column(DateTime)
