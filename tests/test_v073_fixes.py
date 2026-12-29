"""v0.7.3 수정 테스트.

- 설정 창 보이스 탭의 가중치(.pth/.ckpt) 빈 경로 거짓 경고 수정
- temperature가 null/""일 때 빈칸 대신 기본값 1로 보이고 저장 시 1로 정리
- 호출어 인사(ack) 문구가 팝업 말풍선으로 새지 않고 실제 응답만 표시
- 팝업 하단 '🎙️ 말하기' 버튼·mic_clicked 제거
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from aki_agent.config import load_config
from aki_agent.gpt_sovits_server import GPTSoVITSServerManager
from aki_agent.tray_app import (
    TrayController,
    TraySettings,
    _normalize_temperature,
    load_tray_settings,
    save_tray_settings,
)
from aki_agent.wake_word import WakeConversation, WakeState, WakeWordConfig

PKG_ROOT = Path(__file__).resolve().parent.parent


def _make_gpt_sovits_dir(parent: Path, name: str = "GPT-SoVITS") -> Path:
    d = parent / name
    (d / "runtime").mkdir(parents=True)
    (d / "runtime" / "python.exe").write_text("", encoding="utf-8")
    (d / "api_v2.py").write_text("", encoding="utf-8")
    (d / "GPT_SoVITS" / "configs").mkdir(parents=True)
    (d / "GPT_SoVITS" / "configs" / "tts_infer.yaml").write_text("x: 1\n", encoding="utf-8")
    return d


def _make_root(
    root: Path,
    *,
    install_dir: str = "",
    pth: str = "",
    ckpt: str = "",
    temperature="__omit__",
) -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
    shutil.copy2(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
    extra: dict = {}
    if temperature != "__omit__":
        extra["temperature"] = temperature
    gs: dict = {
        "enabled": True,
        "sovits_weights_path": pth,
        "gpt_weights_path": ckpt,
        "server": {
            "auto_start": True,
            "install_dir": install_dir,
            "python_exe": "runtime/python.exe",
            "yaml": "GPT_SoVITS/configs/tts_infer.yaml",
            "startup_timeout_sec": 5.0,
        },
    }
    if extra:
        gs["extra_params"] = extra
    agent = {"version": "0.7.3", "voice": {"provider": "gpt_sovits", "gpt_sovits": gs}}
    (cfg_dir / "agent.json").write_text(json.dumps(agent, ensure_ascii=False), encoding="utf-8")


def _make_ctrl(root: Path) -> TrayController:
    mgr = GPTSoVITSServerManager(
        server_cfg={"auto_start": True, "install_dir": ""},
        base_dir=root,
        http_get=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("down")),
        discover_roots=[root],
    )
    cfg = load_config(base_dir=root)
    return TrayController(base_dir=root, cfg=cfg, server_manager=mgr)


class TestWeightDiagnosticsV073(unittest.TestCase):
    def test_configured_weights_no_false_empty_warning(self):
        """설정에 .pth/.ckpt가 실제로 있으면 '경로가 비어 있어' 경고가 뜨지 않는다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gs_dir = _make_gpt_sovits_dir(root)
            pth = gs_dir / "aki_v3.pth"
            ckpt = gs_dir / "aki_v3.ckpt"
            pth.write_text("x", encoding="utf-8")
            ckpt.write_text("x", encoding="utf-8")
            _make_root(root, install_dir=str(gs_dir), pth=str(pth), ckpt=str(ckpt))
            ctrl = _make_ctrl(root)

            # 1) 대화상자처럼 실제 입력값(.pth/.ckpt 포함)을 넘기면 경고 0
            st = TraySettings(
                server_auto_start=True,
                server_install_dir=str(gs_dir),
                server_python_exe="runtime/python.exe",
                server_yaml="GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=str(pth),
                gpt_weights_path=str(ckpt),
            )
            diag = ctrl.server_diagnostics(st)
            self.assertEqual(diag["warnings"], [], diag["warnings"])
            self.assertNotIn("비어 있어", diag["text"])

            # 2) settings를 안 넘기면 config의 경로를 그대로 본다
            diag_cfg = ctrl.server_diagnostics()
            self.assertFalse(any("비어 있어" in w for w in diag_cfg["warnings"]), diag_cfg["warnings"])

            # 3) settings에서 가중치 필드를 지정하지 않으면(None) config 값을 유지한다
            st_no_w = TraySettings(
                server_auto_start=True,
                server_install_dir=str(gs_dir),
                server_python_exe="runtime/python.exe",
                server_yaml="GPT_SoVITS/configs/tts_infer.yaml",
            )
            self.assertIsNone(st_no_w.sovits_weights_path)
            diag_no_w = ctrl.server_diagnostics(st_no_w)
            self.assertEqual(diag_no_w["warnings"], [], diag_no_w["warnings"])

    def test_explicitly_empty_and_missing_weight_warnings(self):
        """대화상자가 명시적으로 빈 값을 보내면 빈 경로 경고, 없는 파일이면 파일 없음 경고."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gs_dir = _make_gpt_sovits_dir(root)
            _make_root(root, install_dir=str(gs_dir), pth="", ckpt="")
            ctrl = _make_ctrl(root)

            # 진짜 경로가 비어 있을 때 (명시적으로 "")
            st_empty = TraySettings(
                server_auto_start=True,
                server_install_dir=str(gs_dir),
                server_python_exe="runtime/python.exe",
                server_yaml="GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path="",
                gpt_weights_path="",
            )
            diag_empty = ctrl.server_diagnostics(st_empty)
            self.assertTrue(any("비어 있어" in w for w in diag_empty["warnings"]), diag_empty["warnings"])
            self.assertTrue(any("서버 기본 가중치" in w for w in diag_empty["warnings"]))

            # 경로는 있는데 실제 파일이 없으면 '파일이 없습니다' 경고
            st_missing = TraySettings(
                server_auto_start=True,
                server_install_dir=str(gs_dir),
                server_python_exe="runtime/python.exe",
                server_yaml="GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=str(gs_dir / "no_such.pth"),
                gpt_weights_path=str(gs_dir / "no_such.ckpt"),
            )
            diag_missing = ctrl.server_diagnostics(st_missing)
            self.assertFalse(any("비어 있어" in w for w in diag_missing["warnings"]), diag_missing["warnings"])
            self.assertTrue(any("SoVITS (.pth) 파일이 없습니다" in w for w in diag_missing["warnings"]))
            self.assertTrue(any("GPT (.ckpt) 파일이 없습니다" in w for w in diag_missing["warnings"]))

    def test_save_preserves_weights_when_none_and_clears_when_empty(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_root(root, pth="C:/models/a.pth", ckpt="C:/models/a.ckpt")
            # None 필드는 기존 config 값을 덮어쓰지 않는다
            save_tray_settings(root, TraySettings(server_install_dir="C:/GPT-SoVITS"))
            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            gs = saved["voice"]["gpt_sovits"]
            self.assertEqual(gs["sovits_weights_path"], "C:/models/a.pth")
            self.assertEqual(gs["gpt_weights_path"], "C:/models/a.ckpt")
            # 명시적 ""는 비운다
            save_tray_settings(root, TraySettings(sovits_weights_path="", gpt_weights_path=""))
            saved2 = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            gs2 = saved2["voice"]["gpt_sovits"]
            self.assertEqual(gs2["sovits_weights_path"], "")
            self.assertEqual(gs2["gpt_weights_path"], "")


class TestTemperatureV073(unittest.TestCase):
    def test_normalize_temperature_values(self):
        self.assertEqual(_normalize_temperature(None), 1)
        self.assertEqual(_normalize_temperature(""), 1)
        self.assertEqual(_normalize_temperature("   "), 1)
        self.assertEqual(_normalize_temperature("abc"), 1)
        self.assertEqual(_normalize_temperature(float("nan")), 1)
        self.assertEqual(_normalize_temperature(True), 1)
        self.assertEqual(_normalize_temperature(1), 1)
        self.assertEqual(_normalize_temperature(1.0), 1)
        self.assertEqual(_normalize_temperature(0.6), 0.6)
        self.assertEqual(_normalize_temperature("0.8"), 0.8)
        self.assertEqual(_normalize_temperature(0), 0)

    def test_null_or_empty_temperature_loads_as_one_and_saves_as_one(self):
        for raw in (None, "", "  "):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _make_root(root, temperature=raw)
                st = load_tray_settings(load_config(base_dir=root))
                self.assertEqual(st.temperature, 1, f"raw={raw!r}")
                save_tray_settings(root, st)
                saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["voice"]["gpt_sovits"]["extra_params"]["temperature"], 1)
                # 저장 후 다시 읽어도 1
                self.assertEqual(load_tray_settings(load_config(base_dir=root)).temperature, 1)

    def test_existing_numeric_temperature_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_root(root, temperature=0.6)
            st = load_tray_settings(load_config(base_dir=root))
            self.assertEqual(st.temperature, 0.6)
            save_tray_settings(root, st)
            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["voice"]["gpt_sovits"]["extra_params"]["temperature"], 0.6)

    def test_save_normalizes_none_temperature(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_root(root)
            save_tray_settings(root, TraySettings(temperature=None))  # type: ignore[arg-type]
            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["voice"]["gpt_sovits"]["extra_params"]["temperature"], 1)


class TestSettingsDialogFieldsV073(unittest.TestCase):
    def test_dialog_passes_weight_fields_and_normalizes_temperature(self):
        """대화상자 상태 새로고침이 실제 .pth/.ckpt 입력값을 넘기는지 소스 계약으로 고정."""
        src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        start = src.index("def _server_settings_from_fields() -> TraySettings:")
        end = src.index("def _refresh_server_status(", start)
        block = src[start:end]
        self.assertIn("sovits_weights_path=ed_pth.text().strip()", block)
        self.assertIn("gpt_weights_path=ed_ckpt.text().strip()", block)
        self.assertIn("_normalize_temperature(st.temperature)", src)
        self.assertNotIn('QLineEdit(str(st.temperature))', src)


class TestWakeAckBubbleV073(unittest.TestCase):
    def _make_conv(self, cfg=None):
        events: list = []
        spoken: list = []
        conv = WakeConversation(
            cfg or WakeWordConfig(),
            speak_fn=lambda text: spoken.append(text),
            think_fn=lambda text: f"대답: {text}",
            listener=None,
            on_assistant_text=lambda text: events.append(text),
            task_runner=lambda fn: fn(),
        )
        return conv, events, spoken

    def test_ack_phrase_is_not_shown_as_assistant_bubble_but_reply_is(self):
        conv, assistant_texts, spoken = self._make_conv()
        self.assertTrue(conv.handle_wake("아키야"))
        # 인사(ack)는 음성으로는 말하지만 말풍선 텍스트로는 나오지 않는다
        self.assertEqual(spoken, ["응, 불렀어?"])
        self.assertEqual(conv.ack_phrases_played, ["응, 불렀어?"])
        self.assertEqual(assistant_texts, [""])
        self.assertNotIn("응, 불렀어?", assistant_texts)
        self.assertEqual(conv.state, WakeState.LISTENING)

        # 실제 질문에는 응답이 말풍선으로 그대로 표시된다
        assistant_texts.clear()
        self.assertTrue(conv.submit_text("오늘 날씨 어때?"))
        self.assertIn("대답: 오늘 날씨 어때?", assistant_texts)
        self.assertEqual(conv.last_assistant_text, "대답: 오늘 날씨 어때?")
        self.assertNotIn("응, 불렀어?", assistant_texts)

    def test_reack_does_not_leak_ack_into_bubble(self):
        conv, assistant_texts, spoken = self._make_conv()
        conv.handle_wake("아키야")
        self.assertTrue(conv.submit_text("질문"))
        assistant_texts.clear()
        # 듣는 중에 다시 호출 → 다음 ack 재생, 말풍선은 비워진다
        self.assertTrue(conv.handle_speech("아키야", "아키야"))
        self.assertEqual(spoken[-1], "네, 여기 있어요!")
        self.assertEqual(assistant_texts, [""])
        self.assertNotIn("네, 여기 있어요!", assistant_texts)


class TestWakePopupNoMicButtonV073(unittest.TestCase):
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
        from aki_agent.wake_popup import POPUP_SUBTITLES, build_popup_stylesheet, create_wake_popup

        cls.create_wake_popup = staticmethod(create_wake_popup)
        cls.POPUP_SUBTITLES = POPUP_SUBTITLES
        cls.qss = build_popup_stylesheet()

    def test_mic_button_and_signal_removed_from_popup_and_qss(self):
        popup = self.create_wake_popup(PKG_ROOT)
        try:
            self.assertFalse(hasattr(popup, "mic_btn"))
            self.assertFalse(hasattr(popup, "mic_clicked"))
            # v1.2.0: '대화창 열기' 버튼·신호도 제거(보이스 전용) → 남는 버튼은 핀 고정 하나
            self.assertFalse(hasattr(popup, "chat_btn"))
            self.assertFalse(hasattr(popup, "open_chat_clicked"))
            self.assertTrue(hasattr(popup, "pin_btn"))
            self.assertNotIn("micBtn", self.qss)
            self.assertNotIn("말하기", self.qss)
        finally:
            popup.deleteLater()
            self.app.processEvents()

    def test_listening_subtitle_is_voice_only(self):
        text = self.POPUP_SUBTITLES["listening"]
        self.assertIn("듣고 있어요", text)
        self.assertIn("말씀해", text)
        self.assertNotIn("대화창", text)
        self.assertNotIn("입력", text)
        self.assertNotIn("말하기", text)

    def test_ack_does_not_appear_as_bubble_but_reply_does(self):
        popup = self.create_wake_popup(PKG_ROOT)
        try:
            popup.show_popup()
            self.app.processEvents()
            conv = WakeConversation(
                WakeWordConfig(),
                speak_fn=lambda text: None,
                think_fn=lambda text: f"대답: {text}",
                listener=None,
                on_assistant_text=popup.set_assistant_text,
                task_runner=lambda fn: fn(),
            )
            conv.handle_wake("아키야")
            self.app.processEvents()
            self.assertFalse(popup.assistant_bubble.isVisible())
            self.assertFalse(popup.chat_scroll.isVisible())
            self.assertNotEqual(popup.assistant_bubble.text().strip(), "응, 불렀어?")

            conv.submit_text("지금 몇 시야?")
            self.app.processEvents()
            self.assertTrue(popup.assistant_bubble.isVisible())
            self.assertEqual(popup.assistant_bubble.text(), "대답: 지금 몇 시야?")
            popup.hide_popup()
        finally:
            popup.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
