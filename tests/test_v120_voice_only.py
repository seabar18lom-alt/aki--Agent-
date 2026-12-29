"""aki-agent v1.2.0 테스트 — 보이스 전용 전환(텍스트 대화창·'대화창 열기' 버튼 제거).

1. 버전/예시 설정/체인지로그/README 계약 (1.2.0)
2. 호출 팝업: chat_btn·open_chat_clicked·ghostBtn 제거, pin_btn·close_btn 유지, 듣는 중 부제 음성 전용
3. 트레이 앱 소스 계약: chat_dlg QDialog·act_chat 메뉴·_ChatInputEdit·chat_reply/audio_status 등 제거,
   트레이 더블클릭 → _wake_open_popup(), '🪟 아키 팝업 열기' 메뉴·호출어 음성 대화 경로 유지
4. 원격 API /api/chat(chat_handler) 및 TrayController._remote_chat·send_chat 경로는 유지(비UI)
5. PySide6 offscreen: 팝업 버튼 동작·레이아웃 + 호출어 → 응답 멘트 → STT 질문 → Brain 응답 → TTS 흐름
"""

from __future__ import annotations

import ast
import json
import os
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


def _tray_src() -> str:
    return (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")


def _popup_src() -> str:
    return (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")


def _strip_module_docstring(src: str) -> str:
    tree = ast.parse(src)
    if not tree.body:
        return src
    first = tree.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        lines = src.splitlines(keepends=True)
        return "".join(lines[first.end_lineno :])
    return src


class TestV120VersionAndDocs(unittest.TestCase):
    def test_version_example_and_changelog_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.15.2")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.15.2")
        changelog = PKG_ROOT / "CHANGELOG_v1.2.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        self.assertIn("보이스 전용", text)
        self.assertIn("대화창", text)

    def test_readme_describes_voice_only(self) -> None:
        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.15.2", readme)
        self.assertIn("보이스 전용", readme)
        # v0.7.3 역사 항목에는 당시 버튼 설명이 남아 있되, v1.2.0에서 제거됐다고 명시해야 한다.
        self.assertIn("v1.2.0에서 `대화창 열기`도 제거", readme)
        self.assertIn("하단 버튼은 **`📌 핀 고정` 하나**", readme)


class TestV120WakePopupSource(unittest.TestCase):
    def test_popup_module_has_no_chat_button_symbols(self) -> None:
        tree = ast.parse(_popup_src())
        names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        self.assertNotIn("chat_btn", names)
        src = _popup_src()
        code = _strip_module_docstring(src)
        self.assertNotIn("self.chat_btn", code)
        self.assertNotIn("open_chat_clicked", code)
        self.assertNotIn("QPushButton(\"대화창 열기\")", code)
        self.assertNotIn("ghostBtn", code)
        # 핀 고정·닫기 버튼은 유지
        self.assertIn("self.pin_btn = QPushButton", src)
        self.assertIn("self.close_btn = QToolButton()", src)

    def test_listening_subtitle_is_voice_only(self) -> None:
        from aki_agent.wake_popup import POPUP_SUBTITLES

        text = POPUP_SUBTITLES["listening"]
        self.assertIn("듣고 있어요", text)
        self.assertIn("말씀해", text)
        for banned in ("대화창", "입력", "채팅"):
            self.assertNotIn(banned, text)
        for key, value in POPUP_SUBTITLES.items():
            self.assertNotIn("대화창", value, f"POPUP_SUBTITLES[{key!r}] mentions 대화창")


class TestV120TrayAppSource(unittest.TestCase):
    def test_chat_dialog_and_menu_action_removed(self) -> None:
        src = _tray_src()
        tree = ast.parse(src)
        func_names = {
            n.name
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        for removed in (
            "_ChatInputEdit",
            "format_chat_bubble_html",
            "_scroll_chat_bottom",
            "_on_send",
            "_append_reply",
            "_on_stop_audio",
            "_on_replay_audio",
            "_on_audio_status",
        ):
            self.assertNotIn(removed, func_names, f"{removed} should be removed with the chat dialog")

        for banned in (
            "chat_dlg = QDialog",
            "chat_dlg.show",
            "chat_dlg.raise_",
            "chat_dlg.activateWindow",
            "act_chat",
            "QAction(\"대화 창 열기\"",
            "self.chat_btn",
            "wake_popup.open_chat_clicked",
            "bridge.chat_reply",
            "bridge.audio_status",
            "QTextEdit",
            "QTextCursor",
            "send_requested",
        ):
            self.assertNotIn(banned, src, f"{banned!r} should be removed")
        # QPlainTextEdit는 환경 점검·설정 창(호출어 멘트)에서 계속 쓴다.
        self.assertIn("QPlainTextEdit", src)

    def test_tray_menu_and_double_click_wake_popup_kept(self) -> None:
        src = _tray_src()
        self.assertIn('act_wake_open = QAction("🪟 아키 팝업 열기", menu)', src)
        self.assertIn("act_wake_open.triggered.connect(_wake_open_popup)", src)
        self.assertIn("menu.addAction(act_wake_toggle)", src)
        self.assertIn('act_wake_toggle = QAction(\'🎙️ "아키야" 음성 호출\', menu)', src)
        # 더블클릭은 대화창 대신 호출 팝업 열기
        self.assertIn("reason == QSystemTrayIcon.ActivationReason.DoubleClick", src)
        idx = src.index("tray.activated.connect(")
        block = src[idx : idx + 320]
        self.assertIn("_wake_open_popup()", block)
        self.assertNotIn("chat_dlg", block)

    def test_voice_flow_and_remote_chat_path_kept(self) -> None:
        src = _tray_src()
        # 호출어 음성 대화 경로
        self.assertIn("conv = WakeConversation(", src)
        self.assertIn("think_fn=controller.wake_chat_text", src)
        self.assertIn("speak_fn=_wake_speak", src)
        self.assertIn("def wake_chat_text(self, text: str) -> str:", src)
        self.assertIn("reply, _note = self.send_chat(text, speak=False)", src)
        # 원격 API / 폰 리모컨 채팅 핸들러는 UI가 아니므로 유지
        self.assertIn("chat_handler=self._remote_chat", src)
        self.assertIn("def _remote_chat(self, text: str, speak: bool)", src)
        remote_api_src = (PKG_ROOT / "aki_agent" / "remote_api.py").read_text(encoding="utf-8")
        self.assertIn("chat_handler", remote_api_src)

    def test_status_refresh_uses_tray_tooltip_only(self) -> None:
        src = _tray_src()
        start = src.index("def _refresh_status_views():")
        block = src[start : start + 260]
        self.assertIn("tray.setToolTip(controller.tooltip_text())", block)
        self.assertNotIn("lbl_badge", block)
        self.assertNotIn("btn_replay_audio", block)


class TestV120PopupAndVoiceFlowQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - Qt 없는 환경
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")
        from aki_agent.wake_popup import create_wake_popup

        cls.create_wake_popup = staticmethod(create_wake_popup)

    def test_popup_has_only_pin_and_close_buttons(self) -> None:
        from PySide6.QtCore import QPoint, QRect

        popup = self.create_wake_popup(PKG_ROOT)
        try:
            popup.show_popup()
            self.app.processEvents()
            signals: list[str] = []
            popup.pin_toggled.connect(lambda checked: signals.append(f"pin:{checked}"))
            popup.close_clicked.connect(lambda: signals.append("close"))

            self.assertFalse(hasattr(popup, "chat_btn"))
            self.assertFalse(hasattr(popup, "open_chat_clicked"))
            self.assertTrue(hasattr(popup, "pin_btn"))
            self.assertTrue(hasattr(popup, "close_btn"))
            self.assertEqual(popup.pin_btn.text(), "📌 핀 고정")

            popup.set_state("listening")
            self.app.processEvents()
            self.assertIn("말씀해 주세요", popup.sub_label.text())
            self.assertNotIn("대화창", popup.sub_label.text())

            # 핀 고정 버튼이 팝업 폭을 채우고 부제·닫기 버튼과 겹치지 않는다
            def rect(w):
                tl = w.mapTo(popup, QPoint(0, 0))
                return QRect(tl.x(), tl.y(), w.width(), w.height())

            r_pin = rect(popup.pin_btn)
            r_sub = rect(popup.sub_label)
            r_close = rect(popup.close_btn)
            self.assertTrue(popup.rect().contains(r_pin))
            self.assertGreater(r_pin.width(), popup.width() // 2)
            self.assertFalse(r_pin.intersects(r_sub))
            self.assertLessEqual(r_sub.bottom(), r_pin.top())
            self.assertFalse(r_pin.intersects(r_close))
            self.assertLessEqual(r_pin.bottom(), popup.height() - 18)

            popup.pin_btn.click()
            popup.close_btn.click()
            self.assertEqual(signals, ["pin:True", "close"])
            popup.hide_popup()
        finally:
            popup.deleteLater()
            self.app.processEvents()

    def test_voice_only_conversation_flow(self) -> None:
        from aki_agent.wake_popup import create_wake_popup
        from aki_agent.wake_word import WakeConversation, WakeState, WakeWordConfig

        popup = self.create_wake_popup(PKG_ROOT)
        try:
            popup.show_popup()
            self.app.processEvents()
            spoken: list[str] = []
            states: list[str] = []
            conv = WakeConversation(
                WakeWordConfig(),
                speak_fn=lambda text: spoken.append(text),
                think_fn=lambda text: f"대답: {text}",
                listener=None,
                on_show=popup.show_popup,
                on_state=popup.set_state,
                on_assistant_text=popup.set_assistant_text,
                task_runner=lambda fn: fn(),
            )

            # 1) '아키야' 호출 → 응답 멘트는 음성으로만, 말풍선은 비어 있음
            self.assertTrue(conv.handle_wake("아키야"))
            self.app.processEvents()
            self.assertEqual(len(spoken), 1)
            self.assertTrue(spoken[0])
            self.assertFalse(popup.assistant_bubble.isVisible())
            self.assertEqual(conv.state, WakeState.LISTENING)
            self.assertEqual(popup.badge.text(), "듣는 중")
            self.assertIn("말씀해 주세요", popup.sub_label.text())

            # 2) STT 질문 → Brain 응답 텍스트 + TTS 음성 재생, 팝업 말풍선에 응답 표시
            self.assertTrue(conv.submit_text("오늘 날씨 어때?"))
            self.app.processEvents()
            self.assertEqual(spoken[-1], "대답: 오늘 날씨 어때?")
            self.assertTrue(popup.assistant_bubble.isVisible())
            self.assertEqual(popup.assistant_bubble.text(), "대답: 오늘 날씨 어때?")
            self.assertIn(conv.state, (WakeState.LISTENING, WakeState.SPEAKING))
            self.assertTrue(states or popup.badge.text() in ("듣는 중", "말하는 중", "생각하는 중"))
            popup.hide_popup()
        finally:
            popup.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
