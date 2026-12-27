"""v0.7.2: GPT-SoVITS 서버 자동 탐지·auto_start·첫 음성 지연 기동, 폴백 1회 안내, 서버 상태 진단 테스트."""

import json
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from aki_agent.config import load_config
from aki_agent.gpt_sovits_server import (
    GPTSoVITSServerManager,
    ServerStatus,
    discover_gpt_sovits_dirs,
)
from aki_agent.tray_app import TrayController
from aki_agent.voice import SynthesisResult, format_voice_fallback_notice_ko, summarize_fallback_reason_ko

PKG_ROOT = Path(__file__).resolve().parent.parent


class _FakeResp:
    def __init__(self, status_code: int = 200):
        self.status_code = status_code


class _FakeProc:
    def __init__(self, pid: int = 5555):
        self.pid = pid
        self.terminated = False
        self.killed = False
        self._code = None

    def poll(self):
        return self._code

    def terminate(self):
        self.terminated = True
        self._code = 0

    def kill(self):
        self.killed = True
        self._code = -9

    def wait(self, timeout=None):
        return self._code


class _ScriptedVoice:
    """지정한 결과를 순서대로 돌려주는 가짜 VoiceEngine."""

    def __init__(self, results):
        self._results = results if isinstance(results, list) else list(results)
        self.spoken = []

    def speak(self, text, play=True):
        self.spoken.append(text)
        if len(self._results) > 1:
            item = self._results.pop(0)
        else:
            item = self._results[0]
        if isinstance(item, dict):
            item = SynthesisResult(
                text=text,
                output_path=PKG_ROOT / "assets" / "aki_avatar.png",
                played=bool(play),
                **item,
            )
        return item


def _make_config_root(root: Path, *, server_auto_start: bool = True, install_dir: str = "", pth: str = "", ckpt: str = "") -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
    shutil.copy2(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
    agent = {
        "version": "0.7.2",
        "voice": {
            "provider": "gpt_sovits",
            "gpt_sovits": {
                "enabled": True,
                "sovits_weights_path": pth,
                "gpt_weights_path": ckpt,
                "server": {
                    "auto_start": server_auto_start,
                    "install_dir": install_dir,
                    "python_exe": "runtime/python.exe",
                    "yaml": "GPT_SoVITS/configs/tts_infer.yaml",
                    "startup_timeout_sec": 5.0,
                },
            },
        },
    }
    (cfg_dir / "agent.json").write_text(json.dumps(agent, ensure_ascii=False), encoding="utf-8")


def _make_gpt_sovits_dir(parent: Path, name: str = "GPT-SoVITS-v5-20261005") -> Path:
    d = parent / name
    (d / "runtime").mkdir(parents=True)
    (d / "runtime" / "python.exe").write_text("", encoding="utf-8")
    (d / "api_v2.py").write_text("", encoding="utf-8")
    (d / "GPT_SoVITS" / "configs").mkdir(parents=True)
    (d / "GPT_SoVITS" / "configs" / "tts_infer.yaml").write_text("x: 1\n", encoding="utf-8")
    return d


class TestDiscoverGptSovits(unittest.TestCase):
    def test_discover_finds_downloads_folder_and_nested_and_ranks_runtime(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            downloads = home / "Downloads"
            downloads.mkdir()
            nested = downloads / "GPT-SoVITS-v5"
            _make_gpt_sovits_dir(nested, "GPT-SoVITS-v5-20261005")
            plain = home / "other" / "GPT_SoVITS"
            (plain).mkdir(parents=True)
            (plain / "api_v2.py").write_text("", encoding="utf-8")

            found = discover_gpt_sovits_dirs(search_roots=[downloads, home / "other"])
            self.assertTrue(any(p.name == "GPT-SoVITS-v5-20261005" for p in found))
            self.assertTrue(any(p.name == "GPT_SoVITS" for p in found))
            # runtime/python.exe 보유 폴더가 우선
            self.assertEqual(found[0].name, "GPT-SoVITS-v5-20261005")

    def test_discover_ignores_unrelated_and_missing_api(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "GPT-SoVITS-broken").mkdir()
            (home / "GPT-SoVITS-broken" / "readme.txt").write_text("x", encoding="utf-8")
            (home / "Downloads").mkdir()
            (home / "Downloads" / "random-folder").mkdir()
            self.assertEqual(discover_gpt_sovits_dirs(search_roots=[home]), [])


class TestServerAutoStart(unittest.TestCase):
    def _manager(self, root: Path, gs_dir: Path, monkeypatch_calls: dict):
        def fake_get(url, timeout=2.0):
            monkeypatch_calls["health"] = monkeypatch_calls.get("health", 0) + 1
            if monkeypatch_calls["health"] <= 2:
                raise ConnectionError("down")
            return _FakeResp(200)

        proc = _FakeProc(pid=7777)
        clock_vals = iter([0.0, 0.1, 0.2, 0.3, 100.0])

        def fake_popen(cmd, **kwargs):
            monkeypatch_calls["cmd"] = cmd
            monkeypatch_calls["kwargs"] = kwargs
            return proc

        return GPTSoVITSServerManager(
            server_cfg={
                "auto_start": True,
                "install_dir": "",
                "python_exe": "runtime/python.exe",
                "yaml": "GPT_SoVITS/configs/tts_infer.yaml",
                "host": "127.0.0.1",
                "port": 9880,
                "startup_timeout_sec": 5.0,
                "log_file": "outputs/logs/server.log",
            },
            base_dir=root,
            http_get=fake_get,
            popen=fake_popen,
            sleep_fn=lambda _: None,
            clock_fn=lambda: next(clock_vals),
            discover_roots=[gs_dir.parent],
        ), proc

    def test_auto_start_discovers_install_dir_when_empty_and_launches_server(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gs_dir = _make_gpt_sovits_dir(root, "GPT-SoVITS-v5")
            calls = {}
            mgr, proc = self._manager(root, gs_dir, calls)
            status = mgr.ensure_running()
            self.assertTrue(status.running)
            self.assertTrue(status.owned)
            self.assertTrue(status.discovered)
            self.assertEqual(mgr.install_dir_raw, str(gs_dir.resolve()))
            self.assertIn("api_v2.py", calls["cmd"])
            self.assertIn("runtime", calls["cmd"][0].replace("\\", "/"))
            self.assertIn("자동 발견", status.message)
            self.assertTrue(mgr.stop())
            self.assertTrue(proc.terminated)

    def test_missing_install_dir_gives_actionable_message(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            empty_home = root / "empty_home"
            empty_home.mkdir()
            mgr = GPTSoVITSServerManager(
                server_cfg={"auto_start": True, "install_dir": "", "host": "127.0.0.1", "port": 9880},
                base_dir=root,
                http_get=lambda url, timeout=2.0: (_ for _ in ()).throw(ConnectionError("down")),
                discover_roots=[empty_home],
            )
            status = mgr.ensure_running()
            self.assertFalse(status.running)
            self.assertIn("install_dir", status.message)
            self.assertIn("자동으로 찾지도 못했습니다", status.message)
            self.assertIn("edge_tts", status.message)

    def test_falls_back_to_python_exe_in_install_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gs_dir = _make_gpt_sovits_dir(root, "GPT-SoVITS")
            # runtime/python.exe 제거하고 venv 형식만 남긴다
            (gs_dir / "runtime" / "python.exe").unlink()
            (gs_dir / ".venv" / "Scripts").mkdir(parents=True)
            (gs_dir / ".venv" / "Scripts" / "python.exe").write_text("", encoding="utf-8")
            calls = {"health": 0}
            proc = _FakeProc()

            def fake_get(url, timeout=2.0):
                calls["health"] += 1
                if calls["health"] <= 2:
                    raise ConnectionError("down")
                return _FakeResp(200)

            mgr = GPTSoVITSServerManager(
                server_cfg={
                    "auto_start": True,
                    "install_dir": str(gs_dir),
                    "python_exe": "runtime/python.exe",
                    "startup_timeout_sec": 3.0,
                },
                base_dir=root,
                http_get=fake_get,
                popen=lambda cmd, **kw: (calls.setdefault("cmd", cmd), proc)[1],
                sleep_fn=lambda _: None,
                clock_fn=lambda: 0.0,
            )
            status = mgr.ensure_running()
            self.assertTrue(status.running)
            self.assertIn(".venv", calls["cmd"][0].replace("\\", "/"))
            self.assertTrue(mgr.stop())


class TestTrayServerAndFallbackNotices(unittest.TestCase):
    def _controller(self, root: Path, voice_results, *, server_manager=None):
        _make_config_root(root)
        cfg = load_config(base_dir=root)
        voices = []

        def voice_factory(_cfg):
            v = _ScriptedVoice(voice_results)
            voices.append(v)
            return v

        ctrl = TrayController(
            base_dir=root,
            cfg=cfg,
            server_manager=server_manager,
            voice_factory=voice_factory,
            playback=mock.MagicMock(),
        )
        return ctrl, voices

    def test_fallback_notice_once_per_state_transition(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fallback = {
                "adapter_name": "edge_tts",
                "used_fallback": True,
                "detail": "GPT-SoVITS 서버에 연결할 수 없습니다 (Connection refused)",
            }
            ok = {"adapter_name": "gpt_sovits", "used_fallback": False, "detail": "ok"}
            mgr = GPTSoVITSServerManager(
                server_cfg={"auto_start": False},
                base_dir=root,
                http_get=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("down")),
            )
            ctrl, voices = self._controller(root, [fallback, fallback, ok, fallback], server_manager=mgr)

            r1 = ctrl.speak_for_wake("첫 번째 기본 목소리")
            self.assertIn("GPT-SoVITS", r1)
            self.assertTrue(ctrl.last_voice_notice)
            self.assertIn("기본 목소리로 말했어요", ctrl.last_voice_notice)
            self.assertIn("GPT-SoVITS 서버에 연결되지 않았습니다", ctrl.last_voice_notice)
            self.assertIn("폴백(edge_tts)", ctrl.last_voice_status)

            # 같은 폴백 상태가 이어지면 두 번째부터는 도배하지 않는다
            ctrl.speak_for_wake("두 번째 기본 목소리")
            self.assertEqual(ctrl.last_voice_notice, "")

            # GPT-SoVITS 성공 → 상태 전환(안내 없음)
            ctrl.speak_for_wake("학습 목소리")
            self.assertEqual(ctrl.last_voice_notice, "")
            self.assertIn("gpt_sovits", ctrl.last_voice_status)

            # 다시 폴백으로 전환되면 그때 한 번 더 안내
            ctrl.speak_for_wake("다시 기본 목소리")
            self.assertIn("기본 목소리로 말했어요", ctrl.last_voice_notice)

    def test_offline_fallback_notice_wording(self):
        notice = format_voice_fallback_notice_ko("보이스 서버 오류", "offline_fallback")
        self.assertIn("알림음", notice)
        self.assertNotIn("edge_tts", notice)

    def test_first_speech_auto_starts_gpt_sovits_server(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_config_root(root, server_auto_start=True, install_dir="")
            gs_dir = _make_gpt_sovits_dir(root, "GPT-SoVITS-v5")

            state = {"health": 0}
            proc = _FakeProc(pid=8888)

            def fake_get(url, timeout=2.0):
                state["health"] += 1
                if state["health"] <= 4:
                    raise ConnectionError("down")
                return _FakeResp(200)

            mgr = GPTSoVITSServerManager(
                server_cfg={
                    "auto_start": True,
                    "install_dir": "",
                    "python_exe": "runtime/python.exe",
                    "yaml": "GPT_SoVITS/configs/tts_infer.yaml",
                    "host": "127.0.0.1",
                    "port": 9880,
                    "startup_timeout_sec": 5.0,
                    "log_file": "outputs/logs/server.log",
                },
                base_dir=root,
                http_get=fake_get,
                popen=lambda cmd, **kw: (state.setdefault("cmd", cmd), proc)[1],
                sleep_fn=lambda _: None,
                clock_fn=lambda: 0.0,
                discover_roots=[root],
            )
            cfg = load_config(base_dir=root)
            voices = []
            ctrl = TrayController(
                base_dir=root,
                cfg=cfg,
                server_manager=mgr,
                voice_factory=lambda c: (voices.append(_ScriptedVoice([{"adapter_name": "gpt_sovits", "used_fallback": False, "detail": "ok"}])) or voices[-1]),
                playback=mock.MagicMock(),
            )
            ctrl._last_server_retry_ts = -999.0
            ctrl._clock = lambda: 1000.0
            reason = ctrl.speak_for_wake("첫 음성 호출")
            self.assertIn("gpt_sovits", reason)
            self.assertIn("cmd", state)
            self.assertTrue(ctrl.last_server_status.running)
            self.assertTrue(ctrl.server.stop())
            self.assertTrue(ctrl.last_server_status.discovered)
            # 자동 발견한 폴더가 config/agent.json에 저장된다
            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["voice"]["gpt_sovits"]["server"]["install_dir"], str(gs_dir.resolve()))

            # 스로틀: 곧바로 다시 호출하면 서버 재기동을 시도하지 않는다
            state["health"] = 0
            state.pop("cmd", None)
            ctrl._last_server_retry_ts = 1000.0
            ctrl.ensure_server_for_speech()
            self.assertEqual(state["health"], 2)  # is_healthy 호출 2회만, popen 없음
            self.assertNotIn("cmd", state)

    def test_server_diagnostics_warnings_and_ok(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_config_root(root, server_auto_start=True, install_dir="")
            gs_dir = _make_gpt_sovits_dir(root, "GPT-SoVITS")
            mgr = GPTSoVITSServerManager(
                server_cfg={"auto_start": True, "install_dir": ""},
                base_dir=root,
                http_get=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("down")),
                discover_roots=[root],
            )
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg, server_manager=mgr, playback=mock.MagicMock())
            diag = ctrl.server_diagnostics()
            self.assertFalse(diag["healthy"])
            self.assertTrue(any("가중치" in w for w in diag["warnings"]))
            self.assertTrue(diag["discovered"].endswith("GPT-SoVITS"))
            self.assertIn("꺼짐", diag["text"])

            # 완전한 설정이면 경고가 줄어든다
            from aki_agent.tray_app import TraySettings

            pth = gs_dir / "aki_v3.pth"
            ckpt = gs_dir / "aki_v3.ckpt"
            pth.write_text("x", encoding="utf-8")
            ckpt.write_text("x", encoding="utf-8")
            st = TraySettings(
                server_auto_start=True,
                server_install_dir=str(gs_dir),
                server_python_exe="runtime/python.exe",
                server_yaml="GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=str(pth),
                gpt_weights_path=str(ckpt),
            )
            diag2 = ctrl.server_diagnostics(st)
            self.assertEqual(diag2["warnings"], [])
            self.assertIn("있음", diag2["text"])
            self.assertIn("연결됨", diag2["text"]) if diag2["healthy"] else None

    def test_start_server_now_with_override(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_config_root(root, server_auto_start=True, install_dir="")
            gs_dir = _make_gpt_sovits_dir(root, "GPT-SoVITS-v5")
            state = {"health": 0}
            proc = _FakeProc()
            mgr = GPTSoVITSServerManager(
                server_cfg={"auto_start": True, "install_dir": "", "startup_timeout_sec": 5.0},
                base_dir=root,
                http_get=lambda url, timeout=2.0: (state.__setitem__("health", state["health"] + 1), (_ for _ in ()).throw(ConnectionError("down")) if state["health"] <= 2 else _FakeResp(200))[1],
                popen=lambda cmd, **kw: (state.setdefault("cmd", cmd), proc)[1],
                sleep_fn=lambda _: None,
                clock_fn=lambda: 0.0,
            )
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg, server_manager=mgr, playback=mock.MagicMock())
            st = ctrl.start_server_now(
                {
                    "auto_start": True,
                    "install_dir": str(gs_dir),
                    "python_exe": "runtime/python.exe",
                    "yaml": "GPT_SoVITS/configs/tts_infer.yaml",
                }
            )
            self.assertTrue(st.running)
            self.assertIn("api_v2.py", state["cmd"])
            self.assertEqual(mgr.install_dir_raw, str(gs_dir))
            self.assertTrue(mgr.stop())


if __name__ == "__main__":
    unittest.main()
