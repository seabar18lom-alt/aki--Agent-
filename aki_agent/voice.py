"""교체 가능한 TTS 보이스 어댑터 및 선택적 STT(마이크 입력) 스캐폴딩 모듈.

v0.3: `gpt_sovits` provider(로컬 GPT-SoVITS v5 API)를 기본으로 하고,
서버가 꺼져 있거나 실패하면 `edge_tts`로 자동 폴백, `edge_tts`도 실패하면 오프라인 알림음으로 폴백합니다.
기존 `edge_tts` 단독 사용·`custom_plugin` 인터페이스도 그대로 유지합니다.
참고: STT(마이크 입력)는 현재 선택/스캐폴딩 상태이며 기본 입력은 텍스트 CLI입니다.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("aki_agent.voice")


@dataclass(slots=True)
class SynthesisResult:
    text: str
    output_path: Path
    adapter_name: str
    used_fallback: bool = False
    played: bool = False
    detail: str = ""


# v1.16.0: TTS 발음 정규화 — 화면 텍스트는 그대로 두고 음성 합성 입력만 한글 발음으로 바꿔 어색한 영어 읽기를 줄인다.
_KO_DIGIT_NAMES = {"0": "공", "1": "일", "2": "이", "3": "삼", "4": "사", "5": "오", "6": "육", "7": "칠", "8": "팔", "9": "구"}
_KO_TTS_WORD_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![A-Za-z])NVIDIA\s+GeForce(?![A-Za-z])", re.IGNORECASE), "엔비디아 지포스"),
    (re.compile(r"(?<![A-Za-z])NVIDIA(?![A-Za-z])", re.IGNORECASE), "엔비디아"),
    (re.compile(r"(?<![A-Za-z])GeForce(?![A-Za-z])", re.IGNORECASE), "지포스"),
    (re.compile(r"(?<![A-Za-z])VRAM(?![A-Za-z])", re.IGNORECASE), "브이램"),
    (re.compile(r"(?<![A-Za-z])RAM(?![A-Za-z])", re.IGNORECASE), "램"),
    (re.compile(r"(?<![A-Za-z])CPU(?![A-Za-z])", re.IGNORECASE), "씨피유"),
    (re.compile(r"(?<![A-Za-z])GPU(?![A-Za-z])", re.IGNORECASE), "지피유"),
    (re.compile(r"(?<![A-Za-z])SSD(?![A-Za-z])", re.IGNORECASE), "에스에스디"),
    (re.compile(r"(?<![A-Za-z])HDD(?![A-Za-z])", re.IGNORECASE), "에이치디디"),
    (re.compile(r"(?<![A-Za-z])URL(?![A-Za-z])", re.IGNORECASE), "유알엘"),
    (re.compile(r"(?<![A-Za-z])API(?![A-Za-z])", re.IGNORECASE), "에이피아이"),
    (re.compile(r"(?<![A-Za-z])PIN(?![A-Za-z])", re.IGNORECASE), "핀"),
    (re.compile(r"(?<![A-Za-z])OK(?![A-Za-z])", re.IGNORECASE), "오케이"),
    (re.compile(r"(?<![A-Za-z])IP(?![A-Za-z])", re.IGNORECASE), "아이피"),
    (re.compile(r"(?<![A-Za-z])Wi-?Fi(?![A-Za-z])", re.IGNORECASE), "와이파이"),
    (re.compile(r"(?<![A-Za-z])FPS(?![A-Za-z])", re.IGNORECASE), "에프피에스"),
    (re.compile(r"(?<![A-Za-z])USB(?![A-Za-z])", re.IGNORECASE), "유에스비"),
    (re.compile(r"(?<![A-Za-z])PC(?![A-Za-z])", re.IGNORECASE), "피씨"),
    (re.compile(r"(?<![A-Za-z])TB(?![A-Za-z])", re.IGNORECASE), "테라바이트"),
    (re.compile(r"(?<![A-Za-z])GB(?![A-Za-z])", re.IGNORECASE), "기가바이트"),
    (re.compile(r"(?<![A-Za-z])MB(?![A-Za-z])", re.IGNORECASE), "메가바이트"),
    (re.compile(r"(?<![A-Za-z])KB(?![A-Za-z])", re.IGNORECASE), "킬로바이트"),
    (re.compile(r"(?<![A-Za-z])GHz(?![A-Za-z])", re.IGNORECASE), "기가헤르츠"),
    (re.compile(r"(?<![A-Za-z])MHz(?![A-Za-z])", re.IGNORECASE), "메가헤르츠"),
)
_KO_RTX_RE = re.compile(r"(?<![A-Za-z])(RTX|GTX)\s*(\d{3,4})(?!\d)", re.IGNORECASE)
_KO_RTX_WORD_RE = re.compile(r"(?<![A-Za-z])(RTX|GTX)(?![A-Za-z0-9])", re.IGNORECASE)


def _ko_digits_word(digits: str) -> str:
    return "".join(_KO_DIGIT_NAMES.get(ch, ch) for ch in str(digits or ""))


def normalize_ko_tts_text(text: str) -> str:
    """TTS 합성 입력용 한국어 발음 정규화(화면 표시 텍스트는 변경하지 않는다).

    예: `CPU 0%, RAM 14.1GB / 31.1GB (45%), GPU NVIDIA GeForce RTX 3060 · VRAM 2.7GB`
    → `씨피유 0%, 램 14.1기가바이트 / 31.1기가바이트 (45%), 지피유 엔비디아 지포스 알티엑스 삼공육공 · 브이램 2.7기가바이트`
    """
    original = str(text if text is not None else "")
    if not original.strip():
        return original
    out = original
    # 1) RTX/GTX + 모델 번호는 digit-by-digit 한글 발음(3060 → 삼공육공)
    out = _KO_RTX_RE.sub(
        lambda m: ("알티엑스" if m.group(1).upper() == "RTX" else "지티엑스") + " " + _ko_digits_word(m.group(2)),
        out,
    )
    out = _KO_RTX_WORD_RE.sub(
        lambda m: "알티엑스" if m.group(1).upper() == "RTX" else "지티엑스",
        out,
    )
    # 2) 빈도 높은 기술 용어·단위(단어 경계 기준, 과도한 변환 방지)
    for pattern, repl in _KO_TTS_WORD_RULES:
        out = pattern.sub(repl, out)
    return out


class TTSAdapter(ABC):
    """모든 TTS 어댑터 및 커스텀 보이스 플러그인이 구현해야 하는 기본 인터페이스."""

    name: str = "base"

    @abstractmethod
    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        """텍스트를 음성 파일(WAV 권장)로 저장하고 결과를 반환한다."""


class STTAdapter(ABC):
    """선택/스캐폴딩: 추후 마이크 음성 입력(Whisper 등) 연동을 위한 인터페이스."""

    name: str = "stt_base"

    @abstractmethod
    def listen_once(self, timeout_sec: float = 5.0) -> str:
        """마이크로부터 1회 음성을 받아 텍스트로 변환한다 (현재 미연동 스캐폴딩)."""


class EdgeTTSAdapter(TTSAdapter):
    """GPU를 사용하지 않는 경량 edge-tts 어댑터 (MP3 생성 후 FFmpeg로 WAV 변환)."""

    name = "edge_tts"

    def __init__(
        self,
        voice: str = "ko-KR-SunHiNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        volume: str = "+0%",
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self.volume = volume

    async def _save_mp3(self, text: str, mp3_path: Path) -> None:
        import edge_tts  # lazy import

        communicate = edge_tts.Communicate(
            text=text,
            voice=self.voice,
            rate=self.rate,
            pitch=self.pitch,
            volume=self.volume,
        )
        await communicate.save(str(mp3_path))

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_mp3 = output_path.with_suffix(".mp3")
        asyncio.run(self._save_mp3(text, temp_mp3))

        final_path = output_path
        if output_path.suffix.lower() == ".wav":
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                cmd = [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(temp_mp3),
                    "-ar",
                    "24000",
                    "-ac",
                    "1",
                    str(output_path),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if proc.returncode == 0 and output_path.exists():
                    temp_mp3.unlink(missing_ok=True)
                    final_path = output_path
                else:
                    final_path = temp_mp3
            else:
                final_path = temp_mp3
        else:
            final_path = temp_mp3

        return SynthesisResult(
            text=text,
            output_path=final_path,
            adapter_name=self.name,
            used_fallback=False,
            detail=f"voice={self.voice}",
        )


class OfflineFallbackTTSAdapter(TTSAdapter):
    """네트워크/패키지 불가 시 텍스트 알림 로그 + 짧은 알림음 WAV를 생성하는 안전 fallback."""

    name = "offline_fallback"

    def __init__(self, sample_rate: int = 24000, duration_sec: float = 0.25) -> None:
        self.sample_rate = sample_rate
        self.duration_sec = duration_sec

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        output_path = Path(output_path).with_suffix(".wav")
        output_path.parent.mkdir(parents=True, exist_ok=True)

        num_frames = int(self.sample_rate * self.duration_sec)
        freq = 587.33  # D5 soft chime
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            frames = bytearray()
            for i in range(num_frames):
                t = i / self.sample_rate
                envelope = math.sin(math.pi * i / max(1, num_frames - 1))
                sample = int(0.18 * envelope * 32767 * math.sin(2 * math.pi * freq * t))
                frames.extend(struct.pack("<h", sample))
            wf.writeframes(bytes(frames))

        return SynthesisResult(
            text=text,
            output_path=output_path,
            adapter_name=self.name,
            used_fallback=True,
            detail="오프라인 알림음 fallback (텍스트는 콘솔 출력)",
        )


class GPTSoVITSPluginTemplate(TTSAdapter):
    """추후 GPT-SoVITS 등 로컬 커스텀 보이스 모델 연동을 위한 인터페이스 예시."""

    name = "gpt_sovits_template"

    def __init__(self, endpoint_url: str = "http://127.0.0.1:9880", **options: Any) -> None:
        self.endpoint_url = endpoint_url.rstrip("/")
        self.options = options

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        raise NotImplementedError(
            "GPT-SoVITS 커스텀 보이스 서버 연동이 아직 활성화되지 않았습니다. "
            "이 템플릿을 상속해 로컬 API 호출 로직을 연결하세요."
        )


def _edge_tts_adapter(voice_cfg: dict[str, Any]) -> EdgeTTSAdapter:
    ec = voice_cfg.get("edge_tts", {}) or {}
    return EdgeTTSAdapter(
        voice=str(ec.get("voice", "ko-KR-SunHiNeural")),
        rate=str(ec.get("rate", "+0%")),
        pitch=str(ec.get("pitch", "+0Hz")),
        volume=str(ec.get("volume", "+0%")),
    )


def resolve_provider(voice_cfg: dict[str, Any]) -> str:
    """voice.provider를 해석한다.

    v0.2.x 사용자 설정은 `provider: "edge_tts"`인 채로 새 패키지만 덮어쓰는 경우가 많아,
    `gpt_sovits.enabled`가 true(새 예시 기본값)이면 기존 `edge_tts` 값도 GPT-SoVITS 우선으로 전환한다.
    edge_tts만 강제하려면 `gpt_sovits.enabled`를 false로 두면 된다.
    """
    gs = voice_cfg.get("gpt_sovits", {}) or {}
    gpt_enabled = bool(gs.get("enabled", False)) if isinstance(gs, dict) else False
    provider = str(voice_cfg.get("provider", "")).strip().lower()
    if provider in ("gpt_sovits", "gpt-sovits", "auto"):
        return "gpt_sovits"
    if provider == "":
        return "gpt_sovits" if gpt_enabled else "edge_tts"
    if provider == "edge_tts" and gpt_enabled:
        return "gpt_sovits"
    return provider


def load_adapter(voice_cfg: dict[str, Any], base_dir: Path | None = None) -> TTSAdapter:
    provider = resolve_provider(voice_cfg)
    if provider == "gpt_sovits":
        from aki_agent.gpt_sovits_plugin import GPTSoVITSAdapter, DEFAULT_API_URL, DEFAULT_REF_AUDIO

        gs = voice_cfg.get("gpt_sovits", {}) or {}
        fallback_to_edge = bool(gs.get("fallback_to_edge_tts", True))
        edge_fallback = _edge_tts_adapter(voice_cfg) if fallback_to_edge else None
        return GPTSoVITSAdapter(
            api_url=str(gs.get("api_url", DEFAULT_API_URL)),
            tts_path=str(gs.get("tts_path", "/tts")),
            ref_audio_path=str(gs.get("ref_audio_path", DEFAULT_REF_AUDIO)),
            prompt_text=str(gs.get("prompt_text", "")),
            text_lang=str(gs.get("text_lang", "ko")),
            prompt_lang=str(gs.get("prompt_lang", "ko")),
            text_split_method=str(gs.get("text_split_method", "cut1")),
            speed_factor=float(gs.get("speed_factor", 1.0)),
            media_type=str(gs.get("media_type", "wav")),
            timeout_sec=float(gs.get("timeout_sec", 120)),
            connect_timeout_sec=float(gs.get("connect_timeout_sec", 2.0)),
            fallback_to_edge_tts=fallback_to_edge,
            edge_tts_fallback=edge_fallback,
            base_dir=base_dir,
            extra_params=gs.get("extra_params", {"temperature": 1}) if gs.get("extra_params") is not None else {"temperature": 1},
        )
    if provider == "edge_tts":
        return _edge_tts_adapter(voice_cfg)
    if provider == "offline_fallback":
        return OfflineFallbackTTSAdapter()
    if provider == "custom_plugin":
        plugin_cfg = voice_cfg.get("custom_plugin", {}) or {}
        mod_name = str(plugin_cfg.get("module", "")).strip()
        cls_name = str(plugin_cfg.get("class_name", "")).strip()
        if not mod_name or not cls_name:
            raise ValueError("custom_plugin 사용 시 module과 class_name을 지정해야 합니다.")
        module = importlib.import_module(mod_name)
        adapter_cls = getattr(module, cls_name)
        options = plugin_cfg.get("options", {}) or {}
        instance = adapter_cls(**options)
        if not isinstance(instance, TTSAdapter):
            raise TypeError(f"{cls_name}은(는) TTSAdapter를 상속해야 합니다.")
        return instance
    raise ValueError(f"지원하지 않는 TTS provider입니다: {provider}")


def load_fallback_adapter(voice_cfg: dict[str, Any]) -> TTSAdapter:
    """1차 어댑터 실패 시 VoiceEngine이 쓸 폴백. GPT-SoVITS면 edge_tts, 그 외엔 오프라인 알림음."""
    gs = voice_cfg.get("gpt_sovits", {}) or {}
    if resolve_provider(voice_cfg) == "gpt_sovits" and bool(gs.get("fallback_to_edge_tts", True)):
        return _edge_tts_adapter(voice_cfg)
    return OfflineFallbackTTSAdapter()


CREATE_NO_WINDOW = 0x08000000

# v1.19.1: 아키 목소리 전용 음량 — Windows 전체 볼륨을 건드리지 않고 TTS 출력 파일의 PCM 진폭에만 gain을 적용한다.
OUTPUT_VOLUME_KEY = "output_volume"
OUTPUT_VOLUME_DEFAULT = 1.0
OUTPUT_VOLUME_MIN = 0.0
OUTPUT_VOLUME_MAX = 1.5


def resolve_output_volume(voice_cfg: Any) -> float:
    """`voice.output_volume`을 0.0~1.5 실수로 안전하게 해석한다.

    - 값이 없거나 잘못된 값(문자열·bool·NaN/Inf 등)이면 기본값 1.0(기존과 같은 크기)으로 재생한다.
    - 범위 밖 숫자는 0.0(무음) / 1.5(최대)로 클램프한다.
    """
    if not isinstance(voice_cfg, dict):
        return OUTPUT_VOLUME_DEFAULT
    raw = voice_cfg.get(OUTPUT_VOLUME_KEY, OUTPUT_VOLUME_DEFAULT)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return OUTPUT_VOLUME_DEFAULT
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return OUTPUT_VOLUME_DEFAULT
    if not math.isfinite(value):
        return OUTPUT_VOLUME_DEFAULT
    return max(OUTPUT_VOLUME_MIN, min(OUTPUT_VOLUME_MAX, value))


def coerce_output_volume(raw: Any) -> float:
    """v1.19.2: 슬라이더·리모컨 API로 들어온 아키 목소리 음량 입력을 0.0~1.5 실수로 정규화한다.

    - 숫자(0.0~1.5)는 소수점 4자리로 정리해 그대로, 범위 밖 숫자는 0.0(무음)/1.5(최대)로 클램프한다.
    - bool·문자열·None·NaN/Inf 같은 잘못된 타입은 ValueError — 설정 파일 저장·리모컨 API에서 400으로 안내한다.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError("아키 목소리 크기는 0.0~1.5 사이 숫자여야 합니다.")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("아키 목소리 크기는 0.0~1.5 사이 숫자여야 합니다.") from exc
    if not math.isfinite(value):
        raise ValueError("아키 목소리 크기는 0.0~1.5 사이 숫자여야 합니다.")
    return round(max(OUTPUT_VOLUME_MIN, min(OUTPUT_VOLUME_MAX, value)), 4)


def output_volume_percent(volume: Any) -> int:
    """v1.19.2: 아키 목소리 음량(0.0~1.5)을 슬라이더 표시용 %(0~150)로 바꾼다."""
    try:
        vol = coerce_output_volume(volume)
    except ValueError:
        vol = OUTPUT_VOLUME_DEFAULT
    return int(round(vol * 100))


def _scale_pcm_samples(raw: bytes, sampwidth: int, gain: float) -> bytes:
    """PCM 샘플에 gain을 곱하고 표현 범위를 넘으면 포화(클램프)한다.

    8-bit unsigned / 16·24·32-bit signed little-endian PCM을 지원한다(파형이 뒤집히지 않게 클램프).
    """
    if sampwidth == 1:
        out8 = bytearray(len(raw))
        for i, b in enumerate(raw):
            v = 128 + int(round((b - 128) * gain))
            out8[i] = 0 if v < 0 else (255 if v > 255 else v)
        return bytes(out8)
    if sampwidth == 2:
        import array

        usable = len(raw) - (len(raw) % 2)
        samples = array.array("h")
        samples.frombytes(raw[:usable])
        if sys.byteorder != "little":
            samples.byteswap()
        out16 = array.array(
            "h",
            (
                32767 if v > 32767 else (-32768 if v < -32768 else v)
                for v in (int(round(s * gain)) for s in samples)
            ),
        )
        if sys.byteorder != "little":
            out16.byteswap()
        return out16.tobytes()
    if sampwidth in (3, 4):
        max_pos = 8388607 if sampwidth == 3 else 2147483647
        min_neg = -8388608 if sampwidth == 3 else -2147483648
        usable = len(raw) - (len(raw) % sampwidth)
        out_n = bytearray(usable)
        for off in range(0, usable, sampwidth):
            s = int.from_bytes(raw[off : off + sampwidth], "little", signed=True)
            v = int(round(s * gain))
            if v > max_pos:
                v = max_pos
            elif v < min_neg:
                v = min_neg
            out_n[off : off + sampwidth] = v.to_bytes(sampwidth, "little", signed=True)
        return bytes(out_n)
    raise wave.Error(f"지원하지 않는 PCM 샘플 폭: {sampwidth}바이트")


def _apply_gain_wav(path: Path, gain: float) -> None:
    """WAV(PCM) 파일의 샘플에 gain을 적용해 같은 경로에 원자적으로 다시 쓴다."""
    with wave.open(str(path), "rb") as wf:
        nchannels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        comptype = wf.getcomptype()
        raw = wf.readframes(wf.getnframes())
    if comptype != "NONE":
        raise wave.Error(f"압축 WAV는 지원하지 않습니다(comptype={comptype})")
    scaled = _scale_pcm_samples(raw, sampwidth, gain)
    tmp = path.with_name(path.name + ".gain.tmp")
    try:
        with wave.open(str(tmp), "wb") as out:
            out.setnchannels(nchannels)
            out.setsampwidth(sampwidth)
            out.setframerate(framerate)
            out.writeframes(scaled)
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _apply_gain_ffmpeg(path: Path, gain: float) -> Path | None:
    """WAV가 아닌 오디오(MP3 등)를 ffmpeg volume 필터로 다시 쓴다. ffmpeg가 없으면 None."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    suffix = path.suffix or ".audio"
    tmp = path.with_name(f"{path.stem}.gain{suffix}")
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-filter:a",
        f"volume={gain:.4f}",
        "-map_metadata",
        "-1",
        str(tmp),
    ]
    kwargs: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, check=False, **kwargs)
        if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= 0:
            return None
        os.replace(str(tmp), str(path))
        return path
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def apply_output_volume(audio_path: Path, gain: float) -> tuple[Path, bool]:
    """합성된 아키 음성 파일에 gain을 적용하고 (재생할 경로, 파일에 적용됐는지)를 돌려준다.

    - gain == 1.0(기본): 기존 동작과 똑같이 파일을 건드리지 않는다.
    - WAV(PCM): PCM 샘플에 gain을 곱한다(범위를 넘으면 포화 클램프, 0.0이면 무음).
    - WAV가 아니면(예: ffmpeg 없는 edge_tts MP3): ffmpeg가 있으면 volume 필터로 다시 쓰고,
      없으면 파일은 그대로 두고 False를 돌려준다(호출자가 재생기 감쇠로 대체).
    - 어떤 실패에도 예외를 올리지 않고 원본 경로를 돌려 말하기 자체가 멈추지 않게 한다.
    """
    path = Path(audio_path)
    try:
        g = float(gain)
    except (TypeError, ValueError):
        return path, False
    if not math.isfinite(g):
        return path, False
    g = max(OUTPUT_VOLUME_MIN, min(OUTPUT_VOLUME_MAX, g))
    if g == OUTPUT_VOLUME_DEFAULT:
        return path, False
    if not path.is_file():
        return path, False
    try:
        if path.suffix.lower() == ".wav":
            try:
                _apply_gain_wav(path, g)
                return path, True
            except (wave.Error, EOFError):
                pass  # WAV 헤더가 아니면 아래 ffmpeg 경로로 시도한다.
        rewritten = _apply_gain_ffmpeg(path, g)
        if rewritten is not None:
            return rewritten, True
    except Exception as exc:  # noqa: BLE001 - 음량 적용 실패로 말하기 자체가 멈추면 안 된다
        logger.warning("[보이스] 아키 목소리 음량(%.2f) 적용 실패 — 원본 크기로 재생합니다: %s", g, exc)
    return path, False


def _build_play_command(audio_path: Path, volume: float | None = None) -> list[str] | None:
    """현재 플랫폼에서 로컬 오디오를 재생할 명령 배열을 생성한다.

    volume(v1.19.1): PCM gain을 파일에 넣지 못한 비-WAV를 Windows MediaPlayer로 재생할 때만 쓰는 감쇠값(0.0~1.0).
    WAV는 파일 자체에 gain이 적용돼 있으므로 무시한다(SoundPlayer에는 음량 속성이 없다).
    """
    if not audio_path.exists():
        return None
    vol: float | None = None
    if volume is not None:
        try:
            v = float(volume)
            if math.isfinite(v):
                vol = max(0.0, min(1.0, v))
        except (TypeError, ValueError):
            vol = None
    if sys.platform == "win32":
        safe_path = str(audio_path.resolve()).replace("'", "''")
        if audio_path.suffix.lower() == ".wav":
            ps_cmd = f"(New-Object Media.SoundPlayer '{safe_path}').PlaySync()"
        else:
            vol_stmt = f"$p.Volume = {vol:.3f}; " if (vol is not None and vol < 1.0) else ""
            ps_cmd = (
                "Add-Type -AssemblyName presentationCore; "
                "$p = New-Object System.Windows.Media.MediaPlayer; "
                f"$p.Open([uri]'{safe_path}'); {vol_stmt}$p.Play(); "
                "$waitDeadline = (Get-Date).AddSeconds(3); "
                "while (-not $p.NaturalDuration.HasTimeSpan -and (Get-Date) -lt $waitDeadline) { Start-Sleep -Milliseconds 100 }; "
                "if ($p.NaturalDuration.HasTimeSpan) { "
                "  $wait = [math]::Ceiling($p.NaturalDuration.TimeSpan.TotalSeconds) + 1; "
                "  Start-Sleep -Seconds ([math]::Min($wait, 120)) "
                "} else { Start-Sleep -Seconds 3 }"
            )
        return ["powershell", "-NoProfile", "-Command", ps_cmd]
    ffplay = shutil.which("ffplay")
    if ffplay:
        cmd = [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet"]
        if vol is not None and vol < 1.0:
            cmd += ["-volume", str(int(round(vol * 100)))]
        cmd.append(str(audio_path))
        return cmd
    return None


class AudioPlaybackController:
    """중지(stop)·다시듣기(replay)가 가능한 스레드 안전 로컬 오디오 재생 컨트롤러."""

    def __init__(self, popen: Any | None = None) -> None:
        import threading

        self._popen = popen or subprocess.Popen
        self._lock = threading.Lock()
        self._proc: Any | None = None
        self._stopped_by_user: bool = False
        self._current_path: Path | None = None

    @property
    def current_path(self) -> Path | None:
        with self._lock:
            return self._current_path

    def is_playing(self) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None:
                return False
            poll_fn = getattr(proc, "poll", None)
            return callable(poll_fn) and poll_fn() is None

    def stop(self) -> bool:
        """현재 재생 중인 프로세스를 즉시 중지한다. 중지한 프로세스가 있으면 True."""
        with self._lock:
            proc = self._proc
            if proc is None:
                return False
            self._stopped_by_user = True
            self._proc = None
        stopped = False
        try:
            poll_fn = getattr(proc, "poll", None)
            if not callable(poll_fn) or poll_fn() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    kill_fn = getattr(proc, "kill", None)
                    if callable(kill_fn):
                        kill_fn()
                        try:
                            proc.wait(timeout=1)
                        except Exception:
                            pass
                stopped = True
        except Exception as exc:
            logger.debug("[보이스] 재생 중지 중 예외 무시: %s", exc)
        return stopped

    def play(self, audio_path: Path, *, blocking: bool = True, volume: float | None = None) -> bool:
        """오디오 파일을 재생한다. 기존 재생 중이면 먼저 중지한다."""
        path = Path(audio_path)
        cmd = _build_play_command(path, volume=volume)
        if not cmd:
            return False

        self.stop()
        kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW

        try:
            proc = self._popen(cmd, **kwargs)
        except Exception as exc:
            logger.warning("[보이스] 로컬 오디오 재생 시작 실패: %s", exc)
            return False

        with self._lock:
            self._proc = proc
            self._stopped_by_user = False
            self._current_path = path

        if not blocking:
            return True

        try:
            rc = proc.wait()
        except Exception:
            rc = -1
        finally:
            with self._lock:
                was_stopped = self._stopped_by_user
                if self._proc is proc:
                    self._proc = None
        return (rc == 0) and not was_stopped


DEFAULT_PLAYBACK = AudioPlaybackController()


def stop_audio_local() -> bool:
    """현재 재생 중인 기본 로컬 오디오를 중지한다."""
    return DEFAULT_PLAYBACK.stop()


def play_audio_local(audio_path: Path, volume: float | None = None) -> bool:
    """Windows 기본 PowerShell/SoundPlayer 또는 시스템 플레이어로 재생 시도."""
    return DEFAULT_PLAYBACK.play(Path(audio_path), blocking=True, volume=volume)


class VoiceEngine:
    """설정 기반 보이스 합성/재생/fallback 관리자."""

    def __init__(
        self,
        voice_cfg: dict[str, Any],
        output_dir: Path,
        adapter: TTSAdapter | None = None,
        fallback_adapter: TTSAdapter | None = None,
        base_dir: Path | None = None,
        playback: AudioPlaybackController | None = None,
        progress: Any | None = None,
    ) -> None:
        self.cfg = voice_cfg
        self.output_dir = Path(output_dir)
        self.base_dir = base_dir
        self.adapter = adapter or load_adapter(voice_cfg, base_dir=base_dir)
        self.fallback_adapter = fallback_adapter or load_fallback_adapter(voice_cfg)
        self.playback = playback
        self.progress = progress

    def output_volume(self) -> float:
        """v1.19.2: 지금 이 엔진이 적용할 아키 목소리 음량(0.0~1.5)."""
        return resolve_output_volume(self.cfg)

    def set_output_volume(self, value: Any) -> float:
        """v1.19.2: 재시작 없이 다음 발화부터 바로 적용할 아키 목소리 음량을 런타임 중 즉시 바꾼다.

        `resolve_output_volume`과 같은 0.0~1.5 클램프를 적용하고, 잘못된 타입은 ValueError를 올린다
        (이때 기존 값은 그대로 유지한다). 반환값은 정규화된 최종 음량.
        """
        vol = coerce_output_volume(value)
        if not isinstance(self.cfg, dict):
            self.cfg = {}
        self.cfg[OUTPUT_VOLUME_KEY] = vol
        return vol

    def _default_output_path(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        return self.output_dir / f"aki_voice_{stamp}.wav"

    def speak(
        self,
        text: str,
        output_path: Path | None = None,
        play: bool | None = None,
    ) -> SynthesisResult:
        target = Path(output_path) if output_path else self._default_output_path()
        should_play = bool(self.cfg.get("auto_play", False)) if play is None else play
        # v1.16.0: 화면 텍스트는 그대로 두고 합성 입력만 한국어 발음으로 정규화한다.
        tts_text = normalize_ko_tts_text(text)
        tracker = self.progress if self.progress is not None and getattr(self.adapter, "name", "") == "gpt_sovits" else None
        if tracker is not None:
            tracker.start("음성 합성", ["음성 생성", "재생 준비"])

        try:
            result = self.adapter.synthesize(tts_text, target)
        except Exception as exc:
            if not bool(self.cfg.get("offline_fallback_enabled", True)):
                if tracker is not None:
                    tracker.finish(False, f"음성 합성 실패: {exc}")
                raise
            logger.warning(
                "[보이스 폴백] %s 실패(%s) → %s로 폴백합니다.",
                getattr(self.adapter, "name", "adapter"),
                exc,
                getattr(self.fallback_adapter, "name", "fallback"),
            )
            try:
                result = self.fallback_adapter.synthesize(tts_text, target)
                result.used_fallback = True
                result.detail = f"{result.detail} (원본 어댑터 오류: {exc})"
            except Exception as exc2:
                offline = OfflineFallbackTTSAdapter()
                logger.warning(
                    "[보이스 폴백] 2차 폴백(%s)도 실패(%s) → 오프라인 알림음으로 대체합니다.",
                    getattr(self.fallback_adapter, "name", "fallback"),
                    exc2,
                )
                result = offline.synthesize(tts_text, target)
                result.detail = f"{result.detail} (1차 오류: {exc}; 2차 오류: {exc2})"
        # 결과의 표시 텍스트는 원문 그대로 유지한다(합성 입력만 정규화).
        try:
            result.text = str(text)
        except Exception:  # noqa: BLE001
            pass

        # v1.19.1: 아키 목소리 전용 음량(voice.output_volume). GPT-SoVITS·edge_tts 폴백·오프라인 알림음
        # 어느 어댑터가 만든 결과든 재생 직전에 여기서 한 번만 적용한다(기본 1.0이면 파일을 건드리지 않음).
        gain = resolve_output_volume(self.cfg)
        gain_applied = False
        if result.output_path:
            try:
                result.output_path, gain_applied = apply_output_volume(Path(result.output_path), gain)
            except Exception as exc:  # noqa: BLE001 - 음량 적용 실패가 말하기를 막지 않는다
                logger.warning("[보이스] 아키 목소리 음량 적용 건너뜀: %s", exc)
        # 파일에 gain을 넣지 못한 비-WAV(예: ffmpeg 없는 edge_tts MP3)이면서 낮추는 값이면 재생기 감쇠로 대체한다.
        playback_volume = gain if (gain < OUTPUT_VOLUME_DEFAULT and not gain_applied) else None

        if tracker is not None:
            tracker.set_stage(2, "재생 준비")
        if should_play:
            if self.playback is not None:
                if playback_volume is not None:
                    try:
                        result.played = self.playback.play(result.output_path, blocking=True, volume=playback_volume)
                    except TypeError:
                        result.played = self.playback.play(result.output_path, blocking=True)
                else:
                    result.played = self.playback.play(result.output_path, blocking=True)
            else:
                result.played = play_audio_local(result.output_path, volume=playback_volume)
        if tracker is not None:
            tracker.finish(True, "음성 준비 완료" if not result.used_fallback else "기본 목소리로 대체")
        return result


def summarize_fallback_reason_ko(detail: str, adapter_name: str = "", used_fallback: bool = False) -> str:
    """폴백 발생 원인을 트레이/상태창에 띄우기 쉬운 짧은 한국어 문구로 요약한다."""
    if not used_fallback:
        return f"정상 ({adapter_name})" if adapter_name else "정상"
    text = str(detail or "")
    low = text.lower()
    if "레퍼런스" in text or "ref audio" in low or "ref_audio" in low:
        return "레퍼런스 음성 파일 없음"
    if ".pth" in low or ".ckpt" in low or "weights" in low:
        return "가중치(.pth/.ckpt) 경로 오류"
    if "타임아웃" in text or "timeout" in low or "timed out" in low:
        return "GPT-SoVITS 응답 타임아웃"
    if "연결할 수 없습니다" in text or "connection" in low or "refused" in low or "down" in low:
        return "GPT-SoVITS 서버 미기동/연결 불가"
    if "json" in low or "형식이 아닙니다" in text:
        return "GPT-SoVITS 응답 형식 오류"
    if "http 5" in low or "http 4" in low:
        return "GPT-SoVITS 서버 HTTP 오류"
    return "보이스 서버 오류로 자동 폴백됨"


def format_voice_fallback_notice_ko(reason: str, adapter_name: str = "") -> str:
    """v0.7.2: GPT-SoVITS→기본 목소리 폴백이 일어났을 때 팝업·트레이에 보여 줄 안내 문구.

    조용히 넘어가지 않고 사용자가 '지금은 기본 목소리로 말하고 있다'는 사실과 원인을 알 수 있게 한다.
    """
    adapter = str(adapter_name or "").strip()
    why = str(reason or "").strip()
    if adapter == "offline_fallback":
        base = "⚠ 기본 목소리도 연결하지 못해 알림음으로만 알렸어요"
    else:
        base = "⚠ 기본 목소리로 말했어요 — GPT-SoVITS 서버에 연결되지 않았습니다"
    return f"{base} ({why})" if why else base
