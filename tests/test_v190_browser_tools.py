"""aki-agent v1.11.0 테스트 — Playwright 브라우저 자동화 도구(browser.*).

1. 버전/문서/예시 설정/스펙 계약(1.11.0) + v1.2.0 보이스 전용 회귀 없음 + requirements.txt에 playwright 없음
2. URL 스킴 차단(file:/javascript:/data:/ftp:) · SSRF(로컬·사설·메타데이터 IP) · DNS 해석 결과(하나라도 비공개면 거부, 실패 폐쇄)
3. 리다이렉트 SSRF 재검증(SafeRedirectHandler 매 hop 검사 + 폴백 드라이버 경유 + FakeBrowserDriver redirects 검증)
4. StdlibReadOnlyDriver: HTML 제목·본문·링크 추출, 원문 16KB·텍스트 8000자·링크 50개 상한, 비텍스트 응답,
   Playwright 미설치 드라이버 선택 + click/type/screenshot playwright_required 안내
5. FakeBrowserDriver: open → extract → links → screenshot(outputs/browser/) + AppearanceBridge working → idle
6. browser.click/browser.type 자동 실행 0건(approval_required) + 승인 후 execute_approved 실행 + 승인 전/다른 도구 항목 거부
7. browser.type 비밀번호·민감 필드는 승인 후에도 무조건 차단
8. PlaywrightBrowserDriver: 지연 import 안내 · route 가드 SSRF · 전용 워커 스레드 + 안전한 close
9. tool_loop 종단(LLM이 browser.open → browser.extract 호출 후 한국어 요약 답변), TrayController 자동 배선
"""

from __future__ import annotations

import json
import socket
import tempfile
import unittest
import urllib.request
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PKG_ROOT = Path(__file__).resolve().parent.parent

PUBLIC_IP = "93.184.216.34"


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


def _resolver(mapping: dict | None = None, *, default_public: bool = True):
    """네트워크 없이 DNS 결과를 흉내 내는 주입용 resolver."""
    table = dict(mapping or {})
    calls: list[tuple[str, int]] = []

    def _resolve(host: str, port: int) -> list[str]:
        calls.append((host, int(port)))
        if host in table:
            val = table[host]
            if isinstance(val, BaseException):
                raise val
            return list(val)
        if default_public:
            return [PUBLIC_IP]
        raise socket.gaierror(f"unknown host: {host}")

    _resolve.calls = calls  # type: ignore[attr-defined]
    return _resolve


def _guard(mapping: dict | None = None, **kwargs):
    from aki_agent.browser_tools import UrlGuard

    return UrlGuard(resolver=_resolver(mapping, **kwargs))


# ---------------------------------------------------------------------------
# 모의 tool-call 클라이언트 (v1.8.0 테스트와 같은 방식)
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
    tools = {
        "disabled": [],
        "file_roots": [str(tmp)],
        "browser_enabled": True,
        "browser_headless": True,
        "browser_timeout_sec": 20,
    }
    tools.update(tools_overrides)
    return {
        "brain": {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
        "file_access": {"enabled": True, "allowed_roots": ["workspace"], "max_list_entries": 50},
        "tools": tools,
    }


def _fake_driver(**overrides):
    from aki_agent.browser_tools import FakeBrowserDriver

    pages = {
        "https://example.com/": {
            "title": "예제 페이지",
            "status": 200,
            "text": "안녕하세요 예제 본문입니다. 두 번째 문장도 있어요.",
            "links": [
                {"text": "다음", "url": "https://example.com/next"},
                {"text": "소개", "url": "https://example.com/about"},
                {"text": "도움말", "url": "https://example.com/help"},
            ],
        }
    }
    fields = {
        "#pw": {"tag": "input", "type": "password", "name": "user_password", "id": "pw"},
        "#card": {"tag": "input", "type": "text", "name": "card_number", "placeholder": "카드번호"},
        "#otp": {"tag": "input", "type": "text", "name": "code", "placeholder": "인증번호 6자리"},
        "#rrn": {"tag": "input", "type": "text", "name": "jumin", "label": "주민번호"},
        "#search": {"tag": "input", "type": "text", "name": "q", "placeholder": "검색어"},
        "#email": {"tag": "input", "type": "email", "name": "email", "placeholder": "이메일"},
    }
    pages.update(overrides.pop("pages", {}))
    fields.update(overrides.pop("fields", {}))
    return FakeBrowserDriver(pages=pages, fields=fields, **overrides)


def _controller(tmp: Path, driver=None, **kwargs):
    from aki_agent.browser_tools import BrowserController

    return BrowserController(
        driver if driver is not None else _fake_driver(),
        base_dir=tmp,
        guard=kwargs.pop("guard", _guard()),
        **kwargs,
    )


def _registered_registry(controller):
    from aki_agent.browser_tools import register_browser_tools
    from aki_agent.tool_registry import ToolRegistry

    reg = ToolRegistry()
    register_browser_tools(reg, controller)
    return reg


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


# ---------------------------------------------------------------------------
# 1. 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV190Contract(unittest.TestCase):
    def test_version_example_config_changelog_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.16.0")
        example = _example()
        self.assertEqual(example["version"], "1.16.0")
        tools = example["tools"]
        self.assertTrue(tools["browser_enabled"])
        self.assertTrue(tools["browser_headless"])
        self.assertEqual(tools["browser_timeout_sec"], 20)

        changelog = PKG_ROOT / "CHANGELOG_v1.9.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "browser.open",
            "browser.extract",
            "browser.links",
            "browser.screenshot",
            "browser.click",
            "browser.type",
            "Playwright",
            "SSRF",
            "민감",
            "보이스 전용",
        ):
            self.assertIn(token, text)

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.browser_tools", spec)

        # playwright는 requirements.txt에 필수가 아니다(선택적 어댑터)
        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        active_lines = [ln.strip() for ln in req.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        self.assertFalse(any("playwright" in ln.lower() for ln in active_lines), active_lines)

        src = (PKG_ROOT / "aki_agent" / "browser_tools.py").read_text(encoding="utf-8")
        for heavy in ("import requests", "import torch", "import numpy", "import PySide6"):
            self.assertNotIn(heavy, src)
        # playwright는 최상위 import가 아니라 importlib 지연 import여야 한다
        top_level = [
            ln.strip()
            for ln in src.splitlines()
            if not ln.startswith((" ", "\t"))
        ]
        self.assertFalse(any(ln.startswith(("import playwright", "from playwright")) for ln in top_level))
        self.assertIn('import_module("playwright.sync_api")', src)

    def test_readme_and_config_load(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.16.0", readme)
        self.assertIn("v1.11.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.9.0.md", readme)
        for token in (
            "browser.open",
            "browser.extract",
            "browser.links",
            "browser.screenshot",
            "browser.click",
            "browser.type",
            "Playwright",
            "보이스 전용",
        ):
            self.assertIn(token, readme)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.version, "1.16.0")
            self.assertEqual(cfg.tools.get("browser_enabled"), True)
            self.assertEqual(cfg.tools.get("browser_headless"), True)
            self.assertEqual(cfg.tools.get("browser_timeout_sec"), 20)

            # 기존 사용자 agent.json(새 키 없음)도 병합 로드로 기본값이 채워진다
            _copy_config_tree(root, agent_json={"version": "1.8.0", "tools": {"disabled": []}})
            cfg2 = load_config(base_dir=root)
            self.assertEqual(cfg2.tools.get("browser_enabled"), True)
            self.assertEqual(cfg2.tools.get("browser_headless"), True)
            self.assertEqual(cfg2.tools.get("browser_timeout_sec"), 20)

    def test_config_validation_rejects_bad_browser_values(self) -> None:
        from aki_agent.config import ConfigError, load_config

        bad_cases = [
            {"browser_enabled": "yes"},
            {"browser_enabled": 1},
            {"browser_headless": "no"},
            {"browser_timeout_sec": 0},
            {"browser_timeout_sec": 121},
            {"browser_timeout_sec": "fast"},
            {"browser_timeout_sec": True},
        ]
        for tools in bad_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"tools": tools})
                with self.assertRaises(ConfigError, msg=str(tools)):
                    load_config(base_dir=root)

        good_cases = [
            {"browser_enabled": False},
            {"browser_headless": False},
            {"browser_timeout_sec": 1},
            {"browser_timeout_sec": 120},
            {"browser_timeout_sec": 25.5},
        ]
        for tools in good_cases:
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
        browser_src = (PKG_ROOT / "aki_agent" / "browser_tools.py").read_text(encoding="utf-8")
        for banned in ("QTextEdit", "QPlainTextEdit", "chat_dlg", "대화창 열기", "QDialog"):
            self.assertNotIn(banned, browser_src, banned)
        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("보이스 전용", readme)
        self.assertIn("v1.2.0 그대로 없습니다", readme)


# ---------------------------------------------------------------------------
# 2. URL 스킴 · SSRF · DNS 가드
# ---------------------------------------------------------------------------


class TestUrlGuard(unittest.TestCase):
    def _assert_blocked(self, url: str, mapping: dict | None = None, *, contains: str = "") -> None:
        from aki_agent.browser_tools import BrowserSecurityError

        guard = _guard(mapping)
        with self.assertRaises(BrowserSecurityError, msg=url) as cm:
            guard.validate(url)
        if contains:
            self.assertIn(contains, str(cm.exception), url)

    def test_unsupported_schemes_and_malformed_urls_blocked(self) -> None:
        for url in (
            "file:///etc/passwd",
            "file://C:/Windows/win.ini",
            "javascript:alert(1)",
            "data:text/html,<h1>hi</h1>",
            "ftp://example.com/file.txt",
            "ws://example.com/socket",
            "//example.com/no-scheme",
            "example.com/no-scheme",
            "/relative/path",
            "",
            "   ",
            "http://",
            "https://",
            "http://user:pass@example.com/",
            "http://example.com\\@127.0.0.1/",
            "https://example.com/\nX-Injected: 1",
            "https://example.com/\x00",
            "http://example.com:99999/",
            "http://example.com:abc/",
            "http://[fe80::1%25eth0]/",
            "https://" + "a" * 3000 + ".com/",
        ):
            self._assert_blocked(url)

    def test_localhost_and_private_ip_literals_blocked(self) -> None:
        for url in (
            "http://localhost/",
            "http://LOCALHOST:8080/admin",
            "http://sub.localhost/",
            "http://127.0.0.1/",
            "http://127.12.34.56/",
            "http://10.0.0.1/",
            "http://10.255.255.254/",
            "http://172.16.0.1/",
            "http://172.31.255.255/",
            "http://192.168.0.1/",
            "http://192.168.255.254/",
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.0.1/",
            "http://0.0.0.0/",
            "http://100.64.0.1/",
            "http://224.0.0.1/",
            "http://255.255.255.255/",
            "http://[::1]/",
            "http://[fc00::1]/",
            "http://[fd12:3456:789a::1]/",
            "http://[fe80::1]/",
            "http://[::ffff:127.0.0.1]/",
            "http://[::ffff:169.254.169.254]/",
            "http://[64:ff9b::7f00:1]/",
        ):
            self._assert_blocked(url)

    def test_public_urls_allowed_and_normalized(self) -> None:
        guard = _guard()
        self.assertEqual(guard.validate("https://example.com"), "https://example.com/")
        self.assertEqual(guard.validate("https://example.com/a/b?x=1#frag"), "https://example.com/a/b?x=1")
        self.assertEqual(guard.validate("http://example.com:8080/p"), "http://example.com:8080/p")
        # 공개 IP 리터럴은 허용(172.32.x는 172.16/12 밖)
        self.assertEqual(guard.validate("https://93.184.216.34/"), "https://93.184.216.34/")
        self.assertEqual(guard.validate("http://172.32.0.1/"), "http://172.32.0.1/")
        # 한글 경로·도메인(IDNA)도 통과
        self.assertTrue(guard.validate("https://example.com/검색?q=아키").startswith("https://example.com/"))
        self.assertTrue(guard.validate("https://예시.kr/").startswith("https://xn--"))

    def test_dns_resolution_private_or_mixed_or_failure_blocked(self) -> None:
        # 공개 IP만 -> 허용 + resolver가 host/port를 받았는지 확인
        resolver = _resolver({"example.com": [PUBLIC_IP]})
        from aki_agent.browser_tools import UrlGuard

        guard = UrlGuard(resolver=resolver)
        self.assertEqual(guard.validate("https://example.com/"), "https://example.com/")
        self.assertIn(("example.com", 443), resolver.calls)
        guard.validate("http://example.com:8080/")
        self.assertIn(("example.com", 8080), resolver.calls)

        # 사설 IP로 해석되면 차단
        for private_ip in ("127.0.0.1", "10.1.2.3", "172.16.5.5", "192.168.1.10", "169.254.169.254", "::1", "fc00::1", "fe80::1"):
            guard2 = _guard({"evil.example": [private_ip]})
            from aki_agent.browser_tools import BrowserSecurityError

            with self.assertRaises(BrowserSecurityError, msg=private_ip):
                guard2.validate("https://evil.example/")

        # 공개 + 사설 혼합이면 하나라도 비공개 → 거부
        guard3 = _guard({"mixed.example": [PUBLIC_IP, "10.0.0.5"]})
        from aki_agent.browser_tools import BrowserSecurityError

        with self.assertRaises(BrowserSecurityError):
            guard3.validate("https://mixed.example/")

        # DNS 해석 실패·빈 결과·이상한 결과 → 실패 폐쇄
        for bad in (socket.gaierror("nope"), [], ["not-an-ip"], RuntimeError("boom")):
            guard4 = _guard({"bad.example": bad})
            with self.assertRaises(BrowserSecurityError, msg=repr(bad)):
                guard4.validate("https://bad.example/")

        # 기본 resolver에서도 localhost 이름은 resolver 호출 전에 차단
        guard5 = _guard()
        with self.assertRaises(BrowserSecurityError):
            guard5.validate("http://localhost/")

    def test_is_blocked_ip_helper(self) -> None:
        import ipaddress

        from aki_agent.browser_tools import is_blocked_ip

        for addr in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "::1", "fc00::1", "fe80::1"):
            self.assertTrue(is_blocked_ip(ipaddress.ip_address(addr)), addr)
        for addr in ("8.8.8.8", "93.184.216.34", "1.1.1.1", "172.32.0.1", "2606:4700:4700::1111"):
            self.assertFalse(is_blocked_ip(ipaddress.ip_address(addr)), addr)


# ---------------------------------------------------------------------------
# 3. 리다이렉트 SSRF 재검증
# ---------------------------------------------------------------------------


class TestRedirectSSRF(unittest.TestCase):
    def _handler(self, redirects=None, max_redirections=5):
        from aki_agent.browser_tools import SafeRedirectHandler

        guard = _guard()
        redir = redirects if redirects is not None else []
        return SafeRedirectHandler(guard, redir, max_redirections=max_redirections), redir

    def test_redirect_to_private_ip_or_file_scheme_blocked(self) -> None:
        from aki_agent.browser_tools import BrowserSecurityError

        req = urllib.request.Request("https://example.com/start")
        for target in (
            "http://169.254.169.254/latest/meta-data/",
            "http://127.0.0.1:8080/admin",
            "http://localhost/secret",
            "http://10.0.0.1/",
            "http://[::1]/",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,x",
        ):
            handler, redirects = self._handler()
            with self.assertRaises(BrowserSecurityError, msg=target):
                handler.redirect_request(req, None, 302, "Found", {}, target)
            self.assertEqual(redirects, [], target)

    def test_redirect_public_and_relative_allowed_and_counted(self) -> None:
        req = urllib.request.Request("https://example.com/start")
        handler, redirects = self._handler()
        new_req = handler.redirect_request(req, None, 302, "Found", {}, "/next")
        self.assertEqual(new_req.full_url, "https://example.com/next")
        self.assertEqual(redirects, ["https://example.com/next"])
        new_req2 = handler.redirect_request(new_req, None, 301, "Moved", {}, "https://other.example/path")
        self.assertEqual(new_req2.full_url, "https://other.example/path")
        self.assertEqual(len(redirects), 2)

        # 최대 리다이렉트 횟수 초과 차단
        from aki_agent.browser_tools import BrowserSecurityError

        handler2, redirects2 = self._handler(max_redirections=1)
        handler2.redirect_request(req, None, 302, "Found", {}, "/a")
        with self.assertRaises(BrowserSecurityError):
            handler2.redirect_request(req, None, 302, "Found", {}, "/b")
        self.assertEqual(redirects2, ["https://example.com/a"])

    def test_stdlib_driver_redirect_ssrf_revalidated_through_handler(self) -> None:
        from aki_agent.browser_tools import BrowserSecurityError, StdlibReadOnlyDriver

        class RedirectingOpener:
            def __init__(self, handler):
                self.handler = handler
                self.open_called = 0

            def open(self, req, timeout=None):
                self.open_called += 1
                # urllib의 http_error_302가 호출하는 것과 같은 경로
                self.handler.redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/")
                raise AssertionError("여기까지 오면 안 됩니다(리다이렉트가 검증 없이 통과됨)")

        holder = {}

        def factory(handler):
            holder["opener"] = RedirectingOpener(handler)
            return holder["opener"]

        driver = StdlibReadOnlyDriver(guard=_guard(), opener_factory=factory)
        with self.assertRaises(BrowserSecurityError):
            driver.open("https://example.com/start")
        self.assertEqual(driver._page, None)
        self.assertNotIn("redirects", holder)

    def test_controller_revalidates_driver_reported_redirects_and_final_url(self) -> None:
        from aki_agent.browser_tools import BrowserSecurityError, FakeBrowserDriver

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = FakeBrowserDriver(
                pages={
                    "https://example.com/": {"title": "정상", "text": "정상 본문"},
                    "https://example.com/redir": {
                        "title": "리다이렉트",
                        "text": "비밀",
                        "redirects": ["https://example.com/hop", "http://169.254.169.254/latest/meta-data/"],
                    },
                    "https://example.com/final-private": {
                        "url": "http://10.0.0.9/internal",
                        "title": "내부",
                        "text": "내부 비밀",
                    },
                }
            )
            ctrl = _controller(tmp, driver)
            with self.assertRaises(BrowserSecurityError):
                ctrl.handle_open(url="https://example.com/redir")
            with self.assertRaises(BrowserSecurityError):
                ctrl.handle_open(url="https://example.com/final-private")
            # 정상 페이지는 통과
            ok = ctrl.handle_open(url="https://example.com/")
            self.assertTrue(ok["ok"])

            # 레지스트리를 거치면 오류 결과로 돌아오고 본문은 노출되지 않는다
            reg = _registered_registry(ctrl)
            res = reg.invoke("browser.open", {"url": "https://example.com/redir"})
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "error")
            self.assertIn("BrowserSecurityError", res.error)
            self.assertNotIn("내부 비밀", str(res.output))


# ---------------------------------------------------------------------------
# 4. StdlibReadOnlyDriver
# ---------------------------------------------------------------------------


class FakeHeaders(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if str(k).lower() == str(key).lower():
                return v
        return default


class FakeResponse:
    def __init__(
        self,
        body: bytes | str = b"",
        *,
        status: int = 200,
        url: str = "https://example.com/",
        content_type: str = "text/html; charset=utf-8",
    ) -> None:
        self.body = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        self.status = int(status)
        self.url = url
        self.headers = FakeHeaders({"Content-Type": content_type})
        self.read_calls: list[int] = []
        self.closed = False
        self._pos = 0

    def read(self, n: int = -1) -> bytes:
        self.read_calls.append(n)
        if n is None or n < 0:
            chunk = self.body[self._pos :]
            self._pos = len(self.body)
            return chunk
        chunk = self.body[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk

    def getcode(self) -> int:
        return self.status

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        self.closed = True


class FakeOpener:
    def __init__(self, response=None, *, exc=None, handler=None):
        self.response = response
        self.exc = exc
        self.handler = handler
        self.calls: list[tuple[str, float | None]] = []

    def open(self, req, timeout=None):
        self.calls.append((req.full_url, timeout))
        if self.exc is not None:
            raise self.exc
        return self.response


HTML_SAMPLE = """<!doctype html>
<html><head>
<title>아키 테스트 페이지</title>
<style>.secret { color: red; }</style>
<script>var hidden = "스크립트 텍스트는 빼야 해요";</script>
</head>
<body>
<h1>안녕하세요</h1>
<p>본문 텍스트입니다. 아키가 읽을 내용이에요.</p>
<a href="/next">다음 페이지</a>
<a href="https://other.example/b">다른 사이트</a>
<a href="javascript:alert(1)">자바스크립트</a>
<a href="mailto:a@b.com">메일</a>
<a href="#section">같은 페이지</a>
</body></html>"""


class TestStdlibReadOnlyDriver(unittest.TestCase):
    def _driver(self, response=None, *, exc=None, timeout_s=20.0, **kwargs):
        from aki_agent.browser_tools import StdlibReadOnlyDriver

        holder = {}

        def factory(handler):
            holder["handler"] = handler
            holder["opener"] = FakeOpener(response, exc=exc, handler=handler)
            return holder["opener"]

        driver = StdlibReadOnlyDriver(guard=_guard(), opener_factory=factory, timeout_s=timeout_s, **kwargs)
        driver._holder = holder  # 테스트 확인용
        return driver

    def test_html_title_text_links_extraction_and_open_extract_links(self) -> None:
        resp = FakeResponse(HTML_SAMPLE, url="https://example.com/page")
        driver = self._driver(resp)
        opened = driver.open("https://example.com/page")
        self.assertTrue(opened["ok"])
        self.assertEqual(opened["driver"], "stdlib-readonly")
        self.assertEqual(opened["title"], "아키 테스트 페이지")
        self.assertEqual(opened["status"], 200)
        self.assertIn("본문 텍스트입니다", opened["preview"])
        self.assertEqual(opened["text_length"], len(driver._page["text"]))
        self.assertEqual(opened["bytes"], len(HTML_SAMPLE.encode("utf-8")))
        self.assertFalse(opened["truncated"])
        # FakeResponse는 상한+1 바이트만 요청한다
        self.assertEqual(resp.read_calls, [16 * 1024 + 1])
        self.assertTrue(resp.closed)

        page = driver._page
        self.assertIn("안녕하세요", page["text"])
        self.assertIn("본문 텍스트입니다. 아키가 읽을 내용이에요.", page["text"])
        self.assertNotIn("스크립트 텍스트는 빼야 해요", page["text"])
        self.assertNotIn(".secret", page["text"])

        extracted = driver.extract()
        self.assertTrue(extracted["ok"])
        self.assertEqual(extracted["title"], "아키 테스트 페이지")
        self.assertIn("본문 텍스트입니다", extracted["text"])
        self.assertEqual(extracted["char_count"], len(extracted["text"]))
        self.assertFalse(extracted["truncated"])

        links = driver.links()
        urls = [x["url"] for x in links["links"]]
        self.assertIn("https://example.com/next", urls)
        self.assertIn("https://other.example/b", urls)
        self.assertTrue(all(u.startswith(("http://", "https://")) for u in urls))
        self.assertNotIn("javascript:", " ".join(urls))
        self.assertFalse(any(u.startswith("mailto:") for u in urls))
        next_link = next(x for x in links["links"] if x["url"] == "https://example.com/next")
        self.assertEqual(next_link["text"], "다음 페이지")
        self.assertEqual(links["count"], len(links["links"]))
        self.assertEqual(links["total"], 3)  # /next, other.example/b, #section(절대화)

    def test_size_text_and_link_limits(self) -> None:
        # 120개 링크 + ASCII 본문 20,000자 → 원문 16KB·텍스트 8000자·링크 50개 상한
        anchors = "".join(f'<a href="/p{i}">L{i}</a>' for i in range(120))
        big_text = "abcdefghij" * 2000  # 20,000자(ASCII라 16KB 안에 8000자 이상 남는다)
        html = f"<html><head><title>큰 페이지</title></head><body>{anchors}<p>{big_text}</p></body></html>"
        resp = FakeResponse(html, url="https://example.com/big")
        driver = self._driver(resp)
        opened = driver.open("https://example.com/big")
        self.assertTrue(opened["truncated"])
        self.assertEqual(opened["bytes"], 16 * 1024)
        self.assertEqual(len(resp.read_calls), 1)

        extracted = driver.extract()
        self.assertEqual(len(extracted["text"]), 8000)
        self.assertTrue(extracted["truncated"])

        # extract(max_chars=999999)도 8000자 상한으로 클램프
        extracted2 = driver.extract(max_chars=999999)
        self.assertEqual(len(extracted2["text"]), 8000)
        # 작은 max_chars는 반영
        extracted3 = driver.extract(max_chars=100)
        self.assertEqual(len(extracted3["text"]), 100)
        self.assertTrue(extracted3["truncated"])

        # 링크 상한: 기본 50개, max_links=3은 3개, 999도 50개로 클램프
        links_default = driver.links()
        self.assertEqual(links_default["count"], 50)
        self.assertTrue(links_default["truncated"])
        links_three = driver.links(max_links=3)
        self.assertEqual(links_three["count"], 3)
        self.assertTrue(links_three["truncated"])
        links_big = driver.links(max_links=999)
        self.assertEqual(links_big["count"], 50)

    def test_parse_html_document_link_cap(self) -> None:
        from aki_agent.browser_tools import parse_html_document

        anchors = "".join(f'<a href="https://example.com/{i}">L{i}</a>' for i in range(60))
        parsed = parse_html_document(f"<html><body>{anchors}</body></html>", "https://example.com/")
        self.assertEqual(len(parsed["links"]), 50)
        self.assertTrue(parsed["links_truncated"])
        self.assertEqual(parsed["links"][0]["url"], "https://example.com/0")
        self.assertEqual(parsed["links"][0]["text"], "L0")

    def test_non_text_content_type_and_http_errors(self) -> None:
        from aki_agent.browser_tools import BrowserError, BrowserStateError, StdlibReadOnlyDriver

        driver = self._driver(FakeResponse(b"\x89PNG\r\n\x1a\n....", content_type="image/png", url="https://example.com/img.png"))
        opened = driver.open("https://example.com/img.png")
        self.assertFalse(opened["is_text"])
        self.assertEqual(opened["title"], "")
        self.assertIn("note", opened)
        self.assertEqual(driver.extract()["text"], "")
        self.assertEqual(driver.links()["links"], [])

        # 페이지 열기 전 extract/links는 명확한 상태 오류
        fresh = StdlibReadOnlyDriver(guard=_guard())
        with self.assertRaises(BrowserStateError):
            fresh.extract()
        with self.assertRaises(BrowserStateError):
            fresh.links()

        # 404 응답도 상태코드와 본문을 돌려준다
        driver404 = self._driver(
            FakeResponse("<html><head><title>없음</title></head><body>찾을 수 없음</body></html>", status=404, url="https://example.com/nope")
        )
        opened404 = driver404.open("https://example.com/nope")
        self.assertEqual(opened404["status"], 404)
        self.assertEqual(opened404["title"], "없음")

        # 3xx가 남은 응답은 실패
        driver3xx = self._driver(FakeResponse("", status=302, url="https://example.com/loop"))
        with self.assertRaises(BrowserError):
            driver3xx.open("https://example.com/loop")

    def test_timeout_network_errors_and_blocked_urls(self) -> None:
        from aki_agent.browser_tools import BrowserError, BrowserSecurityError, StdlibReadOnlyDriver

        class RaisingOpener:
            def __init__(self, exc):
                self.exc = exc

            def open(self, req, timeout=None):
                raise self.exc

        holder = {}

        def factory(exc):
            def _f(handler):
                holder["opener"] = RaisingOpener(exc)
                return holder["opener"]

            return _f

        # 타임아웃
        driver = StdlibReadOnlyDriver(guard=_guard(), opener_factory=factory(TimeoutError("timed out")))
        with self.assertRaises(BrowserError) as cm:
            driver.open("https://example.com/")
        self.assertIn("시간", str(cm.exception))

        # URLError
        driver2 = StdlibReadOnlyDriver(guard=_guard(), opener_factory=factory(urllib.error.URLError("dns boom")))
        with self.assertRaises(BrowserError):
            driver2.open("https://example.com/")

        # 차단 URL은 opener를 부르지도 않는다
        called = {"n": 0}

        def factory2(handler):
            called["n"] += 1
            return FakeOpener(FakeResponse("x"))

        driver3 = StdlibReadOnlyDriver(guard=_guard(), opener_factory=factory2)
        with self.assertRaises(BrowserSecurityError):
            driver3.open("file:///etc/passwd")
        with self.assertRaises(BrowserSecurityError):
            driver3.open("http://127.0.0.1/")
        self.assertEqual(called["n"], 0)

    def test_stdlib_click_type_screenshot_return_playwright_required(self) -> None:
        from aki_agent.browser_tools import StdlibReadOnlyDriver

        driver = self._driver(FakeResponse(HTML_SAMPLE))
        driver.open("https://example.com/page")
        for res, action in (
            (driver.click("#go"), "click"),
            (driver.type("#q", "hello"), "type"),
            (driver.screenshot("/tmp/x.png"), "screenshot"),
        ):
            self.assertFalse(res["ok"], action)
            self.assertEqual(res["status"], "playwright_required", action)
            self.assertEqual(res["action"], action)
            self.assertIn("Playwright", res["message"])
            self.assertIn(action, res["message"])

    def test_playwright_not_installed_selects_stdlib_fallback(self) -> None:
        from aki_agent.browser_tools import (
            PlaywrightBrowserDriver,
            StdlibReadOnlyDriver,
            create_default_browser_driver,
        )

        with mock.patch("aki_agent.browser_tools.playwright_available", return_value=False):
            driver = create_default_browser_driver({"browser_timeout_sec": 12})
        self.assertIsInstance(driver, StdlibReadOnlyDriver)
        self.assertEqual(driver.timeout_s, 12.0)

        with mock.patch("aki_agent.browser_tools.playwright_available", return_value=True):
            driver2 = create_default_browser_driver({"browser_headless": False, "browser_timeout_sec": 7})
        self.assertIsInstance(driver2, PlaywrightBrowserDriver)
        self.assertFalse(driver2.headless)
        self.assertEqual(driver2.timeout_s, 7.0)
        # 생성만으로는 브라우저·워커 스레드를 기동하지 않는다
        self.assertIsNone(driver2._page)
        self.assertIsNone(driver2._thread)
        driver2.close()  # 기동 전 close도 안전


# ---------------------------------------------------------------------------
# 5. FakeBrowserDriver + BrowserController (open→extract→links→screenshot)
# ---------------------------------------------------------------------------


class TestControllerAndFakeDriver(unittest.TestCase):
    def test_open_extract_links_screenshot_and_outputs_browser_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            reg = _registered_registry(ctrl)

            opened = reg.invoke("browser.open", {"url": "https://example.com/"})
            self.assertTrue(opened.ok, opened.error)
            self.assertTrue(opened.output["ok"])
            self.assertEqual(opened.output["title"], "예제 페이지")
            self.assertEqual(opened.output["url"], "https://example.com/")
            self.assertEqual(opened.output["driver"], "fake")
            self.assertEqual(driver.calls[0], ("open", "https://example.com/"))

            extracted = reg.invoke("browser.extract", {"max_chars": 5})
            self.assertTrue(extracted.ok, extracted.error)
            self.assertEqual(extracted.output["text"], "안녕하세요")
            self.assertTrue(extracted.output["truncated"])

            extracted_full = reg.invoke("browser.extract", {})
            self.assertIn("예제 본문입니다", extracted_full.output["text"])

            links = reg.invoke("browser.links", {"max_links": 2})
            self.assertTrue(links.ok, links.error)
            self.assertEqual(links.output["count"], 2)
            self.assertEqual(links.output["links"][0], {"text": "다음", "url": "https://example.com/next"})
            self.assertTrue(links.output["truncated"])

            shot = reg.invoke("browser.screenshot", {"filename": "shot1"})
            self.assertTrue(shot.ok, shot.error)
            out = shot.output
            self.assertTrue(out["ok"])
            self.assertEqual(out["status"], "saved")
            shot_path = Path(out["path"])
            self.assertTrue(shot_path.is_file())
            self.assertEqual(shot_path.parent.resolve(), (tmp / "outputs" / "browser").resolve())
            self.assertEqual(shot_path.name, "shot1.png")
            self.assertEqual(out["relative_path"], "outputs/browser/shot1.png")
            self.assertEqual(shot_path.read_bytes(), driver.screenshot_bytes)
            self.assertEqual(out["bytes"], len(driver.screenshot_bytes))

            # 자동 파일명도 outputs/browser/ 안에 .png로 저장
            shot_auto = reg.invoke("browser.screenshot", {})
            auto_path = Path(shot_auto.output["path"])
            self.assertEqual(auto_path.parent.resolve(), (tmp / "outputs" / "browser").resolve())
            self.assertRegex(auto_path.name, r"^screenshot-\d{8}-\d{6}-[0-9a-f]{6}\.png$")

    def test_screenshot_path_cannot_escape_outputs_browser(self) -> None:
        from aki_agent.browser_tools import BrowserError

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl = _controller(tmp)
            # 경로 구분자가 들어가도 파일 이름만 취해 outputs/browser/ 안에 저장
            p1 = ctrl._screenshot_path("../../evil.png")
            self.assertEqual(p1.parent.resolve(), (tmp / "outputs" / "browser").resolve())
            self.assertEqual(p1.name, "evil.png")
            p2 = ctrl._screenshot_path("sub/dir/ok")
            self.assertEqual(p2.parent.resolve(), (tmp / "outputs" / "browser").resolve())
            self.assertEqual(p2.name, "ok.png")
            for bad in ("..", ".", "evil?.png", "a b.png", "x" * 100, "-bad.png"):
                with self.assertRaises(BrowserError, msg=bad):
                    ctrl._screenshot_path(bad)

    def test_ssrf_blocked_through_registry_and_no_driver_call(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            reg = _registered_registry(ctrl)
            for url in (
                "file:///etc/passwd",
                "javascript:alert(1)",
                "data:text/html,<h1>x</h1>",
                "ftp://example.com/x",
                "http://localhost:8080/",
                "http://127.0.0.1/",
                "http://10.0.0.1/",
                "http://172.16.0.1/",
                "http://192.168.1.1/",
                "http://169.254.169.254/latest/meta-data/",
                "http://[::1]/",
                "http://[fc00::1]/",
                "http://[fe80::1]/",
            ):
                res = reg.invoke("browser.open", {"url": url})
                self.assertFalse(res.ok, url)
                self.assertEqual(res.status, "error", url)
                self.assertIn("BrowserSecurityError", res.error, url)
                self.assertIn("차단", res.error, url)
            self.assertEqual([c for c in driver.calls if c[0] == "open"], [])

            # DNS가 사설로 풀리는 공개 도메인 이름도 차단
            ctrl2 = _controller(tmp, _fake_driver(), guard=_guard({"internal.example": ["192.168.0.10"]}))
            reg2 = _registered_registry(ctrl2)
            res = reg2.invoke("browser.open", {"url": "https://internal.example/"})
            self.assertFalse(res.ok)
            self.assertIn("BrowserSecurityError", res.error)

    def test_stdlib_driver_through_registry_screenshot_returns_guidance(self) -> None:
        from aki_agent.browser_tools import StdlibReadOnlyDriver

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d = StdlibReadOnlyDriver(guard=_guard())
            ctrl = _controller(tmp, d)
            reg = _registered_registry(ctrl)
            res = reg.invoke("browser.screenshot", {"filename": "x"})
            self.assertTrue(res.ok, res.error)
            self.assertFalse(res.output["ok"])
            self.assertEqual(res.output["status"], "playwright_required")
            self.assertIn("Playwright", res.output["message"])
            # 파일이 만들어지지 않았다
            self.assertFalse((tmp / "outputs" / "browser" / "x.png").exists())

    def test_appearance_bridge_working_then_idle(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bridge = AppearanceBridge(state_path=tmp / "outputs" / "hud" / "appearance_state.json")
            seen: list[str] = []
            bridge.subscribe(lambda msg: seen.append(msg["base"]))
            ctrl = _controller(tmp, _fake_driver(), appearance_bridge=bridge)
            reg = _registered_registry(ctrl)

            res = reg.invoke("browser.open", {"url": "https://example.com/"})
            self.assertTrue(res.ok, res.error)
            self.assertEqual(seen, ["working", "idle"])
            self.assertEqual(bridge.last_state["base"], "idle")

            reg.invoke("browser.extract", {})
            self.assertEqual(seen, ["working", "idle", "working", "idle"])

            # 드라이버가 오류를 내도 finally로 idle까지 돌아온다
            seen.clear()
            bad = reg.invoke("browser.open", {"url": "https://example.com/not-registered"})
            self.assertFalse(bad.ok)
            self.assertEqual(seen, ["working", "idle"])


# ---------------------------------------------------------------------------
# 6. 승인 게이트 (browser.click / browser.type)
# ---------------------------------------------------------------------------


class TestApprovalGate(unittest.TestCase):
    def test_click_and_type_zero_auto_execution_then_execute_approved(self) -> None:
        from aki_agent.approval import ApprovalError, ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            reg = _registered_registry(ctrl)
            queue = ApprovalQueue(tmp / "pending_actions.json")

            # 레지스트리 위험등급 계약
            self.assertEqual(reg.get("browser.open").risk_level, "read_only")
            self.assertEqual(reg.get("browser.extract").risk_level, "read_only")
            self.assertEqual(reg.get("browser.links").risk_level, "read_only")
            self.assertEqual(reg.get("browser.screenshot").risk_level, "read_only")
            for name in ("browser.click", "browser.type"):
                spec = reg.get(name)
                self.assertEqual(spec.risk_level, "high_risk", name)
                self.assertTrue(spec.requires_approval, name)

            # 페이지를 연 뒤 클릭/입력 시도 → 자동 실행 0건
            reg.invoke("browser.open", {"url": "https://example.com/"})
            driver.calls.clear()

            res = reg.invoke("browser.click", {"selector": "#go"}, approval_queue=queue)
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "approval_required")
            self.assertTrue(res.approval_required)
            self.assertTrue(res.approval_id)
            self.assertIn("승인", res.error)
            self.assertIn("browser.click", res.approval_summary)
            self.assertIn("승인", res.approval_summary)
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [])

            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            action = pending[0]
            self.assertEqual(action.action_id, res.approval_id)
            self.assertEqual(action.action_type, "tool_call")
            self.assertEqual(action.payload["tool"], "browser.click")
            self.assertEqual(action.payload["args"]["selector"], "#go")

            # 승인 전에는 실행할 수 없다
            with self.assertRaises(ApprovalError):
                ctrl.execute_approved(queue, action.action_id)
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [])

            # 승인 후 execute_approved로만 실행
            queue.approve(action.action_id, note="테스트 승인")
            updated = ctrl.execute_approved(queue, action.action_id)
            self.assertEqual(updated.status, "executed")
            self.assertTrue(updated.execution_result["ok"])
            self.assertEqual(updated.execution_result["status"], "clicked")
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [("click", "#go")])
            self.assertEqual(queue.get(action.action_id).status, "executed")
            self.assertEqual(queue.list_actions(status="pending"), [])

            # browser.type: 승인 대기 → 승인 후 실행 (입력값은 기록에서 마스킹)
            driver.calls.clear()
            res_type = reg.invoke("browser.type", {"selector": "#search", "text": "아키"}, approval_queue=queue)
            self.assertFalse(res_type.ok)
            self.assertEqual(res_type.status, "approval_required")
            self.assertTrue(res_type.approval_required)
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [])
            pending2 = queue.list_actions(status="pending")
            self.assertEqual(len(pending2), 1)
            act2 = pending2[0]
            self.assertEqual(act2.payload["tool"], "browser.type")
            self.assertEqual(act2.payload["args"], {"selector": "#search", "text": "아키"})
            queue.approve(act2.action_id)
            updated2 = ctrl.execute_approved(queue, act2.action_id)
            self.assertEqual(updated2.status, "executed")
            self.assertEqual(updated2.execution_result["status"], "typed")
            self.assertEqual(updated2.execution_result["length"], 2)
            self.assertNotIn("아키", json.dumps(updated2.execution_result, ensure_ascii=False))
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [("type", "#search", "***")])

    def test_approval_required_even_without_queue_and_wrong_action_rejected(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.browser_tools import BrowserSecurityError

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            reg = _registered_registry(ctrl)
            reg.invoke("browser.open", {"url": "https://example.com/"})
            driver.calls.clear()

            # 큐 없이도 자동 실행하지 않는다
            res = reg.invoke("browser.click", {"selector": "#go"})
            self.assertEqual(res.status, "approval_required")
            self.assertEqual(res.approval_id, "")
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [])

            res2 = reg.invoke("browser.type", {"selector": "#search", "text": "x"})
            self.assertEqual(res2.status, "approval_required")
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [])

            queue = ApprovalQueue(tmp / "pending_actions.json")
            other = queue.enqueue("tool_call", "다른 도구", {"tool": "memory.forget", "args": {}})
            queue.approve(other.action_id)
            with self.assertRaises(BrowserSecurityError):
                ctrl.execute_approved(queue, other.action_id)

            not_tool = queue.enqueue("youtube_upload", "업로드", {"tool": "browser.click", "args": {}})
            queue.approve(not_tool.action_id)
            with self.assertRaises(BrowserSecurityError):
                ctrl.execute_approved(queue, not_tool.action_id)

            # 승인 경로(run_approved)로 직접 실행하면 동작한다
            res3 = reg.run_approved("browser.click", {"selector": "#go"}, approval_id="manual")
            self.assertTrue(res3.ok, res3.error)
            self.assertEqual(res3.output["status"], "clicked")
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [("click", "#go")])

            # 승인 항목이 없는 id는 오류
            with self.assertRaises(Exception):
                ctrl.execute_approved(queue, "missing-id")

    def test_approved_click_on_stdlib_fallback_returns_playwright_required(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.browser_tools import StdlibReadOnlyDriver

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl = _controller(tmp, StdlibReadOnlyDriver(guard=_guard()))
            reg = _registered_registry(ctrl)
            queue = ApprovalQueue(tmp / "pending_actions.json")
            res = reg.invoke("browser.click", {"selector": "#go"}, approval_queue=queue)
            self.assertEqual(res.status, "approval_required")
            queue.approve(res.approval_id)
            updated = ctrl.execute_approved(queue, res.approval_id)
            self.assertEqual(updated.status, "executed")
            self.assertFalse(updated.execution_result["ok"])
            self.assertEqual(updated.execution_result["status"], "playwright_required")
            self.assertIn("Playwright", updated.execution_result["message"])


# ---------------------------------------------------------------------------
# 7. browser.type 민감 필드 차단 (승인 후에도 무조건)
# ---------------------------------------------------------------------------


class TestSensitiveFieldBlocked(unittest.TestCase):
    def _approved_type(self, tmp: Path, ctrl, selector: str, text: str = "hunter2", extra: dict | None = None):
        from aki_agent.approval import ApprovalQueue

        reg = _registered_registry(ctrl)
        queue = ApprovalQueue(tmp / "pending_actions.json")
        args = {"selector": selector, "text": text}
        if extra:
            args.update(extra)
        res = reg.invoke("browser.type", args, approval_queue=queue)
        self.assertEqual(res.status, "approval_required", selector)
        queue.approve(res.approval_id)
        return ctrl, queue, res.approval_id, reg, args

    def test_sensitive_fields_blocked_even_after_approval(self) -> None:
        from aki_agent.browser_tools import BrowserSecurityError, FakeBrowserDriver, SensitiveFieldError

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            reg = _registered_registry(ctrl)
            reg.invoke("browser.open", {"url": "https://example.com/"})
            driver.calls.clear()

            sensitive_selectors = (
                "#pw",  # type=password
                "#card",  # name=card_number / placeholder=카드번호
                "#otp",  # placeholder=인증번호 6자리
                "#rrn",  # label=주민번호
                'input[type="password"]',  # 정적 선택자 검사
                'input[name="user_password"]',
                "input[autocomplete='one-time-code']",
                "input[name='cvv']",
                "#pin_number",
                "input[name='resident_number']",
                "input[name='account_number']",
                "input[name='api_key']",
                "#비밀번호",
            )
            for sel in sensitive_selectors:
                ctrl2, queue, aid, reg2, args = self._approved_type(tmp, ctrl, sel)
                # 승인 후 execute_approved도 차단(예외, 상태 failed)
                with self.assertRaises(SensitiveFieldError, msg=sel):
                    ctrl2.execute_approved(queue, aid)
                self.assertEqual(queue.get(aid).status, "failed")
                self.assertEqual([c for c in driver.calls if c[0] == "type"], [], sel)
                # 승인 경로(run_approved)도 차단 결과
                res = reg2.run_approved("browser.type", args)
                self.assertFalse(res.ok, sel)
                self.assertEqual(res.status, "error", sel)
                self.assertIn("SensitiveFieldError", res.error, sel)
                self.assertIn("승인으로도 차단", res.error, sel)
                # 핸들러 직접 호출도 차단
                with self.assertRaises(BrowserSecurityError):
                    ctrl.handle_type(selector=sel, text="hunter2")

            # 힌트 인자(label/placeholder 등)만으로도 차단
            ctrl3, queue3, aid3, reg3, args3 = self._approved_type(
                tmp, ctrl, "#search", extra={"label": "비밀번호 확인"}
            )
            with self.assertRaises(SensitiveFieldError):
                ctrl3.execute_approved(queue3, aid3)
            res_hint = reg3.run_approved("browser.type", args3)
            self.assertFalse(res_hint.ok)
            self.assertIn("SensitiveFieldError", res_hint.error)
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [])

            # 민감하지 않은 필드는 승인 후 정상 입력
            driver.calls.clear()
            ctrl4, queue4, aid4, _reg4, _args4 = self._approved_type(tmp, ctrl, "#email", text="aki@example.com")
            updated = ctrl4.execute_approved(queue4, aid4)
            self.assertEqual(updated.status, "executed")
            self.assertEqual(updated.execution_result["status"], "typed")
            self.assertEqual(updated.execution_result["selector"], "#email")
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [("type", "#email", "***")])

    def test_sensitive_field_inspection_failure_fails_closed(self) -> None:
        from aki_agent.browser_tools import FakeBrowserDriver

        class ExplodingInspectDriver(FakeBrowserDriver):
            def inspect_field(self, selector):
                raise RuntimeError("dom error")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = ExplodingInspectDriver(pages={"https://example.com/": {"title": "t", "text": "x"}})
            ctrl = _controller(tmp, driver)
            ctrl.handle_open(url="https://example.com/")
            with self.assertRaises(Exception) as cm:
                ctrl.handle_type(selector="#anything", text="hi")
            self.assertIn("BrowserSecurityError", type(cm.exception).__name__)


# ---------------------------------------------------------------------------
# 8. PlaywrightBrowserDriver (지연 import · route 가드 · 워커 스레드)
# ---------------------------------------------------------------------------


class TestPlaywrightDriverMechanics(unittest.TestCase):
    def test_lazy_import_and_missing_playwright_guidance(self) -> None:
        from aki_agent.browser_tools import BrowserUnavailableError, PlaywrightBrowserDriver

        driver = PlaywrightBrowserDriver(guard=_guard())
        with mock.patch("aki_agent.browser_tools.importlib.import_module", side_effect=ImportError("no playwright")) as imp:
            with self.assertRaises(BrowserUnavailableError) as cm:
                driver.open("https://example.com/")
            self.assertTrue(imp.called)
        self.assertIn("Playwright", str(cm.exception))
        self.assertIn("playwright install chromium", str(cm.exception))
        driver.close()

    def test_route_guard_blocks_private_requests_and_allows_public(self) -> None:
        from aki_agent.browser_tools import PlaywrightBrowserDriver

        driver = PlaywrightBrowserDriver(guard=_guard())

        class FakeRoute:
            def __init__(self, url):
                self.request = SimpleNamespace(url=url)
                self.aborted: list[str] = []
                self.continued = 0

            def abort(self, reason):
                self.aborted.append(reason)

            def continue_(self):
                self.continued += 1

        r_private = FakeRoute("http://169.254.169.254/latest/meta-data/")
        driver._guarded_route(r_private)
        self.assertEqual(r_private.aborted, ["blockedbyclient"])
        self.assertEqual(r_private.continued, 0)
        self.assertIn("http://169.254.169.254/latest/meta-data/", driver.blocked_requests)

        r_loop = FakeRoute("http://127.0.0.1:8000/admin")
        driver._guarded_route(r_loop)
        self.assertEqual(r_loop.aborted, ["blockedbyclient"])
        self.assertEqual(r_loop.continued, 0)

        r_file = FakeRoute("file:///etc/passwd")
        driver._guarded_route(r_file)
        self.assertEqual(r_file.aborted, ["blockedbyclient"])

        r_public = FakeRoute("https://example.com/app.js")
        driver._guarded_route(r_public)
        self.assertEqual(r_public.continued, 1)
        self.assertEqual(r_public.aborted, [])

        # data:/about:/blob: 내부 주소는 페이지 렌더링을 위해 허용
        for internal in ("data:image/png;base64,AAAA", "about:blank", "blob:https://example.com/xyz"):
            r = FakeRoute(internal)
            driver._guarded_route(r)
            self.assertEqual(r.continued, 1, internal)

    def test_worker_thread_submit_and_safe_close(self) -> None:
        from aki_agent.browser_tools import PlaywrightBrowserDriver

        driver = PlaywrightBrowserDriver(guard=_guard())
        self.assertEqual(driver._submit(lambda: 40 + 2), 42)
        thread = driver._thread
        self.assertIsNotNone(thread)
        self.assertTrue(thread.is_alive())
        driver.close()
        self.assertFalse(thread.is_alive())
        # close는 여러 번 불러도 안전
        driver.close()

        # 오류는 호출 스레드로 그대로 전달된다
        driver2 = PlaywrightBrowserDriver(guard=_guard())
        with self.assertRaises(ValueError):
            driver2._submit(lambda: (_ for _ in ()).throw(ValueError("boom")))
        driver2.close()

    def test_playwright_driver_open_validates_url_before_launch(self) -> None:
        from aki_agent.browser_tools import BrowserSecurityError, PlaywrightBrowserDriver

        driver = PlaywrightBrowserDriver(guard=_guard())
        with mock.patch("aki_agent.browser_tools.importlib.import_module") as imp:
            for url in ("file:///etc/passwd", "http://127.0.0.1/", "javascript:alert(1)"):
                with self.assertRaises(BrowserSecurityError):
                    driver.open(url)
            imp.assert_not_called()  # 차단 URL은 Playwright import·기동 전에 거부
        self.assertIsNone(driver._thread)
        driver.close()


# ---------------------------------------------------------------------------
# 9. tool_loop 종단 + 자동 등록 + TrayController 배선
# ---------------------------------------------------------------------------


class TestV190RegistryAndLoop(unittest.TestCase):
    def _registry(self, tmp: Path, controller=None, **tools_overrides):
        from aki_agent.tool_loop import build_assistant_tool_registry

        (tmp / "workspace").mkdir(parents=True, exist_ok=True)
        kwargs = {}
        if controller is not None:
            kwargs["browser_controller"] = controller
        return build_assistant_tool_registry(
            _raw_cfg(tmp, **tools_overrides),
            base_dir=tmp,
            stats_provider=SimpleNamespace(get=lambda **_: {"cpu_percent": 1.0}),
            ollama_lister=lambda: {"models": []},
            switch_model=lambda model: {"ok": True, "model": model},
            **kwargs,
        )

    def test_registry_auto_registers_browser_tools_and_disabled_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with mock.patch("aki_agent.browser_tools.playwright_available", return_value=False):
                reg = self._registry(tmp)
            names = reg.names()
            for expected in (
                "browser.open",
                "browser.extract",
                "browser.links",
                "browser.screenshot",
                "browser.click",
                "browser.type",
            ):
                self.assertIn(expected, names)
            self.assertEqual(reg.get("browser.open").risk_level, "read_only")
            self.assertEqual(reg.get("browser.extract").risk_level, "read_only")
            self.assertEqual(reg.get("browser.links").risk_level, "read_only")
            self.assertEqual(reg.get("browser.screenshot").risk_level, "read_only")
            self.assertEqual(reg.get("browser.click").risk_level, "high_risk")
            self.assertTrue(reg.get("browser.click").requires_approval)
            self.assertEqual(reg.get("browser.type").risk_level, "high_risk")
            self.assertTrue(reg.get("browser.type").requires_approval)

            schemas = {s["function"]["name"]: s["function"] for s in reg.tool_schemas()}
            self.assertEqual(schemas["browser.open"]["parameters"]["required"], ["url"])
            self.assertEqual(schemas["browser.click"]["parameters"]["required"], ["selector"])
            self.assertEqual(schemas["browser.type"]["parameters"]["required"], ["selector", "text"])
            self.assertIn("max_chars", schemas["browser.extract"]["parameters"]["properties"])
            self.assertIn("max_links", schemas["browser.links"]["parameters"]["properties"])
            self.assertIn("filename", schemas["browser.screenshot"]["parameters"]["properties"])

            # browser_enabled=false면 browser.* 미등록(다른 도구는 유지)
            with mock.patch("aki_agent.browser_tools.playwright_available", return_value=False):
                reg_off = self._registry(tmp, browser_enabled=False)
            self.assertFalse(any(n.startswith("browser.") for n in reg_off.names()))
            self.assertIn("time.now", reg_off.names())

            # tools.disabled로 개별 비활성
            with mock.patch("aki_agent.browser_tools.playwright_available", return_value=False):
                reg_dis = self._registry(tmp, disabled=["browser.open"])
            self.assertNotIn("browser.open", [s["function"]["name"] for s in reg_dis.tool_schemas()])
            self.assertEqual(reg_dis.invoke("browser.open", {"url": "https://example.com/"}).status, "disabled")

    def test_browser_config_applied_to_auto_created_controller(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            from aki_agent.browser_tools import PlaywrightBrowserDriver, build_browser_controller_from_config

            raw = _raw_cfg(tmp, browser_headless=False, browser_timeout_sec=7)
            with mock.patch("aki_agent.browser_tools.playwright_available", return_value=True):
                ctrl = build_browser_controller_from_config(raw, base_dir=tmp)
            self.assertIsInstance(ctrl.driver, PlaywrightBrowserDriver)
            self.assertFalse(ctrl.driver.headless)
            self.assertEqual(ctrl.timeout_s, 7.0)
            self.assertEqual(ctrl.driver.timeout_s, 7.0)
            ctrl.close()

            # browser_enabled=false면 컨트롤러 없음
            self.assertIsNone(
                build_browser_controller_from_config(_raw_cfg(tmp, browser_enabled=False), base_dir=tmp)
            )

    def test_tool_loop_browser_open_extract_end_to_end_korean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            reg = self._registry(tmp, controller=ctrl)
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("browser.open", {"url": "https://example.com/"}, call_id="b1")),
                    _tool_turn(_call_request("browser.extract", {}, call_id="b2")),
                    _final_turn(
                        "예제 페이지를 열어 봤어요. 본문에는 '안녕하세요 예제 본문입니다.'라고 적혀 있어요."
                    ),
                ]
            )
            brain = _brain(tmp, reg, client)
            reply = brain.chat("예제 페이지 열어서 무슨 내용인지 알려줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertIn("예제 페이지", reply.text)
            self.assertEqual([t["tool"] for t in reply.tool_calls], ["browser.open", "browser.extract"])
            self.assertTrue(all(t["ok"] for t in reply.tool_calls))

            first_msgs, first_tools = client.calls[0]
            tool_names = {t["function"]["name"] for t in first_tools}
            for expected in ("browser.open", "browser.extract", "browser.links", "browser.screenshot"):
                self.assertIn(expected, tool_names)
            # 두 번째 호출에 browser.open 결과(제목)가 먹여졌다
            second_msgs, _ = client.calls[1]
            tool_msgs = [m for m in second_msgs if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 1)
            self.assertIn("예제 페이지", tool_msgs[0]["content"])
            # 세 번째 호출에 browser.extract 본문이 먹여졌다
            third_msgs, _ = client.calls[2]
            self.assertIn("안녕하세요 예제 본문입니다", third_msgs[-1]["content"])
            self.assertEqual([c[0] for c in driver.calls], ["open", "extract"])

    def test_tool_loop_browser_click_stops_with_approval_korean_message(self) -> None:
        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = _fake_driver()
            ctrl = _controller(tmp, driver)
            ctrl.handle_open(url="https://example.com/")
            driver.calls.clear()
            reg = self._registry(tmp, controller=ctrl)
            queue = ApprovalQueue(tmp / "pending_actions.json")
            client = ScriptedClient(
                [_tool_turn(_call_request("browser.click", {"selector": "#go"}, call_id="c1"))]
            )
            brain = _brain(tmp, reg, client, approval_queue=queue)
            reply = brain.chat("예제 페이지에서 버튼 눌러줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.routing_reason, "tool_loop:approval_required")
            self.assertTrue(reply.approval_required)
            self.assertTrue(reply.approval_id)
            self.assertIn("승인", reply.text)
            self.assertIn(reply.approval_id, reply.text)
            self.assertIn("'browser.click'", reply.text)
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [])
            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_id, reply.approval_id)
            self.assertEqual(pending[0].payload["tool"], "browser.click")
            # 승인 대기에서 한 번만 호출되고 멈춘다
            self.assertEqual(len(client.calls), 1)

            # browser.type의 입력값은 tool trace에서 마스킹된다
            client2 = ScriptedClient(
                [_tool_turn(_call_request("browser.type", {"selector": "#search", "text": "비밀입력"}, call_id="t1"))]
            )
            brain2 = _brain(tmp, reg, client2, approval_queue=queue)
            reply2 = brain2.chat("검색창에 입력해줘")
            self.assertEqual(reply2.routing_reason, "tool_loop:approval_required")
            self.assertNotIn("비밀입력", json.dumps(reply2.tool_calls, ensure_ascii=False))
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [])

    def test_tray_controller_wires_browser_tools_and_appearance(self) -> None:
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
                "browser.open",
                "browser.extract",
                "browser.links",
                "browser.screenshot",
                "browser.click",
                "browser.type",
                "file.search",
                "shell.read",
            ):
                self.assertIn(expected, names)
            bc = ctrl._browser_controller
            self.assertIsNotNone(bc)
            # 레지스트리의 browser.* 핸들러가 같은 컨트롤러에 연결돼 있고 AppearanceBridge가 붙어 있다
            self.assertIs(brain._tool_registry.get("browser.open").handler.__self__, bc)
            self.assertIs(bc.appearance_bridge, ctrl.appearance_bridge)
            self.assertEqual(bc.max_chars, 8000)
            self.assertEqual(bc.max_links, 50)
            # 종료 경로가 안전하게 정리한다
            ctrl.close_browser_controller()


if __name__ == "__main__":
    unittest.main()
