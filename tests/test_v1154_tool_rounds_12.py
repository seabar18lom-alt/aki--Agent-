"""aki-agent v1.18.1 테스트 — 🧠 멀티스텝 12라운드 · 반복 루프 방지 · 실행 단계 요약 · 특수 폴더/한국어 프롬프트.

1. 버전/문서/예시 설정/README/PWA 계약(1.15.4)
2. `max_tool_rounds` 기본값 12 · 클램프 1..20 · 예전 설정 4 → 12 마이그레이션
3. 5~8라운드 멀티스텝 성공
4. 12라운드 초과 시 `max_rounds` 안전 중단 + 완료 단계 요약(이름만, 민감 값·긴 출력 제외)
5. 같은 도구 + 같은 인자 연속 3회 → 3번째는 실행하지 않고 `loop_detected` 조기 중단
6. 시스템 프롬프트/tool-loop 안내: 실제 사용자 홈 기준 Desktop·Downloads·Documents 절대 경로 + 한국어 전용 규칙
7. cli.py ApprovalRunner에 shell_executor 연결
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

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
            return {"role": "assistant", "content": turn.text, "tool_calls": [
                {"id": c.call_id or c.name, "function": {"name": c.name, "arguments": c.arguments}}
                for c in turn.tool_calls
            ]}
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {"role": "tool", "tool_call_id": call.call_id or call.name, "name": call.name, "content": content}


def _call(name: str, args: dict | None = None, call_id: str = ""):
    from aki_agent.tool_loop import ToolCallRequest

    return ToolCallRequest(name=name, arguments=dict(args or {}), call_id=call_id or name)


def _tool_turn(*calls, text: str = ""):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text, tool_calls=list(calls))


def _final_turn(text: str):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text)


class _Stats:
    def get(self, **kwargs):
        return {"cpu_percent": 12.5, "ram_percent": 41.0, "ram_text": "RAM 41%"}


def _registry(tmp: Path):
    from aki_agent.tool_loop import build_assistant_tool_registry

    (tmp / "workspace").mkdir(parents=True, exist_ok=True)
    raw = {
        "brain": {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
        "file_access": {"enabled": True, "allowed_roots": ["workspace"], "max_list_entries": 50},
        "tools": {"disabled": []},
    }
    return build_assistant_tool_registry(
        raw,
        base_dir=tmp,
        stats_provider=_Stats(),
        ollama_lister=lambda: {"models": [{"name": "qwen2.5:7b"}]},
        switch_model=lambda model: {"ok": True, "model": model},
    )


def _brain(tmp: Path, registry, client, *, brain_cfg: dict | None = None):
    from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

    cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "tool_loop": {"enabled": True, "provider": "ollama"},
    }
    if brain_cfg:
        cfg.update(brain_cfg)
    mem = LocalMemory(tmp / "memory")
    tracker = DailyCostTracker(tmp / "api_usage.json", 0.5)
    return Brain(
        cfg,
        {"identity": {"name_ko": "아키"}, "user_display_name": "하연"},
        mem,
        tracker,
        tool_loop_client=client,
        tool_registry=registry,
    )


# ---------------------------------------------------------------------------
# 1. 계약
# ---------------------------------------------------------------------------


class TestV1154Contract(unittest.TestCase):
    def test_version_changelog_readme_web_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.1")
        example = _example()
        self.assertEqual(example["version"], "1.18.1")
        self.assertEqual(example["brain"]["tool_loop"]["max_tool_rounds"], 12)

        changelog = PKG_ROOT / "CHANGELOG_v1.16.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in ("approval_results.json", "nonzero_exit", "remote_sessions.json", "file.mkdir", "normalize_ko_tts_text", "Desktop"):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.18.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.16.0.md", readme)
        for token in ("max_tool_rounds", "기본 12", "loop_detected", "format_progress_summary_ko"):
            self.assertIn(token, readme, token)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.18.1", index)
        self.assertIn(">v1.18.1<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.18.1", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1181", sw)

    def test_default_limit_and_clamp(self) -> None:
        from aki_agent.tool_loop import (
            DEFAULT_MAX_TOOL_ROUNDS,
            LOOP_DETECT_CONSECUTIVE,
            MAX_TOOL_ROUNDS_LIMIT,
            clamp_max_tool_rounds,
        )

        self.assertEqual(DEFAULT_MAX_TOOL_ROUNDS, 12)
        self.assertEqual(MAX_TOOL_ROUNDS_LIMIT, 20)
        self.assertEqual(LOOP_DETECT_CONSECUTIVE, 3)
        self.assertEqual(clamp_max_tool_rounds(None), 12)
        self.assertEqual(clamp_max_tool_rounds(0), 1)
        self.assertEqual(clamp_max_tool_rounds(1), 1)
        self.assertEqual(clamp_max_tool_rounds(12), 12)
        self.assertEqual(clamp_max_tool_rounds(20), 20)
        self.assertEqual(clamp_max_tool_rounds(21), 20)
        self.assertEqual(clamp_max_tool_rounds(999), 20)
        self.assertEqual(clamp_max_tool_rounds(-5), 1)
        self.assertEqual(clamp_max_tool_rounds("bad"), 12)
        self.assertEqual(clamp_max_tool_rounds(True), 12)


# ---------------------------------------------------------------------------
# 2. 설정 마이그레이션
# ---------------------------------------------------------------------------


class TestV1154ConfigMigration(unittest.TestCase):
    def test_old_default_4_is_migrated_to_12(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={"version": "1.15.3", "brain": {"tool_loop": {"enabled": True, "max_tool_rounds": 4}}},
            )
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["tool_loop"]["max_tool_rounds"], 12)
            self.assertIn("brain.tool_loop.max_tool_rounds", cfg.migrations)

    def test_missing_value_uses_new_default_12(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.6.0", "brain": {"tool_loop": {"enabled": True}}})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["tool_loop"]["max_tool_rounds"], 12)

    def test_explicit_custom_value_and_newer_version_are_preserved(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={"version": "1.15.3", "brain": {"tool_loop": {"max_tool_rounds": 8}}},
            )
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["tool_loop"]["max_tool_rounds"], 8)
            self.assertEqual(cfg.migrations, [])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={"version": "1.15.4", "brain": {"tool_loop": {"max_tool_rounds": 4}}},
            )
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["tool_loop"]["max_tool_rounds"], 4)

    def test_other_config_save_migrates_rounds_before_version_bump(self) -> None:
        from aki_agent.config import update_remote_api_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={
                    "version": "1.15.3",
                    "brain": {"tool_loop": {"enabled": True, "max_tool_rounds": 4}},
                    "remote_api": {"enabled": False, "host": "127.0.0.1", "port": 8765},
                },
            )
            update_remote_api_config(base_dir=root, enabled=True, host="127.0.0.1", port=8765)
            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], "1.18.1")
            self.assertEqual(saved["brain"]["tool_loop"]["max_tool_rounds"], 12)

    def test_brain_default_rounds_without_config_value(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _registry(tmp)
            client = ScriptedClient([_final_turn("ok")])
            brain = _brain(tmp, reg, client, brain_cfg={"tool_loop": {"enabled": True, "provider": "ollama"}})
            self.assertEqual(brain._max_tool_rounds(), 12)


# ---------------------------------------------------------------------------
# 3. 멀티스텝 성공 (5~8라운드)
# ---------------------------------------------------------------------------


class TestV1154MultiStep(unittest.TestCase):
    def test_six_round_multistep_tool_flow_reaches_final(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for name in ("게임", "프로그램", "문서", "사진", "음악", "영상"):
                (tmp / "workspace" / name).mkdir(parents=True)
            reg = _registry(tmp)
            turns = [
                _tool_turn(_call("list_directory", {"path": "게임"})),
                _tool_turn(_call("list_directory", {"path": "프로그램"})),
                _tool_turn(_call("list_directory", {"path": "문서"})),
                _tool_turn(_call("list_directory", {"path": "사진"})),
                _tool_turn(_call("list_directory", {"path": "음악"})),
                _tool_turn(_call("list_directory", {"path": "영상"})),
                _final_turn("여섯 폴더를 모두 확인했어요."),
            ]
            client = ScriptedClient(turns)
            outcome = run_tool_loop([{"role": "user", "content": "폴더들 확인해줘"}], reg, client)
            self.assertEqual(outcome.status, "final", outcome.text)
            self.assertEqual(outcome.rounds, 7)
            self.assertEqual(len(outcome.tool_calls), 6)
            self.assertTrue(all(t["ok"] for t in outcome.tool_calls))
            self.assertEqual(outcome.text, "여섯 폴더를 모두 확인했어요.")

    def test_eight_round_multistep_with_brain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for i in range(8):
                (tmp / "workspace" / f"step{i}").mkdir(parents=True)
            reg = _registry(tmp)
            turns = [
                _tool_turn(_call("list_directory", {"path": f"step{i}"})) for i in range(8)
            ] + [_final_turn("8단계 모두 끝냈어요.")]
            client = ScriptedClient(turns)
            brain = _brain(tmp, reg, client)
            reply = brain.chat("8개 폴더 확인해줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertEqual(len(reply.tool_calls), 8)
            self.assertTrue(all(t["ok"] for t in reply.tool_calls))
            self.assertEqual(len(client.calls), 9)


# ---------------------------------------------------------------------------
# 4. 12라운드 초과 + 단계 요약
# ---------------------------------------------------------------------------


class TestV1154MaxRoundsSummary(unittest.TestCase):
    def test_default_12_rounds_stop_with_completed_step_summary(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for d in ("게임", "프로그램", "문서", "사진"):
                (tmp / "workspace" / d).mkdir(parents=True)
            reg = _registry(tmp)
            turns = [
                _tool_turn(_call("list_directory", {"path": "게임"})),
                _tool_turn(_call("list_directory", {"path": "프로그램"})),
                _tool_turn(_call("list_directory", {"path": "문서"})),
                _tool_turn(_call("list_directory", {"path": "사진"})),
            ]
            # 나머지는 매번 다른 인자로 호출해 루프 가드 없이 12라운드 상한까지 간다.
            turns += [_tool_turn(_call("time.now", {"seq": i})) for i in range(8)]
            client = ScriptedClient(turns)
            outcome = run_tool_loop([{"role": "user", "content": "계속 해줘"}], reg, client)
            self.assertEqual(outcome.status, "max_rounds")
            self.assertEqual(outcome.stopped_reason, "max_rounds")
            self.assertEqual(outcome.rounds, 12)
            self.assertEqual(len(client.calls), 12)
            self.assertEqual(len(outcome.tool_calls), 12)
            self.assertIn("최대 12라운드 상한", outcome.text)
            self.assertIn("지금까지 12단계 완료", outcome.text)
            self.assertIn("1) list_directory 완료", outcome.text)
            self.assertIn("2) list_directory 완료", outcome.text)
            self.assertIn("8) time.now 완료", outcome.text)
            self.assertIn("외 4개", outcome.text)
            # 인자 값(seq) 같은 상세는 요약에 넣지 않는다.
            self.assertNotIn("seq", outcome.text)
            self.assertNotIn("게임", outcome.text)

    def test_summary_excludes_sensitive_arguments_and_caps_items(self) -> None:
        from aki_agent.tool_loop import format_progress_summary_ko

        trace = [
            {"tool": "file.read", "ok": True, "arguments": {"path": "***", "token": "***"}},
            {"tool": "shell.exec", "ok": False, "status": "approval_required", "approval_required": True},
            {"tool": "no.such.tool", "ok": False, "status": "not_found"},
        ] + [{"tool": f"tool{i}", "ok": True} for i in range(1, 10)]
        summary = format_progress_summary_ko(trace)
        self.assertIn("지금까지 10단계 완료", summary)
        self.assertIn("1) file.read 완료", summary)
        self.assertIn("8) tool7 완료", summary)
        self.assertIn("외 2개", summary)
        self.assertIn("실패 1건", summary)
        self.assertNotIn("token", summary)
        self.assertNotIn("***", summary)
        self.assertNotIn("shell.exec", summary)
        # 성공한 단계가 없으면 요약하지 않는다.
        self.assertEqual(format_progress_summary_ko([{"tool": "x", "ok": False}]), "")
        self.assertEqual(format_progress_summary_ko(None), "")

    def test_max_rounds_message_without_trace_stays_compatible(self) -> None:
        from aki_agent.tool_loop import format_max_rounds_ko

        text = format_max_rounds_ko(12)
        self.assertIn("최대 12라운드 상한", text)
        self.assertIn("안전하게 멈췄어요", text)
        self.assertNotIn("지금까지", text)


# ---------------------------------------------------------------------------
# 5. 동일 도구·인자 3연속 조기 중단
# ---------------------------------------------------------------------------


class TestV1154LoopDetection(unittest.TestCase):
    def test_three_identical_calls_stop_early_without_third_execution(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "workspace" / "notes").mkdir(parents=True)
            reg = _registry(tmp)
            client = ScriptedClient(
                [_tool_turn(_call("list_directory", {"path": "notes"})) for _ in range(5)]
            )
            outcome = run_tool_loop([{"role": "user", "content": "notes 보여줘"}], reg, client)
            self.assertEqual(outcome.status, "loop_detected")
            self.assertEqual(outcome.stopped_reason, "duplicate_call")
            self.assertEqual(outcome.rounds, 3)
            self.assertEqual(len(client.calls), 3)
            # 앞의 2번만 실제 실행, 3번째는 실행하지 않고 차단 기록
            self.assertEqual(len(outcome.tool_calls), 3)
            self.assertTrue(outcome.tool_calls[0]["ok"])
            self.assertTrue(outcome.tool_calls[1]["ok"])
            self.assertFalse(outcome.tool_calls[2]["ok"])
            self.assertEqual(outcome.tool_calls[2]["status"], "loop_detected")
            self.assertIn("'list_directory' 도구를 같은 인자로 3번 연속", outcome.text)
            self.assertIn("지금까지 2단계 완료", outcome.text)
            self.assertIn("1) list_directory 완료", outcome.text)

    def test_three_identical_failures_also_stop_early(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _registry(tmp)
            client = ScriptedClient([_tool_turn(_call("no.such.tool", {"x": 1})) for _ in range(5)])
            outcome = run_tool_loop([{"role": "user", "content": "x"}], reg, client)
            self.assertEqual(outcome.status, "loop_detected")
            self.assertEqual(outcome.rounds, 3)
            self.assertEqual(outcome.tool_calls[0]["status"], "not_found")
            self.assertEqual(outcome.tool_calls[2]["status"], "loop_detected")
            self.assertIn("'no.such.tool' 도구를 같은 인자로 3번 연속", outcome.text)
            self.assertNotIn("지금까지", outcome.text)

    def test_different_arguments_or_interleaved_tool_reset_streak(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for d in ("a", "b"):
                (tmp / "workspace" / d).mkdir(parents=True)
            reg = _registry(tmp)
            turns = [
                _tool_turn(_call("list_directory", {"path": "a"})),
                _tool_turn(_call("list_directory", {"path": "a"})),
                _tool_turn(_call("list_directory", {"path": "b"})),  # 다른 인자 → 초기화
                _tool_turn(_call("list_directory", {"path": "a"})),
                _tool_turn(_call("list_directory", {"path": "a"})),
                _final_turn("끝났어요."),
            ]
            client = ScriptedClient(turns)
            outcome = run_tool_loop([{"role": "user", "content": "x"}], reg, client)
            self.assertEqual(outcome.status, "final")
            self.assertEqual(outcome.rounds, 6)
            self.assertEqual(len(outcome.tool_calls), 5)

    def test_argument_key_order_is_normalized(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "workspace" / "x").mkdir(parents=True)
            reg = _registry(tmp)
            # list_directory는 알 수 없는 인자를 무시/거부할 수 있으므로 허용되는 키만 사용해
            # 키 순서가 달라도 같은 인자로 정규화되는지 확인한다.
            turns = [
                _tool_turn(_call("list_directory", {"path": "x", "max_entries": 10})),
                _tool_turn(_call("list_directory", {"max_entries": 10, "path": "x"})),
                _tool_turn(_call("list_directory", {"path": "x", "max_entries": 10})),
            ]
            client = ScriptedClient(turns)
            outcome = run_tool_loop([{"role": "user", "content": "x"}], reg, client)
            self.assertEqual(outcome.status, "loop_detected")
            self.assertEqual(outcome.rounds, 3)

    def test_brain_reports_loop_detected_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "workspace" / "notes").mkdir(parents=True)
            reg = _registry(tmp)
            client = ScriptedClient([_tool_turn(_call("list_directory", {"path": "notes"})) for _ in range(4)])
            brain = _brain(tmp, reg, client)
            reply = brain.chat("notes 목록 보여줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:loop_detected")
            self.assertIn("3번 연속", reply.text)


# ---------------------------------------------------------------------------
# 6. 특수 폴더 경로 + 한국어 전용 규칙 프롬프트
# ---------------------------------------------------------------------------


class TestV1154WindowsFolderAndKoreanPrompt(unittest.TestCase):
    def test_system_prompt_has_real_desktop_paths_and_korean_only_rule(self) -> None:
        from aki_agent.brain import build_system_prompt

        fake_home = Path(tempfile.gettempdir()) / "Users" / "seaba"
        prompt = build_system_prompt({"identity": {"name_ko": "아키"}}, home_dir=fake_home)
        self.assertIn("Windows 실제 폴더 경로 규칙", prompt)
        self.assertIn(f"바탕화면 = {fake_home / 'Desktop'}", prompt)
        self.assertIn(f"다운로드 = {fake_home / 'Downloads'}", prompt)
        self.assertIn(f"문서 = {fake_home / 'Documents'}", prompt)
        self.assertIn("아키 설치 폴더(`.`·상대경로)를 조회하지 말고", prompt)
        self.assertIn("Desktop", prompt)
        self.assertIn("항상 자연스러운 한국어로만 답변하세요", prompt)
        self.assertIn("중국어(간체/번체)나 영어로 답하지 마세요", prompt)

    def test_system_prompt_uses_userprofile_environment_dynamically(self) -> None:
        from aki_agent.brain import build_system_prompt

        fake_home = str(Path(tempfile.gettempdir()) / "Users" / "hayeon_pc")
        with mock.patch.dict(os.environ, {"USERPROFILE": fake_home}):
            prompt = build_system_prompt({})
        self.assertIn(f"바탕화면 = {Path(fake_home) / 'Desktop'}", prompt)
        self.assertIn(f"문서 = {Path(fake_home) / 'Documents'}", prompt)

    def test_brain_build_messages_includes_folder_rule(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _registry(tmp)
            brain = _brain(tmp, reg, ScriptedClient([]))
            fake_home = str(Path(tempfile.gettempdir()) / "Users" / "seaba")
            with mock.patch.dict(os.environ, {"USERPROFILE": fake_home}):
                messages = brain._build_messages("바탕화면에 있는 폴더 목록 알려줘")
            system_text = messages[0]["content"]
            self.assertIn(f"바탕화면 = {Path(fake_home) / 'Desktop'}", system_text)
            self.assertIn("한국어로만 답변하세요", system_text)

    def test_tool_loop_injects_guidance_when_system_prompt_lacks_it(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _registry(tmp)
            client = ScriptedClient([_final_turn("확인했어요.")])
            fake_home = str(Path(tempfile.gettempdir()) / "Users" / "seaba")
            with mock.patch.dict(os.environ, {"USERPROFILE": fake_home}):
                outcome = run_tool_loop(
                    [
                        {"role": "system", "content": "간단한 시스템 메시지"},
                        {"role": "user", "content": "바탕화면 보여줘"},
                    ],
                    reg,
                    client,
                )
            self.assertEqual(outcome.status, "final")
            sent_messages = client.calls[0][0]
            self.assertEqual(sent_messages[0]["role"], "system")
            self.assertEqual(sent_messages[0]["content"], "간단한 시스템 메시지")
            self.assertEqual(sent_messages[1]["role"], "system")
            guidance = sent_messages[1]["content"]
            self.assertIn("Windows 실제 폴더 경로 규칙", guidance)
            self.assertIn(f"바탕화면 = {Path(fake_home) / 'Desktop'}", guidance)
            self.assertIn("중국어(간체/번체)나 영어로 답하지 마세요", guidance)
            self.assertEqual(sent_messages[2]["role"], "user")

    def test_tool_loop_does_not_duplicate_guidance_when_present(self) -> None:
        from aki_agent.brain import build_system_prompt
        from aki_agent.tool_loop import run_tool_loop

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _registry(tmp)
            client = ScriptedClient([_final_turn("네.")])
            system_prompt = build_system_prompt({}, home_dir=tmp / "Users" / "seaba")
            run_tool_loop(
                [{"role": "system", "content": system_prompt}, {"role": "user", "content": "안녕"}],
                reg,
                client,
            )
            sent = client.calls[0][0]
            self.assertEqual(len(sent), 2)
            self.assertEqual(sent[0]["role"], "system")
            self.assertIn("Windows 실제 폴더 경로 규칙", sent[0]["content"])


# ---------------------------------------------------------------------------
# 7. cli.py ApprovalRunner shell_executor 연결
# ---------------------------------------------------------------------------


class TestV1154CliApprovalRunnerWiring(unittest.TestCase):
    def test_cli_remote_api_runner_gets_shell_executor_and_config(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "cli.py").read_text(encoding="utf-8")
        self.assertIn("from aki_agent.shell_tool import ShellExecutor", src)
        self.assertIn("shell_executor=_shell_executor", src)
        self.assertIn("ApprovalRunner(\n        approval_queue,\n        shell_executor=_shell_executor,\n        config=cfg,\n        base_dir=cfg.base_dir,\n    )", src)

    def test_runner_with_config_can_build_shell_executor_lazily(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.approval_runner import ApprovalRunner
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.15.4"})
            cfg = load_config(base_dir=root)
            runner = ApprovalRunner(
                ApprovalQueue(cfg.pending_actions_file),
                config=cfg,
                base_dir=cfg.base_dir,
            )
            executor = runner._ensure_shell()
            self.assertIsNotNone(executor)


if __name__ == "__main__":
    unittest.main()
