"""테스트 공통 준비."""

import pytest

from app.engine import usage


@pytest.fixture(autouse=True)
def _no_usage_log(monkeypatch):
    """AI 호출 기록(usage_log)은 테스트에서 기본으로 끈다 — 개발 DB 파일에 테스트 기록이 섞이지 않게.
    기록을 보는 테스트(test_usage.py)만 임시 DB 로 다시 켠다."""
    monkeypatch.setattr(usage.cfg, "enabled", False)
