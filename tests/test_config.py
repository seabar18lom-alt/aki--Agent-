import json
import tempfile
import unittest
from pathlib import Path

from aki_agent.config import ConfigError, DEFAULT_EXPECTED_CHANNEL_ID, load_config


class TestConfig(unittest.TestCase):
    def _write_example_tree(self, root: Path) -> None:
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        example = {
            "agent_name": "aki-agent",
            "version": "0.1.0",
            "paths": {
                "memory_dir": "memory",
                "audio_output_dir": "outputs/audio",
                "video_output_dir": "outputs/video",
                "ledger_file": "outputs/ledger/upload_ledger.json",
                "pending_actions_file": "pending_actions.json",
                "api_usage_file": "api_usage.json",
                "persona_file": "config/persona.aki.json",
            },
            "brain": {
                "fallback_api": {"enabled": False, "daily_cost_limit_usd": 0.5}
            },
            "video": {
                "repo_path": "../audio-video-program-",
                "cli_module": "lyricsync.cli",
                "default_encoder": "auto",
                "default_size": "가로 FHD · 1920×1080",
            },
            "youtube": {
                "expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID,
                "default_privacy_status": "private",
                "default_made_for_kids": False,
                "require_approval": True,
            },
        }
        (cfg_dir / "agent.example.json").write_text(json.dumps(example), encoding="utf-8")
        (cfg_dir / "persona.aki.example.json").write_text(
            json.dumps({"confirmed_only": True, "identity": {"name_ko": "아키"}}),
            encoding="utf-8",
        )

    def test_load_defaults_from_example(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_example_tree(root)
            cfg = load_config(base_dir=root, ensure_dirs=True)
            self.assertEqual(cfg.youtube["expected_channel_id"], DEFAULT_EXPECTED_CHANNEL_ID)
            self.assertEqual(cfg.youtube["default_privacy_status"], "private")
            self.assertFalse(cfg.youtube["default_made_for_kids"])
            self.assertTrue(cfg.memory_dir.exists())
            self.assertTrue(cfg.persona["confirmed_only"])

    def test_reject_made_for_kids_true(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_example_tree(root)
            (root / "config" / "agent.json").write_text(
                json.dumps({"youtube": {"default_made_for_kids": True}}),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(base_dir=root)

    def test_reject_disable_approval(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_example_tree(root)
            (root / "config" / "agent.json").write_text(
                json.dumps({"youtube": {"require_approval": False}}),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(base_dir=root)


if __name__ == "__main__":
    unittest.main()
