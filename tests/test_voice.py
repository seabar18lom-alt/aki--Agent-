import tempfile
import unittest
import wave
from pathlib import Path

from aki_agent.voice import (
    GPTSoVITSPluginTemplate,
    TTSAdapter,
    VoiceEngine,
)


class FailingAdapter(TTSAdapter):
    name = "failing_test"

    def synthesize(self, text: str, output_path: Path):
        raise RuntimeError("network offline")


class TestVoiceEngine(unittest.TestCase):
    def test_offline_fallback_creates_valid_wav(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "audio"
            engine = VoiceEngine(
                voice_cfg={"auto_play": False, "offline_fallback_enabled": True},
                output_dir=out_dir,
                adapter=FailingAdapter(),
            )
            res = engine.speak("테스트 알림입니다.")
            self.assertTrue(res.used_fallback)
            self.assertEqual(res.adapter_name, "offline_fallback")
            self.assertTrue(res.output_path.exists())
            with wave.open(str(res.output_path), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertGreater(wf.getnframes(), 0)

    def test_plugin_template_raises_not_implemented(self):
        plugin = GPTSoVITSPluginTemplate()
        with self.assertRaises(NotImplementedError):
            plugin.synthesize("hello", Path("out.wav"))


if __name__ == "__main__":
    unittest.main()
