"""v0.6.0 원격 작업 워처(job_watcher.py) + 폰 PWA 리모컨(remote_api.py + web/) 종합 단위 테스트."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import requests

import aki_agent
from aki_agent.cli import build_parser
from aki_agent.config import ConfigError, load_config
from aki_agent.gpt_sovits_server import ServerStatus
from aki_agent.job_watcher import ALLOWED_ACTIONS, JobWatcher
from aki_agent.remote_api import RemoteAPIError, RemoteAPIServer, validate_bind_host
from aki_agent.tray_app import TrayController

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_AUTH_VALUE = "unit-test-local-auth-value-060"


def _write_inbox_job(inbox_dir: Path, filename: str, payload: object) -> Path:
    inbox_dir.mkdir(parents=True, exist_ok=True)
    path = inbox_dir / filename
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class _DummyHTTPResponse:
    def __init__(self, status_code: int = 200, data: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._data = data if data is not None else {"ok": True}
        self.text = text or json.dumps(self._data)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._data


class _FakeServerManager:
    def __init__(self) -> None:
        self.base_url = "http://127.0.0.1:9880"
        self.stop_on_exit = False

    def ensure_running(self) -> ServerStatus:
        return ServerStatus(running=False, owned=False, url=self.base_url, message="테스트 중지 상태")

    def is_healthy(self) -> bool:
        return False

    def stop(self) -> bool:
        return False


class TestJobWatcherSecurityAndWhitelist(unittest.TestCase):
    def test_example_config_defaults_disabled_and_watcher_does_not_start(self) -> None:
        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(aki_agent.__version__, "1.13.0")
        self.assertEqual(cfg.version, "1.13.0")
        self.assertFalse(cfg.remote_jobs["enabled"])
        self.assertEqual(cfg.remote_jobs["remote_jobs_dir"], "")
        self.assertFalse(cfg.remote_api["enabled"])
        self.assertEqual(cfg.remote_api["host"], "127.0.0.1")

        watcher = JobWatcher(cfg.remote_jobs, base_dir=PKG_ROOT)
        self.assertFalse(watcher.start())
        self.assertFalse(watcher.is_running)

    def test_whitelisted_system_status_moves_to_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                status_provider=lambda: {"voice": "ready"},
            )
            inbox_file = _write_inbox_job(
                watcher.inbox_dir,
                "status.json",
                {"request_id": "req-status-1", "action": "system.status", "payload": {}},
            )
            results = watcher.poll_once()
            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res.status, "done")
            self.assertEqual(res.result["extra"]["voice"], "ready")
            self.assertFalse(inbox_file.exists())
            done_files = list(watcher.done_dir.glob("req-status-1_*.json"))
            self.assertEqual(len(done_files), 1)

    def test_system_shutdown_requires_confirm_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            shutdown_calls: list[int] = []
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir), "allow_shutdown": True},
                base_dir=root,
                shutdown_runner=lambda delay: (shutdown_calls.append(delay), {"scheduled": True, "delay_sec": delay})[1],
            )
            # 1) require_confirm 누락 -> 거부
            _write_inbox_job(
                watcher.inbox_dir,
                "01_no_confirm.json",
                {"request_id": "req-sd-1", "action": "system.shutdown", "payload": {"delay_sec": 10}},
            )
            # 2) require_confirm=False -> 거부
            _write_inbox_job(
                watcher.inbox_dir,
                "02_false_confirm.json",
                {"request_id": "req-sd-2", "action": "system.shutdown", "payload": {"require_confirm": False}},
            )
            # 3) require_confirm=True, confirm=False -> 거부
            _write_inbox_job(
                watcher.inbox_dir,
                "03_cancel_confirm.json",
                {"request_id": "req-sd-3", "action": "system.shutdown", "payload": {"require_confirm": True, "confirm": False}},
            )
            # 4) require_confirm=True -> 실행 허용
            _write_inbox_job(
                watcher.inbox_dir,
                "04_ok_confirm.json",
                {"request_id": "req-sd-4", "action": "system.shutdown", "payload": {"require_confirm": True, "delay_sec": 15}},
            )

            results = watcher.poll_once()
            by_id = {r.request_id: r for r in results}
            self.assertEqual(by_id["req-sd-1"].status, "failed")
            self.assertEqual(by_id["req-sd-2"].status, "failed")
            self.assertEqual(by_id["req-sd-3"].status, "failed")
            self.assertEqual(by_id["req-sd-4"].status, "done")
            self.assertEqual(shutdown_calls, [15])

    def test_agent_say_and_app_launch_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            spoken: list[tuple[str, bool]] = []
            launched: list[list[str]] = []
            watcher = JobWatcher(
                {
                    "enabled": True,
                    "remote_jobs_dir": str(jobs_dir),
                    "allowed_apps": {
                        "notepad": ["notepad.exe"],
                        "bad_shell": ["powershell.exe", "-NoProfile"],
                    },
                },
                base_dir=root,
                say_handler=lambda text, play: (spoken.append((text, play)), {"spoken": True})[1],
                app_launcher=lambda argv: (launched.append(argv), {"launched": True, "argv": argv})[1],
            )

            _write_inbox_job(
                watcher.inbox_dir,
                "01_say.json",
                {"request_id": "req-say-1", "action": "agent.say", "payload": {"text": "안녕 아키", "play": False}},
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "02_app_ok.json",
                {"request_id": "req-app-ok", "action": "app.launch", "payload": {"alias": "notepad"}},
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "03_app_denied.json",
                {"request_id": "req-app-no", "action": "app.launch", "payload": {"alias": "unknown_app"}},
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "04_app_shell.json",
                {"request_id": "req-app-shell", "action": "app.launch", "payload": {"alias": "bad_shell"}},
            )

            by_id = {r.request_id: r for r in watcher.poll_once()}
            self.assertEqual(by_id["req-say-1"].status, "done")
            self.assertEqual(spoken, [("안녕 아키", False)])
            self.assertEqual(by_id["req-app-ok"].status, "done")
            self.assertEqual(launched, [["notepad.exe"]])
            self.assertEqual(by_id["req-app-no"].status, "failed")
            self.assertEqual(by_id["req-app-shell"].status, "failed")

    def test_git_pull_and_build_and_skydive_loopback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            repo_dir = root / "my_repo"
            (repo_dir / ".git").mkdir(parents=True)
            commands: list[list[str]] = []
            posted: list[tuple[str, dict]] = []

            def fake_run(argv, **kwargs):
                commands.append(list(argv))
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            def fake_post(url, json=None, timeout=30):
                posted.append((url, json or {}))
                return _DummyHTTPResponse(200, {"accepted": True})

            watcher = JobWatcher(
                {
                    "enabled": True,
                    "remote_jobs_dir": str(jobs_dir),
                    "allowed_repos": {
                        "demo": {"path": str(repo_dir), "build_cmd": ["python", "-m", "unittest"]},
                    },
                    "skydive_url": "http://127.0.0.1:8766",
                },
                base_dir=root,
                subprocess_runner=fake_run,
                http_post=fake_post,
            )

            _write_inbox_job(
                watcher.inbox_dir,
                "01_git_ok.json",
                {"request_id": "req-git-ok", "action": "git.pull_and_build", "payload": {"repo": "demo"}},
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "02_git_denied.json",
                {"request_id": "req-git-no", "action": "git.pull_and_build", "payload": {"repo": "other"}},
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "03_git_inject.json",
                {
                    "request_id": "req-git-inj",
                    "action": "git.pull_and_build",
                    "payload": {"repo": "demo", "build_cmd": ["cmd.exe", "/c", "whoami"]},
                },
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "04_skydive_ok.json",
                {"request_id": "req-sky-ok", "action": "skydive.task", "payload": {"task": "daily_sync", "params": {"n": 1}}},
            )

            by_id = {r.request_id: r for r in watcher.poll_once()}
            self.assertEqual(by_id["req-git-ok"].status, "done")
            self.assertEqual(commands, [["git", "pull", "--ff-only"], ["python", "-m", "unittest"]])
            self.assertEqual(by_id["req-git-no"].status, "failed")
            self.assertEqual(by_id["req-git-inj"].status, "failed")
            self.assertEqual(by_id["req-git-inj"].error_code, "forbidden_shell_exec")
            self.assertEqual(by_id["req-sky-ok"].status, "done")
            self.assertEqual(posted[0][0], "http://127.0.0.1:8766/task")

            # 비루프백 skydive_url은 반드시 차단
            watcher_ext = JobWatcher(
                {
                    "enabled": True,
                    "remote_jobs_dir": str(jobs_dir),
                    "skydive_url": "http://192.168.0.50:8766",
                },
                base_dir=root,
                http_post=fake_post,
            )
            res_ext = watcher_ext.execute_job_dict(
                {"request_id": "req-sky-ext", "action": "skydive.task", "payload": {"task": "ping"}}
            )
            self.assertEqual(res_ext.status, "failed")
            self.assertIn("루프백", res_ext.error)

    def test_forbidden_actions_and_non_whitelisted_moved_to_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            watcher = JobWatcher({"enabled": True, "remote_jobs_dir": str(jobs_dir)}, base_dir=root)

            bad_jobs = [
                ("01_cmd.json", {"request_id": "forb-cmd", "action": "cmd.exec", "payload": {"cmd": "whoami"}}, "forbidden_shell_exec"),
                ("02_ps.json", {"request_id": "forb-ps", "action": "powershell.run", "payload": {}}, "forbidden_shell_exec"),
                ("03_pay.json", {"request_id": "forb-pay", "action": "payment.checkout", "payload": {"amount": 1000}}, "forbidden_payment"),
                ("04_pay_ko.json", {"request_id": "forb-pay-ko", "action": "skydive.task", "payload": {"task": "카드결제 진행"}}, "forbidden_payment"),
                ("05_del.json", {"request_id": "forb-del", "action": "file.delete", "payload": {"target": "C:/"}}, "forbidden_delete"),
                ("06_del_ko.json", {"request_id": "forb-del-ko", "action": "skydive.task", "payload": {"task": "영구 삭제 실행"}}, "forbidden_delete"),
                ("07_pw.json", {"request_id": "forb-pw", "action": "secret.dump", "payload": {"target": "password"}}, "forbidden_secret_access"),
                ("08_pw_ko.json", {"request_id": "forb-pw-ko", "action": "agent.say", "payload": {"text": "비밀번호 알려줘"}}, "forbidden_secret_access"),
                ("09_unknown.json", {"request_id": "forb-unk", "action": "browser.open", "payload": {}}, "action_not_whitelisted"),
            ]
            for fname, data, _ in bad_jobs:
                _write_inbox_job(watcher.inbox_dir, fname, data)

            results = watcher.poll_once()
            by_id = {r.request_id: r for r in results}
            for _, data, expected_code in bad_jobs:
                rid = data["request_id"]
                self.assertEqual(by_id[rid].status, "failed", f"{rid} must fail")
                self.assertEqual(by_id[rid].error_code, expected_code)
            self.assertEqual(list(watcher.inbox_dir.glob("*.json")), [])
            self.assertEqual(len(list(watcher.failed_dir.glob("*.json"))), len(bad_jobs))

    def test_duplicate_request_id_blocked_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            calls: list[str] = []
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                status_provider=lambda: (calls.append("ran"), {"ok": True})[1],
            )
            _write_inbox_job(
                watcher.inbox_dir,
                "first.json",
                {"request_id": "dup-001", "action": "system.status", "payload": {}},
            )
            first = watcher.poll_once()
            self.assertEqual(first[0].status, "done")
            self.assertEqual(len(calls), 1)

            # 동일 request_id 재투입 -> 새 인스턴스에서도 중복 차단
            watcher2 = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                status_provider=lambda: (calls.append("ran-again"), {"ok": True})[1],
            )
            _write_inbox_job(
                watcher2.inbox_dir,
                "second.json",
                {"request_id": "dup-001", "action": "system.status", "payload": {}},
            )
            second = watcher2.poll_once()
            self.assertEqual(second[0].status, "failed")
            self.assertEqual(second[0].error_code, "duplicate_request_id")
            self.assertEqual(len(calls), 1)
            self.assertEqual(list(watcher2.inbox_dir.glob("*.json")), [])

    def test_malformed_json_and_recent_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs_dir = root / "drive_jobs"
            watcher = JobWatcher({"enabled": True, "remote_jobs_dir": str(jobs_dir)}, base_dir=root)
            _write_inbox_job(watcher.inbox_dir, "01_broken.json", "{not valid json")
            _write_inbox_job(watcher.inbox_dir, "02_list.json", ["not", "a", "dict"])
            _write_inbox_job(
                watcher.inbox_dir,
                "03_good.json",
                {"request_id": "good-1", "action": "system.status", "payload": {}},
            )

            results = watcher.poll_once()
            self.assertEqual(len(results), 3)
            codes = {r.error_code for r in results if r.status == "failed"}
            self.assertIn("invalid_json", codes)
            self.assertIn("invalid_job_schema", codes)
            self.assertEqual(list(watcher.inbox_dir.glob("*.json")), [])

            recent = watcher.recent_jobs(limit=10)
            self.assertEqual(len(recent), 3)
            statuses = {j["status"] for j in recent}
            self.assertEqual(statuses, {"done", "failed"})


class TestRemoteAPIBindingAuthAndEndpoints(unittest.TestCase):
    def test_validate_bind_host_allows_loopback_and_tailscale_rejects_wildcard_and_lan(self) -> None:
        self.assertEqual(validate_bind_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(validate_bind_host("localhost"), "127.0.0.1")
        self.assertEqual(validate_bind_host("::1"), "::1")
        self.assertEqual(validate_bind_host("100.64.0.1"), "100.64.0.1")
        self.assertEqual(validate_bind_host("100.120.5.9"), "100.120.5.9")
        self.assertEqual(validate_bind_host("fd7a:115c:a1e0::42"), "fd7a:115c:a1e0::42")

        for bad in ("0.0.0.0", "::", "*", "192.168.1.10", "10.0.0.5", "8.8.8.8", "example.com"):
            with self.assertRaises(RemoteAPIError, msg=f"{bad} must be rejected"):
                validate_bind_host(bad)

        with self.assertRaises(RemoteAPIError):
            validate_bind_host("100.100.10.2", allow_tailscale=False)

    def test_config_validation_rejects_0000_bind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            bad_cfg = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            bad_cfg["remote_api"]["host"] = "0.0.0.0"
            cfg_path = cfg_dir / "agent.json"
            cfg_path.write_text(json.dumps(bad_cfg, ensure_ascii=False), encoding="utf-8")

            with self.assertRaises(ConfigError) as ctx:
                load_config(base_dir=root, config_path=cfg_path)
            self.assertIn("0.0.0.0", str(ctx.exception))

    def test_remote_api_token_401_and_full_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio_dir = root / "outputs" / "audio"
            audio_dir.mkdir(parents=True)
            sample_wav = audio_dir / "aki_reply_test.wav"
            sample_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            (audio_dir / "notes.txt").write_text("not-audio", encoding="utf-8")

            watcher = JobWatcher(
                {"enabled": False, "remote_jobs_dir": str(root / "jobs")},
                base_dir=root,
                status_provider=lambda: {"voice": "gpt_sovits"},
            )

            def fake_chat(msg: str, speak: bool) -> dict:
                return {
                    "reply": f"아키 응답: {msg}",
                    "provider": "ollama",
                    "model": "qwen2.5:7b",
                    "voice_status": "GPT-SoVITS 정상" if speak else "음성 미요청",
                    "audio_file": str(sample_wav) if speak else "",
                }

            with RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                audio_dir=audio_dir,
                web_dir=PKG_ROOT / "web",
                job_watcher=watcher,
                status_provider=lambda: {"voice_status": "GPT-SoVITS 준비됨"},
                chat_handler=fake_chat,
                token=TEST_AUTH_VALUE,
            ) as srv:
                base = srv.base_url

                # 1) 정적 PWA 파일 제공 확인
                for asset_path, ctype_part in (
                    ("/", "text/html"),
                    ("/manifest.webmanifest", "application/manifest+json"),
                    ("/sw.js", "application/javascript"),
                    ("/app.js", "application/javascript"),
                    ("/styles.css", "text/css"),
                    ("/icon.svg", "image/svg+xml"),
                ):
                    resp = requests.get(f"{base}{asset_path}", timeout=5)
                    self.assertEqual(resp.status_code, 200, asset_path)
                    self.assertIn(ctype_part, resp.headers.get("Content-Type", ""))

                # 2) 토큰 누락/불일치 시 모든 API 401
                for method, endpoint in (
                    ("GET", "/api/status"),
                    ("GET", "/api/jobs"),
                    ("GET", "/api/audio/aki_reply_test.wav"),
                    ("POST", "/api/chat"),
                    ("POST", "/api/remote/action"),
                ):
                    r_missing = requests.request(method, f"{base}{endpoint}", json={}, timeout=5)
                    self.assertEqual(r_missing.status_code, 401, f"missing token {endpoint}")
                    r_wrong = requests.request(
                        method,
                        f"{base}{endpoint}",
                        headers={"X-Aki-Token": "wrong-value"},
                        json={},
                        timeout=5,
                    )
                    self.assertEqual(r_wrong.status_code, 401, f"wrong token {endpoint}")

                # 3) X-Aki-Token / Bearer 토큰 인증 성공: /api/status
                auth_h = {"X-Aki-Token": TEST_AUTH_VALUE}
                bearer_h = {"Authorization": f"Bearer {TEST_AUTH_VALUE}"}
                r_stat = requests.get(f"{base}/api/status", headers=auth_h, timeout=5)
                self.assertEqual(r_stat.status_code, 200)
                stat_data = r_stat.json()
                self.assertTrue(stat_data["ok"])
                self.assertEqual(stat_data["version"], "1.13.0")
                self.assertEqual(set(stat_data["job_watcher"]["allowed_actions"]), set(ALLOWED_ACTIONS))

                # 4) /api/chat + 인증 오디오 파일 스트리밍 + 경로 탈출 차단
                r_chat = requests.post(
                    f"{base}/api/chat",
                    headers=bearer_h,
                    json={"message": "오늘 일정 알려줘", "speak": True},
                    timeout=5,
                )
                self.assertEqual(r_chat.status_code, 200)
                chat_data = r_chat.json()
                self.assertEqual(chat_data["reply"], "아키 응답: 오늘 일정 알려줘")
                self.assertEqual(chat_data["audio_url"], "/api/audio/aki_reply_test.wav")

                r_wav = requests.get(f"{base}{chat_data['audio_url']}", headers=auth_h, timeout=5)
                self.assertEqual(r_wav.status_code, 200)
                self.assertEqual(r_wav.content, sample_wav.read_bytes())

                r_trav = requests.get(f"{base}/api/audio/..%2Fsecret.wav", headers=auth_h, timeout=5)
                self.assertEqual(r_trav.status_code, 403)
                r_txt = requests.get(f"{base}/api/audio/notes.txt", headers=auth_h, timeout=5)
                self.assertEqual(r_txt.status_code, 403)

                # 5) /api/remote/action: 허용 200 / 중복 409 / 금지 403
                r_act_ok = requests.post(
                    f"{base}/api/remote/action",
                    headers=auth_h,
                    json={"request_id": "api-act-1", "action": "system.status", "payload": {}},
                    timeout=5,
                )
                self.assertEqual(r_act_ok.status_code, 200)
                self.assertEqual(r_act_ok.json()["status"], "done")

                r_act_dup = requests.post(
                    f"{base}/api/remote/action",
                    headers=auth_h,
                    json={"request_id": "api-act-1", "action": "system.status", "payload": {}},
                    timeout=5,
                )
                self.assertEqual(r_act_dup.status_code, 409)
                self.assertEqual(r_act_dup.json()["error_code"], "duplicate_request_id")

                r_act_forb = requests.post(
                    f"{base}/api/remote/action",
                    headers=auth_h,
                    json={"request_id": "api-act-bad", "action": "cmd.exec", "payload": {"cmd": "dir"}},
                    timeout=5,
                )
                self.assertEqual(r_act_forb.status_code, 403)

                # 6) /api/jobs 최근 로그 조회
                r_jobs = requests.get(f"{base}/api/jobs?limit=10", headers=auth_h, timeout=5)
                self.assertEqual(r_jobs.status_code, 200)
                self.assertGreaterEqual(len(r_jobs.json()["jobs"]), 3)

    def test_remote_api_empty_token_always_401(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                web_dir=PKG_ROOT / "web",
                token="",
            ) as srv:
                r = requests.get(f"{srv.base_url}/api/status", headers={"X-Aki-Token": ""}, timeout=5)
                self.assertEqual(r.status_code, 401)


class TestTrayAndCLIRemoteIntegration(unittest.TestCase):
    def test_tray_controller_starts_and_stops_remote_services_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            data = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            data["remote_jobs"]["enabled"] = True
            data["remote_jobs"]["remote_jobs_dir"] = str(root / "drive_jobs")
            data["remote_jobs"]["poll_interval_sec"] = 0.5
            data["remote_api"]["enabled"] = True
            data["remote_api"]["host"] = "127.0.0.1"
            data["remote_api"]["port"] = 0
            cfg_path = cfg_dir / "agent.json"
            cfg_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            cfg = load_config(base_dir=root, config_path=cfg_path, ensure_dirs=True)
            ctrl = TrayController(base_dir=root, cfg=cfg, server_manager=_FakeServerManager())
            try:
                ctrl.startup()
                self.assertIsNotNone(ctrl.job_watcher)
                self.assertTrue(ctrl.job_watcher.is_running)
                self.assertIsNotNone(ctrl.remote_api)
                self.assertTrue(ctrl.remote_api.is_running)
                self.assertIn("리모컨 실행 중", ctrl.last_remote_status)
            finally:
                ctrl.shutdown()
                self.assertFalse(ctrl.job_watcher.is_running)
                self.assertFalse(ctrl.remote_api.is_running)

    def test_cli_subcommands_and_packaging_metadata(self) -> None:
        parser = build_parser()
        ns_jobs = parser.parse_args(["watch-jobs", "--once"])
        self.assertEqual(ns_jobs.command, "watch-jobs")
        self.assertTrue(ns_jobs.once)

        ns_api = parser.parse_args(["remote-api", "--host", "127.0.0.1", "--port", "8765"])
        self.assertEqual(ns_api.command, "remote-api")
        self.assertEqual(ns_api.host, "127.0.0.1")
        self.assertEqual(ns_api.port, 8765)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn('"web"', spec_text)
        self.assertIn('"aki_agent.job_watcher"', spec_text)
        self.assertIn('"aki_agent.remote_api"', spec_text)
        self.assertTrue((PKG_ROOT / "CHANGELOG_v0.6.0.md").exists())


if __name__ == "__main__":
    unittest.main()
