"""aki-agent v1.11.1 테스트 — 아키 공식 초상 미니 위젯 리디자인(파란 눈알 오브 퇴출).

1. 버전/문서/예시 설정/스펙 계약(1.11.1) + 번들 `assets/aki_mini_avatar.png`(v1.15.2부터 512×512 RGBA 업스케일) + v1.2.0 보이스 전용 회귀 없음
2. `resolve_mini_avatar_path`(번들·외부 교체·폴백) · `HudConfig.avatar_path` · `update_hud_config` · `validate_config`
3. PySide6 오프스크린: 실제 PNG 로드(`has_avatar_pixmap() == True`), `96×118`·초상 72×72·포트레이트 88×88,
   텍스트 입력 위젯 0개, `idle`/`working`/`talking`×감정 렌더링 예외 0건 + 상태별 픽셀 차이
4. 모노그램 폴백(`set_avatar_pixmap(QPixmap())`)·외부 초상 교체(`avatar_path`/`apply_config`/`reload_avatar`)
5. 선택 미리보기 시트 저장 — 환경 변수 `AKI_WIDGET_PREVIEW_DIR`가 있으면 그 폴더에 `aki-v1111-widget-preview.png`
"""

from __future__ import annotations

import ast
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent
ASSET_PATH = PKG_ROOT / "assets" / "aki_mini_avatar.png"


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


def _png_size(path: Path) -> tuple[int, int]:
    """Pillow 없이 PNG IHDR(16~24바이트)에서 (width, height)를 읽는다."""
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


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
        (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 버전/문서/에셋/스펙 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV1111Contract(unittest.TestCase):
    def test_version_docs_asset_and_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.19.1")
        example = _example()
        self.assertEqual(example["version"], "1.19.1")
        hud = example["hud"]
        self.assertEqual(hud["avatar_path"], "")
        self.assertIn("공식 아키 초상", hud["note"])
        self.assertIn("avatar_path", hud["note"])
        self.assertIn("독점 전체화면", hud["note"])

        # 번들 공식 아키 초상(v1.15.2 업스케일 512×512 RGBA PNG, 투명 배경 · 가벼운 용량)
        self.assertTrue(ASSET_PATH.is_file(), ASSET_PATH)
        self.assertEqual(_png_size(ASSET_PATH), (512, 512))
        size = ASSET_PATH.stat().st_size
        self.assertGreaterEqual(size, 200_000)
        self.assertLessEqual(size, 450_000)
        raw = ASSET_PATH.read_bytes()
        # PNG IHDR color type 6 = RGBA
        self.assertEqual(raw[25], 6)

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn('(str(root / "assets"), "assets")', spec)
        self.assertIn("aki_mini_avatar.png", spec)
        self.assertIn('_MEIPASS', (PKG_ROOT / "aki_agent" / "mini_widget.py").read_text(encoding="utf-8"))

        changelog = PKG_ROOT / "CHANGELOG_v1.11.1.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "공식 아키 초상",
            "aki_mini_avatar.png",
            "256×256",
            "QPainterPath.addEllipse",
            "96×118",
            "72×72",
            "AKI ●",
            "슬레이트",
            "민트",
            "앰버",
            "avatar_path",
            "모노그램",
            "_MEIPASS",
            "AkiAgent.spec",
            "보이스 전용",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.1", readme)
        self.assertIn("v1.11.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.11.1.md", readme)
        for token in ("aki_mini_avatar.png", "avatar_path", "AKI ●", "96×118", "보이스 전용"):
            self.assertIn(token, readme, token)

        mini_src = (PKG_ROOT / "aki_agent" / "mini_widget.py").read_text(encoding="utf-8")
        for token in (
            "class _MiniPortrait",
            "QPainterPath",
            "addEllipse",
            "setClipPath",
            "aki_mini_avatar",
            "AVATAR_DIAMETER = 72",
            "PORTRAIT_SIZE = 88",
            "DEFAULT_WIDGET_WIDTH = 96",
            "DEFAULT_WIDGET_HEIGHT = 118",
            "BADGE_HEIGHT = 20",
            "resolve_mini_avatar_path",
            "has_avatar_pixmap",
            "reload_avatar",
            "set_avatar_pixmap",
        ):
            self.assertIn(token, mini_src, token)
        # 파란 눈알 _MiniOrb의 평면 오브 그리기 코드는 완전히 사라졌다.
        code = _strip_module_docstring(mini_src)
        for banned_old in ("class _MiniOrb", "miniOrb", "core_grad", "emo_r", "core_r"):
            self.assertNotIn(banned_old, code, banned_old)
        # 보이스 전용(v1.2.0): 텍스트 입력 위젯·대화창 없음
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "chat_dlg", "대화창 열기"):
            self.assertNotIn(banned, code, banned)
        # 무거운 패키지 없음
        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        active_lines = [ln.strip() for ln in req.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        for banned in ("PySide6", "playwright", "torch", "numpy", "uiautomation", "Pillow", "pillow"):
            self.assertFalse(any(banned.lower() in ln.lower() for ln in active_lines), banned)


# ---------------------------------------------------------------------------
# 2. avatar 경로·설정 순수 함수
# ---------------------------------------------------------------------------


class TestAvatarPathAndConfigPure(unittest.TestCase):
    def test_resolve_bundled_and_external_override(self) -> None:
        from aki_agent.mini_widget import HudConfig, load_hud_config, resolve_mini_avatar_path

        bundled = resolve_mini_avatar_path()
        self.assertIsNotNone(bundled)
        self.assertEqual(Path(bundled).resolve(), ASSET_PATH.resolve())

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # ① 외부 PNG 교체(avatar_path)가 번들보다 우선
            external = root / "custom_aki.png"
            external.write_bytes(ASSET_PATH.read_bytes())
            got = resolve_mini_avatar_path({"hud": {"avatar_path": str(external)}})
            self.assertEqual(Path(got).resolve(), external.resolve())
            # ② 상대 경로는 base_dir 기준으로도 찾는다
            rel = resolve_mini_avatar_path({"hud": {"avatar_path": "custom_aki.png"}}, base_dir=root)
            self.assertEqual(Path(rel).resolve(), external.resolve())
            # ③ 없는 외부 경로면 번들 공식 아키로 폴백
            missing = resolve_mini_avatar_path({"hud": {"avatar_path": str(root / "nope.png")}})
            self.assertEqual(Path(missing).resolve(), ASSET_PATH.resolve())
            # ④ base_dir에 assets/aki_mini_avatar.png가 있으면 패키지 루트보다 먼저
            local_assets = root / "assets"
            local_assets.mkdir()
            local_asset = local_assets / "aki_mini_avatar.png"
            local_asset.write_bytes(ASSET_PATH.read_bytes())
            got_local = resolve_mini_avatar_path({}, base_dir=root)
            self.assertEqual(Path(got_local).resolve(), local_asset.resolve())

        self.assertEqual(HudConfig().avatar_path, "")
        self.assertEqual(load_hud_config({"hud": {"avatar_path": 123}}).avatar_path, "")
        self.assertEqual(load_hud_config({"hud": {"avatar_path": "  a/b.png  "}}).avatar_path, "a/b.png")
        self.assertEqual(len(load_hud_config({"hud": {"avatar_path": "x" * 700}}).avatar_path), 512)
        self.assertEqual(load_hud_config({"hud": {"avatar_path": "__proto__"}}).avatar_path, "__proto__")
        self.assertEqual(load_hud_config({"hud": {"avatar_path": None}}).avatar_path, "")

    def test_update_hud_config_avatar_path_roundtrip_and_validation(self) -> None:
        from aki_agent.config import ConfigError, load_config, update_hud_config
        from aki_agent.mini_widget import load_hud_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.11.0", "user_custom": "keep-me"})
            changed = update_hud_config(base_dir=root, avatar_path="  C:/aki/custom.png  ")
            self.assertEqual(changed, {"avatar_path": "C:/aki/custom.png"})
            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertEqual(data["hud"]["avatar_path"], "C:/aki/custom.png")
            self.assertEqual(load_hud_config(load_config(base_dir=root).raw).avatar_path, "C:/aki/custom.png")
            # 빈 문자열로 되돌리면 번들 아키
            cleared = update_hud_config(base_dir=root, avatar_path="")
            self.assertEqual(cleared, {"avatar_path": ""})
            self.assertEqual(load_hud_config(load_config(base_dir=root).raw).avatar_path, "")

        bad_cases = [
            {"hud": {"avatar_path": 123}},
            {"hud": {"avatar_path": ["x"]}},
            {"hud": {"avatar_path": True}},
            {"hud": {"avatar_path": None}},
        ]
        for bad in bad_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json=bad)
                with self.assertRaises(ConfigError, msg=str(bad)):
                    load_config(base_dir=root)


# ---------------------------------------------------------------------------
# 2b. v1.11.1 Windows CI 안정화 — ApprovalQueue 원자적 교체 PermissionError 재시도
# ---------------------------------------------------------------------------


class TestApprovalQueueReplaceRetry(unittest.TestCase):
    def test_save_all_retries_transient_permission_error(self) -> None:
        from unittest import mock

        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            q = ApprovalQueue(Path(td) / "pending_actions.json")
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src, dst):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError("sharing violation")
                return real_replace(src, dst)

            with mock.patch("aki_agent.approval.os.replace", side_effect=flaky_replace):
                act = q.enqueue("memory.forget", "기억 삭제", {"memory_id": 1})
            self.assertEqual(calls["n"], 3)
            self.assertEqual(q.get(act.action_id).status, "pending")
            # tmp 파일이 남지 않는다
            leftovers = list(Path(td).glob("*.tmp"))
            self.assertEqual(leftovers, [])

            # 계속 PermissionError면 숨기지 않고 오류로 올린다(실패 폐쇄)
            def always_fail(src, dst):
                raise PermissionError("locked")

            with mock.patch("aki_agent.approval.os.replace", side_effect=always_fail):
                with mock.patch("aki_agent.approval.time.sleep", return_value=None):
                    with self.assertRaises(PermissionError):
                        q.enqueue("memory.forget", "기억 삭제", {"memory_id": 2})
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_load_all_retries_transient_permission_error(self) -> None:
        from unittest import mock

        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            q = ApprovalQueue(Path(td) / "pending_actions.json")
            act = q.enqueue("memory.forget", "기억 삭제", {"memory_id": 9})
            real_read = Path.read_text
            calls = {"n": 0}

            def flaky_read(self, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError("sharing violation")
                return real_read(self, *args, **kwargs)

            with mock.patch.object(Path, "read_text", flaky_read):
                self.assertEqual(q.get(act.action_id).status, "pending")
            self.assertGreaterEqual(calls["n"], 3)

    def test_concurrent_readers_do_not_break_writer(self) -> None:
        import threading

        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "pending_actions.json"
            writer = ApprovalQueue(path)
            reader = ApprovalQueue(path)
            a1 = writer.enqueue("memory.forget", "기억 삭제", {"memory_id": 1})
            a2 = writer.enqueue("memory.forget", "기억 삭제", {"memory_id": 2})
            stop = threading.Event()
            errors: list[BaseException] = []
            reads = {"n": 0}

            def _reader() -> None:
                while not stop.is_set():
                    try:
                        reader.get(a1.action_id)
                        reads["n"] += 1
                    except BaseException as exc:  # noqa: BLE001
                        errors.append(exc)
                        return

            t = threading.Thread(target=_reader)
            t.start()
            try:
                for _ in range(10):
                    writer.reject(a2.action_id, note="동시 읽기 테스트")
                    writer._update(a2.action_id, status="pending")
            finally:
                stop.set()
                t.join(timeout=5)
            self.assertEqual(errors, [])
            self.assertGreaterEqual(reads["n"], 1)
            self.assertEqual(reader.get(a2.action_id).status, "pending")


# ---------------------------------------------------------------------------
# 3~5. PySide6 오프스크린 렌더링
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


def _img_bytes(pixmap) -> bytes:
    img = pixmap.toImage()
    return bytes(img.constBits())


PREVIEW_STATES = (
    ("idle", "neutral", 0.0, 0.0),
    ("idle", "sad", 0.0, 1.5),
    ("working", "neutral", 0.0, 1.2),
    ("talking", "happy", 0.7, 2.4),
    ("talking", "neutral", 0.3, 0.8),
    ("idle", "embarrassed", 0.0, 2.9),
)


def _render_tile(widget, scale: int = 2):
    """위젯을 벡터 스케일(scale배)로 다시 그려 선명한 타일 QPixmap을 만든다."""
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QPainter, QPixmap, QRegion

    widget.ensurePolished()
    if widget.layout() is not None:
        widget.layout().activate()
    pm = QPixmap(int(widget.width() * scale), int(widget.height() * scale))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.scale(float(scale), float(scale))
    widget.render(p, QPoint(0, 0), QRegion(QRect(0, 0, widget.width(), widget.height())))
    p.end()
    return pm


def render_preview_sheet(out_path: str | Path) -> Path:
    """v1.11.1 미니 위젯 상태별 렌더링 미리보기 PNG 시트를 저장한다(테스트·문서용)."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication

    from aki_agent.mini_widget import create_mini_widget

    app = QApplication.instance() or QApplication([])
    widget = create_mini_widget()
    try:
        scale = 2
        tw = widget.width() * scale
        th = widget.height() * scale
        gap = 22
        pad = 28
        title_h = 62
        label_h = 40
        footer_h = 34
        tiles = []
        for base, emo, rms, phase in PREVIEW_STATES:
            widget.apply_appearance_state({"base": base, "emotion": emo, "rms": rms})
            widget.portrait._phase = phase
            widget.portrait.update()
            app.processEvents()
            tiles.append((f"{base} · {emo}", _render_tile(widget, scale)))
        # 폴백(이미지 없음/로드 실패) 타일
        widget.set_avatar_pixmap(QPixmap())
        widget.apply_appearance_state({"base": "idle", "emotion": "neutral", "rms": 0.0})
        widget.portrait._phase = 1.0
        widget.portrait.update()
        app.processEvents()
        tiles.append(("fallback · 모노그램", _render_tile(widget, scale)))
    finally:
        widget.dispose()
        app.processEvents()

    width = pad * 2 + tw * len(tiles) + gap * (len(tiles) - 1)
    height = title_h + th + label_h + footer_h + pad
    sheet = QPixmap(width, height)
    p = QPainter(sheet)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    bg = QLinearGradient(0, 0, 0, height)
    bg.setColorAt(0.0, QColor("#1C2433"))
    bg.setColorAt(1.0, QColor("#0C111A"))
    p.fillRect(sheet.rect(), bg)
    kr_font = "Noto Sans CJK KR"
    p.setPen(QColor("#EAF2FB"))
    title_font = QFont(kr_font, 1)
    title_font.setPixelSize(20)
    title_font.setBold(True)
    p.setFont(title_font)
    p.drawText(QRectF(pad, 12, width - pad * 2, 30), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
               "aki-agent v1.19.1 · 아키 공식 초상 미니 위젯 (96×118px)")
    sub_font = QFont(kr_font, 1)
    sub_font.setPixelSize(12)
    p.setFont(sub_font)
    p.setPen(QColor("#9FB3C8"))
    p.drawText(QRectF(pad, 38, width - pad * 2, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
               "초상 원형 72×72px · idle 아이스블루 / working 앰버 / talking 민트 · 감정 포인트 · 반투명 다크 알약 AKI ●")
    for i, (label, tile) in enumerate(tiles):
        x = pad + i * (tw + gap)
        p.drawPixmap(x, title_h, tile)
        p.setPen(QColor("#CBD5E1"))
        label_font = QFont(kr_font, 1)
        label_font.setPixelSize(12)
        p.setFont(label_font)
        p.drawText(QRectF(x, title_h + th + 4, tw, 24), Qt.AlignmentFlag.AlignHCenter, label)
    p.setPen(QColor("#7C8FA3"))
    foot_font = QFont(kr_font, 1)
    foot_font.setPixelSize(11)
    p.setFont(foot_font)
    p.drawText(QRectF(pad, height - footer_h - 6, width - pad * 2, 20), Qt.AlignmentFlag.AlignLeft,
               "assets/aki_mini_avatar.png · 512×512 RGBA PNG · bbox 얼굴·어깨 정사각 크롭 · 상태별 2배 확대 렌더")
    p.end()
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(target), "PNG")
    return target


class TestMiniWidgetAvatarQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_qapp()

    def test_portrait_loaded_size_and_voice_only(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

        from aki_agent.mini_widget import (
            AVATAR_DIAMETER,
            BADGE_HEIGHT,
            DEFAULT_WIDGET_HEIGHT,
            DEFAULT_WIDGET_WIDTH,
            PORTRAIT_SIZE,
            WIDGET_BASE_COLORS,
            create_mini_widget,
        )

        self.assertEqual((DEFAULT_WIDGET_WIDTH, DEFAULT_WIDGET_HEIGHT), (96, 118))
        self.assertEqual(AVATAR_DIAMETER, 72)
        self.assertEqual(PORTRAIT_SIZE, 88)
        self.assertEqual(BADGE_HEIGHT, 20)
        self.assertEqual(WIDGET_BASE_COLORS["idle"], "#9CC4E4")
        self.assertEqual(WIDGET_BASE_COLORS["talking"], "#5EEAD4")
        self.assertEqual(WIDGET_BASE_COLORS["working"], "#F5C86B")

        widget = create_mini_widget()
        try:
            self.assertTrue(widget.has_avatar_pixmap())
            self.assertIsNotNone(widget.avatar_path_used())
            self.assertEqual(Path(widget.avatar_path_used()).resolve(), ASSET_PATH.resolve())
            self.assertEqual(widget.width(), 96)
            self.assertEqual(widget.height(), 118)
            self.assertEqual(widget.portrait.width(), PORTRAIT_SIZE)
            self.assertEqual(widget.portrait.height(), PORTRAIT_SIZE)
            self.assertTrue(widget.portrait.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertEqual(widget.name_label.text(), "AKI")
            self.assertEqual(widget.status_dot.text(), "●")
            self.assertEqual(widget.badge.objectName(), "miniBadge")
            self.assertEqual(widget.badge.height(), BADGE_HEIGHT)
            # 보이스 전용: 텍스트 입력 위젯 0개
            self.assertEqual(widget.findChildren(QLineEdit), [])
            self.assertEqual(widget.findChildren(QTextEdit), [])
            self.assertEqual(widget.findChildren(QPlainTextEdit), [])
            # 레이아웃: 초상 88×88 + 얇은 간격 + 배지 20px가 118px 안에 들어간다
            widget.layout().activate()
            portrait_geo = widget.portrait.geometry()
            badge_geo = widget.badge.geometry()
            self.assertLessEqual(portrait_geo.bottom(), badge_geo.top())
            self.assertLessEqual(badge_geo.bottom(), widget.height())
            self.assertLessEqual(badge_geo.width(), widget.width())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_states_render_without_exception_and_differ(self) -> None:
        from PySide6.QtGui import QPixmap

        from aki_agent.mini_widget import WIDGET_BASE_COLORS, create_mini_widget

        widget = create_mini_widget()
        try:
            self.assertTrue(widget.has_avatar_pixmap())
            checksums: dict[str, bytes] = {}
            states = [
                ("idle", "neutral", 0.0, 0.0),
                ("working", "neutral", 0.0, 1.2),
                ("talking", "happy", 0.7, 2.4),
                ("talking", "neutral", 0.3, 0.8),
                ("idle", "sad", 0.0, 1.5),
                ("idle", "angry", 0.0, 2.1),
                ("idle", "surprised", 0.0, 0.6),
                ("idle", "embarrassed", 0.0, 2.9),
            ]
            for base, emotion, rms, phase in states:
                widget.apply_appearance_state({"base": base, "emotion": emotion, "rms": rms})
                widget.portrait._phase = phase
                widget.portrait.update()
                self.app.processEvents()
                pm = widget.grab()
                self.assertFalse(pm.isNull(), f"{base}/{emotion}")
                self.assertEqual((pm.width(), pm.height()), (96, 118))
                self.assertIn(WIDGET_BASE_COLORS[base], widget.status_dot.styleSheet())
                self.assertEqual(widget.current_appearance()["base"], base)
                self.assertEqual(widget.current_appearance()["emotion"], emotion)
                checksums[f"{base}/{emotion}"] = _img_bytes(pm)
            # 상태·감정별로 실제 렌더 결과가 달라야 한다(플레이스홀더 아님)
            self.assertNotEqual(checksums["idle/neutral"], checksums["talking/happy"])
            self.assertNotEqual(checksums["idle/neutral"], checksums["working/neutral"])
            self.assertNotEqual(checksums["idle/neutral"], checksums["idle/sad"])
            self.assertNotEqual(checksums["talking/happy"], checksums["talking/neutral"])

            # 원형 마스크 밖(모서리)은 투명해야 한다 — 원형 초상 확인
            widget.apply_appearance_state({"base": "idle", "emotion": "neutral", "rms": 0.0})
            widget.portrait._phase = 0.0
            self.app.processEvents()
            portrait_img = widget.portrait.grab().toImage()
            self.assertEqual(portrait_img.pixelColor(1, 1).alpha(), 0)
            # 초상 안쪽 중앙은 불투명(이미지 로드 확인)
            self.assertGreater(portrait_img.pixelColor(44, 40).alpha(), 200)

            # 로드 실패 폴백: 빈 QPixmap → 모노그램 + 네온 링 (렌더 예외 0)
            widget.set_avatar_pixmap(QPixmap())
            self.assertFalse(widget.has_avatar_pixmap())
            fallback_checksums = []
            for base in ("idle", "working", "talking"):
                widget.apply_appearance_state({"base": base, "emotion": "neutral", "rms": 0.0})
                self.app.processEvents()
                pm = widget.grab()
                self.assertFalse(pm.isNull())
                fallback_checksums.append(_img_bytes(pm))
            self.assertNotEqual(fallback_checksums[0], checksums["idle/neutral"])

            # reload_avatar()로 번들 공식 아키 복귀
            self.assertTrue(widget.reload_avatar())
            self.assertTrue(widget.has_avatar_pixmap())
            self.assertEqual(Path(widget.avatar_path_used()).resolve(), ASSET_PATH.resolve())
        finally:
            widget.dispose()
            self.app.processEvents()

    def test_external_avatar_override_and_apply_config(self) -> None:
        from aki_agent.mini_widget import create_mini_widget

        with tempfile.TemporaryDirectory() as td:
            custom = Path(td) / "my_aki.png"
            custom.write_bytes(ASSET_PATH.read_bytes())
            widget = create_mini_widget(config={"hud": {"avatar_path": str(custom)}})
            try:
                self.assertTrue(widget.has_avatar_pixmap())
                self.assertEqual(Path(widget.avatar_path_used()).resolve(), custom.resolve())

                # apply_config로 빈 avatar_path → 번들 공식 아키로 복귀
                widget.apply_config({"hud": {"avatar_path": ""}})
                self.assertEqual(Path(widget.avatar_path_used()).resolve(), ASSET_PATH.resolve())
                self.assertTrue(widget.has_avatar_pixmap())

                # apply_config로 다시 외부 PNG 지정 → 교체
                widget.apply_config({"hud": {"avatar_path": str(custom)}})
                self.assertEqual(Path(widget.avatar_path_used()).resolve(), custom.resolve())

                # 없는 외부 파일 → 번들 공식 아키로 안전 폴백
                widget.apply_config({"hud": {"avatar_path": str(Path(td) / "missing.png")}})
                self.assertEqual(Path(widget.avatar_path_used()).resolve(), ASSET_PATH.resolve())
                self.assertTrue(widget.has_avatar_pixmap())
                self.assertFalse(widget.grab().isNull())
            finally:
                widget.dispose()
                self.app.processEvents()

    def test_optional_preview_sheet(self) -> None:
        preview_dir = os.environ.get("AKI_WIDGET_PREVIEW_DIR", "").strip()
        if not preview_dir:
            self.skipTest("AKI_WIDGET_PREVIEW_DIR not set — preview sheet skipped")
        out = render_preview_sheet(Path(preview_dir) / "aki-v1111-widget-preview.png")
        self.assertTrue(out.is_file())
        self.assertGreater(out.stat().st_size, 10_000)
        self.assertEqual(_png_size(out)[0] > 1000, True)


if __name__ == "__main__":
    unittest.main()
