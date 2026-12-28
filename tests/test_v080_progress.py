"""v0.8.0 실제 측정 기반 진행률 표시 테스트.

- 퍼센트 계산기(0 나눗셈 방어, 음수 클램프, 100 초과 클램프, 측정 불가 None)
- 상태 전이(idle→busy→done/failed), 리스너 알림, 시간/장기 작업 문구, 설정 끄기
- 트레이 툴팁 반영, 설정 저장·로드, 미니 진행 카드·호출 팝업 진행 영역(offscreen)
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from aki_agent.progress import (
    LONG_RUNNING_SEC,
    STATE_BUSY,
    STATE_DONE,
    STATE_FAILED,
    STATE_IDLE,
    ProgressTracker,
    card_percent_text,
    card_stage_text,
    card_title_text,
    compute_percent,
    format_elapsed,
    format_size_ko,
    get_progress_tracker,
    resolve_progress_enabled,
)

PKG_ROOT = Path(__file__).resolve().parent.parent


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, sec: float) -> None:
        self.now += sec


class TestPercentMath(unittest.TestCase):
    def test_compute_percent_normal_and_floor(self):
        self.assertEqual(compute_percent(0, 100), 0)
        self.assertEqual(compute_percent(42, 100), 42)
        self.assertEqual(compute_percent(50, 200), 25)
        self.assertEqual(compute_percent(999, 1000), 99)  # 완료 전 100% 금지(내림)
        self.assertEqual(compute_percent(1000, 1000), 100)

    def test_compute_percent_zero_division_and_invalid(self):
        self.assertIsNone(compute_percent(10, 0))
        self.assertIsNone(compute_percent(10, -5))
        self.assertIsNone(compute_percent("abc", 100))
        self.assertIsNone(compute_percent(float("nan"), 100))
        self.assertIsNone(compute_percent(10, float("inf")))

    def test_compute_percent_clamps_negative_and_overflow(self):
        self.assertEqual(compute_percent(-50, 100), 0)
        self.assertEqual(compute_percent(250, 100), 100)
        self.assertIsNone(compute_percent(-1, -1))

    def test_elapsed_and_size_format(self):
        self.assertEqual(format_elapsed(0), "0초")
        self.assertEqual(format_elapsed(65), "1분 05초")
        self.assertEqual(format_elapsed(3725), "1시간 02분")
        self.assertEqual(format_size_ko(512), "512 B")
        self.assertEqual(format_size_ko(2048), "2 KB")
        self.assertEqual(format_size_ko(5 * 1024 * 1024), "5.0 MB")


class TestProgressTracker(unittest.TestCase):
    def test_state_transitions_idle_busy_done(self):
        clock = _FakeClock()
        seen: list[tuple[str, str]] = []
        t = ProgressTracker(enabled=True, clock=clock)
        t.subscribe(lambda s: seen.append((s.state, s.headline())))
        s0 = t.snapshot()
        self.assertEqual(s0.state, STATE_IDLE)
        self.assertFalse(s0.showable)
        self.assertEqual(s0.headline(), "")

        t.start("업데이트 v0.8.0 준비", ["다운로드", "압축 검증·해제", "업데이트 예약"])
        s1 = t.snapshot()
        self.assertEqual(s1.state, STATE_BUSY)
        self.assertTrue(s1.active)
        self.assertTrue(s1.showable)
        self.assertEqual(s1.stage_text, "단계 1/3")
        self.assertIsNone(s1.percent)  # 단계만으로는 퍼센트를 지어내지 않는다
        self.assertIn("작업 중 단계 1/3 — 다운로드", s1.headline())

        clock.advance(2)
        t.set_stage(2, "압축 검증·해제")
        t.set_bytes(512, 1024, label="다운로드")
        s2 = t.snapshot()
        self.assertEqual(s2.percent, 50)
        self.assertEqual(s2.stage_index, 2)
        self.assertEqual(s2.elapsed_sec, 2.0)
        self.assertIn("작업 중 50%", s2.headline())
        self.assertIn("단계 2/3", s2.headline())
        self.assertIn("다운로드", s2.headline())
        self.assertIn("2초", s2.headline())

        t.finish(True, "v0.8.0 업데이트 준비 완료")
        s3 = t.snapshot()
        self.assertEqual(s3.state, STATE_DONE)
        self.assertFalse(s3.active)
        self.assertTrue(s3.showable)  # UI가 3초 보여 준 뒤 숨김
        self.assertEqual(s3.percent, 100)
        self.assertEqual(s3.headline(), "v0.8.0 업데이트 준비 완료")

        states = [st for st, _ in seen]
        self.assertEqual(states[0], STATE_BUSY)
        self.assertIn(STATE_DONE, states)
        self.assertGreaterEqual(len(seen), 4)

    def test_failed_state_and_long_running_wording(self):
        clock = _FakeClock()
        t = ProgressTracker(enabled=True, clock=clock)
        t.start("GPT-SoVITS 서버 준비", ["서버 프로세스 시작", "모델·가중치 로딩 대기"])
        clock.advance(LONG_RUNNING_SEC + 5)
        s = t.snapshot()
        self.assertTrue(s.long_running)
        self.assertIn("오래 걸리고 있어요", s.headline())
        t.finish(False, "서버 시간 초과")
        s2 = t.snapshot()
        self.assertEqual(s2.state, STATE_FAILED)
        self.assertTrue(s2.showable)
        self.assertEqual(s2.headline(), "서버 시간 초과")
        # 퍼센트 없는 실패는 None 유지
        self.assertIsNone(s2.percent)

    def test_bytes_callback_and_zero_total(self):
        t = ProgressTracker(clock=_FakeClock())
        t.start("업데이트", ["다운로드"])
        cb = t.bytes_callback()
        cb(0, 0)
        self.assertIsNone(t.snapshot().percent)
        cb(26, 100)
        self.assertEqual(t.snapshot().percent, 26)
        self.assertEqual(t.snapshot().bytes_done, 26)
        self.assertEqual(t.snapshot().bytes_total, 100)

    def test_disabled_tracker_is_not_showable_and_resets_busy(self):
        t = ProgressTracker(enabled=False, clock=_FakeClock())
        t.start("업데이트")
        snap = t.snapshot()
        self.assertFalse(snap.showable)
        self.assertFalse(snap.enabled)
        t.set_enabled(True)
        t.start("작업")
        self.assertTrue(t.snapshot().showable)
        t.finish(True, "끝")
        t.reset()
        self.assertTrue(t.snapshot().idle)

    def test_reset_and_finish_when_idle_is_noop(self):
        t = ProgressTracker(clock=_FakeClock())
        self.assertEqual(t.finish(True, "x").state, STATE_IDLE)
        t.start("작업")
        t.reset()
        snap = t.snapshot()
        self.assertEqual(snap.state, STATE_IDLE)
        self.assertEqual(snap.elapsed_sec, 0.0)
        self.assertEqual(snap.tooltip_line(), "")

    def test_global_tracker_singleton_and_cfg_resolution(self):
        self.assertIs(get_progress_tracker(), get_progress_tracker())
        self.assertTrue(resolve_progress_enabled({}))
        self.assertTrue(resolve_progress_enabled({"progress": {"enabled": True}}))
        self.assertFalse(resolve_progress_enabled({"progress": {"enabled": False}}))
        self.assertTrue(resolve_progress_enabled(None))

    def test_card_text_helpers(self):
        t = ProgressTracker(clock=_FakeClock())
        t.start("업데이트 v0.8.0", ["다운로드"])
        t.set_bytes(50, 100, label="다운로드")
        snap = t.snapshot()
        self.assertEqual(card_title_text(snap), "🛠 업데이트 v0.8.0")
        self.assertIn("단계 1/1", card_stage_text(snap))
        self.assertIn("50 B / 100 B", card_stage_text(snap))
        self.assertEqual(card_percent_text(snap), "50%")
        t.set_bytes(10, 0)
        snap2 = t.snapshot()
        self.assertEqual(card_percent_text(snap2), "진행 중")  # 측정 불가 → 퍼센트 없음
        t.finish(True, "완료!")
        self.assertEqual(card_title_text(t.snapshot()), "업데이트 v0.8.0 완료")
        self.assertEqual(card_stage_text(t.snapshot()), "완료!")


class TestTrayProgressWiring(unittest.TestCase):
    def _make_controller(self, tracker):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        cfg = load_config(base_dir=PKG_ROOT)

        class _DummyServer:
            stop_on_exit = True

            def ensure_running(self):
                from aki_agent.gpt_sovits_server import ServerStatus

                return ServerStatus(running=True, owned=True, url="http://127.0.0.1:9880", message="ok")

            def stop(self):
                return True

        return TrayController(base_dir=cfg.base_dir, cfg=cfg, server_manager=_DummyServer(), progress=tracker)

    def test_tray_tooltip_shows_progress_only_when_busy(self):
        clock = _FakeClock()
        tracker = ProgressTracker(clock=clock)
        ctrl = self._make_controller(tracker)
        self.assertNotIn("⏳", ctrl.tooltip_text())
        tracker.start("업데이트 v0.8.0 준비", ["다운로드", "압축 검증·해제", "업데이트 예약"])
        tracker.set_bytes(42, 100, label="다운로드")
        tip = ctrl.tooltip_text()
        self.assertIn("⏳ 작업 중 42%", tip)
        self.assertIn("다운로드", tip)
        tracker.finish(True, "완료")
        self.assertNotIn("⏳", ctrl.tooltip_text())
        tracker.reset()

    def test_progress_setting_saved_and_loaded(self):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TraySettings, load_tray_settings, save_tray_settings

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            (root / "config" / "agent.example.json").write_text(
                json.dumps({"version": "0.8.0", "progress": {"enabled": True}}), encoding="utf-8"
            )
            (root / "config" / "agent.json").write_text(
                json.dumps({"version": "0.8.0", "progress": {"enabled": True}}), encoding="utf-8"
            )
            save_tray_settings(root, TraySettings(progress_enabled=False))
            cfg = load_config(base_dir=root)
            self.assertFalse(load_tray_settings(cfg).progress_enabled)
            self.assertFalse(cfg.raw["progress"]["enabled"])
            save_tray_settings(root, TraySettings(progress_enabled=True))
            cfg2 = load_config(base_dir=root)
            self.assertTrue(load_tray_settings(cfg2).progress_enabled)


class TestProgressUiOffscreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")
        from aki_agent.progress import create_progress_card
        from aki_agent.wake_popup import create_wake_popup

        cls.create_progress_card = staticmethod(create_progress_card)
        cls.create_wake_popup = staticmethod(create_wake_popup)

    def test_progress_card_shows_percent_stage_and_auto_hides_when_idle(self):
        from aki_agent.progress import ProgressSnapshot

        card = self.create_progress_card()
        card.hide()
        card.apply_snapshot(ProgressSnapshot(state=STATE_IDLE, enabled=True))
        self.assertFalse(card.isVisible())

        card.apply_snapshot(
            ProgressSnapshot(
                state=STATE_BUSY,
                enabled=True,
                title="업데이트 v0.8.0 준비",
                stage_index=1,
                stage_total=3,
                stage_label="다운로드",
                percent=42,
                bytes_done=42 * 1024,
                bytes_total=100 * 1024,
                elapsed_sec=3.0,
            )
        )
        self.app.processEvents()
        self.assertTrue(card.isVisible())
        self.assertIn("업데이트 v0.8.0", card.title_label.text())
        self.assertEqual(card.percent_label.text(), "42%")
        self.assertEqual(card.bar.maximum(), 100)
        self.assertEqual(card.bar.value(), 42)
        self.assertIn("다운로드", card.stage_label.text())
        self.assertEqual(card.elapsed_label.text(), "3초")

        # 단계만 아는 경우 → 퍼센트를 지어내지 않고 불확정 막대(0,0)로 표시
        card.apply_snapshot(
            ProgressSnapshot(
                state=STATE_BUSY,
                enabled=True,
                title="GPT-SoVITS 서버 준비",
                stage_index=2,
                stage_total=2,
                stage_label="모델·가중치 로딩 대기",
                percent=None,
            )
        )
        self.app.processEvents()
        self.assertEqual(card.percent_label.text(), "진행 중")
        self.assertEqual(card.bar.minimum(), 0)
        self.assertEqual(card.bar.maximum(), 0)

        card.apply_snapshot(ProgressSnapshot(state=STATE_DONE, enabled=True, title="업데이트", percent=100, message="완료"))
        self.app.processEvents()
        self.assertTrue(card.isVisible())
        self.assertEqual(card.percent_label.text(), "완료")
        card.hide()
        card.deleteLater()
        self.app.processEvents()

    def test_wake_popup_progress_area_visible_only_when_set(self):
        popup = self.create_wake_popup(PKG_ROOT)
        popup.show_popup()
        self.app.processEvents()
        self.assertFalse(popup.progress_text.isVisible())
        self.assertFalse(popup.progress_bar.isVisible())

        popup.set_progress(37, "작업 중 37% — 다운로드 (1분 05초)")
        self.app.processEvents()
        self.assertTrue(popup.progress_text.isVisible())
        self.assertTrue(popup.progress_bar.isVisible())
        self.assertEqual(popup.progress_bar.value(), 37)
        self.assertIn("37%", popup.progress_text.text())
        # 팝업 안에 들어오고 버튼과 겹치지 않는지
        from PySide6.QtCore import QPoint, QRect

        def rect(w):
            tl = w.mapTo(popup, QPoint(0, 0))
            return QRect(tl.x(), tl.y(), w.width(), w.height())

        r_bar = rect(popup.progress_bar)
        r_btn = rect(popup.chat_btn)
        self.assertTrue(popup.rect().contains(r_bar))
        self.assertFalse(r_bar.intersects(r_btn))
        self.assertLessEqual(r_bar.bottom(), r_btn.top())

        popup.set_progress(None, "작업 중 단계 2/4 — 서버 켜는 중")
        self.app.processEvents()
        self.assertEqual(popup.progress_bar.maximum(), 0)  # 불확정
        popup.clear_progress()
        self.app.processEvents()
        self.assertFalse(popup.progress_bar.isVisible())
        popup.hide_popup()
        popup.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
