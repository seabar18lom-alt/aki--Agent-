"""aki-agent v1.4.0 테스트 — Voice 2.0 + HUD 미니 상태창.

1. 버전/문서/예시 설정/스펙 계약(1.4.0) + v1.2.0 보이스 전용 회귀 없음
2. 워치독: 지수 백오프·상한·안정 구간 리셋·비활성·마이크 열기 실패 재시작·입력 멈춤(stall) 재시작
3. 회전 로그(logs/wake_word.log): 이벤트 기록·숫자 마스킹·레벨 요약 스로틀·회전·원본 오디오 미저장
4. 원격 우체통 wake.status: 화이트리스트·읽기 전용 응답·공급자 없음/예외·금지 페이로드 거부
5. Voice ID: 3문장 등록·본인 매칭·타인 거부·짧은 발화 통과·미등록/비활성 기본 통과·임계값 검증·
   프로필 저장/손상/삭제·원본 오디오 미저장·설정 roundtrip·녹음 헬퍼
6. AppearanceBridge: 상태/감정/RMS 클램프/durationMs 검증/프로토타입 키 방어/구독/JSON 파일 브리지
7. HUD: 패널 문구 순수 함수 · 비대화(텍스트 입력 없음) · offscreen Qt 타이머/갱신/닫기 정지
8. TrayController: wake_status_snapshot·hud_snapshot·voice_id_status·등록/삭제·리스너 연결
"""

from __future__ import annotations

import json
import math
import os
import random
import struct
import tempfile
import time
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _strip_module_docstring(src: str) -> str:
    import ast

    tree = ast.parse(src)
    if not tree.body:
        return src
    first = tree.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        lines = src.splitlines(keepends=True)
        return "".join(lines[first.end_lineno :])
    return src


def _copy_config_tree(root: Path, *, agent_json: dict | None = None) -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agent.example.json").write_text(
        json.dumps(_example(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (cfg_dir / "persona.aki.example.json").write_text(
        (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    if agent_json is not None:
        (cfg_dir / "agent.json").write_text(
            json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 합성 음성 신호(외부 파일·오디오 의존 없음)
# ---------------------------------------------------------------------------

_SIGNAL_CACHE: dict[str, list[float]] = {}


def _speech_like(
    dur: float = 1.6,
    sr: int = 16000,
    f0: float = 140.0,
    formants: tuple[float, float, float] = (700.0, 1200.0, 2600.0),
    seed: int = 1,
    noise: float = 0.003,
    gain: float = 0.3,
) -> list[float]:
    rng = random.Random(seed)
    n = int(dur * sr)
    out: list[float] = []
    sin = math.sin
    for i in range(n):
        t = i / sr
        f = f0 * (1.0 + 0.04 * sin(2.0 * math.pi * 1.3 * t))
        ph = 2.0 * math.pi * f * t
        x = 0.0
        for h in range(1, 17):
            fh = h * f
            g = 0.0
            for fc, bw in ((formants[0], 90.0), (formants[1], 110.0), (formants[2], 160.0)):
                g += 1.0 / (1.0 + ((fh - fc) / bw) ** 2)
            x += g * sin(h * ph) / h
        x *= gain * (0.6 + 0.4 * sin(2.0 * math.pi * 3.2 * t))
        x += rng.uniform(-noise, noise)
        out.append(max(-1.0, min(1.0, x)))
    return out


def _signals() -> dict[str, list[float]]:
    if not _SIGNAL_CACHE:
        _SIGNAL_CACHE["a1"] = _speech_like(seed=1)
        _SIGNAL_CACHE["a2"] = _speech_like(dur=1.8, f0=148.0, formants=(710.0, 1230.0, 2580.0), seed=2, noise=0.004, gain=0.2)
        _SIGNAL_CACHE["a3"] = _speech_like(seed=3, noise=0.005, gain=0.25)
        _SIGNAL_CACHE["a_test"] = _speech_like(dur=1.7, f0=143.0, formants=(700.0, 1210.0, 2590.0), seed=8, noise=0.004)
        _SIGNAL_CACHE["other_b"] = _speech_like(f0=230.0, formants=(300.0, 2200.0, 3500.0), seed=4)
        _SIGNAL_CACHE["other_c"] = _speech_like(f0=160.0, formants=(350.0, 800.0, 2500.0), seed=5)
    return _SIGNAL_CACHE


def _to_int16(floats: list[float]) -> list[int]:
    return [max(-32768, min(32767, int(round(x * 32767.0)))) for x in floats]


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
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self._i = 0
        self.opened = False
        self.closed = False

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


class _FailingAudioSource:
    def __init__(self, message: str = "마이크 입력 장치를 찾지 못했어요.") -> None:
        self.message = message

    def open(self) -> None:
        raise RuntimeError(self.message)

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes | None:
        return None

    def close(self) -> None:
        return None


class _EmptyAudioSource:
    """계속 빈 청크만 돌려주는 멈춘 마이크 스트림."""

    def __init__(self) -> None:
        self.closed = False

    def open(self) -> None:
        return None

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes:
        return b""

    def close(self) -> None:
        self.closed = True


def _wait_until(pred, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def _wake_cfg(**overrides):
    from aki_agent.wake_word import DEFAULT_ACK_PHRASES, DEFAULT_WAKE_PHRASES, WakeWordConfig

    base = dict(
        enabled=True,
        phrases=list(DEFAULT_WAKE_PHRASES),
        ack_phrases=list(DEFAULT_ACK_PHRASES),
        energy_threshold=500.0,
        silence_sec=0.25,
        max_phrase_sec=2.0,
        cooldown_sec=0.0,
        auto_hide_sec=15.0,
        resume_delay_sec=0.4,
        min_speech_sec=0.1,
        preroll_sec=0.1,
        watchdog_enabled=True,
        watchdog_backoff_sec=0.05,
        watchdog_backoff_max_sec=0.10,
        watchdog_stall_sec=20.0,
        watchdog_reset_after_sec=60.0,
    )
    base.update(overrides)
    return WakeWordConfig.from_dict(base)


# ---------------------------------------------------------------------------
# 1. 버전/문서/설정/패키징 계약
# ---------------------------------------------------------------------------


class TestV140VersionAndDocs(unittest.TestCase):
    def test_version_example_config_spec_changelog_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.0")
        example = _example()
        self.assertEqual(example["version"], "1.18.0")
        wake = example["wake_word"]
        self.assertTrue(wake["watchdog_enabled"])
        self.assertEqual(wake["watchdog_backoff_sec"], 1.0)
        self.assertEqual(wake["watchdog_backoff_max_sec"], 30.0)
        self.assertGreater(wake["watchdog_stall_sec"], 0)
        vid = example["voice_id"]
        self.assertFalse(vid["enabled"])
        self.assertEqual(vid["threshold"], 0.70)
        self.assertEqual(vid["profile_path"], "config/voice_profile.json")
        self.assertEqual(vid["min_duration_sec"], 0.8)
        self.assertEqual(len(vid["enroll_sentences"]), 3)

        changelog = PKG_ROOT / "CHANGELOG_v1.4.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in ("Voice ID", "HUD", "워치독", "wake.status", "보이스 전용", "원본 오디오", "프로토타입", "경량"):
            self.assertIn(token, text, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        for module in (
            "aki_agent.wake_log",
            "aki_agent.voice_id",
            "aki_agent.appearance_bridge",
            "aki_agent.hud_window",
        ):
            self.assertIn(module, spec_text, module)

        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        for heavy in ("torch", "onnxruntime", "resemblyzer", "tensorflow"):
            self.assertNotIn(heavy, req, heavy)

    def test_readme_and_config_load_keep_voice_only_history(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.voice_id import VoiceIdConfig
        from aki_agent.wake_word import wake_config_from_agent

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.0", readme)
        self.assertIn("v1.4.0 핵심 변경 (Voice 2.0 + HUD 미니 상태창 — 보이스 전용 유지)", readme)
        self.assertIn("v1.2.0 핵심 변경 (보이스 전용 전환)", readme)
        self.assertIn("v1.2.0에서 `대화창 열기`도 제거", readme)
        self.assertIn("`📊 HUD 상태창`", readme)
        self.assertIn("Voice ID", readme)
        self.assertIn("신경망", readme)  # 한계 안내

        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.18.0")
        self.assertEqual(cfg.voice_id["enabled"], False)
        vcfg = VoiceIdConfig.from_agent(cfg)
        self.assertFalse(vcfg.enabled)
        self.assertEqual(vcfg.threshold, 0.70)
        wcfg = wake_config_from_agent(cfg)
        self.assertTrue(wcfg.watchdog_enabled)
        self.assertEqual(wcfg.to_dict()["watchdog_backoff_max_sec"], 30.0)

    def test_old_config_without_new_sections_still_loads(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.voice_id import VoiceIdConfig

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.3.0", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.raw["user_custom"], "keep-me")
            self.assertFalse(VoiceIdConfig.from_agent(cfg).enabled)
            # v1.4.0 예시 설정이 병합되며 워치독은 기본 켜짐으로 들어온다.
            self.assertTrue(bool(cfg.raw["wake_word"]["watchdog_enabled"]))

    def test_voice_only_regression_guard(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        popup_src = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        hud_src = _strip_module_docstring((PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8"))
        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)
        self.assertNotIn("self.chat_btn", popup_src)
        self.assertNotIn("QPushButton(\"대화창 열기\")", popup_src)
        # HUD는 보이스 전용: 텍스트 입력 위젯이 전혀 없다.
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "대화창 열기", "chat_dlg"):
            self.assertNotIn(banned, hud_src, banned)
        for token in (
            "📊 HUD 상태창",
            "act_hud",
            "create_hud_window",
            "def _on_toggle_hud",
            "🎙️ 내 목소리 3문장 등록",
            "프로필 삭제",
            "record_voice_samples_sync",
            "wake_status_provider=self.wake_status_snapshot",
            "on_restart=_on_wake_listener_restart",
            "VOICE_ID_GUIDE_KO",
            "cb_voice_id",
            "ed_voice_id_thresh",
        ):
            self.assertIn(token, tray_src, token)


# ---------------------------------------------------------------------------
# 2. 워치독
# ---------------------------------------------------------------------------


class TestWakeWatchdog(unittest.TestCase):
    def test_compute_restart_delay_exponential_and_cap(self) -> None:
        from aki_agent.wake_word import compute_restart_delay

        self.assertEqual(
            [compute_restart_delay(i, 1.0, 30.0) for i in range(1, 8)],
            [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0],
        )
        self.assertEqual(
            [compute_restart_delay(i, 0.5, 5.0) for i in range(1, 6)],
            [0.5, 1.0, 2.0, 4.0, 5.0],
        )
        # 큰 attempt에서도 오버플로 없이 상한
        self.assertEqual(compute_restart_delay(10_000, 1.0, 30.0), 30.0)
        self.assertEqual(compute_restart_delay(0, 1.0, 30.0), 1.0)
        self.assertEqual(compute_restart_delay("bad", 1.0, 30.0), 1.0)

    def test_config_parsing_and_clamping(self) -> None:
        from aki_agent.wake_word import WakeWordConfig

        cfg = WakeWordConfig.from_dict(
            {
                "watchdog_enabled": "false",
                "watchdog_backoff_sec": 0.0,
                "watchdog_backoff_max_sec": 0.01,
                "watchdog_stall_sec": 0.0,
                "watchdog_reset_after_sec": -5,
            }
        )
        self.assertFalse(cfg.watchdog_enabled)
        self.assertGreaterEqual(cfg.watchdog_backoff_sec, 0.05)
        self.assertGreaterEqual(cfg.watchdog_backoff_max_sec, cfg.watchdog_backoff_sec)
        self.assertGreaterEqual(cfg.watchdog_stall_sec, 1.0)
        # 음수는 잘못된 값으로 보고 기본값(60초) 유지
        self.assertEqual(cfg.watchdog_reset_after_sec, 60.0)

        default = WakeWordConfig()
        self.assertTrue(default.watchdog_enabled)
        self.assertEqual(default.watchdog_backoff_sec, 1.0)
        self.assertEqual(default.watchdog_backoff_max_sec, 30.0)

    def test_watchdog_restarts_after_open_error_and_recovers(self) -> None:
        from aki_agent.wake_word import WakeWordListener

        cfg = _wake_cfg(energy_threshold=500, watchdog_backoff_sec=0.05, watchdog_backoff_max_sec=0.10)
        chunks = (
            [_pcm_chunk(0, 1600) for _ in range(2)]
            + [_pcm_chunk(3000, 1600) for _ in range(2)]
            + [_pcm_chunk(0, 1600) for _ in range(3)]
        )
        factories: list[str] = []

        def factory():
            factories.append("x")
            if len(factories) == 1:
                return _FailingAudioSource()
            return _ScriptedAudioSource(chunks)

        restarts: list[tuple[int, float, str]] = []
        errors: list[str] = []
        results: list[tuple[str, str | None]] = []
        stt = _FakeSTT("아키야 불렀어?")
        listener = WakeWordListener(
            cfg,
            on_result=lambda text, phrase: results.append((text, phrase)),
            stt_backend=stt,
            audio_factory=factory,
            on_error=errors.append,
            on_restart=lambda a, d, r: restarts.append((a, d, r)),
        )
        ok, _ = listener.start()
        self.assertTrue(ok)
        self.assertTrue(_wait_until(lambda: len(results) >= 1 and not listener.is_running))
        self.assertEqual(len(factories), 2)
        self.assertEqual(len(restarts), 1)
        self.assertEqual(restarts[0][0], 1)
        self.assertAlmostEqual(restarts[0][1], 0.05, places=3)
        self.assertIn("마이크", restarts[0][2])
        self.assertEqual(results, [("아키야 불렀어?", "아키야")])
        self.assertEqual(listener.restart_count, 1)
        self.assertIn("마이크", listener.last_restart_reason)
        diag = listener.diagnostics()
        self.assertEqual(diag["restart_count"], 1)
        self.assertFalse(diag["running"])
        self.assertEqual(diag["state"], "stopped")
        self.assertTrue(errors and "[WARN]" in errors[0])

    def test_watchdog_backoff_grows_and_caps_then_stop(self) -> None:
        from aki_agent.wake_word import WakeWordListener

        cfg = _wake_cfg(watchdog_backoff_sec=0.05, watchdog_backoff_max_sec=0.15)
        delays: list[float] = []
        attempts: list[int] = []
        listener = WakeWordListener(
            cfg,
            on_result=lambda t, p: None,
            stt_backend=_FakeSTT(),
            audio_factory=lambda: _FailingAudioSource(),
            on_error=lambda m: None,
            on_restart=lambda a, d, r: (attempts.append(a), delays.append(d)),
        )
        listener.start()
        self.assertTrue(_wait_until(lambda: listener.restart_count >= 4, timeout=5.0))
        listener.stop()
        self.assertFalse(listener.is_running)
        self.assertEqual(attempts[:4], [1, 2, 3, 4])
        self.assertEqual(delays[:4], [0.05, 0.10, 0.15, 0.15])
        self.assertEqual(listener.last_restart_delay, 0.15)

    def test_watchdog_disabled_gives_up_after_error(self) -> None:
        from aki_agent.wake_word import WakeWordListener

        cfg = _wake_cfg(watchdog_enabled=False)
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            return _FailingAudioSource()

        errors: list[str] = []
        listener = WakeWordListener(
            cfg,
            on_result=lambda t, p: None,
            stt_backend=_FakeSTT(),
            audio_factory=factory,
            on_error=errors.append,
        )
        listener.start()
        self.assertTrue(_wait_until(lambda: not listener.is_running))
        self.assertEqual(calls["n"], 1)
        self.assertEqual(listener.restart_count, 0)
        self.assertEqual(len(errors), 1)

    def test_watchdog_restarts_on_stalled_empty_stream(self) -> None:
        from aki_agent.wake_word import WakeWordListener

        cfg = _wake_cfg(watchdog_stall_sec=1.0, watchdog_backoff_sec=0.05, watchdog_backoff_max_sec=0.08)
        # 호출할 때마다 2초씩 흐르는 가짜 시계 → 빈 청크 두세 번이면 stall
        state = {"t": 0.0}

        def clock() -> float:
            state["t"] += 2.0
            return state["t"]

        restarts: list[tuple[int, float, str]] = []
        listener = WakeWordListener(
            cfg,
            on_result=lambda t, p: None,
            stt_backend=_FakeSTT(),
            audio_factory=lambda: _EmptyAudioSource(),
            on_error=lambda m: None,
            on_restart=lambda a, d, r: restarts.append((a, d, r)),
            clock=clock,
        )
        listener.start()
        self.assertTrue(_wait_until(lambda: len(restarts) >= 1, timeout=5.0))
        listener.stop()
        self.assertIn("비어 있어", restarts[0][2])
        self.assertEqual(listener.restart_count, 1)

    def test_on_restart_callback_exception_does_not_kill_watchdog(self) -> None:
        from aki_agent.wake_word import WakeWordListener

        cfg = _wake_cfg(watchdog_backoff_sec=0.05, watchdog_backoff_max_sec=0.05)

        def bad_cb(a, d, r):
            raise RuntimeError("callback boom")

        listener = WakeWordListener(
            cfg,
            on_result=lambda t, p: None,
            stt_backend=_FakeSTT(),
            audio_factory=lambda: _FailingAudioSource(),
            on_error=lambda m: None,
            on_restart=bad_cb,
        )
        listener.start()
        self.assertTrue(_wait_until(lambda: listener.restart_count >= 2, timeout=5.0))
        listener.stop()
        self.assertFalse(listener.is_running)


# ---------------------------------------------------------------------------
# 3. 회전 로그
# ---------------------------------------------------------------------------


class TestWakeEventLogger(unittest.TestCase):
    def test_summarize_transcript_masks_digits_and_truncates(self) -> None:
        from aki_agent.wake_log import summarize_transcript

        text = "아키야 내 번호는 010-1234-5678 이야 오늘도   좋은 하루 보내줘"
        summary = summarize_transcript(text, wake_hit=True)
        self.assertIn("wake=yes", summary)
        self.assertIn("len=", summary)
        self.assertNotIn("010", summary)
        self.assertNotIn("1234", summary)
        self.assertIn("#", summary)
        preview = summary.split('preview="', 1)[1].rstrip('"')
        self.assertLessEqual(len(preview), 25)  # 24자 + 말줄임
        self.assertTrue(preview.endswith("…"))

    def test_logger_writes_events_and_no_audio(self) -> None:
        from aki_agent.wake_log import WakeEventLogger

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "logs" / "wake_word.log"
            lg = WakeEventLogger(path)
            lg.start(device="USB Mic", stt="speech_recognition", phrases=["아키야", "아키"])
            lg.device(active="USB Mic", requested="USB Mic", warnings=["[WARN] 폴백"])
            lg.error("마이크 입력 장치를 열 수 없어요: boom")
            lg.restart(attempt=2, delay_sec=2.0, reason="마이크 오류", max_delay_sec=30.0)
            lg.transcript("아키야 010-5555-6666 불러줘", wake_phrase="아키야", voice_id="accepted:matched")
            lg.transcript("아무 말", wake_phrase=None)
            lg.stop()
            lg.close()
            text = path.read_text(encoding="utf-8")
            for event in ("start", "device", "error", "restart", "transcript", "stop"):
                self.assertIn(event, text, event)
            self.assertIn("USB Mic", text)
            self.assertIn('"attempt": 2', text)
            self.assertIn("accepted:matched", text)
            # 원본 오디오·전사 숫자 원문이 기록되지 않는다
            self.assertNotIn("RIFF", text)
            self.assertNotIn("WAVE", text)
            self.assertNotIn("010-5555-6666", text)
            self.assertNotIn("5555", text)

    def test_level_summary_is_throttled(self) -> None:
        from aki_agent.wake_log import WakeEventLogger

        clock = {"t": 100.0}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "wake_word.log"
            lg = WakeEventLogger(path, clock=lambda: clock["t"], level_interval_sec=15.0)
            for i in range(100):
                lg.level(i % 101)
            lg.flush_level()  # 강제 기록(샘플 있음)
            lg.flush_level()  # 샘플 없음 → 아무것도 쓰지 않음
            lg.level(40)
            lg.level(80)
            clock["t"] += 20.0
            lg.level(60)  # 간격 경과 → 요약 기록
            lg.close()
            text = path.read_text(encoding="utf-8")
            lines = [ln for ln in text.splitlines() if "level_summary" in ln]
            self.assertEqual(len(lines), 2)
            first = json.loads(lines[0].split("level_summary ", 1)[1])
            self.assertEqual(first["samples"], 100)
            self.assertGreaterEqual(first["max"], 80)
            second = json.loads(lines[1].split("level_summary ", 1)[1])
            self.assertEqual(second["samples"], 3)
            self.assertEqual(second["max"], 80)

    def test_rotation_keeps_backup_count(self) -> None:
        from aki_agent.wake_log import WakeEventLogger

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "wake_word.log"
            lg = WakeEventLogger(path, max_bytes=400, backup_count=2)
            for i in range(60):
                lg.transcript(f"문장 {i} 테스트 메시지 " + "가" * 20, wake_phrase=None)
            lg.close()
            files = sorted(p.name for p in path.parent.iterdir())
            self.assertIn("wake_word.log", files)
            self.assertIn("wake_word.log.1", files)
            self.assertIn("wake_word.log.2", files)
            self.assertNotIn("wake_word.log.3", files)
            self.assertLessEqual(len(files), 3)

    def test_listener_writes_rotating_log_without_audio(self) -> None:
        from aki_agent.wake_log import WakeEventLogger
        from aki_agent.wake_word import WakeWordListener

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "logs" / "wake_word.log"
            lg = WakeEventLogger(path)
            cfg = _wake_cfg(energy_threshold=500, silence_sec=0.25)
            chunks = (
                [_pcm_chunk(0, 1600) for _ in range(2)]
                + [_pcm_chunk(3000, 1600) for _ in range(2)]
                + [_pcm_chunk(0, 1600) for _ in range(3)]
            )
            listener = WakeWordListener(
                cfg,
                on_result=lambda t, p: None,
                stt_backend=_FakeSTT("아키야 오늘 뭐 해"),
                audio_factory=lambda: _ScriptedAudioSource(chunks),
                event_logger=lg,
            )
            listener.start()
            self.assertTrue(_wait_until(lambda: not listener.is_running))
            listener.stop()
            lg.close()
            text = path.read_text(encoding="utf-8")
            for event in ("start", "device", "level_summary", "transcript", "stop"):
                self.assertIn(event, text, event)
            self.assertIn("preview=", text)
            self.assertNotIn("RIFF", text)
            self.assertNotIn("WAVE", text)
            # 3000 진폭(원본 오디오 샘플)이 로그에 남지 않는다
            self.assertNotIn("3000", text)


# ---------------------------------------------------------------------------
# 4. 원격 우체통 wake.status
# ---------------------------------------------------------------------------


class TestWakeStatusAction(unittest.TestCase):
    def _watcher(self, root: Path, **kwargs):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher({"enabled": False, "remote_jobs_dir": str(root / "remote")}, base_dir=root, **kwargs)

    def test_wake_status_is_whitelisted_readonly_snapshot(self) -> None:
        from aki_agent.job_watcher import ALLOWED_ACTIONS

        self.assertIn("wake.status", ALLOWED_ACTIONS)
        snap = {
            "listener_running": True,
            "paused": False,
            "state": "running",
            "device": "USB Fake Mic",
            "requested_device": "USB Fake Mic",
            "stt": "speech_recognition",
            "watchdog_enabled": True,
            "restart_count": 3,
            "last_restart_reason": "마이크 입력 장치를 열 수 없어요",
            "recent_restarts": [{"attempt": i} for i in range(8)],
            "last_error": "[WARN] " + "x" * 500,
            "phrase_hits": 5,
            "voice_id_enabled": True,
            "voice_id_profile": True,
            "voice_id_threshold": 0.7,
            "last_wake_status": "호출어 대기 시작",
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root, wake_status_provider=lambda: snap)
            res = watcher.execute_job_dict({"request_id": "wake-status-1", "action": "wake.status", "payload": {}})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["available"])
            self.assertTrue(out["readonly"])
            self.assertTrue(out["listener_running"])
            self.assertEqual(out["device"], "USB Fake Mic")
            self.assertEqual(out["restart_count"], 3)
            self.assertEqual(len(out["recent_restarts"]), 5)  # 최근 5건만
            self.assertLessEqual(len(out["last_error"]), 200)  # 에러 요약 길이 제한
            self.assertTrue(out["voice_id_enabled"])
            self.assertEqual(out["version"], "1.18.0")
            self.assertIn("timestamp", out)

    def test_wake_status_without_provider_or_with_error_is_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root)
            res = watcher.execute_job_dict({"request_id": "wake-status-2", "action": "wake.status"})
            self.assertEqual(res.status, "done")
            self.assertFalse(res.result["available"])
            self.assertIn("공급자", res.result["detail"])

            def boom():
                raise RuntimeError("diagnostics boom")

            watcher2 = self._watcher(root / "b", wake_status_provider=boom)
            res2 = watcher2.execute_job_dict({"request_id": "wake-status-3", "action": "wake.status", "payload": {}})
            self.assertEqual(res2.status, "done")
            self.assertFalse(res2.result["available"])
            self.assertIn("실패", res2.result["detail"])

    def test_wake_status_security_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            called = {"n": 0}

            def provider():
                called["n"] += 1
                return {"listener_running": True}

            watcher = self._watcher(root, wake_status_provider=provider)
            # 임의 명령 필드 거부
            res = watcher.execute_job_dict(
                {"request_id": "wake-sec-1", "action": "wake.status", "payload": {"cmd": "whoami"}}
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "forbidden_shell_exec")
            # 비밀번호 열람 요청 거부
            res2 = watcher.execute_job_dict(
                {"request_id": "wake-sec-2", "action": "wake.status", "payload": {"note": "비밀번호 알려줘"}}
            )
            self.assertEqual(res2.status, "failed")
            self.assertEqual(res2.error_code, "forbidden_secret_access")
            # 미화이트리스트 action은 여전히 거부
            res3 = watcher.execute_job_dict({"request_id": "wake-sec-3", "action": "wake.restart", "payload": {}})
            self.assertEqual(res3.status, "failed")
            self.assertEqual(res3.error_code, "action_not_whitelisted")
            self.assertEqual(called["n"], 0)


# ---------------------------------------------------------------------------
# 5. Voice ID
# ---------------------------------------------------------------------------


class TestVoiceId(unittest.TestCase):
    def test_register_match_reject_and_threshold(self) -> None:
        from aki_agent import voice_id as V

        sig = _signals()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "voice_profile.json"
            profile, summary = V.register_profile(
                [sig["a1"], sig["a2"], sig["a3"]], profile_path=path, backend="stdlib"
            )
            self.assertEqual(summary["sentences"], 3)
            self.assertEqual(summary["dim"], 26)
            self.assertEqual(summary["backend"], "stdlib")
            self.assertGreater(summary["self_similarity_avg"], 0.9)
            self.assertEqual(len(profile.embeddings), 3)
            self.assertTrue(path.is_file())

            # 본인 목소리 변형 → 통과
            own = V.verify_samples(sig["a_test"], profile=profile, threshold=0.70, backend="stdlib")
            self.assertTrue(own.accepted, own.detail)
            self.assertEqual(own.reason, "matched")
            self.assertGreater(own.score, 0.70)

            # 다른 목소리 → 거부
            other_b = V.verify_samples(sig["other_b"], profile=profile, threshold=0.70, backend="stdlib")
            self.assertFalse(other_b.accepted, other_b.detail)
            self.assertEqual(other_b.reason, "mismatch")
            self.assertLess(other_b.score, 0.70)
            other_c = V.verify_samples(sig["other_c"], profile=profile, threshold=0.70, backend="stdlib")
            self.assertFalse(other_c.accepted, other_c.detail)

            # 같은 점수라도 임계값에 따라 판정이 달라진다(임계값 검증)
            low = V.verify_samples(sig["other_c"], profile=profile, threshold=0.30, backend="stdlib")
            self.assertTrue(low.accepted, low.detail)
            self.assertEqual(low.reason, "matched")
            high = V.verify_samples(sig["a_test"], profile=profile, threshold=0.999, backend="stdlib")
            self.assertEqual(high.threshold, 0.98)  # 클램프 상한
            self.assertTrue(high.accepted)  # 본인은 0.98에서도 통과(유사도 ~0.99)

    def test_short_silence_no_profile_pass(self) -> None:
        from aki_agent import voice_id as V

        sig = _signals()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "voice_profile.json"
            profile, _ = V.register_profile([sig["a1"], sig["a2"], sig["a3"]], profile_path=path, backend="stdlib")

            short = sig["other_b"][: int(16000 * 0.5)]
            r_short = V.verify_samples(short, profile=profile, min_duration_sec=0.8, backend="stdlib")
            self.assertTrue(r_short.accepted)
            self.assertEqual(r_short.reason, "too_short")

            silence = [0.0] * int(16000 * 1.5)
            r_sil = V.verify_samples(silence, profile=profile, backend="stdlib")
            self.assertTrue(r_sil.accepted)
            self.assertEqual(r_sil.reason, "no_speech")

            r_none = V.verify_samples(sig["other_b"], profile=None, backend="stdlib")
            self.assertTrue(r_none.accepted)
            self.assertEqual(r_none.reason, "no_profile")

            # 빈 샘플도 크래시 없음
            r_empty = V.verify_samples([], profile=None, backend="stdlib")
            self.assertTrue(r_empty.accepted)

    def test_profile_save_load_corrupt_delete_contains_no_audio(self) -> None:
        from aki_agent import voice_id as V

        sig = _signals()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config" / "voice_profile.json"
            V.register_profile([sig["a1"], sig["a2"], sig["a3"]], profile_path=path, backend="stdlib")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], V.PROFILE_SCHEMA)
            self.assertEqual(data["feature_dim"], 26)
            self.assertEqual(len(data["embeddings"]), 3)
            for key in ("audio", "samples", "wav", "pcm", "raw"):
                self.assertNotIn(key, data)
            self.assertLess(path.stat().st_size, 20_000)  # 벡터만 있어 작다

            loaded = V.load_profile(path)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.dim, 26)
            self.assertGreater(loaded.similarity(V.extract_embedding(sig["a_test"], backend="stdlib")), 0.7)

            info = V.profile_info(path)
            self.assertTrue(info["exists"])
            self.assertEqual(info["sentences"], 3)

            # 손상된 JSON·형식 → None(크래시 없음)
            path.write_text("{broken", encoding="utf-8")
            self.assertIsNone(V.load_profile(path))
            path.write_text(json.dumps({"schema": "other"}), encoding="utf-8")
            self.assertIsNone(V.load_profile(path))

            self.assertTrue(V.delete_profile(path))
            self.assertFalse(path.exists())
            self.assertFalse(V.delete_profile(path))
            self.assertFalse(V.profile_info(path)["exists"])

    def test_threshold_clamp_and_config(self) -> None:
        from aki_agent import voice_id as V

        self.assertEqual(V.clamp_threshold(0.1), 0.30)
        self.assertEqual(V.clamp_threshold(1.5), 0.98)
        self.assertEqual(V.clamp_threshold("0.8"), 0.70)
        self.assertEqual(V.clamp_threshold(float("nan")), 0.70)
        self.assertEqual(V.clamp_threshold(True), 0.70)
        self.assertEqual(V.clamp_threshold(0.85), 0.85)
        self.assertEqual(V.clamp_threshold(None, default=0.72), 0.72)

        cfg = V.VoiceIdConfig.from_dict(None)
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.threshold, 0.70)
        self.assertEqual(cfg.profile_path, V.DEFAULT_PROFILE_PATH)
        self.assertEqual(cfg.min_duration_sec, 0.8)

        cfg2 = V.VoiceIdConfig.from_dict(
            {"enabled": "true", "threshold": 5, "profile_path": "  ", "min_duration_sec": -3, "enroll_sentences": ["a"]}
        )
        self.assertTrue(cfg2.enabled)
        self.assertEqual(cfg2.threshold, 0.98)  # 클램프
        self.assertEqual(cfg2.profile_path, V.DEFAULT_PROFILE_PATH)
        self.assertEqual(cfg2.min_duration_sec, 0.8)  # 잘못된 값 → 기본값 유지
        self.assertEqual(len(cfg2.enroll_sentences), 3)  # 3문장 미만은 기본 문장 유지
        self.assertEqual(len(V.DEFAULT_ENROLL_SENTENCES), 3)
        self.assertIn("신경망", V.VOICE_ID_GUIDE_KO)

    def test_build_verifier_from_config_and_int16_samples(self) -> None:
        from aki_agent import voice_id as V

        sig = _signals()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 비활성 → 검증기 없음(기존 호출어 동작 영향 0)
            verifier, info = V.build_verifier_from_config({"enabled": False}, root)
            self.assertIsNone(verifier)
            self.assertFalse(info["enabled"])

            # 활성 + 프로필 없음 → 통과 모드
            verifier, info = V.build_verifier_from_config({"enabled": True, "threshold": 0.70}, root)
            self.assertIsNotNone(verifier)
            self.assertTrue(info["enabled"])
            self.assertFalse(info["profile_registered"])
            r = verifier(_to_int16(sig["other_b"]), 16000)
            self.assertTrue(r.accepted)
            self.assertEqual(r.reason, "no_profile")

            # 프로필 등록 후 int16 샘플 검증
            _prof, _ = V.register_profile(
                [sig["a1"], sig["a2"], sig["a3"]], profile_path=root / "config" / "voice_profile.json", backend="stdlib"
            )
            verifier2, info2 = V.build_verifier_from_config(
                {"enabled": True, "threshold": 0.70, "profile_path": "config/voice_profile.json"}, root
            )
            self.assertTrue(info2["profile_registered"])
            self.assertTrue(verifier2(_to_int16(sig["a_test"]), 16000).accepted)
            reject = verifier2(_to_int16(sig["other_b"]), 16000)
            self.assertFalse(reject.accepted)
            self.assertEqual(reject.reason, "mismatch")

    def test_numpy_backend_matches_stdlib_when_available(self) -> None:
        from aki_agent import voice_id as V

        if not V._numpy_available():
            self.skipTest("numpy unavailable")
        sig = _signals()
        emb_std = V.extract_embedding(sig["a1"], backend="stdlib")
        emb_np = V.extract_embedding(sig["a1"], backend="numpy")
        self.assertEqual(len(emb_std), len(emb_np))
        self.assertGreater(V.cosine_similarity(emb_std, emb_np), 0.999)

    def test_std_fft_helper(self) -> None:
        from aki_agent.voice_id import _fft_radix2

        values = [complex(math.cos(2 * math.pi * 3 * i / 16), 0.0) for i in range(16)]
        out = _fft_radix2(values)
        mags = [abs(c) for c in out]
        # 실수 코사인 입력은 3번·13번(공액 대칭) 빈에 피크가 함께 생긴다
        self.assertAlmostEqual(mags[3], 8.0, places=5)
        self.assertAlmostEqual(mags[13], 8.0, places=5)
        others = [m for i, m in enumerate(mags) if i not in (3, 13)]
        self.assertLess(max(others), 1e-6)

    def test_record_voice_samples_sync_stops_on_silence_and_cap(self) -> None:
        from aki_agent.tray_app import record_voice_samples_sync

        chunks = [_pcm_chunk(0, 1600)] + [_pcm_chunk(3000, 1600) for _ in range(3)] + [_pcm_chunk(0, 1600) for _ in range(20)]
        source = _ScriptedAudioSource(chunks)
        samples = record_voice_samples_sync(audio_factory=lambda: source, max_sec=5.0, silence_sec=0.2)
        self.assertTrue(source.closed)
        self.assertGreater(len(samples), 3 * 1600)
        self.assertLess(len(samples), 20 * 1600)

        # 최대 길이 제한
        long_chunks = [_pcm_chunk(3000, 1600) for _ in range(500)]
        source2 = _ScriptedAudioSource(long_chunks)
        samples2 = record_voice_samples_sync(audio_factory=lambda: source2, max_sec=1.0, silence_sec=1.0)
        self.assertEqual(len(samples2), 16000)

        # 마이크 열기 실패는 예외로 전달
        with self.assertRaises(RuntimeError):
            record_voice_samples_sync(audio_factory=lambda: _FailingAudioSource("no mic"))


# ---------------------------------------------------------------------------
# 6. AppearanceBridge
# ---------------------------------------------------------------------------


class TestAppearanceBridge(unittest.TestCase):
    def test_message_normalization_and_clamping(self) -> None:
        from aki_agent.appearance_bridge import build_state_message

        msg = build_state_message(base="talking", emotion="happy", duration_ms=4000, rms=0.42)
        self.assertEqual(
            msg, {"type": "appearance:state", "base": "talking", "emotion": "happy", "durationMs": 4000, "rms": 0.42}
        )
        self.assertEqual(build_state_message(base=" IDLE ", emotion="Sad").get("base"), "idle")
        self.assertEqual(build_state_message(emotion="SAD").get("emotion"), "sad")
        self.assertEqual(build_state_message(base="working", emotion="embarrassed").get("emotion"), "embarrassed")
        self.assertEqual(build_state_message(emotion="surprised").get("emotion"), "surprised")
        self.assertEqual(build_state_message(emotion="angry").get("emotion"), "angry")

        # RMS 클램프
        for raw, expect in ((0.42, 0.42), (-1.0, 0.0), (5, 1.0), ("0.5", 0.0), (True, 0.0), (float("nan"), 0.0), (float("inf"), 0.0), (None, 0.0)):
            self.assertEqual(build_state_message(rms=raw)["rms"], expect, repr(raw))

        # durationMs 검증: 0 이하는 유지(0), 잘못된 값은 기본 4000
        self.assertEqual(build_state_message(duration_ms=0)["durationMs"], 0)
        self.assertEqual(build_state_message(duration_ms=-100)["durationMs"], 0)
        self.assertEqual(build_state_message(duration_ms="4000")["durationMs"], 4000)
        self.assertEqual(build_state_message(duration_ms=float("nan"))["durationMs"], 4000)
        self.assertEqual(build_state_message(duration_ms=float("inf"))["durationMs"], 4000)
        self.assertEqual(build_state_message(duration_ms=True)["durationMs"], 4000)
        self.assertEqual(build_state_message(duration_ms=2500.5)["durationMs"], 2500.5)
        self.assertEqual(build_state_message(duration_ms=1500)["durationMs"], 1500)
        # 기본값
        self.assertEqual(build_state_message()["base"], "idle")
        self.assertEqual(build_state_message()["type"], "appearance:state")
        self.assertEqual(build_state_message()["durationMs"], 4000)

    def test_prototype_key_defense(self) -> None:
        from aki_agent.appearance_bridge import (
            EMOTIONS,
            PROTOTYPE_KEYS,
            build_state_message,
            is_prototype_key,
            safe_base,
            safe_emotion,
        )

        for key in ("constructor", "__proto__", "prototype", "toString", "valueOf", "hasOwnProperty", "__defineGetter__"):
            self.assertIn(key.lower(), PROTOTYPE_KEYS)
            self.assertTrue(is_prototype_key(key))
            msg = build_state_message(base=key, emotion=key, rms=0.5)
            self.assertEqual(msg["base"], "idle", key)
            self.assertEqual(msg["emotion"], "neutral", key)
            self.assertTrue(isinstance(msg["base"], str) and msg["base"] in ("idle", "talking", "working"))
            self.assertIn(msg["emotion"], EMOTIONS)
            self.assertEqual(safe_base(key.upper()), "idle")
            self.assertEqual(safe_emotion(key), "neutral")
        self.assertEqual(safe_base("__proto__"), "idle")
        self.assertEqual(safe_base(None), "idle")
        self.assertEqual(safe_base(123), "idle")
        self.assertEqual(safe_emotion(["happy"]), "neutral")

    def test_bridge_emit_subscribe_dispatch_and_state_file(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "outputs" / "hud" / "appearance_state.json"
            bridge = AppearanceBridge(state_path=state_path, clock=lambda: 12.5)
            got: list[dict] = []
            unsub = bridge.subscribe(got.append)

            def bad_cb(_msg):
                raise RuntimeError("subscriber boom")

            bridge.subscribe(bad_cb)
            msg = bridge.emit(base="talking", emotion="happy", duration_ms=1200, rms=0.75)
            self.assertEqual(msg["base"], "talking")
            self.assertEqual(msg["type"], "appearance:state")
            self.assertEqual(bridge.last_state, msg)
            self.assertEqual(bridge.last_emitted_at, 12.5)
            self.assertEqual(got[-1], msg)
            self.assertEqual(bridge.emit_count, 1)

            # 상태 파일(JSON 한 줄) 브리지
            self.assertTrue(state_path.is_file())
            file_msg = json.loads(state_path.read_text(encoding="utf-8").strip())
            self.assertEqual(file_msg, msg)
            self.assertEqual(len(state_path.read_text(encoding="utf-8").strip().splitlines()), 1)

            # dispatch: 문자열/딕트/잘못된 형식/프로토타입 키
            out = bridge.dispatch(json.dumps({"type": "appearance:state", "base": "working", "emotion": "sad", "rms": 2.0}))
            self.assertEqual(out["base"], "working")
            self.assertEqual(out["emotion"], "sad")
            self.assertEqual(out["rms"], 1.0)
            self.assertEqual(got[-1]["base"], "working")

            out2 = bridge.dispatch({"type": "appearance:state", "base": "constructor", "emotion": "__proto__", "rms": "x"})
            self.assertEqual(out2["base"], "idle")
            self.assertEqual(out2["emotion"], "neutral")
            self.assertEqual(out2["rms"], 0.0)

            self.assertIsNone(bridge.dispatch("{not json"))
            self.assertIsNone(bridge.dispatch({"type": "other:type", "base": "talking"}))
            self.assertIsNone(bridge.dispatch(["not", "a", "dict"]))
            self.assertIsNone(bridge.dispatch(None))

            # 해제 후에는 더 이상 받지 않는다
            unsub()
            before = len(got)
            bridge.emit(base="idle")
            self.assertEqual(len(got), before)

    def test_emit_wake_state_mapping(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge, base_from_wake_state

        self.assertEqual(base_from_wake_state("speaking"), "talking")
        self.assertEqual(base_from_wake_state("thinking"), "working")
        self.assertEqual(base_from_wake_state("listening"), "idle")
        self.assertEqual(base_from_wake_state("idle"), "idle")
        self.assertEqual(base_from_wake_state("disabled"), "idle")
        self.assertEqual(base_from_wake_state("__proto__"), "idle")
        self.assertEqual(base_from_wake_state(None), "idle")

        bridge = AppearanceBridge()
        self.assertEqual(bridge.emit_wake_state("speaking")["base"], "talking")
        self.assertEqual(bridge.emit_wake_state("thinking")["base"], "working")
        self.assertEqual(bridge.emit_wake_state("listening")["base"], "idle")
        self.assertEqual(bridge.to_json().count("\n"), 0)
        self.assertEqual(json.loads(bridge.to_json())["type"], "appearance:state")


# ---------------------------------------------------------------------------
# 7. HUD 순수 함수 · 소스 계약 · Qt offscreen
# ---------------------------------------------------------------------------


class TestHudPure(unittest.TestCase):
    def _snapshot(self, **over):
        snap = {
            "stats": {
                "cpu_percent": 12.3,
                "ram_used_gb": 8.2,
                "ram_total_gb": 16.0,
                "ram_percent": 51.2,
                "gpu": {"name": "NVIDIA GeForce RTX 3060", "vram_total_mb": 12288.0, "vram_used_mb": 3200.0},
            },
            "ollama_model": "qwen2.5:14b-instruct-q4_K_M",
            "wake": {"running": True, "state": "running", "device": "USB Mic", "restart_count": 2},
            "voice_id": {"enabled": True, "profile_registered": True, "threshold": 0.7},
        }
        snap.update(over)
        return snap

    def test_model_short_label(self) -> None:
        from aki_agent.hud_window import format_model_short_label

        self.assertEqual(format_model_short_label("qwen2.5:7b"), "7b")
        self.assertEqual(format_model_short_label("qwen2.5:14b-instruct-q4_K_M"), "14b")
        self.assertEqual(format_model_short_label("llama3:8b"), "8b")
        self.assertEqual(format_model_short_label("qwen2.5:7b-instruct"), "7b")
        self.assertEqual(format_model_short_label(""), "")
        self.assertEqual(format_model_short_label(None), "")
        self.assertEqual(format_model_short_label("phi3"), "")

    def test_build_panel_rows_full_and_missing(self) -> None:
        from aki_agent.hud_window import PANEL_LABELS, build_panel_rows, build_panel_text

        rows = build_panel_rows(self._snapshot())
        self.assertEqual([k for k, _ in rows], list(PANEL_LABELS))
        d = dict(rows)
        self.assertEqual(d["CPU"], "12%")
        self.assertIn("8.2 / 16.0 GB", d["RAM"])
        self.assertIn("51%", d["RAM"])
        self.assertIn("RTX 3060", d["GPU"])
        self.assertIn("3.1 / 12.0 GB", d["VRAM"])
        self.assertIn("14b", d["Ollama 모델"])
        self.assertIn("qwen2.5:14b", d["Ollama 모델"])
        self.assertIn("대기 중", d["호출어"])
        self.assertIn("재시작 2회", d["호출어"])
        self.assertIn("USB Mic", d["호출어"])
        self.assertEqual(d["Voice ID"], "ON (프로필 등록됨 · 0.70)")
        self.assertIn("Ollama 모델: 14b", build_panel_text(self._snapshot()))

        # GPU 없음 · 값 없음 · 호출어 꺼짐 · Voice ID 상태들
        snap2 = {
            "stats": {"gpu_error": "nvidia-smi를 찾을 수 없습니다"},
            "ollama_model": "qwen2.5:7b",
            "wake": {"running": False, "state": "stopped"},
            "voice_id": {"enabled": False, "profile_registered": False, "threshold": 0.7},
        }
        d2 = dict(build_panel_rows(snap2))
        self.assertEqual(d2["CPU"], "—")
        self.assertEqual(d2["RAM"], "—")
        self.assertIn("없음", d2["GPU"])
        self.assertIn("nvidia-smi", d2["GPU"])
        self.assertEqual(d2["VRAM"], "—")
        self.assertEqual(d2["Ollama 모델"], "7b · qwen2.5:7b")
        self.assertIn("꺼짐", d2["호출어"])
        self.assertEqual(d2["Voice ID"], "OFF")

        d3 = dict(
            build_panel_rows(
                {
                    "wake": {"state": "restarting", "restart_count": 4, "device": "Mic"},
                    "voice_id": {"enabled": True, "profile_registered": False, "threshold": 0.7},
                }
            )
        )
        self.assertIn("재시작 중", d3["호출어"])
        self.assertIn("재시작 4회", d3["호출어"])
        self.assertIn("프로필 미등록", d3["Voice ID"])

        # None/깨진 값에도 크래시 없음
        for bad in (None, {}, {"stats": "x", "wake": 1, "voice_id": []}, {"stats": {"cpu_percent": float("nan")}}):
            rows_bad = build_panel_rows(bad)
            self.assertEqual(len(rows_bad), len(PANEL_LABELS))

    def test_footer_badge_and_constants(self) -> None:
        from aki_agent.hud_window import (
            APPEARANCE_SLOT_BG,
            DEFAULT_REFRESH_MS,
            build_footer_text,
            build_state_badge_text,
        )

        self.assertEqual(APPEARANCE_SLOT_BG, "#00000000")
        self.assertGreaterEqual(DEFAULT_REFRESH_MS, 1000)
        self.assertLessEqual(DEFAULT_REFRESH_MS, 2000)
        self.assertIn("HANDS-FREE", build_footer_text({"wake": {"state": "paused"}}))
        self.assertIn("일시정지", build_footer_text({"wake": {"state": "paused"}}))
        self.assertEqual(build_state_badge_text("talking", "happy"), "말하는 중 · 기쁨")
        # 프로토타입 키도 안전한 기본값으로
        self.assertEqual(build_state_badge_text("constructor", "__proto__"), "대기 · 중립")
        self.assertEqual(build_state_badge_text(None, None), "대기 · 중립")

    def test_hud_module_is_voice_only_and_uses_v04_contract(self) -> None:
        from aki_agent import hud_window

        src = _strip_module_docstring((PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8"))
        self.assertIn('APPEARANCE_SLOT_BG = "#00000000"', src)
        self.assertIn("create_hud_window", src)
        self.assertIn("snapshot_provider", src)
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser"):
            self.assertNotIn(banned, src, banned)
        self.assertTrue(hasattr(hud_window, "create_hud_window"))
        self.assertTrue(hasattr(hud_window, "build_panel_rows"))


class TestHudWindowQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - Qt 없는 환경
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")

    def _snap(self):
        return {
            "stats": {
                "cpu_percent": 12.3,
                "ram_used_gb": 8.2,
                "ram_total_gb": 16.0,
                "ram_percent": 51.2,
                "gpu": {"name": "RTX 3060", "vram_total_mb": 12288.0, "vram_used_mb": 3200.0},
            },
            "ollama_model": "qwen2.5:7b",
            "wake": {"running": True, "state": "running", "device": "USB Mic", "restart_count": 2},
            "voice_id": {"enabled": True, "profile_registered": True, "threshold": 0.7},
        }

    def test_hud_window_refresh_timers_close_and_voice_only(self) -> None:
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

        from aki_agent.hud_window import PANEL_LABELS, create_hud_window

        calls = {"n": 0}

        def provider():
            calls["n"] += 1
            return self._snap()

        win = create_hud_window(provider, refresh_ms=300)
        try:
            self.assertEqual(win.refresh_interval_ms(), 300)
            self.assertEqual(win.appearance_slot.slot_background, "#00000000")
            self.assertFalse(win.appearance_slot.autoFillBackground())
            self.assertEqual(len(win.value_labels), len(PANEL_LABELS))
            # 텍스트 입력 위젯이 없다(보이스 전용)
            self.assertEqual(win.findChildren(QLineEdit), [])
            self.assertEqual(win.findChildren(QTextEdit), [])
            self.assertEqual(win.findChildren(QPlainTextEdit), [])

            win.show_and_raise()
            self.app.processEvents()
            self.assertTrue(win._refresh_timer.isActive())
            self.assertTrue(win.appearance_slot.is_animating())
            self.assertTrue(_wait_until(lambda: calls["n"] >= 1 and win.value_labels["CPU"].text() == "12%", timeout=4.0))
            self.assertIn("8.2 / 16.0 GB", win.value_labels["RAM"].text())
            self.assertIn("RTX 3060", win.value_labels["GPU"].text())
            self.assertIn("7b", win.value_labels["Ollama 모델"].text())
            self.assertIn("재시작 2회", win.value_labels["호출어"].text())
            self.assertIn("ON", win.value_labels["Voice ID"].text())
            self.assertIn("HANDS-FREE", win.footer_label.text())

            # 외형 상태 반영: 프로토타입 키·범위 밖 RMS도 안전하게 정규화
            win.apply_appearance_state({"base": "constructor", "emotion": "__proto__", "rms": 2.5})
            self.assertEqual(win.current_appearance(), {"base": "idle", "emotion": "neutral", "rms": 1.0})
            self.assertEqual(win.state_badge.text(), "대기 · 중립")
            win.apply_appearance_state({"base": "talking", "emotion": "happy", "rms": 0.3, "durationMs": 4000})
            self.assertEqual(win.current_appearance(), {"base": "talking", "emotion": "happy", "rms": 0.3})
            self.assertEqual(win.state_badge.text(), "말하는 중 · 기쁨")
            self.app.processEvents()

            # 닫으면 갱신·애니메이션 타이머가 모두 멈춘다
            win.close()
            self.app.processEvents()
            self.assertFalse(win._refresh_timer.isActive())
            self.assertFalse(win.appearance_slot.is_animating())
            count_after_close = calls["n"]
            end = time.monotonic() + 0.5
            while time.monotonic() < end:
                self.app.processEvents()
                time.sleep(0.02)
            self.assertEqual(calls["n"], count_after_close)
        finally:
            win.dispose()
            self.app.processEvents()

    def test_hud_window_bridge_and_provider_error(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge
        from aki_agent.hud_window import create_hud_window

        bridge = AppearanceBridge()
        win = create_hud_window(None, bridge=bridge)
        try:
            win.show_and_raise()
            self.app.processEvents()
            self.assertEqual(win.appearance_state["base"], "idle")
            bridge.emit(base="working", emotion="sad", rms=0.5)
            self.assertEqual(win.appearance_state["base"], "working")
            self.assertEqual(win.current_appearance(), {"base": "working", "emotion": "sad", "rms": 0.5})
            self.assertEqual(win.state_badge.text(), "작업 중 · 슬픔")
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

        # 공급자가 예외를 던져도 HUD는 죽지 않는다
        def boom():
            raise RuntimeError("stats boom")

        win2 = create_hud_window(boom, refresh_ms=300)
        try:
            win2.show_and_raise()
            self.app.processEvents()
            self.assertTrue(_wait_until(lambda: "error" in win2.last_snapshot, timeout=4.0))
            self.assertEqual(win2.value_labels["CPU"].text(), "—")
            win2.close()
            self.app.processEvents()
        finally:
            win2.dispose()
            self.app.processEvents()


# ---------------------------------------------------------------------------
# 8. TrayController 연계
# ---------------------------------------------------------------------------


class TestTrayControllerV140(unittest.TestCase):
    def _controller(self, root: Path, agent_json: dict | None = None):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        _copy_config_tree(root, agent_json=agent_json)
        cfg = load_config(base_dir=root)
        return TrayController(base_dir=root, cfg=cfg)

    def test_settings_voice_id_roundtrip_preserves_other_keys(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TraySettings, load_tray_settings, save_tray_settings

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.3.0", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            st = load_tray_settings(cfg)
            self.assertFalse(st.voice_id_enabled)
            self.assertAlmostEqual(st.voice_id_threshold, 0.70)
            st.voice_id_enabled = True
            st.voice_id_threshold = 1.5  # 클램프되어 저장
            saved = save_tray_settings(root, st)
            data = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertTrue(data["voice_id"]["enabled"])
            self.assertEqual(data["voice_id"]["threshold"], 0.98)
            # 기존 설정(호출어 등) 보존
            self.assertIn("phrases", data["wake_word"])
            cfg2 = load_config(base_dir=root)
            st2 = load_tray_settings(cfg2)
            self.assertTrue(st2.voice_id_enabled)
            self.assertEqual(st2.voice_id_threshold, 0.98)

    def test_voice_id_status_register_delete_and_hud_wake_snapshots(self) -> None:
        from aki_agent.system_stats import SystemStatsProvider

        sig = _signals()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl = self._controller(root)
            self.assertEqual(ctrl.voice_id_status()["enabled"], False)
            self.assertFalse(ctrl.voice_id_status()["profile_registered"])
            self.assertIsNone(ctrl.voice_id_verifier())  # 꺼져 있으면 검증기 없음

            # 3문장 미만은 거부
            ok, msg = ctrl.register_voice_id([[1, 2, 3]])
            self.assertFalse(ok)
            self.assertIn("3문장", msg)

            # 3문장 등록
            ints = [_to_int16(sig["a1"]), _to_int16(sig["a2"]), _to_int16(sig["a3"])]
            ok, msg = ctrl.register_voice_id(ints)
            self.assertTrue(ok, msg)
            self.assertIn("문장 3개", msg)
            st = ctrl.voice_id_status()
            self.assertTrue(st["profile_registered"])
            self.assertEqual(st["sentences"], 3)
            self.assertTrue((root / "config" / "voice_profile.json").is_file())

            # 켜면 검증기 생성
            ctrl.cfg.raw.setdefault("voice_id", {})["enabled"] = True
            verifier = ctrl.voice_id_verifier()
            self.assertIsNotNone(verifier)
            self.assertTrue(verifier(_to_int16(sig["a_test"]), 16000).accepted)
            self.assertFalse(verifier(_to_int16(sig["other_b"]), 16000).accepted)

            # HUD 스냅샷(수집기는 가짜로)
            ctrl._stats_provider = SystemStatsProvider(
                ttl_s=0.0,
                collector=lambda **kw: {
                    "cpu_percent": 33.0,
                    "ram_used_gb": 4.0,
                    "ram_total_gb": 16.0,
                    "ram_percent": 25.0,
                    "gpu": None,
                    "gpu_error": "nvidia-smi 없음",
                },
            )
            snap = ctrl.hud_snapshot()
            self.assertEqual(snap["stats"]["cpu_percent"], 33.0)
            self.assertEqual(snap["ollama_model"], ctrl.current_ollama_model())
            self.assertIn("wake", snap)
            self.assertIn("voice_id", snap)
            self.assertTrue(snap["voice_id"]["enabled"])
            self.assertTrue(snap["voice_id"]["profile_registered"])

            # wake.status 스냅샷(리스너 없음)
            ws = ctrl.wake_status_snapshot()
            self.assertFalse(ws["listener_running"])
            self.assertEqual(ws["state"], "stopped")
            self.assertEqual(ws["restart_count"], 0)
            self.assertTrue(ws["voice_id_enabled"])
            self.assertTrue(ws["voice_id_profile"])

            # 프로필 삭제
            ok_del, msg_del = ctrl.delete_voice_id_profile()
            self.assertTrue(ok_del, msg_del)
            self.assertFalse(ctrl.voice_id_status()["profile_registered"])
            ok_del2, _ = ctrl.delete_voice_id_profile()
            self.assertFalse(ok_del2)

    def test_wake_status_snapshot_with_fake_listener_and_create_listener_wiring(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl = self._controller(root)

            class _FakeListener:
                def __init__(self):
                    self.restart_history = [{"attempt": 1}, {"attempt": 2}]

                def diagnostics(self):
                    return {
                        "level": 0,
                        "active_device": "USB Fake Mic",
                        "requested_device": "USB Fake Mic",
                        "recent": [],
                        "running": True,
                        "paused": False,
                        "state": "restarting",
                        "last_error": "[WARN] 마이크 오류",
                        "stt": "speech_recognition",
                        "phrase_hits": 7,
                        "watchdog_enabled": True,
                        "restart_count": 2,
                        "last_restart_reason": "마이크 오류",
                    }

                def stop(self):
                    return None

            ctrl.wake_listener = _FakeListener()
            ws = ctrl.wake_status_snapshot()
            self.assertTrue(ws["listener_running"])
            self.assertEqual(ws["state"], "restarting")
            self.assertEqual(ws["device"], "USB Fake Mic")
            self.assertEqual(ws["restart_count"], 2)
            self.assertEqual(ws["last_restart_reason"], "마이크 오류")
            self.assertEqual(len(ws["recent_restarts"]), 2)
            self.assertEqual(ws["last_error"], "[WARN] 마이크 오류")
            self.assertEqual(ws["phrase_hits"], 7)

            # create_wake_listener: 이벤트 로거·워치독·Voice ID(꺼짐→None) 연결
            try:
                listener, msg = ctrl.create_wake_listener(
                    lambda t, p: None, stt_backend=_FakeSTT("아키야"), audio_factory=lambda: _ScriptedAudioSource([])
                )
                self.assertIsNotNone(listener, msg)
                self.assertIsNotNone(listener.event_logger)
                log_path = Path(td).resolve() / "logs" / "wake_word.log"
                self.assertEqual(Path(listener.event_logger.path).resolve(), log_path)
                self.assertTrue(listener.cfg.watchdog_enabled)
                self.assertIsNone(listener.voice_verifier)
                listener.start()
                self.assertTrue(_wait_until(lambda: not listener.is_running))
                ctrl.stop_wake_listener()  # 리스너 정지 + 로그 핸들 닫힘(Windows 파일 잠금 방지)
                self.assertIsNone(ctrl._wake_event_logger)
                self.assertTrue(log_path.is_file())
                text = log_path.read_text(encoding="utf-8")
                self.assertIn("start", text)
                self.assertIn("stop", text)
            finally:
                ctrl.close_wake_event_logger()


if __name__ == "__main__":
    unittest.main()
