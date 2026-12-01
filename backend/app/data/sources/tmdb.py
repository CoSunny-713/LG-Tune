"""TMDB (보강 2): TV 시리즈 검색·상세·출연진(aggregate credits)·인물.

- 인증: backend/.env 의 TMDB_API_KEY ("API 읽기 액세스 토큰", Bearer) → settings.tmdb_api_key 로만 읽는다.
  토큰은 로그·오류·원본 저장 어디에도 남기지 않는다.
- 받은 응답은 수집 DB raw_responses(source="tmdb")에 저장하고, 같은 요청은 다시 보내지 않는다 (캐시).
  kind: search(키 = 검색어) / tv(키 = TMDB id) / credits(키 = TMDB id) / season_credits(키 = "id:시즌") / person(키 = TMDB id)
- 요청 간격은 PoliteClient (기본 0.25초. TMDB 는 API 라 U+ 홈페이지보다 짧게, 그래도 초당 4번 이하)
- 언어는 한국어(ko-KR). 라이선스: 비상업 무료, 앱 정보 화면에 TMDB 로고·출처 문구 필요 (명세 7장)
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.settings import settings

from ..raw_store import load_raw, save_raw
from . import SourceError
from .http import PoliteClient

BASE = "https://api.themoviedb.org/3"
LANG = "ko-KR"
SOURCE = "tmdb"
TMDB_INTERVAL_S = 0.25


class TmdbClient:
    def __init__(self, collect: Session, client: PoliteClient | None = None, token: str | None = None):
        self.collect = collect
        self.client = client or PoliteClient(interval_s=TMDB_INTERVAL_S)
        self._token = token if token is not None else settings.tmdb_api_key.get_secret_value()
        self.cache_hits = 0

    @property
    def requests(self) -> int:
        return self.client.requests

    def _get(
        self,
        kind: str,
        key: str,
        path: str,
        params: dict[str, str] | None = None,
        keep: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """keep 을 주면 keep(응답) 이 참일 때만 캐시에 저장하고, 캐시에 있어도 거짓이면 다시 받는다."""
        cached = load_raw(self.collect, SOURCE, key, kind=kind)
        if cached is not None and (keep is None or keep(cached)):
            self.cache_hits += 1
            return cached
        if not self._token:
            raise SourceError("TMDB_API_KEY 가 비어 있음 (backend/.env)")
        data = self.client.get_json(
            f"{BASE}{path}",
            params={"language": LANG, **(params or {})},
            headers={"Authorization": f"Bearer {self._token}"},
        )
        if keep is None or keep(data):
            save_raw(self.collect, SOURCE, key, data, kind=kind)
            self.collect.commit()
        return data

    def search_tv(self, query: str) -> list[dict[str, Any]]:
        """제목으로 TV 시리즈 후보 (첫 쪽, 성인물 제외)."""
        data = self._get("search", query, "/search/tv", {"query": query, "include_adult": "false"})
        return data.get("results") or []

    def tv(self, tv_id: int) -> dict[str, Any]:
        """시리즈 상세: 방송사(networks)·첫 방송일·나라·회차 수."""
        return self._get("tv", str(tv_id), f"/tv/{tv_id}")

    def aggregate_credits(self, tv_id: int) -> dict[str, Any]:
        """시리즈 전체 출연진 (인물별 출연 회차 수 포함)."""
        return self._get("credits", str(tv_id), f"/tv/{tv_id}/aggregate_credits")

    def season_credits(self, tv_id: int, season: int) -> dict[str, Any]:
        """한 시즌의 출연진 (최신 시즌으로 지금 진행·고정을 판단할 때).

        출연진이 빈 응답은 캐시에 남기지 않는다: TMDB 에 나중에 올라오면 다음 실행에서 받도록.
        """
        return self._get(
            "season_credits",
            f"{tv_id}:{season}",
            f"/tv/{tv_id}/season/{season}/aggregate_credits",
            keep=lambda d: bool(d.get("cast")),
        )

    def person(self, person_id: int) -> dict[str, Any]:
        """인물: 다른 이름(also_known_as)·활동 분야·생일 (동명이인 구분용)."""
        return self._get("person", str(person_id), f"/person/{person_id}")
