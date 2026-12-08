"""자동 전환 예외 동작 (D90). 근거: 경쟁 서비스 공식 문서 분석의 검수 항목 T03·T05·T06·T08~T14·T18·T19·T21~T24·T26.

s1 12/1 하루표: 16:30 KBS1 노래교실 · 17:30 KBS1 · 20:30 KBS1 드라마 · 21:30 KBS2 사랑의 계절(~22:50, 취침 22:00).
판정은 응답·DB 를 직접 봄.
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.engine import config
from app.main import app
from app.models.db import PlanItem, Program

DAY = "2026-12-01"
SONG = "KBS1-20261201-1630"
LOVE = "KBS2-20261201-2130"
LOVE_ID = f"plan|{LOVE}|20261201T2130"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "guard.db"


@pytest.fixture
def client(db):
    def s():
        yield from open_session(db)

    app.dependency_overrides[get_session] = s
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def t(hhmm: str) -> str:
    return f"{DAY}T{hhmm}:00" if len(hhmm) == 5 else f"{DAY}T{hhmm}"


def prompt(client, at, **params):
    r = client.get("/api/schedules/s1/switch-prompt", params={"at": t(at), **params})
    assert r.status_code == 200, r.text
    return r.json()


def result(client, sid, status, at, channel_id=None):
    r = client.post(
        "/api/schedules/s1/switch-result",
        json={"switch_id": sid, "status": status, "at": t(at), "channel_id": channel_id},
    )
    assert r.status_code == 200, r.text
    return r.json()


def edit(db, fn):
    s = next(open_session(db))
    fn(s)
    s.commit()
    s.close()


# ── 같은 전환은 한 번만 (T05·T26) ──


def test_same_slot_keeps_same_switch_id(client):
    a, b = prompt(client, "21:29"), prompt(client, "21:30")
    assert a["kind"] == b["kind"] == "slot"
    assert a["switch"]["switch_id"] == b["switch"]["switch_id"] == LOVE_ID
    assert a["status"] == "requested"


def test_sent_switch_is_not_issued_again(client):
    sid = prompt(client, "21:29")["switch"]["switch_id"]
    assert result(client, sid, "sent", "21:30")["status"] == "sent"
    again = prompt(client, "21:30:10")
    assert again["switch"] is None and again["hold"] == "sent"


def test_confirmed_switch_is_done(client):
    sid = prompt(client, "21:29")["switch"]["switch_id"]
    st = result(client, sid, "confirmed", "21:30", "KBS2")
    assert st["status"] == "confirmed" and st["seen_channel_id"] == "KBS2"
    again = prompt(client, "21:31")
    assert again["kind"] == "none" and again["switch"] is None and again["status"] == "confirmed"


def test_already_on_target_channel_does_not_switch(client):
    r = prompt(client, "21:30", current_channel="KBS2")
    assert r["kind"] == "none" and r["switch"] is None and r["hold"] == "same_channel"
    assert r["program_id"] == LOVE  # 방송 정보는 새 칸으로


def test_power_on_starts_the_same_slot_fresh(client):
    """껐다 켜면 같은 칸이어도 다시 틀어야 함 — 꺼지기 전의 '확인됨'을 들고 있지 않음."""
    result(client, prompt(client, "21:29")["switch"]["switch_id"], "confirmed", "21:30", "KBS2")
    on = prompt(client, "21:40", power_on=True)
    assert on["kind"] == "on" and on["switch"]["switch_id"] == LOVE_ID and on["status"] == "requested"


# ── 보냄과 실제로 바뀜은 다름 (T13·T14) ──


def test_ack_without_seen_channel_is_not_confirmed(client):
    sid = prompt(client, "21:29")["switch"]["switch_id"]
    assert result(client, sid, "confirmed", "21:30")["status"] == "sent"


def test_seen_other_channel_is_failed(client):
    sid = prompt(client, "21:29")["switch"]["switch_id"]
    st = result(client, sid, "confirmed", "21:30", "KBS1")
    assert st["status"] == "failed" and st["text"]


def test_failed_is_told_and_not_retried(client):
    sid = prompt(client, "21:29")["switch"]["switch_id"]
    result(client, sid, "failed", "21:30")
    for at in ("21:31", "21:33"):
        r = prompt(client, at)
        assert r["switch"] is None and r["hold"] == "failed" and r["text"]


def test_no_confirmation_becomes_unknown_not_success(client):
    sid = prompt(client, "21:29")["switch"]["switch_id"]
    result(client, sid, "sent", "21:30")
    assert config.SWITCH_CONFIRM_SEC < 120
    st = client.get("/api/schedules/s1/switch-state", params={"at": t("21:32")}).json()
    assert st["status"] == "unknown" and st["text"]
    r = prompt(client, "21:32")
    assert r["switch"] is None and r["hold"] == "unknown"


def test_late_result_of_older_switch_does_not_overwrite(client):
    """T08: 앞 전환의 결과가 늦게 와도 지금 전환은 그대로. 본 채널은 버리지 않음."""
    old = prompt(client, "16:29")["switch"]["switch_id"]
    new = prompt(client, "21:29")["switch"]["switch_id"]
    st = result(client, old, "confirmed", "21:29:30", "KBS1")
    assert st["stale"] is True and st["switch_id"] == new and st["status"] == "requested"
    assert st["seen_channel_id"] == "KBS1"


# ── 패널이 열린 동안 미루고, 닫을 때 지금 칸만 (T06·T23·T24) ──


def test_panel_open_holds_then_resume_evaluates_now_slot_once(client):
    assert prompt(client, "21:29", panel_open=True) == {
        **prompt(client, "21:29", panel_open=True),
        "kind": "none",
        "switch": None,
        "hold": "panel_open",
    }
    assert prompt(client, "21:30", panel_open=True)["switch"] is None
    late = prompt(client, "21:42")  # 창(시작 뒤 5분)이 지남 → 보통 물음은 안 냄
    assert late["switch"] is None
    r = prompt(client, "21:42", resume=True)
    assert r["kind"] == "slot" and r["switch"]["switch_id"] == LOVE_ID
    assert r["switch"]["when"] == t("21:42")
    result(client, LOVE_ID, "confirmed", "21:42", "KBS2")
    assert prompt(client, "21:43", resume=True)["switch"] is None


def test_resume_does_not_run_slots_that_already_ended(client):
    """T18·T23: 16:25 에 패널을 열고(또는 자리를 비우고) 19:00 에 돌아옴 → 지난 16:30·17:30 칸을 몰아서 내지 않음."""
    prompt(client, "16:29", panel_open=True)
    r = prompt(client, "19:00", resume=True)
    assert r["kind"] == "none" and r["switch"] is None


def test_resume_keeps_manual_pause(client):
    """T15: 직접 고른 방송을 보는 중이면 패널을 닫아도 자동 편성이 안 덮음."""
    m = client.post("/api/schedules/s1/manual", json={"at": t("16:31"), "channel_id": "MBC"}).json()
    assert m["paused_until"] > t("16:32")
    r = prompt(client, "16:32", resume=True)
    assert r["switch"] is None and r["hold"] == "manual" and r["paused_until"] == m["paused_until"]


# ── 전환 직전 지금 편성으로 다시 봄 (T09·T10·T21) ──


def _saved(db):
    s = next(open_session(db))
    return {x.program_id for x in s.scalars(select(PlanItem).where(PlanItem.senior_id == "s1"))}


def test_cancelled_program_is_not_switched_to(client, db):
    prompt(client, "20:00")  # 하루표 저장
    edit(db, lambda s: s.delete(s.get(Program, LOVE)))
    for at in ("21:29", "21:30"):
        r = prompt(client, at)
        assert r["program_id"] != LOVE
        assert r["switch"] is None or r["switch"]["program_id"] != LOVE


def test_delayed_program_is_not_switched_at_old_time(client, db):
    prompt(client, "20:00")

    def delay(s):
        p = s.get(Program, LOVE)
        p.start, p.end = datetime(2026, 12, 1, 21, 45), datetime(2026, 12, 1, 22, 50)

    edit(db, delay)
    r = prompt(client, "21:29")
    assert r["switch"] is None or r["switch"]["program_id"] != LOVE
    again = prompt(client, "21:30")
    assert again["switch"] is None or again["switch"]["program_id"] != LOVE
    # 남은 구간을 다시 짜서, 저장된 칸에 옛 시각(21:30)의 그 방송이 남아 있지 않음
    s = next(open_session(db))
    rows = list(s.scalars(select(PlanItem).where(PlanItem.senior_id == "s1", PlanItem.program_id == LOVE)))
    assert all(x.start != datetime(2026, 12, 1, 21, 30) for x in rows)


def test_broken_time_slot_is_never_switched_to(client, db):
    prompt(client, "20:00")

    def bad(s):
        x = s.scalars(select(PlanItem).where(PlanItem.senior_id == "s1", PlanItem.program_id == LOVE)).one()
        x.end = x.start  # 끝 ≤ 시작

    edit(db, bad)
    r = prompt(client, "21:30")
    assert r["switch"] is None or r["switch"]["program_id"] != LOVE


def test_end_boundary_is_excluded(client):
    """시작 이상 · 끝 미만: 17:50 에 끝나는 칸은 17:50 에 '지금'이 아님."""
    r = client.get("/api/schedules/s1/now", params={"at": t("17:50")}).json()
    assert r["now"] is None and r["state"] == "nothing_now"
    r = client.get("/api/schedules/s1/now", params={"at": t("17:49:59")}).json()
    assert r["now"]["program_id"] == "KBS1-20261201-1730" and r["state"] == "airing"


def test_time_with_timezone_is_rejected_not_guessed(client):
    r = client.get("/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T21:30:00+09:00"})
    assert r.status_code == 422


# ── 지금 방송 없음 / 편성 정보 없음 (T11) ──


def test_missing_epg_is_not_called_empty(client, db, monkeypatch):
    monkeypatch.setattr(config, "ZONE_DEMO_EXTRAS", False)  # 시연용 방송을 다시 덧붙이지 않게
    day = (datetime(2026, 12, 1), datetime(2026, 12, 2))
    edit(db, lambda s: [s.delete(p) for p in s.scalars(select(Program).where(Program.start.between(*day)))])
    r = client.get("/api/schedules/s1/now", params={"at": t("15:00")}).json()
    assert r["state"] == "info_unavailable"


# ── ZONE: 선택한 ZONE · 전환하려는 방송 · 실제 방송을 따로 (T02·T03·T19) ──


def nav(client, frm, at="15:00", **params):
    r = client.get("/api/schedules/s1/zones/nav", params={"at": t(at), "from": frm, "dir": "next", **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_zone_with_program_now_gives_target_and_actual_separately(client):
    m = nav(client, "cat:memory", current_channel="KBS1")  # → 음악
    assert m["ref"] == "cat:music" and m["state"] == "airing"
    assert m["switch"]["channel_id"] == m["now"]["channel_id"] == "MBC"
    assert m["switch"]["switch_id"].startswith("cat:music|")
    assert m["playing"]["channel_id"] == "KBS1" and m["playing"]["title"] == "다큐 세상"


def test_empty_zone_keeps_channel_and_does_not_rename_it(client):
    m = nav(client, "cat:music", current_channel="KBS1")  # → 스포츠: 15:00 엔 없고 18:00 부터
    assert m["ref"] == "cat:sports" and m["state"] == "nothing_now"
    assert m["now"] is None and m["switch"] is None
    assert m["next"]["start"] == t("18:00")
    assert m["playing"]["channel_id"] == "KBS1"  # 보던 방송은 스포츠 ZONE 방송이 아니라 '틀려 있는 방송'


def test_zone_move_does_not_guess_actual_channel(client):
    assert nav(client, "cat:memory")["playing"] is None


def test_zone_move_to_same_channel_does_not_switch(client):
    m = nav(client, "cat:memory", current_channel="MBC")  # → 음악
    assert m["now"]["channel_id"] == "MBC" and m["switch"] is None


def test_in_zone_only_that_zone_lineup_switches(client):
    """T19: 음악 ZONE 을 보는 중에는 하루표의 21:30 칸이 전환을 내지 않음."""
    r = prompt(client, "21:30", zone="cat:music", current_channel="TVC")
    assert r["zone"] == "cat:music"
    assert r["switch"] is None or r["switch"]["program_id"] != LOVE
    assert prompt(client, "21:30")["switch"]["program_id"] == LOVE  # ZONE 밖(추천)에서는 그대로


def test_zone_lineup_switch_at_its_own_boundary(client):
    r = prompt(client, "16:30", zone="cat:music", current_channel="MBC")  # 음악: 15:00 MBC → 16:30 KBS1
    assert r["kind"] == "slot" and r["switch"]["channel_id"] == "KBS1"
    assert r["switch"]["switch_id"].startswith("cat:music|")


def test_unknown_zone_is_404(client):
    assert (
        client.get(
            "/api/schedules/s1/switch-prompt", params={"at": t("15:00"), "zone": "cat:none"}
        ).status_code
        == 404
    )


# ── 말: 늦게 온 답 버리기 · 답은 기준 방송에 고정 (T16·T17·T22) ──


def say(client, text, at, **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": t(at), **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_request_id_comes_back(client):
    assert say(client, "지금 뭐 해?", "16:40", request_id="q-7")["request_id"] == "q-7"
    assert say(client, "지금 뭐 해?", "16:40")["request_id"] is None


def test_answer_stays_on_the_program_it_was_asked_about(client):
    """T22: 16:30 방송을 보며 연 질문은 17:30 칸으로 넘어간 뒤에 물어도 그 방송에 대한 답."""
    r = say(client, "이거 누가 나와?", "17:35", program_id=SONG, context="ask")
    assert r["answer"]["program_id"] == SONG


def test_voice_switch_to_plan_slot_shares_the_slot_ticket(client):
    r = say(client, "사랑의 계절 틀어 줘", "21:31")
    assert r["switch"]["switch_id"] == LOVE_ID
    result(client, LOVE_ID, "confirmed", "21:31", "KBS2")
    assert prompt(client, "21:32")["switch"] is None  # 같은 칸을 자동 전환이 또 내지 않음
