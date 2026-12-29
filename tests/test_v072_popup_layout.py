"""v0.7.2 호출 팝업 UI: 반투명 카드·입력줄/사용자 말풍선 제거·원형 파동 링·겹침 없는 레이아웃(offscreen)."""

import os
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


class TestWakePopupV072(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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

    def setUp(self):
        self.popup = self.create_wake_popup(PKG_ROOT)
        self.popup.show_popup()
        self.app.processEvents()

    def tearDown(self):
        self.popup.hide_popup()
        self.popup.deleteLater()
        self.app.processEvents()

    # -- helpers ----------------------------------------------------------
    def _rect(self, widget):
        from PySide6.QtCore import QPoint, QRect

        tl = widget.mapTo(self.popup, QPoint(0, 0))
        return QRect(tl.x(), tl.y(), widget.width(), widget.height())

    def _visible_sections(self):
        names = ["pulse", "name_label", "badge", "close_btn", "sub_label", "chat_scroll", "pin_btn"]
        out = []
        for name in names:
            w = getattr(self.popup, name)
            if w.isVisible():
                out.append((name, self._rect(w)))
        return out

    def _assert_no_overlap(self, context: str):
        self.app.processEvents()
        sections = self._visible_sections()
        for i in range(len(sections)):
            n1, r1 = sections[i]
            self.assertFalse(r1.isEmpty(), f"{context}: {n1} is empty")
            # 팝업 창(외곽 마진 포함) 안에 있어야 한다
            self.assertTrue(self.popup.rect().contains(r1), f"{context}: {n1} {r1} escapes popup {self.popup.rect()}")
            for j in range(i + 1, len(sections)):
                n2, r2 = sections[j]
                self.assertFalse(
                    r1.intersects(r2),
                    f"{context}: {n1}{r1.getRect()} overlaps {n2}{r2.getRect()}",
                )
        # 순서: 헤더(파동) → 부제 → 대화 → 버튼
        y_pulse = self._rect(self.popup.pulse).bottom()
        y_sub = self._rect(self.popup.sub_label).top()
        y_btn = self._rect(self.popup.pin_btn).top()
        self.assertLess(y_pulse, y_sub, f"{context}: pulse must be above subtitle")
        self.assertLess(self._rect(self.popup.sub_label).bottom(), y_btn, f"{context}: subtitle must be above buttons")
        if self.popup.chat_scroll.isVisible():
            chat_r = self._rect(self.popup.chat_scroll)
            bub_r = self._rect(self.popup.assistant_bubble)
            if bub_r.height() <= chat_r.height():
                self.assertTrue(chat_r.contains(bub_r), f"{context}: bubble {bub_r.getRect()} not inside chat area {chat_r.getRect()}")
            else:
                # 최대 높이를 넘는 긴 글은 스크롤 영역 안에서만 세로로 길어진다(가로는 영역 안)
                self.assertGreaterEqual(bub_r.left(), chat_r.left())
                self.assertLessEqual(bub_r.right(), chat_r.right())
                self.assertEqual(bub_r.top(), chat_r.top())
            self.assertFalse(self._rect(self.popup.sub_label).intersects(chat_r), f"{context}: subtitle overlaps chat")
            self.assertFalse(chat_r.intersects(self._rect(self.popup.pin_btn)), f"{context}: chat overlaps buttons")

    # -- 구조·스타일 -------------------------------------------------------
    def test_translucent_card_and_removed_widgets(self):
        from aki_agent.wake_popup import CARD_BACKGROUND_RGBA, build_popup_stylesheet

        qss = build_popup_stylesheet()
        self.assertIn(CARD_BACKGROUND_RGBA, qss)
        # 알파 255(불투명)가 아니다
        self.assertNotIn("rgba(12, 18, 32, 255)", qss)
        from PySide6.QtCore import Qt

        self.assertTrue(self.popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))

        # 입력줄·전송 버튼·사용자 말풍선·안내문·signal 제거 확인
        # (v0.7.3: '말하기' 버튼, v1.2.0: '대화창 열기' 버튼까지 제거 → 보이스 전용)
        for removed in (
            "input_edit",
            "send_btn",
            "chat_container_hint",
            "hint_label",
            "user_bubble",
            "text_submitted",
            "mic_btn",
            "mic_clicked",
            "chat_btn",
            "open_chat_clicked",
        ):
            self.assertFalse(hasattr(self.popup, removed), f"{removed} should be removed")
        # 아키의 말 말풍선과 '📌 핀 고정' 버튼 하나만 유지
        self.assertTrue(hasattr(self.popup, "assistant_bubble"))
        self.assertTrue(hasattr(self.popup, "pin_btn"))
        # set_user_text는 호환용 no-op — 아무것도 표시하지 않는다
        self.popup.set_user_text("내가 한 말")
        self.app.processEvents()
        self.assertFalse(self.popup.chat_scroll.isVisible())

    def test_radial_pulse_around_avatar(self):
        pulse = self.popup.pulse
        self.assertEqual(pulse.width(), pulse.height())
        self.assertGreater(pulse.width(), self.popup.avatar_label.width())
        # 아바타 라벨이 원형 위젯 안에 중앙 배치
        self.assertTrue(pulse.rect().contains(self._rect(self.popup.avatar_label).translated(-self._rect(pulse).topLeft())))
        self.assertEqual(pulse.state(), "idle")
        self.popup.set_state("thinking")
        self.assertEqual(pulse.state(), "thinking")
        self.popup.set_state("speaking")
        self.assertEqual(pulse.state(), "speaking")
        self.popup.set_level(0.7)
        self.assertAlmostEqual(pulse.level(), 0.7, places=3)
        self.popup.set_level(5)
        self.assertEqual(pulse.level(), 1.0)
        self.popup.set_level(-1)
        self.assertEqual(pulse.level(), 0.0)
        # 타이머 틱으로 상이 진행되고, 오프스크린 렌더(QPainter)가 예외 없이 그려진다
        p0 = pulse._phase
        pulse._tick()
        self.assertNotEqual(pulse._phase, p0)
        for state in ("idle", "listening", "thinking", "speaking", "disabled"):
            self.popup.set_state(state)
            self.popup.set_level(0.4)
            pixmap = pulse.grab()
            self.assertFalse(pixmap.isNull())
            self.assertEqual(pixmap.width(), pulse.width())

    # -- 겹침 없음(모든 상태) ---------------------------------------------
    def test_no_overlap_all_states_empty_and_short_messages(self):
        self._assert_no_overlap("idle-empty")
        for state in ("listening", "thinking", "speaking", "idle"):
            self.popup.set_state(state)
            self._assert_no_overlap(f"{state}-empty")
        texts = [
            "어, 불렀어?",
            "지금은 2026년 12월 28일 월요일 오전 2시 45분이에요.",
            "우웅 — 듣고 있어요. 말씀하세요!",
            "네, 하나씩 정리해 드릴게요.\n오늘은 맑고 추워요.",
        ]
        for state in ("listening", "thinking", "speaking"):
            self.popup.set_state(state)
            for text in texts:
                self.popup.set_assistant_text(text)
                self._assert_no_overlap(f"{state}-{text[:10]}")
        # 말풍선이 대화 영역 안에 다 들어온다(잘림 없음)
        self.popup.set_assistant_text(texts[1])
        self.app.processEvents()
        self.assertTrue(self._rect(self.popup.chat_scroll).contains(self._rect(self.popup.assistant_bubble)))

    def test_long_multiline_message_fits_or_scrolls_without_overlap(self):
        from aki_agent.wake_popup import CHAT_MAX_HEIGHT

        long_text = (
            "네, 하나씩 정리해 드릴게요. 오늘은 12월 28일 월요일이고 날씨는 맑고 추워요. "
            "내일은 화요일이고 주말에는 비가 올 예정이에요. 그리고 아주 긴 문장을 여러 줄로 이어서 "
            "말해 보면 이렇게 길어집니다. 계속 이어서 더 길게 길게 말해 볼게요.\n"
            "둘째 문단도 길게 적어 볼게요. 줄바꿈이 있어도 간격이 자연스럽게 유지돼야 해요."
        )
        for state in ("listening", "thinking", "speaking"):
            self.popup.set_state(state)
            self.popup.set_assistant_text(long_text)
            self._assert_no_overlap(f"{state}-long")
            scroll_r = self._rect(self.popup.chat_scroll)
            self.assertLessEqual(scroll_r.height(), CHAT_MAX_HEIGHT)
        # 아주 길면 최대 높이에서 멈추고 스크롤 영역이 생긴다
        very_long = " ".join(["아주 긴 문장을 계속 이어서 말합니다."] * 25)
        self.popup.set_assistant_text(very_long)
        self._assert_no_overlap("speaking-verylong")
        self.assertEqual(self._rect(self.popup.chat_scroll).height(), CHAT_MAX_HEIGHT)
        self.assertGreater(self.popup.assistant_bubble.height(), CHAT_MAX_HEIGHT)

    def test_subtitle_wraps_and_notice_does_not_clip(self):
        self.popup.set_state("listening")
        self.app.processEvents()
        sub = self.popup.sub_label
        r = self._rect(sub)
        self.assertLessEqual(sub.heightForWidth(sub.width()), sub.height())
        self.assertGreater(r.width(), 200)  # 헤더 옆이 아니라 전용 줄 전체 폭

        notice = "⚠ 기본 목소리로 말했어요 — GPT-SoVITS 서버에 연결되지 않았습니다 (GPT-SoVITS 서버 미기동/연결 불가)"
        self.popup.set_assistant_text("지금은 기본 목소리로 말씀드릴게요.")
        self.popup.set_notice(notice)
        self._assert_no_overlap("notice-long")
        sub_r = self._rect(sub)
        self.assertEqual(sub.text(), notice)
        self.assertLessEqual(sub.heightForWidth(sub.width()), sub.height())
        self.assertGreater(sub_r.height(), self._rect(self.popup.pulse).height() // 4)  # 여러 줄로 늘어남

    def test_clearing_message_shrinks_popup_and_hides_chat(self):
        self.popup.set_state("speaking")
        self.popup.set_assistant_text("현재 시간은 새벽 2시 45분이에요.")
        self.app.processEvents()
        tall = self.popup.height()
        self.popup.set_assistant_text("")
        self.app.processEvents()
        self._assert_no_overlap("cleared")
        self.assertFalse(self.popup.chat_scroll.isVisible())
        self.assertLess(self.popup.height(), tall)

    def test_state_change_without_text_keeps_minimum_layout(self):
        self.popup.set_assistant_text("지금은 새벽 2시 45분이에요.")
        self.popup.set_state("thinking")
        self.popup.set_assistant_text("")
        self.app.processEvents()
        self._assert_no_overlap("thinking-cleared")
        self.assertLessEqual(self._rect(self.popup.pin_btn).bottom(), self.popup.height() - 18)


if __name__ == "__main__":
    unittest.main()
