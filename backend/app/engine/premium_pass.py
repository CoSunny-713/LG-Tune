"""고급 기능 이용권 장부 (D102, 화면 12 '이용 방식 선택', 12/8 사용자 "가짜 이용권 장부 만들기").

- 광고 보고 무료 → 1회 이용권 1장 / 1회 구매 → 1장 / ZONE+ 구독 → config.ZONE_PLUS_DAYS 동안 마음껏
- 고급 기능(zone_premium)을 한 번 쓰면 구독 중이 아니면 1장 줄어듦. 결과를 못 만들면 안 줄어듦
- 결제·광고 확인은 Billing 어댑터 뒤 — 지금은 FakeBilling(늘 성공, 영수증 fake-…). 진짜 결제·광고가 붙으면 어댑터만 바꿈
- 저장은 senior_settings 한 줄(key=premium_pass), 새 표 없음 (zone_signal 과 같은 방식)
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import count
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.db import SeniorSetting
from . import config

KEY = "premium_pass"


class NoPass(Exception):
    """이용권도 구독도 없음 → 화면 12 로."""


class PaymentFailed(Exception):
    """결제·광고 확인이 안 됨 (진짜 어댑터에서만 생김)."""


class Billing(Protocol):
    def ad_watched(self, senior_id: str, ad_id: str | None) -> bool: ...

    def charge(self, senior_id: str, item: str) -> str:
        """결제하고 영수증 id. 실패하면 PaymentFailed."""
        ...


class FakeBilling:
    """시연·테스트용. 광고는 늘 끝까지 본 것으로, 결제는 늘 성공으로 친다 (네트워크 없음)."""

    _n = count(1)

    def ad_watched(self, senior_id: str, ad_id: str | None) -> bool:
        return True

    def charge(self, senior_id: str, item: str) -> str:
        return f"fake-{item}-{next(self._n)}"


def make_billing() -> Billing:
    """진짜 결제·광고 연동은 사업화 뒤 (흐름 문서: 결제·광고 보상은 기술 검증 필요). 그때 여기서 고름."""
    return FakeBilling()


@dataclass
class PassState:
    tickets: int
    sub_until: datetime | None

    def subscribed(self, at: datetime) -> bool:
        return self.sub_until is not None and at < self.sub_until

    def can_use(self, at: datetime) -> bool:
        return self.subscribed(at) or self.tickets > 0


def _row(session: Session, senior_id: str) -> SeniorSetting | None:
    return session.scalars(
        select(SeniorSetting).where(SeniorSetting.senior_id == senior_id, SeniorSetting.key == KEY)
    ).first()


def state(session: Session, senior_id: str) -> PassState:
    v = (row.value if (row := _row(session, senior_id)) else {}) or {}
    until = v.get("sub_until")
    return PassState(int(v.get("tickets", 0)), datetime.fromisoformat(until) if until else None)


def _write(
    session: Session, senior_id: str, st: PassState, at: datetime, how: str, delta: int, note: str
) -> None:
    row = _row(session, senior_id)
    if row is None:
        row = SeniorSetting(senior_id=senior_id, key=KEY, value={})
        session.add(row)
    log = list((row.value or {}).get("log", []))
    log.append({"at": at.isoformat(), "how": how, "delta": delta, "note": note})
    row.value = {  # 새 dict 라야 JSON 칸이 저장됨
        "tickets": st.tickets,
        "sub_until": st.sub_until.isoformat() if st.sub_until else None,
        "log": log[-config.PASS_LOG_KEEP :],
    }
    session.flush()


def grant(
    session: Session, senior_id: str, how: str, at: datetime, billing: Billing, ad_id: str | None = None
) -> tuple[PassState, str]:
    """화면 12 에서 고른 이용 방식 → (새 상태, 영수증 id). 결제·광고 확인이 안 되면 PaymentFailed."""
    if how not in config.PASS_OPTIONS:
        raise ValueError(how)
    st = state(session, senior_id)
    if how == "ad":
        if not billing.ad_watched(senior_id, ad_id):
            raise PaymentFailed("광고를 끝까지 보지 않았어요")
        receipt = f"ad-{ad_id or 'fake'}"
        st.tickets += 1
    elif how == "buy":
        receipt = billing.charge(senior_id, "ticket")
        st.tickets += 1
    else:
        receipt = billing.charge(senior_id, "zone_plus")
        start = st.sub_until if st.subscribed(at) else at  # 구독 중에 또 사면 뒤로 이어 붙임
        st.sub_until = start + timedelta(days=config.ZONE_PLUS_DAYS)
    _write(session, senior_id, st, at, how, 1 if how != "subscribe" else 0, receipt)
    session.commit()
    return st, receipt


def check(session: Session, senior_id: str, at: datetime) -> PassState:
    """쓸 수 있으면 상태, 아니면 NoPass. 줄이지는 않음 (결과를 만든 뒤 use)."""
    st = state(session, senior_id)
    if not st.can_use(at):
        raise NoPass
    return st


def use(session: Session, senior_id: str, at: datetime, what: str) -> PassState:
    """고급 기능 결과를 하나 만든 뒤 호출. 구독 중이면 그대로, 아니면 1장 줄임."""
    st = check(session, senior_id, at)
    if not st.subscribed(at):
        st.tickets -= 1
        _write(session, senior_id, st, at, "use", -1, what)
    session.commit()
    return st
