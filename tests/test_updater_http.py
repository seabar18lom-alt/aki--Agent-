import hashlib
import http.server
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from aki_agent.config import load_config
from aki_agent.tray_app import TraySettings, load_tray_settings, save_tray_settings
from aki_agent.updater import (
    UpdateError,
    check_for_update,
    download_update_zip,
    perform_update,
)


def _make_update_zip(path: Path) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("aki-agent/aki_agent/sample_mod.py", "VERSION = '0.5.0'\n")
        zf.writestr("aki-agent/config/agent.json", '{"custom": false}')
        zf.writestr("aki-agent/memory/chat.jsonl", "overwrite-attempt")
        zf.writestr("aki-agent/outputs/song.wav", b"bad-overwrite")
        zf.writestr("aki-agent/client_secrets.json", "{}")
        zf.writestr("aki-agent/token.json", "{}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestUpdaterEndToEndHTTP(unittest.TestCase):
    def test_mock_http_manifest_download_verify_apply_and_preserve(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv_dir = root / "srv"
            srv_dir.mkdir()
            zip_file = srv_dir / "aki-agent-v0.5.0.zip"
            good_sha = _make_update_zip(zip_file)

            class Handler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=str(srv_dir), **kwargs)

                def log_message(self, format, *args):
                    pass

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            try:
                base_url = f"http://127.0.0.1:{port}"
                manifest_good = {
                    "version": "0.5.0",
                    "download_url": f"{base_url}/aki-agent-v0.5.0.zip",
                    "sha256": good_sha,
                    "notes": "테스트 릴리즈",
                }
                manifest_bad = dict(manifest_good, sha256="0" * 64)
                (srv_dir / "latest.json").write_text(json.dumps(manifest_good), encoding="utf-8")
                (srv_dir / "latest_bad.json").write_text(json.dumps(manifest_bad), encoding="utf-8")

                # 1) manifest 조회
                upd_bad = check_for_update(
                    {"enabled": True, "manifest_url": f"{base_url}/latest_bad.json"},
                    "0.4.2",
                )
                self.assertIsNotNone(upd_bad)
                self.assertTrue(upd_bad.has_update)

                # 2) SHA-256 불일치 시 차단 및 임시 파일 삭제
                dl_dir = root / "dl"
                with self.assertRaises(UpdateError):
                    download_update_zip(upd_bad.download_url, dl_dir, upd_bad.sha256)
                self.assertFalse((dl_dir / "update_download.zip.part").exists())
                self.assertFalse((dl_dir / "update_download.zip").exists())

                # 3) 정상 manifest -> 다운로드 -> 검증 -> 인플레이스 적용 + 보존 파일 보호 + 백업
                target = root / "app"
                (target / "aki_agent").mkdir(parents=True)
                (target / "config").mkdir(parents=True)
                (target / "memory").mkdir(parents=True)
                (target / "outputs").mkdir(parents=True)
                (target / "aki_agent" / "sample_mod.py").write_text("VERSION = '0.4.2'\n", encoding="utf-8")
                (target / "config" / "agent.json").write_text('{"custom": true}', encoding="utf-8")
                (target / "memory" / "chat.jsonl").write_text("keep-memory", encoding="utf-8")
                (target / "outputs" / "song.wav").write_bytes(b"keep-audio")
                (target / "client_secrets.json").write_text('{"secret": 1}', encoding="utf-8")
                (target / "token.json").write_text('{"token": 1}', encoding="utf-8")

                upd = check_for_update(
                    {"enabled": True, "manifest_url": f"{base_url}/latest.json"},
                    "0.4.2",
                )
                result = perform_update(upd, target, is_frozen_exe=False)
                self.assertEqual(result["mode"], "in_place")
                self.assertFalse(result["requires_exit"])
                self.assertEqual((target / "aki_agent" / "sample_mod.py").read_text(encoding="utf-8"), "VERSION = '0.5.0'\n")
                self.assertEqual((target / ".backup_prev" / "aki_agent" / "sample_mod.py").read_text(encoding="utf-8"), "VERSION = '0.4.2'\n")
                # 사용자 데이터 보존 검증
                self.assertEqual((target / "config" / "agent.json").read_text(encoding="utf-8"), '{"custom": true}')
                self.assertEqual((target / "memory" / "chat.jsonl").read_text(encoding="utf-8"), "keep-memory")
                self.assertEqual((target / "outputs" / "song.wav").read_bytes(), b"keep-audio")
                self.assertEqual((target / "client_secrets.json").read_text(encoding="utf-8"), '{"secret": 1}')
                self.assertEqual((target / "token.json").read_text(encoding="utf-8"), '{"token": 1}')

                # 4) frozen .exe 모드(v0.7.2): 실행 중 exe를 건드리지 않고 staging + pending 예약만 남긴다
                launched = []
                exe_target = root / "exe_app"
                exe_target.mkdir()
                res_exe = perform_update(
                    upd,
                    exe_target,
                    is_frozen_exe=True,
                    launcher=lambda cmd, **kwargs: launched.append((cmd, kwargs)),
                )
                self.assertEqual(res_exe["mode"], "staged_for_launcher")
                self.assertTrue(res_exe["requires_exit"])
                # updater.bat을 실행하지 않는다(실행 중 교체 금지 — python311.dll 오류 방지)
                self.assertEqual(launched, [])
                self.assertFalse((exe_target / "updater.bat").exists())
                self.assertTrue((exe_target / ".update_staging" / "aki_agent" / "sample_mod.py").is_file())
                pending = json.loads((exe_target / ".update_pending.json").read_text(encoding="utf-8"))
                self.assertEqual(pending["version"], "0.5.0")
                self.assertEqual(pending["sha256"], good_sha)
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_save_tray_settings_updater_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            ex = json.loads(
                (Path(__file__).resolve().parent.parent / "config" / "agent.example.json").read_text(encoding="utf-8")
            )
            (cfg_dir / "agent.example.json").write_text(json.dumps(ex, ensure_ascii=False), encoding="utf-8")
            (cfg_dir / "agent.json").write_text(json.dumps({"version": "0.4.2", "youtube": {"default_privacy_status": "private"}}, ensure_ascii=False), encoding="utf-8")

            st = TraySettings(
                updater_enabled=True,
                updater_manifest_url="https://api.github.com/repos/seabar18lom-alt/aki-agent/releases/latest",
                updater_auto_apply=True,
            )
            save_tray_settings(root, st)
            cfg = load_config(base_dir=root)
            loaded = load_tray_settings(cfg)
            self.assertTrue(loaded.updater_enabled)
            self.assertEqual(loaded.updater_manifest_url, "https://api.github.com/repos/seabar18lom-alt/aki-agent/releases/latest")
            self.assertTrue(loaded.updater_auto_apply)
            self.assertEqual(cfg.youtube["default_privacy_status"], "private")


if __name__ == "__main__":
    unittest.main()
