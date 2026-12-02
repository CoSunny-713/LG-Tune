"""목소리로 채널 전환 (D79, 설계/음성_전환_설계.md).

s1 12/1 하루표: 11:00 LG VOD · 11:40 LG채널 · 12:30 TVC(19) fill · 13:00 KBS1(9) fill · 16:30 KBS1 노래교실 pick ·
17:30 KBS1 fill · 20:30 KBS1 드라마 · 21:30 KBS2(7) 드라마 사랑의 계절. 기상 06:00 · 취침 22:00 · 비움 12:00-12:30.
판정은 응답·DB 를 직접 봄 (엔진 함수 재사용 X).
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.engine.voice_parse import parse, parse_answer
from app.main import app
from app.models.db import UserRule, WatchLog

DAY = "2026-12-01"
SONG = "KBS1-20261201-1630"
LOVE = "KBS2-20261201-2130"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "sw.db"


@pytest.fixture
def client(db):
    def s():
        yield from open_session(db)

    app.dependency_overrides[get_session] = s
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def say(client, text, at, **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": f"{DAY}T{at}:00", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def prompt(client, at):
    r = client.get("/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T{at}:00"})
    assert r.status_code == 200, r.text
    return r.json()


def logs(db):
    s = next(open_session(db))
    return [
        (w.series_key, w.feedback) for w in s.scalars(select(WatchLog).where(WatchLog.how_started == "plan"))
    ]


# ── 말 해석 ──


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("가요무대 틀어 줘", "play"),
        ("트로트 틀어 줘", "play"),
        ("다음 거 틀어 줘", "skip_today"),
        ("9번 틀어 줘", "change_channel"),
        ("원래대로 해 줘", "back"),
        ("아까 보던 채널로", "back"),
        ("아침엔 뉴스 보여 줘", "prefer"),
        ("뭐 틀어 줄래?", "question"),
    ],
)
def test_parse_switch_words(text, kind):
    assert parse(text).kind == kind


@pytest.mark.parametrize(
    ("text", "ans"),
    [("응", "yes"), ("그래 틀어 줘", "yes"), ("나중에", "later"), ("안 볼래", "no"), ("싫어", "no"),
     ("이제 안 볼래", None), ("9번 틀어 줘", None), ("몰라", None)],
)  # fmt: skip
def test_parse_answer(text, ans):
    assert parse_answer(text) == ans


# ── 물음 → 대답 ──


def test_power_on_plays_now_slot_without_asking(client):
    r = client.get(
        "/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T16:40:00", "power_on": True}
    ).json()
    assert r["kind"] == "on" and "?" not in r["text"]  # 물어보지 않음 (11/30 기획 최종 방향)
    assert r["switch"]["program_id"] == SONG and r["switch"]["when"].endswith("16:40:00")


def test_power_on_in_gap_tells_next(client):
    r = client.get(
        "/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T15:00:00", "power_on": True}
    ).json()
    assert r["kind"] == "on" and r["switch"] is None and "16:30" in r["text"]


def test_slot_banner_without_question_and_voice_off_by_default(client):
    p = prompt(client, "16:29")
    assert p["kind"] == "slot" and p["program_id"] == SONG and p["show_sec"] == 10 and p["voice"] is False
    assert "싫어" in p["text"] and p["switch"]["when"].endswith("16:30:00")
    assert prompt(client, "16:27")["kind"] == "none"  # 1분 전부터
    v = client.get("/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T16:29:00", "voice": True}).json()
    assert v["voice"] is True


def test_no_prompt_when_same_channel_continues(client):
    say(client, "응", "16:31", answer_to=SONG)
    assert prompt(client, "17:29")["kind"] == "none"  # 17:30 고향 한 바퀴 = 같은 KBS1 이어짐


def test_no_during_banner_cancels_and_is_not_asked_again(client, db):
    assert prompt(client, "21:29")["program_id"] == LOVE
    r = say(client, "싫어", "21:29", answer_to=LOVE)
    assert r["kind"] == "answer" and r["switch"] is None  # 아직 안 바꿨으니 그대로
    assert any(f == "help" for _, f in logs(db))
    assert prompt(client, "21:31")["kind"] == "none"


def test_manual_change_pauses_until_next_slot_and_is_not_learned(client, db):
    prompt(client, "16:00")  # DB 만들기
    before = logs(db)
    r = client.post("/api/schedules/s1/manual", json={"at": f"{DAY}T16:10:00", "channel_number": 11})
    assert r.status_code == 200, r.text
    until = r.json()["paused_until"]
    assert until is not None and until >= f"{DAY}T16:30:00"
    p = prompt(client, "16:29")
    assert p["kind"] == "none" and p["paused_until"] == until  # 끼어들지 않음
    assert logs(db) == before  # 싫어함으로 학습 X (시청 기록·평가 없음)
    on = client.get(
        "/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T16:40:00", "power_on": True}
    ).json()
    assert on["kind"] == "on" and on["switch"]["program_id"] == SONG  # 다시 켜면 편성표대로


def test_voice_channel_change_also_pauses(client):
    r = say(client, "11번 틀어 줘", "16:10")
    assert "이어서" in r["reply"]
    assert prompt(client, "16:29")["kind"] == "none"


def test_later_answer_skips_today(client, db):
    say(client, "응", "16:31", answer_to=SONG)
    r = say(client, "나중에", "21:29", answer_to=LOVE)
    assert r["kind"] == "answer"
    assert LOVE not in [i["program_id"] for i in r["schedule"]["items"]]
    s = next(open_session(db))
    assert s.scalars(select(UserRule).where(UserRule.kind == "skip_today")).first() is not None


def test_no_answer_after_auto_switch_goes_back(client, db):
    r = say(client, "싫어", "16:31", answer_to=SONG)
    assert r["switch"] == {"action": "back", "route": None, "channel_id": None, "channel_number": None,
                           "program_id": None, "title": None, "when": None, "switch_id": None}  # fmt: skip
    assert ("어르신 노래교실", "help") in logs(db) or any(f == "help" for _, f in logs(db))


def test_rule_words_still_rule_in_answer_context(client):
    r = say(client, "이거 이제 안 볼래", "16:31", answer_to=SONG)
    assert r["kind"] == "exclude" and r["needs_confirm"]


# ── 말로 직접 전환 ──


def test_play_by_title_now_switches_and_accepts(client, db):
    r = say(client, "노래교실 틀어 줘", "16:40")
    assert r["kind"] == "play" and r["switch"]["program_id"] == SONG and r["switch"]["channel_number"] == 9
    assert any(f == "none" for _, f in logs(db))
    assert r["steps"] == ["듣기", "이해:규칙", "갈래:전환", "필수규칙:하루표 칸", "실행:play", "답하기"]


def test_play_later_title_tells_time_without_switch_now(client):
    r = say(client, "사랑의 계절 틀어 줘", "16:40")
    assert "21:30" in r["reply"] and r["switch"]["when"].endswith("21:30:00")


def test_play_unknown(client):
    r = say(client, "없는방송이름 틀어 줘", "16:40")
    assert r["switch"] is None and "못 찾았어요" in r["reply"]


def test_next_switches_to_replacement_or_next(client):
    r = say(client, "다음 거 틀어 줘", "16:40")
    assert r["kind"] == "skip_today" and r["switch"] is not None
    assert r["switch"]["program_id"] != SONG


def test_channel_number_switch(client):
    r = say(client, "7번 틀어 줘", "16:40")
    assert r["switch"]["channel_id"] == "KBS2" and r["channel"]["channel_number"] == 7


def test_back(client):
    r = say(client, "원래대로 해 줘", "16:40")
    assert r["kind"] == "back" and r["switch"]["action"] == "back"


# ── 필수 규칙: 직접 말해도 고정 단계 ──


@pytest.mark.parametrize(("at", "why"), [("12:10", "식사"), ("22:30", "주무실")])
def test_guard_asks_once_in_break_and_sleep(client, at, why):
    r = say(client, "9번 틀어 줘", at)
    assert r["needs_confirm"] and why in r["reply"] and r["switch"] is None
    assert any(s.startswith("필수규칙:막힘") for s in r["steps"]) and not any(
        s.startswith("실행") for s in r["steps"]
    )
    r2 = say(client, "9번 틀어 줘", at, confirm=True)
    assert r2["switch"]["channel_number"] == 9 and "필수규칙:확인 후 통과" in r2["steps"]


def test_guard_after_rest_day(client):
    say(client, "오늘은 그만 볼래", "17:00")
    r = say(client, "트로트 틀어 줘", "17:10")
    assert r["needs_confirm"] or r["switch"] is None


def test_low_confidence_gate_before_switch(client):
    r = say(client, "7번 틀어 줘", "16:40", confidence=0.3)
    assert r["needs_confirm"] and r["switch"] is None and "필수규칙:되묻기" in r["steps"]


def test_prompt_never_in_break(client):
    say(client, "응", "11:05", answer_to="lg-history-1")
    for hm in ("12:00", "12:10", "12:20"):
        p = prompt(client, hm)
        assert p["kind"] == "none" or p["switch"]["when"] >= f"{DAY}T12:30:00"


# ── 실행 그래프 (노드·엣지·상태·승인 지점) ──


def test_graph_edges_point_to_real_nodes():
    from app.engine.voice_graph import EDGES, NODES, graph_spec

    assert set(EDGES) == set(NODES)
    spec = graph_spec()
    names = {n["id"] for n in spec["nodes"]}
    assert all(a in names and b in names for a, b, _ in spec["edges"])


def test_answer_path_visits_answer_node(client):
    r = say(client, "응", "16:31", answer_to=SONG)
    assert r["steps"][:4] == ["듣기", "이해:규칙", "대답 확인:대답", "갈래:대답"]


def test_confirm_question_stops_at_approval_node(client):
    r = say(client, "이거 이제 안 볼래", "16:40")
    assert r["steps"][-3:] == ["실행:확인 질문", "승인 대기", "답하기"] and r["needs_confirm"]


class _FakeLLM:
    def __init__(self, raw):
        self.raw, self.calls = raw, 0

    async def reply(self, system, messages):
        self.calls += 1
        return self.raw


def test_llm_only_for_unclear_words_and_cannot_skip_must_rules(db):
    from app.contracts.rest import CommandRequest
    from app.engine.voice_graph import handle

    s = next(open_session(db))
    llm = _FakeLLM('{"kind": "skip_today"}')
    r = handle(s, CommandRequest(senior_id="s1", text="9번 틀어 줘", at=f"{DAY}T16:40:00"), llm)
    assert llm.calls == 0 and "이해:LLM" not in r.steps  # 뻔한 말 = 규칙에서 끝
    r = handle(
        s, CommandRequest(senior_id="s1", text="음 저거 말고 그거", at=f"{DAY}T16:40:00", confidence=0.3), llm
    )
    assert llm.calls == 1 and "이해:LLM" in r.steps
    assert (
        r.kind == "skip_today" and r.needs_confirm and "필수규칙:되묻기" in r.steps
    )  # LLM 결과도 고정 단계 지남


# ── 직접 튼 방송도 시청 기록으로 (머문 시간으로 관심도, D89) ──


def chosen(db):
    s = next(open_session(db))
    return [
        (w.channel_id, f"{w.started_at:%H:%M}", round(w.watched_min), w.feedback, w.end_reason)
        for w in s.scalars(
            select(WatchLog).where(
                WatchLog.how_started == "chosen", WatchLog.started_at >= datetime.fromisoformat(DAY)
            )
        )
    ]


def airing(db, channel, at):
    from app.models.db import Program

    s = next(open_session(db))
    t = datetime.fromisoformat(f"{DAY}T{at}:00")
    return s.scalars(
        select(Program).where(Program.channel_id == channel, Program.start <= t, Program.end > t)
    ).first()


def test_manual_change_is_logged_as_chosen_until_program_end(client, db):
    prompt(client, "16:00")
    before = chosen(db)
    client.post("/api/schedules/s1/manual", json={"at": f"{DAY}T16:10:00", "channel_id": "MBC"})
    p = airing(db, "MBC", "16:10")
    assert p is not None
    new = [x for x in chosen(db) if x not in before]
    left = round((p.end - p.start.replace(hour=16, minute=10)).total_seconds() / 60)
    assert new == [("MBC", "16:10", left, "none", "completed")]  # 평가 없음 = 좋아함·싫어함 아님, 머문 시간만


def test_manual_change_again_cuts_the_first_log(client, db):
    prompt(client, "16:00")
    before = chosen(db)
    client.post("/api/schedules/s1/manual", json={"at": f"{DAY}T16:10:00", "channel_id": "MBC"})
    client.post("/api/schedules/s1/manual", json={"at": f"{DAY}T16:13:00", "channel_id": "SBS"})
    new = [x for x in chosen(db) if x not in before]
    assert ("MBC", "16:10", 3, "none", "channel_change") in new  # 3분 = 5분 미만이라 취향 계산에서 무시됨
    assert [x[0] for x in new] == ["MBC", "SBS"]


def test_same_channel_twice_keeps_one_log(client, db):
    prompt(client, "16:00")
    before = chosen(db)
    for at in ("16:10", "16:12"):
        client.post("/api/schedules/s1/manual", json={"at": f"{DAY}T{at}:00", "channel_id": "MBC"})
    new = [x for x in chosen(db) if x not in before]
    assert len(new) == 1 and new[0][:2] == ("MBC", "16:10") and new[0][4] == "completed"


def test_power_on_cuts_the_log_at_that_time(client, db):
    prompt(client, "16:00")
    before = chosen(db)
    client.post("/api/schedules/s1/manual", json={"at": f"{DAY}T16:10:00", "channel_id": "MBC"})
    full = next(x for x in chosen(db) if x not in before)[2]
    client.get("/api/schedules/s1/switch-prompt", params={"at": f"{DAY}T16:20:00", "power_on": True})
    new = [x for x in chosen(db) if x not in before]
    assert new == [("MBC", "16:10", min(full, 10), "none", "power_off" if full > 10 else "completed")]


def test_voice_channel_change_is_logged_too(client, db):
    prompt(client, "16:00")
    before = chosen(db)
    say(client, "11번 틀어 줘", "16:10")
    new = [x for x in chosen(db) if x not in before]
    assert len(new) == 1 and new[0][1] == "16:10" and new[0][3] == "none"
