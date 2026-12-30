"""aki-agent v1.18.1 테스트 — 업스케일 초상 교체 + Agent Factory 폴더 열기 버튼 잘림 보정.

1. 버전/문서/CHANGELOG/README 계약(1.15.4)
2. 번들 `assets/aki_mini_avatar.png`: 512×512 RGBA(투명 배경), LANCZOS 업스케일 크롭, 머리장식·리본 미절단
   - HUD·전신 로비·미니 위젯·Agent Factory·PWA 아이콘(`/aki-avatar.png`)이 모두 같은 파일을 공유
3. Agent Factory 5단계 `📂 폴더 열기` 버튼: minimumHeight(36)·Fixed 정책 + 결과 카드 표시 후 실제 렌더 높이 ≥ 36px
   (숨김 시점의 낡은 높이 21px 압착 재발 방지) — 960×690 및 최소 창 크기 880×620
4. PySide6 오프스크린: HUD 홈·미니 위젯이 새 512×512 초상을 예외 없이 로드·렌더
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent
ASSET_PATH = PKG_ROOT / "assets" / "aki_mini_avatar.png"
EXPECTED_SHA256 = "e34f03157d9a3dde5b67d8405e8b1d433ebe5fbe83d24b35bc3131bfb169cea1"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _png_ihdr(path: Path) -> tuple[int, int, int, int]:
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG")
    w, h, bit_depth, color_type = struct.unpack(">IIBB", data[16:26])
    return int(w), int(h), int(bit_depth), int(color_type)


class TestV1151Contract(unittest.TestCase):
    def test_version_changelog_readme_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.1")
        example = _example()
        self.assertEqual(example["version"], "1.18.1")

        changelog = PKG_ROOT / "CHANGELOG_v1.15.1.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "512×512",
            "LANCZOS",
            "aki_mini_avatar.png",
            "openFolderButton",
            "setMinimumHeight(36)",
            "04dd5a9d277135ab4798fbeab571a5c1bac76cb08d1ef87c9e37b40cf0d939b6",
            EXPECTED_SHA256,
            "aki-v1151-hud-home.png",
            "aki-v1151-widget.png",
            "aki-v1151-factory-step5.png",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.15.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.15.1.md", readme)
        for token in ("512×512", "RGBA", "openFolderButton", "minimumHeight(36)"):
            self.assertIn(token, readme, token)

        # 웹 PWA 표시 배지/제목·매니페스트 설명도 1.15.4
        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.18.1", index)
        self.assertIn(">v1.18.1<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.18.1", manifest["description"])
            self.assertTrue(any(ic.get("src") == "/aki-avatar.png" for ic in manifest["icons"]))


class TestV1151PortraitAsset(unittest.TestCase):
    def test_portrait_is_512_rgba_transparent_and_framed(self) -> None:
        from aki_agent.factory_builder import decode_png_rgba

        self.assertTrue(ASSET_PATH.is_file(), ASSET_PATH)
        w, h, bit_depth, color_type = _png_ihdr(ASSET_PATH)
        self.assertEqual((w, h), (512, 512))
        self.assertEqual(bit_depth, 8)
        self.assertEqual(color_type, 6, "RGBA PNG여야 합니다")
        data = ASSET_PATH.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), EXPECTED_SHA256)
        size = len(data)
        self.assertGreaterEqual(size, 200_000)
        self.assertLessEqual(size, 450_000)

        dw, dh, pixels = decode_png_rgba(data)
        self.assertEqual((dw, dh), (512, 512))

        def alpha_at(x: int, y: int) -> int:
            return pixels[(y * dw + x) * 4 + 3]

        # 네 모서리·위/좌/우 테두리는 완전 투명(여백), 아래 테두리는 한복으로 자연스럽게 이어짐
        for x, y in ((0, 0), (511, 0), (0, 511), (511, 511)):
            self.assertEqual(alpha_at(x, y), 0)
        self.assertEqual(max(alpha_at(x, 0) for x in range(dw)), 0)
        self.assertEqual(max(alpha_at(0, y) for y in range(dh)), 0)
        self.assertEqual(max(alpha_at(511, y) for y in range(dh)), 0)
        self.assertGreater(max(alpha_at(x, 511) for x in range(dw)), 200)

        # 불투명 영역 bbox: 좌우·위에 잘림 없이 여백이 있고 아래는 화면 밖으로 이어진다
        xs: list[int] = []
        ys: list[int] = []
        for y in range(dh):
            row = y * dw * 4
            for x in range(dw):
                if pixels[row + x * 4 + 3] > 8:
                    xs.append(x)
                    ys.append(y)
        self.assertGreaterEqual(min(xs), 12)
        self.assertLessEqual(max(xs), dw - 13)
        self.assertGreaterEqual(min(ys), 10)
        self.assertEqual(max(ys), 511)

        # 머리장식 파란 리본(오른쪽 위)과 가슴 빨간 리본(아래 중앙)이 잘리지 않고 포함
        blue_count = 0
        for y in range(120, 310):
            for x in range(310, 460):
                i = (y * dw + x) * 4
                r, g, b, a = pixels[i], pixels[i + 1], pixels[i + 2], pixels[i + 3]
                if a > 200 and b > 120 and r < 110 and g < 120:
                    blue_count += 1
        self.assertGreater(blue_count, 400, "머리장식 파란 리본이 보존되어야 합니다")

        red_bow = 0
        for y in range(432, 490):
            for x in range(130, 340):
                i = (y * dw + x) * 4
                r, g, b, a = pixels[i], pixels[i + 1], pixels[i + 2], pixels[i + 3]
                if a > 200 and r > 140 and g < 80 and b < 90:
                    red_bow += 1
        self.assertGreater(red_bow, 250, "가슴 빨간 리본 매듭이 보존되어야 합니다")

    def test_asset_shared_by_hud_widget_factory_and_pwa(self) -> None:
        from aki_agent.hud_window import resolve_hud_avatar_path
        from aki_agent.mini_widget import resolve_mini_avatar_path
        from aki_agent.remote_api import resolve_avatar_file

        self.assertEqual(Path(resolve_hud_avatar_path(PKG_ROOT)).resolve(), ASSET_PATH.resolve())
        self.assertEqual(Path(resolve_mini_avatar_path({}, PKG_ROOT)).resolve(), ASSET_PATH.resolve())
        # PWA 아이콘 `/aki-avatar.png`은 web/ 정적 파일이 아니라 assets/aki_mini_avatar.png 바이트를 서빙한다
        self.assertFalse((PKG_ROOT / "web" / "aki-avatar.png").exists())
        resolved = resolve_avatar_file(PKG_ROOT, PKG_ROOT / "web")
        self.assertIsNotNone(resolved)
        self.assertEqual(Path(resolved).resolve(), ASSET_PATH.resolve())

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn('(str(root / "assets"), "assets")', spec)
        self.assertIn("aki_mini_avatar.png", spec)

        # 외부 avatar_path를 비워 두면 언제나 새 번들 초상을 쓴다(외형 팩 경로 규칙 유지)
        self.assertEqual(_example()["hud"]["avatar_path"], "")


def _ensure_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover - Qt 없는 환경
        raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
    try:
        return QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest(f"Qt platform init failed: {exc}")


class TestV1151FactoryButtonQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def _make(self):
        from aki_agent.factory_builder import AgentBlueprint
        from aki_agent.factory_window import create_factory_window

        bp = AgentBlueprint(
            agent_name="아키",
            wake_phrase="아키야",
            persona_tone="friendly",
            persona_prompt="조선의 단아한 한복을 입은 노래하는 2D 버튜버 비서 · 차분하고 다정하게",
            avatar_image_path=str(ASSET_PATH.resolve()),
            hud_theme="najeon_dark",
            widget_anchor="top_center",
        )
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        win = create_factory_window(
            base_dir=PKG_ROOT,
            template_dir=PKG_ROOT,
            initial=bp,
            output_dir=Path(td.name) / "packages",
        )
        self.addCleanup(self._dispose, win)
        return win

    def _dispose(self, win) -> None:
        try:
            win.close()
            win.dispose()
        except Exception:
            pass
        self.app.processEvents()

    def test_open_folder_button_not_clipped_after_generation(self) -> None:
        from PySide6.QtWidgets import QSizePolicy

        for width, height in ((960, 690), (880, 620)):
            with self.subTest(size=(width, height)):
                win = self._make()
                win.resize(width, height)
                win.show()
                self.app.processEvents()
                win.go_to_step(4)
                self.app.processEvents()
                self.assertIsNotNone(win.generate_package())
                self.app.processEvents()

                btn = win.btn_open_folder
                self.assertEqual(btn.text(), "📂 폴더 열기")
                self.assertEqual(btn.objectName(), "openFolderButton")
                self.assertGreaterEqual(btn.minimumHeight(), 36)
                self.assertEqual(btn.sizePolicy().verticalPolicy(), QSizePolicy.Policy.Fixed)
                # 핵심 회귀 방지: 실제 렌더 높이가 최소 높이·크기 힌트보다 작게 압착되지 않는다
                self.assertGreaterEqual(btn.height(), 36)
                self.assertGreaterEqual(btn.height(), btn.sizeHint().height())
                self.assertGreaterEqual(btn.width(), btn.sizeHint().width())
                # 글자 상하 여백: 버튼 높이가 폰트 높이 + 패딩(9px×2) 이상
                fm = btn.fontMetrics()
                self.assertGreaterEqual(btn.height(), fm.height() + 16)

                pix = win.grab()
                self.assertFalse(pix.isNull())
                self.assertGreater(pix.width(), 800)
                # 버튼 안쪽 영역에 글자 픽셀이 실제로 그려졌는지(빈/잘림 아님) 확인
                g = btn.geometry()
                img = pix.toImage()
                bright = 0
                for y in range(g.top() + 2, min(g.bottom() - 1, img.height())):
                    for x in range(g.left() + 2, min(g.right() - 1, img.width())):
                        c = img.pixelColor(x, y)
                        if c.red() + c.green() + c.blue() > 330:
                            bright += 1
                self.assertGreater(bright, 40, "버튼 글자가 렌더링되지 않았습니다")


class TestV1151HudAndWidgetQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def _snap(self) -> dict:
        return {
            "stats": {
                "cpu_percent": 12.3,
                "ram_used_gb": 8.2,
                "ram_total_gb": 16.0,
                "ram_percent": 51.2,
                "gpu": {"name": "NVIDIA GeForce RTX 3060", "vram_total_mb": 12288.0, "vram_used_mb": 3200.0},
            },
            "ollama_model": "qwen2.5:14b-instruct-q4_K_M",
            "ollama_models": ["qwen2.5:7b", "qwen2.5:14b-instruct-q4_K_M"],
            "wake": {"running": True, "state": "running", "device": "USB Mic", "restart_count": 0,
                     "is_virtual_mic": False, "mic_warning": ""},
            "voice_id": {"enabled": True, "profile_registered": True, "threshold": 0.7},
            "pilot": {"state": "idle"},
            "browser": {"ok": True, "configured_backend": "auto", "active_backend": "playwright"},
            "browser_backend": "auto",
            "discord_proxy": {"enabled": False, "state": "off", "state_label": "꺼짐"},
            "discord_devices": {"inputs": [], "outputs": []},
            "persona_tone": "default",
            "concise_mode": False,
            "approvals": [],
            "recent_logs": [],
            "version": "1.15.4",
        }

    def test_hud_loads_512_portrait_and_renders(self) -> None:
        from aki_agent.hud_window import create_hud_window

        data = self._snap()
        win = create_hud_window(lambda: data, refresh_ms=1500, base_dir=PKG_ROOT)
        try:
            win.apply_snapshot(data)
            self.assertTrue(win.has_avatar_pixmap)
            self.assertEqual(Path(win.avatar_file).resolve(), ASSET_PATH.resolve())
            self.assertTrue(win.lobby_portrait.has_avatar_pixmap())
            self.assertEqual(win._portrait_pixmap.width(), 512)
            self.assertEqual(win._portrait_pixmap.height(), 512)
            win.show()
            self.app.processEvents()
            pix = win.grab()
            self.assertFalse(pix.isNull())
            self.assertGreater(pix.width(), 800)
            out = Path(tempfile.mkdtemp()) / "hud-v1151.png"
            self.assertTrue(pix.save(str(out)))
            self.assertGreater(out.stat().st_size, 20_000)
        finally:
            win.close()
            win.dispose()
            self.app.processEvents()

    def test_mini_widget_uses_512_portrait(self) -> None:
        from aki_agent.mini_widget import create_mini_widget

        widget = create_mini_widget()
        try:
            self.assertTrue(widget.has_avatar_pixmap())
            self.assertEqual(Path(widget.avatar_path_used()).resolve(), ASSET_PATH.resolve())
            widget.apply_appearance_state({"base": "idle", "emotion": "neutral", "rms": 0.0})
            self.app.processEvents()
            self.assertFalse(widget.grab().isNull())
        finally:
            widget.dispose()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
