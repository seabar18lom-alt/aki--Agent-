"""aki-agent v1.18.0 테스트 — 👁 화면 보기(비전) 도구 `screen.look` + Gemini 기본 모델 `gemini-3.5-flash-lite` 전환.

1. 버전/문서/예시 설정/README/PWA 계약(1.18.0) + `gemini-2.5-flash` → `gemini-3.5-flash-lite` 교체
2. `vision` 설정 검증(타입·범위)과 `AgentConfig.vision`
3. `gemini-2.5-flash` 자동 마이그레이션(로드·저장 — 직접 고른 다른 모델은 보존)
4. `screen.look` 도구 등록(읽기 전용·스키마·vision.enabled=false 시 미등록)·RiskPolicy 허용
5. 성공 응답 파싱(이미지 data URL·모델·질문·키/이미지 미노출)·디스크 미저장·로그에 base64/키 미기록
6. API 비활성/키 없음/비용 상한 폴백 — 캡처조차 하지 않고 한국어 안내
7. API 오류(404·연결 실패·빈 응답)·비한국어 응답 1회 재요청
8. 이미지 축소(Pillow/Qt/원본 폴백)·max_image_bytes 추가 축소
9. 캡처 폴백(Skydive 실패 → QScreen → ImageGrab)
10. 디코 대리 모드 샌드박스 하드 차단 · 시스템 프롬프트 규칙 · tool-loop 종단
"""

from __future__ import annotations

import base64
import json
import os
import random
import shutil
import struct
import tempfile
import unittest
import zlib
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

PKG_ROOT = Path(__file__).resolve().parent.parent
OLD_MODEL = "gemini-2.5-flash"
NEW_MODEL = "gemini-3.5-flash-lite"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _make_png(width: int, height: int, *, color: tuple[int, int, int] = (30, 80, 160), noise: bool = False, seed: int = 1) -> bytes:
    """Pillow 없이도 만드는 순수 stdlib PNG(8-bit RGB) — CI Windows에서도 동작."""
    if noise:
        rnd = random.Random(seed)
        rows = [b"\x00" + rnd.randbytes(width * 3) for _ in range(height)]
        raw = b"".join(rows)
    else:
        raw = (b"\x00" + bytes(color) * width) * height

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b"")


class _Resp:
    def __init__(self, status_code: int = 200, payload: dict | None = None, text: str = "") -> None:
        self.status_code = int(status_code)
        self._payload = payload if payload is not None else {}
        self.text = text

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self) -> dict:
        return self._payload


def _vision_reply(text: str) -> _Resp:
    return _Resp(200, {"choices": [{"message": {"role": "assistant", "content": text}}]})


class _FakeSkydive:
    """SkydiveClient 대역 — call_tool('screenshot', ...) 원본 base64 응답."""

    def __init__(self, png_bytes: bytes | None = None, *, error: Exception | None = None, images: list | None = None, is_error: bool = False, error_text: str = "") -> None:
        self.png_bytes = png_bytes
        self.error = error
        self.images = images
        self.is_error = is_error
        self.error_text = error_text
        self.calls: list[tuple] = []

    def call_tool(self, name, arguments=None, *, retry=True):
        self.calls.append((name, dict(arguments or {}), retry))
        if self.error is not None:
            raise self.error
        if self.is_error:
            return SimpleNamespace(is_error=True, images=[], texts=[self.error_text], structured=None, text=lambda: self.error_text)
        if self.images is not None:
            return SimpleNamespace(is_error=False, images=list(self.images), texts=["{}"], structured=None)
        b64 = base64.b64encode(self.png_bytes or b"").decode("ascii")
        return SimpleNamespace(
            is_error=False,
            images=[{"mime_type": "image/png", "data": b64}],
            texts=["{}"],
            structured=None,
        )


def _raw_config(**overrides) -> dict:
    ex = _example()
    ex["brain"]["fallback_api"]["enabled"] = True
    ex["brain"]["fallback_api"]["base_url"] = "https://api.example.test/v1beta/openai"
    ex["brain"]["fallback_api"]["api_key_env"] = "TEST_GEMINI_KEY"
    ex["skydive"] = {"enabled": False}
    for key, val in overrides.items():
        if isinstance(val, dict) and isinstance(ex.get(key), dict):
            ex[key] = {**ex[key], **val}
        else:
            ex[key] = val
    return ex


def _post_with(text: str):
    calls: list[tuple] = []

    def _post(url, **kwargs):
        calls.append((url, kwargs))
        return _vision_reply(text)

    _post.calls = calls  # type: ignore[attr-defined]
    return _post


def _controller(raw: dict | None = None, *, skydive=None, post=None, **kwargs):
    from aki_agent.vision_tools import VisionLookController

    return VisionLookController(
        raw if raw is not None else _raw_config(),
        skydive_client=skydive,
        http_post=post,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 1. 계약
# ---------------------------------------------------------------------------


class TestV1180Contract(unittest.TestCase):
    def test_version_changelog_readme_web_and_example_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.0")
        example = _example()
        self.assertEqual(example["version"], "1.18.0")
        self.assertEqual(example["brain"]["fallback_api"]["model"], NEW_MODEL)
        v = example["vision"]
        self.assertIs(v["enabled"], True)
        self.assertEqual(v["model"], NEW_MODEL)
        self.assertEqual(v["max_image_bytes"], 2_000_000)
        self.assertEqual(v["max_width"], 1600)
        self.assertEqual(v["max_height"], 1200)
        self.assertEqual(v["timeout_sec"], 45)
        self.assertEqual(v["max_output_tokens"], 600)
        self.assertEqual(v["monitor"], 1)

        changelog = PKG_ROOT / "CHANGELOG_v1.18.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in ("screen.look", "vision_tools.py", NEW_MODEL, OLD_MODEL, "404", "CHANGELOG_v1.18.0.md", "screen."):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.0", readme)
        self.assertIn("v1.18.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.18.0.md", readme)
        self.assertIn("screen.look", readme)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.18.0", index)
        self.assertIn(">v1.18.0<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.18.0", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1180", sw)

    def test_gemini_default_model_replaced_everywhere(self) -> None:
        for rel in ("aki_agent/tray_app.py", "aki_agent/env_check.py"):
            src = (PKG_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn(OLD_MODEL, src, rel)
            self.assertIn(NEW_MODEL, src, rel)

    def test_discord_sandbox_blocks_screen_namespace(self) -> None:
        from aki_agent import discord_proxy as dp

        self.assertIn("screen.", dp.HARD_BLOCKED_TOOL_PREFIXES)
        self.assertIn("screen.look", dp.HARD_BLOCKED_TOOL_NAMES)
        self.assertNotIn("screen.look", dp.SANDBOX_SAFE_TOOLS)
        self.assertTrue(dp.is_tool_blocked_in_discord_proxy("screen.look"))
        self.assertTrue(dp.is_tool_blocked_in_discord_proxy(" Screen.Look "))
        self.assertFalse(dp.is_tool_allowed_in_discord_proxy("screen.look"))
        reason = dp.discord_proxy_block_reason("screen.look")
        self.assertIn("하드 차단", reason)


# ---------------------------------------------------------------------------
# 2. 설정 검증
# ---------------------------------------------------------------------------


def _write_config(root: Path, agent_json: dict | None) -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agent.example.json").write_text(json.dumps(_example(), ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
    if agent_json is not None:
        (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")


class TestVisionConfig(unittest.TestCase):
    def test_example_vision_section_loads_and_property_exposes_it(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_config(root, None)
            cfg = load_config(base_dir=root)
            self.assertIs(cfg.vision["enabled"], True)
            self.assertEqual(cfg.vision["model"], NEW_MODEL)
            self.assertEqual(cfg.brain["fallback_api"]["model"], NEW_MODEL)

    def test_missing_vision_section_uses_example_defaults(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            user = _example()
            user.pop("vision", None)
            user["version"] = "1.17.0"
            _write_config(root, user)
            cfg = load_config(base_dir=root)
            self.assertIs(cfg.vision["enabled"], True)
            self.assertEqual(cfg.vision["model"], NEW_MODEL)

    def test_invalid_vision_values_raise_config_error(self) -> None:
        from aki_agent.config import ConfigError, load_config

        bad_cases = [
            {"vision": "bad"},
            {"vision": {"enabled": "yes"}},
            {"vision": {"model": ""}},
            {"vision": {"model": "x" * 121}},
            {"vision": {"model": 123}},
            {"vision": {"max_image_bytes": 0}},
            {"vision": {"max_image_bytes": True}},
            {"vision": {"max_image_bytes": "lots"}},
            {"vision": {"max_image_bytes": 9_000_000}},
            {"vision": {"max_width": 100}},
            {"vision": {"max_height": 100}},
            {"vision": {"timeout_sec": 1}},
            {"vision": {"timeout_sec": 181}},
            {"vision": {"max_output_tokens": 10}},
            {"vision": {"monitor": 0}},
            {"vision": {"monitor": 17}},
            {"vision": {"monitor": True}},
            {"vision": {"temperature": 1.5}},
            {"vision": {"temperature": "hot"}},
            {"vision": {"temperature": True}},
        ]
        for overrides in bad_cases:
            with self.subTest(overrides=overrides):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    user = _example()
                    user.update(overrides)
                    _write_config(root, user)
                    with self.assertRaises(ConfigError) as ctx:
                        load_config(base_dir=root)
                    self.assertIn("vision", str(ctx.exception))

    def test_vision_config_clamps_runtime_values(self) -> None:
        from aki_agent.vision_tools import VisionConfig

        cfg = VisionConfig.from_agent({"vision": {"enabled": False, "model": "  ", "max_width": 99999, "temperature": 5}})
        self.assertIs(cfg.enabled, False)
        self.assertEqual(cfg.model, NEW_MODEL)
        self.assertEqual(cfg.max_width, 4096)
        self.assertEqual(cfg.temperature, 1.0)


# ---------------------------------------------------------------------------
# 3. gemini-2.5-flash → gemini-3.5-flash-lite 마이그레이션
# ---------------------------------------------------------------------------


class TestVisionModelMigration(unittest.TestCase):
    def test_old_default_model_migrates_on_load(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            user = _example()
            user["version"] = "1.17.0"
            user["brain"]["fallback_api"]["model"] = OLD_MODEL
            user["vision"] = {**user["vision"], "model": OLD_MODEL}
            _write_config(root, user)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["fallback_api"]["model"], NEW_MODEL)
            self.assertEqual(cfg.vision["model"], NEW_MODEL)
            self.assertIn("brain.fallback_api.model", cfg.migrations)
            self.assertIn("vision.model", cfg.migrations)

    def test_custom_model_is_preserved(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            user = _example()
            user["version"] = "1.17.0"
            user["brain"]["fallback_api"]["model"] = "gemini-3.5-flash"
            user["vision"] = {**user["vision"], "model": "gemini-3.5-pro"}
            _write_config(root, user)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["fallback_api"]["model"], "gemini-3.5-flash")
            self.assertEqual(cfg.vision["model"], "gemini-3.5-pro")
            self.assertNotIn("brain.fallback_api.model", cfg.migrations)
            self.assertNotIn("vision.model", cfg.migrations)

    def test_current_version_explicit_old_model_is_not_rewritten(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            user = _example()
            user["version"] = "1.18.0"
            user["brain"]["fallback_api"]["model"] = OLD_MODEL
            _write_config(root, user)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["fallback_api"]["model"], OLD_MODEL)

    def test_save_time_migration_updates_old_model_and_version(self) -> None:
        from aki_agent.config import update_remote_jobs_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            user = _example()
            user["version"] = "1.17.0"
            user["brain"]["fallback_api"]["model"] = OLD_MODEL
            _write_config(root, user)
            update_remote_jobs_config(base_dir=root, enabled=False)
            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], "1.18.0")
            self.assertEqual(saved["brain"]["fallback_api"]["model"], NEW_MODEL)


# ---------------------------------------------------------------------------
# 4. 도구 등록 · 샌드박스
# ---------------------------------------------------------------------------


class _FakeVisionController:
    timeout_s = 30.0

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def look(self, question="", monitor=None):
        self.calls.append({"question": question, "monitor": monitor})
        return {"ok": True, "status": "ok", "description": "메모장 창이 보여요."}


class TestVisionToolRegistration(unittest.TestCase):
    def test_screen_look_registered_read_only_with_schema(self) -> None:
        from aki_agent.tool_loop import build_assistant_tool_registry

        with tempfile.TemporaryDirectory() as td:
            raw = _raw_config(vision={"enabled": True})
            reg = build_assistant_tool_registry(raw, base_dir=td)
        self.assertIn("screen.look", reg.names())
        spec = reg.get("screen.look")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.risk_level, "read_only")
        self.assertFalse(spec.requires_approval)
        decision = reg.policy.evaluate(spec)
        self.assertTrue(decision.allowed, decision.reason)
        self.assertIn("question", spec.parameters["properties"])
        self.assertIn("monitor", spec.parameters["properties"])
        self.assertIn("screen.look", spec.description)
        self.assertIn("물을 때만 호출", spec.description)
        self.assertGreaterEqual(spec.timeout_s, 30.0)

    def test_vision_disabled_does_not_register_tool(self) -> None:
        from aki_agent.tool_loop import build_assistant_tool_registry

        with tempfile.TemporaryDirectory() as td:
            raw = _raw_config(vision={"enabled": False})
            reg = build_assistant_tool_registry(raw, base_dir=td)
        self.assertNotIn("screen.look", reg.names())
        self.assertIn("time.now", reg.names())

    def test_injected_controller_receives_question_and_monitor(self) -> None:
        from aki_agent.tool_loop import build_assistant_tool_registry

        fake = _FakeVisionController()
        with tempfile.TemporaryDirectory() as td:
            raw = _raw_config(vision={"enabled": True})
            reg = build_assistant_tool_registry(raw, base_dir=td, vision_controller=fake)
            res = reg.invoke("screen.look", {"question": "뭐가 보여?", "monitor": 2})
        self.assertTrue(res.ok)
        self.assertEqual(res.output["description"], "메모장 창이 보여요.")
        self.assertEqual(fake.calls, [{"question": "뭐가 보여?", "monitor": 2}])

    def test_sandboxed_registry_hides_and_blocks_screen_look(self) -> None:
        from aki_agent.discord_proxy import SandboxedToolRegistry
        from aki_agent.tool_registry import ToolRegistry

        called: list[str] = []
        reg = ToolRegistry()
        reg.register(name="time.now", handler=lambda: {"now": "12:00"}, description="현재 시각")
        reg.register(name="screen.look", handler=lambda **_: called.append("screen.look") or {"ok": True}, description="화면 보기")
        blocked: list[str] = []
        sandbox = SandboxedToolRegistry(reg, on_block=lambda name, _reason: blocked.append(name))
        self.assertEqual(sandbox.names(include_disabled=False), ["time.now"])
        self.assertEqual([s["function"]["name"] for s in sandbox.tool_schemas()], ["time.now"])
        res = sandbox.invoke("screen.look", {"question": "뭐 보여?"})
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "blocked")
        self.assertEqual(called, [])
        self.assertEqual(blocked, ["screen.look"])

    def test_guidance_contains_screen_rule(self) -> None:
        from aki_agent.tool_loop import build_tool_loop_guidance_ko

        guidance = build_tool_loop_guidance_ko()
        self.assertIn("screen.look", guidance)
        self.assertIn("화면 보기 규칙", guidance)
        self.assertIn("상시 캡처", guidance)


# ---------------------------------------------------------------------------
# 5~9. 컨트롤러: 성공 · 폴백 · 이미지 · 캡처 체인 · 프라이버시
# ---------------------------------------------------------------------------


class TestVisionLookController(unittest.TestCase):
    def setUp(self) -> None:
        self.png = _make_png(400, 300)

    def test_success_sends_data_url_and_parses_korean_reply(self) -> None:
        from aki_agent.vision_tools import VISION_DEFAULT_QUESTION_KO

        sk = _FakeSkydive(self.png)
        post = _post_with("화면에는 메모장 창과 '안녕'이라는 글자가 보여요.")
        with tempfile.TemporaryDirectory() as td:
            ctl = _controller(skydive=sk, post=post)
            with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "test-key-123"}):
                with self.assertLogs("aki_agent.vision_tools", level="DEBUG") as logs:
                    out = ctl.look(question="뭐가 보여?")
            # 디스크에 아무 파일도 만들지 않는다
            self.assertEqual(list(Path(td).rglob("*")), [])
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["description"], "화면에는 메모장 창과 '안녕'이라는 글자가 보여요.")
        self.assertEqual(out["model"], NEW_MODEL)
        self.assertEqual(out["monitor"], 1)
        self.assertEqual(out["capture_source"], "skydive")
        self.assertEqual(out["image"]["width"], 400)
        self.assertEqual(out["image"]["height"], 300)
        self.assertEqual(out["image"]["original_width"], 400)
        self.assertEqual(out["question"], "뭐가 보여?")

        # Skydive 호출: monitor=1 + max_width/max_height
        self.assertEqual(len(sk.calls), 1)
        name, args, retry = sk.calls[0]
        self.assertEqual(name, "screenshot")
        self.assertTrue(retry)
        self.assertEqual(args["monitor"], 1)
        self.assertEqual(args["max_width"], 1600)
        self.assertEqual(args["max_height"], 1200)

        # 비전 API 요청 검증
        self.assertEqual(len(post.calls), 1)
        url, kwargs = post.calls[0]
        self.assertEqual(url, "https://api.example.test/v1beta/openai/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key-123")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], NEW_MODEL)
        user_content = payload["messages"][1]["content"]
        self.assertEqual(user_content[0]["type"], "text")
        self.assertEqual(user_content[0]["text"], "뭐가 보여?")
        self.assertEqual(user_content[1]["type"], "image_url")
        data_url = user_content[1]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/png;base64,"))
        decoded = base64.b64decode(data_url.split(",", 1)[1])
        self.assertEqual(decoded[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", decoded[16:24]), (400, 300))
        self.assertIn("한국어", payload["messages"][0]["content"])

        # 응답 dict·로그에 이미지 base64/API 키가 남지 않는다
        serialized = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("data:image", serialized)
        self.assertNotIn(data_url.split(",", 1)[1][:32], serialized)
        self.assertNotIn("test-key-123", serialized)
        log_text = "\n".join(logs.output)
        self.assertIn("화면 보기 요청", log_text)
        self.assertNotIn(data_url.split(",", 1)[1][:32], log_text)
        self.assertNotIn("test-key-123", log_text)
        self.assertEqual(VISION_DEFAULT_QUESTION_KO.strip() != "", True)

    def test_default_question_used_when_blank(self) -> None:
        from aki_agent.vision_tools import VISION_DEFAULT_QUESTION_KO

        post = _post_with("설명")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(skydive=_FakeSkydive(self.png), post=post).look()
        self.assertTrue(out["ok"])
        self.assertEqual(out["question"], VISION_DEFAULT_QUESTION_KO)
        self.assertEqual(post.calls[0][1]["json"]["messages"][1]["content"][0]["text"], VISION_DEFAULT_QUESTION_KO)

    def test_custom_vision_model_is_used(self) -> None:
        post = _post_with("설명")
        raw = _raw_config(vision={"enabled": True, "model": "gemini-3.5-flash"})
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(raw, skydive=_FakeSkydive(self.png), post=post).look("뭐 보여?")
        self.assertTrue(out["ok"])
        self.assertEqual(out["model"], "gemini-3.5-flash")
        self.assertEqual(post.calls[0][1]["json"]["model"], "gemini-3.5-flash")

    def test_fallback_api_disabled_returns_korean_notice_without_capture(self) -> None:
        raw = _raw_config(brain={**_example()["brain"], "fallback_api": {"enabled": False}})
        sk = _FakeSkydive(self.png)
        post = _post_with("설명")
        ctl = _controller(raw, skydive=sk, post=post)
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = ctl.look("뭐 보여?")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "vision_unavailable")
        self.assertEqual(out["reason"], "fallback_api_disabled")
        self.assertIn("비전 모델을 쓸 수 없", out["message"])
        self.assertEqual(sk.calls, [])
        self.assertEqual(post.calls, [])

    def test_missing_api_key_returns_korean_notice_without_capture(self) -> None:
        sk = _FakeSkydive(self.png)
        post = _post_with("설명")
        ctl = _controller(skydive=sk, post=post)
        env = dict(os.environ)
        env.pop("TEST_GEMINI_KEY", None)
        with mock.patch.dict(os.environ, env, clear=True):
            out = ctl.look("뭐 보여?")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "vision_unavailable")
        self.assertIn("비전 모델을 쓸 수 없", out["message"])
        self.assertIn("TEST_GEMINI_KEY", out["message"])
        self.assertEqual(sk.calls, [])
        self.assertEqual(post.calls, [])

    def test_vision_disabled_returns_notice_without_capture(self) -> None:
        raw = _raw_config(vision={"enabled": False})
        sk = _FakeSkydive(self.png)
        ctl = _controller(raw, skydive=sk)
        out = ctl.look("뭐 보여?")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "vision_disabled")
        self.assertIn("vision.enabled", out["message"])
        self.assertEqual(sk.calls, [])

    def test_cost_limit_blocks_before_capture_and_api(self) -> None:
        sk = _FakeSkydive(self.png)
        post = _post_with("설명")
        ctl = _controller(skydive=sk, post=post, cost_check=lambda _c: False, cost_record=lambda _c: None)
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = ctl.look("뭐 보여?")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "cost_limit")
        self.assertIn("비용 상한", out["message"])
        self.assertEqual(sk.calls, [])
        self.assertEqual(post.calls, [])

    def test_cost_recorded_on_success(self) -> None:
        recorded: list[float] = []
        post = _post_with("설명입니다.")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(
                skydive=_FakeSkydive(self.png), post=post, cost_check=lambda c: c < 1, cost_record=recorded.append
            ).look("뭐 보여?")
        self.assertTrue(out["ok"])
        self.assertEqual(len(recorded), 1)
        self.assertGreater(out["estimated_cost_usd"], 0.0)

    def test_api_404_and_connection_errors_return_korean_messages(self) -> None:
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "secret-key-xyz"}):
            out404 = _controller(
                skydive=_FakeSkydive(self.png),
                post=lambda *a, **k: _Resp(404, {}, text="model not found"),
            ).look("뭐 보여?")
            def _boom(*a, **k):
                raise requests.exceptions.ConnectionError("refused")
            out_conn = _controller(skydive=_FakeSkydive(self.png), post=_boom).look("뭐 보여?")
        self.assertFalse(out404["ok"])
        self.assertEqual(out404["status"], "api_error")
        self.assertIn("HTTP 404", out404["message"])
        self.assertIn("vision.model", out404["message"])
        self.assertNotIn("secret-key-xyz", out404["message"])
        self.assertFalse(out_conn["ok"])
        self.assertEqual(out_conn["status"], "api_error")
        self.assertIn("연결할 수 없어요", out_conn["message"])

    def test_empty_vision_response(self) -> None:
        post = _post_with("   ")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(skydive=_FakeSkydive(self.png), post=post).look("뭐 보여?")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "empty_response")
        self.assertIn("돌려주지 못했어요", out["message"])

    def test_non_korean_reply_retried_once_in_korean(self) -> None:
        calls: list[dict] = []
        replies = iter(["The screen shows Notepad.", "화면에는 메모장이 보여요."])

        def _post(url, **kwargs):
            calls.append(kwargs)
            return _vision_reply(next(replies))

        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(skydive=_FakeSkydive(self.png), post=_post).look("뭐 보여?")
        self.assertTrue(out["ok"])
        self.assertEqual(out["description"], "화면에는 메모장이 보여요.")
        self.assertEqual(len(calls), 2)
        self.assertIn("한국어", calls[1]["json"]["messages"][-1]["content"])

    # -- 캡처 폴백 ---------------------------------------------------------
    def test_skydive_failure_falls_back_to_qt_qscreen(self) -> None:
        from aki_agent import vision_tools as vt

        sk = _FakeSkydive(error=RuntimeError("skydive down"))
        post = _post_with("설명")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}), mock.patch.object(
            vt, "_capture_with_qt_grab", return_value=(self.png, "image/png", "qt_qscreen")
        ) as qt_grab, mock.patch.object(vt, "_capture_with_pil_grab") as pil_grab:
            out = _controller(skydive=sk, post=post).look("뭐 보여?")
        self.assertTrue(out["ok"])
        self.assertEqual(out["capture_source"], "qt_qscreen")
        self.assertEqual(len(sk.calls), 1)
        qt_grab.assert_called_once_with()
        pil_grab.assert_not_called()

    def test_skydive_empty_images_falls_back_to_pil_grab(self) -> None:
        from aki_agent import vision_tools as vt

        sk = _FakeSkydive(images=[])
        post = _post_with("설명")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}), mock.patch.object(
            vt, "_capture_with_qt_grab", side_effect=RuntimeError("no qt")
        ), mock.patch.object(vt, "_capture_with_pil_grab", return_value=(self.png, "image/png", "pillow_imagegrab")):
            out = _controller(skydive=sk, post=post).look("뭐 보여?")
        self.assertTrue(out["ok"])
        self.assertEqual(out["capture_source"], "pillow_imagegrab")

    def test_all_capture_paths_failing_returns_capture_failed(self) -> None:
        from aki_agent import vision_tools as vt

        sk = _FakeSkydive(is_error=True, error_text="No permission")
        post = _post_with("설명")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}), mock.patch.object(
            vt, "_capture_with_qt_grab", side_effect=RuntimeError("no qt")
        ), mock.patch.object(vt, "_capture_with_pil_grab", side_effect=RuntimeError("no grab")):
            out = _controller(skydive=sk, post=post).look("뭐 보여?")
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "capture_failed")
        self.assertIn("화면을 캡처하지 못했어요", out["message"])
        self.assertIn("No permission", out["message"])
        self.assertEqual(post.calls, [])

    # -- 이미지 축소 -------------------------------------------------------
    def test_large_screen_is_downscaled_to_max_dimensions(self) -> None:
        big = _make_png(2000, 1500)
        raw = _raw_config(vision={"enabled": True, "max_width": 800, "max_height": 600, "max_image_bytes": 2_000_000})
        post = _post_with("설명")
        sk = _FakeSkydive(big)
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(raw, skydive=sk, post=post).look("뭐 보여?")
        self.assertTrue(out["ok"])
        img = out["image"]
        self.assertTrue(img["resized"])
        self.assertLessEqual(img["width"], 800)
        self.assertLessEqual(img["height"], 600)
        self.assertEqual((img["width"], img["height"]), (800, 600))
        self.assertEqual((img["original_width"], img["original_height"]), (2000, 1500))
        self.assertIn(img["resampler"], ("pillow", "qt"))
        data_url = post.calls[0][1]["json"]["messages"][1]["content"][1]["image_url"]["url"]
        decoded = base64.b64decode(data_url.split(",", 1)[1])
        self.assertEqual(decoded[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", decoded[16:24]), (800, 600))

    def test_max_image_bytes_triggers_further_shrinking(self) -> None:
        noisy = _make_png(500, 400, noise=True, seed=7)
        self.assertGreater(len(noisy), 60_000)
        raw = _raw_config(
            vision={"enabled": True, "max_width": 500, "max_height": 400, "max_image_bytes": 50_000}
        )
        post = _post_with("설명")
        with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
            out = _controller(raw, skydive=_FakeSkydive(noisy), post=post).look("뭐 보여?")
        self.assertTrue(out["ok"])
        img = out["image"]
        self.assertTrue(img["resized"])
        self.assertTrue(img["bytes"] <= 50_000 or min(img["width"], img["height"]) <= 64, img)
        data_url = post.calls[0][1]["json"]["messages"][1]["content"][1]["image_url"]["url"]
        decoded = base64.b64decode(data_url.split(",", 1)[1])
        self.assertEqual(len(decoded), img["bytes"])

    def test_prepare_falls_back_to_raw_bytes_when_no_resize_library(self) -> None:
        from aki_agent import vision_tools as vt

        jpeg_like = b"\xff\xd8\xff\xe0" + b"\x00" * 32
        with mock.patch.object(vt, "_prepare_with_pillow", side_effect=ImportError("no pillow")), mock.patch.object(
            vt, "_prepare_with_qt", return_value=None
        ):
            data, mime, meta = vt.prepare_image_for_vision(jpeg_like, "image/jpeg", max_width=100, max_height=100, max_image_bytes=50_000)
        self.assertEqual(data, jpeg_like)
        self.assertEqual(mime, "image/jpeg")
        self.assertFalse(meta["resized"])
        self.assertEqual(meta["resampler"], "none")

    def test_prepare_uses_qt_when_pillow_unavailable(self) -> None:
        try:
            import PySide6  # noqa: F401
            from PySide6.QtGui import QImage  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"PySide6 unavailable: {exc}")
        from aki_agent import vision_tools as vt

        big = _make_png(1200, 900)
        with mock.patch.object(vt, "_prepare_with_pillow", side_effect=ImportError("no pillow")):
            data, mime, meta = vt.prepare_image_for_vision(big, "image/png", max_width=600, max_height=400, max_image_bytes=2_000_000)
        self.assertEqual(mime, "image/png")
        self.assertEqual(meta["resampler"], "qt")
        self.assertTrue(meta["resized"])
        self.assertLessEqual(meta["width"], 600)
        self.assertLessEqual(meta["height"], 400)
        self.assertEqual(meta["height"], 400)
        self.assertEqual(struct.unpack(">II", data[16:24]), (meta["width"], meta["height"]))

    def test_sniff_helpers(self) -> None:
        from aki_agent.vision_tools import sniff_image_dims, sniff_image_mime

        png = _make_png(321, 123)
        self.assertEqual(sniff_image_mime(png), "image/png")
        self.assertEqual(sniff_image_dims(png), (321, 123))
        self.assertEqual(sniff_image_mime(b"not an image"), "")
        self.assertEqual(sniff_image_dims(b"not an image"), (0, 0))

    def test_resolve_vision_controller_respects_enabled_and_writes_nothing(self) -> None:
        from aki_agent.vision_tools import resolve_vision_controller

        with tempfile.TemporaryDirectory() as td:
            raw = _raw_config(vision={"enabled": True})
            ctl = resolve_vision_controller(raw, base_dir=td, skydive_client=_FakeSkydive(self.png))
            self.assertIsNotNone(ctl)
            self.assertEqual(list(Path(td).rglob("*")), [])
            off = resolve_vision_controller(_raw_config(vision={"enabled": False}), base_dir=td)
            self.assertIsNone(off)


# ---------------------------------------------------------------------------
# 10. tool-loop 종단
# ---------------------------------------------------------------------------


class _ScriptedClient:
    provider = "scripted"
    estimated_cost_usd = 0.0
    model_name = "mock-tool-model"

    def __init__(self, turns: list) -> None:
        self.turns = deque(turns)
        self.calls: list[tuple] = []

    def complete(self, messages, tools):
        self.calls.append(([dict(m) for m in messages], list(tools)))
        if not self.turns:
            raise AssertionError("예상보다 많은 LLM 호출이 일어났습니다")
        item = self.turns.popleft()
        if isinstance(item, BaseException):
            raise item
        return item

    def assistant_message(self, turn):
        if turn.tool_calls:
            return {
                "role": "assistant",
                "content": turn.text,
                "tool_calls": [
                    {"id": c.call_id or c.name, "function": {"name": c.name, "arguments": c.arguments}}
                    for c in turn.tool_calls
                ],
            }
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {"role": "tool", "tool_call_id": call.call_id or call.name, "name": call.name, "content": content}


class TestVisionToolLoop(unittest.TestCase):
    def test_tool_loop_calls_screen_look_and_uses_description(self) -> None:
        from aki_agent.tool_loop import (
            ToolCallRequest,
            ToolTurn,
            build_assistant_tool_registry,
            run_tool_loop,
        )

        fake = _FakeVisionController()
        with tempfile.TemporaryDirectory() as td:
            reg = build_assistant_tool_registry(_raw_config(vision={"enabled": True}), base_dir=td, vision_controller=fake)
            client = _ScriptedClient(
                [
                    ToolTurn(
                        text="",
                        tool_calls=[ToolCallRequest(name="screen.look", arguments={"question": "뭐가 보여?"}, call_id="c1")],
                    ),
                    ToolTurn(text="화면에 메모장 창이 보여요."),
                ]
            )
            outcome = run_tool_loop(
                [{"role": "system", "content": "너는 아키야."}, {"role": "user", "content": "화면에 뭐가 보여?"}],
                reg,
                client,
            )
        self.assertEqual(outcome.status, "final")
        self.assertEqual(outcome.text, "화면에 메모장 창이 보여요.")
        self.assertEqual(outcome.tool_calls[0]["tool"], "screen.look")
        self.assertTrue(outcome.tool_calls[0]["ok"])
        self.assertEqual(fake.calls, [{"question": "뭐가 보여?", "monitor": None}])
        # 시스템 안내에 화면 보기 규칙이 자동 주입
        first_messages = client.calls[0][0]
        system_text = "\n".join(str(m.get("content") or "") for m in first_messages if m.get("role") == "system")
        self.assertIn("screen.look", system_text)
        self.assertIn("화면 보기 규칙", system_text)
        # 도구 메시지에는 설명만 들어가고 이미지 데이터는 없다
        tool_msg = [m for m in client.calls[1][0] if m.get("role") == "tool"][0]
        self.assertIn("메모장 창이 보여요.", tool_msg["content"])
        self.assertNotIn("data:image", tool_msg["content"])


if __name__ == "__main__":
    unittest.main()
