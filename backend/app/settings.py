"""실행 설정. 값은 backend/.env 또는 환경 변수에서 읽는다.

PROFILE: dev(일상 개발) / test(자동 테스트, 전부 가짜) / demo(시연, 전부 진짜)
"""

from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    profile: Literal["dev", "test", "demo"] = "dev"
    llm_provider: Literal["fake", "claude", "openai"] = "fake"
    llm_fallback: Literal["none", "qwen_local", "exaone"] = "none"
    judge_provider: Literal["fake", "local", "jev", "claude"] = "fake"  # 응/아니·명령·관련성 판단
    stt_provider: Literal["fake", "whisper"] = "fake"
    tts_provider: Literal["fake", "supertonic", "custom"] = "fake"
    chat_enabled: bool = True  # 대화 기능 켜기/끄기 (편성만 쓸 때 false)
    llm_timeout_s: float = 3.0  # 이 시간 넘으면 고정 멘트로 답
    clock_speed: float = 1.0
    demo_mode: bool = False

    anthropic_api_key: str = ""
    jev_api_key: str = ""
    claude_realtime_model: str = "claude-haiku-5-5"
    claude_batch_model: str = "claude-sonnet-5-5"
    openai_api_key: str = ""
    openai_model: str = ""  # 쓰는 사람이 backend/.env 에 모델 이름을 넣는다
    # TMDB "API 읽기 액세스 토큰" (Bearer). SecretStr 이라 출력해도 값이 보이지 않음. 쓸 때 .get_secret_value()
    tmdb_api_key: SecretStr = SecretStr("")
    # 데이터 보강용 LLM (A · 데이터, backend/app/data/enrich/judge.py). test 프로필에서는 항상 fake
    data_llm_provider: Literal["fake", "gemini", "claude"] = "gemini"
    gemini_api_key: SecretStr = SecretStr("")  # Gemini API 키 (무료 등급). 쓸 때 .get_secret_value()
    # 2.5 Flash 는 새 사용자에게 막혔고, 3.x 는 무료 등급에서 검색(google_search)이 안 됨 (429). 검색은 유료 등급이나 claude 로
    gemini_search_model: str = "gemini-3.5-flash"
    gemini_judge_model: str = (
        "gemini-3.5-flash"  # 검색 없는 판단 모델 (시험: 3-flash-preview 보다 모름이 적고 틀림 0)
    )
    gemini_daily_search_limit: int = 500  # 하루 검색 한도. 넘으면 멈추고 다음 날 이어서

    db_path: str = "data/tune.db"  # 대화 기록(보류 기능)
    mymode_db_path: str = "data/mymode.db"  # 편성표·어르신·시청 기록 (SQLAlchemy)


settings = Settings()
