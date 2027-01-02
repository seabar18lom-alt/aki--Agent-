"""aki-agent v1.21.0 테스트 — 🎚️ 아키 목소리 음량 슬라이더 UI (PC HUD 설정 탭 + 폰 리모컨 ⚙️ 설정 탭).

1. 버전/문서/체인지로그/README/PWA 계약(1.19.2)
2. `coerce_output_volume` · `output_volume_percent` — 경계·클램프·잘못된 타입
3. `VoiceEngine.set_output_volume` — 재시작 없이 같은 엔진의 다음 발화부터 즉시 반영 (라이브)
4. `update_voice_output_volume` — agent.json의 voice.output_volume만 원자 저장 · 다른 키 100% 보존 · 토큰 로그 없음
5. HTTP 종단 — GET/POST /api/voice/volume (401 · CSRF 403 · 정상 · 경계 0·1.0·1.5 · 범위 밖 클램프 · 잘못된 값 400 · 실행 중 엔진 즉시 반영)
6. TrayController — set_voice_output_volume 저장 + cfg + 실행 중 엔진 + hud_snapshot 동기화
7. PySide6 오프스크린 — PC HUD 설정 탭 슬라이더(0~150%, step 5%, 기본 100%) · 숫자 표시 · 디바운스/릴리스 저장 · 스냅샷 동기화
8. 폰 리모컨 웹 계약 — HTML 슬라이더 · app.js 이벤트/저장 · styles.css 나전 톤/44px · sw.js 캐시 버프
"""

from __future__ import annotations

import json
import logging
import shutil
import struct
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import requests

import aki_agent
from aki_agent.config import ConfigError, load_config, update_voice_output_volume
from aki_agent.voice import (
    OUTPUT_VOLUME_DEFAULT,
    OUTPUT_VOLUME_MAX,
    OUTPUT_VOLUME_MIN,
    SynthesisResult,
    TTSAdapter,
    VoiceEngine,
    coerce_output_volume,
    output_volume_percent,
    resolve_output_volume,
)

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_TOKEN = "v1192-secret-token-0123456789abcdef"
TEST_PIN = "731946"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


def _write_wav(path: Path, samples: list[int]) -> None:
    payload = b"".join(struct.pack("<h", int(s)) for s in samples)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(payload)


def _read_wav_samples(path: Path) -> list[int]:
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return [struct.unpack("<h", raw[i : i + 2])[0] for i in range(0, len(raw), 2)]


class _WavAdapter(TTSAdapter):
    """합성 결과로 정해진 샘플의 WAV를 쓰는 가짜 어댑터."""

    def __init__(self, name: str, samples: list[int]) -> None:
        self.name = name
        self.samples = list(samples)

    def synthesize(self, text: str, output_path: Path) -> SynthesisResult:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        _write_wav(output_path, self.samples)
        return SynthesisResult(text=text, output_path=output_path, adapter_name=self.name)


# ---------------------------------------------------------------------------
# 1. 버전/문서 계약
# ---------------------------------------------------------------------------
class TestV1192Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.21.0")
        example = _example()
        self.assertEqual(example["version"], "1.21.0")
        self.assertEqual(example["voice"]["output_volume"], 1.0)
        self.assertIn("v1.19.2", example["voice"]["output_volume_note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.19.2.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "output_volume",
            "set_output_volume",
            "0%~150%",
            "/api/voice/volume",
            "HUD",
            "리모컨",
            "pc-remote-v1192",
            "보존",
            "한계",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.21.0", readme)
        self.assertIn("v1.21.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.19.2.md", readme)
        self.assertIn("set_output_volume", readme)
        self.assertIn("/api/voice/volume", readme)

        index = _web("index.html")
        self.assertIn("aki-agent v1.21.0", index)
        self.assertIn(">v1.21.0<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads(_web(name))
            self.assertIn("v1.21.0", manifest["description"])
        sw = _web("sw.js")
        self.assertIn("pc-remote-v1210", sw)
        self.assertNotIn("pc-remote-v1192", sw)

    def test_remote_web_ui_voice_volume_slider_contract(self) -> None:
        html = _web("index.html")
        js = _web("app.js")
        css = _web("styles.css")

        self.assertIn('id="cardVoiceVolume"', html)
        self.assertIn('id="voiceVolumeSlider"', html)
        self.assertIn('id="voiceVolumeValue"', html)
        self.assertIn('type="range"', html)
        self.assertIn('min="0"', html)
        self.assertIn('max="150"', html)
        self.assertIn('step="5"', html)
        self.assertIn('value="100"', html)
        self.assertIn("🔊 아키 목소리 크기", html)
        # 설정 탭(settingsView) 안에 있어야 한다
        self.assertLess(html.index('id="settingsView"'), html.index('id="cardVoiceVolume"'))
        self.assertLess(html.index('id="cardVoiceVolume"'), html.index('<footer class="shell-footer">'))

        self.assertIn("/api/voice/volume", js)
        self.assertIn("onVoiceVolumeInput", js)
        self.assertIn("onVoiceVolumeChange", js)
        self.assertIn("saveVoiceVolume", js)
        self.assertIn("fetchVoiceVolume", js)
        self.assertIn('addEventListener("input"', js)
        self.assertIn('addEventListener("change"', js)
        self.assertIn("voiceVolumePct", js)
        self.assertIn("output_volume", js)

        self.assertIn(".voice-slider", css)
        self.assertIn("::-webkit-slider-thumb", css)
        self.assertIn("::-moz-range-thumb", css)
        for color in ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7"):
            self.assertIn(color, css)
        self.assertIn("44px", css)

    def test_tray_wiring_source_contract(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for token in (
            "def voice_output_volume",
            "def set_voice_output_volume",
            "\"set_voice_output_volume\": controller.set_voice_output_volume",
            "voice_volume_provider=self.voice_output_volume",
            "voice_volume_setter=self.set_voice_output_volume",
            "\"voice_output_volume\": self.voice_output_volume()",
            "engine.set_output_volume(saved)",
        ):
            self.assertIn(token, src, token)


# ---------------------------------------------------------------------------
# 2. 입력 정규화
# ---------------------------------------------------------------------------
class TestCoerceOutputVolume(unittest.TestCase):
    def test_valid_and_boundaries(self) -> None:
        self.assertEqual(coerce_output_volume(0), 0.0)
        self.assertEqual(coerce_output_volume(0.05), 0.05)
        self.assertEqual(coerce_output_volume(1.0), 1.0)
        self.assertEqual(coerce_output_volume(1.3), 1.3)
        self.assertEqual(coerce_output_volume(1.5), 1.5)
        self.assertEqual(coerce_output_volume(0.6), 0.6)
        self.assertIsInstance(coerce_output_volume(1), float)

    def test_out_of_range_is_clamped(self) -> None:
        self.assertEqual(coerce_output_volume(1.51), OUTPUT_VOLUME_MAX)
        self.assertEqual(coerce_output_volume(2.0), 1.5)
        self.assertEqual(coerce_output_volume(99), 1.5)
        self.assertEqual(coerce_output_volume(-0.01), OUTPUT_VOLUME_MIN)
        self.assertEqual(coerce_output_volume(-3), 0.0)

    def test_invalid_types_raise(self) -> None:
        for bad in ("1.0", "loud", "", None, True, False, [], {}, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    coerce_output_volume(bad)

    def test_percent_conversion(self) -> None:
        self.assertEqual(output_volume_percent(0.0), 0)
        self.assertEqual(output_volume_percent(1.0), 100)
        self.assertEqual(output_volume_percent(1.3), 130)
        self.assertEqual(output_volume_percent(1.5), 150)
        self.assertEqual(output_volume_percent(2.0), 150)
        self.assertEqual(output_volume_percent(-1), 0)
        self.assertEqual(output_volume_percent("loud"), 100)

    def test_resolve_still_safe_for_config(self) -> None:
        # v1.19.1 계약 유지: 설정 파일의 잘못된 값은 예외 없이 기본 1.0
        self.assertEqual(resolve_output_volume({"output_volume": "loud"}), 1.0)
        self.assertEqual(resolve_output_volume({"output_volume": None}), 1.0)
        self.assertEqual(resolve_output_volume({"output_volume": 2.0}), 1.5)


# ---------------------------------------------------------------------------
# 3. VoiceEngine 라이브 반영
# ---------------------------------------------------------------------------
class TestVoiceEngineLiveVolume(unittest.TestCase):
    SAMPLES = [1000, -1000, 20000, -20000]

    def test_set_output_volume_applies_to_next_speak_without_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = VoiceEngine(
                voice_cfg={"auto_play": False, "output_volume": 1.0},
                output_dir=Path(td) / "audio",
                adapter=_WavAdapter("gpt_sovits", self.SAMPLES),
                fallback_adapter=_WavAdapter("edge_tts", self.SAMPLES),
            )
            self.assertEqual(engine.output_volume(), 1.0)
            res1 = engine.speak("기본", play=False)
            self.assertEqual(_read_wav_samples(res1.output_path), self.SAMPLES)

            # 재시작 없이 같은 엔진 인스턴스에서 즉시 0.5배
            self.assertEqual(engine.set_output_volume(0.5), 0.5)
            self.assertEqual(engine.output_volume(), 0.5)
            res2 = engine.speak("절반", play=False)
            self.assertEqual(_read_wav_samples(res2.output_path), [500, -500, 10000, -10000])

            # 다시 1.5배 부스트 → 포화 클램프
            engine.set_output_volume(1.5)
            res3 = engine.speak("최대", play=False)
            self.assertEqual(_read_wav_samples(res3.output_path), [1500, -1500, 30000, -30000])

            # 0% → 같은 길이 무음
            engine.set_output_volume(0)
            res4 = engine.speak("무음", play=False)
            self.assertEqual(_read_wav_samples(res4.output_path), [0, 0, 0, 0])

    def test_out_of_range_is_clamped_and_bad_type_keeps_previous(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = VoiceEngine(
                voice_cfg={"auto_play": False, "output_volume": 0.8},
                output_dir=Path(td) / "audio",
                adapter=_WavAdapter("gpt_sovits", self.SAMPLES),
                fallback_adapter=_WavAdapter("edge_tts", self.SAMPLES),
            )
            self.assertEqual(engine.set_output_volume(2.0), 1.5)
            self.assertEqual(engine.output_volume(), 1.5)
            self.assertEqual(engine.set_output_volume(-1), 0.0)
            engine.set_output_volume(0.8)
            for bad in ("loud", None, True, float("nan")):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        engine.set_output_volume(bad)
                    self.assertEqual(engine.output_volume(), 0.8)
            res = engine.speak("그대로", play=False)
            self.assertEqual(_read_wav_samples(res.output_path), [800, -800, 16000, -16000])


# ---------------------------------------------------------------------------
# 4. 설정 파일 원자 저장 · 다른 키 보존
# ---------------------------------------------------------------------------
class TestUpdateVoiceOutputVolumeConfig(unittest.TestCase):
    def _tree(self, root: Path, agent_json: dict | None = None) -> None:
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        shutil.copyfile(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
        if agent_json is not None:
            (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")

    def _user_agent(self) -> dict:
        return {
            "version": "1.19.0",
            "agent_name": "아키",
            "brain": {"ollama_model": "qwen2.5:14b-instruct-q4_K_M", "concise_mode": False},
            "remote_api": {"enabled": True, "token": TEST_TOKEN, "host": "100.101.102.103", "port": 8765},
            "voice": {
                "enabled": True,
                "provider": "gpt_sovits",
                "output_volume": 0.7,
                "gpt_sovits": {"enabled": True, "fallback_to_edge_tts": True},
            },
            "user_custom": {"keep": ["me", 1, 2]},
        }

    def test_only_voice_output_volume_changes_everything_else_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = self._user_agent()
            self._tree(root, before)
            saved = update_voice_output_volume(root, value=1.3)
            self.assertEqual(saved, 1.3)
            path = root / "config" / "agent.json"
            after = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(after["voice"]["output_volume"], 1.3)
            # 나머지는 100% 동일
            expect = json.loads(json.dumps(before))
            expect["voice"]["output_volume"] = 1.3
            self.assertEqual(after, expect)
            self.assertEqual(after["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
            self.assertEqual(after["remote_api"]["token"], TEST_TOKEN)
            self.assertEqual(after.get("version"), "1.19.0")
            # 원자 저장: .tmp 잔여 없음
            self.assertEqual(list((root / "config").glob("*.tmp")), [])
            # 로드해도 새 값
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.voice.get("output_volume"), 1.3)
            self.assertEqual(resolve_output_volume(cfg.voice), 1.3)

    def test_clamps_out_of_range_and_rejects_bad_type(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = self._user_agent()
            self._tree(root, before)
            self.assertEqual(update_voice_output_volume(root, value=9), 1.5)
            self.assertEqual(update_voice_output_volume(root, value=-2), 0.0)
            self.assertEqual(update_voice_output_volume(root, value=0), 0.0)
            self.assertEqual(update_voice_output_volume(root, value=1.5), 1.5)
            after_bad = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            for bad in ("loud", None, True, [1], float("nan")):
                with self.subTest(bad=bad):
                    with self.assertRaises(ConfigError):
                        update_voice_output_volume(root, value=bad)
            # 잘못된 타입 시도 뒤에도 파일은 그대로(마지막 정상값 1.5)
            self.assertEqual(json.loads((root / "config" / "agent.json").read_text(encoding="utf-8")), after_bad)
            self.assertEqual(after_bad["voice"]["output_volume"], 1.5)

    def test_creates_agent_json_from_example_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, None)
            self.assertEqual(update_voice_output_volume(root, value=0.45), 0.45)
            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["voice"]["output_volume"], 0.45)
            self.assertEqual(data["version"], _example()["version"])

    def test_token_never_logged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, self._user_agent())
            records: list[str] = []

            class _Capture(logging.Handler):
                def emit(self, record: logging.LogRecord) -> None:  # noqa: D401
                    try:
                        records.append(self.format(record))
                    except Exception:
                        records.append(str(record.msg))

            handler = _Capture(level=logging.DEBUG)
            root_logger = logging.getLogger()
            old_level = root_logger.level
            root_logger.addHandler(handler)
            root_logger.setLevel(logging.DEBUG)
            try:
                update_voice_output_volume(root, value=1.2)
            finally:
                root_logger.removeHandler(handler)
                root_logger.setLevel(old_level)
            self.assertNotIn(TEST_TOKEN, "\n".join(records))


# ---------------------------------------------------------------------------
# 5. HTTP 종단 — /api/voice/volume
# ---------------------------------------------------------------------------
class TestVoiceVolumeApi(unittest.TestCase):
    def _build(self, root: Path, *, engine: VoiceEngine | None = None, user_agent: dict | None = None):
        from aki_agent.remote_api import RemoteAPIServer

        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        if user_agent is not None:
            (cfg_dir / "agent.json").write_text(json.dumps(user_agent, ensure_ascii=False, indent=2), encoding="utf-8")
        kwargs: dict = {}
        if engine is not None:

            def _provider() -> float:
                return engine.output_volume()

            def _setter(vol: float) -> dict:
                saved = update_voice_output_volume(root, value=vol)
                engine.set_output_volume(saved)
                return {"ok": True, "output_volume": saved}

            kwargs["voice_volume_provider"] = _provider
            kwargs["voice_volume_setter"] = _setter
        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0},
            base_dir=root,
            audio_dir=root / "outputs" / "audio",
            screenshot_dir=root / "outputs" / "skydive",
            token=TEST_TOKEN,
            pairing_pin=TEST_PIN,
            **kwargs,
        )
        return srv

    def _agent(self, output_volume: float | None = None) -> dict:
        voice: dict = {"enabled": True, "provider": "gpt_sovits"}
        if output_volume is not None:
            voice["output_volume"] = output_volume
        return {
            "version": "1.19.1",
            "brain": {"ollama_model": "qwen2.5:14b-instruct-q4_K_M"},
            "remote_api": {"enabled": True, "token": TEST_TOKEN},
            "voice": voice,
        }

    def test_unauthenticated_401_and_csrf_403(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = self._build(root, user_agent=self._agent())
            with srv:
                base = srv.base_url
                r_get = requests.get(f"{base}/api/voice/volume", timeout=5)
                self.assertEqual(r_get.status_code, 401)
                r_post = requests.post(f"{base}/api/voice/volume", json={"output_volume": 1.2}, timeout=5)
                self.assertEqual(r_post.status_code, 401)
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}
                r_csrf = requests.post(
                    f"{base}/api/voice/volume",
                    headers={**hdr, "Origin": "https://evil.example.com"},
                    json={"output_volume": 1.2},
                    timeout=5,
                )
                self.assertEqual(r_csrf.status_code, 403)
                self.assertEqual(r_csrf.json()["error_code"], "csrf_origin_mismatch")
                # 무인증 요청으로는 파일이 바뀌지 않는다
                self.assertIsNone(json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))["voice"].get("output_volume"))

    def test_get_default_post_save_and_get_again(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = self._agent()
            srv = self._build(root, user_agent=before)
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}

                r0 = requests.get(f"{base}/api/voice/volume", headers=hdr, timeout=5)
                self.assertEqual(r0.status_code, 200)
                j0 = r0.json()
                self.assertTrue(j0["ok"])
                self.assertEqual(j0["output_volume"], 1.0)
                self.assertEqual(j0["percent"], 100)
                self.assertEqual(j0["min"], 0.0)
                self.assertEqual(j0["max"], 1.5)
                self.assertEqual(j0["default"], 1.0)

                r1 = requests.post(f"{base}/api/voice/volume", headers=hdr, json={"output_volume": 1.3}, timeout=5)
                self.assertEqual(r1.status_code, 200)
                j1 = r1.json()
                self.assertTrue(j1["ok"])
                self.assertEqual(j1["output_volume"], 1.3)
                self.assertEqual(j1["percent"], 130)
                self.assertIn("130%", j1["message"])

                saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["voice"]["output_volume"], 1.3)
                self.assertEqual(saved["voice"]["provider"], "gpt_sovits")
                self.assertEqual(saved["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
                self.assertEqual(saved["remote_api"]["token"], TEST_TOKEN)

                r2 = requests.get(f"{base}/api/voice/volume", headers=hdr, timeout=5)
                self.assertEqual(r2.json()["output_volume"], 1.3)
                self.assertEqual(r2.json()["percent"], 130)

    def test_boundaries_and_out_of_range_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = self._build(root, user_agent=self._agent())
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                cases = [
                    (0, 0.0, 0),
                    (1.0, 1.0, 100),
                    (1.5, 1.5, 150),
                    (2.0, 1.5, 150),
                    (99, 1.5, 150),
                    (-0.5, 0.0, 0),
                    (1.25, 1.25, 125),
                ]
                for sent, expect_vol, expect_pct in cases:
                    with self.subTest(sent=sent):
                        r = requests.post(
                            f"{base}/api/voice/volume", headers=hdr, json={"output_volume": sent}, timeout=5
                        )
                        self.assertEqual(r.status_code, 200)
                        j = r.json()
                        self.assertEqual(j["output_volume"], expect_vol)
                        self.assertEqual(j["percent"], expect_pct)
                        saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
                        self.assertEqual(saved["voice"]["output_volume"], expect_vol)

    def test_invalid_payload_400_and_file_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = self._build(root, user_agent=self._agent(0.9))
            path = root / "config" / "agent.json"
            before_bytes = path.read_bytes()
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                for payload in (
                    {"output_volume": "loud"},
                    {"output_volume": None},
                    {"output_volume": True},
                    {"output_volume": [1.2]},
                    {"output_volume": {}},
                    {},
                    {"volume": 1.2},
                ):
                    with self.subTest(payload=payload):
                        r = requests.post(f"{base}/api/voice/volume", headers=hdr, json=payload, timeout=5)
                        self.assertEqual(r.status_code, 400)
                        self.assertEqual(r.json()["error_code"], "invalid_output_volume")
                r_nan = requests.post(
                    f"{base}/api/voice/volume",
                    headers=hdr,
                    data='{"output_volume": NaN}',
                    timeout=5,
                )
                self.assertEqual(r_nan.status_code, 400)
                self.assertEqual(r_nan.json()["error_code"], "invalid_output_volume")
                self.assertEqual(path.read_bytes(), before_bytes)
                r_get = requests.get(f"{base}/api/voice/volume", headers=hdr, timeout=5)
                self.assertEqual(r_get.json()["output_volume"], 0.9)

    def test_post_updates_running_voice_engine_immediately(self) -> None:
        samples = [1000, -1000, 20000, -20000]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            engine = VoiceEngine(
                voice_cfg={"auto_play": False, "output_volume": 1.0},
                output_dir=root / "outputs" / "audio",
                adapter=_WavAdapter("gpt_sovits", samples),
                fallback_adapter=_WavAdapter("edge_tts", samples),
            )
            first = engine.speak("처음", play=False)
            self.assertEqual(_read_wav_samples(first.output_path), samples)

            srv = self._build(root, engine=engine, user_agent=self._agent())
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                r = requests.post(f"{base}/api/voice/volume", headers=hdr, json={"output_volume": 0.5}, timeout=5)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["output_volume"], 0.5)
                # 실행 중 엔진에 즉시 반영 — 같은 인스턴스의 다음 발화가 절반 크기
                self.assertEqual(engine.output_volume(), 0.5)
                nxt = engine.speak("다음", play=False)
                self.assertEqual(_read_wav_samples(nxt.output_path), [500, -500, 10000, -10000])
                # GET도 실행 중 엔진 값을 돌려준다
                r_get = requests.get(f"{base}/api/voice/volume", headers=hdr, timeout=5)
                self.assertEqual(r_get.json()["output_volume"], 0.5)
                # 1.5 부스트도 즉시
                r2 = requests.post(f"{base}/api/voice/volume", headers=hdr, json={"output_volume": 1.5}, timeout=5)
                self.assertEqual(r2.status_code, 200)
                boosted = engine.speak("부스트", play=False)
                self.assertEqual(_read_wav_samples(boosted.output_path), [1500, -1500, 30000, -30000])
                saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["voice"]["output_volume"], 1.5)

    def test_setter_failure_returns_500(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = self._build(root, user_agent=self._agent(0.8))
            srv._voice_volume_provider = lambda: 0.8

            def _failing_setter(vol: float) -> dict:
                return {"ok": False, "message": "디스크 쓰기 실패"}

            srv._voice_volume_setter = _failing_setter
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}
                r = requests.post(f"{base}/api/voice/volume", headers=hdr, json={"output_volume": 1.2}, timeout=5)
                self.assertEqual(r.status_code, 500)
                self.assertEqual(r.json()["error_code"], "voice_volume_save_failed")
                r_get = requests.get(f"{base}/api/voice/volume", headers=hdr, timeout=5)
                self.assertEqual(r_get.json()["output_volume"], 0.8)

    def test_session_token_also_works(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = self._build(root, user_agent=self._agent())
            with srv:
                base = srv.base_url
                r_pair = requests.post(f"{base}/api/pair", json={"pin": TEST_PIN}, timeout=5)
                self.assertEqual(r_pair.status_code, 200)
                sess = r_pair.json()["token"]
                hdr = {"Authorization": f"Bearer {sess}", "Content-Type": "application/json"}
                r = requests.post(f"{base}/api/voice/volume", headers=hdr, json={"output_volume": 1.1}, timeout=5)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["percent"], 110)
                r_get = requests.get(f"{base}/api/voice/volume", headers=hdr, timeout=5)
                self.assertEqual(r_get.json()["output_volume"], 1.1)


# ---------------------------------------------------------------------------
# 6. TrayController — 저장 + 실행 중 엔진 + 스냅샷
# ---------------------------------------------------------------------------
class TestTrayControllerVoiceVolume(unittest.TestCase):
    def _copy_tree(self, root: Path, agent_json: dict) -> None:
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        shutil.copyfile(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
        (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_set_voice_output_volume_persists_updates_engine_and_snapshot(self) -> None:
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._copy_tree(
                root,
                {
                    "version": "1.19.1",
                    "brain": {"ollama_model": "qwen2.5:14b-instruct-q4_K_M"},
                    "remote_api": {"enabled": True, "token": TEST_TOKEN},
                    "voice": {"enabled": True, "provider": "gpt_sovits", "output_volume": 1.0},
                    "user_custom": "keep-me",
                },
            )
            cfg = load_config(base_dir=root)
            controller = TrayController(base_dir=root, cfg=cfg)
            try:
                # 실행 중 엔진(별도 dict를 가진 인스턴스) — set_output_volume으로 직접 반영되는지 확인
                engine = VoiceEngine(
                    voice_cfg={"auto_play": False, "output_volume": 1.0},
                    output_dir=root / "outputs" / "audio",
                    adapter=_WavAdapter("gpt_sovits", [1000, -1000]),
                    fallback_adapter=_WavAdapter("edge_tts", [1000, -1000]),
                )
                controller._last_voice_engine = engine

                res = controller.set_voice_output_volume(0.5)
                self.assertTrue(res["ok"])
                self.assertEqual(res["output_volume"], 0.5)
                self.assertEqual(res["percent"], 50)
                self.assertIn("50%", res["message"])
                self.assertEqual(engine.output_volume(), 0.5)
                self.assertEqual(controller.cfg.voice.get("output_volume"), 0.5)
                self.assertEqual(controller.voice_output_volume(), 0.5)

                saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["voice"]["output_volume"], 0.5)
                self.assertEqual(saved["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
                self.assertEqual(saved["remote_api"]["token"], TEST_TOKEN)
                self.assertEqual(saved["user_custom"], "keep-me")

                # 같은 엔진의 다음 발화에 바로 적용
                spoken = engine.speak("반영 확인", play=False)
                self.assertEqual(_read_wav_samples(spoken.output_path), [500, -500])

                # 범위 밖 클램프 + 잘못된 타입 안전 처리
                res2 = controller.set_voice_output_volume(9)
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["output_volume"], 1.5)
                self.assertEqual(res2["percent"], 150)
                self.assertEqual(engine.output_volume(), 1.5)
                res3 = controller.set_voice_output_volume("loud")
                self.assertFalse(res3["ok"])
                self.assertEqual(controller.voice_output_volume(), 1.5)

                snap = controller.hud_snapshot()
                self.assertAlmostEqual(float(snap["voice_output_volume"]), 1.5)
            finally:
                try:
                    controller.shutdown()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# 7. PC HUD 슬라이더 (PySide6 오프스크린)
# ---------------------------------------------------------------------------
def _qt_wait(pred, app, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(pred())


class TestHudVoiceSliderQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - Qt 없는 환경
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")

    def _make(self, *, actions: dict | None = None, vol: float = 1.0):
        from aki_agent.hud_window import create_hud_window

        data = {"version": "1.21.0", "voice_output_volume": vol}
        win = create_hud_window(lambda: data, refresh_ms=600000, base_dir=PKG_ROOT, actions=actions)
        win.apply_snapshot(data)
        win.show_tab("settings")
        return win, data

    def test_slider_widget_contract_and_pure_helper(self) -> None:
        from aki_agent import hud_window as hw

        # 순수 함수 — 잘못된 값 100%, 범위 밖 0/150, 5% 스냅
        self.assertEqual(hw.snap_voice_volume_pct(133), 135)
        self.assertEqual(hw.snap_voice_volume_pct(132), 130)
        self.assertEqual(hw.snap_voice_volume_pct(-5), 0)
        self.assertEqual(hw.snap_voice_volume_pct(999), 150)
        self.assertEqual(hw.snap_voice_volume_pct("loud"), 100)
        self.assertEqual(hw.snap_voice_volume_pct(None), 100)
        self.assertEqual(hw.snap_voice_volume_pct(True), 100)
        self.assertEqual(hw.snap_voice_volume_pct(float("nan")), 100)
        self.assertEqual(hw.VOICE_VOLUME_MIN_PCT, 0)
        self.assertEqual(hw.VOICE_VOLUME_MAX_PCT, 150)
        self.assertEqual(hw.VOICE_VOLUME_DEFAULT_PCT, 100)
        self.assertEqual(hw.VOICE_VOLUME_STEP_PCT, 5)

        win, _data = self._make()
        try:
            slider = win.voice_volume_slider
            self.assertEqual(slider.objectName(), "hudSlider")
            self.assertEqual(slider.minimum(), 0)
            self.assertEqual(slider.maximum(), 150)
            self.assertEqual(slider.singleStep(), 5)
            self.assertEqual(slider.value(), 100)
            self.assertEqual(win.voice_volume_label.text(), "100%")
            # 설정 탭 페이지 안에 있다
            self.assertTrue(win.tab_pages["settings"].isAncestorOf(slider))
            # 나전 QSS에 슬라이더 스타일이 있다
            qss = hw.build_hud_stylesheet()
            self.assertIn("QSlider#hudSlider", qss)
            # 기존 보이스 전용 규칙: 슬라이더는 텍스트 입력이 아니다
            from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

            for cls in (QLineEdit, QTextEdit, QPlainTextEdit):
                self.assertEqual(win.findChildren(cls), [], cls.__name__)
        finally:
            win.dispose()
            self.app.processEvents()

    def test_snapshot_syncs_slider_value_and_label(self) -> None:
        win, data = self._make(vol=1.0)
        try:
            data["voice_output_volume"] = 1.3
            win.apply_snapshot(data)
            self.app.processEvents()
            self.assertEqual(win.voice_volume_slider.value(), 130)
            self.assertEqual(win.voice_volume_label.text(), "130%")

            data["voice_output_volume"] = 0.0
            win.apply_snapshot(data)
            self.assertEqual(win.voice_volume_slider.value(), 0)
            self.assertEqual(win.voice_volume_label.text(), "0%")

            data["voice_output_volume"] = 1.5
            win.apply_snapshot(data)
            self.assertEqual(win.voice_volume_slider.value(), 150)
            self.assertEqual(win.voice_volume_label.text(), "150%")

            # 범위 밖·잘못된 스냅샷 값은 무시하거나 안전하게 클램프
            data["voice_output_volume"] = 99
            win.apply_snapshot(data)
            self.assertEqual(win.voice_volume_slider.value(), 150)
            before = win.voice_volume_slider.value()
            data["voice_output_volume"] = "loud"
            win.apply_snapshot(data)
            self.assertEqual(win.voice_volume_slider.value(), before)
        finally:
            win.dispose()
            self.app.processEvents()

    def test_change_debounces_then_saves_and_release_saves_immediately(self) -> None:
        calls: list[float] = []
        data_box: dict = {}

        def set_volume(vol: float) -> dict:
            calls.append(vol)
            # 실제 트레이처럼 스냅샷에도 반영(주기 스냅샷이 되돌리지 않게)
            if data_box:
                data_box["data"]["voice_output_volume"] = vol
            return {"ok": True, "output_volume": vol, "message": f"아키 목소리 크기를 {int(round(vol * 100))}%로 바꿨어요."}

        win, data = self._make(actions={"set_voice_output_volume": set_volume}, vol=1.0)
        data_box["data"] = data
        try:
            slider = win.voice_volume_slider

            # 값 변경 → 라벨 즉시, 저장은 디바운스(아직 호출 0)
            slider.setValue(120)
            self.assertEqual(win.voice_volume_label.text(), "120%")
            self.assertTrue(win._voice_volume_timer.isActive())
            self.assertEqual(calls, [])
            # 디바운스 시간(300ms) 뒤 한 번만 저장
            self.assertTrue(_qt_wait(lambda: len(calls) == 1, self.app, timeout=2.0), calls)
            self.assertEqual(calls, [1.2])
            self.assertEqual(win.last_action_result.get("ok"), True)
            self.assertIn("120%", win.status_line_label.text())

            # 빠르게 여러 번 바꾸면 디바운스로 한 번만 저장
            calls.clear()
            for pct in (125, 130, 135):
                slider.setValue(pct)
            self.assertEqual(calls, [])
            self.assertTrue(_qt_wait(lambda: len(calls) == 1, self.app, timeout=2.0), calls)
            self.assertEqual(calls, [1.35])

            # 릴리스(sliderReleased) → 대기 중 타이머를 멈추고 즉시 저장
            calls.clear()
            slider.setValue(90)
            self.assertEqual(calls, [])
            slider.sliderReleased.emit()
            self.assertEqual(calls, [0.9])
            self.assertFalse(win._voice_volume_timer.isActive())
            self.assertEqual(win.voice_volume_label.text(), "90%")

            # 5% 단위 스냅: 133 → 135
            slider.setValue(133)
            self.assertEqual(slider.value(), 135)
            self.assertEqual(win.voice_volume_label.text(), "135%")
            win._voice_volume_timer.stop()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_pending_drag_is_not_overwritten_by_snapshot(self) -> None:
        win, data = self._make(actions={"set_voice_output_volume": lambda v: {"ok": True, "output_volume": v}}, vol=1.0)
        try:
            win.voice_volume_slider.setValue(120)  # 디바운스 타이머 시작
            self.assertTrue(win._voice_volume_timer.isActive())
            # 아직 저장 전인데 예전 값 스냅샷이 도착해도 슬라이더를 되돌리지 않는다
            data["voice_output_volume"] = 1.0
            win.apply_snapshot(data)
            self.assertEqual(win.voice_volume_slider.value(), 120)
            self.assertEqual(win.voice_volume_label.text(), "120%")
            win._voice_volume_timer.stop()
            # 타이머가 없으면(사용자 조작 끝) 스냅샷으로 다시 동기화된다
            data["voice_output_volume"] = 0.95
            win.apply_snapshot(data)
            self.assertEqual(win.voice_volume_slider.value(), 95)
        finally:
            win.dispose()
            self.app.processEvents()

    def test_missing_action_shows_unavailable_message(self) -> None:
        win, _data = self._make(actions=None, vol=1.2)
        try:
            self.assertEqual(win.voice_volume_slider.value(), 120)
            win._flush_voice_volume()
            self.assertIn("트레이", win.status_line_label.text())
        finally:
            win.dispose()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
