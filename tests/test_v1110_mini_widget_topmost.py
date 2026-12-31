"""aki-agent v1.11.0 테스트 — 시계 위 투명 미니 위젯 + 부르면 최상단 오버레이.

1. 버전/문서/예시 설정/스펙 계약(1.11.0) + v1.2.0 보이스 전용 회귀 없음 + 새 무거운 의존성 없음
2. HudConfig·좌표 계산(우하단 availableGeometry 시계 위)·위치 저장/복원/클램프·config.hud 검증/저장
3. Win32 최상단·클릭 투과 헬퍼: 상수(NOACTIVATE/HWND_TOPMOST)·mocked ctypes 호출·Linux 안전 폴백
4. 미니 위젯 소스 계약·순수 함수·PySide6 오프스크린 생성(프레임리스·투명·StaysOnTop·Tool·텍스트 입력 0개)
5. 드래그 위치 저장/복원, 클릭 → HUD 토글, 우클릭 메뉴(승인 대기 N건·항상 위·클릭 투과·숨기기)
6. AppearanceBridge idle → working → talking 구독(상태·감정·RMS·프로토타입 키 안전)
7. click_through 플래그 토글(기본 false → true → false)
8. wake_popup 최상단 헬퍼 연계(소스 계약 + 오프스크린 raise_on_top·타이머 시작/정지)
9. 트레이 `🧸 미니 위젯 표시` 토글·`TrayController.hud_settings/update_hud_settings`
"""

from __future__ import annotations

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _strip_module_docstring(src: str) -> str:
    tree = ast.parse(src)
    if not tree.body:
        return src
    first = tree.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        lines = src.splitlines(keepends=True)
        return "".join(lines[first.end_lineno :])
    return src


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
# 1. 버전/문서/예시 설정/스펙 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV1110Contract(unittest.TestCase):
    def test_version_example_config_changelog_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.19.1")
        example = _example()
        self.assertEqual(example["version"], "1.19.1")

        hud = example["hud"]
        self.assertTrue(hud["mini_widget_enabled"])
        self.assertTrue(hud["always_on_top"])
        self.assertFalse(hud["click_through"])
        self.assertIsNone(hud["widget_x"])
        self.assertIsNone(hud["widget_y"])
        self.assertEqual(hud["topmost_refresh_ms"], 1000)
        self.assertIn("독점 전체화면", hud["note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.11.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "미니 위젯",
            "작업표시줄 시계",
            "HWND_TOPMOST",
            "SWP_NOACTIVATE",
            "raise_on_top",
            "click_through",
            "WS_EX_TRANSPARENT",
            "exclusive fullscreen",
            "독점 전체화면",
            "🧸 미니 위젯 표시",
            "보이스 전용",
        ):
            self.assertIn(token, text)

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.mini_widget", spec)
        self.assertIn("aki_agent.topmost", spec)

        # 새 모듈은 표준 라이브러리 + 기존 모듈만 사용한다(PySide6는 함수 안 지연 import).
        for name in ("mini_widget.py", "topmost.py"):
            src = (PKG_ROOT / "aki_agent" / name).read_text(encoding="utf-8")
            for forbidden_top in ("\nimport torch", "\nimport numpy", "\nfrom PySide6", "\nimport PySide6", "\nimport requests"):
                self.assertNotIn(forbidden_top, src, f"{name}: {forbidden_top!r}")
            self.assertNotIn("\nimport PySide6", src)

        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        active_lines = [ln.strip() for ln in req.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        for banned in ("PySide6", "playwright", "torch", "numpy", "uiautomation"):
            self.assertFalse(any(banned.lower() in ln.lower() for ln in active_lines), banned)

    def test_readme_and_config_load(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.1", readme)
        self.assertIn("v1.11.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.11.0.md", readme)
        for token in (
            "미니 위젯",
            "작업표시줄 시계",
            "raise_on_top",
            "HWND_TOPMOST",
            "SWP_NOACTIVATE",
            "click_through",
            "WS_EX_TRANSPARENT",
            "🧸 미니 위젯 표시",
            "exclusive fullscreen",
            "보이스 전용",
        ):
            self.assertIn(token, readme, token)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.version, "1.19.1")
            self.assertTrue(cfg.hud["mini_widget_enabled"])
            self.assertTrue(cfg.hud["always_on_top"])
            self.assertFalse(cfg.hud["click_through"])
            self.assertEqual(cfg.hud["topmost_refresh_ms"], 1000)

            # v1.10.0 사용자 설정에도 hud 기본값이 병합된다.
            _copy_config_tree(root, agent_json={"version": "1.10.0", "hud": {"click_through": True}})
            cfg2 = load_config(base_dir=root)
            self.assertTrue(cfg2.hud["mini_widget_enabled"])
            self.assertTrue(cfg2.hud["click_through"])

    def test_v120_voice_only_regression(self) -> None:
        mini_code = _strip_module_docstring((PKG_ROOT / "aki_agent" / "mini_widget.py").read_text(encoding="utf-8"))
        popup_code = _strip_module_docstring((PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8"))
        topmost_code = _strip_module_docstring((PKG_ROOT / "aki_agent" / "topmost.py").read_text(encoding="utf-8"))
        tray_code = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")

        # 미니 위젯·최상단 헬퍼에는 텍스트 입력 위젯·대화창이 전혀 없다(v1.2.0 보이스 전용).
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "chat_dlg", "대화창 열기"):
            self.assertNotIn(banned, mini_code, banned)
            self.assertNotIn(banned, topmost_code, banned)
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "chat_dlg", "chat_btn"):
            self.assertNotIn(banned, popup_code, banned)
        self.assertNotIn('QPushButton("대화창 열기")', popup_code)
        # 팝업은 activateWindow로 포커스를 빼앗지 않는다(v1.11.0 최상단은 NOACTIVATE).
        self.assertNotIn(".activateWindow(", popup_code)
        self.assertIn("self.pin_btn = QPushButton", popup_code)
        for banned in ("chat_dlg = QDialog", "act_chat", "QTextEdit", "self.chat_btn"):
            self.assertNotIn(banned, tray_code, banned)
        self.assertNotIn('QAction("대화창 열기"', tray_code)
        # v1.2.0 호출 팝업 메뉴·음성 경로 유지
        self.assertIn('act_wake_open = QAction("🪟 아키 팝업 열기", menu)', tray_code)
        self.assertIn("conv = WakeConversation(", tray_code)


# ---------------------------------------------------------------------------
# 2. HudConfig · 좌표 · config.hud 저장/검증 (순수 함수)
# ---------------------------------------------------------------------------


class TestHudConfigAndPositionPure(unittest.TestCase):
    def test_hud_config_defaults_and_clamps(self) -> None:
        from aki_agent.mini_widget import HudConfig, clamp_topmost_refresh_ms, load_hud_config

        cfg = HudConfig()
        self.assertTrue(cfg.mini_widget_enabled)
        self.assertTrue(cfg.always_on_top)
        self.assertFalse(cfg.click_through)
        self.assertIsNone(cfg.widget_x)
        self.assertIsNone(cfg.widget_y)
        self.assertEqual(cfg.topmost_refresh_ms, 1000)
        self.assertEqual(cfg.to_dict()["topmost_refresh_ms"], 1000)

        # 문자열 bool·범위 밖 주기·잘못된 좌표도 안전하게 정리
        cfg2 = load_hud_config(
            {
                "hud": {
                    "mini_widget_enabled": "false",
                    "always_on_top": 0,
                    "click_through": "true",
                    "widget_x": "123.4",
                    "widget_y": None,
                    "topmost_refresh_ms": 999999,
                }
            }
        )
        self.assertFalse(cfg2.mini_widget_enabled)
        self.assertFalse(cfg2.always_on_top)
        self.assertTrue(cfg2.click_through)
        self.assertEqual(cfg2.widget_x, 123)
        self.assertIsNone(cfg2.widget_y)
        self.assertEqual(cfg2.topmost_refresh_ms, 10000)

        self.assertEqual(clamp_topmost_refresh_ms(1), 100)
        self.assertEqual(clamp_topmost_refresh_ms(1000), 1000)
        self.assertEqual(clamp_topmost_refresh_ms(999999), 10000)
        self.assertEqual(clamp_topmost_refresh_ms("bad"), 1000)
        self.assertEqual(clamp_topmost_refresh_ms(True), 1000)
        self.assertEqual(clamp_topmost_refresh_ms(float("nan")), 1000)
        self.assertEqual(clamp_topmost_refresh_ms(None), 1000)

        # 알 수 없는/깨진 입력에도 기본값
        for bad in (None, {}, "x", [], {"hud": "broken"}, {"hud": {"mini_widget_enabled": object()}}):
            c = load_hud_config(bad)
            self.assertIsInstance(c, HudConfig)
        # 프로토타입 키 값은 기본값으로 떨어진다.
        proto = load_hud_config({"hud": {"mini_widget_enabled": "__proto__", "always_on_top": "constructor"}})
        self.assertTrue(proto.mini_widget_enabled)
        self.assertTrue(proto.always_on_top)

    def test_default_position_top_center(self) -> None:
        """v1.12.1: 기본 좌표는 화면 위 가운데(가로 중앙, 상단 12px) — v1.11.x 우하단에서 이동."""
        from aki_agent.mini_widget import (
            DEFAULT_TOP_MARGIN,
            DEFAULT_WIDGET_HEIGHT,
            DEFAULT_WIDGET_WIDTH,
            compute_default_position,
        )

        geo = (0, 0, 1920, 1040)  # 1080 - 작업표시줄 40
        x, y = compute_default_position(geo)
        self.assertEqual(x, (1920 - DEFAULT_WIDGET_WIDTH) // 2)
        self.assertEqual(y, DEFAULT_TOP_MARGIN)
        self.assertEqual(DEFAULT_TOP_MARGIN, 12)
        # 화면 안(가로 중앙·위쪽 여백)에 있고 작업표시줄 영역을 침범하지 않는다
        self.assertGreaterEqual(x, 0)
        self.assertLessEqual(x + DEFAULT_WIDGET_WIDTH, 1920)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(y + DEFAULT_WIDGET_HEIGHT, 1040)

        # QRect 유사 객체(availableGeometry)도 같은 결과
        class _Geo:
            def x(self):
                return 0

            def y(self):
                return 0

            def width(self):
                return 1920

            def height(self):
                return 1040

        self.assertEqual(compute_default_position(_Geo()), (x, y))

        # 보조 모니터(왼쪽, 음수 x)에서도 그 모니터 가로 중앙
        self.assertEqual(compute_default_position((-1920, 0, 1920, 1040)), (x - 1920, y))

        # 작은 화면: 화면 밖으로 나가지 않고 (0, 0)에 붙는다
        self.assertEqual(compute_default_position((0, 0, 80, 100), 88, 112, 10), (0, 0))

    def test_resolve_position_restore_and_clamp(self) -> None:
        from aki_agent.mini_widget import HudConfig, clamp_to_geometry, resolve_widget_position

        geo = (0, 0, 1920, 1040)
        # 저장된 위치 복원
        saved = HudConfig(widget_x=500, widget_y=300)
        self.assertEqual(resolve_widget_position(saved, geo, 88, 112), (500, 300))
        # 화면 밖 저장값은 가용 영역 안으로 클램프
        self.assertEqual(resolve_widget_position(HudConfig(widget_x=99999, widget_y=99999), geo, 88, 112), (1920 - 88, 1040 - 112))
        self.assertEqual(resolve_widget_position(HudConfig(widget_x=-500, widget_y=-500), geo, 88, 112), (0, 0))
        # 한쪽 좌표만 있으면 기본 우하단
        self.assertEqual(
            resolve_widget_position(HudConfig(widget_x=500, widget_y=None), geo, 88, 112),
            resolve_widget_position(HudConfig(), geo, 88, 112),
        )
        self.assertEqual(clamp_to_geometry("bad", None, 88, 112, geo), (0, 0))
        # 모니터 원점이 (0,0)이 아닌 경우(작업표시줄 상단·좌측 배치)
        self.assertEqual(clamp_to_geometry(-100, 5, 88, 112, (0, 40, 1920, 1040)), (0, 40))

    def test_update_hud_config_roundtrip_preserves_other_keys(self) -> None:
        from aki_agent.config import ConfigError, load_config, update_hud_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.10.0", "user_custom": "keep-me"})
            changed = update_hud_config(
                base_dir=root,
                always_on_top=False,
                click_through=True,
                widget_x=321,
                widget_y=456,
                topmost_refresh_ms=500,
            )
            self.assertEqual(
                changed,
                {
                    "always_on_top": False,
                    "click_through": True,
                    "widget_x": 321,
                    "widget_y": 456,
                    "topmost_refresh_ms": 500,
                },
            )
            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertEqual(data["hud"]["always_on_top"], False)
            self.assertEqual(data["hud"]["click_through"], True)
            self.assertEqual(data["hud"]["widget_x"], 321)
            self.assertEqual(data["hud"]["widget_y"], 456)
            self.assertEqual(data["hud"]["topmost_refresh_ms"], 500)
            self.assertEqual(data["hud"]["topmost_refresh_ms"], 500)
            # 예시 설정 기본값(mini_widget_enabled=true)은 로드 시 병합되어 유지된다
            cfg = load_config(base_dir=root)
            self.assertTrue(cfg.hud["mini_widget_enabled"])
            self.assertFalse(cfg.hud["always_on_top"])
            self.assertTrue(cfg.hud["click_through"])
            self.assertEqual(cfg.hud["widget_x"], 321)
            self.assertEqual(cfg.hud["widget_y"], 456)
            self.assertEqual(cfg.hud["topmost_refresh_ms"], 500)

            # mini_widget_enabled 토글·주기 클램프
            update_hud_config(base_dir=root, mini_widget_enabled=False, topmost_refresh_ms=999999)
            cfg2 = load_config(base_dir=root)
            self.assertFalse(cfg2.hud["mini_widget_enabled"])
            self.assertEqual(cfg2.hud["topmost_refresh_ms"], 10000)

    def test_validate_config_rejects_bad_hud_values(self) -> None:
        from aki_agent.config import ConfigError, load_config

        bad_cases = [
            {"hud": {"mini_widget_enabled": "yes"}},
            {"hud": {"always_on_top": 1}},
            {"hud": {"click_through": "false"}},
            {"hud": {"topmost_refresh_ms": 5}},
            {"hud": {"topmost_refresh_ms": "abc"}},
            {"hud": {"topmost_refresh_ms": True}},
            {"hud": {"widget_x": "10"}},
            {"hud": {"widget_y": 1.5}},
        ]
        for bad in bad_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json=bad)
                with self.assertRaises(ConfigError, msg=str(bad)):
                    load_config(base_dir=root)


# ---------------------------------------------------------------------------
# 3. Win32 최상단·클릭 투과 헬퍼
# ---------------------------------------------------------------------------


class _FakeUser32:
    def __init__(self, *, swp_result: object = 1, ex_style: int = 0) -> None:
        self.swp_calls: list[tuple] = []
        self.set_long_calls: list[tuple] = []
        self.ex_style = ex_style
        self.swp_result = swp_result

    def SetWindowPos(self, *args):  # noqa: N802
        self.swp_calls.append(args)
        if isinstance(self.swp_result, Exception):
            raise self.swp_result
        return self.swp_result

    def GetWindowLongPtrW(self, hwnd, index):  # noqa: N802
        self.last_get = (hwnd, index)
        return self.ex_style

    def SetWindowLongPtrW(self, hwnd, index, value):  # noqa: N802
        self.set_long_calls.append((hwnd, index, value))
        self.ex_style = value
        return value


class _FakeCtypes:
    def __init__(self, user32: _FakeUser32) -> None:
        self.windll = SimpleNamespace(user32=user32)


class TestWin32TopmostHelpers(unittest.TestCase):
    def test_constants(self) -> None:
        from aki_agent import topmost

        self.assertEqual(topmost.HWND_TOPMOST, -1)
        self.assertEqual(topmost.SWP_NOSIZE, 0x0001)
        self.assertEqual(topmost.SWP_NOMOVE, 0x0002)
        self.assertEqual(topmost.SWP_NOACTIVATE, 0x0010)
        self.assertEqual(topmost.SWP_SHOWWINDOW, 0x0040)
        flags = topmost.TOPMOST_SWP_FLAGS
        for required in (
            topmost.SWP_NOMOVE,
            topmost.SWP_NOSIZE,
            topmost.SWP_NOACTIVATE,
            topmost.SWP_SHOWWINDOW,
        ):
            self.assertTrue(flags & required, hex(required))
        # 최상단 재고정은 포커스 활성화를 쓰지 않는다
        self.assertFalse(hasattr(topmost, "SetForegroundWindow"))
        self.assertIn("exclusive fullscreen", topmost.FULLSCREEN_LIMIT_NOTE_KO)
        self.assertIn("borderless fullscreen", topmost.FULLSCREEN_LIMIT_NOTE_KO)
        self.assertIn("독점 전체화면", topmost.FULLSCREEN_LIMIT_NOTE_KO)
        self.assertEqual(topmost.WS_EX_TRANSPARENT, 0x20)
        self.assertEqual(topmost.WS_EX_LAYERED, 0x80000)
        self.assertEqual(topmost.GWL_EXSTYLE, -20)

    def test_apply_win32_topmost_non_windows_safe_fallback(self) -> None:
        from aki_agent.topmost import apply_win32_topmost, set_win32_click_through

        fake_user32 = _FakeUser32()
        fake = _FakeCtypes(fake_user32)
        # Linux·기타 플랫폼에서는 ctypes를 건드리지 않고 False
        self.assertFalse(apply_win32_topmost(0x1234, ctypes_module=fake, platform_name="linux"))
        self.assertFalse(apply_win32_topmost(0x1234, ctypes_module=fake, platform_name="darwin"))
        self.assertEqual(fake_user32.swp_calls, [])
        self.assertFalse(set_win32_click_through(0x1234, True, ctypes_module=fake, platform_name="linux"))
        self.assertEqual(fake_user32.set_long_calls, [])
        # 잘못된 HWND도 안전하게 False
        self.assertFalse(apply_win32_topmost(0, ctypes_module=fake, platform_name="win32"))
        self.assertFalse(apply_win32_topmost(None, ctypes_module=fake, platform_name="win32"))
        self.assertFalse(apply_win32_topmost("abc", ctypes_module=fake, platform_name="win32"))
        self.assertEqual(fake_user32.swp_calls, [])

    def test_apply_win32_topmost_mocked_ctypes_uses_hwnd_topmost_noactivate(self) -> None:
        from aki_agent.topmost import (
            HWND_TOPMOST,
            SWP_NOACTIVATE,
            SWP_NOMOVE,
            SWP_NOSIZE,
            SWP_SHOWWINDOW,
            apply_win32_topmost,
        )

        fake_user32 = _FakeUser32(swp_result=1)
        fake = _FakeCtypes(fake_user32)
        ok = apply_win32_topmost(0x1234, ctypes_module=fake, platform_name="win32")
        self.assertTrue(ok)
        self.assertEqual(len(fake_user32.swp_calls), 1)
        args = fake_user32.swp_calls[0]
        self.assertEqual(args[0], 0x1234)
        self.assertEqual(args[1], HWND_TOPMOST)
        self.assertEqual(args[2:6], (0, 0, 0, 0))
        flags = args[6]
        self.assertTrue(flags & SWP_NOACTIVATE)
        self.assertTrue(flags & SWP_NOMOVE)
        self.assertTrue(flags & SWP_NOSIZE)
        self.assertTrue(flags & SWP_SHOWWINDOW)
        # 0 반환(실패)·예외도 False로 안전 처리
        self.assertFalse(
            apply_win32_topmost(0x1234, ctypes_module=_FakeCtypes(_FakeUser32(swp_result=0)), platform_name="win32")
        )
        self.assertFalse(
            apply_win32_topmost(
                0x1234,
                ctypes_module=_FakeCtypes(_FakeUser32(swp_result=RuntimeError("boom"))),
                platform_name="win32",
            )
        )
        # windll이 아예 없는 모듈도 False
        self.assertFalse(apply_win32_topmost(0x1234, ctypes_module=SimpleNamespace(), platform_name="win32"))

    def test_set_win32_click_through_mocked_ctypes(self) -> None:
        from aki_agent.topmost import (
            GWL_EXSTYLE,
            WS_EX_LAYERED,
            WS_EX_NOACTIVATE,
            WS_EX_TRANSPARENT,
            set_win32_click_through,
        )

        fake_user32 = _FakeUser32(ex_style=0)
        fake = _FakeCtypes(fake_user32)
        self.assertTrue(set_win32_click_through(0x2222, True, ctypes_module=fake, platform_name="win32"))
        self.assertEqual(len(fake_user32.set_long_calls), 1)
        hwnd, index, style = fake_user32.set_long_calls[0]
        self.assertEqual(hwnd, 0x2222)
        self.assertEqual(index, GWL_EXSTYLE)
        self.assertTrue(style & WS_EX_TRANSPARENT)
        self.assertTrue(style & WS_EX_LAYERED)
        self.assertTrue(style & WS_EX_NOACTIVATE)
        # 켠 뒤 SetWindowPos(NOACTIVATE·FRAMECHANGED)로 ex-style 반영
        self.assertTrue(len(fake_user32.swp_calls) >= 1)
        self.assertTrue(fake_user32.swp_calls[-1][6] & 0x0010)  # SWP_NOACTIVATE

        # 끄면 WS_EX_TRANSPARENT·NOACTIVATE 제거(레이어드는 유지)
        self.assertTrue(set_win32_click_through(0x2222, False, ctypes_module=fake, platform_name="win32"))
        _, _, off_style = fake_user32.set_long_calls[-1]
        self.assertFalse(off_style & WS_EX_TRANSPARENT)
        self.assertFalse(off_style & WS_EX_NOACTIVATE)
        self.assertTrue(off_style & WS_EX_LAYERED)

        # 실패·비Windows 안전 폴백
        self.assertFalse(set_win32_click_through(0, True, ctypes_module=fake, platform_name="win32"))

        class _BrokenUser32:
            def GetWindowLongPtrW(self, *_a):
                raise OSError("boom")

        broken = _FakeCtypes(_BrokenUser32())  # type: ignore[arg-type]
        self.assertFalse(set_win32_click_through(0x2222, True, ctypes_module=broken, platform_name="win32"))


# ---------------------------------------------------------------------------
# 4. 미니 위젯 순수 함수·소스 계약
# ---------------------------------------------------------------------------


class TestMiniWidgetPureAndSource(unittest.TestCase):
    def test_pure_helpers_and_labels(self) -> None:
        from aki_agent.mini_widget import (
            MINI_WIDGET_CONTEXT_LABELS,
            NAME_LABEL_TEXT,
            TOP_LEVEL_HINT_KO,
            format_pending_approvals_label,
            widget_tooltip_text,
        )

        self.assertEqual(NAME_LABEL_TEXT, "AKI")
        self.assertEqual(format_pending_approvals_label(0), "⏳ 승인 대기 (0건)")
        self.assertEqual(format_pending_approvals_label(3), "⏳ 승인 대기 (3건)")
        self.assertEqual(format_pending_approvals_label("7"), "⏳ 승인 대기 (7건)")
        self.assertEqual(format_pending_approvals_label("bad"), "⏳ 승인 대기 (0건)")
        self.assertEqual(format_pending_approvals_label(-5), "⏳ 승인 대기 (0건)")
        joined = " ".join(MINI_WIDGET_CONTEXT_LABELS)
        for token in ("HUD 상태창", "승인 대기", "항상 위 유지", "클릭 투과", "위젯 숨기기"):
            self.assertIn(token, joined)
        tip = widget_tooltip_text("talking", "happy")
        self.assertIn("AKI", tip)
        self.assertIn("말하는 중", tip)
        self.assertIn("기쁨", tip)
        self.assertIn("exclusive fullscreen", tip)
        self.assertIn("우클릭", tip)
        # 프로토타입 키도 안전한 기본값
        self.assertIn("대기", widget_tooltip_text("constructor", "__proto__"))
        self.assertIn("우클릭", TOP_LEVEL_HINT_KO)

    def test_source_contracts(self) -> None:
        mini_src = (PKG_ROOT / "aki_agent" / "mini_widget.py").read_text(encoding="utf-8")
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        popup_src = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        topmost_src = (PKG_ROOT / "aki_agent" / "topmost.py").read_text(encoding="utf-8")

        for token in (
            "Qt.WindowType.FramelessWindowHint",
            "Qt.WindowType.WindowStaysOnTopHint",
            "Qt.WindowType.Tool",
            "WA_TranslucentBackground",
            "WA_ShowWithoutActivating",
            "def create_mini_widget",
            "def raise_on_top",
            "def set_click_through",
            "def build_context_menu",
            "compute_default_position",
            "resolve_widget_position",
            "QMenu",
            "apply_win32_topmost",
            "set_win32_click_through",
            "raise_qt_topmost",
            "set_qt_click_through",
        ):
            self.assertIn(token, mini_src, token)
        # 클릭 투과 = Qt WindowTransparentForInput는 topmost.py 헬퍼에서 켠다
        self.assertIn("WindowTransparentForInput", topmost_src)
        self.assertIn("WS_EX_TRANSPARENT", topmost_src)
        self.assertIn("HWND_TOPMOST", topmost_src)
        self.assertIn("SWP_NOACTIVATE", topmost_src)

        # wake_popup: 최상단 헬퍼·주기 타이머 연계
        for token in (
            "def raise_on_top",
            "def set_topmost_refresh_ms",
            "def is_topmost_refresh_active",
            "def set_always_on_top",
            "self.raise_on_top()",
            "self._topmost_timer.stop()",
            "apply_win32_topmost",
            "WA_ShowWithoutActivating",
        ):
            self.assertIn(token, popup_src, token)

        # 트레이: 미니 위젯 토글 메뉴·always_on_top/click_through/위치 저장 연동
        for token in (
            'act_mini_widget = QAction("🧸 미니 위젯 표시", menu)',
            "act_mini_widget.setCheckable(True)",
            "act_mini_widget.triggered.connect",
            "menu.addAction(act_mini_widget)",
            "def _get_mini_widget",
            "def _show_mini_widget",
            "def _hide_mini_widget",
            "def _on_toggle_mini_widget",
            "def _on_mini_always_on_top",
            "def _on_mini_click_through",
            "def _on_mini_moved",
            "def _on_mini_hide",
            "controller.update_hud_settings(always_on_top=bool(enabled))",
            "controller.update_hud_settings(click_through=bool(enabled))",
            "controller.update_hud_settings(\n                widget_x=int(x), widget_y=int(y), position_version=POSITION_VERSION\n            )",
            "controller.update_hud_settings(mini_widget_enabled=enabled)",
            "def _on_wake_popup_state",
            "mini.apply_wake_state(state)",
            "mini.raise_on_top()",
            "mini.set_topmost_paused(",
            "create_mini_widget(",
            "pending_approvals=controller.pending_approval_count",
        ):
            self.assertIn(token, tray_src, token)
        # 시작 시 mini_widget_enabled(기본 true)면 표시
        self.assertIn("_start_mini_widget_if_enabled()", tray_src)


# ---------------------------------------------------------------------------
# 5~8. PySide6 오프스크린 테스트
# ---------------------------------------------------------------------------


def _ensure_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover - Qt 없는 환경
        raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover - Qt platform init 실패
        raise unittest.SkipTest(f"Qt platform init failed: {exc}")


class TestMiniWidgetQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def _screen_geo(self):
        geo = self.app.primaryScreen().availableGeometry()
        return (geo.x(), geo.y(), geo.width(), geo.height())

    def test_create_flags_voice_only_and_default_position(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

        from aki_agent.mini_widget import (
            DEFAULT_WIDGET_HEIGHT,
            DEFAULT_WIDGET_WIDTH,
            compute_default_position,
            create_mini_widget,
        )

        widget = create_mini_widget()
        try:
            flags = widget.windowFlags()
            self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
            self.assertTrue(flags & Qt.WindowType.Tool)
            self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            self.assertEqual(widget.width(), DEFAULT_WIDGET_WIDTH)
            self.assertEqual(widget.height(), DEFAULT_WIDGET_HEIGHT)
            self.assertEqual(widget.name_label.text(), "AKI")
            self.assertEqual(widget.status_dot.text(), "●")
            self.assertEqual(widget.findChildren(QLineEdit), [])
            self.assertEqual(widget.findChildren(QTextEdit), [])
            self.assertEqual(widget.findChildren(QPlainTextEdit), [])
            self.assertFalse(widget.is_click_through())
            self.assertTrue(widget.is_always_on_top())
            self.assertEqual(widget.topmost_refresh_interval_ms(), 1000)

            # 기본 위치는 주 모니터 availableGeometry 우하단 = 작업표시줄 시계 바로 위
            widget.show_widget()
            self.app.processEvents()
            self.assertTrue(widget.isVisible())
            expect = compute_default_position(self._screen_geo(), widget.width(), widget.height())
            self.assertEqual((widget.x(), widget.y()), expect)
            # 보이는 동안 최상단 재고정 타이머 동작
            self.assertTrue(widget.is_topmost_refresh_active())

            widget.hide_widget()
            self.app.processEvents()
            self.assertFalse(widget.isVisible())
            self.assertFalse(widget.is_topmost_refresh_active())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_drag_position_save_and_restore(self) -> None:
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        from aki_agent.mini_widget import create_mini_widget

        saved: list[tuple[int, int]] = []
        widget = create_mini_widget(on_position_changed=lambda x, y: saved.append((int(x), int(y))))
        try:
            widget.show_widget()
            self.app.processEvents()
            start_x, start_y = widget.x(), widget.y()
            # 좌클릭 누른 채 오른쪽·아래로 드래그 → 위치가 따라오고 놓으면 저장 콜백
            # (v1.12.1 기본 위치는 화면 위 가운데라 위로 드래그하면 화면 밖이라 아래로 이동시켜 검증)
            # (PySide6 QMouseEvent는 넘긴 QPointF를 공유하므로 이벤트를 하나씩 만즉시 전달한다)
            def _send(ev_type, gx, gy, button, buttons):
                global_pt = QPointF(float(gx), float(gy))
                local_pt = QPointF(20.0, 20.0)
                ev = QMouseEvent(ev_type, local_pt, global_pt, button, buttons, Qt.KeyboardModifier.NoModifier)
                if ev_type == QEvent.Type.MouseButtonPress:
                    widget.mousePressEvent(ev)
                elif ev_type == QEvent.Type.MouseMove:
                    widget.mouseMoveEvent(ev)
                else:
                    widget.mouseReleaseEvent(ev)

            _send(QEvent.Type.MouseButtonPress, start_x + 20, start_y + 20, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
            _send(QEvent.Type.MouseMove, start_x + 20 + 60, start_y + 20 + 40, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
            _send(QEvent.Type.MouseButtonRelease, start_x + 20 + 60, start_y + 20 + 40, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
            self.app.processEvents()
            self.assertEqual(len(saved), 1)
            new_x, new_y = saved[0]
            self.assertEqual(new_x, start_x + 60)
            self.assertEqual(new_y, start_y + 40)
            self.assertEqual(widget.config.widget_x, new_x)
            self.assertEqual(widget.config.widget_y, new_y)

            # 저장된 위치로 새 위젯을 만들면 같은 자리에서 시작
            restored = create_mini_widget(config={"hud": {"widget_x": new_x, "widget_y": new_y}})
            try:
                self.assertEqual((restored.x(), restored.y()), (new_x, new_y))
            finally:
                restored.dispose()
                self.app.processEvents()

            # 화면 밖 저장값은 가용 영역 안으로 클램프해 복원
            offscreen = create_mini_widget(config={"hud": {"widget_x": 999999, "widget_y": 999999}})
            try:
                gx, gy, gw, gh = self._screen_geo()
                self.assertEqual((offscreen.x(), offscreen.y()), (gx + gw - offscreen.width(), gy + gh - offscreen.height()))
            finally:
                offscreen.dispose()
                self.app.processEvents()
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_left_click_toggles_hud_and_context_menu(self) -> None:
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        from aki_agent.mini_widget import create_mini_widget

        clicks: list[str] = []
        widget = create_mini_widget(
            on_click=lambda: clicks.append("hud"),
            pending_approvals=lambda: 2,
        )
        try:
            widget.show_widget()
            self.app.processEvents()
            # 드래그 없는 좌클릭 → HUD 열기/토글 콜백
            g = QPointF(float(widget.x() + 10), float(widget.y() + 10))
            local_c = QPointF(10.0, 10.0)
            widget.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    local_c,
                    g,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            widget.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    local_c,
                    g,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.app.processEvents()
            self.assertEqual(clicks, ["hud"])

            menu = widget.build_context_menu()
            texts = [a.text() for a in menu.actions()]
            self.assertIn("📊 HUD 상태창", texts)
            self.assertIn("⏳ 승인 대기 (2건)", texts)
            self.assertIn("📌 항상 위 유지", texts)
            self.assertIn("🖱️ 클릭 투과", texts)
            self.assertIn("🙈 위젯 숨기기", texts)
            actions = widget._menu_actions
            self.assertTrue(actions["always_on_top"].isCheckable())
            self.assertTrue(actions["always_on_top"].isChecked())
            self.assertTrue(actions["click_through"].isCheckable())
            self.assertFalse(actions["click_through"].isChecked())

            # 메뉴의 항상 위 유지 해제 → 설정 콜백·StaysOnTop 플래그 해제
            flags_log: list[bool] = []
            widget.always_on_top_changed.connect(lambda v: flags_log.append(bool(v)))
            actions["always_on_top"].setChecked(False)
            self.app.processEvents()
            self.assertEqual(flags_log, [False])
            self.assertFalse(widget.is_always_on_top())
            self.assertFalse(bool(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            # 다시 켜면 플래그 복원
            actions["always_on_top"].setChecked(True)
            self.app.processEvents()
            self.assertTrue(bool(widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            widget.dispose()
            self.app.processEvents()
        finally:
            self.app.processEvents()

    def test_click_through_toggle_default_false(self) -> None:
        from PySide6.QtCore import Qt

        from aki_agent.mini_widget import create_mini_widget

        changes: list[bool] = []
        widget = create_mini_widget(on_toggle_click_through=lambda v: changes.append(bool(v)))
        try:
            widget.show_widget()
            self.app.processEvents()
            self.assertFalse(widget.is_click_through())
            self.assertFalse(bool(widget.windowFlags() & Qt.WindowType.WindowTransparentForInput))

            widget.set_click_through(True)
            self.app.processEvents()
            self.assertTrue(widget.is_click_through())
            self.assertTrue(bool(widget.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertTrue(widget.isVisible())

            widget.set_click_through(False)
            self.app.processEvents()
            self.assertFalse(widget.is_click_through())
            self.assertFalse(bool(widget.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertEqual(changes, [True, False])
            widget.dispose()
            self.app.processEvents()
        finally:
            self.app.processEvents()

    def test_appearance_bridge_state_and_rms_subscription(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge
        from aki_agent.mini_widget import create_mini_widget

        bridge = AppearanceBridge()
        widget = create_mini_widget(bridge=bridge)
        try:
            self.assertEqual(widget.current_appearance()["base"], "idle")
            self.assertEqual(widget.current_appearance()["emotion"], "neutral")
            self.assertEqual(widget.current_appearance()["rms"], 0.0)
            self.assertIn("대기", widget.status_text())

            # idle → working (감정·RMS 반영)
            msg = bridge.emit(base="working", emotion="sad", rms=0.5, duration_ms=4000)
            self.assertEqual(widget.current_appearance(), {"base": "working", "emotion": "sad", "rms": 0.5})
            self.assertEqual(widget.appearance_state, msg)
            self.assertIn("작업 중", widget.status_text())
            self.assertIn("슬픔", widget.status_text())

            # working → talking (RMS 클램프·감정 색)
            bridge.emit(base="talking", emotion="happy", rms=2.5, duration_ms=4000)
            self.assertEqual(widget.current_appearance(), {"base": "talking", "emotion": "happy", "rms": 1.0})
            self.assertIn("말하는 중", widget.status_text())
            self.assertIn("기쁨", widget.status_text())

            # 프로토타입 키·잘못된 값도 안전한 기본값으로
            widget.apply_appearance_state({"base": "constructor", "emotion": "__proto__", "rms": "bad"})
            self.assertEqual(widget.current_appearance(), {"base": "idle", "emotion": "neutral", "rms": 0.0})
            self.app.processEvents()
            # 타이머 클램프
            self.assertEqual(widget.set_topmost_refresh_ms(1), 100)
            self.assertEqual(widget.topmost_refresh_interval_ms(), 100)
            self.assertEqual(widget.set_topmost_refresh_ms(999999), 10000)
            widget.dispose()
            self.app.processEvents()
            # 해제 후 emit해도 예외 없음
            bridge.emit(base="talking", emotion="happy", rms=0.4)
        finally:
            self.app.processEvents()


class TestWakePopupTopmostQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()
        from aki_agent.wake_popup import create_wake_popup

        cls.create_wake_popup = staticmethod(create_wake_popup)

    def test_popup_raise_on_top_timer_and_no_activate(self) -> None:
        from PySide6.QtCore import Qt

        popup = self.create_wake_popup(PKG_ROOT)
        try:
            self.assertTrue(popup.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            self.assertTrue(popup.is_always_on_top())
            self.assertEqual(popup.topmost_refresh_interval_ms(), 1000)
            self.assertEqual(popup.set_topmost_refresh_ms(250), 250)
            self.assertEqual(popup.topmost_refresh_interval_ms(), 250)
            self.assertEqual(popup.set_topmost_refresh_ms(1), 100)
            self.assertEqual(popup.set_topmost_refresh_ms(999999), 10000)
            popup.set_topmost_refresh_ms(250)

            # 숨김 상태에서는 재고정 타이머 정지
            self.assertFalse(popup.is_topmost_refresh_active())

            popup.show_popup()
            self.app.processEvents()
            self.assertTrue(popup.isVisible())
            self.assertTrue(popup.is_topmost_refresh_active())
            # 비Windows(Linux)에서는 Win32 호출이 안전하게 False
            if os.name != "nt":
                self.assertFalse(popup.raise_on_top())

            popup.hide_popup()
            self.app.processEvents()
            self.assertFalse(popup.isVisible())
            self.assertFalse(popup.is_topmost_refresh_active())

            # always_on_top 끄면 타이머·최상단 재고정 중지
            popup.show_popup()
            self.app.processEvents()
            popup.set_always_on_top(False)
            self.assertFalse(popup.is_always_on_top())
            self.assertFalse(popup.is_topmost_refresh_active())
            self.assertFalse(popup.raise_on_top())
            popup.set_always_on_top(True)
            self.assertTrue(popup.is_topmost_refresh_active())
            popup.hide_popup()
            self.assertFalse(popup.is_topmost_refresh_active())
        finally:
            popup.hide_popup()
            popup.deleteLater()
            self.app.processEvents()


# ---------------------------------------------------------------------------
# 9. TrayController hud_settings / update_hud_settings
# ---------------------------------------------------------------------------


class TestTrayControllerV1110(unittest.TestCase):
    def _controller(self, root: Path, agent_json: dict | None = None):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        _copy_config_tree(root, agent_json=agent_json)
        cfg = load_config(base_dir=root)
        return TrayController(base_dir=root, cfg=cfg)

    def test_hud_settings_defaults_and_update_roundtrip(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctrl = self._controller(root, agent_json={"version": "1.10.0", "user_custom": "keep-me"})
            defaults = ctrl.hud_settings()
            self.assertEqual(
                defaults,
                {
                    "mini_widget_enabled": True,
                    "always_on_top": True,
                    "click_through": False,
                    "widget_x": None,
                    "widget_y": None,
                    "topmost_refresh_ms": 1000,
                    "avatar_path": "",
                    "position_version": 0,
                    "widget_anchor": "top_center",
                },
            )

            out = ctrl.update_hud_settings(
                mini_widget_enabled=False,
                always_on_top=False,
                click_through=True,
                widget_x=100,
                widget_y=200,
                topmost_refresh_ms=500,
            )
            self.assertFalse(out["mini_widget_enabled"])
            self.assertFalse(out["always_on_top"])
            self.assertTrue(out["click_through"])
            self.assertEqual(out["widget_x"], 100)
            self.assertEqual(out["widget_y"], 200)
            self.assertEqual(out["topmost_refresh_ms"], 500)
            # 런타임 cfg도 즉시 갱신
            self.assertEqual(ctrl.cfg.hud["always_on_top"], False)
            self.assertEqual(ctrl.cfg.hud["widget_x"], 100)

            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertEqual(data["hud"]["click_through"], True)
            self.assertEqual(data["hud"]["widget_x"], 100)
            cfg = load_config(base_dir=root)
            self.assertFalse(cfg.hud["mini_widget_enabled"])
            self.assertEqual(cfg.hud["topmost_refresh_ms"], 500)

            # 범위 밖 주기는 클램프 저장
            clamped = ctrl.update_hud_settings(topmost_refresh_ms=999999)
            self.assertEqual(clamped["topmost_refresh_ms"], 10000)

    def test_tray_menu_toggle_and_wake_popup_topmost_source(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        # 트레이 `🧸 미니 위젯 표시` 메뉴는 체크 토글이고, 토글 시 설정 저장 + 표시/숨김
        self.assertIn('act_mini_widget = QAction("🧸 미니 위젯 표시", menu)', tray_src)
        self.assertIn("act_mini_widget.setCheckable(True)", tray_src)
        self.assertIn('act_mini_widget.setChecked(bool(controller.hud_settings().get("mini_widget_enabled", True)))', tray_src)
        start = tray_src.index("def _on_toggle_mini_widget(checked: bool):")
        block = tray_src[start : start + 600]
        self.assertIn("controller.update_hud_settings(mini_widget_enabled=enabled)", block)
        self.assertIn("_show_mini_widget()", block)
        self.assertIn("_hide_mini_widget()", block)

        # v1.19.0: wake_popup 대신 화면 위 가운데 오브(미니 위젯)의 테두리 파동으로 상태를 표시한다
        idx = tray_src.index("def _on_wake_popup_state(state: str, label: str = \"\"):")
        state_block = tray_src[idx : idx + 500]
        self.assertIn("_orb_apply_wake_state(state, label)", state_block)
        orb_idx = tray_src.index("def _orb_apply_wake_state(state: str, label: str = \"\"")
        orb_block = tray_src[orb_idx : orb_idx + 600]
        self.assertIn("mini.apply_wake_state(state)", orb_block)
        self.assertIn("mini.raise_on_top()", orb_block)
        self.assertIn("bridge.wake_state.connect(_on_wake_popup_state)", tray_src)
        # 호출 팝업 표시 시 show_popup → raise_on_top
        popup_src = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        show_idx = popup_src.index("def show_popup(self) -> None:")
        show_block = popup_src[show_idx : show_idx + 400]
        self.assertIn("self.raise_on_top()", show_block)
        self.assertIn("self._topmost_timer", popup_src)


if __name__ == "__main__":
    unittest.main()
