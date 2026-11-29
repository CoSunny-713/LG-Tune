"""음성 명령·기억 API (D74, 설계/음성_기억_설계.md 3·4·10절).

판정은 응답·DB 를 직접 비교 (엔진 함수 재사용 X). 샘플 어르신 s1 (기상 06:00, 관심사 트로트·드라마, 고정 비움 12:00-12:30).
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.schedules import get_session, open_session
from app.main import app
from app.models.db import ConversationTurn, Program, Senior, SeniorMemo, UserRule

DAY = "2026-12-01"
SONG = "KBS1-20261201-1630"  # 16:30~17:30 어르신 노래교실 (s1 하루표 pick)


@pytest.fixture
def db(tmp_path):
    return tmp_path / "cmd.db"


@pytest.fixture
def client(db):
    def session_on_tmp_db():
        yield from open_session(db)

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def db_session(db):
    return next(open_session(db))


def say(client, text, at=f"{DAY}T16:40:00", **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": at, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def rules(db, kind):
    s = db_session(db)
    return list(s.scalars(select(UserRule).where(UserRule.senior_id == "s1", UserRule.kind == kind)))


def memos(client):
    return client.get("/api/schedules/s1/memos").json()["memos"]


def ids(resp):
    return [i["program_id"] for i in resp["schedule"]["items"]]


# ── 명령 (하루표 바뀜) ──


def test_prefer_by_voice_changes_schedule_and_remembers(client, db):
    r = say(client, "아침엔 뉴스 보고 싶어", at=f"{DAY}T05:30:00")
    assert r["kind"] == "prefer" and not r["needs_confirm"]
    assert "KBS1-20261201-0600" in ids(r), "06:00 아침 뉴스"
    assert "오전 6시" in r["reply"] and "아침 뉴스" in r["reply"]
    (m,) = [m for m in memos(client) if m["kind"] == "request"]
    assert m["slots"] == {"genre": "뉴스", "from_time": "06:00", "to_time": "09:00"}
    assert m["evidence"][0]["at"] == f"{DAY}T05:30" and m["id"] in r["memo_ids"]


def test_low_confidence_asks_back_and_changes_nothing(client, db):
    r = say(client, "아침엔 뉴스 보고 싶어", at=f"{DAY}T05:30:00", confidence=0.4)
    assert r["needs_confirm"] and "말씀하셨어요?" in r["reply"] and r["schedule"] is None
    assert rules(db, "prefer") == [] and memos(client) == []
    r = say(client, "아침엔 뉴스 보고 싶어", at=f"{DAY}T05:30:00", confidence=0.4, confirm=True)
    assert not r["needs_confirm"] and len(rules(db, "prefer")) == 1


def test_exclude_this_needs_confirm_then_blocks_series(client, db):
    before = len(rules(db, "exclude"))  # 샘플에 이미 1개
    r = say(client, "이거 이제 안 볼래", program_id=SONG)
    assert r["needs_confirm"] and len(rules(db, "exclude")) == before
    r = say(client, "이거 이제 안 볼래", program_id=SONG, confirm=True)
    series = db_session(db).get(Program, SONG).series_key
    assert rules(db, "exclude")[-1].target == series and rules(db, "exclude")[-1].target_type == "series"
    later = [i for i in r["schedule"]["items"] if i["start"] > f"{DAY}T16:40:00"]
    assert all(i["program_id"] != SONG for i in later)


def test_exclude_genre(client, db):
    r = say(client, "트로트 이제 안 볼래", confirm=True)
    assert [(x.target_type, x.target) for x in rules(db, "exclude") if x.active][-1] == ("genre", "트로트")
    assert r["kind"] == "exclude" and "트로트" in r["reply"]


def test_skip_today_uses_current_slot(client, db):
    say(client, "지금 뭐 해?")  # 하루표 저장
    r = say(client, "다른 거 틀어 줘")
    assert r["kind"] == "skip_today" and "노래교실" in r["reply"]
    assert any(x.active and x.date == DAY for x in rules(db, "skip_today"))


def test_rest_day_empties_rest_of_today(client):
    r = say(client, "오늘은 그만 볼래", at=f"{DAY}T15:00:00")
    assert all(i["start"] < f"{DAY}T15:00:00" for i in r["schedule"]["items"])


def test_undo_turns_off_last_rule_and_its_memo(client, db):
    say(client, "아침엔 뉴스 보고 싶어", at=f"{DAY}T05:30:00")
    r = say(client, "방금 거 취소", at=f"{DAY}T05:31:00")
    assert r["kind"] == "undo" and "취소했어요" in r["reply"]
    assert [x.active for x in rules(db, "prefer")] == [False]
    assert "KBS1-20261201-0600" not in ids(r)
    assert [m for m in memos(client) if m["kind"] == "request"] == []
    assert say(client, "방금 거 취소", at=f"{DAY}T05:32:00")["reply"] == "취소할 게 없어요."


def test_change_channel(client):
    r = say(client, "KBS2 틀어 줘")
    assert r["channel"] == {"channel_id": "KBS2", "channel_number": 7} and r["schedule"] is None
    assert say(client, "11번 틀어 줘")["channel"]["channel_id"] == "MBC"
    assert say(client, "99번 틀어 줘")["reply"] == "그 채널은 없어요."


# ── 기억 ──


def test_person_memo_and_answer_with_date(client):
    say(client, "딸 이름은 지은이야", at=f"{DAY}T10:00:00")
    r = say(client, "우리 딸 이름이 뭐였지?", at=f"{DAY}T19:00:00")
    assert r["kind"] == "question" and "지은" in r["reply"] and "12월 1일" in r["reply"]
    assert len(r["memo_ids"]) == 1


def test_no_memory_means_no_guess(client):
    r = say(client, "내가 좋아하는 가수가 누구라고 했지?")
    assert r["reply"].startswith("제가 기억하는 건 없어요") and r["memo_ids"] == []


def test_schedule_question(client):
    r = say(client, "지금 뭐 해?")
    assert "노래교실" in r["reply"] and "다음은" in r["reply"]


def test_repeat_adds_evidence_not_duplicates(client):
    say(client, "나 요리 좋아해", at="2026-11-29T10:00:00")
    say(client, "요리 좋아해", at=f"{DAY}T10:00:00")
    (m,) = [m for m in memos(client) if m["kind"] == "taste"]
    assert [e["at"] for e in m["evidence"]] == ["2026-11-29T10:00", f"{DAY}T10:00"]
    r = say(client, "내가 뭐 좋아한다고 했지?", at=f"{DAY}T11:00:00")
    assert "요리" in r["reply"] and m["id"] in r["memo_ids"]


def test_health_words_are_masked_and_only_time_is_kept(client, db):
    r = say(client, "12시 반에 혈압약 먹어", at=f"{DAY}T09:00:00")
    assert r["kind"] == "memo"
    s = db_session(db)
    texts = [t.text for t in s.scalars(select(ConversationTurn))]
    assert all("혈압" not in t for t in texts)
    (m,) = [m for m in memos(client) if m["kind"] == "routine"]
    assert m["slots"] == {"time": "12:30", "what": "약"} and "혈압" not in m["text"]


def test_chat_is_not_remembered(client):
    r = say(client, "오늘 날씨 좋네")
    assert r["kind"] == "chat" and memos(client) == []


# ── 밤 정리·가족 승인 ──


def test_consolidate_proposes_genre_after_two_mentions_and_approve_updates_seed(client, db):
    say(client, "나 요리 좋아해", at="2026-11-29T10:00:00")
    ms = client.post("/api/schedules/s1/memos/consolidate", params={"date": "2026-11-29"}).json()["memos"]
    assert not [m for m in ms if m["kind"] == "proposal"], "1번은 제안 안 함"
    say(client, "요리 재밌더라", at="2026-11-30T10:00:00")
    ms = client.post("/api/schedules/s1/memos/consolidate", params={"date": "2026-11-30"}).json()["memos"]
    (p,) = [m for m in ms if m["kind"] == "proposal"]
    assert p["status"] == "proposed" and p["slots"] == {"action": "add_genre", "genre": "요리"}
    qa = [m for m in ms if m["kind"] == "qa"]
    assert qa and qa[0]["text"].startswith("Q: 어떤 걸 좋아하셔? A: 요리")
    r = client.post(f"/api/schedules/s1/memos/{p['id']}/approve", params={"date": "2026-11-30"})
    assert r.status_code == 200
    seed = db_session(db).get(Senior, "s1").seed_prefs
    assert "요리" in seed["genres"] and seed["set_on"] == "2026-11-30", "관심사를 바꾼 것과 같음 → 맛보기"
    again = client.post("/api/schedules/s1/memos/consolidate", params={"date": "2026-11-30"}).json()["memos"]
    assert len([m for m in again if m["kind"] == "proposal"]) == 1, "같은 제안 다시 안 냄"


def test_routine_proposes_fixed_break_and_reject(client, db):
    say(client, "저녁 6시에 밥 먹어", at=f"{DAY}T09:00:00")
    ms = client.post("/api/schedules/s1/memos/consolidate", params={"date": DAY}).json()["memos"]
    (p,) = [m for m in ms if m["kind"] == "proposal"]
    assert p["slots"] == {"action": "add_break", "range": "18:00-18:30"}
    client.post(f"/api/schedules/s1/memos/{p['id']}/approve")
    assert "18:00-18:30" in db_session(db).get(Senior, "s1").fixed_breaks
    items = client.get("/api/schedules/s1", params={"date": "2026-12-02"}).json()["items"]
    assert all(not ("T18:00" <= i["start"][10:16] < "T18:30") for i in items), "승인 뒤 하루표에 반영"


def test_existing_break_is_not_proposed_again(client):
    say(client, "12시에 점심 먹어", at=f"{DAY}T09:00:00")  # s1 고정 비움 12:00-12:30 과 겹침
    ms = client.post("/api/schedules/s1/memos/consolidate", params={"date": DAY}).json()["memos"]
    assert not [m for m in ms if m["kind"] == "proposal"]


def test_conflict_is_flagged_and_cannot_be_approved(client):
    say(client, "나 뉴스 좋아해", at=f"{DAY}T09:00:00")
    say(client, "뉴스는 싫어", at=f"{DAY}T10:00:00")
    ms = client.post("/api/schedules/s1/memos/consolidate", params={"date": DAY}).json()["memos"]
    (p,) = [m for m in ms if m["kind"] == "proposal" and m["slots"]["action"] == "conflict"]
    assert client.post(f"/api/schedules/s1/memos/{p['id']}/approve").status_code == 422
    assert client.post(f"/api/schedules/s1/memos/{p['id']}/reject").status_code == 200


def test_expiry_after_90_days_and_turns_after_30(client, db):
    say(client, "나 요리 좋아해", at="2026-09-01T10:00:00")
    client.post("/api/schedules/s1/memos/consolidate", params={"date": DAY})
    assert [m for m in memos(client) if m["kind"] == "taste"] == []
    assert list(db_session(db).scalars(select(ConversationTurn))) == []


def test_family_delete_and_clear(client, db):
    say(client, "딸 이름은 지은이야", at=f"{DAY}T10:00:00")
    (m,) = memos(client)
    assert client.delete(f"/api/schedules/s1/memos/{m['id']}").status_code == 204
    assert memos(client) == []
    r = say(client, "우리 딸 이름이 뭐였지?", at=f"{DAY}T11:00:00")
    assert "지은" not in r["reply"], "지운 기억은 안 씀"
    say(client, "나 요리 좋아해", at=f"{DAY}T12:00:00")
    assert client.delete("/api/schedules/s1/memos").status_code == 204
    assert memos(client) == [] and list(db_session(db).scalars(select(SeniorMemo))) == []
    assert client.delete("/api/schedules/s1/memos/9999").status_code == 404


# ── 입력 검사 ──


def test_bad_inputs(client):
    base = {"senior_id": "s1", "text": "지금 뭐 해", "at": f"{DAY}T10:00:00"}
    assert client.post("/api/commands", json={**base, "senior_id": "nobody"}).status_code == 404
    assert client.post("/api/commands", json={**base, "text": ""}).status_code == 422
    assert client.post("/api/commands", json={**base, "text": "   "}).status_code == 422
    assert client.post("/api/commands", json={**base, "at": f"{DAY}T10:00:00+09:00"}).status_code == 422
    assert client.post("/api/commands", json={**base, "confidence": 2}).status_code == 422
    assert client.get("/api/schedules/nobody/memos").status_code == 404


def test_turn_ids_and_assistant_reply_saved(client, db):
    r = say(client, "지금 뭐 해?")
    s = db_session(db)
    turns = list(s.scalars(select(ConversationTurn).order_by(ConversationTurn.id)))
    assert [t.role for t in turns] == ["user", "assistant"] and turns[0].id == r["turn_id"]
    assert turns[1].text == r["reply"] and isinstance(turns[0].at, datetime)


def test_routine_answer_for_sleep_time(client):
    say(client, "10시에 자", at=f"{DAY}T09:00:00")
    r = say(client, "몇 시에 잔다고 했지?", at=f"{DAY}T10:00:00")
    assert "22:00" in r["reply"] and len(r["memo_ids"]) == 1
