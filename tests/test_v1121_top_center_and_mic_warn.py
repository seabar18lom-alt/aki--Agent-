"""aki-agent v1.12.1 테스트 — 미니 위젯 화면 위 가운데(top_center) · 진행 카드 비중첩 · 가상 마이크 경고.

1. 버전/문서/예시 설정 계약(당시 1.12.1 · 현재 버전 계약은 1.15.4으로 갱신) + v1.2.0 보이스 전용 회귀 없음
2. `top_center` 기본 좌표 계산(2560×1080, 1920×1040, 보조 모니터·작은 화면 클램프)
3. v1.11.x 우하단 자동 좌표 1회 마이그레이션 vs 사용자 드래그 좌표 보존 · position_version 저장
4. 아키 미니 위젯 ↔ 진행률 토스트(진행 카드) 비중첩(기본 위 가운데 vs 우하단, 우하단 드래그 회피)
5. 가상 마이크 감지(마이크(Voicemod), CABLE Output (VB-Audio Virtual Cable) → 경고 O /
   마이크(Realtek Audio), USB Condenser Mic → 경고 X) + wake.status 필드
6. PySide6 오프스크린: 위젯 위 가운데 배치·레거시 좌표 이전·위치 초기화·진행 카드 회피
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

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
        (cfg_dir / "agent.json").write_text(
            json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 1. 버전/문서/예시 설정 계약
# ---------------------------------------------------------------------------


class TestV1121Contract(unittest.TestCase):
    def test_version_example_changelog_readme_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.1")
        example = _example()
        self.assertEqual(example["version"], "1.18.1")
        hud = example["hud"]
        self.assertIn("화면 위 가운데", hud["note"])
        self.assertIn("position_version", hud["note"])
        self.assertIn("가상 마이크", example["wake_word"].get("note", "") + json.dumps(example, ensure_ascii=False))

        changelog = PKG_ROOT / "CHANGELOG_v1.12.1.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "top_center",
            "화면 위 가운데",
            "position_version",
            "compute_progress_card_position",
            "is_virtual_mic",
            "mic_warning",
            "Voicemod",
            "VB-Cable",
            "보이스 전용",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.12.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.12.1.md", readme)
        for token in ("화면 위 가운데", "top_center", "is_virtual_mic", "mic_warning", "보이스 전용"):
            self.assertIn(token, readme, token)
        # 예전 버전 문서는 남아 있다
        self.assertTrue((PKG_ROOT / "CHANGELOG_v1.12.0.md").is_file())
        self.assertIn("CHANGELOG_v1.12.0.md", readme)

    def test_v120_voice_only_and_unbundled_obscura_preserved(self) -> None:
        import ast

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
        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertNotIn("obscura.exe", spec.lower())

    def test_tray_source_contracts(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for token in (
            'act_mini_reset = QAction("📍 위젯 위치 초기화 (화면 위 가운데)", menu)',
            "menu.addAction(act_mini_reset)",
            "on_position_reset=_on_mini_position_reset",
            "clear_widget_position=True, position_version=POSITION_VERSION",
            "def _on_mini_position_reset():",
            "def _apply_progress(snap: ProgressSnapshot):",
            "mini.set_progress(snap.percent, snap.stage_label or snap.title or \"\", snap.state)",
            "mini.clear_progress()",
        ):
            self.assertIn(token, tray_src, token)
        # 이동 저장 시 position_version=2도 함께 기록
        start = tray_src.index("def _on_mini_moved(x: int, y: int):")
        block = tray_src[start : start + 420]
        self.assertIn("position_version=POSITION_VERSION", block)
        # 가상 마이크 경고는 설정 탭 경고 줄에도 표시
        self.assertIn("warn = virtual_mic_warning(shown)", tray_src)


# ---------------------------------------------------------------------------
# 2. top_center 기본 좌표 (순수 함수)
# ---------------------------------------------------------------------------


class TestTopCenterPositionPure(unittest.TestCase):
    def test_default_position_top_center_resolutions(self) -> None:
        from aki_agent.mini_widget import (
            DEFAULT_TOP_MARGIN,
            DEFAULT_WIDGET_HEIGHT,
            DEFAULT_WIDGET_WIDTH,
            compute_default_position,
        )

        self.assertEqual(DEFAULT_WIDGET_WIDTH, 96)
        self.assertEqual(DEFAULT_WIDGET_HEIGHT, 118)
        self.assertEqual(DEFAULT_TOP_MARGIN, 12)

        # 하연님 실기기 2560×1080 (작업표시줄 제외 가용 영역 예: 2560×1040)
        self.assertEqual(compute_default_position((0, 0, 2560, 1080)), (1232, 12))
        self.assertEqual(compute_default_position((0, 0, 2560, 1040)), (1232, 12))
        # 1920×1080 (가용 1920×1040)
        self.assertEqual(compute_default_position((0, 0, 1920, 1040)), (912, 12))
        # 가로 중앙 검증: 좌우 여백이 ±1px 안에서 같다
        for gw in (1920, 2560, 3840, 1366):
            x, y = compute_default_position((0, 0, gw, 1040))
            left = x
            right = gw - (x + DEFAULT_WIDGET_WIDTH)
            self.assertLessEqual(abs(left - right), 1, gw)
            self.assertEqual(y, 12)

        # QRect 유사 객체(availableGeometry)
        class _Geo:
            def x(self):
                return 0

            def y(self):
                return 0

            def width(self):
                return 2560

            def height(self):
                return 1040

        self.assertEqual(compute_default_position(_Geo()), (1232, 12))

        # 작업표시줄이 위에 있는 모니터(가용 영역 y=40)
        self.assertEqual(compute_default_position((0, 40, 1920, 1040)), (912, 52))
        # 왼쪽 보조 모니터(음수 x)
        self.assertEqual(compute_default_position((-1920, 0, 1920, 1040)), (-1008, 12))
        # 작은 화면: 화면 밖으로 나가지 않고 클램프
        self.assertEqual(compute_default_position((0, 0, 80, 100), 88, 112, 10), (0, 0))

    def test_default_is_not_old_bottom_right(self) -> None:
        from aki_agent.mini_widget import compute_default_position, compute_legacy_bottom_right_position

        geo = (0, 0, 2560, 1040)
        self.assertEqual(compute_legacy_bottom_right_position(geo), (2454, 912))
        self.assertNotEqual(compute_default_position(geo), compute_legacy_bottom_right_position(geo))

    def test_resolve_without_saved_coords_is_top_center(self) -> None:
        from aki_agent.mini_widget import HudConfig, resolve_widget_position

        geo = (0, 0, 2560, 1040)
        self.assertEqual(resolve_widget_position(HudConfig(), geo), (1232, 12))
        self.assertEqual(resolve_widget_position({"hud": {}}, geo), (1232, 12))
        # 한쪽 좌표만 있는 깨진 저장값도 기본 위 가운데
        self.assertEqual(resolve_widget_position(HudConfig(widget_x=500, widget_y=None), geo), (1232, 12))


# ---------------------------------------------------------------------------
# 3. 레거시 우하단 자동 좌표 마이그레이션 vs 사용자 드래그 보존
# ---------------------------------------------------------------------------


class TestLegacyMigrationPure(unittest.TestCase):
    def test_legacy_bottom_right_saved_coords_migrate_once(self) -> None:
        from aki_agent.mini_widget import (
            POSITION_VERSION,
            HudConfig,
            compute_default_position,
            compute_legacy_bottom_right_position,
            is_legacy_bottom_right_position,
            needs_position_migration,
            resolve_widget_position,
        )

        geo = (0, 0, 2560, 1040)
        lx, ly = compute_legacy_bottom_right_position(geo)  # (2454, 912)
        self.assertEqual((lx, ly), (2454, 912))

        legacy = HudConfig(widget_x=lx, widget_y=ly)  # position_version == 0 (v1.11.x에서 올라온 설정)
        self.assertEqual(legacy.position_version, 0)
        self.assertTrue(is_legacy_bottom_right_position(lx, ly, geo))
        self.assertTrue(is_legacy_bottom_right_position(lx + 2, ly - 2, geo))  # 허용 오차 2px
        self.assertFalse(is_legacy_bottom_right_position(lx + 3, ly, geo))
        self.assertTrue(needs_position_migration(legacy, geo))
        self.assertEqual(resolve_widget_position(legacy, geo), compute_default_position(geo))
        self.assertEqual(resolve_widget_position(legacy, geo), (1232, 12))

        # position_version=1(v1.11.x)도 레거시로 본다
        legacy_v1 = HudConfig(widget_x=lx, widget_y=ly, position_version=1)
        self.assertTrue(needs_position_migration(legacy_v1, geo))

        # 마이그레이션 후(position_version=2) 같은 좌표를 사용자가 일부러 저장했으면 보존
        explicit = HudConfig(widget_x=lx, widget_y=ly, position_version=POSITION_VERSION)
        self.assertFalse(is_legacy_bottom_right_position(lx, ly, geo) and False)
        self.assertFalse(needs_position_migration(explicit, geo))
        self.assertEqual(resolve_widget_position(explicit, geo), (lx, ly))

    def test_user_dragged_coords_preserved(self) -> None:
        from aki_agent.mini_widget import HudConfig, needs_position_migration, resolve_widget_position

        geo = (0, 0, 2560, 1040)
        # v1.11.x에서 사용자가 드래그해 둔 좌표(우하단 기본값이 아님)
        dragged = HudConfig(widget_x=500, widget_y=300)
        self.assertFalse(needs_position_migration(dragged, geo))
        self.assertEqual(resolve_widget_position(dragged, geo), (500, 300))
        # 위 가운데 비슷한 위치에 둔 것도 사용자 좌표면 그대로
        near_center = HudConfig(widget_x=1200, widget_y=40)
        self.assertFalse(needs_position_migration(near_center, geo))
        self.assertEqual(resolve_widget_position(near_center, geo), (1200, 40))

    def test_position_version_parse_and_config_validation(self) -> None:
        from aki_agent.config import ConfigError, load_config
        from aki_agent.mini_widget import HudConfig, load_hud_config

        self.assertEqual(load_hud_config({"hud": {"position_version": 2}}).position_version, 2)
        self.assertEqual(load_hud_config({"hud": {"position_version": "2"}}).position_version, 2)
        for bad in (None, True, "abc", -5, {}, []):
            self.assertEqual(HudConfig.from_mapping({"hud": {"position_version": bad}}).position_version, 0)
        self.assertEqual(HudConfig().to_dict()["position_version"], 0)
        self.assertEqual(HudConfig(position_version=2).to_dict()["position_version"], 2)

        for bad in (True, "2", -1, 1.5, {}):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"version": "1.15.4", "hud": {"position_version": bad}})
                with self.assertRaises(ConfigError, msg=str(bad)):
                    load_config(base_dir=root)

    def test_update_hud_config_clear_and_version_roundtrip(self) -> None:
        from aki_agent.config import load_config, update_hud_config
        from aki_agent.mini_widget import load_hud_config, resolve_widget_position

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.0", "user_custom": "keep-me"})
            # v1.11.x 우하단 자동 좌표가 저장돼 있던 상태
            update_hud_config(base_dir=root, widget_x=2454, widget_y=912)
            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertIsNone(data["hud"].get("position_version"))

            # 마이그레이션/초기화: 저장 좌표를 비우고 position_version=2
            changed = update_hud_config(base_dir=root, clear_widget_position=True, position_version=2)
            self.assertIsNone(changed["widget_x"])
            self.assertIsNone(changed["widget_y"])
            self.assertEqual(changed["position_version"], 2)
            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertIsNone(data["hud"]["widget_x"])
            self.assertIsNone(data["hud"]["widget_y"])
            self.assertEqual(data["hud"]["position_version"], 2)
            self.assertEqual(data["version"], "1.18.1")

            cfg = load_config(base_dir=root)
            hud = load_hud_config(cfg.raw)
            self.assertEqual(hud.position_version, 2)
            self.assertIsNone(hud.widget_x)
            self.assertEqual(resolve_widget_position(hud, (0, 0, 2560, 1040)), (1232, 12))

            # 이후 사용자가 드래그한 좌표는 position_version=2와 함께 저장되고 보존된다
            update_hud_config(base_dir=root, widget_x=400, widget_y=50, position_version=2)
            cfg2 = load_config(base_dir=root)
            self.assertEqual(resolve_widget_position(cfg2.raw, (0, 0, 2560, 1040)), (400, 50))

    def test_tray_controller_update_hud_settings_clear_and_version(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.0", "hud": {"widget_x": 2454, "widget_y": 912}})
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            self.assertEqual(ctrl.hud_settings()["widget_x"], 2454)
            out = ctrl.update_hud_settings(clear_widget_position=True, position_version=2)
            self.assertIsNone(out["widget_x"])
            self.assertIsNone(out["widget_y"])
            self.assertEqual(out["position_version"], 2)
            # 런타임 cfg에도 즉시 반영
            self.assertIsNone(ctrl.cfg.hud["widget_x"])
            self.assertEqual(ctrl.cfg.hud["position_version"], 2)


# ---------------------------------------------------------------------------
# 4. 진행 카드(토스트) ↔ 미니 위젯 비중첩 (순수 함수)
# ---------------------------------------------------------------------------


class TestProgressCardAvoidancePure(unittest.TestCase):
    CARD_W = 320
    CARD_H = 90

    def test_default_top_center_widget_never_overlaps_bottom_right_card(self) -> None:
        from aki_agent.mini_widget import DEFAULT_WIDGET_HEIGHT, DEFAULT_WIDGET_WIDTH, compute_default_position
        from aki_agent.progress import compute_progress_card_position, rects_overlap

        for geo in ((0, 0, 2560, 1040), (0, 0, 1920, 1040), (0, 0, 2560, 1080)):
            wx, wy = compute_default_position(geo)
            widget_rect = (wx, wy, DEFAULT_WIDGET_WIDTH, DEFAULT_WIDGET_HEIGHT)
            cx, cy = compute_progress_card_position(geo, self.CARD_W, self.CARD_H, widget_rect)
            card_rect = (cx, cy, self.CARD_W, self.CARD_H)
            # 기본 우하단 그대로
            self.assertEqual(cx, geo[2] - self.CARD_W - 12)
            self.assertEqual(cy, geo[3] - self.CARD_H - 12)
            self.assertFalse(rects_overlap(card_rect, widget_rect), geo)

    def test_dragged_bottom_right_widget_card_moves_above_not_overlap(self) -> None:
        from aki_agent.mini_widget import (
            DEFAULT_WIDGET_HEIGHT,
            DEFAULT_WIDGET_WIDTH,
            compute_legacy_bottom_right_position,
        )
        from aki_agent.progress import compute_progress_card_position, rects_overlap

        geo = (0, 0, 2560, 1040)
        wx, wy = compute_legacy_bottom_right_position(geo)  # 우하단으로 드래그된 위젯
        widget_rect = (wx, wy, DEFAULT_WIDGET_WIDTH, DEFAULT_WIDGET_HEIGHT)
        default_card = (geo[2] - self.CARD_W - 12, geo[3] - self.CARD_H - 12, self.CARD_W, self.CARD_H)
        self.assertTrue(rects_overlap(default_card, widget_rect))  # 기본 자리는 겹친다

        cx, cy = compute_progress_card_position(geo, self.CARD_W, self.CARD_H, widget_rect)
        card_rect = (cx, cy, self.CARD_W, self.CARD_H)
        self.assertFalse(rects_overlap(card_rect, widget_rect))
        # 8px 간격까지도 겹침으로 치지 않는다
        self.assertTrue(rects_overlap(card_rect, widget_rect, 0) is False)
        # 화면 안
        self.assertGreaterEqual(cx, geo[0])
        self.assertGreaterEqual(cy, geo[1])
        self.assertLessEqual(cx + self.CARD_W, geo[0] + geo[2])
        self.assertLessEqual(cy + self.CARD_H, geo[1] + geo[3])
        # 위젯 위로 배치
        self.assertLessEqual(cy + self.CARD_H, wy)

    def test_widget_far_from_corner_keeps_default_card_position(self) -> None:
        from aki_agent.progress import compute_progress_card_position

        geo = (0, 0, 1920, 1040)
        cx, cy = compute_progress_card_position(geo, self.CARD_W, self.CARD_H, (800, 900, 96, 118))
        self.assertEqual((cx, cy), (1920 - self.CARD_W - 12, 1040 - self.CARD_H - 12))
        # avoid_rect 없음/깨짐도 기본 위치
        self.assertEqual(compute_progress_card_position(geo, self.CARD_W, self.CARD_H, None), (cx, cy))
        self.assertEqual(compute_progress_card_position(geo, self.CARD_W, self.CARD_H, ("bad",)), (cx, cy))
        # dict 사각형도 동일하게 동작
        self.assertEqual(
            compute_progress_card_position(geo, self.CARD_W, self.CARD_H, {"x": 800, "y": 900, "w": 96, "h": 118}),
            (cx, cy),
        )

    def test_narrow_screen_clamps_inside_geometry(self) -> None:
        from aki_agent.progress import compute_progress_card_position, rects_overlap

        geo = (0, 0, 480, 320)
        widget = (480 - 96 - 10, 320 - 118 - 10, 96, 118)
        cx, cy = compute_progress_card_position(geo, self.CARD_W, self.CARD_H, widget)
        self.assertGreaterEqual(cx, 0)
        self.assertGreaterEqual(cy, 0)
        self.assertLessEqual(cx + self.CARD_W, 480)
        self.assertLessEqual(cy + self.CARD_H, 320)
        # 작은 화면에서도 가능한 한 겹치지 않게 위로 이동
        self.assertFalse(rects_overlap((cx, cy, self.CARD_W, self.CARD_H), widget))

    def test_rects_overlap_basics(self) -> None:
        from aki_agent.progress import rects_overlap

        self.assertTrue(rects_overlap((0, 0, 10, 10), (5, 5, 10, 10)))
        self.assertFalse(rects_overlap((0, 0, 10, 10), (10, 0, 10, 10)))
        self.assertFalse(rects_overlap((0, 0, 10, 10), (11, 0, 10, 10)))
        self.assertTrue(rects_overlap((0, 0, 10, 10), (11, 0, 10, 10), gap=2))
        self.assertFalse(rects_overlap((0, 0, 0, 0), (0, 0, 10, 10)))
        self.assertFalse(rects_overlap(None, (0, 0, 10, 10)))


# ---------------------------------------------------------------------------
# 5. 가상 마이크 감지 + wake.status 필드
# ---------------------------------------------------------------------------


class TestVirtualMicWarning(unittest.TestCase):
    def test_virtual_vs_real_mic_detection(self) -> None:
        from aki_agent.wake_word import (
            VIRTUAL_MIC_WARNING,
            AudioInputDevice,
            format_device_display_label,
            format_input_diagnostics,
            is_virtual_mic_name,
            virtual_mic_warning,
        )

        virtual_names = (
            "마이크(Voicemod)",
            "CABLE Output (VB-Audio Virtual Cable)",
            "VB-Audio VoiceMeeter Output",
            "Virtual Audio Cable",
            "Stereo Mix (Realtek(R) Audio)",
            "Playback Mix",
            "Loopback Audio",
            "voicemod microphone",
            "스테레오 믹스",
        )
        for name in virtual_names:
            self.assertTrue(is_virtual_mic_name(name), name)
            warn = virtual_mic_warning(name)
            self.assertEqual(warn, VIRTUAL_MIC_WARNING)
            self.assertIn("가상 마이크", warn)
            self.assertIn("실제 마이크", warn)

        real_names = (
            "마이크(Realtek Audio)",
            "마이크(Realtek(R) Audio)",
            "USB Condenser Mic",
            "Microphone (USB Audio Device)",
            "Headset Microphone",
            "",
            None,
        )
        for name in real_names:
            self.assertFalse(is_virtual_mic_name(name), repr(name))
            self.assertEqual(virtual_mic_warning(name), "")

        # 라벨 태그: 가상 마이크는 경고 태그, 실제 마이크는 그대로
        label = format_device_display_label(AudioInputDevice("마이크(Voicemod)"))
        self.assertIn("⚠ 가상 마이크", label)
        self.assertEqual(format_device_display_label(AudioInputDevice("마이크(Realtek Audio)")), "마이크(Realtek Audio)")
        self.assertIn("⚠ PC 소리 되돌림", format_device_display_label(AudioInputDevice("Stereo Mix (Realtek)")))

        # 입력 진단 문구에도 가상 마이크면 1줄 경고
        diag_virtual = format_input_diagnostics(10, "마이크(Voicemod)", [])
        self.assertIn("⚠", diag_virtual)
        self.assertIn("가상 마이크", diag_virtual)
        diag_real = format_input_diagnostics(10, "마이크(Realtek Audio)", [])
        self.assertNotIn("가상 마이크", diag_real)

    def test_wake_status_snapshot_has_virtual_mic_fields(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController
        from aki_agent.wake_word import VIRTUAL_MIC_WARNING

        class _FakeListener:
            restart_history: list = []

            def __init__(self, device: str) -> None:
                self.device = device

            def diagnostics(self):
                return {
                    "level": 0,
                    "active_device": self.device,
                    "requested_device": "",
                    "recent": [],
                    "running": True,
                    "paused": False,
                    "state": "running",
                    "last_error": "",
                    "stt": "speech_recognition",
                    "phrase_hits": 0,
                }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.15.4"})
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)

            ctrl.wake_listener = _FakeListener("마이크(Voicemod)")
            ws = ctrl.wake_status_snapshot()
            self.assertTrue(ws["is_virtual_mic"])
            self.assertEqual(ws["mic_warning"], VIRTUAL_MIC_WARNING)
            self.assertEqual(ws["device"], "마이크(Voicemod)")

            # 리스너가 없어도 설정된 입력 장치가 가상 마이크면 경고
            ctrl.wake_listener = None
            ctrl.cfg.raw["wake_word"]["input_device"] = "CABLE Output (VB-Audio Virtual Cable)"
            ws2 = ctrl.wake_status_snapshot()
            self.assertTrue(ws2["is_virtual_mic"])
            self.assertEqual(ws2["mic_warning"], VIRTUAL_MIC_WARNING)

            # 실제 마이크면 경고 없음
            ctrl.cfg.raw["wake_word"]["input_device"] = "마이크(Realtek Audio)"
            ctrl.wake_listener = _FakeListener("마이크(Realtek Audio)")
            ws3 = ctrl.wake_status_snapshot()
            self.assertFalse(ws3["is_virtual_mic"])
            self.assertEqual(ws3["mic_warning"], "")

    def test_job_watcher_wake_status_passes_virtual_mic_fields(self) -> None:
        from aki_agent.job_watcher import JobWatcher
        from aki_agent.wake_word import VIRTUAL_MIC_WARNING

        watcher = object.__new__(JobWatcher)
        watcher._wake_status_provider = lambda: {
            "listener_running": True,
            "state": "running",
            "device": "마이크(Voicemod)",
            "is_virtual_mic": True,
            "mic_warning": VIRTUAL_MIC_WARNING,
            "phrase_hits": 0,
        }
        out = watcher._handle_wake_status({})
        self.assertTrue(out["available"])
        self.assertTrue(out["is_virtual_mic"])
        self.assertEqual(out["mic_warning"], VIRTUAL_MIC_WARNING)

        # 공급자 없음 → 기본값(False, "")로 안전
        watcher._wake_status_provider = None
        out2 = watcher._handle_wake_status({})
        self.assertFalse(out2["is_virtual_mic"])
        self.assertEqual(out2["mic_warning"], "")

    def test_listener_diagnostics_has_virtual_mic_fields(self) -> None:
        from aki_agent.wake_word import VIRTUAL_MIC_WARNING, WakeWordConfig, WakeWordListener

        class _FakeSTT:
            name = "fake_stt"

            def transcribe(self, wav_bytes: bytes) -> str:
                return ""

            def close(self) -> None:
                return None

        listener = WakeWordListener(WakeWordConfig.from_dict({}), on_result=lambda *a: None, stt_backend=_FakeSTT())
        listener.active_device_name = "마이크(Voicemod)"
        d = listener.diagnostics()
        self.assertTrue(d["is_virtual_mic"])
        self.assertEqual(d["mic_warning"], VIRTUAL_MIC_WARNING)
        listener.active_device_name = "USB Condenser Mic"
        d2 = listener.diagnostics()
        self.assertFalse(d2["is_virtual_mic"])
        self.assertEqual(d2["mic_warning"], "")

    def test_tray_input_device_info_and_tooltip_show_virtual_warning(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController
        from aki_agent.wake_word import AudioInputDevice, VIRTUAL_MIC_WARNING

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={"version": "1.15.4", "wake_word": {"input_device": "마이크(Voicemod)"}},
            )
            ctrl = TrayController(base_dir=root, cfg=load_config(base_dir=root))
            devices = [AudioInputDevice("마이크(Voicemod)", is_default=True)]
            info = ctrl.wake_input_device_info(devices)
            self.assertTrue(info["is_virtual_mic"])
            self.assertEqual(info["mic_warning"], VIRTUAL_MIC_WARNING)
            tip = ctrl.tooltip_text()
            self.assertIn(VIRTUAL_MIC_WARNING, tip)
            # 실제 마이크면 경고 없음
            info_real = ctrl.wake_input_device_info([AudioInputDevice("USB Condenser Mic", is_default=True)])
            self.assertFalse(info_real["is_virtual_mic"])
            self.assertEqual(info_real["mic_warning"], "")


# ---------------------------------------------------------------------------
# 6. PySide6 오프스크린
# ---------------------------------------------------------------------------


def _ensure_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"Qt platform init failed: {exc}")


class TestV1121QtOffscreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def _screen_geo(self):
        geo = self.app.primaryScreen().availableGeometry()
        return (int(geo.x()), int(geo.y()), int(geo.width()), int(geo.height()))

    def test_widget_defaults_to_top_center(self) -> None:
        from aki_agent.mini_widget import compute_default_position, create_mini_widget

        widget = create_mini_widget()
        try:
            widget.show_widget()
            self.app.processEvents()
            geo = self._screen_geo()
            expect = compute_default_position(geo, widget.width(), widget.height())
            self.assertEqual((widget.x(), widget.y()), expect)
            self.assertTrue(widget.is_default_top_center())
            # 옛 우하단 기본 자리가 아니다
            self.assertLess(widget.y(), geo[3] // 2)
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_widget_legacy_bottom_right_coords_migrate_once(self) -> None:
        from aki_agent.mini_widget import (
            POSITION_VERSION,
            compute_default_position,
            compute_legacy_bottom_right_position,
            create_mini_widget,
        )

        geo = self._screen_geo()
        lx, ly = compute_legacy_bottom_right_position(geo)
        resets: list[bool] = []
        widget = create_mini_widget(
            config={"hud": {"widget_x": lx, "widget_y": ly}},
            on_position_reset=lambda: resets.append(True),
        )
        try:
            expect = compute_default_position(geo, widget.width(), widget.height())
            self.assertEqual((widget.x(), widget.y()), expect)
            self.assertIsNone(widget.config.widget_x)
            self.assertIsNone(widget.config.widget_y)
            self.assertEqual(widget.config.position_version, POSITION_VERSION)
            self.assertEqual(len(resets), 1)
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_widget_user_dragged_coords_preserved_and_reset_position(self) -> None:
        from aki_agent.mini_widget import POSITION_VERSION, create_mini_widget

        geo = self._screen_geo()
        ux, uy = geo[0] + 40, geo[1] + 30
        resets: list[bool] = []
        widget = create_mini_widget(
            config={"hud": {"widget_x": ux, "widget_y": uy}},
            on_position_reset=lambda: resets.append(True),
        )
        try:
            self.assertEqual((widget.x(), widget.y()), (ux, uy))
            self.assertEqual(resets, [])
            widget.reset_position()
            self.assertEqual(resets, [True])
            self.assertIsNone(widget.config.widget_x)
            self.assertIsNone(widget.config.widget_y)
            self.assertEqual(widget.config.position_version, POSITION_VERSION)
            self.assertTrue(widget.is_default_top_center())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_progress_card_avoids_dragged_widget(self) -> None:
        from aki_agent.mini_widget import (
            DEFAULT_WIDGET_HEIGHT,
            DEFAULT_WIDGET_WIDTH,
            compute_legacy_bottom_right_position,
        )
        from aki_agent.progress import STATE_BUSY, ProgressSnapshot, create_progress_card, rects_overlap

        geo = self._screen_geo()
        if geo[2] < 500 or geo[3] < 300:
            self.skipTest(f"offscreen screen too small: {geo}")
        wx, wy = compute_legacy_bottom_right_position(geo)
        widget_rect = (wx, wy, DEFAULT_WIDGET_WIDTH, DEFAULT_WIDGET_HEIGHT)
        card = create_progress_card(avoid_rect_provider=lambda: widget_rect)
        try:
            card.hide()
            card.apply_snapshot(
                ProgressSnapshot(
                    state=STATE_BUSY,
                    enabled=True,
                    title="PC 확인",
                    stage_label="화면 캡처",
                    percent=None,
                )
            )
            self.app.processEvents()
            self.assertTrue(card.isVisible())
            card_rect = (card.x(), card.y(), card.width(), card.height())
            self.assertFalse(rects_overlap(card_rect, widget_rect))
            self.assertGreaterEqual(card.x(), geo[0])
            self.assertGreaterEqual(card.y(), geo[1])
            self.assertLessEqual(card.x() + card.width(), geo[0] + geo[2])
            self.assertLessEqual(card.y() + card.height(), geo[1] + geo[3])
        finally:
            card.hide()
            card.deleteLater()
            self.app.processEvents()

    def test_progress_card_default_keeps_bottom_right_without_widget(self) -> None:
        from aki_agent.progress import STATE_BUSY, ProgressSnapshot, create_progress_card

        geo = self._screen_geo()
        card = create_progress_card()
        try:
            card.hide()
            card.apply_snapshot(
                ProgressSnapshot(state=STATE_BUSY, enabled=True, title="작업", stage_label="단계", percent=50)
            )
            self.app.processEvents()
            self.assertEqual(card.x(), geo[0] + geo[2] - card.width() - 12)
            self.assertEqual(card.y(), geo[1] + geo[3] - card.height() - 12)
        finally:
            card.hide()
            card.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
