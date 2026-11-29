"""안내 음성 API (D74): 목소리 목록·선택, 문장 → 음성 파일, 같은 문장 캐시, 동의·계약 없는 목소리 차단.

엔진은 fake (네트워크·모델 없음). 판정은 응답·파일을 직접 본다.
"""

import json
import wave

import pytest
from fastapi.testclient import TestClient

from app.api.schedules import get_session, open_session
from app.engine.tts import FakeEngine, TTSService, TTSSettings, Voice, get_tts, guide_text, normalize
from app.main import app

S = "s1"


@pytest.fixture
def tts(tmp_path):
    vdir = tmp_path / "voices"
    vdir.mkdir()
    (vdir / "me.wav").write_bytes(FakeEngine().synth("녹음", Voice("x", "x"), vdir))
    voices = [
        {"voice_id": "basic", "name": "기본 목소리", "kind": "basic"},
        {
            "voice_id": "me",
            "name": "내 목소리",
            "kind": "own",
            "ref_audio": "me.wav",
            "ref_text": "안녕하세요",
            "consent": True,
        },
        {"voice_id": "me_no_consent", "name": "동의 없음", "kind": "own", "ref_audio": "me.wav"},
        {
            "voice_id": "singer",
            "name": "트로트 가수 한정판",
            "kind": "licensed",
            "limited": True,
            "price_won": 9900,
            "ref_audio": "me.wav",
        },
        {
            "voice_id": "singer_ok",
            "name": "계약 목소리",
            "kind": "licensed",
            "contract_id": "C-1",
            "ref_audio": "me.wav",
        },
    ]
    (vdir / "voices.json").write_text(
        json.dumps({"voices": voices, "default_voice": "basic"}), encoding="utf-8"
    )
    cfg = TTSSettings(engine="fake", voices_dir=str(vdir), cache_dir=str(tmp_path / "cache"))
    return TTSService(cfg)


@pytest.fixture
def client(tmp_path, tts):
    def session_on_tmp_db():
        yield from open_session(tmp_path / "t.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    app.dependency_overrides[get_tts] = lambda: tts
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)
    app.dependency_overrides.pop(get_tts, None)


def test_list_shows_why_unusable(client):
    r = client.get(f"/api/schedules/{S}/voices")
    assert r.status_code == 200
    body = r.json()
    assert body["selected"] == "basic"
    by = {v["voice_id"]: v for v in body["voices"]}
    assert by["me"]["usable"] and by["singer_ok"]["usable"]
    assert not by["me_no_consent"]["usable"] and "동의" in by["me_no_consent"]["why"]
    assert not by["singer"]["usable"] and "계약" in by["singer"]["why"]
    assert by["singer"]["limited"] and by["singer"]["price_won"] == 9900


def test_select_then_tts_uses_selected_voice(client):
    assert client.put(f"/api/schedules/{S}/voice", json={"voice_id": "me"}).json()["selected"] == "me"
    r = client.post(f"/api/schedules/{S}/tts", json={"text": "곧 9번 KBS1 시작해요"})
    assert r.status_code == 200
    body = r.json()
    assert body["voice_id"] == "me" and body["cached"] is False
    wav = client.get(body["audio_url"])
    assert wav.status_code == 200 and wav.headers["content-type"] == "audio/wav"
    assert wav.content[:4] == b"RIFF"
    # 다른 어르신은 기본 목소리 그대로 (사용자마다 따로)
    assert client.get("/api/schedules/s2/voices").json()["selected"] == "basic"


def test_same_sentence_is_cached(client, tts):
    calls = []
    real = tts.engine.synth
    tts.engine.synth = lambda *a: calls.append(1) or real(*a)
    u = f"/api/schedules/{S}/tts"
    a = client.post(u, json={"text": "곧  9번 KBS1 시작해요", "voice_id": "me"}).json()
    b = client.post(u, json={"text": "곧 9번 KBS1 시작해요 ", "voice_id": "me"}).json()
    assert a["audio_url"] == b["audio_url"] and b["cached"] is True and len(calls) == 1
    c = client.post(u, json={"text": "곧 9번 KBS1 시작해요", "voice_id": "basic"}).json()
    assert c["audio_url"] != a["audio_url"]  # 목소리가 다르면 다른 파일


def test_no_consent_or_contract_is_refused(client):
    for vid in ("me_no_consent", "singer"):
        assert client.put(f"/api/schedules/{S}/voice", json={"voice_id": vid}).status_code == 409
        r = client.post(f"/api/schedules/{S}/tts", json={"text": "안녕하세요", "voice_id": vid})
        assert r.status_code == 409
    assert client.put(f"/api/schedules/{S}/voice", json={"voice_id": "singer_ok"}).status_code == 200


def test_bad_inputs(client):
    u = f"/api/schedules/{S}/tts"
    assert client.post(u, json={"text": "   "}).status_code == 422
    assert client.post(u, json={"text": "가" * 201}).status_code == 422
    assert client.post(u, json={"text": "안녕", "voice_id": "nope"}).status_code == 409
    assert client.post("/api/schedules/nobody/tts", json={"text": "안녕"}).status_code == 404
    assert client.get(f"/api/schedules/{S}/tts/..%2F..%2Fvoices.wav").status_code == 404
    assert client.get(f"/api/schedules/{S}/tts/{'0' * 24}.wav").status_code == 404


def test_missing_recording_file(client, tts):
    (tts.voices_dir / "me.wav").unlink()
    r = client.post(f"/api/schedules/{S}/tts", json={"text": "안녕", "voice_id": "me"})
    assert r.status_code == 409 and "녹음" in r.json()["detail"]


def test_real_engine_needs_recording(tmp_path):
    v = Voice("basic", "기본")
    assert v.problem("qwen") is not None and v.problem("fake") is None


def test_helpers():
    assert guide_text(9, "KBS1", "가요무대") == "곧 9번 KBS1 가요무대 시작해요"
    assert normalize(" 곧\n 시작 ") == "곧 시작"


def test_fake_wav_is_valid(tmp_path):
    data = FakeEngine().synth("곧 시작해요", Voice("basic", "기본"), tmp_path)
    p = tmp_path / "a.wav"
    p.write_bytes(data)
    with wave.open(str(p)) as w:
        assert w.getnframes() > 0


def test_say_wav_direct_for_audio_tag(client):
    u = f"/api/schedules/{S}/say.wav"
    r = client.get(u, params={"text": "곧 9번 KBS1 시작해요"})
    assert r.status_code == 200 and r.content[:4] == b"RIFF"
    b = client.post(f"/api/schedules/{S}/tts", json={"text": "곧 9번 KBS1 시작해요"}).json()
    assert b["cached"] is True  # 같은 문장은 GET·POST 가 같은 캐시를 씀
    assert client.get(u, params={"text": "안녕", "voice_id": "singer"}).status_code == 409
