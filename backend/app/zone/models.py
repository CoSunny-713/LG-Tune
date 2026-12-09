"""ZONE 전용 표. 팀 표(models/db.py)는 고치지 않고, 같은 Base 에 ZONE 표만 더한다 (init_db 가 같이 만듦).

zones · zone_rejections · zone_settings 는 jinhyeok 브랜치와 같은 이름·칸이다 → 팀 DB(Supabase public)에
이미 만들어진 빈 표와 그대로 맞음 (팀 설계안 §0). 새 표: zone_signals(더 깊게·새롭게 고른 기록),
zone_episodes(회차 정보) · zone_places(가고 싶은 곳) · zone_prefs(응원 팀·가수 등 기능 설정).
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String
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


class ZoneEpisode(Base):
    """방송 회차마다 웹 검색으로 찾은 정보 (장소·음식·볼거리). 회차당 한 번만 찾고 모든 어르신이 같이 씀.

    출처가 그 회차를 가리킬 때만 facts 에 넣는다 (episode.py). 못 찾으면 status=none → "방송 정보에 없어요".
    """

    __tablename__ = "zone_episodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    series_key: Mapped[str] = mapped_column(String, index=True)
    air_date: Mapped[str] = mapped_column(String)  # YYYY-MM-DD
    title: Mapped[str] = mapped_column(String)
    channel_id: Mapped[str] = mapped_column(String, default="")
    themes: Mapped[list[str]] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(String)  # found | none | error
    places: Mapped[list[dict]] = mapped_column(
        JSON, default=list
    )  # {name, region, kind, note, lat, lng, sources}
    dishes: Mapped[list[dict]] = mapped_column(JSON, default=list)  # {name, recipe_url, sources}
    sources: Mapped[list[dict]] = mapped_column(JSON, default=list)  # {url, title}
    sample: Mapped[bool] = mapped_column(default=False)  # 손으로 붙인 시연 샘플 (화면에 '샘플' 표시)
    model: Mapped[str] = mapped_column(String, default="")
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    searched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ZonePlace(Base):
    """가고 싶은 곳 지도에 저장한 장소 (여행 ZONE)."""

    __tablename__ = "zone_places"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    region: Mapped[str] = mapped_column(String, default="")
    kind: Mapped[str] = mapped_column(String, default="")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    program_title: Mapped[str] = mapped_column(String, default="")
    air_date: Mapped[str] = mapped_column(String, default="")
    source_url: Mapped[str] = mapped_column(String, default="")
    sample: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)  # 지우기 = False
    saved_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ZonePref(Base):
    """ZONE 기능용 어르신 설정 한 줄 (응원 팀·좋아하는 가수·식구 수 등). key 마다 한 줄."""

    __tablename__ = "zone_prefs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    key: Mapped[str] = mapped_column(String)  # teams | artists | servings
    value: Mapped[list[str]] = mapped_column(default=list)
