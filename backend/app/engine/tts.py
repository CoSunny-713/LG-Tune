"""안내 음성(TTS) — 목소리 목록·선택·문장→음성 파일 + 같은 문장 캐시 (D75, 설계/TTS_목소리_설계.md).

엔진(어댑터)
- fake : 네트워크·모델 없이 짧은 신호음 WAV 를 만든다 (test 프로필 기본, CI 용)
- qwen : Qwen3-TTS Base (Apache-2.0, 한국어 지원, 짧은 녹음으로 목소리 복제). GPU 권장.
         설치는 사용자 PC 에서만: `uv pip install qwen-tts soundfile` (torch 는 CUDA 버전에 맞게)

설정은 backend/.env 의 TUNE_TTS_* (공용 settings.py 를 안 고치려고 따로 읽음, 🔶 팀 반영 때 합치기)
  TUNE_TTS_ENGINE=fake|qwen
  TUNE_TTS_MODEL=Qwen/Qwen3-TTS-12Hz-1.7B-Base   (내려받은 폴더 경로도 됨)
  TUNE_TTS_DEVICE=cuda:0                            (GPU 없으면 cpu, 매우 느림)
  TUNE_TTS_VOICES_DIR=data/voices                   (voices.json + 녹음 파일)
  TUNE_TTS_CACHE_DIR=data/tts_cache                 (만든 음성 파일)

목소리 종류(kind)
- basic    : 기본 목소리 (무료)
- own      : 본인 녹음 (본인 동의 = consent true 필수)
- licensed : 계약한 목소리(예: 가수 한정판). contract_id 없으면 절대 만들지 않음 — 음성권·퍼블리시티권
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import struct
import threading
import unicodedata
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from pydantic_settings import BaseSettings, SettingsConfigDict

from . import usage

MAX_TEXT = 200  # 안내 문장 글자 상한 (긴 글은 안내가 아님)
KINDS = ("basic", "own", "licensed")


class TTSSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="TUNE_TTS_", extra="ignore")

    engine: Literal["fake", "qwen"] = "fake"
    model: str = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
    device: str = "cuda:0"
    voices_dir: str = "data/voices"
    cache_dir: str = "data/tts_cache"


class VoiceError(Exception):
    """목소리를 쓸 수 없음 (없음·동의 없음·계약 없음·녹음 없음). 메시지는 사람에게 그대로 보여 줌."""


@dataclass
class Voice:
    voice_id: str
    name: str
    kind: str = "basic"
    ref_audio: str = ""  # voices_dir 기준 상대 경로 (WAV)
    ref_text: str = ""  # 녹음에서 읽은 문장 그대로 (복제 품질에 중요)
    consent: bool = False  # own: 본인 동의
    contract_id: str = ""  # licensed: 계약 번호. 비면 사용 불가
    price_won: int = 0  # 판매가 (0 = 무료). 결제는 아직 없음 — 목록 표시용
    limited: bool = False  # 한정판 표시
    note: str = ""

    def problem(self, engine: str) -> str | None:
        """이 목소리로 지금 만들 수 없는 이유. 없으면 None."""
        if self.kind not in KINDS:
            return f"알 수 없는 목소리 종류예요: {self.kind}"
        if self.kind == "own" and not self.consent:
            return "본인 동의가 없는 녹음 목소리는 쓸 수 없어요"
        if self.kind == "licensed" and not self.contract_id.strip():
            return "계약이 없는 목소리는 쓸 수 없어요 (음성권·퍼블리시티권)"
        if engine != "fake" and not self.ref_audio:
            return "이 목소리는 녹음 파일이 아직 없어요"
        return None


DEFAULT_VOICES = [
    Voice("basic", "기본 목소리", "basic", note="녹음 파일을 넣기 전엔 fake 엔진에서만 소리가 나요"),
]


@dataclass
class Catalog:
    voices: list[Voice] = field(default_factory=lambda: list(DEFAULT_VOICES))
    default_voice: str = "basic"
    selected: dict[str, str] = field(default_factory=dict)  # senior_id → voice_id


class Engine(Protocol):
    name: str
    model: str

    def synth(self, text: str, voice: Voice, voices_dir: Path) -> bytes: ...


class FakeEngine:
    """글자 수에 비례한 길이의 신호음 WAV. 같은 입력 → 같은 바이트 (캐시·테스트용)."""

    name, model = "fake", "fake-beep"

    def synth(self, text: str, voice: Voice, voices_dir: Path) -> bytes:
        rate = 16000
        secs = min(0.3 + 0.06 * len(text), 6.0)
        hz = 440 + (int(hashlib.sha256(voice.voice_id.encode()).hexdigest(), 16) % 200)
        frames = b"".join(
            struct.pack("<h", int(6000 * math.sin(2 * math.pi * hz * i / rate)))
            for i in range(int(rate * secs))
        )
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(frames)
        return buf.getvalue()


class QwenEngine:
    """Qwen3-TTS Base 목소리 복제. 모델은 처음 쓸 때 한 번만 올린다 (수 GB)."""

    name = "qwen"

    def __init__(self, model: str, device: str) -> None:
        self.model, self.device = model, device
        self._m = None
        self._lock = threading.Lock()

    def _load(self):
        if self._m is None:
            import torch
            from qwen_tts import Qwen3TTSModel

            dtype = torch.bfloat16 if self.device.startswith("cuda") else torch.float32
            self._m = Qwen3TTSModel.from_pretrained(self.model, device_map=self.device, dtype=dtype)
        return self._m

    def synth(self, text: str, voice: Voice, voices_dir: Path) -> bytes:
        import soundfile as sf

        with self._lock:  # GPU 하나를 여러 요청이 동시에 쓰지 않게
            m = self._load()
            wavs, sr = m.generate_voice_clone(
                text=text,
                language="Korean",
                ref_audio=str(voices_dir / voice.ref_audio),
                ref_text=voice.ref_text,
            )
        buf = io.BytesIO()
        sf.write(buf, wavs[0], sr, format="WAV")
        return buf.getvalue()


def normalize(text: str) -> str:
    """캐시 키용: 유니코드 정규화 + 공백 하나로. 빈 글·너무 긴 글은 거절."""
    t = " ".join(unicodedata.normalize("NFC", text).split())
    if not t:
        raise ValueError("읽을 문장이 비어 있어요")
    if len(t) > MAX_TEXT:
        raise ValueError(f"문장이 너무 길어요 ({len(t)}자, 최대 {MAX_TEXT}자)")
    return t


@dataclass
class Result:
    key: str
    path: Path
    voice_id: str
    cached: bool


class TTSService:
    def __init__(self, cfg: TTSSettings | None = None, engine: Engine | None = None) -> None:
        self.cfg = cfg or TTSSettings()
        self.voices_dir = Path(self.cfg.voices_dir)
        self.cache_dir = Path(self.cfg.cache_dir)
        self.engine: Engine = engine or (
            QwenEngine(self.cfg.model, self.cfg.device) if self.cfg.engine == "qwen" else FakeEngine()
        )
        self._lock = threading.Lock()

    # ---- 목록·선택 (voices.json) ----
    @property
    def _file(self) -> Path:
        return self.voices_dir / "voices.json"

    def load(self) -> Catalog:
        if not self._file.exists():
            return Catalog()
        raw = json.loads(self._file.read_text(encoding="utf-8"))
        voices = [Voice(**v) for v in raw.get("voices", [])] or list(DEFAULT_VOICES)
        return Catalog(voices, raw.get("default_voice", voices[0].voice_id), raw.get("selected", {}))

    def save(self, cat: Catalog) -> None:
        self.voices_dir.mkdir(parents=True, exist_ok=True)
        data = {"voices": [asdict(v) for v in cat.voices], "default_voice": cat.default_voice}
        data["selected"] = cat.selected
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._file)

    def voice(self, voice_id: str, cat: Catalog | None = None) -> Voice:
        cat = cat or self.load()
        for v in cat.voices:
            if v.voice_id == voice_id:
                return v
        raise VoiceError(f"없는 목소리예요: {voice_id}")

    def selected_id(self, senior_id: str, cat: Catalog | None = None) -> str:
        cat = cat or self.load()
        return cat.selected.get(senior_id, cat.default_voice)

    def select(self, senior_id: str, voice_id: str) -> Voice:
        with self._lock:
            cat = self.load()
            v = self.voice(voice_id, cat)
            why = v.problem(self.engine.name)
            if why:
                raise VoiceError(why)
            cat.selected[senior_id] = voice_id
            self.save(cat)
            return v

    # ---- 문장 → 음성 (캐시) ----
    def key(self, text: str, voice: Voice) -> str:
        ref = voice.ref_audio
        ref_path = self.voices_dir / ref if ref else None
        ref_sig = ""
        if ref_path and ref_path.exists():  # 녹음을 바꾸면 캐시도 새로
            ref_sig = hashlib.sha256(ref_path.read_bytes()).hexdigest()
        raw = f"{self.engine.name}|{self.engine.model}|{voice.voice_id}|{ref_sig}|{voice.ref_text}|{text}"
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    def speak(self, text: str, voice_id: str) -> Result:
        t = normalize(text)
        v = self.voice(voice_id)
        why = v.problem(self.engine.name)
        if why:
            raise VoiceError(why)
        if v.ref_audio and not (self.voices_dir / v.ref_audio).exists():
            raise VoiceError(f"녹음 파일을 못 찾았어요: {v.ref_audio}")
        k = self.key(t, v)
        path = self.cache_dir / f"{k}.wav"
        if path.exists():
            self._log(t, cached=True)
            return Result(k, path, v.voice_id, cached=True)
        audio = self.engine.synth(t, v, self.voices_dir)
        self._log(t, audio_seconds=usage.wav_seconds(audio))
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(audio)
        tmp.replace(path)
        return Result(k, path, v.voice_id, cached=False)

    def _log(self, text: str, **kw) -> None:
        """AI 호출 기록 (D81). 문장은 안 남기고 글자 수만. 실패해도 음성은 그대로 나감."""
        e = self.engine
        usage.record_tts(e.model, len(text), provider=e.name, purpose="tts.speak", **kw)

    def cached_file(self, key: str) -> Path | None:
        if not (len(key) == 24 and all(c in "0123456789abcdef" for c in key)):
            return None  # 경로 조작 방지: 키 모양만 받음
        p = self.cache_dir / f"{key}.wav"
        return p if p.exists() else None


def guide_text(channel_no: int | None, channel_name: str, title: str) -> str:
    """자동 전환 안내 문장. 예: '곧 9번 KBS1 가요무대 시작해요'."""
    ch = f"{channel_no}번 {channel_name}" if channel_no else channel_name
    return f"곧 {ch} {title} 시작해요"


_service: TTSService | None = None


def get_tts() -> TTSService:
    global _service
    if _service is None:
        from ..settings import settings

        cfg = TTSSettings()
        if settings.profile == "test":  # test 프로필은 네트워크·모델 금지 (AGENTS.md)
            cfg.engine = "fake"
        _service = TTSService(cfg)
    return _service
