"""aki-agent v1.20.0 테스트 — 🎙 마이크 수음 중지 버튼(항상 보임) + 호출어 오탐(대화 중 언급) 완화.

1. 버전/문서/체인지로그/README/PWA 계약(1.20.0)
2. `detect_wake` 판정 표 — 호출(문장 맨 앞) vs 언급(문장 중간·짧은 호출어 나열) · 옵션을 끄면 예전 동작
3. `WakeWordConfig` — `mention_guard`·`short_phrase_alone` 기본값 켜짐 · from_dict/to_dict 왕복
4. `WakeWordListener.mute()/unmute()` — 마이크 실제 닫힘(장치 close) · mute 중 STT 0건 · unmute 후 복귀 ·
   mute 중 `resume()` 무시 · 진단 `muted` 상태
5. 리스너 `mention_ignored` 카운터 — 문장 중간 언급은 STT 후에도 호출로 처리하지 않음
6. `WakeConversation` — 대기 중 언급은 무시, 듣는 중 문장 속 이름은 질문 그대로 처리
7. `TrayController` — `set_wake_muted`(applier 호출·실패 처리) · `wake_mic_state` · `hud_snapshot`/`wake_status_snapshot`의 muted
8. HTTP 종단 — `GET/POST /api/mic`(401 · CSRF 403 · 정상 · 400 · 503) + `/api/status`의 `mic`
9. PySide6 오프스크린 — HUD 헤더/로비 `micToggle` 버튼(모든 탭에서 보임 · 스냅샷 동기화 · 클릭 → set_mic_muted)
10. 폰 리모컨 웹 계약 — index.html 버튼 · app.js renderMicState/toggleMicMute · styles.css 터치 타깃 · sw.js 캐시
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any

import aki_agent
from aki_agent import wake_word as ww
from aki_agent.wake_word import (
    DEFAULT_FILLER_WORDS,
    WAKE_MATCH_OK,
    WAKE_REJECT_NOT_LEADING,
    WAKE_REJECT_SHORT_ALONE,
    WakeConversation,
    WakeWordConfig,
    WakeWordListener,
    detect_wake,
    phrase_is_vocative,
)

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_TOKEN = "v1196-secret-token-0123456789abcdef"
TEST_PIN = "482917"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 테스트용 가짜 오디오/STT (기존 v0.7.0 테스트와 같은 계약)
# ---------------------------------------------------------------------------
def _pcm_chunk(value: int, count: int) -> bytes:
    return b"".join(int(value).to_bytes(2, "little", signed=True) for _ in range(count))


class _ScriptedAudioSource:
    """정해진 청크를 순서대로 돌려주고, 다 쓰면 None(스트림 종료)을 돌려주는 가짜 마이크."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self.opened = False
        self.closed = False
        self.reads = 0

    def open(self) -> None:
        self.opened = True

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.5) -> bytes | None:
        self.reads += 1
        if not self._chunks:
            return None
        return self._chunks.pop(0)

    def close(self) -> None:
        self.closed = True


class _QueueAudioSource:
    """테스트가 계속 살아 있는 마이크처럼 청크를 넣어 주는 소스(무음 반복)."""

    def __init__(self) -> None:
        self.opened = False
        self.closed = False
        self.reads = 0
        self.closed_event = __import__("threading").Event()

    def open(self) -> None:
        self.opened = True

    def read_chunk(self, max_samples: int = 1600, timeout_sec: float = 0.05) -> bytes | None:
        self.reads += 1
        if self.closed:
            return None
        __import__("time").sleep(0.01)
        return _pcm_chunk(0, max_samples)

    def close(self) -> None:
        self.closed = True
        self.closed_event.set()


class _FakeSTT:
    name = "fake"

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.calls: list[bytes] = []

    def transcribe(self, wav_bytes: bytes) -> str:
        self.calls.append(wav_bytes)
        return self.text

    def close(self) -> None:
        return None


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _cfg(**overrides: Any) -> WakeWordConfig:
    base = dict(
        enabled=True,
        energy_threshold=500.0,
        silence_sec=0.2,
        max_phrase_sec=2.0,
        min_speech_sec=0.1,
        preroll_sec=0.05,
        cooldown_sec=0.0,
        resume_delay_sec=0.0,
        watchdog_enabled=False,
    )
    base.update(overrides)
    return WakeWordConfig(**base)


# ---------------------------------------------------------------------------
# 1. 버전/문서 계약
# ---------------------------------------------------------------------------
class TestV1196Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.20.0")
        example = _example()
        self.assertEqual(example["version"], "1.20.0")
        # 새 옵션은 코드 기본값(켜짐)으로 동작한다 — 기존 agent.json을 고치지 않아도 된다.
        self.assertNotIn("mention_guard", example["wake_word"])

        changelog = PKG_ROOT / "CHANGELOG_v1.20.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "마이크 수음",
            "micToggle",
            "mute()",
            "unmute()",
            "mention_guard",
            "short_phrase_alone",
            "detect_wake",
            "not_leading",
            "short_needs_alone",
            "mention_ignored",
            "/api/mic",
            "pc-remote-v1200",
            "오브",
            "트레이",
            "한계",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.20.0", readme)
        self.assertIn("v1.20.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.20.0.md", readme)
        self.assertIn("CHANGELOG_v1.19.5.md", readme)
        self.assertIn("mention_guard", readme)
        self.assertIn("/api/mic", readme)

        index = _web("index.html")
        self.assertIn("aki-agent v1.20.0", index)
        self.assertIn(">v1.20.0<", index)
        self.assertIn("btnMicToggle", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads(_web(name))
            self.assertIn("v1.20.0", manifest["description"])
        sw = _web("sw.js")
        self.assertIn("pc-remote-v1200", sw)
        self.assertNotIn("pc-remote-v1195", sw)


class TestV1196HudQss(unittest.TestCase):
    def test_mic_toggle_qss(self) -> None:
        from aki_agent import hud_window as hw

        qss = hw.build_hud_stylesheet()
        self.assertIn("QPushButton#micToggle", qss)
        start = qss.index("QPushButton#micToggle {")
        block = qss[start : qss.index("}", start)]
        self.assertIn("min-height: 14px;", block)
        self.assertIn("padding: 5px 12px;", block)
        self.assertIn("QPushButton#micToggle:checked", qss)
        checked_start = qss.index("QPushButton#micToggle:checked {")
        checked = qss[checked_start : qss.index("}", checked_start)]
        self.assertIn("background-color", checked)
        # 상태 문구 계약
        self.assertEqual(hw.MIC_BUTTON_ON_TEXT, "🎙 듣는 중")
        self.assertEqual(hw.MIC_BUTTON_MUTED_TEXT, "🔇 수음 중지")
        self.assertEqual(hw.WAKE_STATE_LABELS_KO["muted"], "수음 중지")


# ---------------------------------------------------------------------------
# 2. detect_wake 판정
# ---------------------------------------------------------------------------
class TestDetectWake(unittest.TestCase):
    def test_call_cases_match(self) -> None:
        cases = [
            ("아키야", "아키야", ""),
            ("  아키야!  ", "아키야", ""),
            ("아키야 오늘 뭐 해?", "아키야", "오늘 뭐 해?"),
            ("아 키 야", "아키야", ""),
            ("어, 아키야 뭐 해?", "아키야", "뭐 해?"),
            ("저기 아키야 불렀어", "아키야", "불렀어"),
            ("아키아 뭐해", "아키아", "뭐해"),
            ("아기야 불렀어?", "아기야", "불렀어?"),
            ("악기야!", "악기야", ""),
            ("아키", "아키", ""),
            ("AKI", "aki", ""),
        ]
        for text, phrase, remainder in cases:
            with self.subTest(text=text):
                det = detect_wake(text)
                self.assertTrue(det.matched, det)
                self.assertEqual(det.phrase, phrase)
                self.assertEqual(det.remainder, remainder)
                self.assertEqual(det.reason, WAKE_MATCH_OK)

    def test_mention_cases_are_ignored(self) -> None:
        # 문장 중간에 스친 호출어 — 피클과 통화하며 설명할 때의 상황
        mid_sentence = [
            "그런데 아키야 말이야",
            "오늘 날씨 알려줘 아키야",
            "아키가 아까 그랬어",
            "지금 아키 불렀어",
        ]
        for text in mid_sentence:
            with self.subTest(text=text):
                det = detect_wake(text)
                self.assertFalse(det.matched, det)
                self.assertIn(det.reason, (WAKE_REJECT_NOT_LEADING, WAKE_REJECT_SHORT_ALONE))
        # 조사가 붙어 호출어로 잡히지 않는 이름 언급은 아예 호출어가 아닌 것으로 본다
        self.assertEqual(detect_wake("내가 아키한테 물어봤어").reason, "no_phrase")
        # 맨 앞이라도 호격이 아닌 짧은 호출어 + 이어지는 문장 = 이름 언급
        for text in ("아키 뭐 해", "아키가 왔네", "aki is a name"):
            with self.subTest(text=text):
                det = detect_wake(text)
                self.assertFalse(det.matched, det)
                self.assertEqual(det.reason, WAKE_REJECT_SHORT_ALONE)
        # 아예 무관한 문장
        for text in ("오늘 날씨 어때?", "아키텍처가 멋있어", "음악이 좋아요", "", "   "):
            with self.subTest(text=text):
                det = detect_wake(text)
                self.assertFalse(det.matched, det)
                self.assertIn(det.reason, ("no_phrase", "empty"))

    def test_guards_can_be_turned_off(self) -> None:
        permissive = detect_wake(
            "오늘 날씨 알려줘 아키야", mention_guard=False, short_phrase_alone=False
        )
        self.assertTrue(permissive.matched)
        self.assertEqual(permissive.phrase, "아키야")
        self.assertEqual(permissive.remainder, "오늘 날씨 알려줘")
        bare = detect_wake("아키 뭐 해", mention_guard=False, short_phrase_alone=False)
        self.assertTrue(bare.matched)
        # 짧은 호출어 규칙만 끄기
        only_alone_off = detect_wake("아키 뭐 해", short_phrase_alone=False)
        self.assertTrue(only_alone_off.matched)
        self.assertFalse(detect_wake("그런데 아키 뭐 해", short_phrase_alone=False).matched)

    def test_phrase_is_vocative(self) -> None:
        for phrase in ("아키야", "아키아", "아기야", "악기야", "별이야"):
            self.assertTrue(phrase_is_vocative(phrase), phrase)
        for phrase in ("아키", "aki", "별이", ""):
            self.assertFalse(phrase_is_vocative(phrase), phrase)
        self.assertIn("어", DEFAULT_FILLER_WORDS)

    def test_reason_ko_is_korean(self) -> None:
        det = detect_wake("그런데 아키야 말이야")
        self.assertIn("호출로 보지 않았", det.reason_ko)


# ---------------------------------------------------------------------------
# 3. 설정
# ---------------------------------------------------------------------------
class TestWakeConfigOptions(unittest.TestCase):
    def test_defaults_are_on(self) -> None:
        cfg = WakeWordConfig()
        self.assertTrue(cfg.mention_guard)
        self.assertTrue(cfg.short_phrase_alone)

    def test_from_dict_to_dict_roundtrip(self) -> None:
        cfg = WakeWordConfig.from_dict({"mention_guard": False, "short_phrase_alone": "false"})
        self.assertFalse(cfg.mention_guard)
        self.assertFalse(cfg.short_phrase_alone)
        data = cfg.to_dict()
        self.assertFalse(data["mention_guard"])
        self.assertFalse(data["short_phrase_alone"])
        # 잘못된 값은 기본값(켜짐)으로 안전하게
        cfg2 = WakeWordConfig.from_dict({"mention_guard": None, "short_phrase_alone": ["x"]})
        self.assertTrue(cfg2.mention_guard)
        self.assertTrue(cfg2.short_phrase_alone)
        # 기존 wake_word dict(새 키 없음)도 그대로 동작
        legacy = WakeWordConfig.from_dict({"enabled": True, "phrases": ["아키야"]})
        self.assertTrue(legacy.mention_guard)


# ---------------------------------------------------------------------------
# 4·5. 리스너 — mute/unmute + mention_ignored
# ---------------------------------------------------------------------------
class TestListenerMute(unittest.TestCase):
    def test_mute_closes_microphone_and_unmute_resumes(self) -> None:
        created: list[_QueueAudioSource] = []

        def _factory() -> _QueueAudioSource:
            src = _QueueAudioSource()
            created.append(src)
            return src

        stt = _FakeSTT("아키야")
        listener = WakeWordListener(_cfg(), on_result=lambda t, p: None, stt_backend=stt, audio_factory=_factory)
        ok, msg = listener.start()
        self.assertTrue(ok, msg)
        self.assertTrue(_wait_until(lambda: created and created[0].opened))
        self.assertEqual(listener.listener_state, "running")

        listener.mute()
        first = created[0]
        self.assertTrue(listener.is_muted)
        self.assertFalse(listener.is_running)
        self.assertEqual(listener.listener_state, "muted")
        self.assertTrue(first.closed, "수음 중지 시 마이크 장치가 실제로 닫혀야 한다")
        self.assertEqual(listener.diagnostics()["state"], "muted")
        self.assertTrue(listener.diagnostics()["muted"])

        # mute 중에는 start()도 resume()도 마이크를 다시 열지 않는다.
        ok2, msg2 = listener.start()
        self.assertFalse(ok2)
        self.assertIn("수음", msg2)
        listener.resume()
        listener.resume(0.0)
        self.assertEqual(len(created), 1, "mute 중 resume()이 마이크를 다시 열면 안 된다")
        self.assertTrue(listener.is_muted)

        # unmute → 새 스트림이 열리고 호출어 감지가 다시 동작한다.
        ok3, msg3 = listener.unmute()
        self.assertTrue(ok3, msg3)
        self.assertTrue(_wait_until(lambda: len(created) == 2 and created[1].opened))
        self.assertFalse(listener.is_muted)
        self.assertEqual(listener.listener_state, "running")
        listener.stop()
        self.assertTrue(listener.diagnostics()["state"] in ("stopped", "muted"))

    def test_no_stt_calls_while_muted(self) -> None:
        chunks = (
            [_pcm_chunk(0, 1600) for _ in range(2)]
            + [_pcm_chunk(3000, 1600) for _ in range(2)]
            + [_pcm_chunk(0, 1600) for _ in range(3)]
        )
        stt = _FakeSTT("아키야 뭐해")
        results: list[tuple[str, str | None]] = []
        audio = _ScriptedAudioSource(chunks)
        listener = WakeWordListener(
            _cfg(), on_result=lambda t, p: results.append((t, p)), stt_backend=stt, audio_factory=lambda: audio
        )
        listener.mute()
        listener._process_segment([3000] * 1600)
        self.assertEqual(stt.calls, [], "수음 중지 상태에서는 STT 호출이 없어야 한다")
        self.assertEqual(results, [])
        # unmute + start 후에는 스크립트 오디오로 다시 감지된다
        listener.unmute()
        self.assertTrue(_wait_until(lambda: not listener.is_running))
        self.assertEqual(len(stt.calls), 1)
        self.assertEqual(results[0][1], "아키야")
        self.assertEqual(results[0][0], "아키야 뭐해")


class TestListenerMentionIgnored(unittest.TestCase):
    def test_mid_sentence_wake_word_is_not_reported_as_call(self) -> None:
        stt = _FakeSTT("그런데 아키야 말이야")
        results: list[tuple[str, str | None]] = []
        listener = WakeWordListener(
            _cfg(), on_result=lambda t, p: results.append((t, p)), stt_backend=stt
        )
        listener._process_segment([3000] * 1600)
        self.assertEqual(len(stt.calls), 1, "발화 자체는 인식한다")
        self.assertEqual(results, [("그런데 아키야 말이야", None)])
        self.assertEqual(listener.phrase_hits, 0)
        self.assertEqual(listener.mention_ignored, 1)
        self.assertEqual(listener.last_mention_ignored_reason, WAKE_REJECT_NOT_LEADING)
        self.assertEqual(listener.diagnostics()["mention_ignored"], 1)

    def test_real_call_still_counted(self) -> None:
        stt = _FakeSTT("아키야 오늘 뭐 해")
        results: list[tuple[str, str | None]] = []
        listener = WakeWordListener(
            _cfg(), on_result=lambda t, p: results.append((t, p)), stt_backend=stt
        )
        listener._process_segment([3000] * 1600)
        self.assertEqual(results, [("아키야 오늘 뭐 해", "아키야")])
        self.assertEqual(listener.phrase_hits, 1)
        self.assertEqual(listener.mention_ignored, 0)

    def test_options_off_restores_old_behaviour(self) -> None:
        stt = _FakeSTT("오늘 날씨 알려줘 아키야")
        results: list[tuple[str, str | None]] = []
        listener = WakeWordListener(
            _cfg(mention_guard=False, short_phrase_alone=False),
            on_result=lambda t, p: results.append((t, p)),
            stt_backend=stt,
        )
        listener._process_segment([3000] * 1600)
        self.assertEqual(results[0][1], "아키야")
        self.assertEqual(listener.mention_ignored, 0)


# ---------------------------------------------------------------------------
# 6. 대화 상태 머신
# ---------------------------------------------------------------------------
class TestConversationMentionGuard(unittest.TestCase):
    def _conv(self) -> tuple[WakeConversation, list[str]]:
        spoken: list[str] = []
        thought: list[str] = []
        conv = WakeConversation(
            _cfg(),
            speak_fn=spoken.append,
            think_fn=lambda text: thought.append(text) or f"대답: {text}",
            listener=None,
            task_runner=lambda fn: fn(),
            timer_factory=lambda delay, fn: None,
        )
        return conv, spoken

    def test_idle_mention_does_not_wake(self) -> None:
        conv, spoken = self._conv()
        self.assertFalse(conv.handle_speech("그런데 아키야 말이야", None))
        self.assertFalse(conv.visible)
        self.assertEqual(spoken, [])
        self.assertEqual(conv.on_wake_count, 0)
        self.assertTrue(conv.handle_speech("아키야", "아키야"))
        self.assertTrue(conv.visible)

    def test_listening_name_in_question_is_kept(self) -> None:
        conv, spoken = self._conv()
        conv.handle_wake("아키야")
        self.assertEqual(spoken, ["응, 불렀어?"])
        # 듣는 중 문장 속 '아키'는 질문의 일부 — 그대로 두뇌로 간다.
        self.assertTrue(conv.handle_speech("아키 뭐야", None))
        self.assertEqual(conv.last_user_text, "아키 뭐야")
        # 문장 앞 호출어는 떼고 질문만 보낸다.
        self.assertTrue(conv.handle_speech("아키야 오늘 몇 시야?", "아키야"))
        self.assertEqual(conv.last_user_text, "오늘 몇 시야?")


# ---------------------------------------------------------------------------
# 7. TrayController
# ---------------------------------------------------------------------------
class _FakeListener:
    def __init__(self) -> None:
        self.stopped = False
        self.active_device_name = "테스트 마이크"

    @property
    def is_running(self) -> bool:
        return not self.stopped

    def stop(self, timeout_sec: float = 1.5) -> None:
        self.stopped = True


class TestTrayControllerMic(unittest.TestCase):
    def _controller(self, root: Path):
        from aki_agent.tray_app import TrayController

        ctrl = TrayController(base_dir=root)
        return ctrl

    def _root(self, td: str) -> Path:
        root = Path(td)
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        return root

    def test_set_wake_muted_calls_applier_and_reports_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            ctrl = self._controller(root)
            calls: list[str] = []
            ctrl.wake_mute_applier = lambda: calls.append("applied")
            ctrl.wake_listener = _FakeListener()

            res = ctrl.set_wake_muted(True)
            self.assertTrue(res["ok"])
            self.assertEqual(calls, ["applied"])
            self.assertTrue(ctrl.wake_muted)
            self.assertEqual(res["state"], "muted")
            self.assertEqual(res["label"], "수음 중지")
            self.assertIn("마이크 수음", res["message"])

            res2 = ctrl.set_wake_muted(False)
            self.assertFalse(ctrl.wake_muted)
            self.assertEqual(calls, ["applied", "applied"])
            self.assertIn(res2["state"], ("listening", "stopped"))

    def test_applier_failure_is_reported_not_raised(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            ctrl = self._controller(root)

            def _boom() -> None:
                raise RuntimeError("전환 실패")

            ctrl.wake_mute_applier = _boom
            res = ctrl.set_wake_muted(True)
            self.assertFalse(res["ok"])
            self.assertIn("실패", res["message"])

    def test_snapshots_carry_muted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            ctrl = self._controller(root)
            ctrl.wake_mute_applier = lambda: None
            ctrl.wake_listener = _FakeListener()
            ctrl.set_wake_muted(True)
            snap = ctrl.hud_snapshot()
            self.assertTrue(snap["mic_muted"])
            self.assertTrue(snap["wake"]["muted"])
            self.assertFalse(snap["wake"]["running"])
            self.assertEqual(snap["wake"]["state"], "muted")
            status = ctrl.wake_status_snapshot()
            self.assertTrue(status["muted"])
            self.assertEqual(status["state"], "muted")


# ---------------------------------------------------------------------------
# 8. HTTP 종단 — /api/mic
# ---------------------------------------------------------------------------
class TestMicApi(unittest.TestCase):
    def _build(self, root: Path, *, state: dict | None = None, setter=None):
        from aki_agent.remote_api import RemoteAPIServer

        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        holder = {"muted": False}
        if state is not None:
            holder.update(state)

        def _provider() -> dict:
            return {
                "muted": holder["muted"],
                "enabled": True,
                "listening": not holder["muted"],
                "state": "muted" if holder["muted"] else "listening",
                "label": "수음 중지" if holder["muted"] else "듣는 중",
                "device": "테스트 마이크",
            }

        def _default_setter(muted: bool) -> dict:
            holder["muted"] = bool(muted)
            return {"ok": True, "message": "🔇 마이크 수음을 멈췄어요." if muted else "🎙 마이크 수음을 다시 켰어요."}

        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0},
            base_dir=root,
            audio_dir=root / "outputs" / "audio",
            screenshot_dir=root / "outputs" / "skydive",
            token=TEST_TOKEN,
            pairing_pin=TEST_PIN,
            status_provider=lambda: {"version": aki_agent.__version__},
            mic_state_provider=_provider,
            mic_muted_setter=setter if setter is not None else _default_setter,
        )
        return srv, holder

    def test_auth_and_csrf(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv, _holder = self._build(root)
            with srv:
                base = srv.base_url
                self.assertEqual(requests.get(f"{base}/api/mic", timeout=5).status_code, 401)
                self.assertEqual(requests.post(f"{base}/api/mic", json={"muted": True}, timeout=5).status_code, 401)
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}
                r_csrf = requests.post(
                    f"{base}/api/mic",
                    headers={**hdr, "Origin": "https://evil.example.com"},
                    json={"muted": True},
                    timeout=5,
                )
                self.assertEqual(r_csrf.status_code, 403)
                self.assertEqual(r_csrf.json()["error_code"], "csrf_origin_mismatch")

    def test_get_post_toggle_roundtrip_and_status_block(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv, holder = self._build(root)
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                r0 = requests.get(f"{base}/api/mic", headers=hdr, timeout=5)
                self.assertEqual(r0.status_code, 200)
                self.assertFalse(r0.json()["muted"])
                self.assertEqual(r0.json()["label"], "듣는 중")

                r1 = requests.post(f"{base}/api/mic", headers=hdr, json={"muted": True}, timeout=5)
                self.assertEqual(r1.status_code, 200)
                body = r1.json()
                self.assertTrue(body["ok"])
                self.assertTrue(body["muted"])
                self.assertEqual(body["state"], "muted")
                self.assertIn("수음", body["message"])
                self.assertTrue(holder["muted"])

                st = requests.get(f"{base}/api/status", headers=hdr, timeout=5).json()
                self.assertTrue(st["mic"]["muted"])

                r2 = requests.post(f"{base}/api/mic", headers=hdr, json={"muted": False}, timeout=5)
                self.assertEqual(r2.status_code, 200)
                self.assertFalse(r2.json()["muted"])
                self.assertFalse(holder["muted"])

    def test_invalid_payload_400(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv, holder = self._build(root)
            with srv:
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                for payload in ({}, {"muted": None}, {"muted": [1]}, {"muted": "maybe"}, {"on": True}):
                    with self.subTest(payload=payload):
                        r = requests.post(f"{srv.base_url}/api/mic", headers=hdr, json=payload, timeout=5)
                        self.assertEqual(r.status_code, 400)
                        self.assertEqual(r.json()["error_code"], "invalid_muted")
                self.assertFalse(holder["muted"])

    def test_setter_missing_is_503(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            from aki_agent.remote_api import RemoteAPIServer

            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                token=TEST_TOKEN,
                pairing_pin=TEST_PIN,
            )
            with srv:
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                r = requests.post(f"{srv.base_url}/api/mic", headers=hdr, json={"muted": True}, timeout=5)
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()["error_code"], "mic_unavailable")
                # 콜백이 없어도 GET은 안전한 기본값을 돌려준다
                g = requests.get(f"{srv.base_url}/api/mic", headers=hdr, timeout=5)
                self.assertEqual(g.status_code, 200)
                self.assertFalse(g.json()["muted"])


# ---------------------------------------------------------------------------
# 9. PySide6 오프스크린 — HUD 버튼
# ---------------------------------------------------------------------------
class TestHudMicButtonQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - Qt 없는 환경
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")

    def _make(self, *, muted: bool = False, actions: dict | None = None):
        from aki_agent.hud_window import create_hud_window

        data = {
            "version": aki_agent.__version__,
            "persona_tone": "default",
            "mic_muted": muted,
            "wake": {
                "running": not muted,
                "paused": False,
                "muted": muted,
                "state": "muted" if muted else "running",
                "device": "테스트 마이크",
            },
            "voice_output_volume": 1.0,
        }
        win = create_hud_window(lambda: data, refresh_ms=600000, base_dir=PKG_ROOT, actions=actions)
        win.resize(860, 600)
        win.show()
        for _ in range(10):
            self.app.processEvents()
        win.apply_snapshot(data)
        for _ in range(10):
            self.app.processEvents()
        return win

    def test_button_exists_in_header_and_lobby_and_all_tabs(self) -> None:
        from aki_agent.hud_window import MIC_BUTTON_ON_TEXT

        win = self._make()
        try:
            self.assertEqual(win.mic_button.text(), MIC_BUTTON_ON_TEXT)
            self.assertFalse(win.mic_button.isChecked())
            self.assertTrue(win.mic_button.isVisible())
            self.assertIsNotNone(win.lobby_mic_button)
            self.assertEqual(win.lobby_mic_button.text(), MIC_BUTTON_ON_TEXT)
            # 모든 탭에서 헤더 버튼이 그대로 보인다(숨김 없음)
            for tid in ("home", "voice", "settings", "update", "logs"):
                self.assertTrue(win.show_tab(tid), tid)
                for _ in range(3):
                    self.app.processEvents()
                self.assertTrue(win.mic_button.isVisible(), tid)
        finally:
            win.dispose()
            self.app.processEvents()

    def test_snapshot_syncs_muted_label_and_footer(self) -> None:
        from aki_agent.hud_window import MIC_BUTTON_MUTED_TEXT

        win = self._make(muted=True)
        try:
            self.assertTrue(win.mic_muted)
            self.assertTrue(win.mic_button.isChecked())
            self.assertEqual(win.mic_button.text(), MIC_BUTTON_MUTED_TEXT)
            self.assertEqual(win.lobby_mic_button.text(), MIC_BUTTON_MUTED_TEXT)
            self.assertIn("수음 중지", win.footer_label.text())
            chip = win.chip_labels["wake"].text()
            self.assertIn("수음 중지", chip)
            # 다시 켜짐으로 돌아오면 문구도 원복
            win.apply_snapshot({"mic_muted": False, "wake": {"running": True, "muted": False, "state": "running"}})
            for _ in range(5):
                self.app.processEvents()
            self.assertFalse(win.mic_button.isChecked())
            self.assertEqual(win.mic_button.text(), "🎙 듣는 중")
        finally:
            win.dispose()
            self.app.processEvents()

    def test_click_calls_set_mic_muted_action(self) -> None:
        calls: list[bool] = []

        def _action(muted: bool) -> dict:
            calls.append(bool(muted))
            return {"ok": True, "muted": bool(muted), "message": "전환됨"}

        win = self._make(actions={"set_mic_muted": _action})
        try:
            win.mic_button.click()
            self.app.processEvents()
            self.assertEqual(calls, [True])
            self.assertTrue(win.mic_button.isChecked())
            self.assertEqual(win.mic_button.text(), "🔇 수음 중지")
            win.lobby_mic_button.click()
            self.app.processEvents()
            self.assertEqual(calls, [True, False])
            self.assertFalse(win.mic_button.isChecked())
        finally:
            win.dispose()
            self.app.processEvents()

    def test_click_without_action_reverts_and_warns(self) -> None:
        win = self._make()
        try:
            win.mic_button.click()
            self.app.processEvents()
            self.assertFalse(win.mic_button.isChecked(), "액션이 없으면 실제 상태로 되돌린다")
            self.assertTrue(win.status_line_label.text())
            # 수음 중지 상태에서 '호출어 재시작'은 마이크를 다시 켜는 쪽으로 동작한다
            calls: list[bool] = []
            win._actions["set_mic_muted"] = lambda m: calls.append(bool(m)) or {"ok": True, "muted": bool(m)}
            win._set_mic_muted(True)
            win._on_restart_wake_clicked()
            self.assertEqual(calls, [True, False])
        finally:
            win.dispose()
            self.app.processEvents()


# ---------------------------------------------------------------------------
# 10. 폰 리모컨 웹 계약
# ---------------------------------------------------------------------------
class TestPhoneRemoteMicUi(unittest.TestCase):
    def test_html_button_and_js_contract(self) -> None:
        index = _web("index.html")
        self.assertIn('id="btnMicToggle"', index)
        self.assertIn('id="micToggleText"', index)
        self.assertIn('id="micHint"', index)
        self.assertIn("mic-row", index)

        js = _web("app.js")
        for token in ("function renderMicState", "async function toggleMicMute", '"/api/mic"', "btnMicToggle", "micBusy"):
            self.assertIn(token, js, token)
        self.assertIn("renderMicState(data.mic", js)
        self.assertIn('$("btnMicToggle").onclick = toggleMicMute;', js)

        css = _web("styles.css")
        for token in (".mic-row", ".mic-row .toggle-pill", "min-height: 44px", ".toggle-pill.muted"):
            self.assertIn(token, css, token)

        sw = _web("sw.js")
        self.assertIn("pc-remote-v1200", sw)


if __name__ == "__main__":
    unittest.main()
