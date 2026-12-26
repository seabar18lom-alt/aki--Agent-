import tempfile
import unittest
from pathlib import Path

from aki_agent.gpt_sovits_server import GPTSoVITSServerManager


class _FakeResp:
    def __init__(self, status_code: int = 200):
        self.status_code = status_code


class _FakeProc:
    def __init__(self, pid: int = 4321):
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


class TestGPTSoVITSServerManager(unittest.TestCase):
    def test_reuses_already_running_external_server_and_does_not_stop_it(self):
        def fake_get(url, timeout=2.0):
            return _FakeResp(200)

        mgr = GPTSoVITSServerManager(
            server_cfg={"auto_start": True, "host": "127.0.0.1", "port": 9880},
            http_get=fake_get,
        )
        status = mgr.ensure_running()
        self.assertTrue(status.running)
        self.assertFalse(status.owned)
        self.assertFalse(mgr.stop())

    def test_auto_starts_owned_server_and_stops_only_owned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gs_dir = root / "GPT-SoVITS"
            (gs_dir / "runtime").mkdir(parents=True)
            (gs_dir / "runtime" / "python.exe").write_text("", encoding="utf-8")
            (gs_dir / "api_v2.py").write_text("", encoding="utf-8")

            calls = {"health": 0, "cmd": None, "kwargs": None}
            fake_proc = _FakeProc(pid=9999)

            def fake_get(url, timeout=2.0):
                calls["health"] += 1
                # First 2 calls (initial /docs and /) -> down; after popen -> up
                if calls["health"] <= 2:
                    raise ConnectionError("down")
                return _FakeResp(200)

            def fake_popen(cmd, **kwargs):
                calls["cmd"] = cmd
                calls["kwargs"] = kwargs
                return fake_proc

            clock_vals = iter([0.0, 0.1, 0.2, 0.3, 100.0])
            mgr = GPTSoVITSServerManager(
                server_cfg={
                    "auto_start": True,
                    "install_dir": str(gs_dir),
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
            )
            status = mgr.ensure_running()
            self.assertTrue(status.running)
            self.assertTrue(status.owned)
            self.assertEqual(status.pid, 9999)
            self.assertIn("api_v2.py", calls["cmd"])
            self.assertIn("-a", calls["cmd"])
            self.assertIn("127.0.0.1", calls["cmd"])
            self.assertIn("-p", calls["cmd"])
            self.assertIn("9880", calls["cmd"])
            self.assertTrue((root / "outputs" / "logs" / "server.log").exists())

            self.assertTrue(mgr.stop())
            self.assertTrue(fake_proc.terminated)
            # Calling stop again does nothing
            self.assertFalse(mgr.stop())

    def test_missing_install_dir_returns_false_for_edge_fallback(self):
        def fake_get(url, timeout=2.0):
            raise ConnectionError("down")

        mgr = GPTSoVITSServerManager(
            server_cfg={"auto_start": True, "install_dir": "/nonexistent/gpt-sovits"},
            http_get=fake_get,
        )
        status = mgr.ensure_running()
        self.assertFalse(status.running)
        self.assertFalse(status.owned)
        self.assertIn("edge_tts", status.message)


if __name__ == "__main__":
    unittest.main()
