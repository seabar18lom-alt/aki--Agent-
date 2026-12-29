"""aki-agent v1.16.0 테스트 — 🔓 remote.enable (Tailscale IPv4 자동 감지 · 원격 우체통으로 폰 리모컨 켜기).

1. 버전/문서/예시 설정/README/PWA/화이트리스트 16개 계약(1.15.4)
2. Tailscale IPv4(100.64.0.0/10) 감지 — 공인 IP·사설 LAN·IPv6 무시
3. `update_remote_api_config` — 다른 설정 100% 보존, host 검증(0.0.0.0·::·공인 IP 거부), 토큰 비노출
4. `RemoteAPIServer` 설정 토큰(`remote_api.token`)·환경 변수 토큰 허용(명시 토큰 우선)
5. `remote.enable` 우체통 액션: 결과 필드 화이트리스트(토큰·시크릿 비노출), provider 없음/예외 처리
6. TrayController: Tailscale 감지 시 바인딩·설정 보존·토큰 자동 생성·서버 즉시 기동,
   Tailscale 미감지 시 127.0.0.1 안전 폴백(`tailscale_missing`), 이미 실행 중일 때 안전 재기동,
   `remote.enable` 직후 `remote.pair_card` 연동 동작
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

PKG_ROOT = Path(__file__).resolve().parent.parent
TS_IP = "100.77.10.5"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _ensure_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover - Qt 없는 환경
        raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"Qt platform init failed: {exc}")


class TestV1153Contract(unittest.TestCase):
    def test_version_changelog_readme_web_and_whitelist_contract(self) -> None:
        import aki_agent
        from aki_agent.job_watcher import ALLOWED_ACTIONS

        self.assertEqual(aki_agent.__version__, "1.16.0")
        example = _example()
        self.assertEqual(example["version"], "1.16.0")

        changelog = PKG_ROOT / "CHANGELOG_v1.15.3.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "remote.enable",
            "tailscale_missing",
            "100.64.0.0/10",
            "127.0.0.1",
            "16개",
            "generate_remote_token",
            "update_remote_api_config",
            "restarted",
            "server_running",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.16.0", readme)
        self.assertIn("v1.16.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.15.3.md", readme)
        for token in ("remote.enable", "tailscale_missing", "16개"):
            self.assertIn(token, readme, token)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.16.0", index)
        self.assertIn(">v1.16.0<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.16.0", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1160", sw)

        # 원격 우체통 화이트리스트 15 → 16개
        self.assertIn("remote.enable", ALLOWED_ACTIONS)
        self.assertEqual(len(ALLOWED_ACTIONS), 16)
        init_src = (PKG_ROOT / "aki_agent" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("remote.enable", init_src)
        self.assertIn("16개", init_src)

    def test_tray_wires_remote_enable_provider(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        self.assertIn("remote_enable_provider=self.remote_enable_mailbox_handler", tray_src)
        self.assertIn("def remote_enable_mailbox_handler", tray_src)
        self.assertIn("def _create_remote_api_server", tray_src)
        self.assertIn("detect_tailscale_ipv4", tray_src)
        self.assertIn("generate_remote_token", tray_src)


class TestV1153TailscaleDetection(unittest.TestCase):
    def test_generate_remote_token_is_random_and_long(self) -> None:
        from aki_agent.remote_api import generate_remote_token

        t1 = generate_remote_token()
        t2 = generate_remote_token()
        self.assertGreaterEqual(len(t1), 40)
        self.assertNotEqual(t1, t2)
        self.assertNotIn(" ", t1)

    def test_detect_tailscale_ipv4_filters_public_lan_and_ipv6(self) -> None:
        import aki_agent.remote_api as remote_api

        with mock.patch.object(
            remote_api,
            "detect_tailscale_ips",
            return_value=["203.0.113.9", "192.168.0.10", "fd7a:115c:a1e0::5"],
        ):
            self.assertEqual(remote_api.detect_tailscale_ipv4(), "")
        with mock.patch.object(
            remote_api,
            "detect_tailscale_ips",
            return_value=["203.0.113.9", TS_IP, "100.100.1.2"],
        ):
            self.assertEqual(remote_api.detect_tailscale_ipv4(), TS_IP)


class TestV1153ConfigUpdate(unittest.TestCase):
    def _write_cfg(self, root: Path, extra: dict | None = None) -> Path:
        data = _example()
        data["version"] = "1.15.2"
        data["brain"]["ollama_model"] = "qwen2.5:14b-instruct-q4_K_M"
        data["user_custom"] = {"keep": "me"}
        data["remote_api"]["enabled"] = False
        data["remote_api"]["host"] = "127.0.0.1"
        data["remote_api"]["port"] = 8765
        if extra:
            data.update(extra)
        cfg_path = root / "config" / "agent.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg_path

    def test_update_preserves_other_settings_and_hides_token_in_changes(self) -> None:
        from aki_agent.config import update_remote_api_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = self._write_cfg(root)
            secret = "SECRET-TOKEN-SHOULD-NOT-BE-IN-CHANGES-0123456789"
            changes = update_remote_api_config(
                base_dir=root, enabled=True, host=TS_IP, port=8765, token=secret
            )
            self.assertEqual(changes["enabled"], True)
            self.assertEqual(changes["host"], TS_IP)
            self.assertEqual(changes["port"], 8765)
            self.assertTrue(changes["token_set"])
            self.assertNotIn(secret, json.dumps(changes, ensure_ascii=False))

            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], "1.16.0")
            self.assertEqual(data["remote_api"]["enabled"], True)
            self.assertEqual(data["remote_api"]["host"], TS_IP)
            self.assertEqual(data["remote_api"]["port"], 8765)
            self.assertEqual(data["remote_api"]["token"], secret)
            # 다른 설정 100% 보존
            self.assertEqual(data["user_custom"], {"keep": "me"})
            self.assertEqual(data["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
            self.assertEqual(data["remote_api"]["pairing_pin_env"], "AKI_REMOTE_PIN")
            self.assertFalse(data["remote_api"]["allow_lan"])

    def test_update_rejects_public_and_wildcard_hosts(self) -> None:
        from aki_agent.config import ConfigError, update_remote_api_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = self._write_cfg(root)
            for bad in ("0.0.0.0", "::", "*", "203.0.113.9", "192.168.0.10"):
                with self.assertRaises(ConfigError, msg=bad):
                    update_remote_api_config(base_dir=root, enabled=True, host=bad)
            # 거부된 뒤에도 파일은 바뀌지 않는다
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["remote_api"]["host"], "127.0.0.1")
            self.assertFalse(data["remote_api"]["enabled"])

    def test_update_rejects_invalid_port(self) -> None:
        from aki_agent.config import ConfigError, update_remote_api_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_cfg(root)
            with self.assertRaises(ConfigError):
                update_remote_api_config(base_dir=root, port=70000)
            with self.assertRaises(ConfigError):
                update_remote_api_config(base_dir=root, port="abc")  # type: ignore[arg-type]


class TestV1153ServerTokenResolution(unittest.TestCase):
    def test_config_token_accepted_and_env_token_still_works(self) -> None:
        from aki_agent.remote_api import RemoteAPIServer

        cfg_token = "CFG-TOKEN-v1153-abcdefghijklmnop0123456789"
        env_token = "ENV-TOKEN-v1153-zyxwvutsrqponmlk9876543210"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0, "token": cfg_token},
                base_dir=root,
                web_dir=PKG_ROOT / "web",
            )
            with mock.patch.dict(os.environ, {"AKI_REMOTE_TOKEN": env_token}):
                self.assertEqual(srv.resolve_token(), env_token)
                with srv:
                    base = srv.base_url
                    r_cfg = requests.get(
                        f"{base}/api/status",
                        headers={"Authorization": f"Bearer {cfg_token}"},
                        timeout=5,
                    )
                    self.assertEqual(r_cfg.status_code, 200)
                    r_env = requests.get(
                        f"{base}/api/status",
                        headers={"Authorization": f"Bearer {env_token}"},
                        timeout=5,
                    )
                    self.assertEqual(r_env.status_code, 200)
                    r_bad = requests.get(
                        f"{base}/api/status",
                        headers={"Authorization": "Bearer wrong-token"},
                        timeout=5,
                    )
                    self.assertEqual(r_bad.status_code, 401)

    def test_config_token_only_server(self) -> None:
        from aki_agent.remote_api import RemoteAPIServer

        cfg_token = "CFG-ONLY-TOKEN-v1153-abcdefghijklmnop0123456789"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0, "token": cfg_token},
                base_dir=root,
                web_dir=PKG_ROOT / "web",
            )
            with mock.patch.dict(os.environ, {"AKI_REMOTE_TOKEN": ""}):
                self.assertEqual(srv.resolve_token(), cfg_token)
                with srv:
                    r = requests.get(
                        f"{srv.base_url}/api/status",
                        headers={"Authorization": f"Bearer {cfg_token}"},
                        timeout=5,
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertNotIn(cfg_token, r.text)


class TestV1153JobWatcherRemoteEnable(unittest.TestCase):
    def _watcher(self, tmp: Path, provider=None):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher(
            {"enabled": True, "remote_jobs_dir": str(tmp / "jobs")},
            base_dir=tmp,
            remote_enable_provider=provider,
        )

    def test_missing_provider_returns_friendly_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            watcher = self._watcher(tmp)
            res = watcher.execute_job_dict({"request_id": "en-noprov", "action": "remote.enable"})
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "remote_enable_unavailable")
            self.assertEqual(res.result["status"], "failed")
            self.assertFalse(res.result["server_running"])

    def test_provider_exception_is_recorded_as_failed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            def boom():
                raise RuntimeError("bind failed")

            watcher = self._watcher(tmp, boom)
            res = watcher.execute_job_dict({"request_id": "en-boom", "action": "remote.enable"})
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "remote_enable_failed")
            self.assertIn("bind failed", res.result["error"])

    def test_result_whitelist_drops_secret_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            secret = "SUPER-SECRET-TOKEN-MUST-NOT-LEAK-0123456789"
            pin = "482917"

            def provider():
                return {
                    "status": "ok",
                    "enabled": True,
                    "bind_host": TS_IP,
                    "port": 8765,
                    "tailscale_url": f"http://{TS_IP}:8765",
                    "tailscale_detected": True,
                    "server_running": True,
                    "restarted": False,
                    "token": secret,
                    "pin": pin,
                    "secret": secret,
                    "message": "",
                }

            watcher = self._watcher(tmp, provider)
            res = watcher.execute_job_dict({"request_id": "en-mask", "action": "remote.enable"})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            for key in ("token", "pin", "secret"):
                self.assertNotIn(key, out)
            self.assertEqual(out["status"], "ok")
            self.assertTrue(out["enabled"])
            self.assertTrue(out["server_running"])
            self.assertFalse(out["restarted"])
            doc_text = next(watcher.results_dir.glob("en-mask_*.json")).read_text(encoding="utf-8")
            md_text = next(watcher.results_dir.glob("en-mask_*.md")).read_text(encoding="utf-8")
            done_text = next(watcher.done_dir.glob("en-mask_*.json")).read_text(encoding="utf-8")
            for text in (json.dumps(out, ensure_ascii=False), doc_text, md_text, done_text):
                self.assertNotIn(secret, text)
                self.assertNotIn(pin, text)
            doc = json.loads(doc_text)
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["bind_host"], TS_IP)
            self.assertTrue(doc["tailscale_detected"])
            self.assertIn("Tailscale", md_text)
            self.assertIn(TS_IP, md_text)

    def test_tailscale_missing_status_is_kept_in_results_and_marked_done(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            msg = "PC에 Tailscale이 꺼져 있거나 미설치라 127.0.0.1로만 열렸어요."

            def provider():
                return {
                    "status": "tailscale_missing",
                    "enabled": True,
                    "bind_host": "127.0.0.1",
                    "port": 8765,
                    "tailscale_url": "",
                    "tailscale_detected": False,
                    "server_running": True,
                    "restarted": False,
                    "message": msg,
                }

            watcher = self._watcher(tmp, provider)
            res = watcher.execute_job_dict({"request_id": "en-tsmiss", "action": "remote.enable"})
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "tailscale_missing")
            doc = json.loads(next(watcher.results_dir.glob("en-tsmiss_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "tailscale_missing")
            self.assertFalse(doc["tailscale_detected"])
            md_text = next(watcher.results_dir.glob("en-tsmiss_*.md")).read_text(encoding="utf-8")
            self.assertIn("tailscale_missing", md_text)
            self.assertIn("127.0.0.1", md_text)

    def test_security_filter_and_duplicate_request_id_still_apply(self) -> None:
        called = []

        def provider():
            called.append(1)
            return {"status": "ok", "enabled": True, "server_running": True}

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            watcher = self._watcher(tmp, provider)
            bad = watcher.execute_job_dict(
                {"request_id": "en-bad", "action": "remote.enable", "payload": {"cmd": "whoami"}}
            )
            self.assertEqual(bad.status, "failed")
            self.assertEqual(bad.error_code, "forbidden_shell_exec")
            self.assertEqual(called, [])

            ok = watcher.execute_job_dict({"request_id": "en-dup", "action": "remote.enable"})
            self.assertEqual(ok.status, "done")
            dup = watcher.execute_job_dict({"request_id": "en-dup", "action": "remote.enable"})
            self.assertEqual(dup.status, "failed")
            self.assertEqual(dup.error_code, "duplicate_request_id")
            self.assertEqual(len(called), 1)


class TestV1153TrayRemoteEnableFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()
        from aki_agent.pair_card_window import init_qt_dispatcher

        init_qt_dispatcher()

    def setUp(self) -> None:
        import aki_agent.remote_api as remote_api

        self._orig_detect = remote_api.detect_tailscale_ips
        remote_api.detect_tailscale_ips = lambda: [TS_IP]
        self._orig_env = os.environ.get("AKI_REMOTE_TOKEN")
        os.environ.pop("AKI_REMOTE_TOKEN", None)

        from aki_agent.remote_api import RemoteAPIServer

        # 테스트 환경에는 100.x Tailscale 인터페이스가 없으므로, 100.x 바인딩만 루프백으로 에뮬레이션한다.
        orig_start = RemoteAPIServer.start
        self.bind_attempts: list[str] = []

        def fake_start(srv):
            if str(srv.host).startswith("100."):
                real_host = srv.host
                self.bind_attempts.append(real_host)
                srv.host = "127.0.0.1"
                try:
                    return orig_start(srv)
                finally:
                    # 논리적 바인딩 주소(100.x)는 그대로 유지 — 실제 소켓만 루프백으로 에뮬레이션
                    srv.host = real_host
            return orig_start(srv)

        self._start_patcher = mock.patch.object(RemoteAPIServer, "start", fake_start)
        self._start_patcher.start()

    def tearDown(self) -> None:
        import aki_agent.remote_api as remote_api

        self._start_patcher.stop()
        remote_api.detect_tailscale_ips = self._orig_detect
        if self._orig_env is None:
            os.environ.pop("AKI_REMOTE_TOKEN", None)
        else:
            os.environ["AKI_REMOTE_TOKEN"] = self._orig_env

    def _make_controller(self, root: Path):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        data = _example()
        data["user_custom"] = {"keep": "me"}
        data["remote_api"]["enabled"] = False
        data["remote_api"]["host"] = "127.0.0.1"
        data["remote_api"]["port"] = 0
        cfg_path = cfg_dir / "agent.json"
        cfg_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        cfg = load_config(base_dir=root, config_path=cfg_path, ensure_dirs=True)
        return TrayController(base_dir=root, cfg=cfg), cfg_path

    def _stop_ctrl(self, ctrl) -> None:
        api = getattr(ctrl, "remote_api", None)
        if api is not None:
            try:
                api.stop()
            except Exception:
                pass
            ctrl.remote_api = None

    def _close_card(self, ctrl) -> None:
        win = getattr(ctrl, "_pair_card_window", None)
        if win is not None:
            try:
                win._detach_callbacks()
                win._timer.stop()
                win.hide()
                win.close()
            except Exception:
                pass
            ctrl._pair_card_window = None
        self.app.processEvents()

    def test_tailscale_detected_binds_ts_ip_saves_config_and_starts_server(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, cfg_path = self._make_controller(root)
            try:
                out = ctrl.remote_enable_mailbox_handler()
                self.assertEqual(out["status"], "ok", out)
                self.assertTrue(out["enabled"])
                self.assertEqual(out["bind_host"], TS_IP)
                self.assertTrue(out["tailscale_detected"])
                self.assertTrue(out["server_running"])
                self.assertFalse(out["restarted"])
                self.assertEqual(self.bind_attempts, [TS_IP])
                self.assertEqual(out["tailscale_url"], f"http://{TS_IP}:{out['port']}")
                self.assertIsNotNone(ctrl.remote_api)
                self.assertTrue(ctrl.remote_api.is_running)

                # config/agent.json — remote_api만 갱신, 다른 설정·다른 remote_api 키 보존
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertTrue(data["remote_api"]["enabled"])
                self.assertEqual(data["remote_api"]["host"], TS_IP)
                self.assertEqual(data["remote_api"]["port"], 0)
                self.assertEqual(data["user_custom"], {"keep": "me"})
                self.assertEqual(data["remote_api"]["pairing_pin_env"], "AKI_REMOTE_PIN")
                self.assertFalse(data["remote_api"]["allow_lan"])
                token = data["remote_api"]["token"]
                self.assertGreaterEqual(len(token), 40)

                # 토큰 값은 결과 딕셔너리에 없다
                text = json.dumps(out, ensure_ascii=False)
                self.assertNotIn(token, text)
                self.assertNotIn("token", out)

                # 설정에 저장된 토큰으로 실제 HTTP 인증 통과(서버 즉시 기동 확인)
                r = requests.get(
                    f"http://127.0.0.1:{out['port']}/api/status",
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=5,
                )
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["version"], "1.16.0")

                # 이미 떠 있으면 안전 재기동
                out2 = ctrl.remote_enable_mailbox_handler()
                self.assertEqual(out2["status"], "ok", out2)
                self.assertTrue(out2["restarted"])
                self.assertTrue(out2["server_running"])
                self.assertEqual(out2["bind_host"], TS_IP)
                # 기존 토큰은 유지된다(재생성하지 않음)
                data2 = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(data2["remote_api"]["token"], token)
            finally:
                self._stop_ctrl(ctrl)

    def test_tailscale_missing_falls_back_to_loopback(self) -> None:
        import aki_agent.remote_api as remote_api

        remote_api.detect_tailscale_ips = lambda: []
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, cfg_path = self._make_controller(root)
            try:
                out = ctrl.remote_enable_mailbox_handler()
                self.assertEqual(out["status"], "tailscale_missing", out)
                self.assertEqual(out["bind_host"], "127.0.0.1")
                self.assertFalse(out["tailscale_detected"])
                self.assertEqual(out["tailscale_url"], "")
                self.assertTrue(out["server_running"])
                self.assertIn("PC에 Tailscale이 꺼져 있거나 미설치라 127.0.0.1로만 열렸어요", out["message"])
                self.assertEqual(self.bind_attempts, [])
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertTrue(data["remote_api"]["enabled"])
                self.assertEqual(data["remote_api"]["host"], "127.0.0.1")
                self.assertGreaterEqual(len(data["remote_api"]["token"]), 40)

                # 127.0.0.1 서버가 실제로 떠 있다
                r = requests.get(
                    f"http://127.0.0.1:{out['port']}/api/status",
                    headers={"Authorization": f"Bearer {data['remote_api']['token']}"},
                    timeout=5,
                )
                self.assertEqual(r.status_code, 200)
            finally:
                self._stop_ctrl(ctrl)

    def test_public_and_lan_addresses_are_never_used(self) -> None:
        import aki_agent.remote_api as remote_api

        remote_api.detect_tailscale_ips = lambda: ["203.0.113.9", "192.168.0.10", "10.0.0.5"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, cfg_path = self._make_controller(root)
            try:
                out = ctrl.remote_enable_mailbox_handler()
                self.assertEqual(out["status"], "tailscale_missing", out)
                self.assertEqual(out["bind_host"], "127.0.0.1")
                self.assertFalse(out["tailscale_detected"])
                self.assertEqual(self.bind_attempts, [])
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(data["remote_api"]["host"], "127.0.0.1")
            finally:
                self._stop_ctrl(ctrl)

    def test_remote_enable_then_remote_pair_card_works_end_to_end(self) -> None:
        from aki_agent.job_watcher import JobWatcher

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, cfg_path = self._make_controller(root)
            try:
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(root / "jobs")},
                    base_dir=root,
                    screenshot_dir=root / "outputs" / "skydive",
                    pair_card_provider=ctrl.remote_pair_card_mailbox_handler,
                    remote_enable_provider=ctrl.remote_enable_mailbox_handler,
                )
                token = None
                try:
                    res_en = watcher.execute_job_dict(
                        {
                            "request_id": "en-e2e",
                            "action": "remote.enable",
                            "payload": {
                                "title": "폰 리모컨 원격 켜기",
                                # 페이로드의 host·port는 무시되어야 한다(공용 노출 차단)
                                "host": "0.0.0.0",
                                "port": 9999,
                            },
                        }
                    )
                    self.assertEqual(res_en.status, "done", res_en.error)
                    self.assertEqual(res_en.result["status"], "ok")
                    self.assertEqual(res_en.result["bind_host"], TS_IP)
                    self.assertTrue(res_en.result["server_running"])
                    data = json.loads(cfg_path.read_text(encoding="utf-8"))
                    self.assertEqual(data["remote_api"]["host"], TS_IP)
                    self.assertEqual(data["remote_api"]["port"], 0)
                    token = data["remote_api"]["token"]
                    self.assertGreaterEqual(len(token), 40)

                    # 이어서 바로 remote.pair_card — 재시작 없이 카드 캡처 성공
                    res_pc = watcher.execute_job_dict({"request_id": "pc-e2e", "action": "remote.pair_card"})
                    self.assertEqual(res_pc.status, "done", res_pc.error)
                    self.assertEqual(res_pc.result["status"], "ok")
                    self.assertEqual(res_pc.result["bind_host"], TS_IP)
                    self.assertTrue(res_pc.result["tailscale_url"].startswith(f"http://{TS_IP}:"))
                    arts = res_pc.result["artifacts"]
                    self.assertEqual(len(arts), 1)
                    copied = watcher.results_dir / arts[0]["name"]
                    self.assertTrue(copied.is_file())
                    self.assertGreater(copied.stat().st_size, 20_000)

                    # 결과 JSON·MD·done 기록 어디에도 토큰 값이 없다
                    for pat in ("en-e2e_*.json", "en-e2e_*.md", "pc-e2e_*.json", "pc-e2e_*.md"):
                        for fp in watcher.results_dir.glob(pat):
                            self.assertNotIn(token, fp.read_text(encoding="utf-8"))
                    for folder in (watcher.done_dir,):
                        for fp in folder.glob("*.json"):
                            self.assertNotIn(token, fp.read_text(encoding="utf-8"))
                    en_md = next(watcher.results_dir.glob("en-e2e_*.md")).read_text(encoding="utf-8")
                    self.assertIn("Tailscale", en_md)
                    self.assertIn(f"http://{TS_IP}:", en_md)
                finally:
                    self._close_card(ctrl)
            finally:
                self._stop_ctrl(ctrl)

    def test_restart_failure_keeps_previous_server_running(self) -> None:
        from aki_agent.remote_api import RemoteAPIServer

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl, _cfg_path = self._make_controller(root)
            try:
                first = ctrl.remote_enable_mailbox_handler()
                self.assertEqual(first["status"], "ok")
                port_first = first["port"]

                # 두 번째 기동에서 새 서버 생성이 실패하면 이전 서버를 되살려야 한다
                orig_create = ctrl._create_remote_api_server
                calls = {"n": 0}

                def flaky_create(api_cfg):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise OSError("port busy")
                    return orig_create(api_cfg)

                with mock.patch.object(ctrl, "_create_remote_api_server", flaky_create):
                    second = ctrl.remote_enable_mailbox_handler()
                self.assertEqual(second["status"], "failed")
                self.assertEqual(second["error_code"], "remote_enable_failed")
                self.assertTrue(second["restarted"])
                self.assertTrue(second["server_running"])
                self.assertIsNotNone(ctrl.remote_api)
                self.assertTrue(ctrl.remote_api.is_running)
                self.assertEqual(ctrl.remote_api.host, TS_IP)
                self.assertGreater(port_first, 0)
            finally:
                self._stop_ctrl(ctrl)


if __name__ == "__main__":
    unittest.main()
