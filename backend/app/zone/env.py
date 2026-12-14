"""ZONE 기능 설정 (backend/.env, 머리말 ZONE_). 팀 settings.py 는 고치지 않으려고 ZONE 폴더에 따로 둔다.

ZONE_AI=fake|claude            회차 정보 찾기·레시피·취미 가이드 (claude 는 ANTHROPIC_API_KEY + ALLOW_PAID_LLM=true 필요)
ZONE_SEARCH_MODEL / ZONE_AI_MODEL  기본 claude-haiku-5-5 (비용 표: Claude 문서 pricing)
ZONE_SEARCH_CAP_USD            한 번 실행에 쓸 최대 금액 (달러)
ZONE_GEOCODER=fake|nominatim   장소 → 좌표 (OpenStreetMap Nominatim, 키 없음, 1초에 1번)
ZONE_CONCERTS=fake|kopis       공연 일정·예매처 (KOPIS 공연예술통합전산망, ZONE_KOPIS_API_KEY)
                               꺼져 있거나 실패하면 받아 둔 일정(concerts_snapshot.json) → 시연 샘플 순서
ZONE_DEMO_ARTIST               좋아하는 가수를 안 골랐을 때 먼저 보여 줄 가수 (비우면 스냅샷 첫 가수)
ZONE_EATS=fake|real             나들이 계획 근처 밥집 (국내 TourAPI ZONE_TOURAPI_KEY · 해외 Google Places ZONE_GOOGLE_PLACES_KEY, eats.py)
ZONE_YOUTUBE=fake|api          편성 칸과 같은 프로그램 영상 찾기 (YouTube Data API v3, ZONE_YOUTUBE_API_KEY, ytsearch.py)
test 프로필이면 전부 가짜 (네트워크 금지 규칙).
"""

from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..settings import settings


class ZoneEnv(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="ZONE_", extra="ignore")

    ai: Literal["fake", "claude"] = "fake"
    search_model: str = "claude-haiku-5-5"
    ai_model: str = "claude-haiku-5-5"
    search_cap_usd: float = 2.0
    geocoder: Literal["fake", "nominatim"] = "fake"
    concerts: Literal["fake", "kopis"] = "fake"
    kopis_api_key: SecretStr = SecretStr("")
    demo_artist: str = ""
    youtube: Literal["fake", "api"] = "fake"
    eats: Literal["fake", "real"] = "fake"
    tourapi_key: SecretStr = SecretStr("")
    tourapi_url: str = "https://apis.data.go.kr/B551011/KorService2/locationBasedList2"
    google_places_key: SecretStr = SecretStr("")
    youtube_api_key: SecretStr = SecretStr("")

    def real(self, which: str) -> bool:
        """그 어댑터를 진짜로 쓸지. test 프로필이면 늘 False."""
        return settings.profile != "test" and getattr(self, which) not in ("fake",)


env = ZoneEnv()
