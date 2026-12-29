"""aki-agent v1.12.0 테스트 — Obscura v0.3.0 초경량 브라우저 백엔드 드라이버·수동 설치 헬퍼.

1. 버전/문서/예시 설정/스펙/요구사항 계약 + v1.2.0 보이스 전용 회귀 없음 + zip 미번들 확인
2. 설정 검증(`browser_backend`, `obscura_path`) 및 구버전 agent.json 기본값 병합
3. 드라이버 자동 선택 순서(`obscura` > `playwright` > `stdlib`)와 `find_obscura_binary()` 탐지 순서
4. SSRF 차단(`file:`, `127.0.0.1`, `169.254.169.254`, 사설 DNS 등) 시 Obscura 프로세스 실행 0건
5. 모의 실행 파일·결과로 open/extract(selector)/links/screenshot/출력 상한/타임아웃/비정상 종료 검증
6. 스크린샷 `outputs/browser/` 경로 탈출 차단 · 서브프로세스 안전 인자·환경변수 세척
7. `browser.status` 활성 백엔드·경로·버전 탐지 + 승인 게이트·민감 필드 차단 유지
8. `install_obscura` SHA-256 불일치 실패 폐쇄(압축 해제 0건) + 일치 시 정상 설치 + Zip Slip 차단
"""

from __future__ import annotations

import hashlib
import io
import json
import socket
import subprocess
import tempfile
import unittest
import zipfile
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
        (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    if agent_json is not None:
        (cfg_dir / "agent.json").write_text(
            json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _resolver(mapping: dict | None = None, *, default_public: bool = True):
    table = dict(mapping or {})

    def _resolve(host: str, port: int) -> list[str]:
        if host in table:
            val = table[host]
            if isinstance(val, BaseException):
                raise val
            return list(val)
        if default_public:
            return [PUBLIC_IP]
        raise socket.gaierror(f"unknown host: {host}")

    return _resolve


def _guard(mapping: dict | None = None, **kwargs):
    from aki_agent.browser_tools import UrlGuard

    return UrlGuard(resolver=_resolver(mapping, **kwargs))


def _fake_binary(tmp: Path, name: str = "obscura.exe", data: bytes = b"MOCK-OBSCURA") -> Path:
    p = tmp / "tools" / "obscura" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _completed(stdout: bytes | str = b"", stderr: bytes | str = b"", returncode: int = 0):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class RecordingRunner:
    def __init__(self, handler=None) -> None:
        self.calls: list[tuple[list[str], float]] = []
        self.handler = handler

    def __call__(self, argv, *, timeout_s):
        self.calls.append(([str(a) for a in argv], float(timeout_s)))
        if self.handler is not None:
            return self.handler([str(a) for a in argv], float(timeout_s))
        return _completed()


class ExplodingRunner:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, argv, *, timeout_s):
        self.calls += 1
        raise AssertionError(f"차단된 URL인데 Obscura가 실행됐습니다: {argv}")


SAMPLE_HTML = """<!doctype html>
<html><head><title> 테스트  페이지 </title></head>
<body><h1>제목</h1><p>안녕하세요 Obscura 본문입니다.</p>
<a href="/next">다음</a>
<a href="https://example.com/about">소개</a>
<a href="javascript:alert(1)">위험</a>
</body></html>"""


# ---------------------------------------------------------------------------
# 1. 계약 + 보이스 전용 회귀 + 미번들
# ---------------------------------------------------------------------------


class TestV1120Contract(unittest.TestCase):
    def test_version_example_changelog_readme_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.15.0")
        example = _example()
        self.assertEqual(example["version"], "1.15.0")
        tools = example["tools"]
        self.assertEqual(tools["browser_backend"], "auto")
        self.assertEqual(tools["obscura_path"], "")
        self.assertTrue(tools["browser_enabled"])
        self.assertIn("Obscura", tools["note"])
        self.assertIn("install-obscura", tools["note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.12.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "Obscura",
            "v0.3.0",
            "Apache-2.0",
            "h4ckf0r0day/obscura",
            "obscura fetch",
            "--dump",
            "--screenshot",
            "--eval",
            "SHA-256",
            "install-obscura",
            "browser.status",
            "보이스 전용",
            "미번들",
        ):
            self.assertIn(token, text)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.15.0", readme)
        self.assertIn("v1.12.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.12.0.md", readme)
        for token in ("Obscura", "Apache-2.0", "install-obscura", "browser.status", "v1.2.0"):
            self.assertIn(token, readme)
        self.assertIn("보이스 전용", readme)

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.obscura_driver", spec)
        self.assertIn("aki_agent.obscura_installer", spec)
        # 73MB Obscura 바이너리를 PyInstaller 데이터/바이너리로 번들하지 않는다.
        self.assertNotIn("obscura.exe", spec.lower())
        self.assertNotIn("obscura-worker", spec.lower())

        workflow = (PKG_ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")
        self.assertNotIn("obscura.exe", workflow.lower())
        self.assertNotIn("tools/obscura", workflow)
        gitignore = (PKG_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("tools/obscura/", gitignore)

        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        active = [ln.strip().lower() for ln in req.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        self.assertFalse(any("playwright" in ln or "obscura" in ln or "websocket" in ln for ln in active), active)

    def test_voice_only_ui_regression_absent(self) -> None:
        import ast

        popup = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        tray = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for src in (popup, tray):
            tree = ast.parse(src)
            names = {
                n.name
                for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            }
            self.assertNotIn("_ChatInputEdit", names)
            self.assertNotIn("chat_btn", names)
            self.assertNotIn("open_chat_clicked", names)
            self.assertNotIn("self.chat_btn", src)
            self.assertNotIn('QPushButton("대화창 열기")', src)
        self.assertIn("보이스 전용", (PKG_ROOT / "CHANGELOG_v1.12.0.md").read_text(encoding="utf-8"))

    def test_config_validation_and_merge_for_obscura_settings(self) -> None:
        from aki_agent.config import ConfigError, load_config

        bad_cases = [
            {"browser_backend": "bogus"},
            {"browser_backend": ""},
            {"browser_backend": 1},
            {"browser_backend": None},
            {"obscura_path": 123},
            {"obscura_path": ["C:/x"]},
        ]
        for tools in bad_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"tools": tools})
                with self.assertRaises(ConfigError, msg=str(tools)):
                    load_config(base_dir=root)

        good_cases = [
            {"browser_backend": "auto"},
            {"browser_backend": "obscura"},
            {"browser_backend": "playwright"},
            {"browser_backend": "stdlib"},
            {"obscura_path": ""},
            {"obscura_path": "C:/tools/obscura/obscura.exe"},
        ]
        for tools in good_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"tools": tools})
                cfg = load_config(base_dir=root)
                self.assertEqual(cfg.version, "1.15.0")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.11.1", "tools": {"disabled": []}})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.tools.get("browser_backend"), "auto")
            self.assertEqual(cfg.tools.get("obscura_path"), "")


# ---------------------------------------------------------------------------
# 2. 탐지·자동 선택 순서
# ---------------------------------------------------------------------------


class TestBackendSelection(unittest.TestCase):
    def test_find_obscura_binary_order_config_then_local_then_path(self) -> None:
        from aki_agent.obscura_driver import find_obscura_binary

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            local = _fake_binary(tmp, "obscura.exe", b"LOCAL")
            path_bin = tmp / "somewhere" / "obscura"
            path_bin.parent.mkdir()
            path_bin.write_bytes(b"PATH")
            custom = tmp / "custom" / "my-obscura.exe"
            custom.parent.mkdir()
            custom.write_bytes(b"CUSTOM")

            # 1) config.tools.obscura_path 최우선
            found = find_obscura_binary(
                {"obscura_path": str(custom)}, tmp, which=lambda name: str(path_bin)
            )
            self.assertEqual(found, custom.resolve())
            # 상대 경로도 base_dir 기준
            found_rel = find_obscura_binary(
                {"obscura_path": "custom/my-obscura.exe"}, tmp, which=lambda name: str(path_bin)
            )
            self.assertEqual(found_rel, custom.resolve())

            # 2) 설정 경로가 없으면 base_dir/tools/obscura/obscura.exe
            found_local = find_obscura_binary(
                {"obscura_path": str(tmp / "missing.exe")}, tmp, which=lambda name: str(path_bin)
            )
            self.assertEqual(found_local, local.resolve())

            # 3) 로컬도 없으면 PATH
            found_path = find_obscura_binary({}, tmp / "empty", which=lambda name: str(path_bin))
            self.assertEqual(found_path, path_bin.resolve())

            # 4) 전부 없으면 None
            self.assertIsNone(find_obscura_binary({}, tmp / "empty", which=lambda name: None))

    def test_driver_auto_selection_priority(self) -> None:
        from aki_agent.browser_tools import (
            PlaywrightBrowserDriver,
            StdlibReadOnlyDriver,
            create_default_browser_driver,
        )
        from aki_agent.obscura_driver import ObscuraBrowserDriver

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _fake_binary(tmp)
            with mock.patch("aki_agent.browser_tools.playwright_available", return_value=True):
                d = create_default_browser_driver({"browser_backend": "auto"}, base_dir=tmp, guard=_guard())
                self.assertIsInstance(d, ObscuraBrowserDriver)
                d2 = create_default_browser_driver(
                    {"browser_backend": "playwright"}, base_dir=tmp, guard=_guard()
                )
                self.assertIsInstance(d2, PlaywrightBrowserDriver)
                d3 = create_default_browser_driver({"browser_backend": "stdlib"}, base_dir=tmp, guard=_guard())
                self.assertIsInstance(d3, StdlibReadOnlyDriver)
                d4 = create_default_browser_driver(
                    {"browser_backend": "obscura"}, base_dir=tmp, guard=_guard()
                )
                self.assertIsInstance(d4, ObscuraBrowserDriver)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with (
                mock.patch("aki_agent.obscura_driver.shutil.which", return_value=None),
                mock.patch("aki_agent.browser_tools.playwright_available", return_value=True),
            ):
                d = create_default_browser_driver({}, base_dir=tmp, guard=_guard())
                self.assertIsInstance(d, PlaywrightBrowserDriver)
            with (
                mock.patch("aki_agent.obscura_driver.shutil.which", return_value=None),
                mock.patch("aki_agent.browser_tools.playwright_available", return_value=False),
            ):
                d = create_default_browser_driver({}, base_dir=tmp, guard=_guard())
                self.assertIsInstance(d, StdlibReadOnlyDriver)
            # 명시 obscura인데 바이너리가 없으면 자동 폴백하지 않고 설치 안내용 드라이버를 돌려준다.
            with mock.patch("aki_agent.obscura_driver.shutil.which", return_value=None):
                d = create_default_browser_driver(
                    {"browser_backend": "obscura"}, base_dir=tmp, guard=_guard()
                )
                self.assertIsInstance(d, ObscuraBrowserDriver)
                self.assertIsNone(d.binary)


# ---------------------------------------------------------------------------
# 3. SSRF 차단 시 프로세스 0건
# ---------------------------------------------------------------------------


class TestObscuraSsrf(unittest.TestCase):
    def test_blocked_urls_never_spawn_obscura(self) -> None:
        from aki_agent.browser_tools import BrowserSecurityError
        from aki_agent.obscura_driver import ObscuraBrowserDriver

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            binary = _fake_binary(tmp)
            runner = ExplodingRunner()
            driver = ObscuraBrowserDriver(
                binary,
                guard=_guard({"internal.example": ["192.168.0.10"]}),
                base_dir=tmp,
                runner=runner,
            )
            blocked = [
                "file:///C:/Windows/win.ini",
                "javascript:alert(1)",
                "data:text/html,<h1>x</h1>",
                "ftp://example.com/x",
                "http://127.0.0.1/",
                "http://localhost:8080/",
                "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.1/",
                "http://172.16.0.1/",
                "http://192.168.1.1/",
                "http://[::1]/",
                "http://internal.example/",
                "https://user:pass@example.com/",
            ]
            for url in blocked:
                with self.assertRaises(BrowserSecurityError, msg=url):
                    driver.open(url)
            self.assertEqual(runner.calls, 0)

    def test_controller_registry_blocked_url_zero_process(self) -> None:
        from aki_agent.browser_tools import BrowserController, register_browser_tools
        from aki_agent.obscura_driver import ObscuraBrowserDriver
        from aki_agent.tool_registry import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            runner = ExplodingRunner()
            driver = ObscuraBrowserDriver(
                _fake_binary(tmp), guard=_guard(), base_dir=tmp, runner=runner
            )
            ctrl = BrowserController(driver, base_dir=tmp, guard=driver.guard)
            reg = ToolRegistry()
            register_browser_tools(reg, ctrl)
            for url in ("file:///etc/passwd", "http://127.0.0.1/", "http://169.254.169.254/"):
                res = reg.invoke("browser.open", {"url": url})
                self.assertFalse(res.ok)
                self.assertEqual(res.status, "error")
            self.assertEqual(runner.calls, 0)


# ---------------------------------------------------------------------------
# 4. 모의 드라이버: open/extract/links/screenshot/상한/오류
# ---------------------------------------------------------------------------


class TestObscuraDriverMocked(unittest.TestCase):
    def _driver(self, tmp: Path, runner, **kwargs):
        from aki_agent.obscura_driver import ObscuraBrowserDriver

        binary = _fake_binary(tmp)
        return ObscuraBrowserDriver(
            binary, base_dir=tmp, guard=_guard(), runner=runner, timeout_s=20, **kwargs
        )

    def test_open_extract_links_command_flags_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            runner = RecordingRunner(lambda argv, timeout: _completed(SAMPLE_HTML.encode("utf-8")))
            driver = self._driver(tmp, runner)

            res = driver.open("https://example.com/")
            self.assertTrue(res["ok"])
            self.assertEqual(res["driver"], "obscura")
            self.assertEqual(res["url"], "https://example.com/")
            self.assertEqual(res["title"], "테스트 페이지")
            self.assertIn("안녕하세요", res["preview"])
            self.assertEqual(res["links_count"], 2)
            self.assertFalse(res["truncated"])

            argv, timeout = runner.calls[0]
            self.assertEqual(Path(argv[0]), _fake_binary(tmp).resolve())
            self.assertEqual(
                argv[1:],
                ["fetch", "https://example.com/", "--dump", "html", "--quiet", "--timeout", "20"],
            )
            self.assertGreater(timeout, 20.0)  # 내부 --timeout보다 여유 있게 강제 종료

            ex = driver.extract(max_chars=10)
            self.assertTrue(ex["ok"])
            self.assertEqual(ex["char_count"], 10)
            self.assertLessEqual(len(ex["text"]), 10)

            links = driver.links(max_links=1)
            self.assertEqual(links["count"], 1)
            self.assertEqual(links["total"], 2)
            self.assertTrue(links["truncated"])
            self.assertEqual(links["links"][0]["url"], "https://example.com/next")

            # 선택자 추출은 단독 --eval만 사용(v0.3.0 확인 계약)
            def selector_handler(argv, timeout):
                if "--dump" in argv:
                    return _completed(SAMPLE_HTML.encode("utf-8"))
                self.assertIn("--eval", argv)
                self.assertNotIn("--dump", argv)
                self.assertIn("querySelector", " ".join(argv))
                self.assertIn("#main", " ".join(argv))
                return _completed(b"  Selected\n text  ")

            driver2 = self._driver(tmp, RecordingRunner(selector_handler))
            driver2.open("https://example.com/")
            ex2 = driver2.extract(selector="#main", max_chars=100)
            self.assertTrue(ex2["ok"])
            self.assertIn("Selected", ex2["text"])
            self.assertIn("text", ex2["text"])
            self.assertEqual(ex2["selector"], "#main")

    def test_output_caps_16kb_8000chars_50links(self) -> None:
        long_html = (
            "<html><head><title>big</title></head><body><p>"
            + ("가" * 20000)
            + "</p>"
            + "".join(f'<a href="https://example.com/{i}">link {i}</a>' for i in range(120))
            + "</body></html>"
        ).encode("utf-8")
        self.assertGreater(len(long_html), 16 * 1024)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            runner = RecordingRunner(lambda argv, timeout: _completed(long_html))
            driver = self._driver(tmp, runner)
            res = driver.open("https://example.com/")
            self.assertTrue(res["truncated"])
            self.assertLessEqual(res["bytes"], 16 * 1024)
            self.assertLessEqual(res["text_length"], 8000)
            self.assertLessEqual(res["links_count"], 50)

    def test_screenshot_only_inside_outputs_browser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            wrote: list[Path] = []

            def handler(argv, timeout):
                if "--screenshot" not in argv:
                    return _completed(SAMPLE_HTML.encode("utf-8"))
                self.assertIn("--screenshot", argv)
                self.assertIn("--quiet", argv)
                target = Path(argv[argv.index("--screenshot") + 1])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"\x89PNG\r\n\x1a\nMOCK")
                wrote.append(target)
                return _completed()

            runner = RecordingRunner(handler)
            driver = self._driver(tmp, runner)
            driver.open("https://example.com/")
            out = (tmp / "outputs" / "browser" / "shot1.png").resolve()
            res = driver.screenshot(str(out), full_page=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "saved")
            self.assertEqual(Path(res["path"]), out)
            self.assertGreater(res["bytes"], 0)
            self.assertFalse(res["full_page"])
            self.assertIn("note", res)
            self.assertEqual(wrote, [out])
            calls_after_ok = len(runner.calls)

            # 상위 경로·하위 폴더·절대 외부 경로 모두 차단, 프로세스 추가 실행 0건
            from aki_agent.browser_tools import BrowserSecurityError

            for bad in ("../escape.png", "sub/shot.png", str(tmp / "outside.png"), str(tmp / "outputs" / "browser" / ".." / "evil.png")):
                with self.assertRaises(BrowserSecurityError, msg=bad):
                    driver.screenshot(bad)
            self.assertEqual(len(runner.calls), calls_after_ok)

    def test_timeout_abnormal_exit_and_missing_binary(self) -> None:
        from aki_agent.browser_tools import BrowserError, BrowserUnavailableError
        from aki_agent.obscura_driver import ObscuraBrowserDriver

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            def timeout_handler(argv, timeout):
                raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

            d1 = self._driver(tmp, RecordingRunner(timeout_handler))
            with self.assertRaises(BrowserError) as cm:
                d1.open("https://example.com/")
            self.assertIn("시간이 초과", str(cm.exception))

            d2 = self._driver(
                tmp,
                RecordingRunner(lambda argv, timeout: _completed(b"", b"boom failure", returncode=1)),
            )
            with self.assertRaises(BrowserError) as cm2:
                d2.open("https://example.com/")
            self.assertIn("비정상 종료", str(cm2.exception))
            self.assertIn("boom", str(cm2.exception))

            d3 = ObscuraBrowserDriver(False, base_dir=tmp, guard=_guard())
            with self.assertRaises(BrowserUnavailableError) as cm3:
                d3.open("https://example.com/")
            self.assertIn("install-obscura", str(cm3.exception))

    def test_extract_links_require_open_and_click_type_unsupported(self) -> None:
        from aki_agent.browser_tools import BrowserStateError

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = self._driver(tmp, RecordingRunner())
            with self.assertRaises(BrowserStateError):
                driver.extract()
            with self.assertRaises(BrowserStateError):
                driver.links()
            c = driver.click("#go")
            t = driver.type("#search", "hello")
            self.assertFalse(c["ok"])
            self.assertEqual(c["status"], "obscura_interaction_unsupported")
            self.assertIn("Playwright", c["message"])
            self.assertFalse(t["ok"])
            self.assertEqual(t["status"], "obscura_interaction_unsupported")

    def test_subprocess_runner_shell_false_env_scrub_and_windows_flag(self) -> None:
        from aki_agent.obscura_driver import _default_command_runner, build_obscura_env

        env = build_obscura_env(
            {
                "PATH": "C:/bin",
                "SAFE_VALUE": "ok",
                "OPENAI_API_KEY": "sk-secret",
                "OBSCURA_ALLOW_PRIVATE_NETWORK": "1",
                "OBSCURA_CDP_TOKEN": "tok",
                "HTTPS_PROXY": "http://proxy.local:8080",
                "HTTP_PROXY": "http://proxy.local:8080",
            }
        )
        self.assertEqual(env, {"PATH": "C:/bin", "SAFE_VALUE": "ok"})

        fake_proc = _completed(b"ok")
        with (
            mock.patch("aki_agent.obscura_driver.subprocess.run", return_value=fake_proc) as run_mock,
            mock.patch("aki_agent.obscura_driver.os.name", "nt"),
        ):
            proc = _default_command_runner(["C:/x/obscura.exe", "fetch", "https://example.com/"], 5.0)
        self.assertIs(proc, fake_proc)
        args, kwargs = run_mock.call_args
        self.assertEqual(args[0], ["C:/x/obscura.exe", "fetch", "https://example.com/"])
        self.assertTrue(kwargs["shell"] is False)
        self.assertIn("timeout", kwargs)
        self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertNotIn("OBSCURA_ALLOW_PRIVATE_NETWORK", kwargs["env"])


# ---------------------------------------------------------------------------
# 5. browser.status + 승인 게이트/민감 필드 유지
# ---------------------------------------------------------------------------


class TestObscuraStatusAndApproval(unittest.TestCase):
    def test_browser_status_reports_active_backend_path_version(self) -> None:
        from aki_agent.browser_tools import BrowserController, register_browser_tools
        from aki_agent.obscura_driver import ObscuraBrowserDriver
        from aki_agent.tool_registry import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            binary = _fake_binary(tmp)
            runner = RecordingRunner()
            version_runner = RecordingRunner(lambda argv, timeout: _completed(b"obscura 0.3.0\n"))
            driver = ObscuraBrowserDriver(
                binary,
                tools_cfg={"browser_backend": "auto"},
                base_dir=tmp,
                guard=_guard(),
                runner=runner,
                version_runner=version_runner,
            )
            ctrl = BrowserController(
                driver, tools_cfg={"browser_backend": "auto"}, base_dir=tmp, guard=driver.guard
            )
            reg = ToolRegistry()
            register_browser_tools(reg, ctrl)
            self.assertEqual(reg.get("browser.status").risk_level, "read_only")
            res = reg.invoke("browser.status", {})
            self.assertTrue(res.ok, res.error)
            data = res.output
            self.assertEqual(data["action"], "browser.status")
            self.assertEqual(data["active_backend"], "obscura")
            self.assertEqual(data["configured_backend"], "auto")
            self.assertEqual(data["obscura"]["path"], str(binary.resolve()))
            self.assertTrue(data["obscura"]["available"])
            self.assertTrue(data["obscura"]["version_detected"])
            self.assertEqual(data["obscura"]["version"], "0.3.0")
            self.assertTrue(data["obscura"]["matches_expected"])
            self.assertEqual(version_runner.calls[0][0][1:], ["--version"])
            self.assertIn("Obscura", data["message"])

    def test_tray_remote_status_snapshot_exposes_browser_backend(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            (root / "workspace").mkdir()
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            try:
                snap = ctrl._remote_status_snapshot()
                self.assertIn("browser", snap)
                self.assertIn(
                    snap["browser"].get("active_backend"),
                    ("obscura", "playwright", "stdlib"),
                )
                self.assertEqual(snap["browser"].get("action"), "browser.status")
            finally:
                ctrl.close_browser_controller()

    def test_browser_status_missing_obscura_reports_install_guidance(self) -> None:
        from aki_agent.browser_tools import BrowserController, register_browser_tools
        from aki_agent.obscura_driver import ObscuraBrowserDriver
        from aki_agent.tool_registry import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            driver = ObscuraBrowserDriver(
                False, tools_cfg={"browser_backend": "obscura"}, base_dir=tmp, guard=_guard()
            )
            ctrl = BrowserController(
                driver, tools_cfg={"browser_backend": "obscura"}, base_dir=tmp, guard=driver.guard
            )
            reg = ToolRegistry()
            register_browser_tools(reg, ctrl)
            data = reg.invoke("browser.status", {}).output
            self.assertEqual(data["active_backend"], "obscura")
            self.assertFalse(data["obscura"]["available"])
            self.assertFalse(data["obscura"]["version_detected"])
            self.assertIn("install-obscura", data["message"])

    def test_obscura_click_type_keep_approval_gate_and_sensitive_block(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.browser_tools import (
            BrowserController,
            SensitiveFieldError,
            register_browser_tools,
        )
        from aki_agent.obscura_driver import ObscuraBrowserDriver
        from aki_agent.tool_registry import ToolRegistry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            runner = RecordingRunner(lambda argv, timeout: _completed(SAMPLE_HTML.encode("utf-8")))
            driver = ObscuraBrowserDriver(
                _fake_binary(tmp), base_dir=tmp, guard=_guard(), runner=runner
            )
            ctrl = BrowserController(driver, base_dir=tmp, guard=driver.guard)
            reg = ToolRegistry()
            register_browser_tools(reg, ctrl)
            queue = ApprovalQueue(tmp / "pending_actions.json")

            self.assertEqual(reg.get("browser.click").risk_level, "high_risk")
            self.assertTrue(reg.get("browser.click").requires_approval)
            self.assertEqual(reg.get("browser.type").risk_level, "high_risk")
            self.assertTrue(reg.get("browser.type").requires_approval)

            self.assertTrue(reg.invoke("browser.open", {"url": "https://example.com/"}).ok)
            calls_before = len(runner.calls)
            res = reg.invoke("browser.click", {"selector": "#go"}, approval_queue=queue)
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "approval_required")
            self.assertTrue(res.approval_id)
            self.assertEqual(len(runner.calls), calls_before)  # 승인 전 실행 0건

            # 승인 후 실행하면 Obscura CLI는 상호작용 미지원 안내를 돌려준다(자동 클릭 0건).
            queue.approve(res.approval_id, note="테스트")
            updated = ctrl.execute_approved(queue, res.approval_id)
            self.assertEqual(updated.status, "executed")
            self.assertFalse(updated.execution_result["ok"])
            self.assertEqual(updated.execution_result["status"], "obscura_interaction_unsupported")
            self.assertEqual(len(runner.calls), calls_before)

            # 민감 필드는 승인 전에도 실패 폐쇄
            for sel in ("input[type=password]", "#user_password", "#card_number", "input[name=otp]"):
                with self.assertRaises(SensitiveFieldError, msg=sel):
                    ctrl.handle_type(sel, "secret")

            # 민감하지 않은 입력도 승인 대기 후에는 미지원 안내(입력값 원문은 남기지 않음)
            res_t = reg.invoke("browser.type", {"selector": "#search", "text": "아키"}, approval_queue=queue)
            self.assertEqual(res_t.status, "approval_required")
            self.assertNotIn("아키", res_t.approval_summary)


# ---------------------------------------------------------------------------
# 6. 설치 헬퍼: SHA-256 실패 폐쇄·정상 설치·Zip Slip
# ---------------------------------------------------------------------------


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return bio.getvalue()


def _sums(zip_data: bytes, name: str = "obscura-x86_64-windows.zip", digest: str | None = None) -> str:
    d = digest or hashlib.sha256(zip_data).hexdigest()
    return f"{'a' * 64}  other-file.zip\n{d}  {name}\n"


class FakeHTTPResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self._bio = io.BytesIO(data)
        self.status = status
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._bio.read(n)

    def close(self) -> None:
        self.closed = True


class TestObscuraInstaller(unittest.TestCase):
    def _official_like_zip(self) -> bytes:
        return _zip_bytes(
            {
                "obscura.exe": b"MZ-MOCK-OBSCURA",
                "obscura-worker.exe": b"MZ-MOCK-WORKER",
                "vcruntime140.dll": b"DLL",
                "vcruntime140_1.dll": b"DLL1",
            }
        )

    def test_parse_sha256sums_and_rejects_malformed_or_conflicting(self) -> None:
        from aki_agent.obscura_installer import ObscuraInstallError, parse_sha256sums

        good = "a" * 64 + "  one.zip\n" + "b" * 64 + " *two.zip\n"
        parsed = parse_sha256sums(good)
        self.assertEqual(parsed["one.zip"], "a" * 64)
        self.assertEqual(parsed["two.zip"], "b" * 64)
        for bad in (
            "not-a-hash  one.zip\n",
            "a" * 64 + "  ../evil.zip\n",
            "a" * 64 + "  same.zip\n" + "b" * 64 + "  same.zip\n",
            "",
        ):
            with self.assertRaises(ObscuraInstallError, msg=bad[:40]):
                parse_sha256sums(bad)

    def test_sha256_match_installs_files(self) -> None:
        from aki_agent.obscura_installer import verify_and_extract_obscura_zip

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            zip_data = self._official_like_zip()
            zp = tmp / "obscura-x86_64-windows.zip"
            zp.write_bytes(zip_data)
            digest = hashlib.sha256(zip_data).hexdigest()
            dest = tmp / "tools" / "obscura"
            result = verify_and_extract_obscura_zip(
                zp, _sums(zip_data), dest, expected_sha256=digest
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["version"], "0.3.0")
            self.assertEqual(Path(result["path"]), (dest / "obscura.exe").resolve())
            self.assertEqual((dest / "obscura.exe").read_bytes(), b"MZ-MOCK-OBSCURA")
            self.assertEqual((dest / "obscura-worker.exe").read_bytes(), b"MZ-MOCK-WORKER")
            self.assertEqual((dest / "vcruntime140.dll").read_bytes(), b"DLL")
            self.assertEqual(set(result["files"]), {
                "obscura.exe", "obscura-worker.exe", "vcruntime140.dll", "vcruntime140_1.dll"
            })
            self.assertFalse((dest.parent / "obscura.staging").exists())

    def test_sha256_mismatch_fails_closed_zero_extraction(self) -> None:
        from aki_agent.obscura_installer import ObscuraInstallError, verify_and_extract_obscura_zip

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            zip_data = self._official_like_zip()
            zp = tmp / "obscura-x86_64-windows.zip"
            zp.write_bytes(zip_data)
            wrong = "0" * 64 if hashlib.sha256(zip_data).hexdigest() != "0" * 64 else "1" * 64
            dest = tmp / "tools" / "obscura"
            with mock.patch("aki_agent.obscura_installer._safe_extract_zip") as extract_mock:
                with self.assertRaises(ObscuraInstallError) as cm:
                    verify_and_extract_obscura_zip(
                        zp,
                        _sums(zip_data, digest=wrong),
                        dest,
                        expected_sha256=wrong,
                    )
                extract_mock.assert_not_called()
            self.assertFalse(dest.exists())
            self.assertIn("SHA-256", str(cm.exception))

            # 고정 해시와 SHA256SUMS가 달라도 추출 0건
            with mock.patch("aki_agent.obscura_installer._safe_extract_zip") as extract_mock2:
                with self.assertRaises(ObscuraInstallError):
                    verify_and_extract_obscura_zip(
                        zp,
                        _sums(zip_data),
                        dest,
                        expected_sha256=wrong,
                    )
                extract_mock2.assert_not_called()
            self.assertFalse(dest.exists())

    def test_zip_slip_and_missing_exe_are_blocked(self) -> None:
        from aki_agent.obscura_installer import ObscuraInstallError, verify_and_extract_obscura_zip

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bad_zip = _zip_bytes({"obscura.exe": b"EXE", "../evil.txt": b"EVIL"})
            zp = tmp / "bad.zip"
            zp.write_bytes(bad_zip)
            dest = tmp / "tools" / "obscura"
            with self.assertRaises(ObscuraInstallError):
                verify_and_extract_obscura_zip(
                    zp, _sums(bad_zip), dest, expected_sha256=hashlib.sha256(bad_zip).hexdigest()
                )
            self.assertFalse((tmp / "evil.txt").exists())
            self.assertFalse(dest.exists())

            abs_zip = _zip_bytes({"obscura.exe": b"EXE", "/tmp/aki-abs-evil.txt": b"EVIL"})
            zp2 = tmp / "abs.zip"
            zp2.write_bytes(abs_zip)
            with self.assertRaises(ObscuraInstallError):
                verify_and_extract_obscura_zip(
                    zp2, _sums(abs_zip), dest, expected_sha256=hashlib.sha256(abs_zip).hexdigest()
                )
            self.assertFalse(dest.exists())

            no_exe = _zip_bytes({"readme.txt": b"no exe"})
            zp3 = tmp / "noexe.zip"
            zp3.write_bytes(no_exe)
            with self.assertRaises(ObscuraInstallError):
                verify_and_extract_obscura_zip(
                    zp3, _sums(no_exe), dest, expected_sha256=hashlib.sha256(no_exe).hexdigest()
                )
            self.assertFalse(dest.exists())

    def test_full_install_downloads_official_urls_and_verifies(self) -> None:
        from aki_agent.obscura_installer import install_obscura

        zip_data = self._official_like_zip()
        digest = hashlib.sha256(zip_data).hexdigest()
        sums = _sums(zip_data, digest=digest)
        seen: list[str] = []

        def fake_urlopen(req, timeout=None):
            url = getattr(req, "full_url", str(req))
            seen.append(url)
            self.assertIn("https://github.com/h4ckf0r0day/obscura/releases/download/v0.3.0/", url)
            self.assertGreater(float(timeout), 0)
            if url.endswith("/SHA256SUMS"):
                return FakeHTTPResponse(sums.encode("utf-8"))
            if url.endswith("/obscura-x86_64-windows.zip"):
                return FakeHTTPResponse(zip_data)
            raise AssertionError(f"예상치 못한 URL: {url}")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dest = tmp / "tools" / "obscura"
            result = install_obscura(
                dest, expected_sha256=digest, urlopen_fn=fake_urlopen, timeout_s=5.0
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["sha256"], digest)
            self.assertEqual(result["bytes"], len(zip_data))
            self.assertTrue((dest / "obscura.exe").is_file())
            self.assertEqual(
                seen,
                [
                    "https://github.com/h4ckf0r0day/obscura/releases/download/v0.3.0/SHA256SUMS",
                    "https://github.com/h4ckf0r0day/obscura/releases/download/v0.3.0/obscura-x86_64-windows.zip",
                ],
            )

    def test_full_install_tampered_download_fails_closed(self) -> None:
        from aki_agent.obscura_installer import ObscuraInstallError, install_obscura

        good_zip = self._official_like_zip()
        digest = hashlib.sha256(good_zip).hexdigest()
        sums = _sums(good_zip, digest=digest)
        tampered = good_zip + b"TAMPER"

        def fake_urlopen(req, timeout=None):
            url = getattr(req, "full_url", str(req))
            if url.endswith("/SHA256SUMS"):
                return FakeHTTPResponse(sums.encode("utf-8"))
            return FakeHTTPResponse(tampered)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dest = tmp / "tools" / "obscura"
            with mock.patch("aki_agent.obscura_installer._safe_extract_zip") as extract_mock:
                with self.assertRaises(ObscuraInstallError) as cm:
                    install_obscura(dest, expected_sha256=digest, urlopen_fn=fake_urlopen, timeout_s=5.0)
                extract_mock.assert_not_called()
            self.assertFalse(dest.exists())
            self.assertIn("SHA-256", str(cm.exception))

    def test_install_rejects_other_version_and_official_pin_is_v030(self) -> None:
        from aki_agent.obscura_driver import OBSCURA_WINDOWS_ZIP_SHA256
        from aki_agent.obscura_installer import ObscuraInstallError, install_obscura

        self.assertEqual(OBSCURA_WINDOWS_ZIP_SHA256, "953de759aef7839876a03423cd905d64ad79a334be28bce4bc1cec642acea579")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ObscuraInstallError):
                install_obscura(Path(td) / "dest", version="9.9.9", urlopen_fn=lambda *a, **k: None)


if __name__ == "__main__":
    unittest.main()
