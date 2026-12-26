import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from aki_agent.config import load_config
from aki_agent.gpt_sovits_server import apply_weights
from aki_agent.tray_app import (
    TraySettings,
    format_status_summary,
    load_tray_settings,
    save_tray_settings,
)
from aki_agent.updater import (
    UpdateError,
    apply_zip_update,
    check_for_update,
    is_newer_version,
    write_updater_bat,
)
from aki_agent.voice import summarize_fallback_reason_ko


class _FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class TestV041Features(unittest.TestCase):
    def test_apply_weights_calls_api_for_existing_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pth = root / "aki_v3_e12_s1500.pth"
            ckpt = root / "aki_v3-e30.ckpt"
            pth.write_bytes(b"pth")
            ckpt.write_bytes(b"ckpt")
            called = []

            def fake_get(url, params=None, timeout=15.0):
                called.append((url, params))
                return _FakeResp(200)

            ok, msg = apply_weights("http://127.0.0.1:9880", str(pth), str(ckpt), http_get=fake_get)
            self.assertTrue(ok)
            self.assertIn("aki_v3_e12_s1500.pth", msg)
            self.assertIn("aki_v3-e30.ckpt", msg)
            self.assertEqual(len(called), 2)
            self.assertTrue(called[0][0].endswith("/set_sovits_weights"))
            self.assertTrue(called[1][0].endswith("/set_gpt_weights"))

    def test_apply_weights_missing_file_reports_korean_error(self):
        ok, msg = apply_weights("http://127.0.0.1:9880", "/missing/a.pth", "")
        self.assertFalse(ok)
        self.assertIn("파일 없음", msg)

    def test_save_weights_and_format_status_summary(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            ex = json.loads(
                (Path(__file__).resolve().parent.parent / "config" / "agent.example.json").read_text(encoding="utf-8")
            )
            (cfg_dir / "agent.example.json").write_text(json.dumps(ex, ensure_ascii=False), encoding="utf-8")
            (cfg_dir / "agent.json").write_text(json.dumps({"version": "0.4.1", "brain": {"ollama_model": "my-model"}}, ensure_ascii=False), encoding="utf-8")

            st = TraySettings(
                sovits_weights_path="C:/models/aki_v3_e12_s1500.pth",
                gpt_weights_path="C:/models/aki_v3-e30.ckpt",
                ref_audio_path="assets/18_ref_cut.wav",
            )
            save_tray_settings(root, st)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["ollama_model"], "my-model")
            loaded = load_tray_settings(cfg)
            self.assertEqual(loaded.sovits_weights_path, "C:/models/aki_v3_e12_s1500.pth")
            self.assertEqual(loaded.gpt_weights_path, "C:/models/aki_v3-e30.ckpt")
            summary = format_status_summary(cfg, "정상 (gpt_sovits)")
            self.assertIn("aki_v3_e12_s1500.pth", summary)
            self.assertIn("aki_v3-e30.ckpt", summary)
            self.assertIn("18_ref_cut.wav", summary)

    def test_summarize_fallback_reason_ko(self):
        self.assertIn("레퍼런스", summarize_fallback_reason_ko("레퍼런스 오디오 없음", "edge_tts", True))
        self.assertIn("타임아웃", summarize_fallback_reason_ko("timeout after 120s", "edge_tts", True))
        self.assertIn("미기동", summarize_fallback_reason_ko("연결할 수 없습니다", "edge_tts", True))
        self.assertIn("가중치", summarize_fallback_reason_ko("missing aki_v3.pth", "edge_tts", True))
        self.assertIn("정상", summarize_fallback_reason_ko("", "gpt_sovits", False))

    def test_updater_disabled_and_check_manifest(self):
        self.assertIsNone(check_for_update({"enabled": False, "manifest_url": "https://x/latest.json"}, "0.4.1"))
        self.assertIsNone(check_for_update({"enabled": True, "manifest_url": ""}, "0.4.1"))
        self.assertTrue(is_newer_version("0.4.1", "0.4.2"))
        self.assertFalse(is_newer_version("0.4.1", "0.4.1"))

        info = check_for_update(
            {"enabled": True, "manifest_url": "https://example.com/latest.json"},
            "0.4.1",
            http_get=lambda url, timeout=10: _FakeResp(
                200,
                {"version": "0.5.0", "download_url": "https://example.com/aki.zip", "sha256": "abc"},
            ),
        )
        self.assertIsNotNone(info)
        self.assertTrue(info.has_update)
        self.assertEqual(info.latest_version, "0.5.0")

    def test_updater_apply_zip_preserves_user_data_and_verifies_sha256(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "app"
            (target / "config").mkdir(parents=True)
            (target / "memory").mkdir(parents=True)
            (target / "outputs").mkdir(parents=True)
            (target / "config" / "agent.json").write_text('{"custom": true}', encoding="utf-8")
            (target / "memory" / "chat.jsonl").write_text("keep-me", encoding="utf-8")
            (target / "outputs" / "song.wav").write_bytes(b"keep-wav")
            (target / "hello.py").write_text("v1", encoding="utf-8")

            upd_zip = root / "upd.zip"
            with zipfile.ZipFile(upd_zip, "w") as zf:
                zf.writestr("aki-agent/hello.py", "v2")
                zf.writestr("aki-agent/config/agent.json", '{"custom": false}')
                zf.writestr("aki-agent/memory/chat.jsonl", "overwrite-attempt")
            sha = hashlib.sha256(upd_zip.read_bytes()).hexdigest()

            # 해시 불일치 차단
            with self.assertRaises(UpdateError):
                apply_zip_update(upd_zip, target, "0" * 64)

            # 정상 적용 + 사용자 데이터 보존 + 백업 확인
            applied = apply_zip_update(upd_zip, target, sha)
            self.assertIn("hello.py", applied)
            self.assertEqual((target / "hello.py").read_text(encoding="utf-8"), "v2")
            self.assertEqual((target / ".backup_prev" / "hello.py").read_text(encoding="utf-8"), "v1")
            self.assertEqual((target / "config" / "agent.json").read_text(encoding="utf-8"), '{"custom": true}')
            self.assertEqual((target / "memory" / "chat.jsonl").read_text(encoding="utf-8"), "keep-me")
            self.assertEqual((target / "outputs" / "song.wav").read_bytes(), b"keep-wav")

            bat = write_updater_bat(target, root / "staging")
            raw = bat.read_bytes()
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))


if __name__ == "__main__":
    unittest.main()
