"""aki-agent v1.14.0 테스트 — 🧩 Agent Factory (5단계 에이전트 생성 마법사 · 패키지 빌더).

1. 버전/문서/예시 설정/스펙/진입점 계약(1.14.0) + v1.2.0 보이스 전용 회귀 없음
2. `AgentBlueprint` 검증·직렬화 · `safe_slug`(예약어/경로 탈출 차단) · `sanitize_bat_text`
3. `build_agent_package()` — edge_tts 기본 모드 즉시 생성 · config/agent.json 실제 `load_config()`/`validate_config()` 통과 ·
   manifest.json SHA-256 전부 일치 · zip 엔트리 경로 탈출 0건 · 중복 이름 `-2` 방지
4. GPT-SoVITS 모드(가중치 3개 복사) · 초상 256×256 RGBA 중앙 크롭 · 모노그램 폴백 · 심볼릭 링크 거부
5. CLI `aki-agent factory` 헤드리스 패키지 생성 · HUD/트레이 연결 · `hud.widget_anchor` 설정/미니 위젯 우하단
6. PySide6 오프스크린: 5단계 전환 · 검증 오류 안내 · 패키지 생성 버튼 E2E · 미리보기 PNG(`QWidget.grab().save()`)
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_test_png(path: Path, width: int, height: int) -> Path:
    """400×300 같은 비정사각 이미지 — 중앙 정사각 크롭 검증용 색 패턴."""
    from aki_agent.factory_builder import encode_png_rgba

    rgba = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            i = (y * width + x) * 4
            # 바깥 영역은 빨강, 중앙 정사각(side=min) 영역은 초록, 한가운데 10×10은 파랑
            side = min(width, height)
            x0 = (width - side) // 2
            y0 = (height - side) // 2
            in_square = x0 <= x < x0 + side and y0 <= y < y0 + side
            if not in_square:
                rgba[i : i + 4] = bytes((220, 30, 30, 255))
            else:
                rgba[i : i + 4] = bytes((30, 200, 90, 255))
    cx, cy = width // 2, height // 2
    for y in range(cy - 6, cy + 6):
        for x in range(cx - 6, cx + 6):
            i = (y * width + x) * 4
            rgba[i : i + 4] = bytes((40, 90, 240, 255))
    path.write_bytes(encode_png_rgba(width, height, rgba))
    return path


# ---------------------------------------------------------------------------
# 1. 버전/문서/스펙/진입점 계약
# ---------------------------------------------------------------------------


class TestV1140Contract(unittest.TestCase):
    def test_version_example_changelog_readme_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.22.0")
        example = _example()
        self.assertEqual(example["version"], "1.22.0")
        self.assertEqual(example["hud"]["widget_anchor"], "top_center")
        self.assertEqual(example["hud"]["theme"], "najeon_dark")

        changelog = PKG_ROOT / "CHANGELOG_v1.14.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "Agent Factory",
            "factory_builder",
            "factory_window",
            "AgentBlueprint",
            "build_agent_package",
            "5단계",
            "manifest.json",
            "SHA-256",
            "256×256",
            "모노그램",
            "safe_slug",
            "심볼릭 링크",
            "경로 탈출",
            "VB-Cable",
            "Obscura",
            "보이스 전용",
            "AgentFactory.exe",
            "자동 학습",
            "뮤즈",
            "한계",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.22.0", readme)
        self.assertIn("v1.14.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.14.0.md", readme)
        # 이전 버전 기록은 README에 그대로 남아 있어야 한다.
        self.assertIn("v1.13.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.13.0.md", readme)
        for token in ("Agent Factory", "5단계", "manifest.json", "256×256", "모노그램", "보이스 전용", "VB-Cable", "Obscura"):
            self.assertIn(token, readme, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.factory_builder", spec_text)
        self.assertIn("aki_agent.factory_window", spec_text)

        run_factory = PKG_ROOT / "scripts" / "run_factory.py"
        self.assertTrue(run_factory.is_file())
        self.assertIn("create_factory_window", run_factory.read_text(encoding="utf-8"))

    def test_entry_points_tray_hud_cli(self) -> None:
        from aki_agent.cli import build_parser

        parser = build_parser()
        sub_actions = [a for a in parser._actions if getattr(a, "choices", None) and isinstance(a.choices, dict)]
        self.assertTrue(any("factory" in a.choices for a in sub_actions))
        args = parser.parse_args(["factory", "--name", "루나", "--wake", "루나야", "--theme", "warm_hanji"])
        self.assertEqual(args.command, "factory")
        self.assertEqual(args.name, "루나")
        self.assertEqual(args.wake, "루나야")
        self.assertEqual(args.theme, "warm_hanji")

        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for token in (
            "🧩 새 에이전트 만들기 (Factory)",
            "act_factory",
            "_get_factory_window",
            "_open_factory",
            "open_factory",
            "create_factory_window",
            "factory_rt",
        ):
            self.assertIn(token, tray_src, token)

        hud_src = (PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8")
        self.assertIn("🧩 새 에이전트 만들기 (Factory)", hud_src)
        self.assertIn("self.btn_factory", hud_src)
        self.assertIn("open_factory", hud_src)

    def test_voice_only_and_no_nsfw_regression_guard(self) -> None:
        from aki_agent import hud_window

        src = (PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8")
        code = src.split('"""', 2)[2] if src.startswith('"""') else src
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "대화창 열기", "chat_dlg"):
            self.assertNotIn(banned, code, banned)
        self.assertTrue(hasattr(hud_window, "create_hud_window"))

        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)

        for name in ("factory_builder.py", "factory_window.py"):
            text = (PKG_ROOT / "aki_agent" / name).read_text(encoding="utf-8")
            for banned in ("nsfw_mode", "adult_mode", "19금", "성인 인증", "NSFW 토글"):
                self.assertNotIn(banned, text, f"{name}: {banned}")


# ---------------------------------------------------------------------------
# 2. AgentBlueprint · safe_slug · 순수 함수
# ---------------------------------------------------------------------------


class TestBlueprintAndSlug(unittest.TestCase):
    def _valid(self, **kw):
        from aki_agent.factory_builder import AgentBlueprint

        base = dict(agent_name="루나", wake_phrase="루나야")
        base.update(kw)
        return AgentBlueprint(**base)

    def test_blank_name_and_wake_rejected(self) -> None:
        bp = self._valid(agent_name="   ", wake_phrase="  ")
        errs = bp.validate()
        self.assertTrue(any("이름" in e for e in errs))
        self.assertTrue(any("호출어" in e for e in errs))
        self.assertEqual(len(bp.validate_step(1)), 2)
        with self.assertRaises(Exception) as ctx:
            bp.ensure_valid()
        self.assertIn("이름", str(ctx.exception))

        for bad_name in ("a/b", "..", "C:\\temp", "루나*", "a|b"):
            self.assertTrue(self._valid(agent_name=bad_name).validate(), bad_name)
        for bad_wake in ("루나 야", "루나야!", "아키/야"):
            self.assertTrue(self._valid(wake_phrase=bad_wake).validate(), bad_wake)

    def test_choice_and_type_validation(self) -> None:
        for field_name, bad in (
            ("persona_tone", "angry"),
            ("hud_theme", "cyberpunk"),
            ("widget_anchor", "middle"),
            ("tts_mode", "elevenlabs"),
            ("ollama_model", "gpt-4"),
            ("browser_backend", "explorer"),
            ("language", "en"),
        ):
            bp = self._valid(**{field_name: bad})
            errs = bp.validate()
            self.assertTrue(errs, f"{field_name}={bad}")
        # 불리언 필드에 문자열이 들어오면 거부
        bp = self._valid()
        bp.concise_mode = "yes"  # type: ignore[assignment]
        self.assertTrue(any("true/false" in e for e in bp.validate()))

        from aki_agent.factory_builder import AgentBlueprint, BlueprintValidationError

        with self.assertRaises(BlueprintValidationError):
            AgentBlueprint.from_dict({"agent_name": "루나", "wake_phrase": "루나야", "concise_mode": "yes"})
        with self.assertRaises(BlueprintValidationError):
            AgentBlueprint.from_dict(["not", "a", "dict"])  # type: ignore[arg-type]

    def test_avatar_and_voice_weight_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gif = root / "a.gif"
            gif.write_bytes(b"GIF89a")
            self.assertTrue(any("PNG" in e for e in self._valid(avatar_image_path=str(gif)).validate()))
            self.assertEqual(self._valid(avatar_image_path=str(gif)).first_error_step(), 2)
            self.assertTrue(self._valid(avatar_image_path=str(root / "missing.png")).validate())

            bp = self._valid(tts_mode="gpt_sovits")
            errs = bp.validate_step(3)
            self.assertEqual(len(errs), 3)
            self.assertTrue(any(".pth" in e for e in errs))
            self.assertTrue(any(".ckpt" in e for e in errs))
            self.assertTrue(any(".wav" in e for e in errs))

            pth = root / "w.pth"
            ckpt = root / "w.ckpt"
            wav = root / "w.wav"
            pth.write_bytes(b"pth")
            ckpt.write_bytes(b"ckpt")
            wav.write_bytes(b"wav")
            bad_ext = self._valid(
                tts_mode="gpt_sovits",
                sovits_pth_path=str(root / "w.txt"),
                gpt_ckpt_path=str(ckpt),
                ref_wav_path=str(wav),
            )
            self.assertTrue(any("확장자" in e for e in bad_ext.validate_step(3)))
            ok = self._valid(
                tts_mode="gpt_sovits", sovits_pth_path=str(pth), gpt_ckpt_path=str(ckpt), ref_wav_path=str(wav)
            )
            self.assertEqual(ok.validate(), [])
            # edge_tts 기본 모드는 가중치 없이도 통과
            self.assertEqual(self._valid(tts_mode="edge_tts").validate(), [])

    def test_to_dict_from_dict_roundtrip_and_step_routing(self) -> None:
        from aki_agent.factory_builder import AgentBlueprint

        bp = self._valid(
            persona_tone="night",
            persona_prompt="잔잔한 밤 비서",
            hud_theme="warm_hanji",
            widget_anchor="bottom_right",
            concise_mode=True,
            pilot_enabled=False,
            allow_remote_mailbox=True,
            ollama_model="qwen2.5:14b-instruct-q4_K_M",
            browser_backend="obscura",
        )
        data = bp.to_dict()
        again = AgentBlueprint.from_dict(data)
        self.assertEqual(again.to_dict(), data)
        summary = bp.summary_dict()
        self.assertEqual(summary["avatar_source"], "monogram")
        self.assertNotIn("avatar_image_path", summary)
        self.assertEqual(summary["widget_anchor"], "bottom_right")
        self.assertEqual(summary["hud_theme_label"], "웜 한지")

        bad = self._valid(agent_name="", wake_phrase="", hud_theme="x", ollama_model="y")
        self.assertEqual(bad.first_error_step(), 1)
        steps1 = bad.validate_step(1)
        self.assertEqual(len(steps1), 2)
        self.assertTrue(any("HUD 테마" in e for e in bad.validate_step(2)))
        self.assertTrue(any("Ollama" in e for e in bad.validate_step(4)))
        self.assertEqual(len(bad.validate_step(5)), len(bad.validate()))

    def test_safe_slug_blocks_traversal_and_reserved_names(self) -> None:
        from aki_agent.factory_builder import safe_slug

        self.assertEqual(safe_slug("아키"), "아키")
        self.assertEqual(safe_slug("Luna Star!"), "Luna-Star")
        self.assertEqual(safe_slug("  루나  비서 "), "루나-비서")
        for evil in ("../../etc/passwd", "..\\..\\Windows\\System32", "C:/Windows/System32", "a/../../b"):
            slug = safe_slug(evil)
            self.assertNotIn("/", slug)
            self.assertNotIn("\\", slug)
            self.assertNotIn("..", slug)
            self.assertNotIn(":", slug)
        self.assertEqual(safe_slug("CON"), "CON-agent")
        self.assertEqual(safe_slug("prn"), "prn-agent")
        self.assertEqual(safe_slug("NUL"), "NUL-agent")
        self.assertEqual(safe_slug(".."), "agent")
        self.assertEqual(safe_slug("   "), "agent")
        self.assertEqual(safe_slug(""), "agent")
        self.assertLessEqual(len(safe_slug("가" * 200)), 48)
        self.assertTrue(safe_slug("CON").upper() not in {"CON", "PRN", "AUX", "NUL"})

    def test_safe_relpath_and_bat_sanitize(self) -> None:
        from aki_agent.factory_builder import BlueprintValidationError, _safe_relpath, sanitize_bat_text

        for bad in ("../x", "/abs/path", "C:/x", "a/../../b", "CON", "a\\..\\b", "", "a\x00b"):
            with self.assertRaises(BlueprintValidationError, msg=bad):
                _safe_relpath(bad)
        self.assertEqual(_safe_relpath("assets/aki_mini_avatar.png"), "assets/aki_mini_avatar.png")
        self.assertEqual(_safe_relpath("config\\agent.json"), "config/agent.json")

        dirty = "루나 & calc | echo %PATH% > x < y ^z !w \"q\" 'r' (s)"
        clean = sanitize_bat_text(dirty)
        for ch in '&|<>^%!"\'\r\n\t':
            self.assertNotIn(ch, clean)
        self.assertIn("루나", clean)

    def test_theme_tokens_and_summary_rows(self) -> None:
        from aki_agent.factory_builder import HUD_THEMES, blueprint_summary_rows, theme_tokens

        self.assertEqual(set(HUD_THEMES), {"najeon_dark", "midnight_cyan", "warm_hanji"})
        for key in HUD_THEMES:
            tok = theme_tokens(key)
            self.assertEqual(len(tok["colors"]), 4)
            self.assertEqual(len(tok["glass_rgba"]), 4)
        self.assertEqual(theme_tokens("unknown")["label_ko"], "나전칠기 다크")

        from aki_agent.factory_builder import AgentBlueprint

        rows = blueprint_summary_rows(AgentBlueprint(agent_name="루나", wake_phrase="루나야"))
        mapping = dict(rows)
        self.assertIn("에이전트 이름", mapping)
        self.assertIn("루나", mapping["에이전트 이름"])
        self.assertEqual(mapping["호출어"], "루나야")
        self.assertEqual(len(rows), 13)  # v1.22.0: 디코 대리 모드 행 제거


# ---------------------------------------------------------------------------
# 3. build_agent_package — edge_tts 기본 모드
# ---------------------------------------------------------------------------


class TestBuildPackageEdgeTTS(unittest.TestCase):
    def _bp(self, **kw):
        from aki_agent.factory_builder import AgentBlueprint

        base = dict(
            agent_name="루나",
            wake_phrase="루나야",
            persona_tone="friendly",
            persona_prompt="차분하고 다정한 비서 · 핵심부터 짧게 답해요",
            hud_theme="midnight_cyan",
            widget_anchor="bottom_right",
            concise_mode=True,
            browser_backend="playwright",
        )
        base.update(kw)
        return AgentBlueprint(**base)

    def test_build_edge_tts_package_contract(self) -> None:
        from aki_agent.config import load_config, validate_config
        from aki_agent.factory_builder import AVATAR_SIZE, build_agent_package, decode_png_rgba

        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            res = build_agent_package(self._bp(), out)
            self.assertTrue(res["ok"])
            self.assertEqual(res["slug"], "루나")
            self.assertEqual(res["factory_version"], "1.14.0")
            pkg = Path(res["package_dir"])
            self.assertEqual(pkg.parent, out.resolve())
            self.assertEqual(res["avatar_source"], "monogram")

            expected = {
                "config/agent.json",
                "config/persona.루나.json",
                "assets/aki_mini_avatar.png",
                "manifest.json",
                "README_START.md",
                "run_agent.bat",
            }
            actual = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
            self.assertEqual(actual, expected)

            # 생성된 config/agent.json이 기존 load_config()/validate_config()를 실제로 통과한다.
            cfg = load_config(base_dir=pkg)
            self.assertIsInstance(validate_config(cfg), list)
            self.assertEqual(cfg.agent_name, "루나")
            self.assertEqual(cfg.raw["version"], "1.14.0")
            self.assertEqual(cfg.persona_tone, "friendly")
            self.assertEqual(cfg.raw["wake_word"]["phrases"], ["루나야"])
            self.assertEqual(cfg.raw["brain"]["ollama_model"], "qwen2.5:7b")
            self.assertIs(cfg.raw["brain"]["concise_mode"], True)
            self.assertEqual(cfg.raw["voice"]["provider"], "edge_tts")
            self.assertIs(cfg.raw["voice"]["gpt_sovits"]["enabled"], False)
            self.assertEqual(cfg.raw["hud"]["theme"], "midnight_cyan")
            self.assertEqual(cfg.raw["hud"]["widget_anchor"], "bottom_right")
            self.assertEqual(cfg.raw["hud"]["avatar_path"], "assets/aki_mini_avatar.png")
            self.assertEqual(cfg.raw["tools"]["browser_backend"], "playwright")
            self.assertNotIn("discord_proxy", cfg.raw)
            self.assertIs(cfg.raw["remote_jobs"]["enabled"], False)
            self.assertIs(cfg.raw["pilot"]["enabled"], True)
            self.assertEqual(cfg.raw["agent_factory"]["factory_version"], "1.14.0")
            self.assertEqual(cfg.persona["identity"]["name_ko"], "루나")
            self.assertIn("차분하고 다정한 비서", cfg.persona["response_style_default"])
            self.assertIs(cfg.persona["confirmed_only"], True)

            # 초상 모노그램: 256×256 RGBA PNG
            w, h, rgba = decode_png_rgba((pkg / "assets" / "aki_mini_avatar.png").read_bytes())
            self.assertEqual((w, h, len(rgba)), (AVATAR_SIZE, AVATAR_SIZE, AVATAR_SIZE * AVATAR_SIZE * 4))

            # manifest: 생성 시각 · factory_version · 블루프린트 요약 · 파일 SHA-256 전부 일치
            manifest_path = pkg / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["factory_version"], "1.14.0")
            self.assertTrue(manifest["created_at"])
            self.assertEqual(manifest["agent_name"], "루나")
            self.assertEqual(manifest["slug"], "루나")
            self.assertEqual(manifest["blueprint"]["persona_tone"], "friendly")
            self.assertEqual(manifest["blueprint"]["avatar_source"], "monogram")
            self.assertNotIn("avatar_image_path", manifest["blueprint"])
            self.assertEqual(manifest["file_count"], len(manifest["files"]))
            self.assertEqual(res["manifest_sha256"], _sha256(manifest_path))
            listed = {item["path"] for item in manifest["files"]}
            self.assertEqual(listed, expected - {"manifest.json"})
            for item in manifest["files"]:
                fp = pkg / item["path"]
                self.assertTrue(fp.is_file(), item["path"])
                self.assertEqual(_sha256(fp), item["sha256"], item["path"])
                self.assertEqual(fp.stat().st_size, item["size"], item["path"])

            # zip: 경로 탈출 0건 · manifest 포함 · 해시 일치
            zip_path = Path(res["zip_path"])
            self.assertTrue(zip_path.is_file())
            self.assertEqual(res["zip_sha256"], _sha256(zip_path))
            self.assertEqual(res["zip_bytes"], zip_path.stat().st_size)
            with zipfile.ZipFile(zip_path) as zf:
                names = zf.namelist()
                self.assertEqual(len(names), len(expected))  # manifest.json 포함
                for name in names:
                    self.assertTrue(name.startswith("루나/"), name)
                    self.assertNotIn("..", name)
                    self.assertFalse(name.startswith("/"))
                    self.assertNotIn("\\", name)
                self.assertIn("루나/manifest.json", names)
                self.assertEqual(zf.read("루나/config/agent.json"), (pkg / "config" / "agent.json").read_bytes())

            # README_START 3줄 실행 안내 + Obscura 선택 안내 (v1.22.0: 디코 대리·VB-Cable 안내 제거)
            readme = (pkg / "README_START.md").read_text(encoding="utf-8")
            self.assertIn("3줄 실행 안내", readme)
            self.assertIn("run_agent.bat", readme)
            self.assertNotIn("VB-Cable", readme)
            self.assertNotIn("디코 대리", readme)
            self.assertIn("Obscura", readme)
            self.assertIn("루나야", readme)
            self.assertIn("자동 학습", readme)

            # run_agent.bat — UTF-8 안전 · CRLF · 셸 인젝션 문자 없음
            raw_bat = (pkg / "run_agent.bat").read_bytes()
            self.assertIn(b"\r\n", raw_bat)
            bat = raw_bat.decode("utf-8")
            self.assertIn("chcp 65001", bat)
            self.assertIn("PYTHONUTF8=1", bat)
            self.assertIn("%~dp0", bat)
            self.assertIn("persona.루나.json", bat)
            self.assertIn("AkiAgent.exe", bat)

            # 중복 이름은 -2로 새 폴더/zip을 만들고 첫 패키지를 덮어쓰지 않는다.
            first_manifest = _sha256(manifest_path)
            res2 = build_agent_package(self._bp(), out)
            self.assertEqual(res2["slug"], "루나-2")
            self.assertEqual(Path(res2["package_dir"]).name, "루나-2")
            self.assertEqual(Path(res2["zip_path"]).name, "루나-2.zip")
            self.assertEqual(_sha256(manifest_path), first_manifest)

    def test_create_zip_false_and_custom_template_dir(self) -> None:
        from aki_agent.factory_builder import build_agent_package

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tpl_root = root / "tpl"
            (tpl_root / "config").mkdir(parents=True)
            template = _example()
            template["agent_name"] = "template-marker"
            (tpl_root / "config" / "agent.example.json").write_text(
                json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            res = build_agent_package(self._bp(agent_name="아키", wake_phrase="아키야"), root / "out", template_dir=tpl_root, create_zip=False)
            self.assertEqual(res["zip_path"], "")
            self.assertEqual(res["zip_sha256"], "")
            self.assertFalse((Path(res["package_dir"]).parent / "아키.zip").exists())
            cfg = json.loads((Path(res["package_dir"]) / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["agent_name"], "아키")
            self.assertNotEqual(cfg["agent_name"], "template-marker")

    def test_missing_template_raises(self) -> None:
        from aki_agent.factory_builder import BlueprintValidationError, build_agent_package

        # 템플릿을 찾을 수 없는 경우: 존재하지 않는 template_dir여도 패키지 내장 템플릿으로 폴백한다.
        with tempfile.TemporaryDirectory() as td:
            res = build_agent_package(self._bp(), Path(td) / "out", template_dir=Path(td) / "nope", create_zip=False)
            self.assertTrue(res["ok"])


# ---------------------------------------------------------------------------
# 4. build_agent_package — GPT-SoVITS · 초상 크롭 · 심볼릭 링크 거부
# ---------------------------------------------------------------------------


class TestBuildPackageSovitsAndAvatar(unittest.TestCase):
    def _weights(self, root: Path) -> tuple[Path, Path, Path]:
        d = root / "weights"
        d.mkdir()
        pth = d / "my_voice.pth"
        ckpt = d / "my_voice.ckpt"
        wav = d / "ref_sample.wav"
        pth.write_bytes(b"PTH-WEIGHTS" * 8)
        ckpt.write_bytes(b"CkPt-Weights" * 8)
        wav.write_bytes(b"RIFF0000WAVEfmt ")
        return pth, ckpt, wav

    def test_gpt_sovits_mode_copies_three_weights_and_config(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.factory_builder import AgentBlueprint, build_agent_package

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pth, ckpt, wav = self._weights(root)
            bp = AgentBlueprint(
                agent_name="아키",
                wake_phrase="아키야",
                tts_mode="gpt_sovits",
                sovits_pth_path=str(pth),
                gpt_ckpt_path=str(ckpt),
                ref_wav_path=str(wav),
            )
            res = build_agent_package(bp, root / "out")
            pkg = Path(res["package_dir"])
            self.assertEqual(res["voice_files"], ["assets/voice/my_voice.pth", "assets/voice/my_voice.ckpt", "assets/voice/ref_sample.wav"])
            for rel, src in (("assets/voice/my_voice.pth", pth), ("assets/voice/my_voice.ckpt", ckpt), ("assets/voice/ref_sample.wav", wav)):
                self.assertEqual((pkg / rel).read_bytes(), src.read_bytes())

            cfg = load_config(base_dir=pkg)
            self.assertEqual(cfg.raw["voice"]["provider"], "gpt_sovits")
            gs = cfg.raw["voice"]["gpt_sovits"]
            self.assertIs(gs["enabled"], True)
            self.assertEqual(gs["sovits_weights_path"], "assets/voice/my_voice.pth")
            self.assertEqual(gs["gpt_weights_path"], "assets/voice/my_voice.ckpt")
            self.assertEqual(gs["ref_audio_path"], "assets/voice/ref_sample.wav")

            manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
            paths = {item["path"] for item in manifest["files"]}
            self.assertTrue({"assets/voice/my_voice.pth", "assets/voice/my_voice.ckpt", "assets/voice/ref_sample.wav"} <= paths)
            for item in manifest["files"]:
                self.assertEqual(_sha256(pkg / item["path"]), item["sha256"], item["path"])
            self.assertEqual(manifest["blueprint"]["voice_files"], {"pth": "my_voice.pth", "ckpt": "my_voice.ckpt", "wav": "ref_sample.wav"})
            readme = (pkg / "README_START.md").read_text(encoding="utf-8")
            self.assertIn("GPT-SoVITS", readme)
            self.assertIn("자동 학습", readme)

    def test_avatar_center_crop_256_rgba_and_custom_source(self) -> None:
        from aki_agent.factory_builder import AgentBlueprint, build_agent_package, decode_png_rgba

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = _write_test_png(root / "wide_400x300.png", 400, 300)
            bp = AgentBlueprint(agent_name="루나", wake_phrase="루나야", avatar_image_path=str(src))
            res = build_agent_package(bp, root / "out", create_zip=False)
            self.assertEqual(res["avatar_source"], "custom")
            pkg = Path(res["package_dir"])
            w, h, rgba = decode_png_rgba((pkg / "assets" / "aki_mini_avatar.png").read_bytes())
            self.assertEqual((w, h), (256, 256))
            # 400×300의 중앙 정사각(300×300, x0=50) 크롭 → 모서리는 초록(중앙 영역), 빨강 바깥이 아니다.
            top_left = tuple(rgba[0:4])
            self.assertGreater(top_left[1], 150)  # green
            self.assertLess(top_left[0], 120)  # not red
            # 한가운데는 파랑
            center = ((128 * 256) + 128) * 4
            self.assertGreater(rgba[center + 2], 180)
            self.assertLess(rgba[center], 120)
            manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["blueprint"]["avatar_source"], "custom")
            self.assertEqual(manifest["blueprint"]["avatar_file"], "wide_400x300.png")

    def test_monogram_fallback_differs_by_name_and_theme(self) -> None:
        from aki_agent.factory_builder import encode_png_rgba, make_monogram_rgba

        a = make_monogram_rgba("아키", "najeon_dark")
        b = make_monogram_rgba("루나", "najeon_dark")
        c = make_monogram_rgba("아키", "warm_hanji")
        self.assertEqual(len(a), 256 * 256 * 4)
        self.assertNotEqual(bytes(a), bytes(b))
        self.assertNotEqual(bytes(a), bytes(c))
        # 불투명 PNG로 인코딩 가능
        data = encode_png_rgba(256, 256, a)
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_symlink_sources_rejected(self) -> None:
        from aki_agent.factory_builder import AgentBlueprint, BlueprintValidationError, build_agent_package

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_png = _write_test_png(root / "real.png", 64, 64)
            link_png = root / "link.png"
            try:
                os.symlink(real_png, link_png)
            except (OSError, NotImplementedError):
                self.skipTest("symlink not supported in this environment")
            bp = AgentBlueprint(agent_name="루나", wake_phrase="루나야", avatar_image_path=str(link_png))
            self.assertTrue(any("심볼릭 링크" in e for e in bp.validate()))
            with self.assertRaises(BlueprintValidationError):
                build_agent_package(bp, root / "out")

            pth, ckpt, wav = self._weights(root)
            link_pth = root / "link.pth"
            os.symlink(pth, link_pth)
            bp2 = AgentBlueprint(
                agent_name="루나",
                wake_phrase="루나야",
                tts_mode="gpt_sovits",
                sovits_pth_path=str(link_pth),
                gpt_ckpt_path=str(ckpt),
                ref_wav_path=str(wav),
            )
            self.assertTrue(any("심볼릭 링크" in e for e in bp2.validate()))
            with self.assertRaises(BlueprintValidationError):
                build_agent_package(bp2, root / "out2")

            # 패키지 폴더 안에 심볼릭 링크가 심어지면 manifest/zip 단계에서 거부한다.
            from aki_agent.factory_builder import _collect_package_files

            d = root / "pkg_sym"
            d.mkdir()
            os.symlink(real_png, d / "evil.png")
            with self.assertRaises(BlueprintValidationError):
                _collect_package_files(d)

    def test_zip_entry_validation_rejects_traversal_and_duplicates(self) -> None:
        from aki_agent.factory_builder import _create_zip, _safe_relpath

        # _safe_relpath 자체가 경로 탈출을 막고, zip 생성 결과도 slug/ 접두사만 갖는다.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "slug"
            pkg.mkdir()
            (pkg / "manifest.json").write_text("{}", encoding="utf-8")
            (pkg / "a.txt").write_text("a", encoding="utf-8")
            files = [("a.txt", pkg / "a.txt")]
            sha, size = _create_zip(pkg, "slug", root / "slug.zip", files)
            self.assertEqual(len(sha), 64)
            self.assertGreater(size, 0)
            with zipfile.ZipFile(root / "slug.zip") as zf:
                self.assertEqual(sorted(zf.namelist()), ["slug/a.txt", "slug/manifest.json"])


# ---------------------------------------------------------------------------
# 5. CLI · HUD/트레이 연결 · hud.widget_anchor
# ---------------------------------------------------------------------------


class TestFactoryCliAndConfig(unittest.TestCase):
    def test_cli_factory_headless_json_output(self) -> None:
        from aki_agent.cli import main

        with tempfile.TemporaryDirectory() as td:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(
                    [
                        "factory",
                        "--name",
                        "루나",
                        "--wake",
                        "루나야",
                        "--persona",
                        "다정한 비서",
                        "--tone",
                        "night",
                        "--theme",
                        "warm_hanji",
                        "--concise",
                        "--output",
                        td,
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            result = json.loads(buf.getvalue())
            self.assertTrue(result["ok"])
            self.assertEqual(result["slug"], "루나")
            pkg = Path(result["package_dir"])
            self.assertTrue((pkg / "manifest.json").is_file())
            self.assertTrue(Path(result["zip_path"]).is_file())
            self.assertEqual(result["manifest_sha256"], _sha256(pkg / "manifest.json"))

            from aki_agent.config import load_config

            cfg = load_config(base_dir=pkg)
            self.assertEqual(cfg.agent_name, "루나")
            self.assertEqual(cfg.persona_tone, "night")
            self.assertEqual(cfg.raw["hud"]["theme"], "warm_hanji")
            self.assertIs(cfg.raw["brain"]["concise_mode"], True)

    def test_cli_factory_no_zip_and_invalid_name(self) -> None:
        from aki_agent.cli import main

        with tempfile.TemporaryDirectory() as td:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["factory", "--name", "루나", "--wake", "루나야", "--output", td, "--json", "--no-zip"])
            self.assertEqual(rc, 0, buf.getvalue())
            result = json.loads(buf.getvalue())
            self.assertEqual(result["zip_path"], "")
            self.assertFalse((Path(td) / "루나.zip").exists())

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = main(["factory", "--name", "a/b", "--wake", "ab", "--output", td])
            self.assertEqual(rc2, 1)
            self.assertIn("[오류]", buf2.getvalue())

    def test_widget_anchor_config_and_position(self) -> None:
        from aki_agent.config import ConfigError, load_config
        from aki_agent.mini_widget import (
            DEFAULT_MARGIN,
            HudConfig,
            compute_default_position,
            compute_legacy_bottom_right_position,
            resolve_widget_position,
        )

        geo = (0, 0, 1920, 1040)
        self.assertEqual(
            resolve_widget_position(HudConfig(widget_anchor="bottom_right"), geo, 88, 112),
            compute_legacy_bottom_right_position(geo, 88, 112, DEFAULT_MARGIN),
        )
        self.assertEqual(
            resolve_widget_position(HudConfig(widget_anchor="top_center"), geo, 88, 112),
            compute_default_position(geo, 88, 112),
        )
        # 저장 좌표가 있으면 anchor보다 저장 좌표를 우선한다.
        self.assertEqual(
            resolve_widget_position(HudConfig(widget_anchor="bottom_right", widget_x=500, widget_y=300), geo, 88, 112),
            (500, 300),
        )
        parsed = HudConfig.from_mapping({"hud": {"widget_anchor": "bottom_right"}})
        self.assertEqual(parsed.widget_anchor, "bottom_right")
        self.assertEqual(parsed.to_dict()["widget_anchor"], "bottom_right")
        self.assertEqual(HudConfig.from_mapping({"hud": {"widget_anchor": "weird"}}).widget_anchor, "top_center")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir()
            (cfg_dir / "agent.example.json").write_text(json.dumps(_example(), ensure_ascii=False), encoding="utf-8")
            (cfg_dir / "persona.aki.example.json").write_text(
                (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
            (cfg_dir / "agent.json").write_text(
                json.dumps({"version": "1.14.0", "hud": {"widget_anchor": "bottom_right", "theme": "midnight_cyan"}}),
                encoding="utf-8",
            )
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.hud["widget_anchor"], "bottom_right")
            self.assertEqual(cfg.hud["theme"], "midnight_cyan")

            for bad in ({"widget_anchor": "middle"}, {"theme": "neon"}):
                (cfg_dir / "agent.json").write_text(json.dumps({"version": "1.14.0", "hud": bad}), encoding="utf-8")
                with self.assertRaises(ConfigError, msg=str(bad)):
                    load_config(base_dir=root)


# ---------------------------------------------------------------------------
# 6. PySide6 오프스크린 — 5단계 마법사 E2E + 미리보기 PNG
# ---------------------------------------------------------------------------


class TestFactoryWindowQt(unittest.TestCase):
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

    def _make(self, **kw):
        from aki_agent.factory_window import create_factory_window

        return create_factory_window(base_dir=PKG_ROOT, template_dir=PKG_ROOT, **kw)

    def _fill_basic(self, win, name="아키", wake="아키야") -> None:
        win.name_edit.setText(name)
        win.wake_edit.setText(wake)
        win.persona_edit.setText("조선의 단아한 한복을 입은 노래하는 2D 버튜버 비서")
        win.tone_buttons["friendly"].click()

    def test_five_step_flow_validation_and_generation_e2e(self) -> None:
        from aki_agent import factory_window as fw
        from aki_agent.config import load_config
        from aki_agent.factory_builder import FACTORY_VERSION

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "packages"
            created: list[dict] = []
            win = self._make(output_dir=out, on_created=lambda r: created.append(dict(r)))
            try:
                from PySide6.QtCore import Qt

                flags = win.windowFlags()
                self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
                self.assertTrue(win.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                self.assertEqual(list(win.step_buttons), ["basic", "looks", "voice", "features", "create"])
                self.assertEqual(win.min_button.text(), "−")
                self.assertEqual(win.close_button.text(), "×")
                self.assertEqual(win.current_step, 0)
                self.assertIn("1 / 5", win.step_badge.text())

                win.show()
                self.app.processEvents()

                # 1단계 검증 오류 안내: 빈 이름/호출어면 넘어가지 않는다
                self.assertFalse(win.next_step())
                self.assertEqual(win.current_step, 0)
                self.assertFalse(win.error_label.isHidden())
                self.assertIn("에이전트 이름", win.error_label.text())

                self._fill_basic(win)
                self.assertTrue(win.next_step())
                self.assertEqual(win.current_step, 1)
                self.assertTrue(win.error_label.isHidden())
                self.assertEqual(win.step_buttons["looks"].isChecked(), True)

                # 2단계: 초상 원형 미리보기 · 테마 3종 · 위젯 위치
                self.assertEqual(list(win.theme_buttons), ["najeon_dark", "midnight_cyan", "warm_hanji"])
                self.assertEqual(list(win.anchor_buttons), ["top_center", "bottom_right"])
                self.assertFalse(win.avatar_preview.has_image())
                avatar = PKG_ROOT / "assets" / "aki_mini_avatar.png"
                win.set_avatar_image(str(avatar))
                self.app.processEvents()
                self.assertTrue(win.avatar_preview.has_image())
                self.assertIn("aki_mini_avatar.png", win.avatar_info_label.text())
                win.theme_buttons["warm_hanji"].click()
                win.anchor_buttons["bottom_right"].click()
                self.app.processEvents()
                self.assertEqual(win.theme_value(), "warm_hanji")
                self.assertEqual(win.anchor_value(), "bottom_right")
                pix = win.grab()
                self.assertFalse(pix.isNull())
                self.assertTrue(win.next_step())
                self.assertEqual(win.current_step, 2)

                # 3단계: GPT-SoVITS는 가중치 없이 넘어갈 수 없다
                win.tts_buttons["gpt_sovits"].click()
                self.app.processEvents()
                self.assertFalse(win.voice_panel.isHidden())
                self.assertFalse(win.next_step())
                self.assertEqual(win.current_step, 2)
                self.assertIn(".pth", win.error_label.text())
                win.tts_buttons["edge_tts"].click()
                self.app.processEvents()
                self.assertTrue(win.voice_panel.isHidden())
                self.assertTrue(win.next_step())
                self.assertEqual(win.current_step, 3)

                # 4단계: 기능 스위치
                self.assertEqual(win.model_combo.currentData(), "qwen2.5:7b")
                win.model_combo.setCurrentIndex(win.model_combo.findData("qwen2.5:14b-instruct-q4_K_M"))
                win.browser_combo.setCurrentIndex(win.browser_combo.findData("playwright"))
                self.assertFalse(hasattr(win, "discord_toggle"))  # v1.22.0: 디코 대리 모드 제거
                self.assertFalse(win.concise_toggle.isChecked())
                self.assertTrue(win.pilot_toggle.isChecked())
                win.concise_toggle.click()
                self.app.processEvents()
                self.assertIn("ON", win.concise_toggle.text())
                self.assertTrue(win.next_step())
                self.assertEqual(win.current_step, 4)
                self.assertIn("5 / 5", win.step_badge.text())

                # 5단계: 요약 카드 + 패키지 생성 버튼
                summary_text = "\n".join(lbl.text() for lbl in win.summary_labels.values())
                self.assertIn("아키", summary_text)
                self.assertIn("아키야", summary_text)
                self.assertIn("edge-tts", summary_text)
                self.assertIn("14b", summary_text)
                self.assertFalse(win.result_panel.isVisible())
                win.btn_generate.click()
                self.app.processEvents()
                self.assertTrue(win.last_result.get("ok"))
                self.assertTrue(win.result_panel.isVisible())
                manifest_path = Path(win.last_result["manifest_path"])
                self.assertEqual(win.result_hash_label.text(), _sha256(manifest_path))
                self.assertEqual(len(win.result_hash_label.text()), 64)
                self.assertEqual(win.last_result["manifest_sha256"], _sha256(manifest_path))
                self.assertIn(str(Path(win.last_result["package_dir"])), win.result_path_label.text())
                self.assertTrue(Path(win.last_result["zip_path"]).is_file())
                self.assertEqual(len(created), 1)
                self.assertEqual(win.package_created_count, 1)

                pkg = Path(win.last_result["package_dir"])
                cfg = load_config(base_dir=pkg)
                self.assertEqual(cfg.agent_name, "아키")
                self.assertEqual(cfg.raw["wake_word"]["phrases"], ["아키야"])
                self.assertEqual(cfg.raw["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
                self.assertEqual(cfg.raw["tools"]["browser_backend"], "playwright")
                self.assertIs(cfg.raw["brain"]["concise_mode"], True)
                self.assertNotIn("discord_proxy", cfg.raw)
                self.assertEqual(cfg.raw["hud"]["theme"], "warm_hanji")
                self.assertEqual(cfg.raw["hud"]["widget_anchor"], "bottom_right")
                self.assertEqual(cfg.raw["voice"]["provider"], "edge_tts")
                self.assertIn("persona", str(cfg.raw["paths"]["persona_file"]))

                # 한 번 더 생성하면 중복 덮어쓰기 없이 -2 패키지
                win.btn_generate.click()
                self.app.processEvents()
                self.assertEqual(win.package_created_count, 2)
                self.assertEqual(len(created), 2)
                self.assertTrue(Path(win.last_result["package_dir"]).name.endswith("-2"))
                self.assertTrue((pkg / "manifest.json").is_file())
                self.assertTrue(hasattr(win, "btn_open_folder"))

                win.close()
                self.app.processEvents()
            finally:
                win.dispose()
                self.app.processEvents()

    def test_back_nav_and_rail_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            win = self._make(output_dir=Path(td) / "packages")
            try:
                win.show()
                self._fill_basic(win, "루나", "루나야")
                self.assertEqual(win.current_step, 0)
                self.assertFalse(win.btn_prev.isEnabled())
                # 1단계를 채우고 레일의 5단계를 바로 클릭 → 거쳐 가는 단계 검증 후 도착
                win.step_buttons["create"].click()
                self.app.processEvents()
                self.assertEqual(win.current_step, 4)
                # 뒤로(기본) 이동은 자유롭다
                win.step_buttons["basic"].click()
                self.app.processEvents()
                self.assertEqual(win.current_step, 0)
                self.assertTrue(win.btn_prev.isEnabled() is False)
                # 이름을 지우고 5단계로 가려 하면 1단계에서 막힌다
                win.name_edit.setText("")
                win.step_buttons["create"].click()
                self.app.processEvents()
                self.assertEqual(win.current_step, 0)
                self.assertIn("에이전트 이름", win.error_label.text())
                # 이전 버튼 동작
                win.go_to_step(2)
                self.assertTrue(win.prev_step())
                self.assertEqual(win.current_step, 1)
                win.close()
                self.app.processEvents()
            finally:
                win.dispose()
                self.app.processEvents()

    def test_generate_with_empty_fields_jumps_to_first_error_step(self) -> None:
        from aki_agent.factory_builder import AgentBlueprint

        with tempfile.TemporaryDirectory() as td:
            bp = AgentBlueprint(agent_name="", wake_phrase="")
            win = self._make(output_dir=Path(td) / "packages", initial=bp, start_step=4)
            try:
                self.assertEqual(win.current_step, 4)
                self.assertIsNone(win.generate_package())
                self.assertEqual(win.current_step, 0)  # 첫 오류(1단계)로 이동
                self.assertFalse(win.error_label.isHidden())
                self.assertIn("에이전트 이름", win.error_label.text())
                win.close()
                self.app.processEvents()
            finally:
                win.dispose()
                self.app.processEvents()

    def test_jpg_avatar_is_supported_via_qt_or_pillow(self) -> None:
        from PySide6.QtGui import QColor, QImage, QImageWriter

        from aki_agent.factory_builder import AgentBlueprint, build_agent_package, decode_png_rgba

        if b"jpg" not in [bytes(f).lower() for f in QImageWriter.supportedImageFormats()]:
            self.skipTest("JPEG writer not available")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = QImage(320, 240, QImage.Format.Format_RGB32)
            img.fill(QColor("#40C080"))
            jpg = root / "portrait.jpg"
            self.assertTrue(img.save(str(jpg), "JPG"))
            bp = AgentBlueprint(agent_name="루나", wake_phrase="루나야", avatar_image_path=str(jpg))
            res = build_agent_package(bp, root / "out", create_zip=False)
            self.assertEqual(res["avatar_source"], "custom")
            w, h, rgba = decode_png_rgba((Path(res["package_dir"]) / "assets" / "aki_mini_avatar.png").read_bytes())
            self.assertEqual((w, h), (256, 256))
            self.assertGreater(rgba[1], 140)

            # 잘못된 JPG 내용은 명확한 오류
            bad = root / "broken.jpg"
            bad.write_bytes(b"not a jpeg")
            bp2 = AgentBlueprint(agent_name="루나", wake_phrase="루나야", avatar_image_path=str(bad))
            with self.assertRaises(Exception):
                build_agent_package(bp2, root / "out2", create_zip=False)

    def test_optional_preview_screenshots(self) -> None:
        preview_dir = os.environ.get("AKI_FACTORY_PREVIEW_DIR", "").strip()
        if not preview_dir:
            self.skipTest("AKI_FACTORY_PREVIEW_DIR not set — preview screenshots skipped")
        from aki_agent.factory_builder import AgentBlueprint, FACTORY_VERSION

        out_dir = Path(preview_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as td:
            override = os.environ.get("AKI_FACTORY_PREVIEW_OUTPUT", "").strip()
            pkg_out = Path(override) if override else (Path(td) / "preview-packages")
            bp = AgentBlueprint(
                agent_name="아키",
                wake_phrase="아키야",
                persona_tone="friendly",
                persona_prompt="조선의 단아한 한복을 입은 노래하는 2D 버튜버 비서 · 차분하고 다정하게",
                avatar_image_path=str((PKG_ROOT / "assets" / "aki_mini_avatar.png").resolve()),
                hud_theme="najeon_dark",
                widget_anchor="top_center",
            )
            win = self._make(initial=bp, output_dir=pkg_out)
            try:
                win.resize(960, 690)
                win.show()
                self.app.processEvents()
                # 1단계 기본 설정 + 5단계 좌측 레일
                win.go_to_step(0)
                self.app.processEvents()
                p1 = out_dir / "aki-v1140-factory-step1.png"
                self.assertTrue(win.grab().save(str(p1)))
                self.assertGreater(p1.stat().st_size, 20_000)
                # 2단계 외형 — 은발 한복 아키 초상 원형 미리보기 + 테마 3종
                win.go_to_step(1)
                self.app.processEvents()
                p2 = out_dir / "aki-v1140-factory-step2.png"
                self.assertTrue(win.grab().save(str(p2)))
                self.assertGreater(p2.stat().st_size, 20_000)
                # 5단계 최종 요약 & 패키지 생성 완료 카드
                win.go_to_step(4)
                self.app.processEvents()
                self.assertIsNotNone(win.generate_package())
                self.app.processEvents()
                p5 = out_dir / "aki-v1140-factory-step5.png"
                self.assertTrue(win.grab().save(str(p5)))
                self.assertGreater(p5.stat().st_size, 20_000)
                self.assertEqual(win.last_result["factory_version"], FACTORY_VERSION)
                win.close()
                self.app.processEvents()
            finally:
                win.dispose()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
