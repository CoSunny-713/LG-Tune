"""AI 시청 도우미 · 소리 설정 · 편성 변경 음성 (D81, 피그마 16·17·18·21).

s1 12/1 하루표: 16:30~17:30 KBS1(9) 어르신 노래교실(트로트, 송미란) · 21:30 KBS2(7) 드라마 사랑의 계절.
판정은 응답만 봄 (엔진 함수 재사용 X). 테스트 프로필이라 LLM 은 가짜만 (네트워크 없음).
"""

import pytest
from fastapi.testclient import TestClient

import app.api.commands as commands_api
from app.api.schedules import get_session, open_session
from app.engine.voice_parse import parse
from app.main import app

DAY = "2026-12-01"
SONG = "KBS1-20261201-1630"
BASE = "/api/schedules/s1"


@pytest.fixture
def client(tmp_path):
    def s():
        yield from open_session(tmp_path / "as.db")

    app.dependency_overrides[get_session] = s
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def say(client, text, at="16:40", **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": f"{DAY}T{at}:00", **kw})
    assert r.status_code == 200, r.text
    return r.json()


class StubLLM:
    def __init__(self, raw):
        self.raw, self.calls, self.system = raw, 0, ""

    async def reply(self, system, messages):
        self.calls += 1
        self.system = system
        return self.raw


@pytest.fixture
def llm(monkeypatch):
    def use(raw):
        stub = StubLLM(raw)
        monkeypatch.setattr(commands_api, "_llm", lambda: stub)
        return stub

    return use


# ── 말 해석 ──


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("대사가 잘 안 들려", "sound"),
        ("말소리가 잘 안 들려", "sound"),
        ("소리 좀 키워 줘", "sound"),
        ("시끄러워", "sound"),
        ("이전 설정으로 되돌려 줘", "sound"),
        ("소리 원래대로", "sound"),
        ("이거 몇 분 남았어", "question"),
        ("끝나려면 멀었나", "question"),
        ("몇 번이야", "question"),
        ("이거 말고", "skip_today"),
        ("넘겨 줘", "skip_today"),
        ("원래대로", "back"),  # 채널 되돌리기는 그대로
        ("방금 거 취소", "undo"),
    ],
)
def test_parse(text, kind):
    assert parse(text).kind == kind


# ── 도우미 설정 (피그마 16) ──


def test_settings_default_and_save(client):
    r = client.get(f"{BASE}/assistant").json()
    assert (r["enabled"], r["level"], r["announce_next"], r["suggest"]) == (True, "low", False, False)
    r = client.put(f"{BASE}/assistant", json={"level": "mid"}).json()
    assert (r["enabled"], r["level"], r["announce_next"], r["suggest"]) == (True, "mid", True, False)
    r = client.put(f"{BASE}/assistant", json={"level": "high"}).json()
    assert (r["announce_next"], r["suggest"]) == (True, True)
    r = client.put(f"{BASE}/assistant", json={"enabled": False}).json()
    assert (r["enabled"], r["level"], r["announce_next"], r["suggest"]) == (False, "high", False, False)
    assert client.get(f"{BASE}/assistant").json() == r


def test_settings_errors(client):
    assert client.get("/api/schedules/nobody/assistant").status_code == 404
    assert client.put(f"{BASE}/assistant", json={"level": "max"}).status_code == 422


def test_level_mid_reads_switch_banner(client):
    """보통 이상이면 전환 안내를 소리로도 (TV 가 voice 를 안 보내도)."""
    at = {"at": f"{DAY}T16:29:30"}
    assert client.get(f"{BASE}/switch-prompt", params=at).json()["voice"] is False
    client.put(f"{BASE}/assistant", json={"level": "mid"})
    assert client.get(f"{BASE}/switch-prompt", params=at).json()["voice"] is True
    client.put(f"{BASE}/assistant", json={"enabled": False})
    assert client.get(f"{BASE}/switch-prompt", params=at).json()["voice"] is False


# ── 추천 질문 (피그마 17) ──


def test_questions_for_current_program(client):
    r = client.get(f"{BASE}/assistant/questions", params={"at": f"{DAY}T16:40:00"}).json()
    assert r["program_id"] == SONG and "노래교실" in r["title"]
    assert 1 <= len(r["questions"]) <= 3 and r["proactive"] is False
    for q in r["questions"]:  # 추천 질문은 전부 데이터로 답이 나와야 함 (막다른 질문 금지)
        a = say(client, q, context="ask")
        assert a["kind"] == "question" and a["answer"]["known"] is True, q
        assert a["answer"]["via"] == "data"


def test_questions_proactive_only_high_and_off(client):
    at = {"at": f"{DAY}T16:40:00"}
    client.put(f"{BASE}/assistant", json={"level": "high"})
    assert client.get(f"{BASE}/assistant/questions", params=at).json()["proactive"] is True
    client.put(f"{BASE}/assistant", json={"enabled": False})
    r = client.get(f"{BASE}/assistant/questions", params=at).json()
    assert r["questions"] == [] and r["proactive"] is False


# ── 데이터로 답하기 (피그마 18) — LLM 없이 ──


def test_answer_end_time(client):
    r = say(client, "이거 언제 끝나?")
    assert r["kind"] == "question" and "5시 반" in r["reply"] and "50분" in r["reply"]
    a = r["answer"]
    assert (a["known"], a["via"]) == (True, "data") and a["sources"] == ["편성표"]
    assert "갈래:질문" in r["steps"] and "실행:question(데이터)" in r["steps"]
    assert "답:LLM" not in r["steps"]


def test_answer_remaining(client):
    assert "50분" in say(client, "이거 몇 분 남았어")["reply"]


def test_answer_cast_and_title_and_channel(client):
    r = say(client, "누가 나와?")
    assert "송미란" in r["reply"] and r["answer"]["sources"] == ["편성표 출연자 정보"]
    assert "어르신 노래교실" in say(client, "이거 뭐야?")["reply"]
    assert "9번" in say(client, "몇 번이야")["reply"]


def test_answer_cast_unknown_when_no_data(client):
    """출연자 정보가 없는 방송: 지어내지 않고 모른다고."""
    r = say(client, "누가 나와?", at="11:10")  # 11:00 LG VOD 칸
    a = r["answer"]
    if a["known"]:  # 그 칸에 출연자 정보가 있으면 그 이름만
        assert a["via"] == "data"
    else:
        assert "확인할 수 없" in r["reply"] and a["via"] == "none"


def test_answer_program_id_wins(client):
    """화면이 보는 방송을 알려 주면 그 방송 기준."""
    r = say(client, "누가 나와?", at="10:00", program_id="KBS2-20261201-2130")
    assert "오민재" in r["reply"]


def test_answer_no_program(client):
    r = say(client, "이거 언제 끝나?", at="05:00")
    assert r["answer"]["known"] is False and "지금" in r["reply"]


def test_old_questions_still_work(client):
    r = say(client, "지금 뭐 해?")
    assert "노래교실" in r["reply"] and r["answer"]["via"] == "data"
    say(client, "딸 이름은 지은이야")
    r = say(client, "우리 딸 이름이 뭐였지?", at="19:00")
    assert "지은" in r["reply"] and r["answer"]["via"] == "memory" and r["memo_ids"]


def test_related_in_answer(client):
    r = say(client, "누가 나와?")
    for x in r["answer"]["related"]:
        assert x["title"] and x["say"].endswith("틀어 줘") and x["start"] > f"{DAY}T16:40:00"
        assert "노래교실" not in x["title"]


# ── 데이터로 안 되는 질문 → LLM (있을 때만), 모르면 모른다고 ──


def test_unknown_without_llm(client):
    r = say(client, "이 요리 레시피 알려줘")
    assert r["kind"] == "question" and "확인할 수 없" in r["reply"]
    assert (r["answer"]["known"], r["answer"]["via"]) == (False, "none")
    assert "답:LLM" not in r["steps"]


def test_llm_answers_from_given_info(client, llm):
    stub = llm('{"known": true, "answer": "지금 방송은 트로트 노래교실이에요."}')
    r = say(client, "이거 어떤 종류 방송인지 알려줘")
    assert stub.calls == 1 and "어르신 노래교실" in stub.system and "송미란" in stub.system
    assert r["reply"] == "지금 방송은 트로트 노래교실이에요."
    assert (r["answer"]["known"], r["answer"]["via"]) == (True, "llm")
    assert r["answer"]["sources"] == ["편성표", "AI 정리"] and "답:LLM(답함)" in r["steps"]


@pytest.mark.parametrize("raw", ['{"known": false, "answer": ""}', "모르겠는데요", '{"known": true}', ""])
def test_llm_unknown_or_broken(client, llm, raw):
    llm(raw)
    r = say(client, "이 요리 레시피 알려줘")
    assert "확인할 수 없" in r["reply"] and r["answer"]["known"] is False


def test_llm_not_called_for_data_questions(client, llm):
    stub = llm('{"known": true, "answer": "x"}')
    say(client, "이거 언제 끝나?")
    say(client, "가요무대 틀어 줘")
    assert stub.calls == 0


def test_llm_not_called_when_assistant_off(client, llm):
    stub = llm('{"known": true, "answer": "x"}')
    client.put(f"{BASE}/assistant", json={"enabled": False})
    r = say(client, "이 요리 레시피 알려줘")
    assert stub.calls == 0 and r["answer"]["known"] is False
    assert "50분" in say(client, "이거 몇 분 남았어")["reply"]  # 데이터 답은 꺼도 됨


def test_memory_question_never_goes_to_llm(client, llm):
    stub = llm('{"known": true, "answer": "나훈아 님이요."}')
    r = say(client, "내가 좋아하는 가수가 누구라고 했지?")
    assert stub.calls == 0 and r["reply"].startswith("제가 기억하는 건 없어요")
    assert r["answer"]["known"] is False


def test_ask_context_treats_plain_words_as_question(client, llm):
    stub = llm('{"known": false, "answer": ""}')
    r = say(client, "저 노래 제목", context="ask")
    assert r["kind"] == "question" and stub.calls == 1


# ── 소리 설정 (피그마 21) ──


def test_sound_clarity_and_undo(client):
    r = say(client, "대사가 잘 안 들려")
    assert r["kind"] == "sound" and "갈래:소리" in r["steps"]
    assert r["sound"] == {
        "action": "set",
        "setting": "dialogue_clarity",
        "value": 1,
        "previous": 0,
        "delta": 0,
    }
    assert "또렷" in r["reply"]
    assert client.get(f"{BASE}/sound").json() == {"senior_id": "s1", "dialogue_clarity": 1, "can_undo": True}
    r = say(client, "이전 설정으로 되돌려 줘")
    assert r["sound"]["action"] == "restore" and r["sound"]["value"] == 0 and r["sound"]["previous"] == 1
    assert client.get(f"{BASE}/sound").json()["can_undo"] is False
    assert say(client, "이전 설정으로 되돌려 줘")["sound"] is None  # 되돌릴 게 없음


def test_sound_clarity_max_then_volume(client):
    assert say(client, "대사가 잘 안 들려")["sound"]["value"] == 1
    assert say(client, "아직도 잘 안 들려")["sound"]["value"] == 2
    r = say(client, "그래도 안 들려")
    assert r["sound"]["setting"] == "volume" and r["sound"]["delta"] > 0


def test_sound_volume_and_button_undo(client):
    r = say(client, "소리 좀 키워 줘")
    assert r["sound"]["setting"] == "volume" and r["sound"]["delta"] == 2
    assert say(client, "시끄러워")["sound"]["delta"] == -2
    r = client.post(f"{BASE}/sound/undo").json()  # 화면의 '이전 설정으로 되돌리기' 버튼
    assert r["sound"]["action"] == "restore" and r["sound"]["delta"] == 2
    assert client.post(f"{BASE}/sound/undo").json()["sound"] is None


def test_sound_undo_by_cancel_word(client):
    say(client, "대사가 잘 안 들려")
    r = say(client, "방금 거 취소")
    assert r["kind"] == "undo" and r["sound"]["action"] == "restore"
    assert client.get(f"{BASE}/sound").json()["dialogue_clarity"] == 0


def test_sound_low_confidence_asks_first(client):
    r = say(client, "대사가 잘 안 들려", confidence=0.3)
    assert r["needs_confirm"] is True and r["sound"] is None
    assert client.get(f"{BASE}/sound").json()["dialogue_clarity"] == 0


# ── '편성 변경' 버튼 → 음성 ──


def test_change_prompt(client):
    r = client.get(f"{BASE}/change-prompt", params={"at": f"{DAY}T16:40:00"}).json()
    assert r["context"] == "schedule_change" and r["prompt"]
    assert len(r["examples"]) >= 3
    for ex in r["examples"]:  # 보기로 내준 말은 전부 실제로 되는 말이어야 함
        a = say(client, ex["say"], context="schedule_change", confidence=1.0)
        assert a["kind"] == ex["kind"], ex


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("아침에 뉴스", "prefer"),
        ("저녁 드라마", "prefer"),
        ("이거 말고", "skip_today"),
        ("사랑의 계절 넣어 줘", "play"),
    ],
)
def test_change_context_fills_gaps(client, text, kind):
    assert say(client, text, context="schedule_change")["kind"] == kind


def test_change_context_genre_without_time_asks_when(client):
    """언제인지 없이 '드라마 넣어 줘' → 지금 채널을 돌리지 않고 되물음."""
    r = say(client, "드라마 넣어 줘", context="schedule_change")
    assert r["kind"] == "chat" and r["switch"] is None and r["schedule"] is None
    assert "언제" in r["reply"] and "저녁엔 드라마" in r["reply"]
    assert say(client, "저녁엔 드라마", context="schedule_change")["kind"] == "prefer"


def test_change_context_unknown_gives_help(client):
    r = say(client, "순서 바꿔 줘", context="schedule_change")
    assert r["kind"] == "chat" and r["schedule"] is None and r["switch"] is None
    assert "다른 거" in r["reply"]


def test_change_context_does_not_change_normal_parse(client):
    assert say(client, "아침에 뉴스")["kind"] == "chat"
