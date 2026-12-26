import tempfile
import unittest
import wave
from pathlib import Path

import requests

from aki_agent.gpt_sovits_plugin import GPTSoVITSAdapter, GPTSoVITSError
from aki_agent.voice import EdgeTTSAdapter, SynthesisResult, TTSAdapter, VoiceEngine, load_adapter

RIFF_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 36


class _FakeResp:
    def __init__(self, content=RIFF_BYTES, status_code=200, headers=None, json_data=None):
        self.content = content
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "audio/wav"}
        self._json = json_data
        self._raise = status_code >= 400

    def raise_for_status(self):
        if self._raise:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class _FakeEdge(TTSAdapter):
    name = "edge_tts"

    def __init__(self):
        self.calls = []

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        self.calls.append(text)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(b"\x00\x00" * 100)
        return SynthesisResult(text=text, output_path=output_path, adapter_name=self.name, detail="voice=fake")


class TestGPTSoVITSAdapter(unittest.TestCase):
    def _ref_file(self, root: Path) -> Path:
        ref = root / "assets" / "aki_ref_10s.wav"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_bytes(RIFF_BYTES)
        return ref

    def test_success_calls_local_tts_api_and_writes_wav(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ref = self._ref_file(root)
            captured = {}

            def fake_post(url, **kwargs):
                captured["url"] = url
                captured["json"] = kwargs.get("json")
                captured["timeout"] = kwargs.get("timeout")
                return _FakeResp(RIFF_BYTES + b"audio")

            adapter = GPTSoVITSAdapter(
                api_url="http://127.0.0.1:9880/",
                ref_audio_path="assets/aki_ref_10s.wav",
                prompt_text="안녕하세요 오늘도 좋은 아침이에요",
                text_lang="ko",
                prompt_lang="ko",
                base_dir=root,
                http_post=fake_post,
            )
            out = root / "out.wav"
            res = adapter.synthesize("테스트 문장입니다.", out)
            self.assertFalse(res.used_fallback)
            self.assertEqual(res.adapter_name, "gpt_sovits")
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), RIFF_BYTES + b"audio")
            self.assertEqual(captured["url"], "http://127.0.0.1:9880/tts")
            payload = captured["json"]
            self.assertEqual(payload["text"], "테스트 문장입니다.")
            self.assertEqual(payload["text_lang"], "ko")
            self.assertEqual(payload["prompt_lang"], "ko")
            self.assertEqual(payload["ref_audio_path"], str(ref.resolve()))
            self.assertEqual(payload["prompt_text"], "안녕하세요 오늘도 좋은 아침이에요")
            self.assertEqual(payload["text_split_method"], "cut1")
            self.assertEqual(payload["temperature"], 1)
            self.assertEqual(payload["media_type"], "wav")
            self.assertEqual(captured["timeout"], (2.0, 120.0))

    def test_connection_error_falls_back_to_edge_tts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._ref_file(root)

            def fail_post(url, **kwargs):
                raise requests.exceptions.ConnectionError("connection refused")

            fake_edge = _FakeEdge()
            adapter = GPTSoVITSAdapter(base_dir=root, http_post=fail_post, edge_tts_fallback=fake_edge)
            with self.assertLogs("aki_agent.voice", level="WARNING") as logs:
                res = adapter.synthesize("서버 꺼짐 테스트", root / "out.wav")
            self.assertTrue(res.used_fallback)
            self.assertEqual(res.adapter_name, "edge_tts")
            self.assertEqual(fake_edge.calls, ["서버 꺼짐 테스트"])
            self.assertIn("자동 폴백", res.detail)
            self.assertTrue(any("GPT-SoVITS" in m for m in logs.output))

    def test_timeout_falls_back_to_edge_tts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._ref_file(root)

            def timeout_post(url, **kwargs):
                raise requests.exceptions.Timeout("timed out")

            fake_edge = _FakeEdge()
            adapter = GPTSoVITSAdapter(base_dir=root, http_post=timeout_post, edge_tts_fallback=fake_edge)
            res = adapter.synthesize("타임아웃 테스트", root / "out.wav")
            self.assertTrue(res.used_fallback)
            self.assertEqual(res.adapter_name, "edge_tts")
            self.assertIn("타임아웃", res.detail)

    def test_http_error_and_json_error_fall_back(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._ref_file(root)
            fake_edge = _FakeEdge()
            adapter = GPTSoVITSAdapter(
                base_dir=root,
                http_post=lambda url, **kw: _FakeResp(status_code=500, content=b"boom"),
                edge_tts_fallback=fake_edge,
            )
            res = adapter.synthesize("오류 테스트", root / "out.wav")
            self.assertTrue(res.used_fallback)
            self.assertEqual(fake_edge.calls, ["오류 테스트"])

            adapter2 = GPTSoVITSAdapter(
                base_dir=root,
                http_post=lambda url, **kw: _FakeResp(
                    status_code=200,
                    content=b'{"message": "ref audio not found"}',
                    headers={"Content-Type": "application/json"},
                    json_data={"message": "ref audio not found"},
                ),
                edge_tts_fallback=fake_edge,
            )
            res2 = adapter2.synthesize("JSON 오류", root / "out2.wav")
            self.assertTrue(res2.used_fallback)
            self.assertEqual(fake_edge.name, res2.adapter_name)

    def test_missing_ref_audio_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_edge = _FakeEdge()
            adapter = GPTSoVITSAdapter(
                base_dir=root,
                ref_audio_path="assets/does_not_exist.wav",
                http_post=lambda url, **kw: (_ for _ in ()).throw(AssertionError("HTTP should not be called")),
                edge_tts_fallback=fake_edge,
            )
            res = adapter.synthesize("레퍼런스 없음", root / "out.wav")
            self.assertTrue(res.used_fallback)
            self.assertEqual(res.adapter_name, "edge_tts")

    def test_no_fallback_raises_when_server_down(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._ref_file(root)
            adapter = GPTSoVITSAdapter(
                base_dir=root,
                fallback_to_edge_tts=False,
                http_post=lambda url, **kw: (_ for _ in ()).throw(ConnectionError("down")),
            )
            with self.assertRaises(GPTSoVITSError):
                adapter.synthesize("폴백 비활성", root / "out.wav")


class TestVoiceProviderResolution(unittest.TestCase):
    def test_provider_gpt_sovits_and_legacy_edge_config(self):
        adapter = load_adapter({"provider": "gpt_sovits", "gpt_sovits": {"enabled": True}})
        self.assertIsInstance(adapter, GPTSoVITSAdapter)

        # v0.2.x 사용자 config(provider=edge_tts)를 덮어쓰기만 해도 gpt_sovits.enabled=true면 GPT-SoVITS 우선
        legacy = load_adapter({"provider": "edge_tts", "gpt_sovits": {"enabled": True}})
        self.assertIsInstance(legacy, GPTSoVITSAdapter)

        # edge_tts만 강제하려면 gpt_sovits.enabled=false
        plain = load_adapter({"provider": "edge_tts", "gpt_sovits": {"enabled": False}})
        self.assertIsInstance(plain, EdgeTTSAdapter)

    def test_voice_engine_falls_back_to_edge_when_gpt_unreachable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "assets").mkdir(parents=True)
            (root / "assets" / "aki_ref_10s.wav").write_bytes(RIFF_BYTES)
            fake_edge = _FakeEdge()
            gpt = GPTSoVITSAdapter(
                base_dir=root,
                http_post=lambda url, **kw: (_ for _ in ()).throw(ConnectionError("down")),
                edge_tts_fallback=fake_edge,
                fallback_to_edge_tts=True,
            )
            engine = VoiceEngine(
                voice_cfg={"auto_play": False, "offline_fallback_enabled": True},
                output_dir=root / "audio",
                adapter=gpt,
                fallback_adapter=fake_edge,
            )
            res = engine.speak("엔진 폴백 테스트")
            self.assertTrue(res.used_fallback)
            self.assertEqual(res.adapter_name, "edge_tts")
            self.assertTrue(res.output_path.exists())


if __name__ == "__main__":
    unittest.main()
