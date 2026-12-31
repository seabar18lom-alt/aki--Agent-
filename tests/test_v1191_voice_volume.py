"""aki-agent v1.19.1 테스트 — 🔊 아키 목소리 전용 음량 설정 `voice.output_volume`.

1. 버전/문서/체인지로그/README/PWA 계약(1.19.1)
2. `resolve_output_volume` — 기본 1.0 · 경계(0·1·1.5) · 범위 밖 클램프 · 잘못된 값(문자열 등)은 기본값
3. `apply_output_volume` — WAV PCM gain(1.0 무변경 · 0.5 감쇠 · 1.5 포화 클램프 · 0.0 무음 · 스테레오/8·24비트)
   · 비-WAV(ffmpeg 있음/없음) · 깨진 파일에도 예외 없이 원본 유지
4. `VoiceEngine.speak` — GPT-SoVITS(1차 어댑터)와 edge_tts(폴백) 두 경로 모두 같은 gain 적용 · 기본 1.0은 무변경
   · 재생(play) 시점에 이미 gain이 반영 · ffmpeg 없는 MP3는 재생기 감쇠(volume)로 대체
5. 설정 병합 — 사용자 agent.json에 값이 없으면 예시 기본 1.0, 직접 넣은 값은 보존
"""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import aki_agent
from aki_agent.config import load_config
from aki_agent.voice import (
    OUTPUT_VOLUME_DEFAULT,
    OUTPUT_VOLUME_MAX,
    OUTPUT_VOLUME_MIN,
    SynthesisResult,
    TTSAdapter,
    VoiceEngine,
    apply_output_volume,
    resolve_output_volume,
)

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _write_wav(path: Path, samples: list[int], *, sampwidth: int = 2, channels: int = 1, rate: int = 24000) -> None:
    if sampwidth == 1:
        payload = bytes(max(0, min(255, int(s))) for s in samples)
    elif sampwidth == 2:
        payload = b"".join(struct.pack("<h", int(s)) for s in samples)
    elif sampwidth == 3:
        payload = b"".join(int(s).to_bytes(3, "little", signed=True) for s in samples)
    else:
        raise ValueError(sampwidth)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(rate)
        wf.writeframes(payload)


def _read_wav(path: Path) -> tuple[wave._wave_params, list[int]]:
    with wave.open(str(path), "rb") as wf:
        params = wf.getparams()
        raw = wf.readframes(wf.getnframes())
    sw = params.sampwidth
    if sw == 1:
        samples = list(raw)
    elif sw == 2:
        samples = [struct.unpack("<h", raw[i : i + 2])[0] for i in range(0, len(raw), 2)]
    elif sw == 3:
        samples = [int.from_bytes(raw[i : i + 3], "little", signed=True) for i in range(0, len(raw), 3)]
    else:
        raise ValueError(sw)
    return params, samples


class _WavAdapter(TTSAdapter):
    """합성 결과로 정해진 샘플의 WAV를 쓰는 가짜 어댑터(GPT-SoVITS/edge_tts 역할)."""

    def __init__(self, name: str, samples: list[int], *, used_fallback: bool = False) -> None:
        self.name = name
        self.samples = list(samples)
        self.used_fallback = used_fallback

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        _write_wav(output_path, self.samples)
        return SynthesisResult(
            text=text,
            output_path=output_path,
            adapter_name=self.name,
            used_fallback=self.used_fallback,
        )


class _FailingAdapter(TTSAdapter):
    name = "gpt_sovits"

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        raise RuntimeError("GPT-SoVITS 서버 연결 실패(테스트)")


class _BytesAdapter(TTSAdapter):
    """WAV가 아닌 바이트(예: ffmpeg 없는 edge_tts MP3)를 쓰는 가짜 어댑터."""

    def __init__(self, name: str, payload: bytes) -> None:
        self.name = name
        self.payload = payload

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(self.payload)
        return SynthesisResult(text=text, output_path=output_path, adapter_name=self.name)


class _RecordingPlayback:
    """재생 시점의 파일 내용과 전달받은 volume을 기록하는 가짜 재생기."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def play(self, audio_path: Path, *, blocking: bool = True, volume: float | None = None) -> bool:
        path = Path(audio_path)
        _, samples = _read_wav(path) if path.suffix.lower() == ".wav" and path.read_bytes()[:4] == b"RIFF" else (None, [])
        self.calls.append(
            {
                "path": path,
                "blocking": blocking,
                "volume": volume,
                "bytes": path.read_bytes(),
                "samples": samples,
            }
        )
        return True


# ---------------------------------------------------------------------------
# 1. 버전/문서 계약
# ---------------------------------------------------------------------------
class TestV1191Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.19.1")
        example = _example()
        self.assertEqual(example["version"], "1.19.1")
        self.assertEqual(example["voice"]["output_volume"], 1.0)
        self.assertIn("v1.19.1", example["voice"]["output_volume_note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.19.1.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "output_volume",
            "0.0 ~ 1.5",
            "GPT-SoVITS",
            "edge_tts",
            "클램프",
            "기본값",
            "보존",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.1", readme)
        self.assertIn("v1.19.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.19.1.md", readme)
        self.assertIn("output_volume", readme)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.19.1", index)
        self.assertIn(">v1.19.1<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.19.1", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("pc-remote-v1191", sw)

    def test_constants(self) -> None:
        self.assertEqual(OUTPUT_VOLUME_DEFAULT, 1.0)
        self.assertEqual(OUTPUT_VOLUME_MIN, 0.0)
        self.assertEqual(OUTPUT_VOLUME_MAX, 1.5)


# ---------------------------------------------------------------------------
# 2. 설정값 해석
# ---------------------------------------------------------------------------
class TestResolveOutputVolume(unittest.TestCase):
    def test_missing_or_non_dict_is_default(self) -> None:
        self.assertEqual(resolve_output_volume({}), 1.0)
        self.assertEqual(resolve_output_volume({"enabled": True}), 1.0)
        self.assertEqual(resolve_output_volume(None), 1.0)
        self.assertEqual(resolve_output_volume("not-a-dict"), 1.0)

    def test_valid_values(self) -> None:
        self.assertEqual(resolve_output_volume({"output_volume": 0.5}), 0.5)
        self.assertEqual(resolve_output_volume({"output_volume": 0.75}), 0.75)
        self.assertEqual(resolve_output_volume({"output_volume": 1}), 1.0)
        self.assertIsInstance(resolve_output_volume({"output_volume": 1}), float)
        self.assertEqual(resolve_output_volume({"output_volume": 1.25}), 1.25)

    def test_boundaries(self) -> None:
        self.assertEqual(resolve_output_volume({"output_volume": 0}), 0.0)
        self.assertEqual(resolve_output_volume({"output_volume": 0.0}), 0.0)
        self.assertEqual(resolve_output_volume({"output_volume": 1.0}), 1.0)
        self.assertEqual(resolve_output_volume({"output_volume": 1.5}), 1.5)

    def test_out_of_range_clamped(self) -> None:
        self.assertEqual(resolve_output_volume({"output_volume": 1.51}), 1.5)
        self.assertEqual(resolve_output_volume({"output_volume": 2.0}), 1.5)
        self.assertEqual(resolve_output_volume({"output_volume": 99}), 1.5)
        self.assertEqual(resolve_output_volume({"output_volume": -0.01}), 0.0)
        self.assertEqual(resolve_output_volume({"output_volume": -3}), 0.0)

    def test_invalid_values_fall_back_to_default(self) -> None:
        for bad in ("0.5", "loud", "", None, True, False, [], {}, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                self.assertEqual(resolve_output_volume({"output_volume": bad}), 1.0)


# ---------------------------------------------------------------------------
# 3. 파일에 gain 적용
# ---------------------------------------------------------------------------
class TestApplyOutputVolume(unittest.TestCase):
    def test_default_gain_does_not_touch_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            _write_wav(wav, [1000, -1000, 20000, -20000, 32767, -32768])
            before = wav.read_bytes()
            path, applied = apply_output_volume(wav, 1.0)
            self.assertEqual(path, wav)
            self.assertFalse(applied)
            self.assertEqual(wav.read_bytes(), before)
            self.assertEqual(hashlib.sha256(wav.read_bytes()).hexdigest(), hashlib.sha256(before).hexdigest())

    def test_half_gain_scales_samples(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            _write_wav(wav, [1000, -1000, 20000, -20000, 32000, -32000, 0])
            path, applied = apply_output_volume(wav, 0.5)
            self.assertTrue(applied)
            self.assertEqual(path, wav)
            params, samples = _read_wav(wav)
            self.assertEqual(params.nchannels, 1)
            self.assertEqual(params.sampwidth, 2)
            self.assertEqual(params.framerate, 24000)
            self.assertEqual(samples, [500, -500, 10000, -10000, 16000, -16000, 0])

    def test_boost_gain_saturates_without_wrap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            _write_wav(wav, [1000, -1000, 20000, -20000, 32767, -32768])
            _, applied = apply_output_volume(wav, 1.5)
            self.assertTrue(applied)
            _, samples = _read_wav(wav)
            # 32767*1.5=49150.5 → 32767로 포화(음수로 뒤집히지 않음), -32768*1.5=-49152 → -32768
            self.assertEqual(samples, [1500, -1500, 30000, -30000, 32767, -32768])

    def test_zero_gain_is_silence_with_same_length(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            _write_wav(wav, [1000, -1000, 20000, -20000], rate=16000)
            _, applied = apply_output_volume(wav, 0.0)
            self.assertTrue(applied)
            params, samples = _read_wav(wav)
            self.assertEqual(params.nframes, 4)
            self.assertEqual(params.framerate, 16000)
            self.assertEqual(samples, [0, 0, 0, 0])

    def test_stereo_preserves_channels_and_scales_every_channel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "stereo.wav"
            _write_wav(wav, [200, 400, -200, -400, 1000, 0], channels=2, rate=32000)
            _, applied = apply_output_volume(wav, 0.5)
            self.assertTrue(applied)
            params, samples = _read_wav(wav)
            self.assertEqual(params.nchannels, 2)
            self.assertEqual(params.framerate, 32000)
            self.assertEqual(samples, [100, 200, -100, -200, 500, 0])

    def test_8bit_and_24bit_pcm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav8 = Path(td) / "a8.wav"
            _write_wav(wav8, [128, 228, 28, 254], sampwidth=1)
            _, applied = apply_output_volume(wav8, 0.5)
            self.assertTrue(applied)
            _, samples8 = _read_wav(wav8)
            self.assertEqual(samples8, [128, 178, 78, 191])

            wav24 = Path(td) / "a24.wav"
            _write_wav(wav24, [1000, -1000, 8000000, -8000000], sampwidth=3)
            _, applied = apply_output_volume(wav24, 1.5)
            self.assertTrue(applied)
            params, samples24 = _read_wav(wav24)
            self.assertEqual(params.sampwidth, 3)
            self.assertEqual(samples24, [1500, -1500, 8388607, -8388608])

    def test_invalid_gain_or_missing_file_is_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            _write_wav(wav, [1000, -1000])
            before = wav.read_bytes()
            for bad in ("loud", None, float("nan")):
                path, applied = apply_output_volume(wav, bad)  # type: ignore[arg-type]
                self.assertEqual(path, wav)
                self.assertFalse(applied)
                self.assertEqual(wav.read_bytes(), before)
            missing = Path(td) / "missing.wav"
            path, applied = apply_output_volume(missing, 0.5)
            self.assertEqual(path, missing)
            self.assertFalse(applied)
            self.assertFalse(missing.exists())

    def test_corrupt_wav_without_ffmpeg_is_left_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bogus = Path(td) / "broken.wav"
            bogus.write_bytes(b"not a wave file")
            with mock.patch("aki_agent.voice.shutil.which", return_value=None):
                path, applied = apply_output_volume(bogus, 0.5)
            self.assertEqual(path, bogus)
            self.assertFalse(applied)
            self.assertEqual(bogus.read_bytes(), b"not a wave file")

    def test_non_wav_uses_ffmpeg_volume_filter_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "speech.mp3"
            mp3.write_bytes(b"ID3fake-mp3-bytes")
            seen: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                seen.append(list(cmd))
                Path(cmd[-1]).write_bytes(b"ID3gained-mp3")

                class _Proc:
                    returncode = 0

                return _Proc()

            with mock.patch("aki_agent.voice.shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch(
                "aki_agent.voice.subprocess.run", side_effect=fake_run
            ):
                path, applied = apply_output_volume(mp3, 0.75)
            self.assertEqual(path, mp3)
            self.assertTrue(applied)
            self.assertEqual(mp3.read_bytes(), b"ID3gained-mp3")
            self.assertTrue(seen)
            cmd = seen[0]
            self.assertEqual(cmd[0], "/usr/bin/ffmpeg")
            self.assertIn("volume=0.7500", cmd)
            self.assertEqual(cmd[-1], str(mp3.with_name("speech.gain.mp3")))
            self.assertFalse(mp3.with_name("speech.gain.mp3").exists())

    def test_non_wav_without_ffmpeg_reports_not_applied(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "speech.mp3"
            mp3.write_bytes(b"ID3fake-mp3-bytes")
            with mock.patch("aki_agent.voice.shutil.which", return_value=None):
                path, applied = apply_output_volume(mp3, 0.5)
            self.assertEqual(path, mp3)
            self.assertFalse(applied)
            self.assertEqual(mp3.read_bytes(), b"ID3fake-mp3-bytes")

    def test_ffmpeg_failure_keeps_original(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "speech.mp3"
            mp3.write_bytes(b"ID3fake-mp3-bytes")

            class _Proc:
                returncode = 1

            with mock.patch("aki_agent.voice.shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch(
                "aki_agent.voice.subprocess.run", return_value=_Proc()
            ):
                path, applied = apply_output_volume(mp3, 0.5)
            self.assertEqual(path, mp3)
            self.assertFalse(applied)
            self.assertEqual(mp3.read_bytes(), b"ID3fake-mp3-bytes")


# ---------------------------------------------------------------------------
# 4. VoiceEngine 통합 — 두 TTS 경로 모두 같은 gain
# ---------------------------------------------------------------------------
class TestVoiceEngineOutputVolume(unittest.TestCase):
    SAMPLES = [1000, -1000, 20000, -20000]

    def test_primary_and_fallback_paths_both_apply_gain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "audio"
            cfg = {"auto_play": False, "offline_fallback_enabled": True, "output_volume": 0.5}

            # GPT-SoVITS(1차 어댑터)
            primary = VoiceEngine(
                voice_cfg=cfg,
                output_dir=out_dir,
                adapter=_WavAdapter("gpt_sovits", self.SAMPLES),
                fallback_adapter=_WavAdapter("edge_tts", self.SAMPLES),
            )
            res1 = primary.speak("안녕하세요")
            self.assertEqual(res1.adapter_name, "gpt_sovits")
            self.assertFalse(res1.used_fallback)
            _, s1 = _read_wav(res1.output_path)
            self.assertEqual(s1, [500, -500, 10000, -10000])

            # GPT-SoVITS 실패 → edge_tts 폴백
            fallback = VoiceEngine(
                voice_cfg=cfg,
                output_dir=out_dir,
                adapter=_FailingAdapter(),
                fallback_adapter=_WavAdapter("edge_tts", self.SAMPLES, used_fallback=True),
            )
            res2 = fallback.speak("안녕하세요")
            self.assertTrue(res2.used_fallback)
            self.assertEqual(res2.adapter_name, "edge_tts")
            _, s2 = _read_wav(res2.output_path)
            self.assertEqual(s2, [500, -500, 10000, -10000])

            # VoiceEngine 내부 OfflineFallbackTTSAdapter 경로도 같은 이득을 따른다(0.5배 → 최대 진폭 0.09*32767≈2949).
            offline = VoiceEngine(
                voice_cfg=cfg,
                output_dir=out_dir,
                adapter=_FailingAdapter(),
                fallback_adapter=_FailingAdapter(),
            )
            res3 = offline.speak("알림")
            self.assertEqual(res3.adapter_name, "offline_fallback")
            _, s3 = _read_wav(res3.output_path)
            self.assertTrue(s3)
            self.assertLessEqual(max(abs(x) for x in s3), 3000)

    def test_default_and_invalid_config_leave_audio_identical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "audio"
            with tempfile.TemporaryDirectory() as td2:
                direct = Path(td2) / "direct.wav"
                _WavAdapter("gpt_sovits", self.SAMPLES).synthesize("그대로", direct)
                reference = direct.read_bytes()

            for cfg in (
                {"auto_play": False},
                {"auto_play": False, "output_volume": 1.0},
                {"auto_play": False, "output_volume": "loud"},
                {"auto_play": False, "output_volume": 99},
            ):
                with self.subTest(cfg=cfg):
                    engine = VoiceEngine(
                        voice_cfg=cfg,
                        output_dir=out_dir,
                        adapter=_WavAdapter("gpt_sovits", self.SAMPLES),
                    )
                    res = engine.speak("그대로")
                    if cfg.get("output_volume") == 99:
                        # 범위 밖 → 1.5로 클램프되어 소리가 커진다(기본값으로 두지 않음).
                        self.assertNotEqual(res.output_path.read_bytes(), reference)
                        _, samples = _read_wav(res.output_path)
                        self.assertEqual(samples, [1500, -1500, 30000, -30000])
                    else:
                        self.assertEqual(res.output_path.read_bytes(), reference)

    def test_gain_applied_before_playback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            playback = _RecordingPlayback()
            engine = VoiceEngine(
                voice_cfg={"auto_play": True, "output_volume": 0.5},
                output_dir=Path(td) / "audio",
                adapter=_WavAdapter("gpt_sovits", self.SAMPLES),
                playback=playback,
            )
            res = engine.speak("재생 확인", play=True)
            self.assertTrue(res.played)
            self.assertEqual(len(playback.calls), 1)
            call = playback.calls[0]
            self.assertTrue(call["blocking"])
            self.assertIsNone(call["volume"])  # WAV는 파일 자체에 gain이 들어가므로 재생기 volume은 쓰지 않는다
            self.assertEqual(call["samples"], [500, -500, 10000, -10000])

    def test_default_gain_playback_call_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            playback = _RecordingPlayback()
            engine = VoiceEngine(
                voice_cfg={"auto_play": True},
                output_dir=Path(td) / "audio",
                adapter=_WavAdapter("gpt_sovits", self.SAMPLES),
                playback=playback,
            )
            engine.speak("기본", play=True)
            self.assertEqual(playback.calls[0]["samples"], self.SAMPLES)
            self.assertIsNone(playback.calls[0]["volume"])

    def test_non_wav_without_ffmpeg_passes_attenuation_to_playback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            playback = _RecordingPlayback()
            engine = VoiceEngine(
                voice_cfg={"auto_play": True, "output_volume": 0.6},
                output_dir=Path(td) / "audio",
                adapter=_BytesAdapter("edge_tts", b"ID3mp3-bytes"),
                playback=playback,
            )
            with mock.patch("aki_agent.voice.shutil.which", return_value=None):
                res = engine.speak("엠피쓰리", play=True)
            self.assertTrue(res.played)
            call = playback.calls[0]
            self.assertAlmostEqual(call["volume"], 0.6)
            self.assertEqual(call["bytes"], b"ID3mp3-bytes")  # 파일은 그대로, 재생기에서 감쇠

    def test_playback_without_volume_keyword_still_works(self) -> None:
        class _LegacyPlayback:
            def __init__(self) -> None:
                self.paths: list[Path] = []

            def play(self, audio_path: Path, *, blocking: bool = True) -> bool:
                self.paths.append(Path(audio_path))
                return True

        with tempfile.TemporaryDirectory() as td:
            legacy = _LegacyPlayback()
            engine = VoiceEngine(
                voice_cfg={"auto_play": True, "output_volume": 0.6},
                output_dir=Path(td) / "audio",
                adapter=_BytesAdapter("edge_tts", b"ID3mp3-bytes"),
                playback=legacy,
            )
            with mock.patch("aki_agent.voice.shutil.which", return_value=None):
                res = engine.speak("구형 재생기", play=True)
            self.assertTrue(res.played)
            self.assertEqual(len(legacy.paths), 1)


# ---------------------------------------------------------------------------
# 5. 설정 병합
# ---------------------------------------------------------------------------
class TestOutputVolumeConfigMerge(unittest.TestCase):
    def _tree(self, root: Path, user_voice: dict | None) -> None:
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        shutil.copyfile(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
        if user_voice is not None:
            (cfg_dir / "agent.json").write_text(json.dumps({"voice": user_voice}, ensure_ascii=False), encoding="utf-8")

    def test_default_when_user_config_has_no_value(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, {"auto_play": True})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.voice.get("output_volume"), 1.0)
            self.assertEqual(resolve_output_volume(cfg.voice), 1.0)

    def test_user_value_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, {"output_volume": 0.45})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.voice.get("output_volume"), 0.45)
            self.assertEqual(resolve_output_volume(cfg.voice), 0.45)


if __name__ == "__main__":
    unittest.main()
