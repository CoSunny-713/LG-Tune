"""고급 기능 이용권 장부 (D102, 화면 12 '이용 방식 선택').

- 이용권도 구독도 없으면 고급 기능은 402, 장부는 그대로
- 광고 → 1장, 1회 구매 → 1장, 쓰면 1장 줄어듦 / ZONE+ 구독 중엔 안 줄어듦, 기간 지나면 끝
- 결과를 못 만들면(고급 기능 없는 ZONE·없는 방송) 안 줄어듦
- 결제·광고는 가짜 어댑터: 영수증 fake-… / 진짜 어댑터가 실패하면 402 이고 장부 그대로
판정은 응답·DB 를 직접 본다.
"""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine import config, premium_pass
from app.main import app
from app.models.db import SeniorSetting

AT = "2026-12-01T09:00:00"
PASS = "/api/schedules/{}/premium/pass"
PREMIUM = "/api/schedules/{}/zones/my/{}/premium"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "pass.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def get_pass(client, at=AT, sid="s1"):
    r = client.get(PASS.format(sid), params={"at": at})
    assert r.status_code == 200, r.text
    return r.json()


def choose(client, how, at=AT, sid="s1"):
    r = client.post(PASS.format(sid), params={"at": at}, json={"how": how})
    assert r.status_code == 200, r.text
    return r.json()


def premium(client, ref="cat:memory", at=AT, sid="s1", **body):
    return client.post(PREMIUM.format(sid, ref), params={"at": at}, json=body)


def test_starts_empty_with_three_options(client):
    p = get_pass(client)
    assert (p["tickets"], p["subscribed"], p["can_use"]) == (0, False, False)
    assert [o["how"] for o in p["options"]] == ["ad", "buy", "subscribe"]
    assert p["options"][0]["title"] == "광고 보고 무료로 이용"
    assert all("원" not in o["note"] for o in p["options"])  # 금액은 사업 확정 전이라 안 씀


def test_no_pass_is_402_and_ledger_unchanged(client):
    r = premium(client)
    assert r.status_code == 402
    assert "이용권" in r.json()["detail"]
    assert get_pass(client)["tickets"] == 0


def test_ad_gives_one_ticket_and_use_takes_it(client):
    p = choose(client, "ad")
    assert (p["tickets"], p["can_use"]) == (1, True)
    r = premium(client)
    assert r.status_code == 200, r.text
    assert r.json()["tickets_left"] == 0
    assert get_pass(client)["tickets"] == 0
    assert premium(client).status_code == 402


def test_buy_gives_ticket_with_fake_receipt(client):
    p = choose(client, "buy")
    assert p["tickets"] == 1 and p["receipt"].startswith("fake-ticket-")
    choose(client, "ad")
    assert get_pass(client)["tickets"] == 2


def test_subscription_does_not_spend_and_expires(client):
    p = choose(client, "subscribe")
    assert p["subscribed"] and p["receipt"].startswith("fake-zone_plus-")
    for _ in range(3):
        r = premium(client)
        assert r.status_code == 200 and r.json()["tickets_left"] is None
    assert get_pass(client)["tickets"] == 0
    later = (datetime.fromisoformat(AT) + timedelta(days=config.ZONE_PLUS_DAYS, minutes=1)).isoformat()
    assert get_pass(client, at=later)["subscribed"] is False
    assert premium(client, at=later).status_code == 402


def test_subscribing_again_extends(client):
    choose(client, "subscribe")
    p = choose(client, "subscribe")
    until = datetime.fromisoformat(p["sub_until"])
    assert until == datetime.fromisoformat(AT) + timedelta(days=2 * config.ZONE_PLUS_DAYS)


def test_no_spend_when_no_result(client):
    choose(client, "ad")
    assert premium(client, ref="cat:music").status_code == 404  # 고급 기능 없는 ZONE
    assert premium(client, program_id="없는방송").status_code == 404
    assert get_pass(client)["tickets"] == 1


def test_zone_without_premium_is_404_even_without_pass(client):
    assert premium(client, ref="cat:music").status_code == 404


def test_payment_failure_keeps_ledger(db):
    class Broken:
        def ad_watched(self, senior_id, ad_id):
            return False

        def charge(self, senior_id, item):
            raise premium_pass.PaymentFailed("결제가 안 됐어요")

    at = datetime.fromisoformat(AT)
    for s in open_session(db):
        for how in ("ad", "buy", "subscribe"):
            with pytest.raises(premium_pass.PaymentFailed):
                premium_pass.grant(s, "s1", how, at, Broken())
        st = premium_pass.state(s, "s1")
        assert (st.tickets, st.sub_until) == (0, None)


def test_ledger_is_one_settings_row_with_log(client, db):
    choose(client, "ad")
    premium(client)
    for s in open_session(db):
        rows = s.query(SeniorSetting).filter_by(senior_id="s1", key=premium_pass.KEY).all()
        assert len(rows) == 1
        assert [x["how"] for x in rows[0].value["log"]] == ["ad", "use"]
        assert rows[0].value["log"][1]["note"] == "collection:cat:memory"


def test_unknown_senior_is_404(client):
    assert client.get(PASS.format("nobody"), params={"at": AT}).status_code == 404
    assert client.post(PASS.format("nobody"), params={"at": AT}, json={"how": "ad"}).status_code == 404


def test_bad_option_is_422(client):
    assert client.post(PASS.format("s1"), params={"at": AT}, json={"how": "free"}).status_code == 422
