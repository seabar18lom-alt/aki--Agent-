"""aki-agent v1.8.0 테스트 — 파일 검색·읽기 + 안전한 CMD/PowerShell.

1. 버전/문서/예시 설정/스펙 계약(1.8.0) + v1.2.0 보이스 전용 회귀 없음
2. file.search: 이름/확장자/본문 검색, 무거운 폴더 스킵, 결과·스캔·시간 상한, ..·심볼릭 링크 탈출 차단, 민감 파일 차단/숨김
3. file.read: UTF-8/CP949 디코딩, start_line·줄/바이트 상한, 바이너리 거부, 민감 파일·루트 밖 거부
4. shell.read: 허용 조회 명령 실행, 화이트리스트 밖·체이닝/파이프/리다이렉션/$()/%VAR% 즉시 차단, 경로 인자 루트 검증
5. shell.exec: 자동 실행 0건(승인 대기), ApprovalQueue 승인 후 execute_approved 실행, 재앙급 명령 승인 후에도 차단,
   타임아웃·출력 절단·시크릿 환경변수 제거
6. tool_loop 종단(file.search → file.read → 한국어 답변, shell.exec → 승인 대기 안내) + TrayController 배선
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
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
        (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 모의 tool-call 클라이언트 (v1.7.0 테스트와 같은 방식)
# ---------------------------------------------------------------------------


class ScriptedClient:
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
                    {"id": c.call_id or c.name, "function": {"name": c.name, "arguments": c.arguments}}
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


def _raw_cfg(tmp: Path, **tools_overrides) -> dict:
    tools = {"disabled": [], "file_roots": [str(tmp)]}
    tools.update(tools_overrides)
    return {
        "brain": {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
        "file_access": {"enabled": True, "allowed_roots": ["workspace"], "max_list_entries": 50},
        "tools": tools,
    }


def _registry(tmp: Path, **tools_overrides):
    from aki_agent.tool_loop import build_assistant_tool_registry

    (tmp / "workspace").mkdir(parents=True, exist_ok=True)
    return build_assistant_tool_registry(
        _raw_cfg(tmp, **tools_overrides),
        base_dir=tmp,
        stats_provider=SimpleNamespace(get=lambda **_: {"cpu_percent": 1.0}),
        ollama_lister=lambda: {"models": []},
        switch_model=lambda model: {"ok": True, "model": model},
    )


def _brain(tmp: Path, registry, client=None, *, approval_queue=None):
    from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

    cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "tool_loop": {"enabled": True, "max_tool_rounds": 6, "provider": "ollama"},
    }
    mem = LocalMemory(tmp / "memory")
    tracker = DailyCostTracker(tmp / "api_usage.json", 0.5)
    return Brain(
        cfg,
        {"identity": {"name_ko": "아키"}},
        mem,
        tracker,
        tool_registry=registry,
        approval_queue=approval_queue,
        tool_loop_client=client,
    )


def _make_tree(tmp: Path) -> None:
    (tmp / "docs").mkdir(parents=True, exist_ok=True)
    (tmp / "docs" / "hello.txt").write_text("안녕하세요 첫 줄\n두 번째 줄 드래곤 keyword\n세 번째 줄\n", encoding="utf-8")
    (tmp / "docs" / "project_plan.txt").write_text(
        "드래곤 퍼즐 게임 아이디어\n출시일 2027년 3월\n포탈 퍼즐 요소 포함\n", encoding="utf-8"
    )
    (tmp / "docs" / "cp949.txt").write_bytes("한글 CP949 테스트\n둘째 줄\n".encode("cp949"))
    (tmp / "docs" / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00")
    (tmp / "docs" / "unknown.bin").write_bytes(b"\xff\xff\xff\xff")
    (tmp / "empty.txt").write_text("", encoding="utf-8")
    (tmp / "notes.md").write_text("# 메모\n드래곤 아이디어 메모\n", encoding="utf-8")
    for heavy in ("node_modules", ".git", "__pycache__", ".venv", "AppData"):
        d = tmp / heavy
        d.mkdir(parents=True, exist_ok=True)
        (d / "buried_dragon.txt").write_text("드래곤 keyword", encoding="utf-8")


def _make_sensitive(tmp: Path) -> list[Path]:
    names = [
        ".env",
        "id_rsa",
        "cert.pem",
        "bundle.pfx",
        "vault.kdbx",
        "credentials.json",
        "token.json",
        "client_secrets.json",
        "agent.json",
        "voice_profile.json",
        "pending_actions.json",
        "aki_memory.db",
    ]
    paths: list[Path] = []
    for name in names:
        p = tmp / name
        p.write_text("TOPSECRET_DRAGON", encoding="utf-8")
        paths.append(p)
    sdir = tmp / ".ssh"
    sdir.mkdir(exist_ok=True)
    (sdir / "note.txt").write_text("TOPSECRET_DRAGON", encoding="utf-8")
    paths.append(sdir / "note.txt")
    return paths


# ---------------------------------------------------------------------------
# 1. 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV180Contract(unittest.TestCase):
    def test_version_example_config_changelog_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.12.1")
        example = _example()
        self.assertEqual(example["version"], "1.12.1")
        tools = example["tools"]
        self.assertEqual(tools["file_roots"], [])
        self.assertTrue(tools["shell_enabled"])
        self.assertEqual(tools["shell_timeout_sec"], 15)

        changelog = PKG_ROOT / "CHANGELOG_v1.8.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in ("file.search", "file.read", "shell.read", "shell.exec", "보이스 전용", "민감"):
            self.assertIn(token, text)

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.file_tools", spec)
        self.assertIn("aki_agent.shell_tool", spec)

        # 새 모듈은 표준 라이브러리만 쓴다
        for mod in ("file_tools.py", "shell_tool.py"):
            src = (PKG_ROOT / "aki_agent" / mod).read_text(encoding="utf-8")
            for heavy in ("import requests", "import torch", "import numpy", "import PySide6"):
                self.assertNotIn(heavy, src)

    def test_readme_and_config_load(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.12.1", readme)
        self.assertIn("v1.8.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.8.0.md", readme)
        for token in ("file.search", "file.read", "shell.read", "shell.exec", "보이스 전용"):
            self.assertIn(token, readme)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.version, "1.12.1")
            self.assertEqual(cfg.tools.get("file_roots"), [])
            self.assertTrue(cfg.tools.get("shell_enabled"))
            self.assertEqual(cfg.tools.get("shell_timeout_sec"), 15)

            # 사용자 agent.json은 병합 로드로 새 키 기본값이 채워진다
            _copy_config_tree(root, agent_json={"version": "1.7.0", "tools": {"disabled": []}})
            cfg2 = load_config(base_dir=root)
            self.assertEqual(cfg2.tools.get("shell_enabled"), True)
            self.assertEqual(cfg2.tools.get("file_roots"), [])

    def test_config_validation_rejects_bad_tools_values(self) -> None:
        from aki_agent.config import ConfigError, load_config

        cases = [
            {"shell_enabled": "yes"},
            {"shell_timeout_sec": 0},
            {"shell_timeout_sec": 99},
            {"shell_timeout_sec": "fast"},
            {"file_roots": [""]},
            {"file_roots": 3},
        ]
        for tools in cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"tools": tools})
                with self.assertRaises(ConfigError, msg=str(tools)):
                    load_config(base_dir=root)
        # 정상 값은 통과
        for tools in (
            {"shell_enabled": False},
            {"shell_timeout_sec": 60},
            {"shell_timeout_sec": 1},
            {"file_roots": ["C:/Users/me/Documents", "D:/"]},
        ):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"tools": tools})
                cfg = load_config(base_dir=root)
                self.assertTrue(cfg.tools)

    def test_v120_voice_only_regression(self) -> None:
        import ast

        popup_src = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        tree = ast.parse(popup_src)
        first = tree.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            popup_lines = popup_src.splitlines(keepends=True)
            popup = "".join(popup_lines[first.end_lineno :])
        else:
            popup = popup_src
        tray = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        self.assertNotIn('QPushButton("대화창 열기")', popup)
        self.assertNotIn("self.chat_btn", popup)
        self.assertNotIn("open_chat_clicked", popup)
        self.assertIn("self.pin_btn = QPushButton", popup)
        for banned in ("chat_dlg = QDialog", "act_chat", "QTextEdit", "self.chat_btn"):
            self.assertNotIn(banned, tray)
        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("보이스 전용", readme)
        self.assertIn("v1.2.0 그대로 없습니다", readme)


# ---------------------------------------------------------------------------
# 2. file.search
# ---------------------------------------------------------------------------


class TestFileSearch(unittest.TestCase):
    def test_search_by_name_ext_content_and_and_semantics(self) -> None:
        from aki_agent.file_tools import SafeFileTools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp)

            r = ft.search(query="project")
            self.assertEqual(r["count"], 1)
            self.assertEqual(r["results"][0]["name"], "project_plan.txt")
            self.assertTrue(Path(r["results"][0]["path"]).is_absolute())

            r_ext = ft.search(ext=".md")
            self.assertEqual([x["name"] for x in r_ext["results"]], ["notes.md"])
            r_ext2 = ft.search(ext="md")
            self.assertEqual([x["name"] for x in r_ext2["results"]], ["notes.md"])

            r_content = ft.search(content="keyword")
            names = {x["name"] for x in r_content["results"]}
            self.assertEqual(names, {"hello.txt"})
            hits = r_content["results"][0]["hits"]
            self.assertEqual(hits[0]["line_no"], 2)
            self.assertIn("keyword", hits[0]["line"])

            # AND: 이름 + 본문 둘 다 만족
            r_and = ft.search(query="project", content="출시일")
            self.assertEqual(r_and["count"], 1)
            r_and_none = ft.search(query="hello", content="출시일")
            self.assertEqual(r_and_none["count"], 0)

            # 하위 폴더 path 지정
            r_path = ft.search(ext="txt", path="docs")
            self.assertEqual({x["name"] for x in r_path["results"]}, {"hello.txt", "project_plan.txt", "cp949.txt"})

            # 조건 없음 → 오류
            with self.assertRaises(ValueError):
                ft.search()

    def test_heavy_folders_skipped(self) -> None:
        from aki_agent.file_tools import SafeFileTools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp)
            r = ft.search(query="buried_dragon")
            self.assertEqual(r["count"], 0)
            self.assertGreaterEqual(r["skipped_dirs"], 5)
            r2 = ft.search(content="드래곤 keyword")
            self.assertNotIn("buried_dragon.txt", {x["name"] for x in r2["results"]})

    def test_result_limit_and_scan_limit_and_timeout(self) -> None:
        from aki_agent.file_tools import HARD_MAX_RESULTS, SafeFileTools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for i in range(8):
                (tmp / f"report_{i}.txt").write_text(f"내용 {i}", encoding="utf-8")
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp, )
            r = ft.search(query="report", max_results=3)
            self.assertEqual(r["count"], 3)
            self.assertTrue(r["truncated"])
            self.assertEqual(r["stopped_reason"], "max_results")

            # 상한 클램프(최대 100)
            r_big = ft.search(query="report", max_results=10_000)
            self.assertEqual(r_big["limit"], HARD_MAX_RESULTS)
            self.assertEqual(r_big["count"], 8)

            # 스캔 파일 수 상한
            ft_scan = SafeFileTools({"file_roots": [str(tmp)], "file_search_max_files": 2}, base_dir=tmp)
            r_scan = ft_scan.search(query="report")
            self.assertTrue(r_scan["truncated"])
            self.assertEqual(r_scan["stopped_reason"], "scan_limit")
            self.assertLessEqual(r_scan["scanned_files"], 2)

            # 시간 상한(주입 시계)
            ft_time = SafeFileTools({"file_roots": [str(tmp)], "file_search_timeout_sec": 1.0}, base_dir=tmp)
            calls = {"n": 0}

            def fake_monotonic():
                calls["n"] += 1
                return 0.0 if calls["n"] <= 2 else 100.0

            with mock.patch("aki_agent.file_tools.time.monotonic", side_effect=fake_monotonic):
                r_time = ft_time.search(query="report")
            self.assertTrue(r_time["truncated"])
            self.assertEqual(r_time["stopped_reason"], "timeout")
            self.assertEqual(r_time["count"], 0)

    def test_escape_root_and_symlink_blocked(self) -> None:
        from aki_agent.file_tools import FileToolError, SafeFileTools

        with tempfile.TemporaryDirectory() as td_root, tempfile.TemporaryDirectory() as td_out:
            tmp = Path(td_root)
            outside = Path(td_out)
            (tmp / "docs").mkdir()
            (tmp / "docs" / "ok.txt").write_text("안쪽 문서", encoding="utf-8")
            (outside / "outside.txt").write_text("비밀 외부 문서", encoding="utf-8")
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp)

            with self.assertRaises(FileToolError):
                ft.search(query="ok", path="../")
            with self.assertRaises(FileToolError):
                ft.search(query="ok", path=str(outside))
            with self.assertRaises(FileToolError):
                ft.read("../outside.txt")
            with self.assertRaises(FileToolError):
                ft.read(str(outside / "outside.txt"))

            # 루트 밖으로 향하는 심볼릭 링크
            link = tmp / "docs" / "escape_link.txt"
            dirlink = tmp / "escape_dir"
            try:
                os.symlink(outside / "outside.txt", link)
                os.symlink(outside, dirlink, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("심볼릭 링크를 만들 수 없는 환경")
            with self.assertRaises(FileToolError):
                ft.read("docs/escape_link.txt")
            with self.assertRaises(FileToolError):
                ft.read("escape_dir/outside.txt")
            r = ft.search(content="비밀 외부")
            self.assertEqual(r["count"], 0)
            # 심볼릭 링크 폴더는 따라가지 않는다
            r2 = ft.search(query="outside")
            self.assertEqual(r2["count"], 0)

            # 루트 안쪽을 가리키는 심볼릭 링크는 일반 파일처럼 읽힌다
            inner_link = tmp / "docs" / "inner_link.txt"
            os.symlink(tmp / "docs" / "ok.txt", inner_link)
            self.assertIn("안쪽 문서", ft.read("docs/inner_link.txt")["text"])

    def test_sensitive_files_blocked_and_hidden(self) -> None:
        from aki_agent.file_tools import FileToolError, SafeFileTools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            sensitive = _make_sensitive(tmp)
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp)

            # 본문으로도 찾을 수 없다
            r = ft.search(content="TOPSECRET_DRAGON")
            self.assertEqual(r["count"], 0, r["results"])

            # 확장자 검색 결과에도 민감 파일 이름이 나오지 않는다
            r_json = ft.search(ext="json")
            names = {x["name"] for x in r_json["results"]}
            self.assertEqual(names, set())
            r_all = ft.search(query="a")
            listed = {x["name"] for x in r_all["results"]}
            for secret_name in (".env", "id_rsa", "cert.pem", "credentials.json", "token.json", "agent.json", "aki_memory.db"):
                self.assertNotIn(secret_name, listed)

            for p in sensitive:
                rel = p.relative_to(tmp).as_posix()
                with self.assertRaises(FileToolError, msg=rel):
                    ft.read(rel)
                with self.assertRaises(FileToolError, msg=str(p)):
                    ft.read(str(p))


# ---------------------------------------------------------------------------
# 3. file.read
# ---------------------------------------------------------------------------


class TestFileRead(unittest.TestCase):
    def test_utf8_cp949_and_line_byte_limits(self) -> None:
        from aki_agent.file_tools import HARD_READ_MAX_BYTES, HARD_READ_MAX_LINES, SafeFileTools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp)

            r = ft.read("docs/hello.txt")
            self.assertEqual(r["lines_returned"], 3)
            self.assertIn("드래곤 keyword", r["text"])
            self.assertFalse(r["truncated"])
            self.assertIn(r["encoding"], ("utf-8-sig", "utf-8"))

            # CRLF 파일도 \n으로 정규화해 일관된 텍스트를 돌려준다(Windows CI 호환)
            crlf = tmp / "crlf.txt"
            crlf.write_bytes("첫 줄\r\n둘째 줄\r\n".encode("utf-8"))
            r_crlf = ft.read("crlf.txt")
            self.assertEqual(r_crlf["text"], "첫 줄\n둘째 줄\n")
            self.assertEqual(r_crlf["lines_returned"], 2)

            # CP949 폴백
            r_cp = ft.read("docs/cp949.txt")
            self.assertIn("한글 CP949 테스트", r_cp["text"])
            self.assertEqual(r_cp["encoding"], "cp949")
            self.assertEqual(r_cp["lines_returned"], 2)

            # 줄 범위
            r_lines = ft.read("docs/hello.txt", start_line=2, max_lines=1)
            self.assertEqual(r_lines["start_line"], 2)
            self.assertEqual(r_lines["end_line"], 2)
            self.assertEqual(r_lines["text"], "두 번째 줄 드래곤 keyword\n")
            self.assertTrue(r_lines["truncated"])
            self.assertEqual(r_lines["truncated_by"], "lines")

            # end_line 지원
            r_end = ft.read("docs/hello.txt", start_line=1, end_line=2)
            self.assertEqual(r_end["lines_returned"], 2)

            # 줄 상한 클램프
            r_clamp = ft.read("docs/hello.txt", max_lines=99_999)
            self.assertEqual(r_clamp["max_lines"], HARD_READ_MAX_LINES)

            # 바이트 상한
            big = tmp / "long_line.txt"
            big.write_text("A" * 500, encoding="utf-8")
            r_bytes = ft.read("long_line.txt", max_bytes=10)
            self.assertEqual(r_bytes["bytes_returned"], 10)
            self.assertTrue(r_bytes["truncated"])
            self.assertEqual(r_bytes["truncated_by"], "bytes")
            self.assertEqual(r_bytes["text"], "A" * 10)

            # 여러 줄에서 바이트 상한
            r_multi = ft.read("docs/hello.txt", max_bytes=30)
            self.assertTrue(r_multi["truncated"])
            self.assertEqual(r_multi["truncated_by"], "bytes")
            self.assertLessEqual(r_multi["bytes_returned"], 30)

            # 바이트 상한 클램프
            r_bclamp = ft.read("docs/hello.txt", max_bytes=10_000_000)
            self.assertEqual(r_bclamp["max_bytes"], HARD_READ_MAX_BYTES)

            # 빈 파일
            r_empty = ft.read("empty.txt")
            self.assertEqual(r_empty["text"], "")
            self.assertEqual(r_empty["lines_returned"], 0)

            # 없는 파일
            with self.assertRaises(FileNotFoundError):
                ft.read("docs/nope.txt")

            # 폴더
            with self.assertRaises(IsADirectoryError):
                ft.read("docs")

            # 빈 경로
            with self.assertRaises(PermissionError):
                ft.read("")

    def test_binary_and_unknown_encoding_rejected(self) -> None:
        from aki_agent.file_tools import FileToolError, SafeFileTools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            (tmp / "program.exe").write_bytes(b"MZ\x00\x00")
            (tmp / "nul_in_text.txt").write_bytes(b"hello\x00world")
            ft = SafeFileTools({"file_roots": [str(tmp)]}, base_dir=tmp)

            with self.assertRaises(FileToolError) as cm:
                ft.read("docs/image.png")
            self.assertIn("바이너리", str(cm.exception))
            with self.assertRaises(FileToolError):
                ft.read("program.exe")
            with self.assertRaises(FileToolError) as cm2:
                ft.read("nul_in_text.txt")
            self.assertIn("바이너리", str(cm2.exception))
            with self.assertRaises(FileToolError):
                ft.read("docs/unknown.bin")


# ---------------------------------------------------------------------------
# 4. shell.read
# ---------------------------------------------------------------------------


class TestShellRead(unittest.TestCase):
    def _executor(self, tmp: Path):
        from aki_agent.shell_tool import ShellExecutor

        return ShellExecutor({"file_roots": [str(tmp)]}, base_dir=tmp)

    def test_allowed_commands_execute(self) -> None:
        from aki_agent.approval import ApprovalQueue  # noqa: F401 - 규칙 확인용
        from aki_agent.shell_tool import ShellExecutor
        from aki_agent.tool_registry import ToolRegistry
        from aki_agent.shell_tool import register_shell_tools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "docs").mkdir()
            (tmp / "docs" / "note.txt").write_text("메모 내용\n", encoding="utf-8")
            ex = self._executor(tmp)
            reg = ToolRegistry()
            register_shell_tools(reg, ex)

            r = reg.invoke("shell.read", {"command": "echo hello-aki"})
            self.assertTrue(r.ok, r.error)
            self.assertEqual(r.status, "executed")
            self.assertFalse(r.approval_required)
            self.assertEqual(r.output["returncode"], 0)
            self.assertIn("hello-aki", r.output["output"])

            # 허용 루트 안의 파일 읽기(cat/type/Get-Content)
            if os.name == "nt":
                r_file = reg.invoke("shell.read", {"command": "type docs\\note.txt"})
            else:
                r_file = reg.invoke("shell.read", {"command": "cat docs/note.txt"})
            self.assertTrue(r_file.ok, r_file.error)
            self.assertIn("메모 내용", r_file.output["output"])

            # 목록 조회(허용 루트 인자)
            list_cmd = "dir" if os.name == "nt" else "ls"
            r_ls = reg.invoke("shell.read", {"command": f"{list_cmd} docs"})
            self.assertTrue(r_ls.ok, r_ls.error)
            self.assertIn("note.txt", r_ls.output["output"])

            # python --version (설치돼 있을 때)
            py = "python" if shutil.which("python") else ("python3" if shutil.which("python3") else "")
            if py:
                r_py = reg.invoke("shell.read", {"command": f"{py} --version"})
                self.assertTrue(r_py.ok, r_py.error)
                self.assertIn("Python", r_py.output["output"])

            # git --version (설치돼 있을 때)
            if shutil.which("git"):
                r_git = reg.invoke("shell.read", {"command": "git --version"})
                self.assertTrue(r_git.ok, r_git.error)
                self.assertIn("git version", r_git.output["output"].lower())

    def test_whitelist_and_injection_blocked(self) -> None:
        from aki_agent.shell_tool import ShellBlockedError, ShellExecutor

        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as out_td:
            tmp = Path(td)
            outside = Path(out_td)
            (tmp / "docs").mkdir()
            (tmp / "docs" / "note.txt").write_text("안쪽", encoding="utf-8")
            (tmp / ".env").write_text("SECRET=1", encoding="utf-8")
            (outside / "outside.txt").write_text("바깥", encoding="utf-8")
            ex = ShellExecutor({"file_roots": [str(tmp)]}, base_dir=tmp)

            # 화이트리스트 밖 명령
            for bad in (
                "rm -rf docs",
                "del docs\\note.txt",
                "curl http://example.com",
                "wget http://example.com/x",
                "powershell -Command Get-Process",
                "cmd /c dir",
                "python -c print(1)",
                "python3 -m http.server",
                "git branch newbranch",
                "git branch -D main",
                "git log --output=x.txt",
                "git push",
                "git remote add origin x",
                "ollama run llama3",
                "ollama pull llama3",
            ):
                with self.assertRaises(ShellBlockedError, msg=bad):
                    ex.validate_read_command(bad)

            # 체이닝·파이프·리다이렉션·명령 치환·환경변수 확장
            for bad in (
                "echo hi; whoami",
                "echo hi && whoami",
                "echo hi || whoami",
                "echo hi | whoami",
                "echo hi > out.txt",
                "echo hi < in.txt",
                "echo hi & whoami",
                "echo `whoami`",
                "echo $(whoami)",
                "echo ${HOME}",
                "echo %COMSPEC%",
                "echo !PATH!",
                "echo hi\nwhoami",
                "echo hi\rmwhoami",
                "echo hi\x00",
                "echo (whoami)",
                "echo {whoami}",
                "echo hi ^& whoami",
                "echo " + "A" * 2500,
            ):
                with self.assertRaises(ShellBlockedError, msg=repr(bad)):
                    ex.validate_read_command(bad)

            # 경로 인자: .. / 루트 밖 / 민감 파일 차단
            bad_paths = [
                "ls ..",
                f"ls {outside}",
                "ls ../",
                "ls .env",
                "type .env",
                "cat .env",
                "Get-Content .env",
                "Get-Content docs/note.txt -Wait",
                "Get-Content docs/note.txt -Path C:\\Windows\\win.ini",
                "cat /etc/passwd",
                f"ls {outside / 'outside.txt'}",
            ]
            for bad in bad_paths:
                with self.assertRaises((ShellBlockedError, FileNotFoundError), msg=bad):
                    ex.validate_read_command(bad)

            # 허용되는 경로 인자는 절대경로로 정규화된다
            argv = ex.validate_read_command("ls docs")
            self.assertEqual(argv[0], "ls")
            self.assertEqual(Path(argv[1]).resolve(), (tmp / "docs").resolve())

            # Windows 조회 명령도 검증 통과(실행은 OS에 따라)
            for ok_cmd in (
                "Get-ChildItem",
                "Get-Process",
                "Get-Service",
                "dir",
                "ipconfig",
                "systeminfo",
                "tasklist",
                "nvidia-smi",
                "ollama list",
                "ollama ps",
                "git status",
                "git log --oneline -5",
                "git branch -a",
                "git remote -v",
                "whoami",
            ):
                argv = ex.validate_read_command(ok_cmd)
                self.assertTrue(argv, ok_cmd)

            argv_gc = ex.validate_read_command("Get-Content docs/note.txt")
            self.assertEqual(Path(argv_gc[1]).resolve(), (tmp / "docs" / "note.txt").resolve())

            # 실행 자체도 오류 결과로 돌아온다(자동 허용 도구지만 차단)
            from aki_agent.tool_registry import ToolRegistry
            from aki_agent.shell_tool import register_shell_tools

            reg = ToolRegistry()
            register_shell_tools(reg, ex)
            r = reg.invoke("shell.read", {"command": "echo hi; whoami"})
            self.assertFalse(r.ok)
            self.assertEqual(r.status, "error")
            self.assertIn("차단", r.error)


# ---------------------------------------------------------------------------
# 5. shell.exec
# ---------------------------------------------------------------------------


class TestShellExec(unittest.TestCase):
    def _executor(self, tmp: Path, **cfg):
        from aki_agent.shell_tool import ShellExecutor

        base = {"file_roots": [str(tmp)]}
        base.update(cfg)
        return ShellExecutor(base, base_dir=tmp)

    def test_approval_gate_zero_auto_execution_then_execute_approved(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.tool_registry import ToolRegistry
        from aki_agent.shell_tool import register_shell_tools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ex = self._executor(tmp)
            reg = ToolRegistry()
            register_shell_tools(reg, ex)
            queue = ApprovalQueue(tmp / "pending_actions.json")

            with mock.patch("aki_agent.shell_tool.subprocess.Popen") as popen:
                res = reg.invoke("shell.exec", {"command": "echo should-not-run"}, approval_queue=queue)
                popen.assert_not_called()
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "approval_required")
            self.assertTrue(res.approval_required)
            self.assertTrue(res.approval_id)
            self.assertIn("승인", res.error)
            self.assertIn("shell.exec", res.approval_summary)
            self.assertIn("승인", res.approval_summary)

            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            action = pending[0]
            self.assertEqual(action.action_type, "tool_call")
            self.assertEqual(action.payload["tool"], "shell.exec")
            self.assertEqual(action.payload["args"]["command"], "echo should-not-run")

            # 승인 전에는 실행할 수 없다
            with self.assertRaises(Exception):
                ex.execute_approved(queue, action.action_id)

            # 승인 후 execute_approved로만 실행
            queue.approve(action.action_id, note="테스트 승인")
            updated = ex.execute_approved(queue, action.action_id)
            self.assertEqual(updated.status, "executed")
            self.assertEqual(updated.execution_result["returncode"], 0)
            self.assertIn("should-not-run", updated.execution_result["output"])
            self.assertEqual(queue.get(action.action_id).status, "executed")
            self.assertEqual(queue.list_actions(status="pending"), [])

            # 승인 항목이 shell.exec가 아니면 거부
            other = queue.enqueue("tool_call", "다른 도구", {"tool": "memory.forget", "args": {}})
            queue.approve(other.action_id)
            with self.assertRaises(PermissionError):
                ex.execute_approved(queue, other.action_id)

    def test_approval_queue_required_even_without_queue_and_no_auto(self) -> None:
        from aki_agent.tool_registry import ToolRegistry
        from aki_agent.shell_tool import register_shell_tools

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ex = self._executor(tmp)
            reg = ToolRegistry()
            register_shell_tools(reg, ex)
            with mock.patch("aki_agent.shell_tool.subprocess.Popen") as popen:
                res = reg.invoke("shell.exec", {"command": "echo no-queue"})
                popen.assert_not_called()
            self.assertEqual(res.status, "approval_required")
            self.assertTrue(res.approval_required)
            self.assertEqual(res.approval_id, "")  # 큐가 없으면 번호 없이 승인 안내

    def test_catastrophic_commands_blocked_even_after_approval(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.shell_tool import ShellBlockedError, detect_catastrophic, register_shell_tools
        from aki_agent.tool_registry import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ex = self._executor(tmp)
            reg = ToolRegistry()
            register_shell_tools(reg, ex)
            queue = ApprovalQueue(tmp / "pending_actions.json")

            catastrophic = [
                "format C:",
                "diskpart",
                "bcdedit",
                "del /s /q C:\\Users",
                "erase /s /q *.txt",
                "rmdir /s /q C:\\Temp\\x",
                "rd /s /q C:\\Temp\\x",
                "Remove-Item -Recurse -Force C:\\Users\\me",
                "Remove-Item C:\\Users\\me -Force -Recurse",
                "rm -rf /",
                "reg delete HKCU\\Software\\Test",
                "cipher /w:C:\\",
                "shutdown /s /t 0",
                "mkfs.ext4 /dev/sda1",
                "dd if=/dev/zero of=/dev/sda",
            ]
            for cmd in catastrophic:
                self.assertTrue(detect_catastrophic(cmd), cmd)
                with self.assertRaises(ShellBlockedError, msg=cmd):
                    ex.run_exec(cmd)

            # 승인까지 받아도 실행 직전 재검사에서 거부되고 상태는 executed가 아니다
            res = reg.invoke("shell.exec", {"command": "del /s /q C:\\Users"}, approval_queue=queue)
            self.assertEqual(res.status, "approval_required")
            queue.approve(res.approval_id)
            with mock.patch("aki_agent.shell_tool.subprocess.Popen") as popen:
                with self.assertRaises(ShellBlockedError):
                    ex.execute_approved(queue, res.approval_id)
                popen.assert_not_called()
            self.assertNotEqual(queue.get(res.approval_id).status, "executed")

            # registry.run_approved 경로도 핸들러 내부 재검사로 거부
            r = reg.run_approved("shell.exec", {"command": "format C:"}, approval_id=res.approval_id)
            self.assertFalse(r.ok)
            self.assertIn("재앙급", r.error)

            # 안전한 일반 명령은 재앙급으로 오인하지 않는다
            for safe in ("echo hello", "git log --format=%h", "python --version", "dir C:\\Users\\me\\docs"):
                self.assertEqual(detect_catastrophic(safe), "", safe)

    def test_timeout_output_truncation_and_secret_env_scrubbing(self) -> None:
        from aki_agent.shell_tool import ShellBlockedError, ShellExecutor, scrubbed_env

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ex = self._executor(tmp, shell_timeout_sec=1)
            self.assertEqual(ex.timeout_s, 1.0)

            # 타임아웃(1초)
            sleep_cmd = f'"{sys.executable}" -c "import time; time.sleep(5)"'
            started = time.perf_counter()
            with self.assertRaises(TimeoutError) as cm:
                ex.run_exec(sleep_cmd, timeout_s=1)
            self.assertLess(time.perf_counter() - started, 4.5)
            self.assertIn("시간 초과", str(cm.exception))

            # 출력 절단
            ex_small = self._executor(tmp, shell_max_output_chars=256)
            self.assertEqual(ex_small.max_output_chars, 256)
            print_cmd = f'"{sys.executable}" -c "print(\'A\' * 2000)"'
            r = ex_small.run_exec(print_cmd)
            self.assertTrue(r["truncated"])
            self.assertIn("출력 생략", r["output"])
            self.assertLess(len(r["output"]), 400)

            # 시크릿 환경변수 제거
            env = scrubbed_env(
                {
                    "PATH": "/usr/bin",
                    "GEMINI_API_KEY": "abc",
                    "GITHUB_TOKEN": "ghp_xxx",
                    "MY_PASSWORD": "pw",
                    "AWS_SECRET_ACCESS_KEY": "aws-secret",
                    "SSH_AUTH_SOCK": "/tmp/sock",
                    "LEAKY_VALUE": "ghp_leakedvalue",
                    "NORMAL_TEXT": "visible",
                }
            )
            self.assertIn("PATH", env)
            self.assertEqual(env["NORMAL_TEXT"], "visible")
            for removed in ("GEMINI_API_KEY", "GITHUB_TOKEN", "MY_PASSWORD", "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK", "LEAKY_VALUE"):
                self.assertNotIn(removed, env)

            fake_env = dict(os.environ)
            fake_env.update(
                {
                    "AKI_TEST_API_KEY": "supersecret",
                    "GITHUB_TOKEN": "ghp_xxxx",
                    "MY_PASSWORD": "pw",
                    "NORMAL_TEXT": "visible-aki",
                }
            )
            with mock.patch.dict(os.environ, fake_env, clear=True):
                show_cmd = (
                    f'"{sys.executable}" -c "import os; print('
                    f'os.environ.get(\'AKI_TEST_API_KEY\'), os.environ.get(\'GITHUB_TOKEN\'), '
                    f'os.environ.get(\'MY_PASSWORD\'), os.environ.get(\'NORMAL_TEXT\'))"'
                )
                out = ex.run_exec(show_cmd)
            self.assertEqual(out["returncode"], 0, out["output"])
            self.assertIn("None None None visible-aki", out["output"])
            self.assertNotIn("supersecret", out["output"])
            self.assertNotIn("ghp_xxxx", out["output"])

            # shell_enabled=false → 실행 거부
            ex_off = self._executor(tmp, shell_enabled=False)
            with self.assertRaises(ShellBlockedError):
                ex_off.run_exec("echo hi")
            with self.assertRaises(ShellBlockedError):
                ex_off.run_read("echo hi")

            # timeout 상한 클램프(최대 60초)
            ex_big = self._executor(tmp, shell_timeout_sec=999)
            self.assertEqual(ex_big.timeout_s, 60.0)
            ex_small_t = self._executor(tmp, shell_timeout_sec=0.01)
            self.assertEqual(ex_small_t.timeout_s, 1.0)

    def test_shell_enabled_false_not_registered(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            reg = _registry(tmp, shell_enabled=False)
            names = reg.names()
            self.assertIn("file.search", names)
            self.assertIn("file.read", names)
            self.assertNotIn("shell.read", names)
            self.assertNotIn("shell.exec", names)


# ---------------------------------------------------------------------------
# 6. 레지스트리 배선 · tool_loop 종단 · TrayController
# ---------------------------------------------------------------------------


class TestV180RegistryAndLoop(unittest.TestCase):
    def test_registry_registers_tools_with_risk_levels_and_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            reg = _registry(tmp)
            names = reg.names()
            for expected in ("file.search", "file.read", "shell.read", "shell.exec", "list_directory", "time.now"):
                self.assertIn(expected, names)
            self.assertEqual(reg.get("file.search").risk_level, "read_only")
            self.assertEqual(reg.get("file.read").risk_level, "read_only")
            self.assertEqual(reg.get("shell.read").risk_level, "read_only")
            self.assertEqual(reg.get("shell.exec").risk_level, "high_risk")
            self.assertTrue(reg.get("shell.exec").requires_approval)

            schemas = {s["function"]["name"]: s["function"] for s in reg.tool_schemas()}
            self.assertIn("command", schemas["shell.read"]["parameters"]["properties"])
            self.assertEqual(schemas["shell.read"]["parameters"]["required"], ["command"])
            self.assertEqual(schemas["shell.exec"]["parameters"]["required"], ["command"])
            self.assertEqual(schemas["file.read"]["parameters"]["required"], ["path"])

            # 파일 도구 실제 호출(자동 허용)
            r = reg.invoke("file.search", {"query": "project"})
            self.assertTrue(r.ok, r.error)
            self.assertEqual(r.output["count"], 1)
            r2 = reg.invoke("file.read", {"path": "docs/project_plan.txt", "max_lines": 2})
            self.assertTrue(r2.ok, r2.error)
            self.assertIn("드래곤 퍼즐", r2.output["text"])

            # tools.disabled로 끌 수 있다
            reg2 = _registry(tmp, disabled=["file.search", "shell.exec"])
            self.assertNotIn("file.search", reg2.names(include_disabled=False))
            self.assertNotIn("shell.exec", [s["function"]["name"] for s in reg2.tool_schemas()])
            self.assertEqual(reg2.invoke("file.search", {"query": "x"}).status, "disabled")

    def test_tool_loop_file_search_read_end_to_end_korean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            reg = _registry(tmp)
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("file.search", {"query": "project"}, call_id="f1")),
                    _tool_turn(
                        _call_request(
                            "file.read", {"path": "docs/project_plan.txt", "max_lines": 5}, call_id="f2"
                        )
                    ),
                    _final_turn("project_plan.txt를 찾아 읽었어요. 출시일은 2027년 3월이고 포탈 퍼즐 요소가 들어 있어요."),
                ]
            )
            brain = _brain(tmp, reg, client)
            reply = brain.chat("내 문서에서 project 관련 파일 찾아서 내용 알려줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertIn("2027년 3월", reply.text)
            self.assertEqual([t["tool"] for t in reply.tool_calls], ["file.search", "file.read"])
            self.assertTrue(all(t["ok"] for t in reply.tool_calls))

            first_msgs, first_tools = client.calls[0]
            tool_names = {t["function"]["name"] for t in first_tools}
            for expected in ("file.search", "file.read", "shell.read", "shell.exec"):
                self.assertIn(expected, tool_names)
            # 두 번째 호출에 file.search 결과가 먹여졌다
            second_msgs, _ = client.calls[1]
            tool_msgs = [m for m in second_msgs if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 1)
            self.assertIn("project_plan.txt", tool_msgs[0]["content"])
            # 세 번째 호출에 file.read 본문이 먹여졌다
            third_msgs, _ = client.calls[2]
            self.assertIn("드래곤 퍼즐 게임 아이디어", third_msgs[-1]["content"])

    def test_tool_loop_shell_read_end_to_end_korean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            reg = _registry(tmp)
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("shell.read", {"command": "echo loop-read-ok"}, call_id="s1")),
                    _final_turn("echo 명령 결과는 loop-read-ok 였어요."),
                ]
            )
            brain = _brain(tmp, reg, client)
            reply = brain.chat("echo loop-read-ok 실행해줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual([t["tool"] for t in reply.tool_calls], ["shell.read"])
            self.assertTrue(reply.tool_calls[0]["ok"])
            second_msgs, _ = client.calls[1]
            self.assertIn("loop-read-ok", second_msgs[-1]["content"])

    def test_tool_loop_shell_exec_stops_with_approval_and_korean_message(self) -> None:
        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _make_tree(tmp)
            reg = _registry(tmp)
            queue = ApprovalQueue(tmp / "pending_actions.json")
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("shell.exec", {"command": "echo loop-exec"}, call_id="e1")),
                ]
            )
            brain = _brain(tmp, reg, client, approval_queue=queue)
            with mock.patch("aki_agent.shell_tool.subprocess.Popen") as popen:
                reply = brain.chat("echo loop-exec 실행해줘")
                popen.assert_not_called()
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:approval_required")
            self.assertTrue(reply.approval_required)
            self.assertTrue(reply.approval_id)
            self.assertIn("승인", reply.text)
            self.assertIn(reply.approval_id, reply.text)
            self.assertIn("'shell.exec'", reply.text)

            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_id, reply.approval_id)
            self.assertEqual(pending[0].payload["tool"], "shell.exec")
            self.assertEqual(pending[0].payload["args"]["command"], "echo loop-exec")
            # LLM은 승인 대기에서 한 번만 호출되고 멈춘다
            self.assertEqual(len(client.calls), 1)

    def test_tray_controller_wires_file_and_shell_tools(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            (root / "workspace").mkdir()
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            brain = ctrl._default_brain(cfg)
            self.assertIsNotNone(brain._tool_registry)
            names = brain._tool_registry.names()
            for expected in (
                "file.search",
                "file.read",
                "shell.read",
                "shell.exec",
                "list_directory",
                "memory.save",
                "reminder.add",
            ):
                self.assertIn(expected, names)
            # file_roots가 비어 있으면 기본 허용 루트는 사용자 홈(Path.home())이다
            handler = brain._tool_registry.get("file.search").handler
            self.assertIn(Path.home().resolve(), [p.resolve() for p in handler.__self__.roots])


if __name__ == "__main__":
    unittest.main()
