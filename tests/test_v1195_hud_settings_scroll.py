"""aki-agent v1.19.6 테스트 — 🖥️ HUD 설정 탭 버튼 글자 소실(빈 박스) 수정.

1. 버전/문서/체인지로그/README/PWA 계약(1.19.6)
2. QSS 계약 — QPushButton#hudButton min-height: 14px, QScrollArea#hudScroll 투명 배경·슬림 스크롤바
3. 설정 페이지 구조 — _build_settings_page가 QScrollArea(widgetResizable, 가로 스크롤바 끔, settingsPage 포함)를 반환
4. 오프스크린 Qt 회귀 — 기본 창 860×600에서 5개 버튼(📍 위젯 위치 초기화·간결 답변 모드·기본 비서·친근·야간) 높이 ≥ 24px,
   가로 스크롤바 비표시, 세로 스크롤 동작(맨 아래 📱 폰 리모컨 패널 노출), 최소 창 720×480에서도 ≥ 24px,
   버튼 클릭 핸들러 정상 동작
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import aki_agent
from aki_agent import hud_window as hw

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 버전 계약
# ---------------------------------------------------------------------------
class TestV1195Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.19.6")
        example = _example()
        self.assertEqual(example["version"], "1.19.6")
        # 기존 설정 키는 그대로 유지된다
        self.assertIn("voice", example)
        self.assertTrue(example["tools"]["youtube_enabled"])

        changelog = PKG_ROOT / "CHANGELOG_v1.19.6.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "QScrollArea",
            "hudScroll",
            "min-height: 14px",
            "QPushButton#hudButton",
            "860×600",
            "720×480",
            "대화 분위기 프리셋",
            "한계",
            # 기존 기능 보존 확인용 토큰(이전 테스트가 최신 체인지로그를 계속 검증)
            "pc-remote-v1196",
            "youtube.search_and_play",
            "device_missing",
            "한국어 가드",
            "screen.look",
            "복합 명령",
            "wake_phrases",
            "아키야",
            "아키아",
            "아기야",
            "악기야",
            "아키",
            "aki",
            "긴 구문",
            "별이야",
            "saved_transcripts",
            "샌드박스",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.6", readme)
        self.assertIn("v1.19.6 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.19.6.md", readme)
        self.assertIn("CHANGELOG_v1.19.4.md", readme)

        index = _web("index.html")
        self.assertIn("aki-agent v1.19.6", index)
        self.assertIn(">v1.19.6<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads(_web(name))
            self.assertIn("v1.19.6", manifest["description"])
        sw = _web("sw.js")
        self.assertIn("pc-remote-v1196", sw)
        self.assertNotIn("pc-remote-v1194", sw)


# ---------------------------------------------------------------------------
# 2. QSS 계약
# ---------------------------------------------------------------------------
class TestV1195Qss(unittest.TestCase):
    def test_hud_button_min_height_and_scroll_qss(self) -> None:
        qss = hw.build_hud_stylesheet()
        # hudButton 블록에 min-height: 14px (내용 14 + 패딩 14 + 테두리 2 = 최소 30px)
        start = qss.index("QPushButton#hudButton {")
        block = qss[start : qss.index("}", start)]
        self.assertIn("min-height: 14px;", block)
        self.assertIn("padding: 7px 12px;", block)
        # 스크롤 영역: 투명 배경 + 프레임 제거 + 슬림 스크롤바
        self.assertIn("QScrollArea#hudScroll", qss)
        self.assertIn("QScrollArea#hudScroll QScrollBar:vertical", qss)
        self.assertIn("QScrollArea#hudScroll QScrollBar::handle:vertical", qss)
        self.assertIn("QWidget#settingsPage", qss)
        scroll_start = qss.index("QScrollArea#hudScroll {")
        scroll_block = qss[scroll_start : qss.index("}", scroll_start)]
        self.assertIn("background-color: transparent;", scroll_block)
        self.assertIn("border: none;", scroll_block)
        bar_start = qss.index("QScrollArea#hudScroll QScrollBar:vertical {")
        bar_block = qss[bar_start : qss.index("}", bar_start)]
        self.assertIn("width: 8px;", bar_block)
        self.assertIn("background: transparent;", bar_block)


# ---------------------------------------------------------------------------
# 3·4. 오프스크린 Qt — 구조 + 버튼 높이 회귀
# ---------------------------------------------------------------------------
class TestHudSettingsScrollQt(unittest.TestCase):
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

    def _make(self, *, size: tuple[int, int] = (860, 600), actions: dict | None = None):
        from aki_agent.hud_window import create_hud_window

        data = {"version": "1.19.6", "voice_output_volume": 1.0, "persona_tone": "default"}
        win = create_hud_window(lambda: data, refresh_ms=600000, base_dir=PKG_ROOT, actions=actions)
        win.resize(*size)
        win.show()
        win.show_tab("settings")
        for _ in range(20):
            self.app.processEvents()
        return win

    def _five_buttons(self, win) -> dict:
        return {
            "📍 위젯 위치 초기화": win.btn_reset_widget_pos,
            "간결 답변 모드": win.btn_concise,
            "기본 비서": win.tone_buttons["default"],
            "친근(반말·장난)": win.tone_buttons["friendly"],
            "야간(잔잔)": win.tone_buttons["night"],
        }

    def test_settings_page_is_transparent_scroll_area(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QScrollArea

        win = self._make()
        try:
            settings = win.tab_pages["settings"]
            self.assertIsInstance(settings, QScrollArea)
            self.assertEqual(settings.objectName(), "hudScroll")
            self.assertTrue(settings.widgetResizable())
            self.assertEqual(settings.frameShape(), settings.frameShape().NoFrame)
            self.assertEqual(settings.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.assertEqual(settings.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            inner = settings.widget()
            self.assertIsNotNone(inner)
            self.assertEqual(inner.objectName(), "settingsPage")
            self.assertIs(win.settings_scroll, settings)
            self.assertIs(win.settings_page, inner)
            # 기존 설정 위젯 전부 그대로 스크롤 내용 안에 있다
            for w in (
                win.voice_volume_slider,
                win.voice_volume_label,
                win.btn_reset_widget_pos,
                win.btn_concise,
                win.btn_factory,
                win.btn_copy_remote,
                *win.tone_buttons.values(),
                *win.model_buttons.values(),
            ):
                self.assertTrue(inner.isAncestorOf(w))
        finally:
            win.dispose()
            self.app.processEvents()

    def test_buttons_keep_readable_height_at_default_860x600(self) -> None:
        from PySide6.QtCore import QPoint, QRect

        win = self._make(size=(860, 600))
        try:
            self.assertEqual((win.width(), win.height()), (860, 600))
            buttons = self._five_buttons(win)
            for label, btn in buttons.items():
                h = btn.geometry().height()
                self.assertGreaterEqual(h, 24, f"{label} 버튼 높이 {h}px — 글자 잘림(빈 박스) 회귀")
                self.assertGreaterEqual(btn.sizeHint().height(), 30, label)
                # 텍스트가 비어 있지 않다(원래 라벨 그대로)
                self.assertTrue(btn.text().strip(), label)
            # 버튼들이 서로 겹치지 않는다 (행1 버튼 두 개, 분위기 버튼 세 개)
            r1, r2 = win.btn_reset_widget_pos.geometry(), win.btn_concise.geometry()
            self.assertFalse(r1.intersects(r2))
            tones = [win.tone_buttons[t].geometry() for t in ("default", "friendly", "night")]
            for i in range(len(tones)):
                for j in range(i + 1, len(tones)):
                    self.assertFalse(tones[i].intersects(tones[j]))

            # 세로 스크롤이 실제로 동작한다 (내용 566px+ > 가용 511px), 가로 스크롤바는 없음
            scroll = win.tab_pages["settings"]
            vbar, hbar = scroll.verticalScrollBar(), scroll.horizontalScrollBar()
            self.assertGreater(vbar.maximum(), 0)
            inner = scroll.widget()
            panels = [
                inner.layout().itemAt(i).widget()
                for i in range(inner.layout().count())
                if inner.layout().itemAt(i).widget() is not None
            ]
            diag = (
                f"inner w={inner.width()} hint={inner.sizeHint().width()} minHint={inner.minimumSizeHint().width()} "
                f"vp={scroll.viewport().width()} hmax={hbar.maximum()} vbarw={vbar.width()} "
                f"panels={[(p.objectName(), p.sizeHint().width(), p.minimumSizeHint().width()) for p in panels]}"
            )
            self.assertFalse(hbar.isVisible(), diag)
            self.assertEqual(hbar.maximum(), 0, diag)
            # 맨 아래로 스크롤하면 📱 폰 리모컨 패널의 복사 버튼이 뷰포트 안에 들어온다
            vbar.setValue(vbar.maximum())
            for _ in range(4):
                self.app.processEvents()
            copy_btn = win.btn_copy_remote
            pos = copy_btn.mapTo(scroll.viewport(), QPoint(0, 0))
            rect = QRect(pos, copy_btn.size())
            self.assertTrue(scroll.viewport().rect().intersects(rect), (rect, scroll.viewport().rect()))
            self.assertGreaterEqual(copy_btn.geometry().height(), 24)
            # 맨 위로 되돌리면 분위기 버튼 줄이 다시 보인다
            vbar.setValue(0)
            for _ in range(4):
                self.app.processEvents()
            tone_btn = win.tone_buttons["default"]
            pos = tone_btn.mapTo(scroll.viewport(), QPoint(0, 0))
            self.assertTrue(scroll.viewport().rect().intersects(QRect(pos, tone_btn.size())))
        finally:
            win.dispose()
            self.app.processEvents()

    def test_buttons_keep_readable_height_at_min_window_720x480(self) -> None:
        win = self._make(size=(720, 480))
        try:
            for label, btn in self._five_buttons(win).items():
                h = btn.geometry().height()
                self.assertGreaterEqual(h, 24, f"{label} 버튼 높이 {h}px @720×480")
            scroll = win.tab_pages["settings"]
            self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
            self.assertFalse(scroll.horizontalScrollBar().isVisible())
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0,
                             f"720x480 inner={scroll.widget().width()} vp={scroll.viewport().width()}")
        finally:
            win.dispose()
            self.app.processEvents()

    def test_settings_buttons_clicks_still_work_inside_scroll_area(self) -> None:
        calls: dict[str, list] = {"set_persona_tone": [], "set_concise_mode": [], "reset_widget_position": []}
        actions = {
            "set_persona_tone": lambda t: calls["set_persona_tone"].append(t) or {"ok": True, "message": f"tone={t}"},
            "set_concise_mode": lambda on: calls["set_concise_mode"].append(on) or {"ok": True, "message": "concise"},
            "reset_widget_position": lambda: calls["reset_widget_position"].append(1) or {"ok": True, "message": "reset"},
        }
        win = self._make(size=(860, 600), actions=actions)
        try:
            win.tone_buttons["night"].click()
            self.app.processEvents()
            self.assertEqual(calls["set_persona_tone"], ["night"])
            self.assertEqual(win.persona_tone, "night")
            self.assertTrue(win.tone_buttons["night"].isChecked())
            self.assertFalse(win.tone_buttons["default"].isChecked())
            win.tone_buttons["friendly"].click()
            self.app.processEvents()
            self.assertEqual(win.persona_tone, "friendly")
            self.assertIn("친근", win.tone_hint_label.text())
            win.btn_concise.click()
            self.app.processEvents()
            self.assertEqual(calls["set_concise_mode"], [True])
            self.assertIn("ON", win.btn_concise.text())
            win.btn_reset_widget_pos.click()
            self.app.processEvents()
            self.assertEqual(calls["reset_widget_position"], [1])
        finally:
            win.dispose()
            self.app.processEvents()

    def test_other_tabs_unaffected_by_scroll_area(self) -> None:
        from PySide6.QtWidgets import QScrollArea

        win = self._make(size=(860, 600))
        try:
            # 설정 외 다른 탭은 기존처럼 일반 위젯 페이지
            for tid in ("home", "voice", "update", "logs"):
                self.assertNotIsInstance(win.tab_pages[tid], QScrollArea, tid)
            # 탭 전환 왕복이 정상 동작
            for tid in ("home", "voice", "settings", "update", "logs", "settings"):
                self.assertTrue(win.show_tab(tid), tid)
                self.app.processEvents()
            self.assertEqual(win.current_tab, "settings")
            # 보이스 전용 규칙 유지: 텍스트 입력 위젯 없음
            from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

            for cls in (QLineEdit, QTextEdit, QPlainTextEdit):
                self.assertEqual(win.findChildren(cls), [], cls.__name__)
        finally:
            win.dispose()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
