"""ZONE 전용 표. 팀 표(models/db.py)는 고치지 않고, 같은 Base 에 ZONE 표만 더한다 (init_db 가 같이 만듦).

zones · zone_rejections · zone_settings 는 jinhyeok 브랜치와 같은 이름·칸이다 → 팀 DB(Supabase public)에
이미 만들어진 빈 표와 그대로 맞음 (팀 설계안 §0). zone_signals 만 새 표 (더 깊게·새롭게 고른 기록).
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ..models.db import Base


class Zone(Base):
    """어르신이 더한 ZONE. 지금은 취향 조합 ZONE 만 (origin = 'mix:food+memory+travel')."""

    __tablename__ = "zones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    genres: Mapped[list[str]] = mapped_column(default=list)
    series: Mapped[list[str]] = mapped_column(default=list)
    cast: Mapped[list[str]] = mapped_column(default=list)
    keywords: Mapped[list[str]] = mapped_column(default=list)
    origin: Mapped[str] = mapped_column(String, default="user")
    favorite: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)  # 지우기 = False (기록 보존)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ZoneRejection(Base):
    """제안 거절. 거절 날부터 config.REJECT_DAYS 일 동안 같은 조합은 다시 제안 안 함."""

    __tablename__ = "zone_rejections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # mix
    value: Mapped[str] = mapped_column(String)  # 조합 열쇠 'food+travel'
    date: Mapped[str] = mapped_column(String)  # YYYY-MM-DD (가상 날짜)


class ZoneSetting(Base):
    """나의 ZONE 목록 설정 (숨기기·순서). 행이 없으면 보임·기본 순서."""

    __tablename__ = "zone_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    ref: Mapped[str] = mapped_column(String)  # theme:food | zone:3
    hidden: Mapped[bool] = mapped_column(default=False)
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ZoneSignal(Base):
    """'취향 더하기(더 깊게) · 넓히기(새롭게)'로 고른 세부 주제. 그 ZONE 편성만 며칠 밀어 줌 (하루표는 안 바뀜)."""

    __tablename__ = "zone_signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    ref: Mapped[str] = mapped_column(String)
    direction: Mapped[str] = mapped_column(String)  # deeper | wider
    facet: Mapped[str] = mapped_column(String)  # 미는 세부 주제 (themes.FACETS 키)
    date: Mapped[str] = mapped_column(String)  # 고른 날 (가상 날짜)
    active: Mapped[bool] = mapped_column(default=True)  # 되돌리기 = False
