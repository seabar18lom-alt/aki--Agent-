"""v0.7.0 '아키야' 호출어(웨이크 워드) + 미니 팝업 + 연속 음성 대화 단위 테스트."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import struct
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aki_agent
import check_env
from aki_agent.config import load_config
from aki_agent.env_check import check_wake_word, format_env_report
from aki_agent.tray_app import (
    TrayController,
    TraySettings,
    load_tray_settings,
    save_tray_settings,
    save_wake_word_enabled,
)
from aki_agent.wake_word import (
    AudioCaptureError,
    DEFAULT_ACK_PHRASES,
    DEFAULT_WAKE_PHRASES,
    FasterWhisperBackend,
    SAMPLE_RATE,
    SpeechRecognitionBackend,
    VoiceActivitySegmenter,
    WAKE_STATE_LABELS,
    WakeConversation,
    WakeState,
    WakeWordConfig,
    WakeWordListener,
    build_stt_backend,
    encode_wav_pcm16,
    find_wake_phrase,
    normalize_text,
    pcm16_bytes_to_samples,
    resolve_stt_backend,
    rms_energy,
    strip_leading_wake_phrase,
    wake_config_from_agent,
)

PKG_ROOT = Path(__file__).resolve().parent.parent


def _pcm_chunk(amplitude: int, samples: int = 1600) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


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
    """미리 준비한 PCM 청크를 순서대로 돌려주고, 끝나면 None으로 스트림 종료를 알린다."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self._i = 0
        self.opened = False
        self.closed = False
        self.reads = 0

    def open(self) -> None:
        self.opened = True

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes | None:
        self.reads += 1
        if self._i >= len(self._chunks):
            return None
        chunk = self._chunks[self._i]
        self._i += 1
        return chunk

    def close(self) -> None:
        self.closed = True


class _FailingAudioSource:
    def open(self) -> None:
        raise AudioCaptureError("마이크 입력 장치를 찾지 못했어요.")

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes | None:
        return None

    def close(self) -> None:
        return None


class _ManualTimer:
    def __init__(self, delay: float, fn) -> None:
        self.delay = delay
        self.fn = fn
        self.cancelled = False
        self.fired = False

    def fire(self) -> None:
        if not self.cancelled and not self.fired:
            self.fired = True
            self.fn()

    def cancel(self) -> None:
        self.cancelled = True


class _ManualTimerFactory:
    def __init__(self) -> None:
        self.timers: list[_ManualTimer] = []

    def __call__(self, delay: float, fn) -> _ManualTimer:
        timer = _ManualTimer(delay, fn)
        self.timers.append(timer)
        return timer

    @property
    def active(self) -> list[_ManualTimer]:
        return [t for t in self.timers if not t.cancelled and not t.fired]

    @property
    def last(self) -> _ManualTimer:
        return self.timers[-1]


class _FakeListener:
    def __init__(self) -> None:
        self.paused = False
        self.pause_calls = 0
        self.resume_calls: list[float | None] = []
        self.events: list[object] = []

    @property
    def is_paused(self) -> bool:
        return self.paused

    def pause(self) -> None:
        self.paused = True
        self.pause_calls += 1
        self.events.append("pause")

    def resume(self, delay_sec: float | None = None) -> None:
        self.resume_calls.append(delay_sec)
        self.events.append(("resume", delay_sec))
        self.paused = False


def _conversation_cfg(**overrides) -> WakeWordConfig:
    base = dict(
        enabled=True,
        phrases=list(DEFAULT_WAKE_PHRASES),
        ack_phrases=list(DEFAULT_ACK_PHRASES),
        energy_threshold=500.0,
        silence_sec=0.3,
        max_phrase_sec=4.0,
        cooldown_sec=0.0,
        auto_hide_sec=15.0,
        resume_delay_sec=0.4,
        min_speech_sec=0.1,
        preroll_sec=0.1,
    )
    base.update(overrides)
    return WakeWordConfig.from_dict(base)


def _wait_until(pred, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


# ---------------------------------------------------------------------------
# 1. 버전·기본 설정·패키징 계약
# ---------------------------------------------------------------------------


class TestV070VersionAndDefaults(unittest.TestCase):
    def test_version_example_defaults_and_packaging_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.15.3")
        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.15.3")
        wake = cfg.raw["wake_word"]
        self.assertTrue(wake["enabled"])
        self.assertEqual(wake["stt_backend"], "auto")
        self.assertEqual(wake["auto_hide_sec"], 15.0)
        for phrase in ("아키야", "아키아", "아기야", "악기야", "아키", "aki"):
            self.assertIn(phrase, wake["phrases"])
        self.assertEqual(len(wake["ack_phrases"]), 3)
        self.assertGreaterEqual(wake["resume_delay_sec"], 0.3)
        for key in ("energy_threshold", "silence_sec", "max_phrase_sec", "cooldown_sec"):
            self.assertIn(key, wake)

        wcfg = wake_config_from_agent(cfg)
        self.assertEqual(wcfg.to_dict()["phrases"], wake["phrases"])
        self.assertEqual(wcfg.auto_hide_sec, 15.0)

        self.assertTrue((PKG_ROOT / "CHANGELOG_v0.7.0.md").exists())
        self.assertTrue((PKG_ROOT / "assets" / "aki_avatar.png").exists())
        req_text = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("SpeechRecognition", req_text)
        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        for token in ("aki_agent.wake_word", "aki_agent.wake_popup", "PySide6.QtMultimedia", "speech_recognition"):
            self.assertIn(token, spec_text)

    def test_wake_config_from_dict_handles_bad_values_without_crashing(self) -> None:
        cfg = WakeWordConfig.from_dict(None)
        self.assertEqual(cfg.phrases, list(DEFAULT_WAKE_PHRASES))
        self.assertEqual(cfg.stt_backend, "auto")

        cfg2 = WakeWordConfig.from_dict(
            {
                "enabled": "false",
                "phrases": "헤이 아키, 아키야 ,",
                "stt_backend": "weird-backend",
                "energy_threshold": "not-a-number",
                "silence_sec": -5,
                "max_phrase_sec": 0.1,
                "auto_hide_sec": 0,
                "ack_phrases": ["왜 불렀어?"],
                "cooldown_sec": 0,
            }
        )
        self.assertFalse(cfg2.enabled)
        self.assertEqual(cfg2.phrases, ["헤이 아키", "아키야"])
        self.assertEqual(cfg2.stt_backend, "auto")
        self.assertEqual(cfg2.energy_threshold, 450.0)
        self.assertEqual(cfg2.silence_sec, 0.7)
        self.assertGreaterEqual(cfg2.max_phrase_sec, cfg2.silence_sec)
        self.assertEqual(cfg2.auto_hide_sec, 15.0)
        self.assertEqual(cfg2.ack_phrases, ["왜 불렀어?"])
        self.assertEqual(cfg2.cooldown_sec, 0.0)

        cfg3 = WakeWordConfig.from_dict({"stt_backend": "faster-whisper"})
        self.assertEqual(cfg3.stt_backend, "faster_whisper")

        cfg4 = wake_config_from_agent({})
        self.assertEqual(cfg4.enabled, True)


# ---------------------------------------------------------------------------
# 2. 호출어 매칭
# ---------------------------------------------------------------------------


class TestWakePhraseMatching(unittest.TestCase):
    def test_exact_space_typo_and_particle_variants_match(self) -> None:
        self.assertEqual(find_wake_phrase("아키야"), "아키야")
        self.assertEqual(find_wake_phrase("  아키야!  "), "아키야")
        self.assertEqual(find_wake_phrase("아키야, 오늘 날씨 어때?"), "아키야")
        self.assertEqual(find_wake_phrase("아 키 야"), "아키야")
        self.assertEqual(find_wake_phrase("아기야 불렀어?"), "아기야")
        self.assertEqual(find_wake_phrase("아키아 뭐해"), "아키아")
        self.assertEqual(find_wake_phrase("악기야!"), "악기야")
        self.assertEqual(find_wake_phrase("아키!"), "아키")
        self.assertEqual(find_wake_phrase("아키가 왔네"), "아키")
        self.assertEqual(find_wake_phrase("AKI, hello"), "aki")
        self.assertEqual(find_wake_phrase("저기 아키야 불렀어"), "아키야")

    def test_unrelated_sentences_are_rejected(self) -> None:
        for text in (
            "오늘 날씨 어때?",
            "아키텍처가 정말 멋있어",
            "음악이 좋아요",
            "밥 먹었어?",
            "",
            "   ",
            "music is nice",
        ):
            self.assertIsNone(find_wake_phrase(text), msg=repr(text))

    def test_strip_leading_wake_phrase(self) -> None:
        self.assertEqual(strip_leading_wake_phrase("아키야"), (True, ""))
        self.assertEqual(strip_leading_wake_phrase("아키야 오늘 뭐 해?"), (True, "오늘 뭐 해?"))
        self.assertEqual(strip_leading_wake_phrase("아 키 야 지금 몇 시야"), (True, "지금 몇 시야"))
        self.assertEqual(strip_leading_wake_phrase("오늘 뭐 해?"), (False, "오늘 뭐 해?"))
        self.assertEqual(strip_leading_wake_phrase("아키텍처 설명해줘"), (False, "아키텍처 설명해줘"))

    def test_normalize_text(self) -> None:
        self.assertEqual(normalize_text("  Aki야!!  "), "aki야")
        self.assertEqual(normalize_text("아키야,\t오늘?"), "아키야 오늘")


# ---------------------------------------------------------------------------
# 3. STT 백엔드 선택·미설치 안전 처리
# ---------------------------------------------------------------------------


class TestSTTBackendResolution(unittest.TestCase):
    def test_auto_prefers_light_speech_recognition_and_falls_back(self) -> None:
        both = lambda name: object() if name in ("speech_recognition", "faster_whisper") else None
        name, msg = resolve_stt_backend("auto", find_spec=both)
        self.assertEqual(name, "speech_recognition")
        self.assertIn("speech_recognition", msg)

        only_fw = lambda name: object() if name == "faster_whisper" else None
        name2, _ = resolve_stt_backend("auto", find_spec=only_fw)
        self.assertEqual(name2, "faster_whisper")

        none_finder = lambda name: None
        name3, msg3 = resolve_stt_backend("auto", find_spec=none_finder)
        self.assertIsNone(name3)
        self.assertIn("[WARN]", msg3)
        self.assertIn("SpeechRecognition", msg3)

    def test_requested_backend_missing_or_unknown_is_safe(self) -> None:
        name, msg = resolve_stt_backend("speech_recognition", find_spec=lambda n: None)
        self.assertIsNone(name)
        self.assertIn("[WARN]", msg)
        self.assertIn("speech_recognition", msg)
        self.assertIn("설치되어 있지 않", msg)

        name2, msg2 = resolve_stt_backend("nonsense", find_spec=lambda n: object())
        self.assertIsNone(name2)
        self.assertIn("[WARN]", msg2)

        cfg = _conversation_cfg(stt_backend="speech_recognition")
        backend, status = build_stt_backend(cfg, find_spec=lambda n: None)
        self.assertIsNone(backend)
        self.assertIn("[WARN]", status)

        def _boom(name, cfg_):
            raise RuntimeError("init fail")

        backend2, status2 = build_stt_backend(
            cfg, find_spec=lambda n: object(), backend_factory=_boom
        )
        self.assertIsNone(backend2)
        self.assertIn("초기화 실패", status2)

    def test_listener_start_without_backend_is_graceful(self) -> None:
        cfg = _conversation_cfg()
        listener = WakeWordListener(cfg, on_result=lambda t, p: None, stt_backend=None, stt_status="[WARN] STT 없음")
        ok, msg = listener.start()
        self.assertFalse(ok)
        self.assertIn("[WARN]", msg)
        self.assertFalse(listener.is_running)

    def test_speech_recognition_and_faster_whisper_backends_with_injected_fakes(self) -> None:
        seen: list[tuple[bytes, str]] = []

        def fake_recognize(wav_bytes: bytes, lang: str) -> str:
            seen.append((wav_bytes, lang))
            return " 아키야 "

        sr_backend = SpeechRecognitionBackend(language="ko-KR", recognize=fake_recognize)
        wav = encode_wav_pcm16([100, -100, 200, -200], sample_rate=SAMPLE_RATE)
        self.assertEqual(sr_backend.transcribe(wav), "아키야")
        self.assertEqual(seen[0][0][:4], b"RIFF")
        self.assertEqual(seen[0][1], "ko-KR")

        class _FakeWhisperModel:
            def __init__(self) -> None:
                self.seen_path = None

            def transcribe(self, path, **kwargs):
                self.seen_path = path
                self.kwargs = kwargs
                with open(path, "rb") as fh:
                    self.exists_during = fh.read(4) == b"RIFF"
                return [SimpleNamespace(text=" 아키야 "), SimpleNamespace(text="불렀어 ")], None

        model = _FakeWhisperModel()
        fw = FasterWhisperBackend(model_size="small", language="ko", model=model)
        self.assertEqual(fw.transcribe(wav), "아키야 불렀어")
        self.assertTrue(model.exists_during)
        self.assertFalse(Path(model.seen_path).exists())
        self.assertEqual(model.kwargs.get("language"), "ko")

    def test_pcm_and_wav_helpers(self) -> None:
        samples = [0, 100, -100, 32767, -32768]
        raw = struct.pack("<5h", *samples)
        self.assertEqual(pcm16_bytes_to_samples(raw), samples)
        self.assertEqual(pcm16_bytes_to_samples(raw + b"\x00"), samples)  # 홀수 바이트 무시
        self.assertAlmostEqual(rms_energy([3, 4]), (12.5 ** 0.5))
        self.assertEqual(rms_energy([]), 0.0)
        wav = encode_wav_pcm16(samples)
        with wave.open(io.BytesIO(wav), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), SAMPLE_RATE)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getnframes(), len(samples))


# ---------------------------------------------------------------------------
# 4. VAD + 리스너 (무음 STT 미호출, 에코 방지 pause/resume, 쿨다운)
# ---------------------------------------------------------------------------


class TestVADAndListener(unittest.TestCase):
    def test_segmenter_drops_silence_and_short_clicks_and_captures_speech(self) -> None:
        cfg = _conversation_cfg(energy_threshold=500, silence_sec=0.3, max_phrase_sec=1.0, min_speech_sec=0.1, preroll_sec=0.1)
        seg = VoiceActivitySegmenter(cfg, sample_rate=SAMPLE_RATE)
        silence = [0] * 1600
        loud = [3000] * 1600

        for _ in range(10):
            self.assertEqual(seg.feed(silence), [])
        # 짧은 클릭(0.1초) 한 번은 최소 발화 시간(0.1초)에서 걸러질 수 있으므로 0.05초짜리로 확인
        short = [3000] * 800
        out_short = seg.feed(short)
        for _ in range(5):
            out_short += seg.feed([0] * 1600)
        self.assertEqual(out_short, [])

        seg.reset()
        segments: list[list[int]] = []
        for _ in range(2):
            segments += seg.feed(loud)
        for _ in range(4):
            segments += seg.feed(silence)
        self.assertEqual(len(segments), 1)
        self.assertGreaterEqual(len(segments[0]), 3200)

        # max_phrase_sec 상한: 계속 말해도 1.0초에서 끊어 반환
        seg.reset()
        cuts = []
        for _ in range(12):
            cuts += seg.feed(loud)
        self.assertEqual(len(cuts), 1)
        self.assertLessEqual(len(cuts[0]) / SAMPLE_RATE, 1.1)

    def test_listener_does_not_call_stt_on_silence_and_detects_phrase(self) -> None:
        cfg = _conversation_cfg(energy_threshold=500, silence_sec=0.3, max_phrase_sec=2.0, cooldown_sec=0.0)
        stt = _FakeSTT("아키야")
        results: list[tuple[str, str | None]] = []
        silent_chunks = [_pcm_chunk(0, 1600) for _ in range(30)]
        audio = _ScriptedAudioSource(silent_chunks)
        listener = WakeWordListener(
            cfg,
            on_result=lambda text, phrase: results.append((text, phrase)),
            stt_backend=stt,
            audio_factory=lambda: audio,
        )
        ok, _msg = listener.start()
        self.assertTrue(ok)
        self.assertTrue(_wait_until(lambda: not listener.is_running))
        self.assertEqual(stt.calls, [])
        self.assertEqual(results, [])
        self.assertTrue(audio.opened and audio.closed)

        # 말소리 → STT 1회 호출 → 호출어 감지
        stt2 = _FakeSTT("아키야 불렀어?")
        results2: list[tuple[str, str | None]] = []
        chunks = (
            [_pcm_chunk(0, 1600) for _ in range(3)]
            + [_pcm_chunk(3000, 1600) for _ in range(3)]
            + [_pcm_chunk(0, 1600) for _ in range(4)]
        )
        listener2 = WakeWordListener(
            cfg,
            on_result=lambda text, phrase: results2.append((text, phrase)),
            stt_backend=stt2,
            audio_factory=lambda: _ScriptedAudioSource(chunks),
        )
        ok2, _ = listener2.start()
        self.assertTrue(ok2)
        self.assertTrue(_wait_until(lambda: not listener2.is_running))
        self.assertEqual(len(stt2.calls), 1)
        self.assertEqual(results2, [("아키야 불렀어?", "아키야")])
        self.assertEqual(listener2.phrase_hits, 1)
        self.assertEqual(listener2.transcribe_calls, 1)
        # STT로 넘어간 오디오는 16kHz mono 16bit WAV
        with wave.open(io.BytesIO(stt2.calls[0]), "rb") as wf:
            self.assertEqual(wf.getframerate(), SAMPLE_RATE)
            self.assertEqual(wf.getnchannels(), 1)

    def test_listener_cooldown_skips_retrigger_chunks(self) -> None:
        cfg = _conversation_cfg(energy_threshold=500, silence_sec=0.2, max_phrase_sec=2.0, cooldown_sec=5.0)
        stt = _FakeSTT("아키야")
        results: list[str] = []
        phrase = [_pcm_chunk(3000, 1600) for _ in range(2)] + [_pcm_chunk(0, 1600) for _ in range(3)]
        chunks = phrase + phrase
        listener = WakeWordListener(
            cfg,
            on_result=lambda text, phrase_: results.append(text),
            stt_backend=stt,
            audio_factory=lambda: _ScriptedAudioSource(chunks),
            clock=lambda: 100.0,
        )
        listener.start()
        self.assertTrue(_wait_until(lambda: not listener.is_running))
        self.assertEqual(listener.phrase_hits, 1)
        self.assertEqual(len(stt.calls), 1)
        self.assertEqual(len(results), 1)

    def test_pause_resume_echo_prevention_contract(self) -> None:
        cfg = _conversation_cfg(resume_delay_sec=0.4)
        timers = _ManualTimerFactory()
        stt = _FakeSTT("아키야")
        results: list[str] = []
        listener = WakeWordListener(
            cfg,
            on_result=lambda text, phrase: results.append(text),
            stt_backend=stt,
            audio_factory=lambda: _ScriptedAudioSource([]),
            timer_factory=timers,
        )
        # pause() 중에는 전사/콜백이 일어나지 않는다 (자기 목소리 에코 차단)
        listener.pause()
        self.assertTrue(listener.is_paused)
        listener._process_segment([3000] * 1600)
        self.assertEqual(stt.calls, [])
        self.assertEqual(results, [])

        # 재개는 지연 타이머(기본 0.4초)가 끝나야 풀린다
        listener.resume()
        self.assertEqual(len(timers.timers), 1)
        self.assertAlmostEqual(timers.last.delay, 0.4)
        self.assertTrue(listener.is_paused)
        timers.last.fire()
        self.assertFalse(listener.is_paused)

        # pause()가 대기 중인 재개 타이머를 취소한다
        listener.resume()
        pending = timers.last
        listener.pause()
        self.assertTrue(pending.cancelled)
        pending.fire()
        self.assertTrue(listener.is_paused)

        # 즉시 재개(delay=0)는 타이머 없이 바로 풀린다
        listener.resume(0.0)
        self.assertFalse(listener.is_paused)

    def test_listener_audio_open_failure_reports_warning_without_crash(self) -> None:
        # v1.4.0: 워치독이 기본 켜짐이라 영구 실패 마이크는 계속 재시작한다.
        # 이 단위 테스트는 "워치독 없이 한 번 실패하면 경고 후 종료"하는 기존 계약만 검증한다.
        cfg = _conversation_cfg(watchdog_enabled=False)
        errors: list[str] = []
        listener = WakeWordListener(
            cfg,
            on_result=lambda t, p: None,
            stt_backend=_FakeSTT(),
            audio_factory=_FailingAudioSource,
            on_error=errors.append,
        )
        ok, _ = listener.start()
        self.assertTrue(ok)
        self.assertTrue(_wait_until(lambda: bool(errors)))
        self.assertIn("[WARN]", errors[0])
        self.assertIn("마이크", errors[0])
        self.assertTrue(_wait_until(lambda: not listener.is_running))


# ---------------------------------------------------------------------------
# 5. 상태 머신 (대기 → 호출 → 응답 → 질문 → 자동 숨김 → 대기 / 핀 고정)
# ---------------------------------------------------------------------------


class TestWakeConversationStateMachine(unittest.TestCase):
    def _make_conv(self, **cfg_overrides):
        cfg = _conversation_cfg(**cfg_overrides)
        listener = _FakeListener()
        timers = _ManualTimerFactory()
        events: list[tuple] = []
        spoken: list[str] = []
        thought: list[str] = []
        echo_checks: list[bool] = []

        def speak_fn(text: str) -> None:
            spoken.append(text)
            # TTS 재생 시점에는 반드시 리스너가 pause 상태여야 한다
            echo_checks.append(listener.is_paused)
            events.append(("speak", text))

        def think_fn(text: str) -> str:
            thought.append(text)
            events.append(("think", text))
            return f"대답: {text}"

        conv = WakeConversation(
            cfg,
            speak_fn=speak_fn,
            think_fn=think_fn,
            listener=listener,
            stop_speaking_fn=lambda: events.append(("stop_audio",)),
            on_show=lambda: events.append(("show",)),
            on_hide=lambda: events.append(("hide",)),
            on_state=lambda state, label: events.append(("state", state, label)),
            on_user_text=lambda text: events.append(("user", text)),
            on_assistant_text=lambda text: events.append(("assistant", text)),
            on_notice=lambda text: events.append(("notice", text)),
            on_error=lambda text: events.append(("error", text)),
            task_runner=lambda fn: fn(),  # 동기 실행으로 결정적 검증
            timer_factory=timers,
        )
        return conv, listener, timers, events, spoken, thought, echo_checks

    def test_full_flow_idle_wake_ack_question_reply_autohide(self) -> None:
        conv, listener, timers, events, spoken, thought, echo_checks = self._make_conv()
        self.assertEqual(conv.state, WakeState.IDLE)
        self.assertFalse(conv.visible)
        self.assertEqual(WAKE_STATE_LABELS["listening"], "듣는 중")

        # 1) 호출어 없는 문장은 대기 중 무시
        self.assertFalse(conv.handle_speech("오늘 날씨 어때?", None))
        self.assertFalse(conv.visible)

        # 2) '아키야' 호출 → 팝업 + 응답 멘트 + 듣는 중
        self.assertTrue(conv.handle_speech("아키야", "아키야"))
        self.assertTrue(conv.visible)
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertEqual(spoken, ["응, 불렀어?"])
        self.assertEqual(echo_checks, [True])  # 재생 중 리스너 pause 확인
        self.assertIn("pause", listener.events)
        self.assertIn(("resume", None), listener.events)  # 재생 후 0.4초 지연 재개 요청
        self.assertEqual(len(timers.active), 1)
        self.assertAlmostEqual(timers.active[0].delay, 15.0)
        self.assertIn(("show",), events)
        # v0.7.3: ack 응답 멘트는 음성으로만 말하고 말풍선(on_assistant_text)에는 띄우지 않는다.
        self.assertNotIn(("assistant", "응, 불렀어?"), events)
        self.assertIn(("assistant", ""), events)

        # 3) 질문 인식 → 생각하는 중 → 말하는 중 → 다시 듣는 중
        first_timer = timers.active[0]
        self.assertTrue(conv.handle_speech("오늘 날씨 어때?", None))
        self.assertEqual(thought, ["오늘 날씨 어때?"])
        self.assertEqual(spoken, ["응, 불렀어?", "대답: 오늘 날씨 어때?"])
        self.assertEqual(echo_checks, [True, True])
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertEqual(conv.last_user_text, "오늘 날씨 어때?")
        self.assertEqual(conv.last_assistant_text, "대답: 오늘 날씨 어때?")
        self.assertIn(("assistant", "대답: 오늘 날씨 어때?"), events)
        self.assertTrue(first_timer.cancelled)
        self.assertEqual(len(timers.active), 1)
        self.assertAlmostEqual(timers.active[0].delay, 15.0)
        state_seq = [e[1] for e in events if e and e[0] == "state"]
        self.assertEqual(
            state_seq,
            ["speaking", "listening", "thinking", "speaking", "listening"],
        )
        self.assertIn(("state", "thinking", "생각하는 중"), events)
        self.assertIn(("state", "speaking", "말하는 중"), events)

        # 4) 15초 무입력 → 자동 숨김 → 대기
        timers.active[0].fire()
        self.assertFalse(conv.visible)
        self.assertEqual(conv.state, WakeState.IDLE)
        self.assertIn(("hide",), events)
        self.assertEqual(conv.last_user_text, "")

    def test_pin_keeps_popup_open_until_unpinned(self) -> None:
        conv, listener, timers, events, spoken, thought, _ = self._make_conv()
        conv.handle_wake("아키야")
        self.assertEqual(len(timers.active), 1)
        conv.set_pinned(True)
        self.assertEqual(len(timers.active), 0)
        # 핀 고정 중에는 자동 숨김 콜백이 와도 숨지 않는다
        conv._on_auto_hide()
        self.assertTrue(conv.visible)
        self.assertEqual(conv.state, WakeState.LISTENING)

        conv.submit_text("뭐 하고 있어?")
        self.assertTrue(conv.visible)
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertEqual(len(timers.active), 0)  # 응답 뒤에도 자동 숨김 타이머 없음

        conv.set_pinned(False)
        self.assertEqual(len(timers.active), 1)
        timers.active[0].fire()
        self.assertFalse(conv.visible)
        self.assertEqual(conv.state, WakeState.IDLE)

    def test_auto_hide_does_not_fire_while_thinking_or_speaking(self) -> None:
        cfg = _conversation_cfg()
        listener = _FakeListener()
        timers = _ManualTimerFactory()
        queue: list = []
        conv = WakeConversation(
            cfg,
            speak_fn=lambda text: None,
            think_fn=lambda text: "응답",
            listener=listener,
            task_runner=queue.append,
            timer_factory=timers,
        )
        conv.handle_wake("아키야")
        self.assertEqual(conv.state, WakeState.SPEAKING)
        self.assertEqual(len(timers.active), 0)  # 말하는 동안에는 자동 숨김 타이머 없음
        queue.pop(0)()  # 응답 멘트 재생 완료
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertEqual(len(timers.active), 1)
        self.assertTrue(conv.submit_text("질문"))
        self.assertEqual(conv.state, WakeState.THINKING)
        self.assertEqual(len(timers.active), 0)  # 생각 중에는 타이머 취소
        conv._on_auto_hide()
        self.assertTrue(conv.visible)
        queue.pop(0)()  # 대화 처리(동기 think + speak) 완료 → 다시 듣는 중
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertEqual(len(timers.active), 1)

    def test_close_button_hides_and_invalidates_inflight_work(self) -> None:
        cfg = _conversation_cfg()
        listener = _FakeListener()
        timers = _ManualTimerFactory()
        queue: list = []
        events: list = []
        conv = WakeConversation(
            cfg,
            speak_fn=lambda text: events.append(("speak", text)),
            think_fn=lambda text: "대답",
            listener=listener,
            stop_speaking_fn=lambda: events.append(("stop_audio",)),
            on_hide=lambda: events.append(("hide",)),
            on_state=lambda s, l: events.append(("state", s)),
            task_runner=queue.append,
            timer_factory=timers,
        )
        conv.handle_wake("아키야")
        self.assertEqual(conv.state, WakeState.SPEAKING)
        # ×를 누르면 재생 중지 요청 + 숨김 + 대기 복귀
        self.assertTrue(conv.hide_manual("user"))
        self.assertFalse(conv.visible)
        self.assertEqual(conv.state, WakeState.IDLE)
        self.assertIn(("stop_audio",), events)
        self.assertIn(("hide",), events)
        # 뒤늦게 끝난 재생 작업이 LISTENING으로 되돌리지 않는다
        queue.pop(0)()
        self.assertEqual(conv.state, WakeState.IDLE)
        self.assertFalse(conv.visible)
        self.assertNotIn(("state", "listening"), events)

        # 이미 숨김 상태에서 다시 누르면 False
        self.assertFalse(conv.hide_manual("user"))

    def test_reack_and_wake_command_while_listening(self) -> None:
        conv, listener, timers, events, spoken, thought, _ = self._make_conv()
        conv.handle_wake("아키야")
        self.assertEqual(conv.ack_phrases_played, ["응, 불렀어?"])
        # 듣는 중에 다시 '아키야' → 다음 응답 멘트 재생 후 듣는 중 복귀
        self.assertTrue(conv.handle_speech("아키야", "아키야"))
        self.assertEqual(conv.ack_phrases_played, ["응, 불렀어?", "네, 여기 있어요!"])
        self.assertEqual(conv.state, WakeState.LISTENING)
        # 문장 앞 호출어가 붙어 오면 호출어를 떼고 질문으로 처리
        self.assertTrue(conv.handle_speech("아키야 오늘 몇 시야?", "아키야"))
        self.assertEqual(thought, ["오늘 몇 시야?"])
        self.assertEqual(conv.state, WakeState.LISTENING)

    def test_manual_open_force_listen_and_think_error_recovery(self) -> None:
        cfg = _conversation_cfg()
        listener = _FakeListener()
        timers = _ManualTimerFactory()
        notices: list[str] = []

        def bad_think(text: str) -> str:
            raise RuntimeError("두뇌 오류")

        conv = WakeConversation(
            cfg,
            speak_fn=lambda text: None,
            think_fn=bad_think,
            listener=listener,
            on_notice=notices.append,
            task_runner=lambda fn: fn(),
            timer_factory=timers,
        )
        self.assertTrue(conv.open_manual())
        self.assertTrue(conv.visible)
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertEqual(len(timers.active), 1)
        self.assertTrue(conv.force_listen())
        self.assertIn("듣고 있어요", notices[-1])
        self.assertTrue(conv.submit_text("질문"))
        # 대화 처리 예외가 나도 안내 말풍선/음성 후 듣는 중으로 복귀한다
        self.assertEqual(conv.state, WakeState.LISTENING)
        self.assertIn("대답을 못 했어요", conv.last_assistant_text)

    def test_speech_ignored_while_busy(self) -> None:
        cfg = _conversation_cfg()
        queue: list = []
        conv = WakeConversation(
            cfg,
            speak_fn=lambda text: None,
            think_fn=lambda text: "대답",
            listener=_FakeListener(),
            task_runner=queue.append,
            timer_factory=_ManualTimerFactory(),
        )
        conv.handle_wake("아키야")
        # SPEAKING 중 들어온 전사(자기 목소리 에코 등)는 무시
        self.assertFalse(conv.handle_speech("아키야", "아키야"))
        self.assertEqual(conv.on_wake_count, 1)
        queue.pop(0)()
        conv.submit_text("질문")
        self.assertEqual(conv.state, WakeState.THINKING)
        self.assertFalse(conv.handle_speech("다른 말", None))


# ---------------------------------------------------------------------------
# 6. 설정 저장/로드 · 트레이 컨트롤러 · 환경 점검
# ---------------------------------------------------------------------------


class TestV070SettingsAndEnvCheck(unittest.TestCase):
    def _make_root(self, td: str) -> Path:
        root = Path(td)
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True)
        for name in ("agent.example.json", "persona.aki.example.json"):
            (cfg_dir / name).write_text((PKG_ROOT / "config" / name).read_text(encoding="utf-8"), encoding="utf-8")
        return root

    def test_tray_settings_wake_roundtrip_and_preserve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = self._make_root(td)
            cfg = load_config(base_dir=root)
            st = load_tray_settings(cfg)
            self.assertTrue(st.wake_word_enabled)
            self.assertEqual(st.wake_word_stt_backend, "auto")
            self.assertEqual(st.wake_word_auto_hide_sec, 15.0)
            self.assertIn("아키야", st.wake_word_phrases or [])
            self.assertEqual(len(st.wake_word_ack_phrases or []), 3)

            updated = dataclasses.replace(
                st,
                wake_word_enabled=True,
                wake_word_phrases=["헤이 아키", "아키야"],
                wake_word_stt_backend="faster_whisper",
                wake_word_auto_hide_sec=22.5,
                wake_word_ack_phrases=["왜 불렀어?", "여기 있어!"],
            )
            save_tray_settings(root, updated)
            raw = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["wake_word"]["phrases"], ["헤이 아키", "아키야"])
            self.assertEqual(raw["wake_word"]["stt_backend"], "faster_whisper")
            self.assertEqual(raw["wake_word"]["auto_hide_sec"], 22.5)
            self.assertEqual(raw["wake_word"]["ack_phrases"], ["왜 불렀어?", "여기 있어!"])
            # wake_word 섹션의 나머지 기본 키(에너지·무음 등)는 보존
            self.assertIn("energy_threshold", raw["wake_word"])
            self.assertEqual(raw["youtube"]["default_privacy_status"], "private")

            reloaded_cfg = load_config(base_dir=root)
            st2 = load_tray_settings(reloaded_cfg)
            self.assertEqual(st2.wake_word_phrases, ["헤이 아키", "아키야"])
            self.assertEqual(st2.wake_word_stt_backend, "faster_whisper")
            self.assertEqual(st2.wake_word_auto_hide_sec, 22.5)
            self.assertEqual(st2.wake_word_ack_phrases, ["왜 불렀어?", "여기 있어!"])

            # wake 필드를 None으로 둔 저장은 기존 wake_word 값을 지우지 않는다
            plain = dataclasses.replace(
                st2,
                wake_word_enabled=None,
                wake_word_phrases=None,
                wake_word_stt_backend=None,
                wake_word_auto_hide_sec=None,
                wake_word_ack_phrases=None,
            )
            save_tray_settings(root, plain)
            raw2 = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(raw2["wake_word"]["phrases"], ["헤이 아키", "아키야"])
            self.assertEqual(raw2["wake_word"]["stt_backend"], "faster_whisper")

    def test_toggle_wake_enabled_and_controller_listener_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = self._make_root(td)
            ctrl = TrayController(base_dir=root)
            self.assertTrue(ctrl.wake_config.enabled)

            save_wake_word_enabled(root, False)
            ctrl.reload_config()
            self.assertFalse(ctrl.wake_config.enabled)
            raw = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertFalse(raw["wake_word"]["enabled"])
            self.assertIn("phrases", raw["wake_word"])
            self.assertEqual(raw["youtube"]["default_privacy_status"], "private")

            listener, msg = ctrl.create_wake_listener(lambda t, p: None)
            self.assertIsNone(listener)
            self.assertIn("꺼져", msg)

            # 다시 켜고 STT 엔진이 없는 상황: 크래시 없이 [WARN] 안내
            ctrl.set_wake_word_enabled(True)
            self.assertTrue(ctrl.wake_config.enabled)
            with mock.patch("aki_agent.tray_app.build_stt_backend", return_value=(None, "[WARN] 마이크 호출(STT): 엔진 없음")):
                listener2, msg2 = ctrl.create_wake_listener(lambda t, p: None)
            self.assertIsNone(listener2)
            self.assertIn("[WARN]", msg2)
            self.assertIn("엔진 없음", ctrl.last_wake_status)

            # 설정된 인터페이스로 리스너 생성(직접 안전한 fake STT 주입)
            stt = _FakeSTT("아키야")
            listener3, msg3 = ctrl.create_wake_listener(
                lambda t, p: None,
                audio_factory=lambda: _ScriptedAudioSource([]),
                stt_backend=stt,
            )
            self.assertIsNotNone(listener3)
            self.assertIn("호출어", msg3)
            ok, _ = listener3.start()
            self.assertTrue(ok)
            self.assertTrue(_wait_until(lambda: not listener3.is_running))
            ctrl.stop_wake_listener()

    def test_wake_speech_and_chat_helpers_reuse_voice_and_brain(self) -> None:
        cfg = load_config(base_dir=PKG_ROOT)
        spoken: list[str] = []

        class _Voice:
            def speak(self, text, play=True):
                spoken.append(text)
                from aki_agent.voice import SynthesisResult

                return SynthesisResult(text=text, output_path=PKG_ROOT / "assets" / "aki_avatar.png", adapter_name="gpt_sovits", played=True, detail="ok")

        class _Brain:
            def chat(self, text):
                from aki_agent.brain import BrainReply

                return BrainReply(text=f"답: {text}", provider="ollama", model="qwen2.5:7b")

        ctrl = TrayController(
            base_dir=PKG_ROOT,
            cfg=cfg,
            brain_factory=lambda c: _Brain(),
            voice_factory=lambda c: _Voice(),
            playback=mock.MagicMock(),
        )
        self.assertEqual(ctrl.wake_chat_text("안녕"), "답: 안녕")
        self.assertEqual(spoken, [])  # wake_chat_text는 음성을 직접 재생하지 않는다(에코 제어는 WakeConversation 담당)
        reason = ctrl.speak_for_wake("응, 불렀어?")
        self.assertEqual(spoken, ["응, 불렀어?"])
        self.assertIn("gpt_sovits", reason)

    def test_env_check_wake_word_ok_warn_disabled_and_report(self) -> None:
        cfg = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))

        ok_none, msg_none = check_wake_word(
            cfg,
            find_spec=lambda n: None,
            audio_probe=lambda: (False, "마이크 입력 장치를 찾지 못했습니다"),
        )
        self.assertFalse(ok_none)
        self.assertIn("[WARN]", msg_none)
        self.assertIn("음성 호출", msg_none)
        self.assertIn("SpeechRecognition", msg_none)

        ok_ok, msg_ok = check_wake_word(
            cfg,
            find_spec=lambda n: object() if n == "speech_recognition" else None,
            audio_probe=lambda: (True, "마이크 1개 (USB Mic)"),
        )
        self.assertTrue(ok_ok)
        self.assertIn("STT=speech_recognition", msg_ok)
        self.assertIn("마이크 1개 (USB Mic)", msg_ok)

        ok_no_mic, msg_no_mic = check_wake_word(
            cfg,
            find_spec=lambda n: object() if n == "speech_recognition" else None,
            audio_probe=lambda: (False, "마이크 입력 장치를 찾지 못했습니다"),
        )
        self.assertFalse(ok_no_mic)
        self.assertIn("STT=speech_recognition", msg_no_mic)
        self.assertIn("[WARN]", msg_no_mic)

        disabled_cfg = dict(cfg)
        disabled_cfg["wake_word"] = {"enabled": False}
        ok_off, msg_off = check_wake_word(disabled_cfg, find_spec=lambda n: None, audio_probe=lambda: (False, ""))
        self.assertTrue(ok_off)
        self.assertIn("비활성", msg_off)

        report = format_env_report(base_dir=PKG_ROOT, cfg=cfg, check_remote_updater=False)
        self.assertIn("음성 호출", report)
        self.assertIs(check_env.check_wake_word, check_wake_word)


# ---------------------------------------------------------------------------
# 7. 팝업 UI 스모크 테스트 (PySide6 offscreen 가능한 환경에서만 실행)
# ---------------------------------------------------------------------------


class TestWakePopupSmoke(unittest.TestCase):
    def test_popup_widget_signals_and_state(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - Qt 라이브러리 없는 환경
            self.skipTest(f"PySide6 unavailable: {exc}")
        try:
            app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"Qt platform init failed: {exc}")

        from aki_agent.wake_popup import badge_style_sheet, create_wake_popup, find_avatar_path

        self.assertIsNotNone(find_avatar_path(PKG_ROOT))
        self.assertEqual(
            find_avatar_path(PKG_ROOT, avatar_path=PKG_ROOT / "assets" / "aki_avatar.png"),
            (PKG_ROOT / "assets" / "aki_avatar.png").resolve(),
        )
        self.assertIn("#38BDF8", badge_style_sheet("listening"))

        popup = create_wake_popup(PKG_ROOT)
        signals: list[str] = []
        popup.pin_toggled.connect(lambda checked: signals.append(f"pin:{checked}"))
        popup.close_clicked.connect(lambda: signals.append("close"))

        popup.show_popup()
        app.processEvents()
        popup.set_state("listening", "듣는 중")
        # v0.7.2: 사용자 말풍선·텍스트 입력줄은 제거됐고 아키의 말만 표시한다.
        popup.set_user_text("아키야 오늘 날씨 어때?")
        popup.set_assistant_text("맑고 추워요! 따뜻하게 입으세요.")
        app.processEvents()
        self.assertFalse(hasattr(popup, "user_bubble"))
        self.assertFalse(hasattr(popup, "input_edit"))
        self.assertTrue(popup.assistant_bubble.isVisible())
        self.assertEqual(popup.badge.text(), "듣는 중")
        self.assertGreater(popup.assistant_bubble.height(), 20)
        self.assertFalse(popup.avatar_label.pixmap().isNull())

        popup.pin_btn.click()
        popup.close_btn.click()
        self.assertEqual(signals, ["pin:True", "close"])
        self.assertEqual(popup.badge.text(), "듣는 중")
        # v0.7.3: '말하기' 버튼·신호 제거, v1.2.0: '대화창 열기' 버튼·신호 제거(보이스 전용)
        self.assertFalse(hasattr(popup, "mic_btn"))
        self.assertFalse(hasattr(popup, "mic_clicked"))
        self.assertFalse(hasattr(popup, "chat_btn"))
        self.assertFalse(hasattr(popup, "open_chat_clicked"))
        popup.set_state("thinking", "생각하는 중")
        self.assertEqual(popup.badge.text(), "생각하는 중")
        popup.set_state("speaking", "말하는 중")
        self.assertEqual(popup.badge.text(), "말하는 중")
        popup.set_state("idle", "대기")
        self.assertEqual(popup.badge.text(), "대기")

        # 아바타 파일이 없을 때의 원형 이니셜 대체 배지
        fallback = popup._fallback_avatar(46)
        self.assertFalse(fallback.isNull())
        popup.hide_popup()
        self.assertFalse(popup.isVisible())


if __name__ == "__main__":
    unittest.main()
