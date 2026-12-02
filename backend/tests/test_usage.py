"""AI 호출 기록(usage_log)과 비용 계산 (D81).

- 한 줄 기록: STT(오디오 초)·LLM(입출력 토큰)·TTS(글자 수)
- 기록이 실패해도 원래 호출은 그대로 끝난다
- LLM 감싸기: 답은 그대로, 토큰은 SDK 응답에서, 시간 초과·오류도 한 줄 남김, 사용자 말 원문은 저장 안 함
- 비용: 종류·모델별 합계 × 단가표. 단가표에 없으면 '단가 없음' (0원으로 치지 않음)
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.engine import usage, usage_cost
from app.engine.tts import TTSService, TTSSettings
from app.engine.voice_parse import llm_classify
from app.llm.base import Message
from app.llm.fake import FakeLLM
from app.models.db import close_engine, make_engine


@pytest.fixture
def db(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "usage.db"
    monkeypatch.setattr(usage.cfg, "enabled", True)
    monkeypatch.setattr(usage.cfg, "db_path", str(path))
    return path


def rows(path: Path) -> list[dict]:
    engine = make_engine(path)
    try:
        with engine.connect() as con:
            return [dict(r) for r in con.execute(text("select * from usage_log order by id")).mappings()]
    finally:
        close_engine(engine)


# ── 한 줄 기록 ──


def test_record_three_kinds(db):
    assert usage.record_stt("whisper-x", 3.2, provider="whisper")
    assert usage.record_llm("claude-haiku-5-5", 120, 15, provider="claude", purpose="voice.understand_llm")
    assert usage.record_tts("some-tts", 18, provider="p", audio_seconds=1.5)
    r = rows(db)
    assert [x["kind"] for x in r] == ["stt", "llm", "tts"]
    assert r[0]["audio_seconds"] == 3.2 and r[0]["model"] == "whisper-x"
    assert (r[1]["input_tokens"], r[1]["output_tokens"]) == (120, 15)
    assert r[2]["chars"] == 18
    assert all(x["at"] and x["status"] == "ok" for x in r)


def test_record_failure_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(usage.cfg, "enabled", True)
    monkeypatch.setattr(usage.cfg, "db_path", str(tmp_path))  # 폴더라서 DB 를 못 엶
    assert usage.record_tts("m", 5) is False
    assert usage.record("이상한 종류", "m") is False


def test_disabled_writes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "off.db"
    monkeypatch.setattr(usage.cfg, "db_path", str(path))  # enabled 는 conftest 가 꺼 둠
    assert usage.record_tts("m", 5) is False
    assert not path.exists()


# ── LLM 감싸기 ──


class _SdkLLM:
    """app/llm 의 Claude·OpenAI 어댑터와 같은 모양 (_client 로 SDK 를 부르고 글자만 돌려줌)."""

    def __init__(self, shape: str, fail: bool = False):
        self.model = "claude-haiku-5-5" if shape == "claude" else "some-openai-model"

        async def create(**_):
            if fail:
                raise RuntimeError("sk-비밀키가 섞인 오류")
            if shape == "claude":
                return SimpleNamespace(usage=SimpleNamespace(input_tokens=210, output_tokens=12))
            return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=90, completion_tokens=7))

        res = SimpleNamespace(create=create)
        self._client = (
            SimpleNamespace(messages=res)
            if shape == "claude"
            else SimpleNamespace(chat=SimpleNamespace(completions=res))
        )
        self._res = res

    async def reply(self, system, messages):
        await self._res.create(model=self.model)
        return '{"kind": "question"}'


@pytest.mark.parametrize(("shape", "tokens"), [("claude", (210, 12)), ("openai", (90, 7))])
def test_metered_reads_tokens_from_sdk(db, shape, tokens):
    llm = usage.metered(_SdkLLM(shape), "voice.understand_llm", provider=shape)
    out = asyncio.run(llm.reply("시스템", [Message("user", "오늘 뭐 해")]))
    assert out == '{"kind": "question"}'
    (r,) = rows(db)
    assert (r["kind"], r["provider"], r["purpose"]) == ("llm", shape, "voice.understand_llm")
    assert (r["input_tokens"], r["output_tokens"]) == tokens
    assert r["model"] == llm.model


def test_metered_keeps_answer_when_record_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(usage.cfg, "enabled", True)
    monkeypatch.setattr(usage.cfg, "db_path", str(tmp_path))  # 기록 실패
    llm = usage.metered(_SdkLLM("claude"), "x")
    assert asyncio.run(llm.reply("s", [Message("user", "말")])) == '{"kind": "question"}'


def test_metered_logs_error_and_timeout_without_tokens(db):
    bad = usage.metered(_SdkLLM("claude", fail=True), "x", provider="claude")
    with pytest.raises(RuntimeError):
        asyncio.run(bad.reply("s", [Message("user", "말")]))

    slow = usage.metered(FakeLLM(delay_s=1.0), "x", provider="fake")

    async def ask():
        return await asyncio.wait_for(slow.reply("s", [Message("user", "말")]), 0.05)

    with pytest.raises(TimeoutError):
        asyncio.run(ask())
    r = rows(db)
    assert [x["status"] for x in r] == ["error", "timeout"]
    assert all(x["input_tokens"] is None for x in r)
    assert "sk-" not in str(r)  # 오류 글(키가 섞일 수 있음)은 저장 안 함


def test_metered_never_stores_user_text(db):
    llm = usage.metered(FakeLLM(), "voice.understand_llm", provider="fake")
    assert llm_classify("혈압약 먹었는지 모르겠네", llm, 1.0) is None  # 가짜 답은 JSON 이 아님 → 규칙 결과로
    (r,) = rows(db)
    assert r["model"] == "fake" and r["chars"] > 0
    assert "혈압약" not in str(r)


def test_real_sdk_clients_can_be_metered(db):
    """진짜 SDK 객체에도 끼울 수 있는지 (네트워크 호출 없음 — 객체만 만든다)."""
    pytest.importorskip("anthropic")
    from app.llm.claude import ClaudeLLM

    llm = usage.metered(ClaudeLLM(api_key="x", model="claude-haiku-5-5"), "x")
    assert getattr(llm.inner._client.messages.create, "_tune_metered", False)


# ── TTS (B 의 안내 음성) ──


def test_tts_speak_is_logged_and_cache_hit_marked(db, tmp_path):
    cfg = TTSSettings(voices_dir=str(tmp_path / "v"), cache_dir=str(tmp_path / "c"))
    tts = TTSService(cfg)
    text = "곧 9번 KBS1 가요무대 시작해요"
    tts.speak(text, "basic")
    tts.speak(text, "basic")
    a, b = rows(db)
    assert (a["kind"], a["model"], a["chars"], a["cached"]) == ("tts", "fake-beep", len(text), 0)
    assert a["audio_seconds"] > 0
    assert b["cached"] == 1
    assert "가요무대" not in str([a, b])


def test_tts_still_speaks_when_record_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(usage.cfg, "enabled", True)
    monkeypatch.setattr(usage.cfg, "db_path", str(tmp_path))
    tts = TTSService(TTSSettings(voices_dir=str(tmp_path / "v"), cache_dir=str(tmp_path / "c")))
    assert tts.speak("안녕하세요", "basic").path.exists()


# ── 비용 ──

PRICES = """
krw_per_usd = 1400

[[price]]
kind = "llm"
model = "m-llm"
currency = "USD"
input_per_mtok = 1.0
output_per_mtok = 5.0
long_over_tokens = 1000
long_input_per_mtok = 2.0
long_output_per_mtok = 10.0

[[price]]
kind = "stt"
model = "m-stt"
currency = "USD"
per_minute = 0.6

[[price]]
kind = "tts"
model = "m-tts"
currency = "USD"
per_mchars = 10.0

[[price]]
kind = "tts"
model = "m-todo"
note = "확인 필요"
"""


def test_cost_by_kind_and_model(db, tmp_path):
    usage.record_llm("m-llm", 1000, 100)  # 1000×1 + 100×5 = 1500 / 1e6
    usage.record_llm("m-llm", 2000, 100)  # 긴 입력: 2000×2 + 100×10 = 5000 / 1e6
    usage.record_llm("m-llm", None, None, status="timeout")  # 토큰 모름 → 비용에 못 넣음
    usage.record_stt("m-stt", 90)  # 1.5분 × 0.6 = 0.9
    usage.record_tts("m-tts", 200_000)  # 0.2 × 10 = 2.0
    usage.record_tts("m-tts", 500_000, cached=True)  # 캐시 → 0, 아낀 글자로만 셈
    usage.record_tts("m-todo", 100)  # 단가 비어 있음
    usage.record_tts("m-unknown", 100)  # 단가표에 없음
    prices = tmp_path / "p.toml"
    prices.write_text(PRICES, encoding="utf-8")

    rep = usage_cost.report(db, prices)
    by = {(g.kind, g.model): g for g in rep.groups}
    llm = by["llm", "m-llm"]
    assert (llm.calls, llm.input_tokens, llm.output_tokens, llm.unknown_calls) == (3, 3000, 200, 1)
    assert llm.cost == pytest.approx(0.0065)
    assert by["stt", "m-stt"].cost == pytest.approx(0.9)
    tts = by["tts", "m-tts"]
    assert (tts.calls, tts.cached_calls, tts.chars, tts.cached_chars) == (2, 1, 200_000, 500_000)
    assert tts.cost == pytest.approx(2.0)
    assert by["tts", "m-todo"].cost is None and by["tts", "m-unknown"].cost is None
    assert rep.totals == {"USD": pytest.approx(2.9065)}

    text = usage_cost.render(rep)
    assert text.count("단가 없음") == 2
    assert "USD" in text and "원" in text  # 통화 단위 + 환율을 넣었을 때만 원화
    assert "토큰을 못 받은 호출 1건" in text


def test_cost_cli_runs_on_empty_db(tmp_path, capsys):
    assert usage_cost.main(["--db", str(tmp_path / "none.db")]) == 0
    assert "기록이 없어요" in capsys.readouterr().out


def test_shipped_price_table_is_valid_and_sourced():
    table = usage_cost.load_prices(usage_cost.DEFAULT_PRICES)
    haiku = table.find("llm", "claude-haiku-5-5")
    assert haiku and haiku["currency"] == "USD"
    for p in table.prices:  # 숫자 단가가 있는 줄은 출처·확인 날짜가 꼭 있음
        if usage_cost.has_price(p):
            assert p.get("source") and p.get("checked"), p
