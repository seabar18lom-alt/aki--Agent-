"""aki-agent v1.6.0 테스트 — LLM tool-call 루프 · Pilot 자연어 연결 · 간결 답변 모드.

1. 버전/문서/예시 설정/스펙 계약(1.6.0) + v1.2.0 보이스 전용 회귀 없음
2. LLM tool-call 루프 정상 동작(time.now·system.stats·list_directory → 최종 답변, Ollama tools/ tool_calls 파싱)
3. list_directory 안전성(경로 탈출·심볼릭 링크·민감 경로 차단/숨김)
4. 고위험·제한 패턴 도구 approval_required 즉시 중단 + ApprovalQueue 등록(자동 실행 0건)
5. max_tool_rounds 상한 안전 종료·클램프·설정 반영
6. tool-call 미지원·오류·타임아웃 시 일반 LLM 폴백
7. PilotEngine 연결(pilot.execute): 정상 완료·working→idle·위험 동작 승인 대기 0건·민감 필드 차단·긴급 정지·
   max_steps 상향 차단·TrayController 배선
8. concise_mode ON/OFF 시스템 프롬프트와 설정 저장
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path

import requests

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _copy_config_tree(root: Path, *, agent_json: dict | None = None) -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agent.example.json").write_text(
        json.dumps(_example(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (cfg_dir / "persona.aki.example.json").write_text(
        (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    if agent_json is not None:
        (cfg_dir / "agent.json").write_text(
            json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 공용 모의 객체
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, sec: float) -> None:
        self.now += float(sec)


class ScriptedClient:
    """미리 정해진 ToolTurn 순서를 돌려주는 모의 tool-call 클라이언트."""

    provider = "scripted"
    estimated_cost_usd = 0.0

    def __init__(self, turns: list, model_name: str = "mock-tool-model") -> None:
        self.turns = deque(turns)
        self.model_name = model_name
        self.calls: list[tuple[list[dict], list[dict]]] = []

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
                    {
                        "id": c.call_id or c.name,
                        "function": {"name": c.name, "arguments": c.arguments},
                    }
                    for c in turn.tool_calls
                ],
            }
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {
            "role": "tool",
            "tool_call_id": call.call_id or call.name,
            "name": call.name,
            "content": content,
        }


def _call_request(name: str, args: dict | None = None, call_id: str = ""):
    from aki_agent.tool_loop import ToolCallRequest

    return ToolCallRequest(name=name, arguments=dict(args or {}), call_id=call_id or name)


def _tool_turn(*calls, text: str = ""):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text, tool_calls=list(calls))


def _final_turn(text: str):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text)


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


class _Stats:
    def get(self, **kwargs):
        return {"cpu_percent": 12.5, "ram_percent": 41.0, "ram_text": "RAM 41%"}


def _raw_cfg(**overrides) -> dict:
    raw = {
        "brain": {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
        "file_access": {"enabled": True, "allowed_roots": ["workspace"], "max_list_entries": 50},
        "tools": {"disabled": []},
    }
    raw.update(overrides)
    return raw


def _assistant_registry(tmp: Path, *, pilot_engine=None, **kwargs):
    from aki_agent.tool_loop import build_assistant_tool_registry

    (tmp / "workspace").mkdir(parents=True, exist_ok=True)
    return build_assistant_tool_registry(
        _raw_cfg(),
        base_dir=tmp,
        stats_provider=_Stats(),
        ollama_lister=lambda: {"models": [{"name": "qwen2.5:7b"}]},
        switch_model=lambda model: {"ok": True, "model": model},
        pilot_engine=pilot_engine,
        **kwargs,
    )


def _brain(tmp: Path, registry, client=None, *, brain_cfg: dict | None = None, http_post=None, approval_queue=None):
    from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

    cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "tool_loop": {"enabled": True, "max_tool_rounds": 4, "provider": "ollama"},
    }
    if brain_cfg:
        cfg.update(brain_cfg)
    mem = LocalMemory(tmp / "memory")
    tracker = DailyCostTracker(tmp / "api_usage.json", 0.5)
    return Brain(
        cfg,
        {"identity": {"name_ko": "아키"}},
        mem,
        tracker,
        http_post=http_post,
        tool_registry=registry,
        approval_queue=approval_queue,
        tool_loop_client=client,
    )


# ---------------------------------------------------------------------------
# Pilot 모의 드라이버·요소
# ---------------------------------------------------------------------------


class FakePilotDriver:
    def __init__(self, elements: list | None = None, *, title: str = "테스트 창", on_action=None) -> None:
        from aki_agent.pilot_loop import PilotScreen

        self.screen = PilotScreen(
            monitor=1,
            title=title,
            process="test.exe",
            elements=list(elements or []),
            verified=True,
        )
        self.calls: list[tuple] = []
        self.observe_calls = 0
        self._on_action = on_action
        self.name = "fake"

    def observe(self):
        self.observe_calls += 1
        return self.screen

    def _log(self, *item) -> None:
        self.calls.append(item)
        if self._on_action is not None:
            self._on_action(item, self)

    def click_element(self, element, *, button: str = "left", double: bool = False):
        self._log("click_element", element.ref, element.name, button, double)
        return "ok"

    def click_point(self, x: float, y: float, *, button: str = "left", double: bool = False):
        self._log("click_point", x, y, button, double)
        return "ok"

    def type_text(self, text: str, element=None):
        self._log("type_text", text, element.ref if element is not None else "")
        return "ok"

    def press_keys(self, keys):
        self._log("press_keys", list(keys))
        return "ok"

    def scroll(self, x: float, y: float, dx: int = 0, dy: int = 0):
        self._log("scroll", x, y, dx, dy)
        return "ok"

    def drag(self, path):
        self._log("drag", [tuple(p) for p in path])
        return "ok"


def _el(ref="r1", role="button", name="저장", **kwargs):
    from aki_agent.pilot_loop import PilotElement

    return PilotElement(ref=ref, role=role, name=name, **kwargs)


def _pilot_engine(tmp: Path, driver, *, approvals=None, bridge=None, kill_switch=None, config=None, clock=None):
    from aki_agent.pilot_loop import KillSwitch, PilotConfig, PilotEngine

    clock_fn = clock or FakeClock()
    cfg = config if isinstance(config, PilotConfig) else PilotConfig.from_dict(config or {})
    ks = kill_switch or KillSwitch(
        esc_window_sec=cfg.esc_double_window_sec,
        mouse_threshold_px=cfg.mouse_move_threshold_px,
        clock=clock_fn,
    )
    return PilotEngine(
        driver,
        config=cfg,
        approvals=approvals,
        appearance_bridge=bridge,
        kill_switch=ks,
        clock=clock_fn,
        sleep_fn=lambda _s: None,
    )


def _bridge(tmp: Path) -> tuple[object, list[str]]:
    from aki_agent.appearance_bridge import AppearanceBridge

    bridge = AppearanceBridge(state_path=tmp / "appearance_state.json")
    events: list[str] = []
    bridge.subscribe(lambda msg: events.append(str(msg.get("base"))))
    return bridge, events


def _queue(tmp: Path):
    from aki_agent.approval import ApprovalQueue

    return ApprovalQueue(tmp / "pending_actions.json")


# ---------------------------------------------------------------------------
# 1. 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV160Contract(unittest.TestCase):
    def test_version_example_config_changelog_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.1")
        example = _example()
        self.assertEqual(example["version"], "1.18.1")
        brain = example["brain"]
        self.assertIs(brain["concise_mode"], False)
        tl = brain["tool_loop"]
        self.assertIs(tl["enabled"], True)
        self.assertEqual(tl["max_tool_rounds"], 12)
        self.assertEqual(tl["provider"], "ollama")
        self.assertIn("note", tl)
        # v1.5.0 pilot 설정 유지
        self.assertEqual(example["pilot"]["max_steps"], 8)
        self.assertEqual(example["pilot"]["idle_timeout_sec"], 300)

        changelog = PKG_ROOT / "CHANGELOG_v1.6.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "tool-call",
            "ToolRegistry",
            "max_tool_rounds",
            "approval_required",
            "ApprovalQueue",
            "list_directory",
            "pilot.execute",
            "PilotEngine",
            "AppearanceBridge",
            "working",
            "idle",
            "concise_mode",
            "하이브리드 LLM",
            "보이스 전용",
            "v1.2.0",
            "Esc",
            "40px",
        ):
            self.assertIn(token, text, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        for module in (
            "aki_agent.tool_loop",
            "aki_agent.tool_registry",
            "aki_agent.pilot_loop",
            "aki_agent.brain",
        ):
            self.assertIn(module, spec_text, module)

        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        req_lines = "\n".join(
            line for line in req.splitlines() if line.strip() and not line.strip().startswith("#")
        ).lower()
        for heavy in ("torch", "onnxruntime", "pynput", "uiautomation", "winocr", "playwright"):
            self.assertNotIn(heavy, req_lines, heavy)

    def test_readme_keeps_history_and_v160_summary(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.6.0 핵심 변경 (LLM tool-call 루프", readme)
        self.assertIn("v1.5.0 핵심 변경 (Pilot 1", readme)
        self.assertIn("v1.4.0 핵심 변경 (Voice 2.0 + HUD 미니 상태창 — 보이스 전용 유지)", readme)
        self.assertIn("v1.2.0 핵심 변경 (보이스 전용 전환)", readme)
        self.assertIn("v1.2.0에서 `대화창 열기`도 제거", readme)
        self.assertIn("CHANGELOG_v1.6.0.md", readme)
        for token in ("tool-call", "max_tool_rounds", "pilot.execute", "concise_mode", "list_directory", "ApprovalQueue"):
            self.assertIn(token, readme, token)

        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.18.1")
        self.assertIs(cfg.brain["concise_mode"], False)
        self.assertEqual(cfg.brain["tool_loop"]["max_tool_rounds"], 12)

    def test_old_config_without_new_sections_still_loads(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.5.0", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.raw["user_custom"], "keep-me")
            self.assertIs(cfg.brain["concise_mode"], False)
            self.assertEqual(cfg.brain["tool_loop"]["max_tool_rounds"], 12)
            self.assertIs(cfg.brain["tool_loop"]["enabled"], True)

    def test_invalid_tool_loop_and_concise_config_rejected(self) -> None:
        from aki_agent.config import ConfigError, load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.6.0", "brain": {"concise_mode": "yes"}})
            with self.assertRaises(ConfigError):
                load_config(base_dir=root)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={"version": "1.6.0", "brain": {"tool_loop": {"max_tool_rounds": 0}}},
            )
            with self.assertRaises(ConfigError):
                load_config(base_dir=root)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={"version": "1.6.0", "brain": {"tool_loop": {"max_tool_rounds": "abc"}}},
            )
            with self.assertRaises(ConfigError):
                load_config(base_dir=root)

    def test_voice_only_regression_guard(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        loop_src = (PKG_ROOT / "aki_agent" / "tool_loop.py").read_text(encoding="utf-8")
        registry_src = (PKG_ROOT / "aki_agent" / "tool_registry.py").read_text(encoding="utf-8")
        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)
        for src in (loop_src, registry_src):
            for banned in ("QTextEdit", "QPlainTextEdit", "chat_dlg", "대화창 열기", "QDialog"):
                self.assertNotIn(banned, src, banned)
        # v1.6.0 트레이/브레인 배선 토큰
        for token in (
            "cb_concise",
            "brain.concise_mode",
            "간결 답변 모드",
            "concise_mode=cb_concise.isChecked()",
            "def _default_brain(self, cfg: AgentConfig)",
            "build_assistant_tool_registry",
            "pilot_engine=getattr(self, \"pilot_engine\", None)",
            "tool_registry=tool_registry",
            "approval_queue=approvals",
        ):
            self.assertIn(token, tray_src, token)
        cli_src = (PKG_ROOT / "aki_agent" / "cli.py").read_text(encoding="utf-8")
        self.assertIn("build_assistant_tool_registry", cli_src)


# ---------------------------------------------------------------------------
# 2. tool-call 루프 정상 동작
# ---------------------------------------------------------------------------


class TestToolLoopCore(unittest.TestCase):
    def test_normal_loop_time_now_fed_back_and_final_answer(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            self.assertIn("time.now", reg.names())
            self.assertIn("system.stats", reg.names())
            self.assertIn("ollama.list_models", reg.names())
            self.assertIn("list_directory", reg.names())
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("time.now", {})),
                    _final_turn("지금은 오후 10시 8분이에요."),
                ]
            )
            messages = [{"role": "system", "content": "시스템"}, {"role": "user", "content": "회의 시작 시각 말해줘"}]
            outcome = run_tool_loop(messages, reg, client, max_rounds=4)
            self.assertEqual(outcome.status, "final")
            self.assertEqual(outcome.text, "지금은 오후 10시 8분이에요.")
            self.assertEqual(outcome.rounds, 2)
            self.assertEqual(len(client.calls), 2)
            # 첫 호출에 tool 스키마(tools 파라미터)가 넘어갔다
            first_messages, first_tools = client.calls[0]
            names = [t["function"]["name"] for t in first_tools]
            for expected in ("time.now", "system.stats", "ollama.list_models", "list_directory"):
                self.assertIn(expected, names)
            for t in first_tools:
                self.assertEqual(t["type"], "function")
                self.assertIsInstance(t["function"]["parameters"], dict)
                self.assertEqual(t["function"]["parameters"].get("type"), "object")
            # 결과가 tool 메시지로 다시 LLM에 먹였다
            second_messages, _tools = client.calls[1]
            tool_msgs = [m for m in second_messages if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 1)
            payload = json.loads(tool_msgs[0]["content"])
            self.assertIn("korean", payload)
            self.assertIn("년", payload["korean"])
            self.assertEqual(outcome.tool_calls[0]["tool"], "time.now")
            self.assertTrue(outcome.tool_calls[0]["ok"])
            # 원본 messages는 오염되지 않았다
            self.assertEqual(len(messages), 2)

    def test_system_stats_and_list_directory_loop(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "workspace" / "notes").mkdir(parents=True)
            (tmp / "workspace" / "todo.txt").write_text("할 일", encoding="utf-8")
            (tmp / "workspace" / "notes" / "plan.md").write_text("# 계획", encoding="utf-8")
            reg = _assistant_registry(tmp)
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request("system.stats", {}),
                        _call_request("list_directory", {"path": "notes"}),
                    ),
                    _final_turn("CPU 12.5%이고 notes 폴더에 plan.md가 있어요."),
                ]
            )
            outcome = run_tool_loop([{"role": "user", "content": "상태랑 notes 폴더 보여줘"}], reg, client)
            self.assertEqual(outcome.status, "final")
            self.assertEqual(outcome.rounds, 2)
            self.assertEqual([t["tool"] for t in outcome.tool_calls], ["system.stats", "list_directory"])
            self.assertTrue(all(t["ok"] for t in outcome.tool_calls))
            tool_msgs = [m for m in client.calls[1][0] if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 2)
            self.assertEqual(json.loads(tool_msgs[0]["content"])["cpu_percent"], 12.5)
            dir_payload = json.loads(tool_msgs[1]["content"])
            self.assertEqual(dir_payload["path"], "notes")
            self.assertEqual([e["name"] for e in dir_payload["entries"]], ["plan.md"])

    def test_ollama_client_payload_tools_and_tool_message(self) -> None:
        from aki_agent.tool_loop import OllamaToolClient, run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            seen: list[dict] = []

            def fake_post(url, json=None, timeout=None, **kw):
                seen.append({"url": url, "json": json, "timeout": timeout})
                if len(seen) == 1:
                    return _Resp(
                        200,
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {"function": {"name": "list_directory", "arguments": '{"path": "notes"}'}}
                                ],
                            }
                        },
                    )
                return _Resp(200, {"message": {"role": "assistant", "content": "notes 폴더를 확인했어요."}})

            (tmp / "workspace" / "notes").mkdir(parents=True)
            client = OllamaToolClient({"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"}, http_post=fake_post)
            outcome = run_tool_loop([{"role": "user", "content": "notes 폴더 확인해줘"}], reg, client)
            self.assertEqual(outcome.status, "final")
            self.assertEqual(outcome.text, "notes 폴더를 확인했어요.")
            self.assertEqual(len(seen), 2)
            self.assertTrue(seen[0]["url"].endswith("/api/chat"))
            self.assertIn("tools", seen[0]["json"])
            self.assertIs(seen[0]["json"]["stream"], False)
            self.assertIs(seen[1]["json"]["stream"], False)
            sent_tool = [m for m in seen[1]["json"]["messages"] if m.get("role") == "tool"]
            self.assertEqual(len(sent_tool), 1)
            self.assertEqual(sent_tool[0]["tool_name"], "list_directory")
            self.assertIn('"entries"', sent_tool[0]["content"])
            # 모델의 문자열 arguments가 dict로 파싱돼 invoke에 전달됐다
            self.assertEqual(outcome.tool_calls[0]["arguments"], {"path": "str"})
            self.assertTrue(outcome.tool_calls[0]["ok"])

    def test_ollama_client_parses_string_and_mapping_arguments(self) -> None:
        from aki_agent.tool_loop import OllamaToolClient

        def fake_post(url, json=None, timeout=None, **kw):
            return _Resp(
                200,
                {
                    "message": {
                        "role": "assistant",
                        "content": "확인할게요",
                        "tool_calls": [
                            {"id": "c1", "function": {"name": "list_directory", "arguments": '{"path":"a"}'}},
                            {"function": {"name": "time.now", "arguments": {}}},
                        ],
                    }
                },
            )

        client = OllamaToolClient({}, http_post=fake_post)
        turn = client.complete([{"role": "user", "content": "x"}], [{"type": "function", "function": {"name": "time.now"}}])
        self.assertEqual(len(turn.tool_calls), 2)
        self.assertEqual(turn.tool_calls[0].name, "list_directory")
        self.assertEqual(turn.tool_calls[0].arguments, {"path": "a"})
        self.assertEqual(turn.tool_calls[0].call_id, "c1")
        self.assertEqual(turn.tool_calls[1].arguments, {})
        self.assertIn("tool_calls", client.assistant_message(turn))
        tm = client.tool_message(turn.tool_calls[0], "{}")
        self.assertEqual(tm["role"], "tool")
        self.assertEqual(tm["tool_name"], "list_directory")

    def test_unknown_tool_error_is_fed_back_not_crashing(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("no.such.tool", {})),
                    _final_turn("그 도구는 없어서 다른 방법으로 확인했어요."),
                ]
            )
            outcome = run_tool_loop([{"role": "user", "content": "뭐 좀 해줘"}], reg, client)
            self.assertEqual(outcome.status, "final")
            self.assertEqual(outcome.tool_calls[0]["status"], "not_found")
            self.assertFalse(outcome.tool_calls[0]["ok"])
            tool_msg = [m for m in client.calls[1][0] if m.get("role") == "tool"][0]
            self.assertIn("not_found", tool_msg["content"])

    def test_openai_compatible_client_parses_tool_calls_and_blocks_sensitive(self) -> None:
        from aki_agent.tool_loop import OpenAICompatibleToolClient, ToolLoopClientError

        fb = {"base_url": "https://api.example.com/v1", "model": "gemini-3.5-flash-lite", "api_key_env": "X_KEY", "enabled": True}

        def fake_post(url, headers=None, json=None, timeout=None, **kw):
            self.assertTrue(url.endswith("/chat/completions"))
            self.assertIn("tools", json)
            return _Resp(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {"id": "call_1", "type": "function", "function": {"name": "time.now", "arguments": "{}"}}
                                ],
                            }
                        }
                    ]
                },
            )

        client = OpenAICompatibleToolClient(fb, http_post=fake_post, api_key="test-key")
        turn = client.complete([{"role": "user", "content": "지금 몇 시"}], [{"type": "function", "function": {"name": "time.now"}}])
        self.assertEqual(turn.tool_calls[0].name, "time.now")
        self.assertEqual(turn.tool_calls[0].call_id, "call_1")
        self.assertEqual(turn.tool_calls[0].arguments, {})
        self.assertEqual(client.tool_message(turn.tool_calls[0], "{}")["tool_call_id"], "call_1")

        # 민감 정보 패턴은 외부 API로 보내지 않는다
        with self.assertRaises(ToolLoopClientError):
            client.complete(
                [{"role": "user", "content": "비밀번호는 abcdef123456 이야"}],
                [{"type": "function", "function": {"name": "time.now"}}],
            )

    def test_brain_chat_uses_tool_loop_before_plain_llm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            client = ScriptedClient([_tool_turn(_call_request("time.now", {})), _final_turn("확인했어요.")])
            plain_called: list[int] = []

            def http_post(*a, **k):
                plain_called.append(1)
                return _Resp(200, {"message": {"content": "일반 응답"}})

            brain = _brain(tmp, reg, client, http_post=http_post)
            reply = brain.chat("오늘 회의 몇 시에 시작하는지 기억나?")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "확인했어요.")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertEqual(reply.model, "mock-tool-model")
            self.assertEqual(len(client.calls), 2)
            self.assertEqual(plain_called, [])
            # 메모리에 대화가 기록된다
            recent = brain.memory.load_recent()
            self.assertEqual(recent[-1]["content"], "확인했어요.")

    def test_brain_tool_loop_with_fallback_api_provider(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            calls: list[tuple] = []

            def http_post(url, headers=None, json=None, timeout=None, **kw):
                calls.append((url, headers, json))
                if len(calls) == 1:
                    return _Resp(
                        200,
                        {
                            "choices": [
                                {
                                    "message": {
                                        "role": "assistant",
                                        "content": "",
                                        "tool_calls": [
                                            {
                                                "id": "c1",
                                                "type": "function",
                                                "function": {"name": "time.now", "arguments": "{}"},
                                            }
                                        ],
                                    }
                                }
                            ]
                        },
                    )
                return _Resp(
                    200,
                    {"choices": [{"message": {"role": "assistant", "content": "API tool-call로 답했어요."}}]},
                )

            fb = {
                "enabled": True,
                "base_url": "https://api.test/v1",
                "model": "gemini-3.5-flash-lite",
                "api_key_env": "TEST_GEMINI_KEY",
                "daily_cost_limit_usd": 0.5,
            }
            with mock.patch.dict(os.environ, {"TEST_GEMINI_KEY": "k"}):
                brain = _brain(
                    tmp,
                    reg,
                    None,
                    http_post=http_post,
                    brain_cfg={
                        "tool_loop": {"enabled": True, "max_tool_rounds": 4, "provider": "fallback_api"},
                        "fallback_api": fb,
                    },
                )
                reply = brain.chat("회의 시작 시각 확인해줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "API tool-call로 답했어요.")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][0], "https://api.test/v1/chat/completions")
            self.assertIn("Bearer k", calls[0][1]["Authorization"])
            self.assertIn("tools", calls[0][2])
            # 두 번째 요청에는 도구 결과가 tool_call_id와 함께 들어갔다
            tool_msgs = [m for m in calls[1][2]["messages"] if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 1)
            self.assertEqual(tool_msgs[0]["tool_call_id"], "c1")
            self.assertIn("korean", tool_msgs[0]["content"])

    def test_instant_router_still_answers_time_without_llm(self) -> None:
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            client = ScriptedClient([])
            brain = _brain(
                tmp,
                reg,
                client,
                brain_cfg={"instant_router": {"enabled": True}},
            )
            fixed = datetime(2026, 12, 29, 22, 8, tzinfo=timezone(timedelta(hours=9)))
            brain._now_provider = lambda: fixed
            brain._instant_router._now = lambda: fixed
            reply = brain.chat("지금 몇 시야?")
            self.assertEqual(reply.provider, "instant")
            self.assertIn("10시 8분", reply.text)
            self.assertEqual(len(client.calls), 0)


# ---------------------------------------------------------------------------
# 3. list_directory 안전성
# ---------------------------------------------------------------------------


class TestSafeDirectoryLister(unittest.TestCase):
    def _setup_tree(self, tmp: Path) -> Path:
        ws = tmp / "workspace"
        (ws / "sub").mkdir(parents=True)
        (ws / "note.txt").write_text("안녕", encoding="utf-8")
        (ws / "sub" / "data.txt").write_text("자료", encoding="utf-8")
        (ws / ".env").write_text("SECRET=1", encoding="utf-8")
        (ws / "token.json").write_text("{}", encoding="utf-8")
        (ws / "secret_plan.txt").write_text("비밀", encoding="utf-8")
        (ws / "api.key").write_text("key", encoding="utf-8")
        (ws / ".git").mkdir()
        (ws / ".git" / "config").write_text("git", encoding="utf-8")
        (ws / "secrets").mkdir()
        (ws / "secrets" / "x.txt").write_text("x", encoding="utf-8")
        (tmp / "outside.txt").write_text("밖", encoding="utf-8")
        return ws

    def test_list_hides_and_blocks_sensitive_paths_and_escapes(self) -> None:
        from aki_agent.tool_registry import SafeDirectoryLister

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._setup_tree(tmp)
            lister = SafeDirectoryLister(
                {"enabled": True, "allowed_roots": ["workspace"], "max_list_entries": 50}, tmp
            )
            out = lister.list("")
            names = [e["name"] for e in out["entries"]]
            self.assertIn("note.txt", names)
            self.assertIn("sub", names)
            for hidden in (".env", "token.json", "secret_plan.txt", "api.key", ".git", "secrets"):
                self.assertNotIn(hidden, names, hidden)
            self.assertEqual(out["path"], ".")
            self.assertFalse(out["truncated"])
            # 디렉터리 먼저 정렬
            self.assertEqual(out["entries"][0]["type"], "dir")

            sub = lister.list("sub")
            self.assertEqual(sub["path"], "sub")
            self.assertEqual([e["name"] for e in sub["entries"]], ["data.txt"])
            # 루트 이름을 포함한 상대경로도 허용
            self.assertEqual(lister.list("workspace/sub")["path"], "sub")

            blocked = [
                "..",
                "../outside.txt",
                "sub/../../outside.txt",
                "..\\outside.txt",
                "/etc",
                str(tmp / "outside.txt"),
                str(tmp.parent),
                ".env",
                "token.json",
                ".git",
                "secrets",
                "sub/../.env",
                "secrets/x.txt",
            ]
            for bad in blocked:
                with self.assertRaises(PermissionError, msg=bad):
                    lister.list(bad)

            # Null byte·파일 경로·없는 경로도 안전하게 예외
            with self.assertRaises(PermissionError):
                lister.list("a\x00b")
            with self.assertRaises(NotADirectoryError):
                lister.list("note.txt")
            with self.assertRaises(FileNotFoundError):
                lister.list("nope")

    def test_symlink_escape_blocked_and_hidden(self) -> None:
        from aki_agent.tool_registry import SafeDirectoryLister

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ws = self._setup_tree(tmp)
            outside_dir = tmp / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "leak.txt").write_text("leak", encoding="utf-8")
            link = ws / "link_out"
            try:
                os.symlink(outside_dir, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlink not supported")
            lister = SafeDirectoryLister({"allowed_roots": ["workspace"]}, tmp)
            names = [e["name"] for e in lister.list("")["entries"]]
            self.assertNotIn("link_out", names)
            with self.assertRaises(PermissionError):
                lister.list("link_out")

    def test_max_entries_truncates_and_disabled_file_access_blocks(self) -> None:
        from aki_agent.tool_registry import SafeDirectoryLister

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ws = tmp / "workspace"
            ws.mkdir()
            for i in range(5):
                (ws / f"f{i}.txt").write_text("x", encoding="utf-8")
            lister = SafeDirectoryLister({"allowed_roots": ["workspace"], "max_list_entries": 2}, tmp)
            out = lister.list("")
            self.assertEqual(out["count"], 2)
            self.assertTrue(out["truncated"])
            # 하드 상한(500) 클램프
            huge = SafeDirectoryLister({"allowed_roots": ["workspace"], "max_list_entries": 99999}, tmp)
            self.assertEqual(huge.max_entries, 500)
            off = SafeDirectoryLister({"enabled": False, "allowed_roots": ["workspace"]}, tmp)
            with self.assertRaises(PermissionError):
                off.list("")

    def test_tool_registry_invoke_and_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._setup_tree(tmp)
            reg = _assistant_registry(tmp)
            schema = [s for s in reg.tool_schemas() if s["function"]["name"] == "list_directory"][0]
            self.assertEqual(
                schema["function"]["parameters"]["properties"]["path"]["type"], "string"
            )
            ok = reg.invoke("list_directory", {"path": ""})
            self.assertTrue(ok.ok, ok.error)
            names = [e["name"] for e in ok.output["entries"]]
            self.assertIn("note.txt", names)
            self.assertNotIn(".env", names)

            bad = reg.invoke("list_directory", {"path": "../"})
            self.assertFalse(bad.ok)
            self.assertEqual(bad.status, "error")
            self.assertTrue("차단" in bad.error or "허용" in bad.error, bad.error)
            bad2 = reg.invoke("list_directory", {"path": ".env"})
            self.assertFalse(bad2.ok)
            self.assertIn("민감", bad2.error)

    def test_disabled_list_directory_respected(self) -> None:
        from aki_agent.tool_registry import build_default_tool_registry_from_config

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "workspace").mkdir()
            reg = build_default_tool_registry_from_config(
                {"tools": {"disabled": ["list_directory"]}, "file_access": {"allowed_roots": ["workspace"]}},
                base_dir=tmp,
            )
            self.assertNotIn("list_directory", [s["function"]["name"] for s in reg.tool_schemas()])
            res = reg.invoke("list_directory", {"path": ""})
            self.assertEqual(res.status, "disabled")


# ---------------------------------------------------------------------------
# 4. 승인 필요 도구 즉시 중단
# ---------------------------------------------------------------------------


class TestApprovalStop(unittest.TestCase):
    def _reg(self):
        from aki_agent.tool_registry import RISK_HIGH_RISK, RISK_READ_ONLY, RiskPolicy, ToolRegistry

        executed: list[tuple] = []
        reg = ToolRegistry(policy=RiskPolicy())
        reg.register(
            name="time.now2",
            description="현재 시각(읽기 전용)",
            risk_level=RISK_READ_ONLY,
            handler=lambda **_: {"korean": "지금"},
        )
        reg.register(
            name="demo.delete_all",
            description="파일을 삭제합니다",
            risk_level=RISK_HIGH_RISK,
            handler=lambda **kw: executed.append(("delete", kw)) or "deleted",
        )
        reg.register(
            name="mail.send",
            description="이메일을 보냅니다",
            risk_level=RISK_READ_ONLY,
            handler=lambda **kw: executed.append(("mail", kw)) or "sent",
        )
        return reg, executed

    def test_high_risk_tool_approval_stops_loop_and_queues(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        reg, executed = self._reg()
        with tempfile.TemporaryDirectory() as td:
            queue = _queue(Path(td))
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("demo.delete_all", {"target": "C:/x"})),
                    _final_turn("이 답변은 나오면 안 됨"),
                ]
            )
            outcome = run_tool_loop(
                [{"role": "user", "content": "전부 지워줘"}], reg, client, approval_queue=queue
            )
            self.assertEqual(outcome.status, "approval_required")
            self.assertTrue(outcome.approval_required)
            self.assertFalse(outcome.text == "이 답변은 나오면 안 됨")
            self.assertIn("승인", outcome.text)
            self.assertIn("승인 번호", outcome.text)
            self.assertEqual(len(client.calls), 1)  # 즉시 중단 — 두 번째 LLM 호출 없음
            self.assertEqual(executed, [])  # 자동 실행 0건
            self.assertTrue(outcome.approval_id)
            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            act = pending[0]
            self.assertEqual(act.action_type, "tool_call")
            self.assertEqual(act.action_id, outcome.approval_id)
            self.assertEqual(act.payload["tool"], "demo.delete_all")
            self.assertEqual(act.payload["args"], {"target": "C:/x"})
            self.assertEqual(act.payload["risk_level"], "high_risk")
            self.assertIn(act.summary, reg.invoke("demo.delete_all", {"target": "C:/x"}).approval_summary)

    def test_restricted_pattern_readonly_tool_also_requires_approval(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        reg, executed = self._reg()
        with tempfile.TemporaryDirectory() as td:
            queue = _queue(Path(td))
            client = ScriptedClient([_tool_turn(_call_request("mail.send", {"to": "a@b.c"}))])
            outcome = run_tool_loop([{"role": "user", "content": "메일 보내줘"}], reg, client, approval_queue=queue)
            self.assertEqual(outcome.status, "approval_required")
            self.assertTrue(outcome.approval_required)
            self.assertEqual(executed, [])
            self.assertEqual(len(client.calls), 1)
            act = queue.list_actions()[0]
            self.assertEqual(act.action_type, "tool_call")
            self.assertEqual(act.payload["matched_rule"], "external_contact")

    def test_safe_then_risky_in_one_turn_executes_only_safe(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        reg, executed = self._reg()
        with tempfile.TemporaryDirectory() as td:
            queue = _queue(Path(td))
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request("time.now2", {}),
                        _call_request("demo.delete_all", {}),
                        _call_request("mail.send", {}),
                    )
                ]
            )
            outcome = run_tool_loop([{"role": "user", "content": "지우고 메일 보내줘"}], reg, client, approval_queue=queue)
            self.assertEqual(outcome.status, "approval_required")
            self.assertEqual(executed, [])
            self.assertEqual([t["tool"] for t in outcome.tool_calls], ["time.now2", "demo.delete_all"])
            self.assertEqual(outcome.tool_calls[0]["status"], "executed")
            self.assertEqual(outcome.tool_calls[1]["status"], "approval_required")

    def test_brain_returns_korean_approval_guidance_without_fallback(self) -> None:
        reg, executed = self._reg()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            queue = _queue(tmp)
            client = ScriptedClient([_tool_turn(_call_request("demo.delete_all", {}))])
            plain: list[int] = []

            def http_post(*a, **k):
                plain.append(1)
                return _Resp(200, {"message": {"content": "일반 응답"}})

            brain = _brain(tmp, reg, client, http_post=http_post, approval_queue=queue)
            reply = brain.chat("그거 좀 정리해줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertTrue(reply.approval_required)
            self.assertTrue(reply.approval_id)
            self.assertIn("승인", reply.text)
            self.assertEqual(reply.routing_reason, "tool_loop:approval_required")
            self.assertEqual(executed, [])
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(plain, [])


# ---------------------------------------------------------------------------
# 5. max_tool_rounds 상한
# ---------------------------------------------------------------------------


class TestMaxToolRounds(unittest.TestCase):
    def test_always_tool_call_stops_at_default_12(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            # 같은 인자가 3턴 연속이면 루프 가드에 걸리므로 매번 다른 인자로 12라운드 상한을 검증한다.
            client = ScriptedClient(
                [_tool_turn(_call_request("time.now", {"seq": i})) for i in range(14)]
            )
            outcome = run_tool_loop([{"role": "user", "content": "무한 루프 테스트"}], reg, client)
            self.assertEqual(outcome.status, "max_rounds")
            self.assertEqual(outcome.stopped_reason, "max_rounds")
            self.assertEqual(outcome.rounds, 12)
            self.assertEqual(len(client.calls), 12)
            self.assertEqual(len(outcome.tool_calls), 12)
            self.assertIn("12라운드", outcome.text)
            self.assertIn("안전", outcome.text)
            self.assertIn("지금까지 12단계 완료", outcome.text)

    def test_clamp_and_configurable_rounds(self) -> None:
        from aki_agent.tool_loop import (
            DEFAULT_MAX_TOOL_ROUNDS,
            MAX_TOOL_ROUNDS_LIMIT,
            clamp_max_tool_rounds,
            run_tool_loop,
        )

        self.assertEqual(DEFAULT_MAX_TOOL_ROUNDS, 12)
        self.assertEqual(MAX_TOOL_ROUNDS_LIMIT, 20)
        self.assertEqual(clamp_max_tool_rounds(None), 12)
        self.assertEqual(clamp_max_tool_rounds(0), 1)
        self.assertEqual(clamp_max_tool_rounds(-3), 1)
        self.assertEqual(clamp_max_tool_rounds(999), MAX_TOOL_ROUNDS_LIMIT)
        self.assertEqual(clamp_max_tool_rounds("bad"), 12)
        self.assertEqual(clamp_max_tool_rounds(True), 12)
        self.assertEqual(clamp_max_tool_rounds(2), 2)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            client = ScriptedClient([_tool_turn(_call_request("time.now", {})) for _ in range(10)])
            outcome = run_tool_loop([{"role": "user", "content": "x"}], reg, client, max_rounds=2)
            # 같은 호출을 2번까지만 허용(3번째는 loop_detected)하므로 max_rounds=2 상한에 먼저 닿는다.
            self.assertEqual(outcome.status, "max_rounds")
            self.assertEqual(outcome.rounds, 2)
            self.assertEqual(len(client.calls), 2)
            self.assertIn("2라운드", outcome.text)

    def test_brain_respects_config_max_tool_rounds_and_disable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            client = ScriptedClient([_tool_turn(_call_request("time.now", {})) for _ in range(6)])
            brain = _brain(
                tmp,
                reg,
                client,
                brain_cfg={"tool_loop": {"enabled": True, "max_tool_rounds": 2, "provider": "ollama"}},
            )
            reply = brain.chat("계속 도구 불러줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:max_rounds")
            self.assertEqual(len(client.calls), 2)
            self.assertIn("2라운드", reply.text)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            client = ScriptedClient([])
            seen_payloads: list[dict] = []

            def http_post(url, json=None, timeout=None, **kw):
                seen_payloads.append(dict(json or {}))
                return _Resp(200, {"message": {"content": "일반 응답이에요."}})

            brain = _brain(
                tmp,
                reg,
                client,
                brain_cfg={"tool_loop": {"enabled": False}},
                http_post=http_post,
            )
            reply = brain.chat("질문이에요")
            self.assertEqual(reply.provider, "ollama")
            self.assertEqual(reply.text, "일반 응답이에요.")
            self.assertEqual(len(client.calls), 0)
            self.assertEqual(len(seen_payloads), 1)
            # 일반 chat 요청에는 tools 파라미터가 없다
            self.assertNotIn("tools", seen_payloads[0])

    def test_brain_skips_tool_loop_when_registry_empty(self) -> None:
        from aki_agent.tool_registry import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = ToolRegistry()
            client = ScriptedClient([])
            seen: list[dict] = []

            def http_post(url, json=None, timeout=None, **kw):
                seen.append(json or {})
                return _Resp(200, {"message": {"content": "빈 레지스트리 일반 응답"}})

            brain = _brain(tmp, reg, client, http_post=http_post)
            reply = brain.chat("안녕")
            self.assertEqual(reply.provider, "ollama")
            self.assertEqual(len(client.calls), 0)
            self.assertEqual(len(seen), 1)
            self.assertNotIn("tools", seen[0])


# ---------------------------------------------------------------------------
# 6. 미지원·오류·타임아웃 폴백
# ---------------------------------------------------------------------------


class TestToolLoopFallback(unittest.TestCase):
    def test_unsupported_model_falls_back_to_plain_chat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            payloads: list[dict] = []

            def http_post(url, json=None, timeout=None, **kw):
                payloads.append(dict(json or {}))
                if "tools" in (json or {}):
                    return _Resp(400, text='{"error":"registry.ollama.ai/library/old:latest does not support tools"}')
                return _Resp(200, {"message": {"content": "일반 채팅으로 답했어요."}})

            brain = _brain(tmp, reg, None, http_post=http_post)
            reply = brain.chat("폴더 좀 확인해줘")
            self.assertEqual(reply.provider, "ollama")
            self.assertEqual(reply.text, "일반 채팅으로 답했어요.")
            self.assertEqual(reply.routing_reason, "local")
            self.assertEqual(len(payloads), 2)
            self.assertIn("tools", payloads[0])
            self.assertNotIn("tools", payloads[1])

    def test_client_exception_or_timeout_falls_back(self) -> None:
        from aki_agent.tool_loop import ToolLoopClientError, ToolLoopUnsupported

        for exc in (ToolLoopUnsupported("no tools"), ToolLoopClientError("timeout"), TimeoutError("boom")):
            with self.subTest(exc=type(exc).__name__):
                with tempfile.TemporaryDirectory() as td:
                    tmp = Path(td)
                    reg = _assistant_registry(tmp)
                    client = ScriptedClient([exc])
                    plain: list[dict] = []

                    def http_post(url, json=None, timeout=None, **kw):
                        plain.append(dict(json or {}))
                        return _Resp(200, {"message": {"content": "폴백 일반 답변"}})

                    brain = _brain(tmp, reg, client, http_post=http_post)
                    reply = brain.chat("복잡한 질문이야")
                    self.assertEqual(reply.provider, "ollama")
                    self.assertEqual(reply.text, "폴백 일반 답변")
                    self.assertEqual(len(client.calls), 1)
                    self.assertEqual(len(plain), 1)
                    self.assertNotIn("tools", plain[0])

    def test_ollama_client_error_classification(self) -> None:
        from aki_agent.tool_loop import OllamaToolClient, ToolLoopClientError, ToolLoopUnsupported

        def post_unsupported(url, json=None, timeout=None, **kw):
            return _Resp(400, text="model does not support tools")

        def post_connection_error(url, json=None, timeout=None, **kw):
            raise requests.exceptions.ConnectionError("refused")

        def post_timeout(url, json=None, timeout=None, **kw):
            raise requests.exceptions.Timeout("slow")

        def post_bad_json(url, json=None, timeout=None, **kw):
            return _Resp(200, payload=None)

        class _NoJson:
            status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                raise ValueError("not json")

        with self.assertRaises(ToolLoopUnsupported):
            OllamaToolClient({}, http_post=post_unsupported).complete([], [])
        with self.assertRaises(ToolLoopClientError):
            OllamaToolClient({}, http_post=post_connection_error).complete([], [])
        with self.assertRaises(ToolLoopClientError):
            OllamaToolClient({}, http_post=post_timeout).complete([], [])
        with self.assertRaises(ToolLoopClientError):
            OllamaToolClient({}, http_post=lambda *a, **k: _NoJson()).complete([], [])
        with self.assertRaises(ToolLoopClientError):
            OllamaToolClient({}, http_post=post_bad_json).complete([], [])


# ---------------------------------------------------------------------------
# 7. PilotEngine 자연어 연결
# ---------------------------------------------------------------------------


class TestPilotLink(unittest.TestCase):
    def test_pilot_tool_registered_and_policy_allows_guard_path(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            engine = _pilot_engine(tmp, driver)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            self.assertIn(PILOT_TOOL_NAME, reg.names())
            spec = reg.get(PILOT_TOOL_NAME)
            self.assertIsNotNone(spec)
            self.assertEqual(spec.risk_level, "local_write")
            decision = reg.policy.evaluate(spec)
            self.assertTrue(decision.allowed, decision)  # 내부 단계별 PilotEngine RiskPolicy가 게이트
            schema = [s for s in reg.tool_schemas() if s["function"]["name"] == PILOT_TOOL_NAME][0]
            params = schema["function"]["parameters"]
            self.assertIn("commands", params["properties"])
            self.assertEqual(params["required"], ["commands"])
            self.assertIn("안전 가드", spec.description)

    def test_pilot_completed_flow_working_to_idle_and_driver_click(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            bridge, events = _bridge(tmp)
            engine = _pilot_engine(tmp, driver, approvals=_queue(tmp), bridge=bridge)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request(
                            PILOT_TOOL_NAME,
                            {
                                "commands": [
                                    {"action": "click", "target": "저장"},
                                    {"action": "done", "reason": "저장 버튼을 눌렀어요."},
                                ]
                            },
                        )
                    ),
                    _final_turn("저장 버튼을 눌렀어요."),
                ]
            )
            brain = _brain(tmp, reg, client, approval_queue=_queue(tmp))
            reply = brain.chat("설정 창에서 저장 좀 해줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "저장 버튼을 눌렀어요.")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertIn(("click_element", "r1", "저장", "left", False), driver.calls)
            self.assertEqual(events[0], "working")
            self.assertEqual(events[-1], "idle")
            self.assertIn("idle", events)
            self.assertEqual(engine.state, "idle")
            self.assertEqual(engine.last_run.status, "completed")
            self.assertEqual(engine.last_run.steps_executed, 1)
            self.assertEqual(len(client.calls), 2)

    def test_pilot_execute_accepts_json_string_commands(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME, run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            engine = _pilot_engine(tmp, driver)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request(
                            PILOT_TOOL_NAME,
                            {"commands": json.dumps([{"action": "click", "target": "저장"}])},
                        )
                    ),
                    _final_turn("눌렀어요."),
                ]
            )
            outcome = run_tool_loop([{"role": "user", "content": "저장 눌러줘"}], reg, client)
            self.assertEqual(outcome.status, "final")
            self.assertIn(("click_element", "r1", "저장", "left", False), driver.calls)

    def test_pilot_risky_button_requires_approval_zero_execution_and_stops(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "삭제")])
            bridge, events = _bridge(tmp)
            queue = _queue(tmp)
            engine = _pilot_engine(tmp, driver, approvals=queue, bridge=bridge)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request(
                            PILOT_TOOL_NAME,
                            {"commands": [{"action": "click", "target": "삭제"}]},
                        )
                    ),
                    _final_turn("삭제 버튼을 눌렀습니다!"),  # 호출되면 안 됨
                ]
            )
            brain = _brain(tmp, reg, client, approval_queue=queue)
            reply = brain.chat("그 창에서 삭제 좀 눌러줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertTrue(reply.approval_required)
            self.assertTrue(reply.approval_id)
            self.assertEqual(reply.routing_reason, "tool_loop:approval_required")
            self.assertIn("승인", reply.text)
            self.assertNotIn("삭제 버튼을 눌렀습니다", reply.text)
            self.assertEqual(driver.calls, [])  # 자동 실행 0건
            self.assertEqual(len(client.calls), 1)  # 즉시 중단
            self.assertEqual(engine.state, "approval_pending")
            self.assertEqual(events[0], "working")
            self.assertEqual(events[-1], "idle")
            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_type, "pilot_action")
            self.assertEqual(pending[0].action_id, reply.approval_id)
            self.assertEqual(pending[0].payload["command"]["target"], "삭제")

    def test_pilot_sensitive_field_blocked_and_not_typed(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver(
                [
                    _el("r1", "textbox", "비밀번호", is_password=True),
                    _el("r2", "button", "확인"),
                ]
            )
            bridge, events = _bridge(tmp)
            engine = _pilot_engine(tmp, driver, approvals=_queue(tmp), bridge=bridge)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request(
                            PILOT_TOOL_NAME,
                            {"commands": [{"action": "type", "text": "secret123", "target": "비밀번호"}]},
                        )
                    ),
                    _final_turn("입력 완료!"),
                ]
            )
            brain = _brain(tmp, reg, client, approval_queue=_queue(tmp))
            reply = brain.chat("비밀번호 칸 좀 채워줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:pilot_stopped")
            self.assertFalse(reply.approval_required)
            self.assertIn("민감", reply.text)
            self.assertNotIn("입력 완료", reply.text)
            self.assertEqual(driver.calls, [])
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(engine.last_run.status, "blocked")
            self.assertEqual(engine.last_run.stop_reason, "sensitive_field")
            self.assertEqual(events[0], "working")
            self.assertEqual(events[-1], "idle")

    def test_pilot_kill_switch_esc_and_mouse_stop_loop_with_korean_reason(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME, run_tool_loop

        for trigger_reason, expected in (("esc_double", "긴급 정지"), ("mouse_move", "마우스")):
            with self.subTest(reason=trigger_reason):
                with tempfile.TemporaryDirectory() as td:
                    tmp = Path(td)
                    holder: dict[str, object] = {}

                    def on_action(item, _driver):
                        if item[0] == "click_element":
                            holder["engine"].kill_switch.trigger(trigger_reason)

                    driver = FakePilotDriver(
                        [_el("r1", "button", "저장"), _el("r2", "button", "다음")],
                        on_action=on_action,
                    )
                    engine = _pilot_engine(tmp, driver)
                    holder["engine"] = engine
                    reg = _assistant_registry(tmp, pilot_engine=engine)
                    client = ScriptedClient(
                        [
                            _tool_turn(
                                _call_request(
                                    PILOT_TOOL_NAME,
                                    {
                                        "commands": [
                                            {"action": "click", "target": "저장"},
                                            {"action": "click", "target": "다음"},
                                        ]
                                    },
                                )
                            ),
                            _final_turn("둘 다 눌렀어요!"),
                        ]
                    )
                    outcome = run_tool_loop([{"role": "user", "content": "저장하고 다음 눌러"}], reg, client)
                    self.assertEqual(outcome.status, "pilot_stopped")
                    self.assertEqual(outcome.stopped_reason, "kill_switch_esc" if trigger_reason == "esc_double" else "kill_switch_mouse")
                    self.assertIn(expected, outcome.text)
                    self.assertEqual(len(client.calls), 1)
                    self.assertEqual(len(driver.calls), 1)  # 첫 클릭 후 즉시 중단
                    self.assertEqual(engine.last_run.status, "stopped")
                    self.assertEqual(engine.last_run.steps_executed, 1)

    def test_pilot_llm_cannot_raise_max_steps_and_lower_is_allowed(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME, run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            engine = _pilot_engine(tmp, driver)
            self.assertEqual(engine.config.max_steps, 8)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            commands = [{"action": "click", "target": "저장"} for _ in range(10)]
            client = ScriptedClient(
                [
                    _tool_turn(_call_request(PILOT_TOOL_NAME, {"commands": commands, "max_steps": 20})),
                    _final_turn("다 눌렀어요!"),
                ]
            )
            outcome = run_tool_loop([{"role": "user", "content": "저장 계속 눌러줘"}], reg, client)
            self.assertEqual(outcome.status, "pilot_stopped")
            self.assertEqual(outcome.stopped_reason, "max_steps")
            self.assertIn("최대 스텝", outcome.text)
            self.assertEqual(len(driver.calls), 8)  # 20으로 올리지 못하고 설정값 8에서 멈춤
            self.assertEqual(engine.last_run.steps_executed, 8)
            self.assertEqual(len(client.calls), 1)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            engine = _pilot_engine(tmp, driver)
            reg = _assistant_registry(tmp, pilot_engine=engine)
            commands = [{"action": "click", "target": "저장"} for _ in range(5)]
            client = ScriptedClient(
                [
                    _tool_turn(_call_request(PILOT_TOOL_NAME, {"commands": commands, "max_steps": 2})),
                    _final_turn("두 번 눌렀어요!"),
                ]
            )
            outcome = run_tool_loop([{"role": "user", "content": "저장 두 번만 눌러줘"}], reg, client)
            self.assertEqual(outcome.status, "pilot_stopped")
            self.assertEqual(outcome.stopped_reason, "max_steps")
            self.assertEqual(len(driver.calls), 2)  # 낮추는 것은 허용
            self.assertEqual(engine.last_run.max_steps, 2)

    def test_pilot_missing_engine_or_disabled_is_safe(self) -> None:
        from aki_agent.tool_loop import PILOT_TOOL_NAME, register_pilot_tool, run_tool_loop
        from aki_agent.tool_registry import ToolRegistry

        reg = ToolRegistry()
        register_pilot_tool(reg, engine=None, engine_provider=lambda: None)
        client = ScriptedClient(
            [_tool_turn(_call_request(PILOT_TOOL_NAME, {"commands": [{"action": "click", "target": "저장"}]}))]
        )
        outcome = run_tool_loop([{"role": "user", "content": "눌러줘"}], reg, client)
        self.assertEqual(outcome.status, "pilot_stopped")
        self.assertEqual(outcome.stopped_reason, "skydive_unavailable")
        self.assertIn("스카이다이브", outcome.text)
        self.assertEqual(len(client.calls), 1)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            engine = _pilot_engine(tmp, driver, config={"enabled": False})
            reg2 = ToolRegistry()
            register_pilot_tool(reg2, engine=engine)
            # 빈 명령도 실행하지 않고 안전 안내
            res = reg2.invoke(PILOT_TOOL_NAME, {"commands": []})
            self.assertTrue(res.ok)
            self.assertEqual(res.output["stop_reason"], "invalid_command")
            self.assertEqual(driver.calls, [])

            client2 = ScriptedClient(
                [_tool_turn(_call_request(PILOT_TOOL_NAME, {"commands": [{"action": "click", "target": "저장"}]}))]
            )
            outcome2 = run_tool_loop([{"role": "user", "content": "눌러줘"}], reg2, client2)
            self.assertEqual(outcome2.status, "pilot_stopped")
            self.assertEqual(outcome2.stopped_reason, "disabled")
            self.assertIn("꺼져", outcome2.text)
            self.assertEqual(driver.calls, [])

    def test_tray_controller_wires_pilot_engine_to_default_brain(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tool_loop import PILOT_TOOL_NAME
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            (root / "workspace").mkdir()
            cfg = load_config(base_dir=root)
            driver = FakePilotDriver([_el("r1", "button", "저장")])
            bridge, events = _bridge(root)
            engine = _pilot_engine(root, driver, approvals=_queue(root), bridge=bridge)
            ctrl = TrayController(base_dir=root, cfg=cfg, pilot_engine=engine)
            brain = ctrl._default_brain(cfg)
            self.assertIsNotNone(brain._tool_registry)
            names = brain._tool_registry.names()
            for expected in (PILOT_TOOL_NAME, "list_directory", "time.now", "system.stats", "ollama.list_models", "ollama.switch_model"):
                self.assertIn(expected, names)
            self.assertIsNotNone(brain._approval_queue)
            self.assertEqual(Path(brain._approval_queue.file_path), cfg.pending_actions_file)

            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request(
                            PILOT_TOOL_NAME,
                            {
                                "commands": [
                                    {"action": "click", "target": "저장"},
                                    {"action": "done", "reason": "저장했어요."},
                                ]
                            },
                        )
                    ),
                    _final_turn("저장 버튼을 눌렀어요."),
                ]
            )
            brain._tool_loop_client = client
            reply = brain.chat("설정 창에서 저장 좀 해줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "저장 버튼을 눌렀어요.")
            self.assertIn(("click_element", "r1", "저장", "left", False), driver.calls)
            self.assertEqual(events[0], "working")
            self.assertEqual(events[-1], "idle")


# ---------------------------------------------------------------------------
# 8. 간결 답변 모드
# ---------------------------------------------------------------------------


class TestConciseMode(unittest.TestCase):
    def test_system_prompt_reflects_concise_mode(self) -> None:
        from datetime import datetime, timedelta, timezone

        from aki_agent.brain import build_system_prompt

        now = datetime(2026, 12, 29, 22, 8, tzinfo=timezone(timedelta(hours=9)))
        persona = {"identity": {"name_ko": "아키", "name_en": "Aki"}}
        off = build_system_prompt(persona, now=now)
        off_explicit = build_system_prompt(persona, now=now, concise_mode=False)
        on = build_system_prompt(persona, now=now, concise_mode=True)
        self.assertEqual(off, off_explicit)
        self.assertNotIn("간결 모드", off)
        self.assertNotIn("핵심 결론", off)
        for token in ("간결 모드", "핵심 결론", "다음 행동 한 줄", "불필요한 서론", "장황한 설명"):
            self.assertIn(token, on, token)
        # 기존 안전 규칙·언어 규칙은 그대로 유지
        for token in ("안전 가드", "언어 규칙", "항상 한국어로만 답하세요", "2026년 12월 29일"):
            self.assertIn(token, on, token)
            self.assertIn(token, off, token)

    def test_brain_build_messages_reflects_concise_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            b_on = _brain(tmp, reg, ScriptedClient([]), brain_cfg={"concise_mode": True})
            b_off = _brain(tmp, reg, ScriptedClient([]), brain_cfg={"concise_mode": False})
            sys_on = b_on._build_messages("안녕")[0]["content"]
            sys_off = b_off._build_messages("안녕")[0]["content"]
            self.assertIn("간결 모드", sys_on)
            self.assertIn("핵심 결론 → 다음 행동 한 줄", sys_on)
            self.assertNotIn("간결 모드", sys_off)

    def test_tray_settings_load_and_save_concise_mode(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TraySettings, load_tray_settings, save_tray_settings

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.6.0", "custom_key": "keep-me"})
            cfg = load_config(base_dir=root)
            self.assertIs(load_tray_settings(cfg).concise_mode, False)

            save_tray_settings(root, TraySettings(concise_mode=True))
            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertIs(data["brain"]["concise_mode"], True)
            self.assertEqual(data["custom_key"], "keep-me")
            self.assertIn("tool_loop", cfg.brain)
            cfg2 = load_config(base_dir=root)
            self.assertIs(load_tray_settings(cfg2).concise_mode, True)
            self.assertEqual(cfg2.brain["tool_loop"]["max_tool_rounds"], 12)

            save_tray_settings(root, TraySettings(concise_mode=False))
            data2 = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertIs(data2["brain"]["concise_mode"], False)

            # concise_mode=None이면 기존 값을 건드리지 않는다
            save_tray_settings(root, TraySettings())
            data3 = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertIs(data3["brain"]["concise_mode"], False)

    def test_concise_mode_used_by_brain_chat_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _assistant_registry(tmp)
            seen: list[dict] = []

            def http_post(url, json=None, timeout=None, **kw):
                seen.append(dict(json or {}))
                return _Resp(200, {"message": {"content": "핵심: 바로 할 수 있어요."}})

            brain = _brain(
                tmp,
                reg,
                ScriptedClient([]),
                brain_cfg={"concise_mode": True, "tool_loop": {"enabled": False}},
                http_post=http_post,
            )
            reply = brain.chat("어떻게 하면 돼?")
            self.assertEqual(reply.provider, "ollama")
            self.assertEqual(seen[0]["messages"][0]["role"], "system")
            self.assertIn("간결 모드", seen[0]["messages"][0]["content"])


if __name__ == "__main__":
    unittest.main()
