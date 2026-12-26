import json
import tempfile
import unittest
from pathlib import Path

from aki_agent.config import load_config
from aki_agent.tray_app import TrayController, TraySettings, load_tray_settings, save_tray_settings


class _DummyServer:
    stop_on_exit = True

    def __init__(self):
        self.stopped = False

    def ensure_running(self):
        from aki_agent.gpt_sovits_server import ServerStatus

        return ServerStatus(running=True, owned=True, url="http://127.0.0.1:9880", message="ok")

    def stop(self):
        self.stopped = True
        return True


class TestTrayApp(unittest.TestCase):
    def test_save_tray_settings_preserves_other_user_keys(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            original = {
                "version": "0.4.0",
                "youtube": {"expected_channel_id": "UC0ddYeG_lC9uwZ_mRhClB-g", "default_privacy_status": "private"},
                "brain": {"ollama_model": "custom-model:latest"},
                "voice": {
                    "enabled": True,
                    "gpt_sovits": {
                        "enabled": True,
                        "text_split_method": "cut1",
                        "extra_params": {"temperature": 1},
                        "server": {"auto_start": True, "install_dir": ""},
                    },
                },
            }
            (cfg_dir / "agent.json").write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

            new_st = TraySettings(
                voice_enabled=False,
                gpt_sovits_enabled=True,
                server_auto_start=True,
                server_install_dir="C:/GPT-SoVITS",
                server_python_exe="runtime/python.exe",
                server_yaml="GPT_SoVITS/configs/tts_infer.yaml",
                ref_audio_path="assets/aki_ref_10s.wav",
                text_split_method="cut1",
                temperature=1,
                auto_play=False,
            )
            save_tray_settings(root, new_st)
            updated = json.loads((cfg_dir / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["brain"]["ollama_model"], "custom-model:latest")
            self.assertEqual(updated["youtube"]["expected_channel_id"], "UC0ddYeG_lC9uwZ_mRhClB-g")
            self.assertFalse(updated["voice"]["enabled"])
            self.assertEqual(updated["voice"]["gpt_sovits"]["server"]["install_dir"], "C:/GPT-SoVITS")
            self.assertEqual(updated["voice"]["gpt_sovits"]["text_split_method"], "cut1")
            self.assertEqual(updated["voice"]["gpt_sovits"]["extra_params"]["temperature"], 1)

    def test_v04_migration_upgrades_v03_defaults_safely(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            example = json.loads(
                (Path(__file__).resolve().parent.parent / "config" / "agent.example.json").read_text(encoding="utf-8")
            )
            (cfg_dir / "agent.example.json").write_text(json.dumps(example, ensure_ascii=False), encoding="utf-8")
            user_v03 = {
                "version": "0.3.0",
                "voice": {
                    "gpt_sovits": {
                        "text_split_method": "cut5",
                        "prompt_text": "안녕하세요 오늘도 좋은 아침이에요 지금 시각은 아침 여덟 시 십 분입니다",
                        "extra_params": {},
                    }
                },
            }
            (cfg_dir / "agent.json").write_text(json.dumps(user_v03, ensure_ascii=False), encoding="utf-8")
            cfg = load_config(base_dir=root)
            gs = cfg.voice["gpt_sovits"]
            self.assertEqual(gs["text_split_method"], "cut1")
            self.assertEqual(gs["extra_params"]["temperature"], 1)
            self.assertIn("국밥", gs["prompt_text"])
            self.assertIn("voice.gpt_sovits.text_split_method", cfg.migrations)

    def test_tray_controller_startup_and_shutdown(self):
        dummy_srv = _DummyServer()
        cfg = load_config(base_dir=Path(__file__).resolve().parent.parent)
        ctrl = TrayController(base_dir=cfg.base_dir, cfg=cfg, server_manager=dummy_srv)
        st = ctrl.startup()
        self.assertTrue(st.running)
        self.assertTrue(ctrl.shutdown())
        self.assertTrue(dummy_srv.stopped)
        loaded = load_tray_settings(cfg)
        self.assertEqual(loaded.text_split_method, "cut1")
        self.assertEqual(loaded.temperature, 1)


if __name__ == "__main__":
    unittest.main()
