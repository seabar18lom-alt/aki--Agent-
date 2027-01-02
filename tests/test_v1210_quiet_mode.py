"""aki-agent v1.22.0 테스트 — 🌙 밤 조용 모드(모니터 끄기/켜기 + 시스템 음소거).

1. 버전/문서/체인지로그/README/PWA 계약(1.22.0)
2. 값 검증 — monitor(off/on/keep) · mute(true/false/keep) · volume(0~1) · 모르는 키 거부
3. monitor_power — 주입 sender로 성공/4초 제한/예외/비-Windows
4. apply_audio — 읽기→설정→재읽기 검증 · 폴백 · 실패 시 토글 금지(코드 검사)
5. QuietController — 켜기/끄기/모니터만/음소거만/볼륨만/부분 실패/비-Windows · status 읽기 전용
6. JobWatcher — quiet.status · quiet.set (화이트리스트·성공·실패 사유·모르는 키)
7. HTTP API — GET/POST /api/quiet (401 · CSRF 403 · 400 · 403 · 500 · 501 · 성공 후 반영)
8. 폰 리모컨 PWA 계약 — index.html · app.js · styles.css · sw.js
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

import aki_agent
from aki_agent import quiet_mode as qm
from aki_agent.quiet_mode import QuietActionError, QuietController, QuietValueError, apply_audio, monitor_power

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_TOKEN = "v1220-secret-token-0123456789abcdef"
TEST_PIN = "593817"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


def _quiet_source() -> str:
    return (PKG_ROOT / "aki_agent" / "quiet_mode.py").read_text(encoding="utf-8")


def _quiet_code_only() -> str:
    """설명(docstring·주석)을 뺀 실제 코드 토큰만 돌려준다 — 산문에 금지어를 "안 쓴다"고 적은 것은 허용."""
    import io
    import tokenize

    out: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(_quiet_source()).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING, tokenize.NL, tokenize.NEWLINE):
            continue
        out.append(tok.string)
    return " ".join(out)


# ---------------------------------------------------------------------------
# 1. 버전 · 문서 계약
# ---------------------------------------------------------------------------
class TestV1210Contract(unittest.TestCase):
    def test_version_and_example_keys(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.22.0")
        example = _example()
        self.assertEqual(example["version"], "1.22.0")
        self.assertTrue(example["remote_api"]["deck_allow_quiet"])
        self.assertIn("quiet", example["remote_api"]["note"])
        self.assertIn("deck_allow_quiet", example["remote_api"]["note"])

    def test_changelog_and_readme_and_pwa(self) -> None:
        changelog = PKG_ROOT / "CHANGELOG_v1.22.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "밤 조용 모드",
            "quiet_mode.py",
            "quiet.status",
            "quiet.set",
            "/api/quiet",
            "SC_MONITORPOWER",
            "IAudioEndpointVolume",
            "verified",
            "VK_VOLUME_MUTE",
            "deck_allow_quiet",
            "pc-remote-v1220",
            "한계",
        ):
            self.assertIn(token, text, token)
        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("v1.22.0", readme)
        self.assertIn("quiet.status", readme)
        self.assertIn("/api/quiet", readme)
        self.assertIn("CHANGELOG_v1.22.0.md", readme)
        self.assertIn("1.22.0", _web("index.html"))
        self.assertIn("1.22.0", _web("manifest.json"))
        self.assertIn("1.22.0", _web("manifest.webmanifest"))
        self.assertIn("pc-remote-v1220", _web("sw.js"))
        self.assertNotIn("pc-remote-v1200", _web("sw.js"))


# ---------------------------------------------------------------------------
# 2. 값 검증
# ---------------------------------------------------------------------------
class TestQuietValues(unittest.TestCase):
    def test_normalize_monitor(self) -> None:
        self.assertEqual(qm.normalize_monitor(None), "keep")
        self.assertEqual(qm.normalize_monitor("off"), "off")
        self.assertEqual(qm.normalize_monitor("ON"), "on")
        self.assertEqual(qm.normalize_monitor(" keep "), "keep")
        for bad in ("toggle", "", True, 2, ["off"]):
            with self.subTest(bad=bad):
                with self.assertRaises(QuietValueError):
                    qm.normalize_monitor(bad)

    def test_normalize_mute(self) -> None:
        self.assertIs(qm.normalize_mute(True), True)
        self.assertIs(qm.normalize_mute(False), False)
        self.assertIsNone(qm.normalize_mute(None))
        self.assertIsNone(qm.normalize_mute("keep"))
        self.assertIs(qm.normalize_mute("1"), True)
        self.assertIs(qm.normalize_mute("true"), True)
        self.assertIs(qm.normalize_mute("on"), True)
        self.assertIs(qm.normalize_mute("0"), False)
        self.assertIs(qm.normalize_mute("false"), False)
        self.assertIs(qm.normalize_mute("off"), False)
        for bad in ("maybe", "", 2, [1], {"a": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(QuietValueError):
                    qm.normalize_mute(bad)

    def test_normalize_volume(self) -> None:
        self.assertIsNone(qm.normalize_volume(None))
        self.assertEqual(qm.normalize_volume(0), 0.0)
        self.assertEqual(qm.normalize_volume(1), 1.0)
        self.assertEqual(qm.normalize_volume("0.25"), 0.25)
        self.assertEqual(qm.normalize_volume(0.12345), 0.123)
        for bad in (-0.01, 1.01, float("nan"), float("inf"), True, "loud", [0.5]):
            with self.subTest(bad=bad):
                with self.assertRaises(QuietValueError):
                    qm.normalize_volume(bad)

    def test_parse_quiet_set(self) -> None:
        self.assertEqual(
            qm.parse_quiet_set({"monitor": "off", "mute": True}),
            {"monitor": "off", "mute": True, "volume": None},
        )
        self.assertEqual(
            qm.parse_quiet_set({"monitor": "keep", "mute": "keep", "volume": 0.2}),
            {"monitor": "keep", "mute": None, "volume": 0.2},
        )
        # 바꿀 동작 없음 · 모르는 키 거부
        for payload in ({}, {"monitor": "keep", "mute": "keep"}):
            with self.subTest(payload=payload):
                with self.assertRaises(QuietValueError):
                    qm.parse_quiet_set(payload)
        with self.assertRaises(QuietValueError) as cm:
            qm.parse_quiet_set({"monitor": "off", "action": "shutdown"})
        self.assertIn("action", str(cm.exception))


# ---------------------------------------------------------------------------
# 3. 모니터 끄기/켜기
# ---------------------------------------------------------------------------
class TestMonitorPower(unittest.TestCase):
    def test_default_limit_is_4_seconds(self) -> None:
        self.assertEqual(qm.MONITOR_WAIT_SEC, 4.0)

    def test_success_records_return_value(self) -> None:
        seen: list[int] = []

        def sender(lparam: int) -> int:
            seen.append(lparam)
            return 1

        out = monitor_power(qm.MONITOR_OFF, sender=sender)
        self.assertEqual(seen, [2])
        self.assertEqual(out["action"], "off")
        self.assertEqual(out["lparam"], 2)
        self.assertTrue(out["ok_sent"])
        self.assertTrue(out["completed"])
        self.assertEqual(out["return_value"], 1)
        self.assertIsInstance(out["elapsed_ms"], int)
        self.assertEqual(out["error"], "")

        out_on = monitor_power(qm.MONITOR_ON, sender=sender)
        self.assertEqual(seen, [2, -1])
        self.assertEqual(out_on["action"], "on")

    def test_timeout_is_honored_and_still_ok_sent(self) -> None:
        import time

        def slow_sender(_lparam: int) -> int:
            time.sleep(0.4)
            return 1

        t0 = time.time()
        out = monitor_power(qm.MONITOR_OFF, sender=slow_sender, timeout_sec=0.05)
        elapsed = time.time() - t0
        self.assertLess(elapsed, 0.35, "제한 시간 안에 돌아와야 한다")
        self.assertFalse(out["completed"])
        self.assertTrue(out["ok_sent"])
        self.assertIn("did not return", out["error"])
        self.assertIsNone(out["return_value"])

    def test_sender_error_reports_failure(self) -> None:
        def boom(_lparam: int) -> int:
            raise OSError("SendMessageW failed")

        out = monitor_power(qm.MONITOR_OFF, sender=boom)
        self.assertTrue(out["completed"])
        self.assertFalse(out["ok_sent"])
        self.assertIn("OSError", out["error"])

    def test_non_windows_is_reported(self) -> None:
        out = monitor_power(qm.MONITOR_OFF, platform_name="linux")
        self.assertFalse(out["ok_sent"])
        self.assertFalse(out["completed"])
        self.assertIn("not windows", out["error"])


# ---------------------------------------------------------------------------
# 4. 시스템 음소거 — 읽기→설정→재읽기 · 폴백 · 토글 금지
# ---------------------------------------------------------------------------
class TestApplyAudio(unittest.TestCase):
    def test_verify_success_and_mismatch(self) -> None:
        def ok_attempt(want_mute, want_volume):
            return {
                "method": "fake",
                "mute_before": False,
                "mute_after": bool(want_mute) if want_mute is not None else False,
                "volume_before": 0.04,
                "volume_after": 0.04 if want_volume is None else want_volume,
            }

        out = apply_audio(True, None, attempts=[("fake", ok_attempt)])
        self.assertTrue(out["verified"])
        self.assertEqual(out["mute_before"], False)
        self.assertEqual(out["mute_after"], True)
        self.assertEqual(out["errors"], [])

        # 설정한 뒤 다시 읽은 값이 요청과 다르면 verified=false (조용히 성공으로 넘기지 않는다)
        def lying_attempt(want_mute, want_volume):
            return {"method": "fake", "mute_before": False, "mute_after": False, "volume_before": 0.5, "volume_after": 0.5}

        bad = apply_audio(True, None, attempts=[("fake", lying_attempt)])
        self.assertFalse(bad["verified"])

        # 읽기만(None) → 읽기 성공이면 verified=true
        ro = apply_audio(None, None, attempts=[("fake", ok_attempt)])
        self.assertTrue(ro["verified"])
        self.assertIsNone(ro["requested_mute"])

    def test_fallback_to_second_attempt_records_first_error(self) -> None:
        calls: list[str] = []

        def pycaw_fail(_m, _v):
            calls.append("pycaw")
            raise OSError("pycaw hr=0x80070005")

        def com_ok(want_mute, want_volume):
            calls.append("com")
            return {"method": "ctypes-com", "mute_before": False, "mute_after": True, "volume_before": 0.04, "volume_after": 0.04}

        out = apply_audio(True, None, attempts=[("pycaw", pycaw_fail), ("ctypes-com", com_ok)])
        self.assertEqual(calls, ["pycaw", "com"])
        self.assertEqual(out["method"], "ctypes-com")
        self.assertTrue(out["verified"])
        self.assertTrue(any("pycaw" in e for e in out["errors"]))

    def test_all_failures_reported_without_toggle_fallback(self) -> None:
        def fail(name):
            def _fn(_m, _v):
                raise OSError(f"{name} blocked")

            return _fn

        out = apply_audio(True, None, attempts=[("pycaw", fail("pycaw")), ("ctypes-com", fail("com"))])
        self.assertFalse(out["verified"])
        self.assertIsNone(out["mute_after"])
        self.assertEqual(len(out["errors"]), 2)
        self.assertIn("pycaw", out["errors"][0])
        self.assertIn("ctypes-com", out["errors"][1])

    def test_non_windows_is_reported(self) -> None:
        out = apply_audio(True, None, platform_name="linux")
        self.assertFalse(out["verified"])
        self.assertTrue(any("not windows" in e for e in out["errors"]))

    def test_no_keyboard_toggle_code_exists(self) -> None:
        code = _quiet_code_only()
        self.assertNotIn("VK_VOLUME_MUTE", code)
        self.assertNotIn("keybd_event", code)
        self.assertNotIn("SendInput", code)
        self.assertNotIn("VK_VOLUME", code)


# ---------------------------------------------------------------------------
# 5. QuietController
# ---------------------------------------------------------------------------
class _Rig:
    """PC 없이 QuietController를 검증하는 가짜 모니터·오디오."""

    def __init__(self, *, muted: bool = False, volume: float = 0.04, monitor_ok: bool = True, audio_ok: bool = True) -> None:
        self.muted = bool(muted)
        self.volume = float(volume)
        self.monitor_ok = bool(monitor_ok)
        self.audio_ok = bool(audio_ok)
        self.monitor_calls: list[int] = []
        self.audio_calls: list[tuple[Any, Any]] = []

    def monitor_fn(self, lparam: int) -> dict:
        self.monitor_calls.append(lparam)
        action = "off" if lparam == qm.MONITOR_OFF else "on"
        return {
            "action": action,
            "lparam": lparam,
            "ok_sent": self.monitor_ok,
            "completed": self.monitor_ok,
            "return_value": 1 if self.monitor_ok else None,
            "elapsed_ms": 5,
            "error": "" if self.monitor_ok else "SendMessageW error (test)",
        }

    def audio_fn(self, want_mute: Any, want_volume: Any) -> dict:
        self.audio_calls.append((want_mute, want_volume))
        if not self.audio_ok:
            return {
                "method": "ctypes-com",
                "mute_before": None,
                "mute_after": None,
                "volume_before": None,
                "volume_after": None,
                "verified": False,
                "errors": ["ctypes-com: OSError: GetMute hr=0x80070005"],
            }
        before = bool(self.muted)
        vol_before = self.volume
        if want_mute is not None:
            self.muted = bool(want_mute)
        if want_volume is not None:
            self.volume = float(want_volume)
        return {
            "method": "ctypes-com",
            "mute_before": before,
            "mute_after": bool(self.muted),
            "volume_before": vol_before,
            "volume_after": self.volume,
            "verified": True,
            "errors": [],
        }

    def controller(self) -> QuietController:
        return QuietController(monitor_fn=self.monitor_fn, audio_fn=self.audio_fn, platform_name="win32")


class TestQuietController(unittest.TestCase):
    def test_status_is_read_only(self) -> None:
        rig = _Rig(muted=True, volume=0.35)
        ctrl = rig.controller()
        st = ctrl.status()
        self.assertTrue(st["ok"])
        self.assertTrue(st["verified"])
        self.assertTrue(st["muted"])
        self.assertEqual(st["volume"], 0.35)
        self.assertEqual(st["label"], "음소거됨")
        self.assertFalse(st["quiet_on"])
        self.assertIsNone(st["last_monitor"])
        self.assertEqual(rig.monitor_calls, [])
        self.assertEqual(rig.audio_calls, [(None, None)])

    def test_set_quiet_on_then_off(self) -> None:
        rig = _Rig(muted=False, volume=0.04)
        ctrl = rig.controller()

        on = ctrl.set(monitor="off", mute=True)
        self.assertTrue(on["ok"])
        self.assertEqual(rig.monitor_calls, [2])
        self.assertEqual(rig.audio_calls[-1], (True, None))
        self.assertTrue(on["muted"])
        self.assertTrue(on["quiet_on"])
        self.assertEqual(on["last_monitor"]["action"], "off")
        self.assertIn("조용 모드 켜짐", on["message"])
        self.assertEqual(on["monitor"]["action"], "off")

        st = ctrl.status()
        self.assertTrue(st["quiet_on"])
        self.assertEqual(st["last_monitor"]["action"], "off")

        off = ctrl.set(monitor="on", mute=False)
        self.assertTrue(off["ok"])
        self.assertEqual(rig.monitor_calls, [2, -1])
        self.assertEqual(rig.audio_calls[-1], (False, None))
        self.assertFalse(off["muted"])
        self.assertFalse(off["quiet_on"])
        self.assertEqual(off["last_monitor"]["action"], "on")
        self.assertIn("조용 모드 꺼짐", off["message"])

    def test_mute_only_does_not_touch_monitor(self) -> None:
        rig = _Rig()
        ctrl = rig.controller()
        res = ctrl.set(monitor="keep", mute=True)
        self.assertTrue(res["ok"])
        self.assertEqual(rig.monitor_calls, [])
        self.assertEqual(rig.audio_calls[-1], (True, None))
        self.assertEqual(res["monitor"]["action"], "keep")
        self.assertIn("음소거", res["message"])
        self.assertFalse(res["quiet_on"])

    def test_monitor_only_keeps_audio_state(self) -> None:
        rig = _Rig(muted=True, volume=0.2)
        ctrl = rig.controller()
        res = ctrl.set(monitor="off", mute="keep")
        self.assertTrue(res["ok"])
        self.assertEqual(rig.monitor_calls, [2])
        self.assertEqual(rig.audio_calls[-1], (None, None))
        self.assertTrue(res["muted"])
        self.assertTrue(res["quiet_on"])
        self.assertEqual(res["volume"], 0.2)

    def test_volume_only(self) -> None:
        rig = _Rig(volume=0.8)
        ctrl = rig.controller()
        res = ctrl.set(monitor="keep", mute="keep", volume=0.25)
        self.assertTrue(res["ok"])
        self.assertEqual(rig.monitor_calls, [])
        self.assertEqual(rig.audio_calls[-1], (None, 0.25))
        self.assertEqual(res["volume"], 0.25)
        self.assertIn("25%", res["message"])

    def test_partial_failure_is_reported_honestly(self) -> None:
        rig = _Rig(audio_ok=False, monitor_ok=True)
        ctrl = rig.controller()
        with self.assertRaises(QuietActionError) as cm:
            ctrl.set(monitor="off", mute=True)
        err = cm.exception
        self.assertEqual(err.error_code, "quiet_failed")
        self.assertEqual(err.status_code, 500)
        self.assertIn("모니터 끄기 신호는 보냈지만", err.message)
        self.assertIn("음소거", err.message)
        self.assertTrue(err.detail.get("monitor", {}).get("ok_sent"))
        self.assertEqual(rig.monitor_calls, [2])
        # last_monitor는 실제로 보낸 것만 기록한다
        self.assertEqual(ctrl.status()["last_monitor"]["action"], "off")

    def test_monitor_failure_is_not_recorded_as_sent(self) -> None:
        rig = _Rig(monitor_ok=False)
        ctrl = rig.controller()
        with self.assertRaises(QuietActionError) as cm:
            ctrl.set(monitor="off", mute="keep")
        err = cm.exception
        self.assertEqual(err.error_code, "quiet_failed")
        self.assertIn("모니터 off", err.message)
        self.assertIsNone(ctrl.status()["last_monitor"])

    def test_non_windows_reports_unsupported(self) -> None:
        ctrl = QuietController(platform_name="linux")
        self.assertFalse(ctrl.supported())
        st = ctrl.status()
        self.assertFalse(st["ok"])
        self.assertFalse(st["supported"])
        self.assertIsNone(st["muted"])
        self.assertEqual(st["label"], "확인 불가")
        self.assertTrue(any("not windows" in e for e in st["errors"]))
        with self.assertRaises(QuietActionError) as cm:
            ctrl.set(monitor="off", mute=True)
        self.assertEqual(cm.exception.error_code, "unsupported_platform")
        self.assertEqual(cm.exception.status_code, 501)

    def test_invalid_values_raise_value_error(self) -> None:
        ctrl = _Rig().controller()
        for kwargs in ({"monitor": "toggle"}, {"mute": "maybe"}, {"volume": 2}, {"monitor": "keep", "mute": "keep"}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(QuietValueError):
                    ctrl.set(**kwargs)

    def test_module_never_touches_shutdown_or_tapo(self) -> None:
        code = _quiet_code_only().lower()
        for forbidden in (
            "shutdown",
            "tapo",
            "smartthings",
            "setsuspendstate",
            "lockworkstation",
            "system",
            "subprocess",
            "popen",
        ):
            self.assertNotIn(forbidden, code, forbidden)


# ---------------------------------------------------------------------------
# 6. JobWatcher 원격 액션 — quiet.status · quiet.set
# ---------------------------------------------------------------------------
class TestJobWatcherQuiet(unittest.TestCase):
    def _watcher(self, root: Path, ctrl: QuietController | None = None):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher({}, base_dir=root, quiet_controller=ctrl)

    def test_whitelist_contains_quiet_actions(self) -> None:
        from aki_agent.job_watcher import ALLOWED_ACTIONS

        self.assertIn("quiet.status", ALLOWED_ACTIONS)
        self.assertIn("quiet.set", ALLOWED_ACTIONS)
        self.assertIn("system.shutdown", ALLOWED_ACTIONS)

    def test_quiet_status_action_is_read_only(self) -> None:
        rig = _Rig(muted=True, volume=0.12)
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td), rig.controller())
            res = watcher.execute_job_dict({"request_id": "quiet-status-1", "action": "quiet.status", "payload": {}})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertEqual(out["action"], "quiet.status")
            self.assertTrue(out["readonly"])
            self.assertTrue(out["verified"])
            self.assertTrue(out["muted"])
            self.assertEqual(out["volume"], 0.12)
            self.assertEqual(rig.monitor_calls, [])
            self.assertEqual(rig.audio_calls, [(None, None)])

    def test_quiet_set_action_executes(self) -> None:
        rig = _Rig()
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td), rig.controller())
            res = watcher.execute_job_dict(
                {"request_id": "quiet-set-1", "action": "quiet.set", "payload": {"monitor": "off", "mute": True}}
            )
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["action"], "quiet.set")
            self.assertTrue(res.result["quiet_on"])
            self.assertEqual(rig.monitor_calls, [2])
            self.assertTrue(rig.muted)

    def test_quiet_set_rejects_unknown_field(self) -> None:
        rig = _Rig()
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td), rig.controller())
            res = watcher.execute_job_dict(
                {"request_id": "quiet-set-2", "action": "quiet.set", "payload": {"monitor": "off", "foo": 1}}
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "invalid_quiet_payload")
            self.assertEqual(rig.monitor_calls, [])

    def test_quiet_set_rejects_bad_value(self) -> None:
        rig = _Rig()
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td), rig.controller())
            res = watcher.execute_job_dict(
                {"request_id": "quiet-set-3", "action": "quiet.set", "payload": {"monitor": "toggle"}}
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "invalid_quiet_payload")
            self.assertIn("monitor", res.error)

    def test_quiet_set_failure_records_reason(self) -> None:
        rig = _Rig(audio_ok=False)
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td), rig.controller())
            res = watcher.execute_job_dict(
                {"request_id": "quiet-set-4", "action": "quiet.set", "payload": {"monitor": "keep", "mute": True}}
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "quiet_failed")
            self.assertIn("음소거", res.error)

    def test_quiet_set_default_runner_on_non_windows_fails_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            watcher = self._watcher(Path(td), QuietController(platform_name="linux"))
            res = watcher.execute_job_dict(
                {"request_id": "quiet-set-5", "action": "quiet.set", "payload": {"monitor": "off", "mute": True}}
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "unsupported_platform")
            self.assertIn("Windows", res.error)


# ---------------------------------------------------------------------------
# 7. HTTP API — GET/POST /api/quiet
# ---------------------------------------------------------------------------
class TestQuietApi(unittest.TestCase):
    def _build(self, root: Path, *, ctrl: QuietController, allow_quiet: bool = True):
        from aki_agent.remote_api import RemoteAPIServer

        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0, "deck_allow_quiet": allow_quiet},
            base_dir=root,
            audio_dir=root / "outputs" / "audio",
            screenshot_dir=root / "outputs" / "skydive",
            token=TEST_TOKEN,
            pairing_pin=TEST_PIN,
            status_provider=lambda: {"version": aki_agent.__version__},
            quiet_controller=ctrl,
        )
        return srv

    def test_auth_and_csrf(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), ctrl=_Rig().controller())
            with srv:
                base = srv.base_url
                self.assertEqual(requests.get(f"{base}/api/quiet", timeout=5).status_code, 401)
                self.assertEqual(
                    requests.post(f"{base}/api/quiet", json={"monitor": "off"}, timeout=5).status_code, 401
                )
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}
                r_csrf = requests.post(
                    f"{base}/api/quiet",
                    headers={**hdr, "Origin": "https://evil.example.com"},
                    json={"monitor": "off"},
                    timeout=5,
                )
                self.assertEqual(r_csrf.status_code, 403)
                self.assertEqual(r_csrf.json()["error_code"], "csrf_origin_mismatch")

    def test_get_status_and_post_roundtrip(self) -> None:
        import requests

        rig = _Rig(muted=False, volume=0.04)
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), ctrl=rig.controller())
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}

                r0 = requests.get(f"{base}/api/quiet", headers=hdr, timeout=5)
                self.assertEqual(r0.status_code, 200)
                b0 = r0.json()
                self.assertTrue(b0["ok"])
                self.assertTrue(b0["enabled"])
                self.assertTrue(b0["supported"])
                self.assertFalse(b0["muted"])
                self.assertEqual(b0["volume"], 0.04)
                self.assertEqual(b0["label"], "소리 켜짐")
                self.assertFalse(b0["quiet_on"])
                self.assertIsNone(b0["last_monitor"])
                self.assertIn("마지막 요청", b0["note"])
                self.assertEqual(rig.monitor_calls, [])

                r1 = requests.post(
                    f"{base}/api/quiet", headers=hdr, json={"monitor": "off", "mute": True}, timeout=5
                )
                self.assertEqual(r1.status_code, 200)
                b1 = r1.json()
                self.assertTrue(b1["ok"])
                self.assertTrue(b1["muted"])
                self.assertTrue(b1["quiet_on"])
                self.assertEqual(b1["monitor"]["action"], "off")
                self.assertEqual(b1["last_monitor"]["action"], "off")
                self.assertIn("조용 모드 켜짐", b1["message"])
                self.assertEqual(rig.monitor_calls, [2])

                # 상태 조회에도 반영된다
                g = requests.get(f"{base}/api/quiet", headers=hdr, timeout=5).json()
                self.assertTrue(g["muted"])
                self.assertTrue(g["quiet_on"])
                self.assertEqual(g["last_monitor"]["action"], "off")

                # 음소거만 해제 — 모니터는 건드리지 않는다
                r2 = requests.post(f"{base}/api/quiet", headers=hdr, json={"monitor": "keep", "mute": False}, timeout=5)
                self.assertEqual(r2.status_code, 200)
                self.assertFalse(r2.json()["muted"])
                self.assertFalse(r2.json()["quiet_on"])
                self.assertEqual(rig.monitor_calls, [2])

                # 조용 모드 끄기
                r3 = requests.post(f"{base}/api/quiet", headers=hdr, json={"monitor": "on", "mute": False}, timeout=5)
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(rig.monitor_calls, [2, -1])
                self.assertEqual(r3.json()["last_monitor"]["action"], "on")

    def test_invalid_payload_400(self) -> None:
        import requests

        rig = _Rig()
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), ctrl=rig.controller())
            with srv:
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                bad_payloads = (
                    {},
                    {"monitor": "keep", "mute": "keep"},
                    {"monitor": "toggle"},
                    {"mute": "maybe"},
                    {"volume": 5},
                    {"volume": "loud"},
                    {"monitor": "off", "foo": 1},
                    {"monitor": "off", "command": "dir"},
                )
                for payload in bad_payloads:
                    with self.subTest(payload=payload):
                        r = requests.post(f"{srv.base_url}/api/quiet", headers=hdr, json=payload, timeout=5)
                        self.assertEqual(r.status_code, 400)
                        self.assertIn(r.json()["error_code"], ("invalid_quiet_request", "forbidden_shell_exec"))
                self.assertEqual(rig.monitor_calls, [])
                self.assertEqual(rig.audio_calls, [])

    def test_failure_returns_500_with_reason(self) -> None:
        import requests

        rig = _Rig(monitor_ok=True, audio_ok=False)
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), ctrl=rig.controller())
            with srv:
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                r = requests.post(
                    f"{srv.base_url}/api/quiet", headers=hdr, json={"monitor": "off", "mute": True}, timeout=5
                )
                self.assertEqual(r.status_code, 500)
                b = r.json()
                self.assertFalse(b["ok"])
                self.assertEqual(b["error_code"], "quiet_failed")
                self.assertIn("음소거", b["error"])
                self.assertIn("모니터 끄기 신호는 보냈지만", b["error"])
                self.assertTrue(b["monitor"]["ok_sent"])

    def test_deck_allow_quiet_false_refuses_post_but_allows_get(self) -> None:
        import requests

        rig = _Rig()
        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), ctrl=rig.controller(), allow_quiet=False)
            with srv:
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                g = requests.get(f"{srv.base_url}/api/quiet", headers=hdr, timeout=5)
                self.assertEqual(g.status_code, 200)
                self.assertFalse(g.json()["enabled"])
                r = requests.post(f"{srv.base_url}/api/quiet", headers=hdr, json={"mute": True}, timeout=5)
                self.assertEqual(r.status_code, 403)
                self.assertEqual(r.json()["error_code"], "quiet_disabled")
                # 상태 읽기(GET)는 허용되므로 모니터는 안 건드리고 음소거 읽기 1회만 일어난다
                self.assertEqual(rig.monitor_calls, [])
                self.assertEqual(rig.audio_calls, [(None, None)])

    def test_non_windows_default_controller(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            srv = self._build(Path(td), ctrl=QuietController(platform_name="linux"))
            with srv:
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                g = requests.get(f"{srv.base_url}/api/quiet", headers=hdr, timeout=5)
                self.assertEqual(g.status_code, 200)
                gb = g.json()
                self.assertFalse(gb["ok"])
                self.assertFalse(gb["supported"])
                self.assertIsNone(gb["muted"])
                self.assertEqual(gb["label"], "확인 불가")
                r = requests.post(f"{srv.base_url}/api/quiet", headers=hdr, json={"monitor": "off"}, timeout=5)
                self.assertEqual(r.status_code, 501)
                self.assertEqual(r.json()["error_code"], "unsupported_platform")


# ---------------------------------------------------------------------------
# 8. 폰 리모컨 웹 계약
# ---------------------------------------------------------------------------
class TestPhoneRemoteQuietUi(unittest.TestCase):
    def test_html_card_and_buttons(self) -> None:
        index = _web("index.html")
        for token in (
            'id="cardQuiet"',
            'id="quietStateTag"',
            'id="quietMuteChip"',
            'id="quietVolumeChip"',
            'id="quietMonitorChip"',
            'id="btnQuietOn"',
            'id="btnQuietOff"',
            'id="btnMonitorOff"',
            'id="btnMonitorOn"',
            'id="btnQuietMuteToggle"',
            'id="quietMuteToggleText"',
            'id="quietMuteHint"',
            'id="quietHint"',
            'data-view="deck"',
        ):
            self.assertIn(token, index, token)
        # PC 데크 탭 안에 있어야 한다
        deck_start = index.index('id="deckView"')
        agent_start = index.index('id="agentView"')
        self.assertLess(deck_start, index.index('id="cardQuiet"'))
        self.assertLess(index.index('id="cardQuiet"'), agent_start)

    def test_js_contract(self) -> None:
        js = _web("app.js")
        for token in (
            "function renderQuietState",
            "async function fetchQuiet",
            "async function quietAction",
            "function toggleQuietMute",
            '"/api/quiet"',
            "quietBusy",
            "btnQuietOn",
            "btnQuietOff",
            "btnMonitorOff",
            "btnMonitorOn",
            "btnQuietMuteToggle",
            'quietAction({ monitor: "off", mute: true }',
            'quietAction({ monitor: "on", mute: false }',
            'quietAction({ monitor: "off", mute: "keep" }',
            'quietAction({ monitor: "on", mute: "keep" }',
            '$("btnQuietMuteToggle").onclick = toggleQuietMute;',
        ):
            self.assertIn(token, js, token)
        # 상태를 모르면 토글하지 않는다 — 현재 상태를 읽은 뒤 반대값을 명시한다
        self.assertIn("state.quiet.muted === null", js)
        self.assertIn("const next = !state.quiet.muted;", js)
        # 실패 이유는 상태를 다시 읽은 뒤에도 카드 힌트에 남긴다
        self.assertIn("state.quietError", js)
        # PC 데크에 들어오면 상태를 읽는다
        self.assertIn("fetchQuiet();", js)

    def test_css_contract(self) -> None:
        css = _web("styles.css")
        for token in (".quiet-chips", ".quiet-chip", ".quiet-mute-row", ".quiet-mute-row .toggle-pill", "min-height: 44px"):
            self.assertIn(token, css, token)

    def test_service_worker_cache(self) -> None:
        self.assertIn("pc-remote-v1220", _web("sw.js"))


if __name__ == "__main__":
    unittest.main()
