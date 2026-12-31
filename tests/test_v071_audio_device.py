"""v0.7.1 마이크 입력 장치 선택·되돌림 장치 경고·호출어 진단(레벨 미터/최근 들린 문장) 단위 테스트."""

from __future__ import annotations

import dataclasses
import json
import struct
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import aki_agent
from aki_agent.config import load_config
from aki_agent.env_check import check_wake_word
from aki_agent.tray_app import (
    TrayController,
    load_tray_settings,
    save_tray_settings,
)
from aki_agent.wake_word import (
    AudioCaptureError,
    AudioInputDevice,
    DEFAULT_INPUT_DEVICE_LABEL,
    EMPTY_TRANSCRIPT_PLACEHOLDER,
    LEVEL_FULL_SCALE_RMS,
    LOOPBACK_DEVICE_WARNING,
    MAX_RECENT_TRANSCRIPTS,
    QtAudioSource,
    WakeWordConfig,
    WakeWordListener,
    compute_level_percent,
    find_audio_input_device,
    format_device_display_label,
    format_input_diagnostics,
    format_missing_device_label,
    format_recent_transcripts,
    format_wake_test_notice,
    is_loopback_device_name,
    level_percent_to_text,
    list_audio_input_devices,
    loopback_device_warning,
    resolve_input_device_name,
)

PKG_ROOT = Path(__file__).resolve().parent.parent


def _pcm_chunk(amplitude: int, samples: int = 1600) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


def _wait_until(pred, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


class _FakeSTT:
    name = "fake_stt"

    def __init__(self, reply: str = "아키야") -> None:
        self.reply = reply
        self.calls: list[bytes] = []

    def transcribe(self, wav_bytes: bytes) -> str:
        self.calls.append(wav_bytes)
        return self.reply

    def close(self) -> None:
        return None


class _ScriptedAudioSource:
    def __init__(self, chunks: list[bytes], *, desc: str = "", warnings: list[str] | None = None) -> None:
        self._chunks = list(chunks)
        self._i = 0
        self.opened = False
        self.closed = False
        self.device_description = desc
        self.open_warnings = list(warnings or [])

    def open(self) -> None:
        self.opened = True

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes | None:
        if self._i >= len(self._chunks):
            return None
        chunk = self._chunks[self._i]
        self._i += 1
        return chunk

    def close(self) -> None:
        self.closed = True


def _wake_cfg(**overrides) -> WakeWordConfig:
    base = dict(
        enabled=True,
        energy_threshold=500.0,
        silence_sec=0.3,
        max_phrase_sec=2.0,
        cooldown_sec=0.0,
        auto_hide_sec=15.0,
        resume_delay_sec=0.4,
        min_speech_sec=0.1,
        preroll_sec=0.1,
    )
    base.update(overrides)
    return WakeWordConfig.from_dict(base)


class TestV071VersionAndConfig(unittest.TestCase):
    def test_version_example_input_device_and_changelog(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.19.0")
        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.19.0")
        wake = cfg.raw["wake_word"]
        self.assertIn("input_device", wake)
        self.assertEqual(wake["input_device"], "")
        self.assertTrue((PKG_ROOT / "CHANGELOG_v0.7.1.md").exists())

    def test_wake_config_input_device_parse_and_roundtrip(self) -> None:
        cfg = WakeWordConfig.from_dict({"input_device": "  USB Fake Mic  "})
        self.assertEqual(cfg.input_device, "USB Fake Mic")
        self.assertEqual(cfg.to_dict()["input_device"], "USB Fake Mic")

        default_cfg = WakeWordConfig.from_dict({})
        self.assertEqual(default_cfg.input_device, "")
        none_cfg = WakeWordConfig.from_dict({"input_device": None})
        self.assertEqual(none_cfg.input_device, "")

    def test_v070_config_without_input_device_merges_default(self) -> None:
        """v0.7.0 agent.json(input_device 키 없음)이 예시 기본값과 병합돼 ''로 읽힌다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            (cfg_dir / "agent.example.json").write_text(json.dumps(example, ensure_ascii=False), encoding="utf-8")
            (cfg_dir / "persona.aki.example.json").write_text(
                (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
            old_wake = dict(example["wake_word"])
            old_wake.pop("input_device", None)
            old_cfg = {
                "agent_name": "aki-agent",
                "version": "0.7.0",
                "wake_word": old_wake,
                "youtube": {"expected_channel_id": "UC0ddYeG_lC9uwZ_mRhClB-g"},
            }
            (cfg_dir / "agent.json").write_text(json.dumps(old_cfg, ensure_ascii=False), encoding="utf-8")
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.raw["wake_word"]["input_device"], "")
            self.assertEqual(load_tray_settings(cfg).wake_word_input_device, "")


class TestInputDeviceSelectionAndWarning(unittest.TestCase):
    def test_device_selection_save_restore_and_preserve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            for name in ("agent.example.json", "persona.aki.example.json"):
                (cfg_dir / name).write_text((PKG_ROOT / "config" / name).read_text(encoding="utf-8"), encoding="utf-8")

            cfg = load_config(base_dir=root)
            st = load_tray_settings(cfg)
            self.assertEqual(st.wake_word_input_device, "")

            updated = dataclasses.replace(st, wake_word_input_device="USB Fake Mic")
            save_tray_settings(root, updated)
            raw = json.loads((cfg_dir / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["wake_word"]["input_device"], "USB Fake Mic")
            self.assertIn("energy_threshold", raw["wake_word"])  # 나머지 wake_word 키 보존
            self.assertEqual(raw["youtube"]["default_privacy_status"], "private")

            restored = load_tray_settings(load_config(base_dir=root))
            self.assertEqual(restored.wake_word_input_device, "USB Fake Mic")

            # ''로 저장하면 '시스템 기본 사용'으로 되돌아간다
            save_tray_settings(root, dataclasses.replace(restored, wake_word_input_device=""))
            raw2 = json.loads((cfg_dir / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(raw2["wake_word"]["input_device"], "")

            # None(= 건드리지 않음) 저장은 기존 input_device 값을 지우지 않는다
            save_tray_settings(root, dataclasses.replace(restored, wake_word_input_device="USB Fake Mic"))
            save_tray_settings(root, dataclasses.replace(restored, wake_word_input_device=None))
            raw3 = json.loads((cfg_dir / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(raw3["wake_word"]["input_device"], "USB Fake Mic")

    def test_resolve_input_device_name_fallback_and_match(self) -> None:
        devices = [
            AudioInputDevice("Playback Mix (Fake Audio)", is_default=True),
            AudioInputDevice("USB Fake Mic"),
        ]
        # 비어 있으면 시스템 기본 장치
        name, fell_back = resolve_input_device_name("", devices)
        self.assertEqual(name, "Playback Mix (Fake Audio)")
        self.assertFalse(fell_back)

        # 지정 장치가 있으면 그 장치(대소문자 무시, 실제 표기는 목록 이름)
        name, fell_back = resolve_input_device_name("usb fake mic", devices)
        self.assertEqual(name, "USB Fake Mic")
        self.assertFalse(fell_back)

        # 지정 장치가 사라졌으면 시스템 기본으로 폴백
        name, fell_back = resolve_input_device_name("Unplugged Fake Mic", devices)
        self.assertEqual(name, "Playback Mix (Fake Audio)")
        self.assertTrue(fell_back)

        # is_default가 없으면 첫 장치를 기본으로 본다
        name, fell_back = resolve_input_device_name("Missing", [AudioInputDevice("Only Fake Mic")])
        self.assertEqual(name, "Only Fake Mic")
        self.assertTrue(fell_back)

        name, fell_back = resolve_input_device_name("Missing", [])
        self.assertEqual(name, "")
        self.assertTrue(fell_back)

    def test_playback_mix_warning_detection(self) -> None:
        for bad in (
            "Playback Mix (2- Fake Audio)",
            "playback mix",
            "STEREO MIX (Fake)",
            "What U Hear (Fake)",
            "Fake Loopback Device",
            "스테레오 믹스 (가짜)",
            "가짜 루프백",
        ):
            with self.subTest(bad=bad):
                self.assertTrue(is_loopback_device_name(bad))
                self.assertEqual(loopback_device_warning(bad), LOOPBACK_DEVICE_WARNING)
        for good in ("USB Fake Mic", "Microphone Array (Fake Audio)", "Normal Headset Mic", ""):
            with self.subTest(good=good):
                self.assertFalse(is_loopback_device_name(good))
                self.assertEqual(loopback_device_warning(good), "")

        loop_dev = AudioInputDevice("Playback Mix (Fake Audio)", is_default=True)
        mic_dev = AudioInputDevice("USB Fake Mic")
        self.assertIn("⚠ PC 소리 되돌림", format_device_display_label(loop_dev))
        self.assertIn("시스템 기본", format_device_display_label(loop_dev))
        self.assertEqual(format_device_display_label(mic_dev), "USB Fake Mic")
        self.assertEqual(DEFAULT_INPUT_DEVICE_LABEL, "시스템 기본 사용")
        self.assertIn("지금 연결 안 됨", format_missing_device_label("Gone Fake Mic"))

    def test_list_audio_input_devices_with_injected_raw_provider(self) -> None:
        class _RawDev:
            def __init__(self, desc: str, default: bool = False, null: bool = False) -> None:
                self._desc = desc
                self._default = default
                self._null = null

            def description(self) -> str:
                return self._desc

            def isDefault(self) -> bool:
                return self._default

            def isNull(self) -> bool:
                return self._null

        raw = [_RawDev("USB Fake Mic"), _RawDev("Playback Mix (Fake)", default=True), _RawDev("", null=True)]
        devices = list_audio_input_devices(provider=lambda: raw)
        self.assertEqual([d.name for d in devices], ["USB Fake Mic", "Playback Mix (Fake)"])
        self.assertTrue(devices[1].is_default)
        self.assertTrue(devices[1].is_loopback)
        self.assertFalse(devices[0].is_loopback)
        self.assertEqual(list_audio_input_devices(provider=lambda: (_ for _ in ()).throw(RuntimeError("boom"))), [])

    def test_find_audio_input_device_matches_description(self) -> None:
        class _RawDev:
            def __init__(self, desc: str) -> None:
                self._desc = desc

            def description(self) -> str:
                return self._desc

            def isNull(self) -> bool:
                return False

        a, b = _RawDev("USB Fake Mic"), _RawDev("Playback Mix (Fake)")
        self.assertIs(find_audio_input_device([a, b], "usb fake mic"), a)
        self.assertIsNone(find_audio_input_device([a, b], "Gone Fake Mic"))
        self.assertIsNone(find_audio_input_device([a, b], ""))


class TestLevelMeterAndDiagnosticFormatting(unittest.TestCase):
    def test_compute_level_percent_is_pure_and_bounded(self) -> None:
        self.assertEqual(compute_level_percent([0] * 100), 0)
        self.assertEqual(compute_level_percent(0.0), 0)
        self.assertEqual(compute_level_percent(-5), 0)
        self.assertEqual(compute_level_percent(10), 0)  # -70dB → 0%
        self.assertEqual(compute_level_percent(LEVEL_FULL_SCALE_RMS), 100)
        self.assertEqual(compute_level_percent(40000), 100)
        self.assertEqual(compute_level_percent(32767), 100)

        threshold_level = compute_level_percent(450.0)
        self.assertGreaterEqual(threshold_level, 35)
        self.assertLessEqual(threshold_level, 42)
        # 같은 입력이면 RMS 숫자든 샘플 목록이든 같은 값
        self.assertEqual(compute_level_percent([3000] * 160), compute_level_percent(3000.0))
        # 큰 소리일수록 높은 레벨(단조 증가)
        self.assertLess(compute_level_percent(100.0), compute_level_percent(1000.0))
        self.assertLess(compute_level_percent(1000.0), compute_level_percent(6000.0))
        self.assertLess(compute_level_percent(6000.0), compute_level_percent(20000.0))

        self.assertIn("거의 무음", level_percent_to_text(0))
        self.assertIn("작은 소리", level_percent_to_text(15))
        self.assertIn("소리 들어오는 중", level_percent_to_text(60))

    def test_recent_transcripts_last_three_and_placeholder(self) -> None:
        self.assertEqual(format_recent_transcripts([]), EMPTY_TRANSCRIPT_PLACEHOLDER)
        self.assertEqual(format_recent_transcripts(["", "   "]), EMPTY_TRANSCRIPT_PLACEHOLDER)
        self.assertEqual(format_recent_transcripts(["하나", "둘", "셋", "넷"]), "· 둘\n· 셋\n· 넷")
        self.assertEqual(MAX_RECENT_TRANSCRIPTS, 3)
        self.assertIn("무음", EMPTY_TRANSCRIPT_PLACEHOLDER)

    def test_format_input_diagnostics_running_and_stopped(self) -> None:
        stopped = format_input_diagnostics(0, "", [], running=False)
        self.assertIn("호출어 리스너가 꺼져 있어요", stopped)
        self.assertIn(EMPTY_TRANSCRIPT_PLACEHOLDER, stopped)

        running = format_input_diagnostics(
            42,
            "USB Fake Mic",
            ["아키야", "오늘 날씨 어때"],
            running=True,
            stt_name="speech_recognition",
        )
        self.assertIn("입력 레벨: 42%", running)
        self.assertIn("사용 중인 입력 장치: USB Fake Mic", running)
        self.assertIn("· 아키야", running)
        self.assertIn("· 오늘 날씨 어때", running)
        self.assertIn("STT: speech_recognition", running)

        no_recent = format_input_diagnostics(0, "USB Fake Mic", [], running=True)
        self.assertIn(EMPTY_TRANSCRIPT_PLACEHOLDER, no_recent)

    def test_format_wake_test_notice(self) -> None:
        no_listener = format_wake_test_notice(False)
        self.assertIn("질문 듣기는 비활성", no_listener)
        with_dev = format_wake_test_notice(True, "USB Fake Mic")
        self.assertIn("듣는 중", with_dev)
        self.assertIn("USB Fake Mic", with_dev)
        self.assertIn("듣는 중", format_wake_test_notice(True))


class TestListenerDeviceDiagnostics(unittest.TestCase):
    def test_listener_passes_configured_device_name_to_audio_factory(self) -> None:
        captured: list[str] = []

        class _IdleSource:
            def open(self) -> None:
                return None

            def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes | None:
                return None

            def close(self) -> None:
                return None

        def fake_make(device_name: str = ""):
            captured.append(device_name)
            return _IdleSource()

        cfg = _wake_cfg(input_device="USB Fake Mic")
        with mock.patch("aki_agent.wake_word.make_audio_source", side_effect=fake_make):
            listener = WakeWordListener(cfg, on_result=lambda t, p: None, stt_backend=_FakeSTT(""))
            ok, _msg = listener.start()
            self.assertTrue(ok)
            self.assertTrue(_wait_until(lambda: not listener.is_running))
        self.assertEqual(captured, ["USB Fake Mic"])

        # 기본값('')이면 빈 이름을 그대로 넘겨 Qt가 시스템 기본 입력 장치를 열게 한다
        captured.clear()
        cfg_default = _wake_cfg(input_device="")
        with mock.patch("aki_agent.wake_word.make_audio_source", side_effect=fake_make):
            listener2 = WakeWordListener(cfg_default, on_result=lambda t, p: None, stt_backend=_FakeSTT(""))
            listener2.start()
            self.assertTrue(_wait_until(lambda: not listener2.is_running))
        self.assertEqual(captured, [""])

    def test_listener_fallback_warning_active_device_and_diagnostics(self) -> None:
        cfg = _wake_cfg(
            energy_threshold=500,
            silence_sec=0.3,
            max_phrase_sec=2.0,
            input_device="Gone Fake Mic",
        )
        warning = "[WARN] 지정한 마이크 입력 장치 'Gone Fake Mic'를 찾을 수 없어요(USB 분리 또는 이름 변경). 시스템 기본 입력 장치로 대신 엽니다."
        chunks = (
            [_pcm_chunk(0, 1600) for _ in range(2)]
            + [_pcm_chunk(3000, 1600) for _ in range(3)]
            + [_pcm_chunk(0, 1600) for _ in range(4)]
        )
        audio = _ScriptedAudioSource(chunks, desc="Playback Mix (Fake Default)", warnings=[warning])
        errors: list[str] = []
        results: list[tuple[str, str | None]] = []
        listener = WakeWordListener(
            cfg,
            on_result=lambda text, phrase: results.append((text, phrase)),
            stt_backend=_FakeSTT("아키야"),
            audio_factory=lambda: audio,
            on_error=errors.append,
        )
        ok, _ = listener.start()
        self.assertTrue(ok)
        self.assertTrue(_wait_until(lambda: not listener.is_running))

        self.assertEqual(results, [("아키야", "아키야")])
        self.assertTrue(errors and "[WARN]" in errors[0] and "Gone Fake Mic" in errors[0])
        self.assertIn(warning, listener.open_warnings)
        self.assertEqual(listener.active_device_name, "Playback Mix (Fake Default)")

        diag = listener.diagnostics()
        self.assertEqual(diag["active_device"], "Playback Mix (Fake Default)")
        self.assertEqual(diag["requested_device"], "Gone Fake Mic")
        self.assertEqual(diag["recent"], ["아키야"])
        self.assertEqual(diag["stt"], "fake_stt")
        self.assertEqual(diag["phrase_hits"], 1)
        self.assertFalse(diag["running"])
        self.assertEqual(diag["level"], 0)  # 스트림 종료 후 레벨은 0으로 돌아온다

        # 레벨 갱신 헬퍼(청크 → RMS → %)
        listener._note_chunk_level(_pcm_chunk(3000, 1600))
        self.assertEqual(listener.last_level_percent, compute_level_percent(3000.0))
        self.assertGreater(listener.last_level_percent, 0)

        # 최근 들린 문장은 마지막 3건만 유지하고, 빈 인식은 무음 안내로 바꾼다
        listener._record_recent_transcript("하나")
        listener._record_recent_transcript("둘")
        listener._record_recent_transcript("")
        listener._record_recent_transcript("셋")
        self.assertEqual(len(listener.recent_transcripts), MAX_RECENT_TRANSCRIPTS)
        self.assertEqual(listener.recent_transcripts, ["둘", EMPTY_TRANSCRIPT_PLACEHOLDER, "셋"])


class TestQtAudioSourceDeviceFallback(unittest.TestCase):
    def _open_with_fake_qt(self, devices: list, default_device) -> tuple[QtAudioSource, list]:
        opened: list = []

        class _FakeFormat:
            class SampleFormat:
                Int16 = 1

            def setSampleRate(self, v) -> None:  # noqa: N802
                return None

            def setChannelCount(self, v) -> None:  # noqa: N802
                return None

            def setSampleFormat(self, v) -> None:  # noqa: N802
                return None

        class _FakeIO:
            def read(self, n: int) -> bytes:
                return b""

        class _FakeSource:
            def __init__(self, device, fmt) -> None:
                self.device = device

            def setBufferSize(self, n: int) -> None:
                return None

            def start(self):
                opened.append(self.device)
                return _FakeIO()

            def stop(self) -> None:
                return None

        class _FakeMediaDevices:
            @staticmethod
            def audioInputs():
                return list(devices)

            @staticmethod
            def defaultAudioInput():
                return default_device

        class _FakeEventLoop:
            class ProcessEventsFlag:
                AllEvents = 0

            def processEvents(self, *args) -> None:
                return None

        fake_core = types.ModuleType("PySide6.QtCore")
        fake_core.QEventLoop = _FakeEventLoop
        fake_mm = types.ModuleType("PySide6.QtMultimedia")
        fake_mm.QAudioFormat = _FakeFormat
        fake_mm.QAudioSource = _FakeSource
        fake_mm.QMediaDevices = _FakeMediaDevices

        with mock.patch.dict(sys.modules, {"PySide6.QtCore": fake_core, "PySide6.QtMultimedia": fake_mm}):
            src = QtAudioSource(device_name=self._pending_device_name)
            src.open()
        return src, opened

    @staticmethod
    def _fake_device(desc: str, default: bool = False, null: bool = False):
        class _Dev:
            def description(self) -> str:
                return desc

            def isDefault(self) -> bool:  # noqa: N802
                return default

            def isNull(self) -> bool:  # noqa: N802
                return null

            def isFormatSupported(self, fmt) -> bool:  # noqa: N802
                return True

        return _Dev()

    def test_specified_device_is_opened_when_present(self) -> None:
        mic = self._fake_device("USB Fake Mic")
        default = self._fake_device("Playback Mix (Fake)", default=True)
        self._pending_device_name = "USB Fake Mic"
        src, opened = self._open_with_fake_qt([default, mic], default)
        self.assertEqual(src.device_description, "USB Fake Mic")
        self.assertEqual(src.open_warnings, [])
        self.assertEqual([d.description() for d in opened], ["USB Fake Mic"])
        src.close()

    def test_missing_device_warns_and_falls_back_to_default(self) -> None:
        default = self._fake_device("USB Default Fake Mic", default=True)
        self._pending_device_name = "Gone Fake Mic"
        src, opened = self._open_with_fake_qt([default], default)
        self.assertEqual(src.device_description, "USB Default Fake Mic")
        self.assertEqual(len(src.open_warnings), 1)
        self.assertIn("[WARN]", src.open_warnings[0])
        self.assertIn("Gone Fake Mic", src.open_warnings[0])
        self.assertEqual([d.description() for d in opened], ["USB Default Fake Mic"])
        src.close()

    def test_missing_default_device_raises_safe_audio_error(self) -> None:
        null_dev = self._fake_device("", null=True)
        self._pending_device_name = "Gone Fake Mic"
        with self.assertRaises(AudioCaptureError):
            self._open_with_fake_qt([], null_dev)


class TestEnvCheckAndTrayTooltip(unittest.TestCase):
    def test_env_check_shows_active_device_and_loopback_warning(self) -> None:
        cfg = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        find_spec = lambda n: object() if n == "speech_recognition" else None  # noqa: E731
        devices = [
            AudioInputDevice("Playback Mix (Fake Default)", is_default=True),
            AudioInputDevice("USB Fake Mic"),
        ]

        # 기본 장치가 Playback Mix → 경고 + [WARN]
        ok_loop, msg_loop = check_wake_word(
            cfg,
            find_spec=find_spec,
            audio_probe=lambda: (True, "마이크 2개"),
            device_probe=lambda: devices,
        )
        self.assertFalse(ok_loop)
        self.assertIn("오디오 입력: 마이크 2개 → 사용 중: Playback Mix (Fake Default)", msg_loop)
        self.assertIn(LOOPBACK_DEVICE_WARNING, msg_loop)

        # 실제 마이크 선택 → 정상
        sel_cfg = json.loads(json.dumps(cfg))
        sel_cfg["wake_word"]["input_device"] = "USB Fake Mic"
        ok_sel, msg_sel = check_wake_word(
            sel_cfg,
            find_spec=find_spec,
            audio_probe=lambda: (True, "마이크 2개"),
            device_probe=lambda: devices,
        )
        self.assertTrue(ok_sel)
        self.assertIn("→ 사용 중: USB Fake Mic", msg_sel)
        self.assertNotIn("PC 소리를 다시 받는", msg_sel)

        # 지정 장치가 사라졌으면 기본 장치로 폴백 안내
        gone_cfg = json.loads(json.dumps(cfg))
        gone_cfg["wake_word"]["input_device"] = "Gone Fake Mic"
        ok_gone, msg_gone = check_wake_word(
            gone_cfg,
            find_spec=find_spec,
            audio_probe=lambda: (True, "마이크 2개"),
            device_probe=lambda: [AudioInputDevice("USB Real Fake Mic", is_default=True), AudioInputDevice("Other Mic")],
        )
        self.assertTrue(ok_gone)
        self.assertIn("→ 사용 중: USB Real Fake Mic", msg_gone)
        self.assertIn("폴백", msg_gone)

        # 장치 목록 조회가 비어도 지정 이름이 있으면 사용 중 이름을 보여 준다
        ok_req, msg_req = check_wake_word(
            sel_cfg,
            find_spec=find_spec,
            audio_probe=lambda: (True, "마이크 1개 (USB Fake Mic)"),
            device_probe=lambda: [],
        )
        self.assertTrue(ok_req)
        self.assertIn("→ 사용 중: USB Fake Mic", msg_req)

    def test_tray_tooltip_and_device_info_show_loopback_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            for name in ("agent.example.json", "persona.aki.example.json"):
                (cfg_dir / name).write_text((PKG_ROOT / "config" / name).read_text(encoding="utf-8"), encoding="utf-8")
            cfg = json.loads((cfg_dir / "agent.example.json").read_text(encoding="utf-8"))
            cfg["wake_word"]["input_device"] = "Playback Mix (Fake Audio)"
            (cfg_dir / "agent.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

            ctrl = TrayController(base_dir=root)
            tip = ctrl.tooltip_text()
            self.assertIn("입력 장치: Playback Mix (Fake Audio)", tip)
            self.assertIn(LOOPBACK_DEVICE_WARNING, tip)

            devices = [
                AudioInputDevice("Playback Mix (Fake Audio)", is_default=True),
                AudioInputDevice("USB Fake Mic"),
            ]
            info = ctrl.wake_input_device_info(devices)
            self.assertEqual(info["effective"], "Playback Mix (Fake Audio)")
            self.assertEqual(info["warning"], LOOPBACK_DEVICE_WARNING)

            # 지정한 장치가 목록에 없으면 기본 장치로 폴백한다는 정보를 돌려준다
            ctrl.cfg.raw["wake_word"]["input_device"] = "Gone Fake Mic"
            info2 = ctrl.wake_input_device_info([AudioInputDevice("USB Fake Mic", is_default=True)])
            self.assertEqual(info2["effective"], "USB Fake Mic")
            self.assertEqual(info2["fell_back"], True)
            self.assertEqual(info2["warning"], "")
            with mock.patch(
                "aki_agent.tray_app.list_audio_input_devices",
                return_value=[AudioInputDevice("USB Fake Mic", is_default=True)],
            ):
                tip2 = ctrl.tooltip_text()
            self.assertIn("'Gone Fake Mic' 없음 → 시스템 기본 'USB Fake Mic' 사용", tip2)


if __name__ == "__main__":
    unittest.main()
