"""DB 구조 (공통 약속 · SQLAlchemy). PostgreSQL(팀 공용) 과 SQLite(파일·테스트) 둘 다에서 돈다.

어느 DB 에 붙을지는 make_engine 에 주는 값으로 정한다 (보통 settings.mymode_db_path = backend/.env 의 MYMODE_DB_PATH):
- `postgresql://아이디:비밀번호@주소:5432/DB이름` 처럼 주소면 PostgreSQL
- `data/mymode.db` 처럼 파일 경로면 SQLite (지금까지와 같음)

표 8개:
| 표 | 한 줄 = | 누가 채우나 |
| channels | 채널 하나 (번호·이름) | A |
| programs | 편성표의 방송 한 편 | A |
| lg_contents | 빈 시간에 끼울 LG채널·VOD 콘텐츠 | A |
| seniors | 가상 어르신 한 명 (첫날 정보 포함) | A(가족 화면) |
| watch_logs | 시청 기록 한 건 | C(TV 화면) / 샘플 |
| user_rules | 음성 명령으로 생긴 규칙 (빼기·챙기기·오늘만·쉬기) | B(음성 명령 API) |
| plan_items | 엔진이 만든 하루표의 한 칸 | B |
| plan_versions | 하루표 변경 기록 (버전·바뀐 칸·이유) | B |
| usage_log | AI 호출(STT·LLM·TTS) 한 번 — 비용 계산용 (D82) | 호출하는 쪽 (engine/usage.py 한 줄) |

바꾸면 docs/명세.md 도 같이 고치고 3명 모두 확인.
"""

import re
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, create_engine, event
from sqlalchemy import String as _String
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

# like·dislike = 시리즈 점수 ±1 (D59) / next(0.5)·help·dislike = 쉬어가기 무게 / none = 영향 없음
# (확실한 거절은 user_rules)
Feedback = Literal["none", "next", "help", "like", "dislike"]
HowStarted = Literal[
    "chosen", "continued", "plan"
]  # 직접 고름(말·리모컨) / 앞 방송에서 이어짐 / 하루표 추천으로
RuleKind = Literal[
    "exclude", "pin", "skip_today", "rest_day", "unpause", "prefer"
]  # 앞으로 빼기 / 항상 챙기기 / 오늘만 넘기기 / 오늘은 그만 / 쉬어가기 되돌리기(그날까지의 반복 거절은 잊음)
# / 시간대 장르("아침엔 뉴스": target_type=genre, from_time~to_time 에 시작하는 그 장르 1편, D70)
EndReason = Literal["completed", "skipped", "help_cancel", "channel_change", "power_off"]  # 시청이 끝난 이유
CastRole = Literal["host", "lead", "regular", "guest"]  # 진행자·주연 / 고정 출연 / 손님
PrefSource = Literal[
    "child", "self", "none"
]  # 첫날 관심사 출처: 자녀가 설치 때 고름 > 본인이 고름 > 없음 (기본 장르는 두지 않음)


# 글자 칸. PostgreSQL 에서는 글자 순서를 "C"(코드 순)로 고정한다 — SQLite·파이썬 정렬과 같은 순서.
# 안 그러면 서버 설정(ko_KR, en_US …)에 따라 `order by 채널·방송 id` 순서가 달라져 하루표가 달라질 수 있다.
String = _String().with_variant(_String(collation="C"), "postgresql")


class Base(DeclarativeBase):
    type_annotation_map: ClassVar = {dict[str, Any]: JSON, list[str]: JSON}


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # 예: "KBS1"
    number: Mapped[int] = mapped_column(Integer)  # 리모컨 채널 번호 (통신사마다 다름 → A가 표로 관리)
    name: Mapped[str] = mapped_column(String)


class Program(Base):
    __tablename__ = "programs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id"))
    title: Mapped[str] = mapped_column(String)
    series_key: Mapped[str] = mapped_column(String, index=True)  # 같은 프로그램의 회차를 묶는 키
    genre: Mapped[str] = mapped_column(String)  # 대표 장르 1개
    genres: Mapped[list[str]] = mapped_column(default=list)  # 장르 전부 (외부 편성표). 비면 [genre] 로 봄
    start: Mapped[datetime] = mapped_column(DateTime)
    end: Mapped[datetime] = mapped_column(DateTime)
    cast: Mapped[list[str]] = mapped_column(default=list)  # 출연자 이름
    cast_roles: Mapped[dict[str, Any]] = mapped_column(default=dict)  # {이름: CastRole}, 없으면 역할 무게 1.0
    episode: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # 회차 (같은 회차는 하루 1번). 모르면 None
    is_new: Mapped[bool] = mapped_column(default=False)  # 새 회차 (재방송 아님)
    is_live: Mapped[bool] = mapped_column(default=False)  # 생방송


class Senior(Base):
    __tablename__ = "seniors"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    age: Mapped[int] = mapped_column(Integer)
    wake_time: Mapped[str] = mapped_column(String, default="06:00")  # HH:MM
    sleep_time: Mapped[str] = mapped_column(String, default="22:00")
    pref_source: Mapped[str] = mapped_column(String, default="none")  # PrefSource
    # 첫날 정보: {"series": [...], "cast": [...], "genres": [...]}
    seed_prefs: Mapped[dict[str, Any]] = mapped_column(default=dict)
    family_picks: Mapped[list[str]] = mapped_column(default=list)  # 가족이 추천한 series_key
    fixed_breaks: Mapped[list[str]] = mapped_column(
        default=list
    )  # 매일 비우는 시간 ["12:00-12:30"] (식사·약, 가족 입력)


class WatchLog(Base):
    __tablename__ = "watch_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    channel_id: Mapped[str] = mapped_column(String)
    series_key: Mapped[str] = mapped_column(String)
    genre: Mapped[str] = mapped_column(String)  # 대표 장르 1개
    genres: Mapped[list[str]] = mapped_column(default=list)  # 장르 전부. 비면 [genre] 로 봄
    cast: Mapped[list[str]] = mapped_column(default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    watched_min: Mapped[float] = mapped_column(Float)  # 5분 미만은 취향 계산에서 무시
    feedback: Mapped[str] = mapped_column(String, default="none")  # Feedback
    how_started: Mapped[str] = mapped_column(String, default="chosen")  # HowStarted
    cancelled: Mapped[bool] = mapped_column(default=False)  # "방금 거 취소" → 학습에서 제외
    end_reason: Mapped[str | None] = mapped_column(
        String, nullable=True, default="completed"
    )  # EndReason (없으면 끝까지 봄)


class LgContent(Base):
    """빈 시간에 끼울 LG채널(무료 채널)·VOD 콘텐츠. 시간에 맞춰 언제든 틀 수 있다고 가정."""

    __tablename__ = "lg_contents"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String)
    genre: Mapped[str] = mapped_column(String)
    cast: Mapped[list[str]] = mapped_column(default=list)
    duration_min: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String, default="LG채널")  # LG채널 | LG VOD


class UserRule(Base):
    """음성 명령으로 생긴 규칙. 점수가 아니라 규칙이라 반드시 지켜진다."""

    __tablename__ = "user_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # RuleKind
    target_type: Mapped[str] = mapped_column(String, default="series")  # series | genre | none
    target: Mapped[str] = mapped_column(String, default="")  # series_key 또는 장르
    date: Mapped[str | None] = mapped_column(String, nullable=True)  # skip_today·rest_day 는 그날만
    from_time: Mapped[str | None] = mapped_column(String, nullable=True)  # rest_day: 이 시각(HH:MM)부터 쉬기
    # prefer: from_time~to_time(HH:MM, 끝 미포함, 끝이 더 이르면 다음 날) 에 시작
    to_time: Mapped[str | None] = mapped_column(String, nullable=True)
    active: Mapped[bool] = mapped_column(default=True)  # "방금 거 취소" → False
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class PlanItem(Base):
    __tablename__ = "plan_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    date: Mapped[str] = mapped_column(String, index=True)  # YYYY-MM-DD
    program_id: Mapped[str] = mapped_column(String)  # programs.id 또는 lg_contents.id
    score: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String)  # 화면에 보여 줄 고른 이유
    kind: Mapped[str] = mapped_column(String, default="pick")  # pick | fill(채널 유지) | lg(LG 콘텐츠)
    start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # 칸 시작 (변경 기록 비교용)
    end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PlanVersion(Base):
    """하루표 변경 기록: 하루표가 다시 만들어져 칸이 바뀔 때마다 한 줄 (버전, 이유, 바뀐 칸)."""

    __tablename__ = "plan_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    date: Mapped[str] = mapped_column(String, index=True)  # YYYY-MM-DD
    version: Mapped[int] = mapped_column(Integer)  # 그날 1, 2, 3 ...
    reason: Mapped[str] = mapped_column(
        String, default=""
    )  # 다시 만든 까닭 (예: "하루표 조회", "음성 명령: 이제 안 볼래")
    changes: Mapped[list[str]] = mapped_column(
        default=list
    )  # [{change: 추가/빠짐, program_id, title, start, why}]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Zone(Base):
    """관심사 ZONE (요리·송미란 …). 주제 4칸 중 하나라도 맞는 방송·VOD 를 모아 따로 편성 (D58·D63)."""

    __tablename__ = "zones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    name: Mapped[str] = mapped_column(String)  # "요리 ZONE" (바꿀 수 있음)
    genres: Mapped[list[str]] = mapped_column(default=list)  # 장르 ZONE
    series: Mapped[list[str]] = mapped_column(default=list)  # 시리즈 ZONE (series_key)
    cast: Mapped[list[str]] = mapped_column(default=list)  # 인물 ZONE
    keywords: Mapped[list[str]] = mapped_column(default=list)  # 제목에서만 찾음
    origin: Mapped[str] = mapped_column(String, default="user")  # user(직접 요청) | suggested(제안 승인)
    favorite: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)  # 지우기 = False (기록 보존)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ZoneRejection(Base):
    """ZONE 제안 거절. 거절 날짜부터 14일(config.ZONE_REJECT_DAYS) 동안 같은 주제는 다시 제안 안 함."""

    __tablename__ = "zone_rejections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # genre | cast
    value: Mapped[str] = mapped_column(String)
    date: Mapped[str] = mapped_column(String)  # YYYY-MM-DD (가상 날짜)


class ZoneSetting(Base):
    """나의 ZONE 목록 설정 (D82): 숨기기·순서. 기본(카테고리) ZONE 과 만든 ZONE 을 같은 방식으로 다룸.
    행이 없으면 = 보임·자동 순서. 새 표라서 옛 DB 도 그대로 열림."""

    __tablename__ = "zone_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    ref: Mapped[str] = mapped_column(String)  # "cat:music"(기본 ZONE) | "zone:3"(만든 ZONE, zones.id)
    hidden: Mapped[bool] = mapped_column(default=False)
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 직접 정한 순서 (없으면 자동)


class ConversationTurn(Base):
    """음성 대화 한 마디 (D74, 설계/음성_기억_설계.md 10절). 원문은 건강 단어·번호를 가린 뒤 저장, 30일 뒤 삭제.
    effect_*: 이 말로 생긴 규칙·메모 ("방금 거 취소"가 끄는 대상)."""

    __tablename__ = "conversation_turns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    role: Mapped[str] = mapped_column(String)  # user | assistant
    text: Mapped[str] = mapped_column(String)  # 가린 문장
    masked: Mapped[bool] = mapped_column(default=False)
    kind: Mapped[str] = mapped_column(String, default="chat")  # 해석 결과 (voice_parse.Intent.kind)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)  # 음성 인식 신뢰도
    effect_type: Mapped[str | None] = mapped_column(String, nullable=True)  # rule | memo
    effect_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    undone: Mapped[bool] = mapped_column(default=False)
    at: Mapped[datetime] = mapped_column(DateTime)  # 가상 시각


class SeniorMemo(Base):
    """어르신 기억(메모) 한 줄 (D74). 표(seed_prefs·user_rules·feedback)에 못 담는 말만. 하루표를 직접 바꾸지 않음 —
    밤 정리가 '제안'(status=proposed)을 만들고 가족이 승인하면 기존 칸(seed_prefs·fixed_breaks)에 반영.
    evidence 가 없으면 답할 때 안 씀 (근거 없으면 말 안 함)."""

    __tablename__ = "senior_memos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # taste | routine | person | request | qa | proposal
    text: Mapped[str] = mapped_column(String)  # 한 줄 정리 "요리를 좋아하신다고 하심"
    slots: Mapped[dict[str, Any]] = mapped_column(default=dict)  # {"genre":"요리","like":true} 등
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list
    )  # [{"turn": id, "at": "YYYY-MM-DDTHH:MM"}]
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    pinned: Mapped[bool] = mapped_column(default=False)  # 가족이 고정 → 만료 안 됨
    status: Mapped[str] = mapped_column(String, default="active")  # active | proposed | applied | deleted
    source: Mapped[str] = mapped_column(String, default="voice")  # voice | family | consolidation
    created_at: Mapped[datetime] = mapped_column(DateTime)  # 가상 시각


class SeniorSetting(Base):
    """어르신별 설정 한 칸 (D82). key = assistant(AI 시청 도우미 켜짐·개입 수준) | sound(소리 설정·되돌리기용 직전 값).
    값 모양은 engine/assistant.py 가 정함 — 설정이 늘어도 표를 안 바꾸려고 key·value 로 둠."""

    __tablename__ = "senior_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    senior_id: Mapped[str] = mapped_column(ForeignKey("seniors.id"), index=True)
    key: Mapped[str] = mapped_column(String)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)


class UsageLog(Base):
    """AI 호출(STT·LLM·TTS) 한 번 = 한 줄 (D82). 비용 계산용 — engine/usage.py 가 쓰고 engine/usage_cost.py 가 읽음.
    말·문장 원문, API 키는 넣지 않는다 (크기만). 종류마다 쓰는 칸이 다르고 나머지는 비움."""

    __tablename__ = "usage_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(
        DateTime, index=True
    )  # 실제 시각 (UTC). 가상 시각 아님 — 요금은 실제로 나감
    kind: Mapped[str] = mapped_column(String, index=True)  # stt | llm | tts
    provider: Mapped[str] = mapped_column(String, default="")  # claude | openai | qwen | fake ...
    model: Mapped[str] = mapped_column(String)  # 모델 이름 (단가표의 키)
    purpose: Mapped[str] = mapped_column(String, default="")  # 어디서 불렀나 (예: voice.understand_llm)
    audio_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # STT: 들은 길이 / TTS: 만든 길이
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)  # LLM (못 받았으면 비움)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)  # LLM
    chars: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )  # TTS: 읽은 글자 수 / LLM: 보낸 글+받은 글
    cached: Mapped[bool] = mapped_column(default=False)  # 캐시에서 꺼냄 = 실제 호출·요금 없음
    status: Mapped[str] = mapped_column(String, default="ok")  # ok | error | timeout


TEAM_PREFIX = "team:"  # make_engine("team:a_dev") = 팀 DB(settings.team_db_url)의 a_dev 스키마 (실험 브랜치)
_PUBLIC_WRITE = re.compile(
    r"^\s*(?:insert\s+into|update|delete\s+from|truncate(?:\s+table)?|drop\s+\w+(?:\s+if\s+exists)?"
    r"|alter\s+\w+|create\s+(?:unique\s+)?(?:table|index|sequence|schema)(?:\s+if\s+not\s+exists)?)"
    r"\s+(?:only\s+)?\"?public\"?\s*\.",
    re.IGNORECASE,
)


def refuse_public_write(statement: str) -> None:
    """public 스키마에 쓰는 SQL 이면 PermissionError. 읽기(select ... from public.x)는 막지 않는다."""
    if _PUBLIC_WRITE.match(statement):
        raise PermissionError(f"public 스키마 쓰기 거부: {statement.split(chr(10))[0][:80]}")


def make_team_engine(schema: str) -> Engine:
    """팀 DB 의 개인 스키마로 엔진을 연다. 접속은 app.data.team_sync.connect 그대로 (주소는 출력 안 함).
    표 이름은 모두 그 스키마로 바뀌고(schema_translate_map + search_path), public 쓰기는 거부한다."""
    from app.data.team_sync import check_target, connect
    from app.settings import settings

    if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema or "") or schema == "public":
        raise ValueError(f"개인 스키마 이름이어야 함 (public 안 됨): {schema!r}")
    check_target(settings.team_db_url, settings.profile, settings.mymode_db_path)
    url = settings.team_db_url

    def creator() -> Any:
        conn = connect(url, read_only=False)
        conn.execute(f"SET search_path TO {schema}")
        conn.commit()
        return conn

    engine = create_engine("postgresql+psycopg://", creator=creator).execution_options(
        schema_translate_map={None: schema}
    )
    event.listen(engine, "before_cursor_execute", lambda _c, _cur, stmt, *_a: refuse_public_write(stmt))
    print(f"엔진 DB: 팀 DB 스키마 '{schema}' (public 쓰기 거부)", flush=True)
    return engine


def is_url(target: str | Path) -> bool:
    """DB 주소인가 (아니면 SQLite 파일 경로)."""
    return "://" in str(target)


def _pg_url(target: str) -> str:
    """Supabase·Neon 등이 주는 `postgres://`·`postgresql://` 주소를 우리가 쓰는 드라이버(psycopg 3) 주소로 맞춘다."""
    scheme, rest = target.split("://", 1)
    return f"postgresql+psycopg://{rest}" if scheme in ("postgres", "postgresql") else target


_shared: dict[
    str, Engine
] = {}  # 주소 → 엔진. 서버 DB 는 연결을 모아 두고 다시 쓴다 (요청마다 새로 붙지 않게)
_ready: set[str] = set()  # 표를 이미 만든 주소 (요청마다 다시 확인하지 않게)


def _sqlite_engine(path: Path, lock_wait_s: float | None = None) -> Engine:
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{path}", connect_args={} if lock_wait_s is None else {"timeout": lock_wait_s}
    )

    @event.listens_for(engine, "connect")
    def _check_references(con: Any, _record: Any) -> None:
        # PostgreSQL 처럼 "없는 채널·어르신을 가리키는 줄"을 막는다 (SQLite 는 기본이 꺼짐).
        # 꺼 두면 SQLite 테스트는 통과하는데 팀 PostgreSQL 에서만 실패하는 코드가 생긴다
        con.execute("PRAGMA foreign_keys=ON")

    return engine


def make_engine(target: str | Path, lock_wait_s: float | None = None) -> Engine:
    """target 이 DB 주소면 그 서버(PostgreSQL)에, 파일 경로면 SQLite 파일(":memory:" 포함)에 붙는다.
    lock_wait_s: SQLite 파일이 잠겨 있을 때 기다릴 시간(초). 서버 DB 에는 안 씀."""
    if not str(target).strip():
        raise ValueError("DB 위치가 비었어요. backend/.env 의 MYMODE_DB_PATH 를 지우거나 값을 채워 주세요")
    if str(target).startswith(TEAM_PREFIX):  # 팀 DB 개인 스키마 (팀원 엔진 v2 실험, d0bc3b6)
        return make_team_engine(str(target)[len(TEAM_PREFIX) :])
    if not is_url(target):
        return _sqlite_engine(Path(target), lock_wait_s)
    url = _pg_url(str(target))
    if url.startswith("sqlite"):
        return create_engine(url)
    if url not in _shared:
        # pool_pre_ping: 끊긴 연결을 쓰기 전에 알아채고 다시 붙음 (무료 클라우드 DB 는 쉬면 연결을 끊음)
        # connect_timeout: 서버가 죽었을 때 요청이 끝없이 매달리지 않게 (초)
        _shared[url] = create_engine(
            url, pool_pre_ping=True, pool_size=5, max_overflow=5, connect_args={"connect_timeout": 5}
        )
    return _shared[url]


def is_shared(engine: Engine) -> bool:
    """여러 요청이 같이 쓰는 서버 DB 엔진인가. 그러면 쓰고 나서 dispose 하지 않는다 (close_engine 사용)."""
    return any(e is engine for e in _shared.values())


def close_engine(engine: Engine) -> None:
    """다 쓴 엔진 정리. SQLite 는 파일 연결을 닫고 (Windows 파일 잠금 방지), 서버 DB 는 연결을 남겨 다시 쓴다."""
    if not is_shared(engine):
        engine.dispose()


def describe(target: str | Path) -> str:
    """사람에게 보여 줄 DB 이름 (비밀번호는 가림)."""
    return (
        make_url(_pg_url(str(target))).render_as_string(hide_password=True) if is_url(target) else str(target)
    )


def init_db(engine: Engine) -> None:
    """없는 표를 만든다. 서버 DB 는 프로그램이 켜진 뒤 한 번만 확인한다."""
    key = str(engine.url) if is_shared(engine) else ""
    if key and key in _ready:
        return
    Base.metadata.create_all(engine)
    if key:
        _ready.add(key)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)
