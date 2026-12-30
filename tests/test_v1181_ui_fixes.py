"""aki-agent v1.18.1 테스트 — 아키 UI 6건 통합 수정.

1. 버전/문서/예시 설정/README/PWA/체인지로그 계약(1.18.1)
2. 우하단 호출 팝업·진행 카드 제거 + 오브 단일 상태 표시(트레이 소스 계약)
3. 오브 테두리 파동(listening/thinking/speaking/working/idle) 렌더 차이 · 진행 아크/초소형 캡슐/높이/자동 숨김
4. compact_progress_label 순수 함수 · 진행 카드·HUD 게이지 슬림 상수
5. 앱 대화상자 비모달·최상단 설정(configure_app_dialog) + 트레이 exec() 금지 · HUD 최소화 hide/복귀
6. 초상 프레임 소스 확장 지점(set_avatar_frame_source / set_frame_source) · 최상단 재고정 일시정지
"""

from __future__ import annotations

import ast
import json
import os
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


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


def _img_bytes(pixmap) -> bytes:
    return bytes(pixmap.toImage().constBits())


# ---------------------------------------------------------------------------
# 1. 버전/문서 계약
# ---------------------------------------------------------------------------


class TestV1181Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.1")
        example = _example()
        self.assertEqual(example["version"], "1.18.1")
        self.assertIn("v1.18.1", example["hud"]["note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.18.1.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "wake_popup",
            "apply_wake_state",
            "테두리",
            "compact_progress_label",
            "캡슐",
            "configure_app_dialog",
            "WindowStaysOnTopHint",
            "비모달",
            "경고음",
            "hide_to_tray",
            "WindowMinimized",
            "set_avatar_frame_source",
            "frame(phase_ms)",
            "확장 지점",
            "보이스 전용",
            "정직한 한계",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.18.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.18.1.md", readme)
        for token in ("우하단 호출 팝업", "테두리", "초소형 다크 캡슐", "configure_app_dialog", "hide_to_tray", "확장 지점"):
            self.assertIn(token, readme, token)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.18.1", index)
        self.assertIn(">v1.18.1<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.18.1", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1181", sw)

    def test_voice_only_and_no_heavy_deps_preserved(self) -> None:
        def _strip_doc(src: str) -> str:
            tree = ast.parse(src)
            if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
                return "".join(src.splitlines(keepends=True)[tree.body[0].end_lineno :])
            return src

        mini_src = _strip_doc((PKG_ROOT / "aki_agent" / "mini_widget.py").read_text(encoding="utf-8"))
        progress_src = _strip_doc((PKG_ROOT / "aki_agent" / "progress.py").read_text(encoding="utf-8"))
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "chat_dlg"):
            self.assertNotIn(banned, mini_src, banned)
            self.assertNotIn(banned, progress_src, banned)
        for src in (mini_src, progress_src):
            self.assertNotIn("\nfrom PySide6", src)
            self.assertNotIn("\nimport PySide6", src)
        # 초상 애니메이션 인프라는 아직 넣지 않는다(확장 지점만) — 새 무거운 import 금지
        for heavy in ("QMovie", "QWebEngineView", "live2d", "imageio"):
            self.assertNotIn(heavy, mini_src)


# ---------------------------------------------------------------------------
# 2. 소스 계약 — 우하단 팝업/카드 제거 + 오브로 통합 + 대화상자 비모달
# ---------------------------------------------------------------------------


class TestV1181SourceContracts(unittest.TestCase):
    def test_tray_has_no_bottom_right_popup_or_progress_card(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for banned in (
            "create_wake_popup(",
            "wake_popup.",
            "wake_popup.show_popup",
            "create_progress_card(",
            "progress_card.",
        ):
            self.assertNotIn(banned, src, f"{banned!r} must not be used in tray runtime")
        for token in (
            "def _orb_apply_wake_state(state: str, label: str = \"\"",
            "mini.apply_wake_state(state)",
            "mini.raise_on_top()",
            "bridge.wake_state.connect(_on_wake_popup_state)",
            "mini.set_progress(snap.percent, snap.stage_label or snap.title or \"\", snap.state)",
            "mini.clear_progress()",
            "mini.set_topmost_paused(",
        ):
            self.assertIn(token, src, token)

    def test_tray_dialogs_are_non_modal_no_exec_loop(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        # 모달 QDialog.exec() 루프 금지 — 남은 것은 app.exec() 하나뿐이다.
        for banned in ("dlg.exec()", "edlg.exec()", "wake_dialog.exec()"):
            self.assertNotIn(banned, src)
        self.assertIn("app.exec()", src)
        for token in (
            "def configure_app_dialog(",
            "def _show_app_dialog(",
            "configure_app_dialog(dlg, topmost=topmost)",
            '_show_app_dialog(edlg, "voice_enroll")',
            '_show_app_dialog(dlg, "settings")',
            '_show_app_dialog(dlg, "env_check")',
            '_show_app_dialog(dlg, "approvals")',
            "self.setModal(False)",
        ):
            self.assertIn(token, src, token)
        # 내 목소리 3문장 등록 창이 오브 뒤에 깔리지 않게 최상단으로 올린다
        self.assertIn("WindowStaysOnTopHint", src)
        self.assertIn("apply_win32_topmost(int(dlg.winId()))", src)

    def test_hud_min_button_hides_instead_of_show_minimized(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8")
        self.assertIn("self.min_button.clicked.connect(self.hide_to_tray)", src)
        self.assertNotIn("self.min_button.clicked.connect(self.showMinimized)", src)
        self.assertNotIn("clicked.connect(self.showMinimized)", src)
        self.assertIn("def hide_to_tray(self)", src)
        self.assertIn("def changeEvent(self, event: Any)", src)
        self.assertIn("QEvent.Type.WindowStateChange", src)
        self.assertIn("Qt.WindowState.WindowMinimized", src)
        self.assertIn("def _hide_after_minimize(self)", src)

    def test_wake_popup_module_kept_for_compat_only(self) -> None:
        # 모듈은 하위 호환·기존 테스트용으로 남아 있다(트레이는 더 이상 쓰지 않는다).
        self.assertTrue((PKG_ROOT / "aki_agent" / "wake_popup.py").is_file())
        self.assertIn("aki_agent.wake_popup", (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 3. 순수 함수·상수
# ---------------------------------------------------------------------------


class TestV1181PureHelpers(unittest.TestCase):
    def test_compact_progress_label(self) -> None:
        from aki_agent.mini_widget import CAPSULE_MAX_CHARS, compact_progress_label

        self.assertEqual(compact_progress_label(42, "다운로드", "busy"), "42% 다운로드")
        self.assertEqual(compact_progress_label(42, "작업 중 42% — 다운로드 (3초)", "busy"), "42% 다운로드")
        self.assertEqual(compact_progress_label(None, "작업 중 단계 2/4 — 서버 켜는 중", "busy"), "서버 켜는 중")
        self.assertEqual(compact_progress_label(100, "", "done"), "완료")
        self.assertEqual(compact_progress_label(None, "", "failed"), "실패")
        self.assertEqual(compact_progress_label(7, "", "busy"), "7%")
        self.assertEqual(compact_progress_label(None, "", "busy"), "진행 중")
        # bool/이상값 안전 + 16자 상한
        self.assertEqual(compact_progress_label(True, "다운로드", "busy"), "다운로드")
        self.assertEqual(compact_progress_label(999, "아주 아주 아주 긴 다운로드 작업 이름", "busy"), "100% 아주 아주 아주 긴")
        long_out = compact_progress_label(None, "가" * 80, "busy")
        self.assertLessEqual(len(long_out), CAPSULE_MAX_CHARS)

    def test_orb_constants_and_slim_progress_card(self) -> None:
        from aki_agent import progress
        from aki_agent.mini_widget import (
            CAPSULE_EXTRA_HEIGHT,
            CAPSULE_HEIGHT,
            DEFAULT_WIDGET_HEIGHT,
            ORB_STATE_COLORS,
            WIDGET_BASE_COLORS,
        )

        self.assertEqual(ORB_STATE_COLORS["idle"], WIDGET_BASE_COLORS["idle"])
        self.assertEqual(ORB_STATE_COLORS["talking"], WIDGET_BASE_COLORS["talking"])
        self.assertEqual(ORB_STATE_COLORS["speaking"], WIDGET_BASE_COLORS["talking"])
        self.assertEqual(ORB_STATE_COLORS["working"], WIDGET_BASE_COLORS["working"])
        self.assertEqual(ORB_STATE_COLORS["listening"], "#38BDF8")
        self.assertEqual(ORB_STATE_COLORS["thinking"], "#A78BFA")
        self.assertEqual(CAPSULE_HEIGHT, 18)
        self.assertEqual(DEFAULT_WIDGET_HEIGHT + CAPSULE_EXTRA_HEIGHT, 138)
        # 진행 카드 슬림화
        self.assertEqual(progress.CARD_WIDTH, 200)
        qss = progress.build_progress_card_stylesheet()
        self.assertIn("max-height: 6px", qss)
        self.assertIn("min-height: 6px", qss)


# ---------------------------------------------------------------------------
# 4. Qt 오프스크린 — 오브 파동·진행 아크/캡슐·확장 지점
# ---------------------------------------------------------------------------


class TestV1181OrbQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def test_orb_wake_states_ripple_and_render_differs(self) -> None:
        from aki_agent.mini_widget import create_mini_widget

        widget = create_mini_widget()
        try:
            widget.show_widget()
            self.app.processEvents()
            widget.apply_appearance_state({"base": "idle", "emotion": "neutral", "rms": 0.0})
            widget.portrait._phase = 1.3
            checksums: dict[str, bytes] = {}
            for state in ("idle", "listening", "thinking", "speaking", "working"):
                widget.apply_wake_state(state)
                if state == "idle":
                    self.assertEqual(widget.wake_activity(), "idle")
                else:
                    self.assertEqual(widget.wake_activity(), state)
                widget.portrait._phase = 1.3
                widget.portrait.update()
                self.app.processEvents()
                pm = widget.portrait.grab()
                self.assertFalse(pm.isNull(), state)
                checksums[state] = _img_bytes(pm)
            # 상태별로 실제 그림이 달라야 한다(파동 색·모양)
            self.assertNotEqual(checksums["idle"], checksums["listening"])
            self.assertNotEqual(checksums["listening"], checksums["thinking"])
            self.assertNotEqual(checksums["thinking"], checksums["speaking"])
            self.assertNotEqual(checksums["speaking"], checksums["working"])
            self.assertNotEqual(checksums["idle"], checksums["working"])
            # idle로 돌아오면 외형 기본 상태(talking)로 복귀
            widget.apply_appearance_state({"base": "talking", "emotion": "neutral", "rms": 0.5})
            widget.apply_wake_state("thinking")
            self.assertEqual(widget.wake_activity(), "thinking")
            widget.apply_wake_state("idle")
            self.assertEqual(widget.wake_activity(), "talking")
            # 오브 전체 렌더 예외 없음
            self.assertFalse(widget.grab().isNull())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_progress_arc_capsule_size_and_auto_hide(self) -> None:
        from aki_agent.mini_widget import CAPSULE_EXTRA_HEIGHT, DEFAULT_WIDGET_HEIGHT, create_mini_widget

        widget = create_mini_widget()
        try:
            widget.show_widget()
            self.app.processEvents()
            self.assertEqual(widget.height(), DEFAULT_WIDGET_HEIGHT)
            self.assertFalse(widget.status_capsule.isVisible())
            base_pm = _img_bytes(widget.portrait.grab())

            widget.set_progress(42, "다운로드", "busy")
            self.app.processEvents()
            self.assertTrue(widget.is_progress_active())
            self.assertTrue(widget.status_capsule.isVisible())
            self.assertEqual(widget.height(), DEFAULT_WIDGET_HEIGHT + CAPSULE_EXTRA_HEIGHT)
            self.assertIn("42%", widget.progress_text())
            self.assertIn("다운로드", widget.progress_text())
            self.assertEqual(widget.portrait.progress(), ("busy", 42))
            self.assertNotEqual(_img_bytes(widget.portrait.grab()), base_pm)
            self.assertFalse(widget._progress_hide_timer.isActive())

            # 퍼센트 없음 → 불확정 회전 호 + 캡슐 문구
            widget.set_progress(None, "단계 2/4 — 서버 켜는 중", "busy")
            self.app.processEvents()
            self.assertEqual(widget.portrait.progress(), ("busy", None))
            self.assertIn("서버 켜는", widget.progress_text())

            # 완료 → '완료' 캡슐 + 3초 자동 숨김 타이머
            widget.set_progress(100, "", "done")
            self.app.processEvents()
            self.assertEqual(widget.progress_text(), "완료")
            self.assertTrue(widget._progress_hide_timer.isActive())
            widget._progress_hide_timer.timeout.emit()
            self.app.processEvents()
            self.assertFalse(widget.is_progress_active())
            self.assertEqual(widget.height(), DEFAULT_WIDGET_HEIGHT)
            self.assertEqual(widget.portrait.progress(), ("", None))

            # 실패 → '실패'
            widget.set_progress(None, "", "failed")
            self.app.processEvents()
            self.assertEqual(widget.progress_text(), "실패")
            widget.clear_progress()
            self.app.processEvents()
            self.assertFalse(widget._progress_hide_timer.isActive())
            # 알 수 없는 상태는 숨김
            widget.set_progress(10, "x", "idle")
            self.assertFalse(widget.is_progress_active())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_avatar_frame_source_extension_point(self) -> None:
        from PySide6.QtGui import QColor, QPixmap

        from aki_agent.mini_widget import create_mini_widget

        class _AnimatedSource:
            def __init__(self) -> None:
                self.phases: list[float] = []
                self._frames = []
                for color in ("#FF3366", "#33CCFF"):
                    pm = QPixmap(64, 64)
                    pm.fill(QColor(color))
                    self._frames.append(pm)

            def frame(self, phase_ms: float):
                self.phases.append(float(phase_ms))
                return self._frames[int(phase_ms // 100) % 2]

            def has_frame(self) -> bool:
                return True

        widget = create_mini_widget()
        try:
            widget.show_widget()
            self.app.processEvents()
            src = _AnimatedSource()
            self.assertTrue(widget.set_avatar_frame_source(src))
            self.assertTrue(widget.has_avatar_pixmap())
            widget.portrait._phase = 0.9
            pm = widget.portrait.grab()
            self.assertFalse(pm.isNull())
            self.assertTrue(src.phases, "frame source must be queried during paint")
            # 잘못된 소스는 거부하고 기존 초상 유지
            self.assertFalse(widget.set_avatar_frame_source(object()))
            # None으로 되돌리면 정지 PNG 소스로 복귀
            self.assertTrue(widget.set_avatar_frame_source(None))
            self.assertTrue(widget.has_avatar_pixmap())
            widget.reload_avatar()
            self.assertTrue(widget.has_avatar_pixmap())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_topmost_pause_for_dialogs(self) -> None:
        from aki_agent.mini_widget import create_mini_widget

        widget = create_mini_widget()
        try:
            widget.show_widget()
            self.app.processEvents()
            self.assertFalse(widget.is_topmost_paused())
            widget.set_topmost_paused(True)
            self.assertTrue(widget.is_topmost_paused())
            # 일시정지 중에는 최상단 재고정을 건너뛴다(대화상자를 덮지 않는다)
            self.assertFalse(widget.raise_on_top())
            widget.set_topmost_paused(False)
            self.assertFalse(widget.is_topmost_paused())
        finally:
            widget.dispose()
            self.app.processEvents()


# ---------------------------------------------------------------------------
# 5. Qt 오프스크린 — 대화상자 비모달 설정 + HUD 숨김/복귀
# ---------------------------------------------------------------------------


class TestV1181DialogAndHudQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def test_configure_app_dialog_non_modal_topmost(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QDialog

        from aki_agent.tray_app import configure_app_dialog

        dlg = QDialog()
        try:
            configure_app_dialog(dlg, topmost=True)
            self.assertFalse(dlg.isModal())
            self.assertEqual(dlg.windowModality(), Qt.WindowModality.NonModal)
            self.assertTrue(bool(dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            self.assertTrue(dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))
            dlg.show()
            self.app.processEvents()
            self.assertTrue(dlg.isVisible())
            dlg.close()
            self.app.processEvents()
        finally:
            pass

    def test_hud_minimize_hides_and_restores(self) -> None:
        from PySide6.QtCore import Qt

        from aki_agent.hud_window import create_hud_window

        win = create_hud_window(lambda: {}, refresh_ms=1500, base_dir=PKG_ROOT)
        try:
            win.show()
            self.app.processEvents()
            self.assertTrue(win.isVisible())
            # v1.18.1: 나전 게이지 슬림화(34→26px)
            self.assertEqual(win.gauges["CPU"].height(), 26)
            # 최소화 버튼 → OS 최소화 대신 hide()
            win.min_button.click()
            self.app.processEvents()
            self.assertFalse(win.isVisible())
            self.assertFalse(bool(win.windowState() & Qt.WindowState.WindowMinimized))
            # 트레이 토글·show_and_raise 복귀
            win.show_and_raise()
            self.app.processEvents()
            self.assertTrue(win.isVisible())
            self.assertFalse(bool(win.windowState() & Qt.WindowState.WindowMinimized))
            # OS가 최소화(showMinimized)해도 잔상 없이 hide()된다
            win.showMinimized()
            self.app.processEvents()
            self.app.processEvents()
            self.assertFalse(win.isVisible())
            win.show_and_raise()
            self.app.processEvents()
            self.assertTrue(win.isVisible())
            self.assertFalse(bool(win.windowState() & Qt.WindowState.WindowMinimized))
        finally:
            win.dispose()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
