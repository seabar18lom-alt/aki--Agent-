"""aki-agent v1.5.0 테스트 — Pilot 1: Skydive 기반 안전 화면 제어.

1. 버전/문서/예시 설정/스펙 계약(1.5.0) + v1.2.0 보이스 전용 회귀 없음
2. 최대 스텝(기본 8) 상한·유휴 타임아웃(기본 300초)·긴급 정지(Esc×2, 마우스 40px, 수동)
3. 비밀번호/민감 필드 차단(실패 폐쇄)·대상 미확인/모호 차단·좌표 클릭 검증
4. RiskPolicy/ApprovalQueue 승인 게이트(위험 버튼·위험 단축키·Enter 제출·줄바꿈)
   + 승인 후에만 execute_approved 실행
5. 정상 클릭/타이핑/단축키 흐름 완료 + AppearanceBridge working→idle + abort/done
6. Skydive 미연결 안전 폴백 + SkydivePilotDriver(AX observe/act·keyboard·mouse) 통합 + AX 파서
7. 선택적 UIA/OCR 어댑터의 Linux/미설치 비활성 폴백
8. 원격 우체통 pilot.status(읽기 전용)·HUD 패널/긴급 정지·트레이 메뉴/컨트롤러 연동
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import URLError

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _strip_module_docstring(src: str) -> str:
    import ast

    tree = ast.parse(src)
    if not tree.body:
        return src
    first = tree.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        lines = src.splitlines(keepends=True)
        return "".join(lines[first.end_lineno :])
    return src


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


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, sec: float) -> None:
        self.now += float(sec)


class FakeDriver:
    """PilotDriver 프로토콜을 구현한 테스트용 시뮬레이션 드라이버."""

    def __init__(
        self,
        elements: list | None = None,
        *,
        title: str = "테스트 창",
        on_observe=None,
        on_action=None,
    ) -> None:
        from aki_agent.pilot_loop import PilotScreen

        self.screen = PilotScreen(
            monitor=1,
            title=title,
            process="test.exe",
            elements=list(elements or []),
            verified=True,
        )
        self.calls: list[tuple] = []
        self.observe_calls = 0
        self._on_observe = on_observe
        self._on_action = on_action
        self.name = "fake"

    def observe(self):
        self.observe_calls += 1
        if self._on_observe is not None:
            self._on_observe(self.observe_calls, self)
        return self.screen

    def _log(self, *item) -> None:
        self.calls.append(item)
        if self._on_action is not None:
            self._on_action(item, self)

    def click_element(self, element, *, button: str = "left", double: bool = False):
        self._log("click_element", element.ref, element.name, button, double)
        return "ok"

    def click_point(self, x: float, y: float, *, button: str = "left", double: bool = False):
        self._log("click_point", x, y, button, double)
        return "ok"

    def type_text(self, text: str, element=None):
        self._log("type_text", text, element.ref if element is not None else "")
        return "ok"

    def press_keys(self, keys):
        self._log("press_keys", list(keys))
        return "ok"

    def scroll(self, x: float, y: float, dx: int = 0, dy: int = 0):
        self._log("scroll", x, y, dx, dy)
        return "ok"

    def drag(self, path):
        self._log("drag", [tuple(p) for p in path])
        return "ok"


def _el(ref="r1", role="button", name="저장", **kwargs):
    from aki_agent.pilot_loop import PilotElement

    return PilotElement(ref=ref, role=role, name=name, **kwargs)


def _queue(root: Path):
    from aki_agent.approval import ApprovalQueue

    return ApprovalQueue(root / "pending_actions.json")


def _engine(
    driver,
    *,
    config=None,
    approvals=None,
    bridge=None,
    kill_switch=None,
    clock=None,
    sleep_fn=None,
):
    from aki_agent.pilot_loop import PilotConfig, PilotEngine

    cfg = config if isinstance(config, PilotConfig) else PilotConfig.from_dict(config or {})
    return PilotEngine(
        driver,
        config=cfg,
        approvals=approvals,
        appearance_bridge=bridge,
        kill_switch=kill_switch,
        clock=clock or time.monotonic,
        sleep_fn=sleep_fn or (lambda _s: None),
    )


# ---------------------------------------------------------------------------
# 1. 버전/문서/설정/스펙 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV150Contract(unittest.TestCase):
    def test_version_example_config_spec_changelog_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.19.4")
        example = _example()
        self.assertEqual(example["version"], "1.19.4")
        pilot = example["pilot"]
        self.assertTrue(pilot["enabled"])
        self.assertEqual(pilot["max_steps"], 8)
        self.assertEqual(pilot["idle_timeout_sec"], 300)
        self.assertEqual(pilot["esc_double_window_sec"], 1.0)
        self.assertEqual(pilot["mouse_move_threshold_px"], 40)
        self.assertGreaterEqual(pilot["max_elements"], 20)
        self.assertTrue(pilot["uia_enabled"])
        self.assertFalse(pilot["ocr_enabled"])
        self.assertIn("note", pilot)

        changelog = PKG_ROOT / "CHANGELOG_v1.5.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "Pilot 1",
            "Skydive",
            "max_steps",
            "300",
            "40px",
            "Esc",
            "비밀번호",
            "RiskPolicy",
            "ApprovalQueue",
            "pilot.status",
            "AppearanceBridge",
            "보이스 전용",
            "UIA",
            "OCR",
        ):
            self.assertIn(token, text, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        for module in (
            "aki_agent.pilot_loop",
            "aki_agent.pilot_adapters",
            "aki_agent.tool_registry",
            "aki_agent.appearance_bridge",
        ):
            self.assertIn(module, spec_text, module)

        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        req_lines = "\n".join(
            line for line in req.splitlines() if line.strip() and not line.strip().startswith("#")
        ).lower()
        for heavy in ("torch", "onnxruntime", "pynput", "uiautomation", "winocr", "playwright"):
            self.assertNotIn(heavy, req_lines, heavy)

    def test_readme_keeps_voice_only_history_and_pilot_summary(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.pilot_loop import PilotConfig

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.4", readme)
        self.assertIn("v1.5.0 핵심 변경 (Pilot 1", readme)
        self.assertIn("v1.4.0 핵심 변경 (Voice 2.0 + HUD 미니 상태창 — 보이스 전용 유지)", readme)
        self.assertIn("v1.2.0 핵심 변경 (보이스 전용 전환)", readme)
        self.assertIn("v1.2.0에서 `대화창 열기`도 제거", readme)
        for token in ("Pilot", "긴급 정지", "`pilot.status`", "Esc", "40px", "ApprovalQueue"):
            self.assertIn(token, readme, token)

        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.19.4")
        pcfg = PilotConfig.from_agent(cfg)
        self.assertTrue(pcfg.enabled)
        self.assertEqual(pcfg.max_steps, 8)
        self.assertEqual(pcfg.idle_timeout_sec, 300.0)
        self.assertEqual(pcfg.mouse_move_threshold_px, 40.0)
        self.assertEqual(pcfg.esc_double_window_sec, 1.0)

    def test_old_config_without_pilot_section_still_loads_defaults(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.pilot_loop import PilotConfig

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.4.0", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.raw["user_custom"], "keep-me")
            pcfg = PilotConfig.from_agent(cfg)
            self.assertEqual(pcfg.max_steps, 8)
            self.assertEqual(pcfg.idle_timeout_sec, 300.0)

    def test_voice_only_regression_guard_and_pilot_no_chat_ui(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        hud_src = _strip_module_docstring((PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8"))
        pilot_src = (PKG_ROOT / "aki_agent" / "pilot_loop.py").read_text(encoding="utf-8")
        adapters_src = (PKG_ROOT / "aki_agent" / "pilot_adapters.py").read_text(encoding="utf-8")

        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "대화창 열기", "chat_dlg"):
            self.assertNotIn(banned, hud_src, banned)
        for src in (pilot_src, adapters_src):
            for banned in ("QTextEdit", "QPlainTextEdit", "chat_dlg", "대화창 열기"):
                self.assertNotIn(banned, src, banned)
        # 트레이 v1.5.0 연동 토큰
        for token in (
            "act_pilot_state",
            "act_pilot_stop",
            "🛑 파일럿 긴급 정지",
            "🤖 파일럿:",
            "def _on_pilot_stop",
            "on_emergency_stop=lambda: controller.emergency_stop_pilot",
            "pilot_status_provider=self.pilot_status_snapshot",
        ):
            self.assertIn(token, tray_src, token)
        for token in ("Pilot", "🛑 긴급 정지", "on_emergency_stop", "trigger_emergency_stop", "build_pilot_status_text"):
            self.assertIn(token, hud_src, token)


# ---------------------------------------------------------------------------
# 2. 안전 가드: max_steps / idle timeout / kill switch
# ---------------------------------------------------------------------------


class TestPilotGuards(unittest.TestCase):
    def test_defaults_and_clamps(self) -> None:
        from aki_agent import pilot_loop as pl

        self.assertEqual(pl.DEFAULT_MAX_STEPS, 8)
        self.assertEqual(pl.DEFAULT_IDLE_TIMEOUT_SEC, 300.0)
        self.assertEqual(pl.DEFAULT_ESC_DOUBLE_WINDOW_SEC, 1.0)
        self.assertEqual(pl.DEFAULT_MOUSE_MOVE_THRESHOLD_PX, 40.0)
        self.assertEqual(pl.clamp_pilot_max_steps(0), 1)
        self.assertEqual(pl.clamp_pilot_max_steps(999), pl.MAX_STEPS_LIMIT)
        self.assertEqual(pl.clamp_pilot_max_steps("bad"), 8)
        cfg = pl.PilotConfig.from_dict(
            {"max_steps": -5, "idle_timeout_sec": -1, "mouse_move_threshold_px": 0, "esc_double_window_sec": 99}
        )
        self.assertEqual(cfg.max_steps, 1)
        self.assertEqual(cfg.idle_timeout_sec, 1.0)
        self.assertEqual(cfg.mouse_move_threshold_px, 5.0)
        self.assertEqual(cfg.esc_double_window_sec, 5.0)

    def test_max_steps_default_8_stops_before_9th(self) -> None:
        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver)
        commands = [{"action": "click", "target": "저장"} for _ in range(10)]
        result = engine.run(commands)
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.stop_reason, "max_steps")
        self.assertEqual(result.steps_executed, 8)
        self.assertEqual(result.steps_attempted, 8)
        self.assertEqual(len(result.trace), 8)
        self.assertEqual(len(driver.calls), 8)
        self.assertEqual(engine.state, "stopped")
        self.assertEqual(engine.status_snapshot()["state_label"], "중단됨")
        self.assertIn("8", result.message)

    def test_max_steps_configurable_and_run_override(self) -> None:
        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver, config={"max_steps": 3})
        result = engine.run([{"action": "click", "target": "저장"} for _ in range(5)])
        self.assertEqual(result.stop_reason, "max_steps")
        self.assertEqual(result.steps_executed, 3)
        self.assertEqual(len(driver.calls), 3)

        driver2 = FakeDriver([_el("r1", "button", "저장")])
        engine2 = _engine(driver2)
        result2 = engine2.run([{"action": "click", "target": "저장"} for _ in range(5)], max_steps=2)
        self.assertEqual(result2.stop_reason, "max_steps")
        self.assertEqual(result2.steps_executed, 2)
        self.assertEqual(result2.max_steps, 2)

    def test_done_command_after_max_steps_completes_cleanly(self) -> None:
        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver, config={"max_steps": 2})
        cmds = [
            {"action": "click", "target": "저장"},
            {"action": "click", "target": "저장"},
            {"action": "done", "reason": "다 했어요"},
        ]
        result = engine.run(cmds)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.stop_reason, "done")
        self.assertEqual(result.steps_executed, 2)
        self.assertEqual(result.message, "다 했어요")
        self.assertEqual(result.trace[-1].action, "done")

    def test_idle_timeout_default_300_and_stop_after_exceed(self) -> None:
        from aki_agent.pilot_loop import PilotConfig

        self.assertEqual(PilotConfig().idle_timeout_sec, 300.0)
        clock = FakeClock(1000.0)

        def on_observe(call_no, _driver):
            if call_no == 2:
                clock.advance(301.0)

        driver = FakeDriver([_el("r1", "button", "저장")], on_observe=on_observe)
        engine = _engine(driver, clock=clock)  # 기본 300초
        result = engine.run([{"action": "click", "target": "저장"}, {"action": "click", "target": "저장"}])
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.stop_reason, "idle_timeout")
        self.assertEqual(result.steps_executed, 1)
        self.assertEqual(len(driver.calls), 1)
        self.assertIn("300", result.message)
        self.assertIn("유휴", result.message)

    def test_idle_timeout_not_triggered_just_before_limit(self) -> None:
        clock = FakeClock(1000.0)

        def on_observe(call_no, _driver):
            if call_no == 2:
                clock.advance(299.0)

        driver = FakeDriver([_el("r1", "button", "저장")], on_observe=on_observe)
        engine = _engine(driver, clock=clock)
        result = engine.run([{"action": "click", "target": "저장"}, {"action": "click", "target": "저장"}])
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps_executed, 2)

    def test_kill_switch_esc_double_unit_and_time_window(self) -> None:
        from aki_agent.pilot_loop import KillSwitch

        ks = KillSwitch(esc_window_sec=1.0, mouse_threshold_px=40.0)
        self.assertEqual(ks.on_key("ESC", ts=10.0), "")
        self.assertEqual(ks.on_key("a", ts=10.2), "")
        self.assertEqual(ks.on_key("escape", ts=10.5), "kill_switch_esc")
        self.assertTrue(ks.is_triggered())
        self.assertEqual(ks.poll(), "kill_switch_esc")

        ks.reset()
        self.assertEqual(ks.on_key("ESC", ts=10.0), "")
        self.assertEqual(ks.on_key("ESC", ts=13.0), "")  # 3초 간격은 연속 아님
        ks.reset()
        self.assertEqual(ks.on_key("ESC", ts=10.0), "")
        self.assertEqual(ks.on_key("ESC", ts=11.0), "kill_switch_esc")  # 정확히 1초 경계 포함

    def test_kill_switch_mouse_40px_unit(self) -> None:
        from aki_agent.pilot_loop import KillSwitch

        ks = KillSwitch(mouse_threshold_px=40.0)
        self.assertEqual(ks.on_mouse_move(100, 100), "")
        self.assertEqual(ks.on_mouse_move(120, 100), "")  # 누적 20px
        self.assertEqual(ks.on_mouse_move(139, 100), "")  # 누적 39px
        self.assertEqual(ks.on_mouse_move(140, 100), "kill_switch_mouse")  # 누적 40px → 정지
        ks.reset()
        self.assertEqual(ks.on_mouse_move(0, 0), "")
        self.assertEqual(ks.on_mouse_move(0, 39.9), "")
        self.assertEqual(ks.on_mouse_move(0, 40), "kill_switch_mouse")
        # reset_mouse는 Pilot 자신의 클릭 이동을 무시하기 위한 기준점 초기화
        ks.reset()
        ks.on_mouse_move(0, 0)
        ks.reset_mouse()
        self.assertEqual(ks.on_mouse_move(500, 500), "")  # 새 기준점(첫 샘플)
        self.assertEqual(ks.on_mouse_move(510, 500), "")  # 10px만 이동

    def test_engine_stops_on_esc_double_injected_during_action(self) -> None:
        clock = FakeClock()

        def on_action(item, _driver):
            if item[0] == "click_element":
                clock.advance(0.1)
                engine.kill_switch.on_key("ESC", ts=clock.now)
                clock.advance(0.7)
                engine.kill_switch.on_key("ESC", ts=clock.now)

        driver = FakeDriver([_el("r1", "button", "저장")], on_action=on_action)
        engine = _engine(driver, clock=clock)
        result = engine.run([{"action": "click", "target": "저장"}, {"action": "click", "target": "저장"}])
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.stop_reason, "kill_switch_esc")
        self.assertEqual(result.steps_executed, 1)
        self.assertEqual(len(driver.calls), 1)
        self.assertIn("Esc", result.message)
        self.assertEqual(engine.state, "stopped")

    def test_engine_stops_on_mouse_move_40px_during_action(self) -> None:
        clock = FakeClock()

        def on_action(item, _driver):
            if item[0] == "click_element":
                engine.kill_switch.on_mouse_move(100, 100, ts=clock.now)
                engine.kill_switch.on_mouse_move(125, 100, ts=clock.now)
                engine.kill_switch.on_mouse_move(142, 100, ts=clock.now)  # 누적 42px

        driver = FakeDriver([_el("r1", "button", "저장")], on_action=on_action)
        engine = _engine(driver, clock=clock)
        result = engine.run([{"action": "click", "target": "저장"}, {"action": "click", "target": "저장"}])
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.stop_reason, "kill_switch_mouse")
        self.assertEqual(result.steps_executed, 1)
        self.assertEqual(len(driver.calls), 1)
        self.assertIn("40px", result.message)

    def test_engine_manual_emergency_stop(self) -> None:
        clock = FakeClock()

        def on_action(item, _driver):
            if item[0] == "click_element":
                engine.emergency_stop("manual_stop")

        driver = FakeDriver([_el("r1", "button", "저장")], on_action=on_action)
        engine = _engine(driver, clock=clock)
        result = engine.run([{"action": "click", "target": "저장"}, {"action": "click", "target": "저장"}])
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.stop_reason, "manual_stop")
        self.assertEqual(result.steps_executed, 1)
        self.assertEqual(engine.state, "stopped")

        # 유휴 상태에서 긴급 정지를 눌러도 상태가 '중단됨'으로 남는다
        snap = engine.emergency_stop()
        self.assertEqual(snap["state"], "stopped")
        self.assertEqual(snap["state_label"], "중단됨")

    def test_engine_resets_kill_switch_on_new_run(self) -> None:
        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver)
        engine.kill_switch.trigger("manual_stop")
        self.assertTrue(engine.kill_switch.is_triggered())
        result = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps_executed, 1)

    def test_only_one_run_at_a_time(self) -> None:
        clock = FakeClock()
        entered = {"in": False, "release": False}

        def on_observe(call_no, _driver):
            if call_no == 1:
                entered["in"] = True
                # 다른 스레드가 실행 중일 때 두 번째 run은 거부되어야 한다
                while not entered["release"]:
                    time.sleep(0.005)

        driver = FakeDriver([_el("r1", "button", "저장")], on_observe=on_observe)
        engine = _engine(driver, clock=clock)
        import threading

        box: dict = {}

        def _run():
            box["res"] = engine.run([{"action": "click", "target": "저장"}])

        t = threading.Thread(target=_run)
        t.start()
        deadline = time.monotonic() + 3.0
        while not entered["in"] and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(entered["in"], "첫 실행이 관찰 단계에 들어가지 않았습니다")
        second = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(second.status, "failed")
        self.assertEqual(second.stop_reason, "already_running")
        entered["release"] = True
        t.join(timeout=3.0)
        self.assertEqual(box["res"].status, "completed")


# ---------------------------------------------------------------------------
# 3. 비밀번호/민감 필드 차단 (실패 폐쇄)
# ---------------------------------------------------------------------------


class TestPilotSensitiveFields(unittest.TestCase):
    def test_sensitive_text_patterns(self) -> None:
        from aki_agent.pilot_loop import is_sensitive_text, sensitive_match

        for sample in (
            "Password",
            "user_password",
            "비밀번호",
            "비밀 번호 입력",
            "패스워드",
            "PIN",
            "pin code",
            "CVC",
            "CVV",
            "Card number",
            "카드번호",
            "OTP",
            "주민번호",
            "주민등록번호",
            "api_key",
            "API-KEY",
            "secret",
            "client_secret",
            "password text",
        ):
            self.assertTrue(is_sensitive_text(sample), sample)
            self.assertTrue(sensitive_match(sample), sample)
        for benign in ("Spinner", "Shipping address", "Search settings", "이메일", "이름", "저장", "Cancel"):
            self.assertFalse(is_sensitive_text(benign), benign)

    def test_sensitive_element_blocked_for_click_and_type(self) -> None:
        sensitive_names = (
            "Password",
            "비밀번호",
            "패스워드",
            "PIN",
            "CVC",
            "Card number",
            "OTP",
            "주민번호",
            "api_key",
            "secret",
        )
        for i, name in enumerate(sensitive_names, start=1):
            with self.subTest(name=name):
                el = _el(f"r{i}", "edit", name)
                driver = FakeDriver([el, _el("r90", "button", "저장")])
                engine = _engine(driver)
                res_click = engine.run([{"action": "click", "target": name}])
                self.assertEqual(res_click.status, "blocked", name)
                self.assertEqual(res_click.stop_reason, "sensitive_field", name)
                self.assertFalse(res_click.trace[0].executed)
                self.assertEqual(driver.calls, [], name)

                engine2 = _engine(FakeDriver([el]))
                res_type = engine2.run([{"action": "type", "target": name, "text": "1234"}])
                self.assertEqual(res_type.status, "blocked", name)
                self.assertEqual(res_type.stop_reason, "sensitive_field", name)

    def test_sensitive_role_hint_and_is_password_flag_blocked(self) -> None:
        from aki_agent.pilot_loop import is_sensitive_element

        cases = [
            _el("r1", "password text", ""),
            _el("r2", "edit", "", is_password=True),
            _el("r3", "edit", "아무 이름", hint="비밀번호를 입력하세요"),
            _el("r4", "edit", "field", type="password"),
            _el("r5", "edit", "x", placeholder="Enter your PIN"),
            _el("r6", "edit", "x", description="secret field"),
        ]
        for el in cases:
            ok, token = is_sensitive_element(el)
            self.assertTrue(ok, el)
            self.assertTrue(token, el)
        # 역할은 password가 아니고 이름이 password 단어와 무관한 일반 요소는 통과
        ok, token = is_sensitive_element(_el("r7", "edit", "이메일"))
        self.assertFalse(ok, token)

    def test_click_by_ref_on_sensitive_element_blocked(self) -> None:
        el = _el("r9", "password text", "")
        driver = FakeDriver([el])
        engine = _engine(driver)
        result = engine.run([{"action": "click", "target": "r9"}])
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.stop_reason, "sensitive_field")
        self.assertEqual(driver.calls, [])

    def test_typing_without_target_blocked_when_password_field_on_screen(self) -> None:
        driver = FakeDriver([_el("r1", "password text", ""), _el("r2", "button", "로그인")])
        engine = _engine(driver)
        result = engine.run([{"action": "type", "text": "hello"}])
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.stop_reason, "sensitive_field")
        self.assertEqual(driver.calls, [])

    def test_typing_without_target_blocked_when_screen_unverified(self) -> None:
        driver = FakeDriver([])  # 요소를 하나도 읽지 못한 화면
        engine = _engine(driver)
        result = engine.run([{"action": "type", "text": "hello"}])
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.stop_reason, "screen_unverified")
        self.assertEqual(driver.calls, [])

    def test_typing_without_target_allowed_when_screen_has_safe_elements(self) -> None:
        driver = FakeDriver([_el("r1", "edit", "메모"), _el("r2", "button", "저장")])
        engine = _engine(driver)
        result = engine.run([{"action": "type", "text": "안녕하세요"}])
        self.assertEqual(result.status, "completed")
        self.assertEqual(driver.calls, [("type_text", "안녕하세요", "")])

    def test_target_not_found_and_ambiguous_fail_closed(self) -> None:
        driver = FakeDriver([_el("r1", "button", "열기"), _el("r2", "button", "열기"), _el("r3", "button", "저장")])
        engine = _engine(driver)
        r1 = engine.run([{"action": "click", "target": "없는 버튼"}])
        self.assertEqual(r1.status, "blocked")
        self.assertEqual(r1.stop_reason, "target_not_found")
        r2 = engine.run([{"action": "click", "target": "열기"}])
        self.assertEqual(r2.status, "blocked")
        self.assertEqual(r2.stop_reason, "target_ambiguous")
        self.assertEqual(driver.calls, [])
        # 부분 일치가 유일하면 허용
        r3 = engine.run([{"action": "click", "target": "저"}])
        self.assertEqual(r3.status, "completed")
        self.assertEqual(driver.calls, [("click_element", "r3", "저장", "left", False)])

    def test_coordinate_click_requires_identified_element_and_blocks_sensitive_rect(self) -> None:
        safe = _el("r1", "button", "저장", rect=(10, 10, 100, 40))
        secret = _el("r2", "edit", "Password", rect=(200, 10, 100, 40))
        driver = FakeDriver([safe, secret])
        engine = _engine(driver)
        # 민감 요소 사각형 안 좌표 → 차단
        r1 = engine.run([{"action": "click", "x": 250, "y": 30}])
        self.assertEqual(r1.status, "blocked")
        self.assertEqual(r1.stop_reason, "sensitive_field")
        # 어떤 요소와도 매칭 안 되는 좌표 → 차단
        r2 = engine.run([{"action": "click", "x": 900, "y": 900}])
        self.assertEqual(r2.status, "blocked")
        self.assertEqual(r2.stop_reason, "unverified_target")
        # 일반 요소 사각형 안 좌표 → 허용
        r3 = engine.run([{"action": "click", "x": 50, "y": 25}])
        self.assertEqual(r3.status, "completed")
        self.assertEqual(driver.calls, [("click_point", 50.0, 25.0, "left", False)])

    def test_approval_cannot_override_sensitive_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = _queue(root)
            el = _el("r1", "edit", "비밀번호")
            driver = FakeDriver([el])
            engine = _engine(driver, approvals=queue)
            # 누군가 승인 항목을 직접 위조해도 execute_approved에서 민감 필드를 다시 차단한다
            act = queue.enqueue(
                "pilot_action",
                "위조된 승인",
                {"command": {"action": "type", "target": "비밀번호", "text": "1234"}},
            )
            queue.approve(act.action_id)
            step = engine.execute_approved(act.action_id)
            self.assertFalse(step.ok)
            self.assertFalse(step.executed)
            self.assertEqual(step.blocked_reason, "sensitive_field")
            self.assertEqual(driver.calls, [])


# ---------------------------------------------------------------------------
# 4. RiskPolicy / ApprovalQueue 승인 게이트
# ---------------------------------------------------------------------------


class TestPilotRiskGate(unittest.TestCase):
    def test_risk_policy_reuse_extension(self) -> None:
        from aki_agent.pilot_loop import build_pilot_risk_policy
        from aki_agent.tool_registry import RISK_LOCAL_WRITE, RiskPolicy, ToolSpec

        policy = build_pilot_risk_policy()
        self.assertIsInstance(policy, RiskPolicy)
        for risky in (
            "삭제",
            "Delete",
            "전송",
            "발송",
            "결제",
            "구매",
            "송금",
            "종료",
            "제출",
            "보내기",
            "Send",
            "Submit",
            "Uninstall",
            "로그아웃",
            "초기화",
        ):
            spec = ToolSpec(name="pilot.click", description=f"{risky} button", risk_level=RISK_LOCAL_WRITE)
            self.assertTrue(policy.evaluate(spec).approval_required, risky)
        for benign in ("저장 button", "이름 edit", "검색 searchbox", "Cancel button"):
            spec = ToolSpec(name="pilot.click", description=benign, risk_level=RISK_LOCAL_WRITE)
            self.assertFalse(policy.evaluate(spec).approval_required, benign)

    def test_dangerous_buttons_require_approval_and_do_not_execute(self) -> None:
        names = ("삭제", "Delete", "전송", "결제", "구매", "송금", "종료", "제출", "보내기", "Send", "Submit", "Uninstall")
        for i, name in enumerate(names, start=1):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                queue = _queue(root)
                driver = FakeDriver([_el(f"r{i}", "button", name)])
                engine = _engine(driver, approvals=queue)
                result = engine.run([{"action": "click", "target": name}])
                self.assertEqual(result.status, "approval_required", name)
                self.assertTrue(result.approval_required, name)
                self.assertTrue(result.approval_id, name)
                self.assertEqual(driver.calls, [], name)
                pending = queue.list_actions("pending")
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0].action_type, "pilot_action")
                self.assertEqual(pending[0].action_id, result.approval_id)
                step = result.trace[0]
                self.assertTrue(step.approval_required)
                self.assertFalse(step.executed)
                self.assertTrue(step.matched_rule or step.risk_level == "high_risk")
                self.assertEqual(engine.state, "approval_pending")
                self.assertEqual(engine.status_snapshot()["state_label"], "승인 대기")

    def test_dangerous_hotkeys_and_enter_require_approval(self) -> None:
        cases = [
            ("Ctrl+W", ["CTRL", "W"]),
            ("Alt+F4", ["ALT", "F4"]),
            ("Shift+Del", ["SHIFT", "DELETE"]),
            ("Ctrl+Shift+Delete", ["CTRL", "SHIFT", "DELETE"]),
            ("Ctrl+Q", ["CTRL", "Q"]),
            ("Delete", ["DELETE"]),
            ("Enter", ["ENTER"]),
            ("Ctrl+Enter", ["CTRL", "ENTER"]),
            ("control+w", ["CTRL", "W"]),
        ]
        for label, keys in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                queue = _queue(root)
                driver = FakeDriver([_el("r1", "button", "저장")])
                engine = _engine(driver, approvals=queue)
                res = engine.run([{"action": "hotkey", "keys": keys}])
                self.assertEqual(res.status, "approval_required", label)
                self.assertTrue(res.approval_required, label)
                self.assertEqual(driver.calls, [], label)
                self.assertEqual(len(queue.list_actions("pending")), 1, label)
        # 정규화 결과 확인
        from aki_agent.pilot_loop import classify_hotkey, normalize_keys

        self.assertEqual(normalize_keys("control + w"), ["CTRL", "W"])
        self.assertEqual(normalize_keys(["Shift", "Del"]), ["SHIFT", "DELETE"])
        self.assertTrue(classify_hotkey(["ALT", "F4"])[0])
        self.assertTrue(classify_hotkey(["CTRL", "W"])[0])
        self.assertTrue(classify_hotkey(["ENTER"])[0])
        self.assertFalse(classify_hotkey(["CTRL", "C"])[0])

    def test_benign_hotkey_and_typing_allowed(self) -> None:
        driver = FakeDriver([_el("r1", "edit", "이름"), _el("r2", "button", "저장")])
        engine = _engine(driver)
        res = engine.run(
            [
                {"action": "hotkey", "keys": ["CTRL", "C"]},
                {"action": "type", "target": "이름", "text": "김하연"},
                {"action": "click", "target": "저장"},
            ]
        )
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.steps_executed, 3)
        self.assertEqual(
            driver.calls,
            [
                ("press_keys", ["CTRL", "C"]),
                ("type_text", "김하연", "r1"),
                ("click_element", "r2", "저장", "left", False),
            ],
        )

    def test_newline_text_or_press_enter_requires_approval(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = _queue(root)
            driver = FakeDriver([_el("r1", "edit", "메시지")])
            engine = _engine(driver, approvals=queue)
            res = engine.run([{"action": "type", "target": "메시지", "text": "안녕\n"}])
            self.assertEqual(res.status, "approval_required")
            self.assertEqual(res.trace[0].matched_rule, "enter_submit")
            self.assertEqual(driver.calls, [])

            res2 = engine.run([{"action": "type", "target": "메시지", "text": "안녕", "press_enter": True}])
            self.assertEqual(res2.status, "approval_required")
            self.assertEqual(res2.trace[0].matched_rule, "enter_submit")
            self.assertEqual(driver.calls, [])

    def test_approval_required_returns_without_queue_safely(self) -> None:
        driver = FakeDriver([_el("r1", "button", "삭제")])
        engine = _engine(driver, approvals=None)
        res = engine.run([{"action": "click", "target": "삭제"}])
        self.assertEqual(res.status, "approval_required")
        self.assertTrue(res.approval_required)
        self.assertEqual(res.approval_id, "")
        self.assertEqual(driver.calls, [])

    def test_execute_approved_only_after_approve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = _queue(root)
            el = _el("r1", "button", "삭제")
            driver = FakeDriver([el, _el("r2", "button", "저장")])
            engine = _engine(driver, approvals=queue)
            res = engine.run([{"action": "click", "target": "삭제"}])
            self.assertEqual(res.status, "approval_required")
            aid = res.approval_id
            self.assertTrue(aid)

            # 승인 전에는 실행되지 않는다
            early = engine.execute_approved(aid)
            self.assertFalse(early.ok)
            self.assertFalse(early.executed)
            self.assertEqual(early.blocked_reason, "not_approved")
            self.assertEqual(driver.calls, [])
            self.assertEqual(queue.get(aid).status, "pending")

            # 거부하면 approved가 아니므로 실행 불가
            queue.reject(aid)
            rejected = engine.execute_approved(aid)
            self.assertFalse(rejected.ok)
            self.assertEqual(driver.calls, [])

            # 새 승인 항목으로 정상 승인 → 실행
            res2 = engine.run([{"action": "click", "target": "삭제"}])
            aid2 = res2.approval_id
            queue.approve(aid2)
            step = engine.execute_approved(aid2)
            self.assertTrue(step.ok)
            self.assertTrue(step.executed)
            self.assertEqual(driver.calls, [("click_element", "r1", "삭제", "left", False)])
            self.assertEqual(queue.get(aid2).status, "executed")
            self.assertEqual(engine.state, "idle")

    def test_execute_approved_for_enter_hotkey(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = _queue(root)
            driver = FakeDriver([_el("r1", "edit", "메시지")])
            engine = _engine(driver, approvals=queue)
            res = engine.run([{"action": "hotkey", "keys": ["ENTER"]}])
            self.assertEqual(res.status, "approval_required")
            queue.approve(res.approval_id)
            step = engine.execute_approved(res.approval_id)
            self.assertTrue(step.ok)
            self.assertEqual(driver.calls, [("press_keys", ["ENTER"])])

    def test_execute_approved_rejects_non_pilot_action_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = _queue(root)
            other = queue.enqueue("skydive_control", "다른 작업", {"plan": {"op": "click"}})
            queue.approve(other.action_id)
            driver = FakeDriver([_el("r1", "button", "저장")])
            engine = _engine(driver, approvals=queue)
            step = engine.execute_approved(other.action_id)
            self.assertFalse(step.ok)
            self.assertEqual(driver.calls, [])
            missing = engine.execute_approved("nope")
            self.assertFalse(missing.ok)


# ---------------------------------------------------------------------------
# 5. 정상 흐름 · AppearanceBridge · abort/done/wait
# ---------------------------------------------------------------------------


class TestPilotFlowAndAppearance(unittest.TestCase):
    def test_normal_click_type_hotkey_completed_and_appearance_working_to_idle(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge

        events: list[dict] = []
        bridge = AppearanceBridge()
        bridge.subscribe(lambda msg: events.append(dict(msg)))
        elements = [
            _el("r1", "button", "저장"),
            _el("r2", "edit", "이름"),
            _el("r3", "edit", "이메일"),
        ]
        driver = FakeDriver(elements)
        engine = _engine(driver, bridge=bridge)
        res = engine.run(
            [
                {"action": "click", "target": "저장"},
                {"action": "type", "target": "이름", "text": "김하연"},
                {"action": "hotkey", "keys": ["CTRL", "C"]},
                {"action": "done", "reason": "이름 입력 완료"},
            ]
        )
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.stop_reason, "done")
        self.assertEqual(res.steps_executed, 3)
        self.assertEqual(res.message, "이름 입력 완료")
        self.assertEqual(
            driver.calls,
            [
                ("click_element", "r1", "저장", "left", False),
                ("type_text", "김하연", "r2"),
                ("press_keys", ["CTRL", "C"]),
            ],
        )
        # AppearanceBridge: working(유지 durationMs=0) → idle(4000)
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0]["base"], "working")
        self.assertEqual(events[0]["durationMs"], 0)
        self.assertEqual(events[-1]["base"], "idle")
        self.assertEqual(bridge.last_state["base"], "idle")
        self.assertEqual(engine.state, "idle")
        self.assertEqual(engine.status_snapshot()["state_label"], "대기")
        snap = engine.status_snapshot()
        self.assertEqual(snap["steps_executed"], 3)
        self.assertEqual(snap["max_steps"], 8)

    def test_appearance_idle_emitted_on_kill_switch_and_approval(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = _queue(root)
            bridge = AppearanceBridge()
            events: list[dict] = []
            bridge.subscribe(lambda msg: events.append(dict(msg)))
            engine = _engine(FakeDriver([_el("r1", "button", "삭제")]), approvals=queue, bridge=bridge)
            res = engine.run([{"action": "click", "target": "삭제"}])
            self.assertEqual(res.status, "approval_required")
            self.assertEqual(events[0]["base"], "working")
            self.assertEqual(events[-1]["base"], "idle")
            self.assertEqual(bridge.last_state["base"], "idle")

            events.clear()
            engine2 = _engine(FakeDriver([_el("r1", "button", "저장")]), bridge=bridge)
            engine2.kill_switch.trigger("esc_double")
            # run 시작 시 킬 스위치를 초기화하므로, 관찰 중에 트리거되도록 별도 훅 사용
            clock = FakeClock()

            def on_observe(_n, _d):
                engine2.emergency_stop("manual_stop")

            engine2.driver = FakeDriver([_el("r1", "button", "저장")], on_observe=on_observe)
            res2 = engine2.run([{"action": "click", "target": "저장"}])
            self.assertEqual(res2.status, "stopped")
            self.assertEqual(res2.stop_reason, "manual_stop")
            self.assertEqual(events[0]["base"], "working")
            self.assertEqual(events[-1]["base"], "idle")

    def test_abort_command_and_empty_commands(self) -> None:
        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver)
        res = engine.run([{"action": "click", "target": "저장"}, {"action": "abort", "reason": "그만하기로 함"}])
        self.assertEqual(res.status, "stopped")
        self.assertEqual(res.stop_reason, "abort")
        self.assertEqual(res.message, "그만하기로 함")
        self.assertEqual(res.steps_executed, 1)

        res2 = engine.run([])
        self.assertEqual(res2.status, "completed")
        self.assertEqual(res2.steps_executed, 0)

    def test_wait_command_respects_cap_and_kill_switch(self) -> None:
        from aki_agent.pilot_loop import PilotConfig

        sleeps: list[float] = []
        clock = FakeClock(50.0)

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)
            clock.advance(sec)

        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver, config=PilotConfig(max_wait_sec=0.3), clock=clock, sleep_fn=fake_sleep)
        res = engine.run([{"action": "wait", "wait_sec": 5}])
        self.assertEqual(res.status, "completed")
        self.assertTrue(res.trace[0].executed)
        self.assertLessEqual(sum(sleeps), 0.31)
        self.assertGreater(sum(sleeps), 0.2)

        # 대기 중 긴급 정지(수동)가 들어오면 빠져나온다
        def sleep_and_stop(s):
            sleeps.append(s)
            engine2.kill_switch.trigger("manual_stop")

        engine2 = _engine(FakeDriver([_el("r1", "button", "저장")]), sleep_fn=sleep_and_stop)
        res2 = engine2.run([{"action": "wait", "wait_sec": 3}])
        self.assertEqual(res2.status, "stopped")
        self.assertEqual(res2.stop_reason, "manual_stop")

    def test_scroll_and_drag_commands(self) -> None:
        driver = FakeDriver([_el("r1", "edit", "목록", rect=(0, 0, 300, 300))])
        engine = _engine(driver)
        res = engine.run(
            [
                {"action": "scroll", "target": "목록", "scroll_y": 3},
                {"action": "drag", "path": [[10, 10], [100, 100]]},
            ]
        )
        self.assertEqual(res.status, "completed")
        self.assertEqual(
            driver.calls,
            [("scroll", 150.0, 150.0, 0, 3), ("drag", [(10.0, 10.0), (100.0, 100.0)])],
        )

        # 민감 요소 위 드래그는 차단
        driver2 = FakeDriver([_el("r1", "edit", "Password", rect=(0, 0, 300, 300))])
        engine2 = _engine(driver2)
        res2 = engine2.run([{"action": "drag", "path": [[10, 10], [100, 100]]}])
        self.assertEqual(res2.status, "blocked")
        self.assertEqual(res2.stop_reason, "sensitive_field")
        self.assertEqual(driver2.calls, [])

    def test_invalid_command_blocked(self) -> None:
        driver = FakeDriver([_el("r1", "button", "저장")])
        engine = _engine(driver)
        res = engine.run([{"action": "teleport", "target": "저장"}])
        self.assertEqual(res.status, "blocked")
        self.assertEqual(res.stop_reason, "invalid_command")
        self.assertEqual(driver.calls, [])

    def test_driver_exception_marks_failed_and_emits_idle(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge

        class BoomDriver(FakeDriver):
            def click_element(self, element, *, button="left", double=False):
                raise RuntimeError("드라이버 고장")

        bridge = AppearanceBridge()
        events: list[dict] = []
        bridge.subscribe(lambda msg: events.append(dict(msg)))
        engine = _engine(BoomDriver([_el("r1", "button", "저장")]), bridge=bridge)
        res = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.stop_reason, "driver_error")
        self.assertIn("드라이버 고장", res.message)
        self.assertEqual(events[0]["base"], "working")
        self.assertEqual(events[-1]["base"], "idle")
        self.assertEqual(engine.state, "stopped")

    def test_parse_pilot_commands(self) -> None:
        from aki_agent.pilot_loop import parse_pilot_commands

        cmds = parse_pilot_commands(
            'click "저장"\n'
            'type "김하연" into "이름"\n'
            "hotkey Ctrl+C\n"
            "scroll 3\n"
            "wait 1.5\n"
            '{"action": "click", "x": 10, "y": 20}\n'
            'done "끝"\n'
            "# 주석\n"
        )
        self.assertEqual([c.action for c in cmds], ["click", "type", "hotkey", "scroll", "wait", "click", "done"])
        self.assertEqual(cmds[0].target, "저장")
        self.assertEqual(cmds[1].text, "김하연")
        self.assertEqual(cmds[1].target, "이름")
        self.assertEqual(cmds[2].keys, ("CTRL", "C"))
        self.assertEqual(cmds[3].scroll_y, 3)
        self.assertEqual(cmds[4].wait_sec, 1.5)
        self.assertEqual((cmds[5].x, cmds[5].y), (10.0, 20.0))
        self.assertEqual(cmds[6].reason, "끝")


# ---------------------------------------------------------------------------
# 6. Skydive 통합·미연결 폴백·AX 파서
# ---------------------------------------------------------------------------


class _MockSkydiveTransport:
    """Skydive MCP JSON-RPC 모의 서버(HCU AX 트리 형식)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.tree_text = (
            'window: "Settings - 사이트 설정" [ref=w1]\n'
            ' - textbox "Search settings" [ref=r15]\n'
            ' - link "Location" [ref=r37]\n'
            ' - button "Save" [ref=r20]\n'
            ' - password text "Password" [ref=r41]\n'
        )

    def _ok(self, req_id, result: dict) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8")

    def _err(self, req_id, code: int, message: str) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}).encode("utf-8")

    def __call__(self, url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        req = json.loads(body.decode("utf-8"))
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}
        if method == "initialize":
            return self._ok(req_id, {"protocolVersion": "2025-06-18", "capabilities": {}})
        if method == "tools/list":
            return self._ok(req_id, {"tools": [{"name": "AX"}, {"name": "screenshot"}, {"name": "mouse"}, {"name": "keyboard"}]})
        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments") or {}
            self.calls.append((name, args))
            if name == "screenshot":
                meta = {
                    "monitor": int(args.get("monitor", 1) or 1),
                    "native_width": 1920,
                    "native_height": 1080,
                    "image_width": 1920,
                    "image_height": 1080,
                    "scale_x": 1.0,
                    "scale_y": 1.0,
                    "focus": {"title": "Settings - 사이트 설정", "process": "chrome.exe"},
                }
                return self._ok(req_id, {"content": [{"type": "text", "text": json.dumps(meta, ensure_ascii=False)}], "structuredContent": meta})
            if name == "AX":
                mode = args.get("mode", "")
                if mode == "observe":
                    return self._ok(req_id, {"content": [{"type": "text", "text": self.tree_text}]})
                if mode == "act":
                    return self._ok(req_id, {"content": [{"type": "text", "text": '{"ok":true,"completed":1}'}]})
                return self._err(req_id, -32602, f"unsupported AX mode {mode}")
            if name == "keyboard":
                return self._ok(req_id, {"content": [{"type": "text", "text": f"keyboard ok {json.dumps(args, ensure_ascii=False)}"}]})
            if name == "mouse":
                return self._ok(req_id, {"content": [{"type": "text", "text": f"mouse ok {json.dumps(args, ensure_ascii=False)}"}]})
            return self._err(req_id, -32601, f"unknown tool {name}")
        return self._err(req_id, -32601, f"unknown method {method}")


class TestSkydiveIntegrationAndAdapters(unittest.TestCase):
    def test_ax_tree_parser(self) -> None:
        from aki_agent.pilot_loop import parse_ax_elements, parse_ax_window_title

        text = (
            'window: "Settings - 사이트 설정" [ref=w1]\n'
            ' - textbox "Search settings" [ref=r15] focused\n'
            ' - link "Location" [ref=r37]\n'
            ' - password text "" [ref=r40]\n'
            ' - textbox "Password" [ref=r41] isPassword=true\n'
            ' - button "Save" [ref=r20] bounds=[10,20,80,30]\n'
            ' - textbox "Email" [ref=r42] = "a@b.com"\n'
            ' - <changed> link "Camera" [ref=r38]\n'
            'effect: r15 textbox "Search settings"\n'
        )
        els = parse_ax_elements(text)
        by_ref = {e.ref: e for e in els}
        self.assertIn("r15", by_ref)
        self.assertEqual(by_ref["r15"].role, "textbox")
        self.assertEqual(by_ref["r15"].name, "Search settings")
        self.assertTrue(by_ref["r15"].focused)
        self.assertIn("r40", by_ref)
        self.assertTrue(by_ref["r40"].is_password)
        self.assertTrue(by_ref["r41"].is_password)
        self.assertEqual(by_ref["r20"].rect, (10, 20, 80, 30))
        self.assertEqual(by_ref["r42"].value, "a@b.com")
        self.assertIn("r38", by_ref)
        self.assertEqual(parse_ax_window_title(text), "Settings - 사이트 설정")

        json_records = json.dumps(
            {
                "elements": [
                    {"ref": "r9", "role": "button", "name": "Delete", "bounds": [1, 2, 3, 4]},
                    {"ref": "r10", "role": "edit", "name": "", "isPassword": True},
                ]
            }
        )
        els2 = parse_ax_elements(json_records)
        self.assertEqual(len(els2), 2)
        self.assertTrue(els2[1].is_password)
        self.assertEqual(els2[0].rect, (1, 2, 3, 4))
        self.assertEqual(parse_ax_elements(""), [])
        self.assertEqual(parse_ax_elements("garbage text without refs"), [])

        from aki_agent.pilot_loop import is_sensitive_element

        self.assertTrue(is_sensitive_element(by_ref["r40"])[0])
        self.assertFalse(is_sensitive_element(by_ref["r15"])[0])

    def test_skydive_driver_observe_and_act_roundtrip(self) -> None:
        from aki_agent.pilot_loop import SkydivePilotDriver
        from aki_agent.skydive import SkydiveClient, SkydiveConfig

        server = _MockSkydiveTransport()
        client = SkydiveClient(
            SkydiveConfig(approval_mode="direct", screenshot_dir="outputs/skydive", retry_delay_sec=0.0),
            base_dir=PKG_ROOT,
            transport=server,
            token_reader=lambda: "TEST-TOKEN-12345678",
            sleep_fn=lambda _s: None,
        )
        driver = SkydivePilotDriver(client)
        screen = driver.observe()
        self.assertEqual(screen.verified, True)
        self.assertEqual(screen.title, "Settings - 사이트 설정")
        names = [e.name for e in screen.elements]
        self.assertIn("Search settings", names)
        self.assertIn("Save", names)
        self.assertTrue(screen.has_sensitive_field)

        save_el = [e for e in screen.elements if e.name == "Save"][0]
        driver.click_element(save_el)
        act_calls = [args for name, args in server.calls if name == "AX" and args.get("mode") == "act"]
        self.assertEqual(act_calls[-1]["actions"], [{"type": "click", "ref": "r20"}])

        search_el = [e for e in screen.elements if e.name == "Search settings"][0]
        driver.type_text("camera", search_el)
        act_calls = [args for name, args in server.calls if name == "AX" and args.get("mode") == "act"]
        self.assertEqual(
            act_calls[-1]["actions"],
            [{"type": "click", "ref": "r15"}, {"type": "type", "text": "camera"}],
        )

        driver.press_keys(["CTRL", "C"])
        kb = [args for name, args in server.calls if name == "keyboard"]
        self.assertEqual(kb[-1]["action"], "keypress")
        self.assertEqual(kb[-1]["keys"], ["CTRL", "C"])

        driver.scroll(100, 200, 0, 3)
        mouse = [args for name, args in server.calls if name == "mouse"]
        self.assertEqual(mouse[-1]["action"], "scroll")
        self.assertEqual((mouse[-1]["x"], mouse[-1]["y"]), (100, 200))
        self.assertEqual(mouse[-1]["scroll_y"], 3)

    def test_skydive_driver_without_client_falls_back_safely(self) -> None:
        from aki_agent.appearance_bridge import AppearanceBridge
        from aki_agent.pilot_loop import SkydivePilotDriver

        bridge = AppearanceBridge()
        events: list[dict] = []
        bridge.subscribe(lambda m: events.append(dict(m)))
        driver = SkydivePilotDriver(None)
        engine = _engine(driver, bridge=bridge)
        res = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.stop_reason, "skydive_unavailable")
        self.assertIn("스카이다이브", res.message)
        self.assertEqual(events[0]["base"], "working")
        self.assertEqual(events[-1]["base"], "idle")
        self.assertEqual(engine.state, "stopped")

        # 엔진 드라이버 자체가 없어도 크래시 없이 같은 폴백
        res_none = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(res_none.status, "failed")
        self.assertEqual(res_none.stop_reason, "skydive_unavailable")

        engine_no_driver = _engine(None, bridge=None)
        res_none2 = engine_no_driver.run([{"action": "click", "target": "저장"}])
        self.assertEqual(res_none2.stop_reason, "skydive_unavailable")

    def test_skydive_client_connection_refused_maps_to_unavailable(self) -> None:
        from aki_agent.pilot_loop import SkydivePilotDriver
        from aki_agent.skydive import SkydiveClient, SkydiveConfig

        def refused(url, headers, body, timeout):
            raise ConnectionRefusedError("refused")

        client = SkydiveClient(
            SkydiveConfig(endpoint="http://127.0.0.1:8766/mcp", retry_delay_sec=0.0, retry_attempts=1),
            base_dir=PKG_ROOT,
            transport=refused,
            token_reader=lambda: "TEST-TOKEN-12345678",
            sleep_fn=lambda _s: None,
        )
        engine = _engine(SkydivePilotDriver(client))
        res = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.stop_reason, "skydive_unavailable")
        self.assertIn("스카이다이브", res.message)

    def test_skydive_driver_disabled_by_config(self) -> None:
        from aki_agent.pilot_loop import SkydivePilotDriver

        engine = _engine(SkydivePilotDriver(object(), enabled=False))
        res = engine.run([{"action": "click", "target": "저장"}])
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.stop_reason, "skydive_unavailable")
        self.assertIn("꺼져", res.message)

    def test_optional_adapters_graceful_on_non_windows(self) -> None:
        from aki_agent.pilot_adapters import (
            NullOcrAdapter,
            NullUiaAdapter,
            OcrHit,
            WindowsOcrAdapter,
            WindowsUiaAdapter,
            element_name_search,
            get_default_adapters,
        )
        from aki_agent.pilot_loop import _elements_from_ocr_hits

        self.assertFalse(NullOcrAdapter().available())
        self.assertEqual(NullOcrAdapter().recognize("x.png"), [])
        self.assertFalse(NullUiaAdapter().available())
        self.assertEqual(NullUiaAdapter().list_elements(), [])
        ocr = WindowsOcrAdapter(enabled=True)
        uia = WindowsUiaAdapter(enabled=True)
        if sys.platform != "win32":
            self.assertFalse(ocr.available())
            self.assertEqual(ocr.recognize("/no/such/image.png"), [])
            self.assertFalse(uia.available())
            self.assertEqual(uia.list_elements(), [])
            a, b = get_default_adapters()
            self.assertIsInstance(a, NullUiaAdapter)
            self.assertIsInstance(b, NullOcrAdapter)
        # 비활성 어댑터는 Windows 여부와 무관하게 항상 비활성
        self.assertFalse(WindowsOcrAdapter(enabled=False).available())
        self.assertFalse(WindowsUiaAdapter(enabled=False).available())

        # OCR 결과 → PilotElement (민감 라벨은 is_password로 표시)
        els = _elements_from_ocr_hits([OcrHit("Search"), OcrHit("비밀번호")])
        self.assertEqual([e.name for e in els], ["Search", "비밀번호"])
        self.assertFalse(els[0].is_password)
        self.assertTrue(els[1].is_password)

        # 이름 검색 순서: 정확 → 접두 → 부분
        els2 = [_el("1", "button", "저장하기"), _el("2", "button", "저장"), _el("3", "button", "임시 저장")]
        found = element_name_search(els2, "저장")
        self.assertEqual([e.ref for e in found], ["2", "1", "3"])

    def test_engine_uses_ocr_elements_when_ax_empty(self) -> None:
        from aki_agent.pilot_adapters import OcrHit
        from aki_agent.pilot_loop import SkydivePilotDriver

        class EmptyServer(_MockSkydiveTransport):
            def __init__(self):
                super().__init__()
                self.tree_text = 'window: "Scan" [ref=w1]\n'

        class FakeOcr:
            def available(self):
                return True

            def recognize(self, path):
                return [OcrHit("비밀번호")]

        class FakeClient:
            def ax(self, mode, **kwargs):
                class R:
                    is_error = False

                    def text(self):
                        return 'window: "Scan" [ref=w1]\n'

                return R()

            def last_frame(self):
                class F:
                    monitor = 1
                    native_width = 100
                    native_height = 100
                    focus = {"title": "Scan", "process": "scan.exe"}
                    image_path = "fake.png"

                return F()

        driver = SkydivePilotDriver(FakeClient(), ocr_adapter=FakeOcr())
        screen = driver.observe()
        self.assertEqual(len(screen.elements), 1)
        self.assertTrue(screen.elements[0].is_password)
        self.assertTrue(screen.has_sensitive_field)
        engine = _engine(driver)
        res = engine.run([{"action": "type", "text": "1234"}])
        self.assertEqual(res.status, "blocked")
        self.assertEqual(res.stop_reason, "sensitive_field")


# ---------------------------------------------------------------------------
# 7. 원격 우체통 pilot.status · HUD · TrayController
# ---------------------------------------------------------------------------


class TestPilotRemoteStatus(unittest.TestCase):
    def _watcher(self, root: Path, **kwargs):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher({"enabled": True, "remote_jobs_dir": str(root / "jobs")}, base_dir=root, **kwargs)

    def test_whitelist_and_readonly_snapshot(self) -> None:
        from aki_agent.job_watcher import ALLOWED_ACTIONS
        import aki_agent

        self.assertIn("pilot.status", ALLOWED_ACTIONS)
        self.assertEqual(len(ALLOWED_ACTIONS), 17)
        snap = {
            "state": "approval_pending",
            "state_label": "승인 대기",
            "running": False,
            "approval_pending": True,
            "steps_executed": 2,
            "steps_attempted": 3,
            "max_steps": 8,
            "idle_timeout_sec": 300.0,
            "last_stop_reason": "approval_required",
            "last_message": "승인 대기 중",
            "approval_id": "abc123",
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root, pilot_status_provider=lambda: snap)
            res = watcher.execute_job_dict(
                {"request_id": "pilot-status-1", "action": "pilot.status", "payload": {"state": "hacked"}}
            )
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["readonly"])
            self.assertTrue(out["available"])
            self.assertEqual(out["action"], "pilot.status")
            self.assertEqual(out["state"], "approval_pending")
            self.assertEqual(out["state_label"], "승인 대기")
            self.assertTrue(out["approval_pending"])
            self.assertEqual(out["steps_executed"], 2)
            self.assertEqual(out["max_steps"], 8)
            self.assertEqual(out["approval_id"], "abc123")
            self.assertEqual(out["version"], aki_agent.__version__)
            self.assertIn("timestamp", out)

    def test_without_provider_or_with_error_is_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root)
            res = watcher.execute_job_dict({"request_id": "pilot-status-2", "action": "pilot.status"})
            self.assertEqual(res.status, "done")
            self.assertFalse(res.result["available"])
            self.assertEqual(res.result["state"], "idle")
            self.assertIn("detail", res.result)

            def boom():
                raise RuntimeError("pilot boom")

            watcher2 = self._watcher(root, pilot_status_provider=boom)
            res2 = watcher2.execute_job_dict(
                {"request_id": "pilot-status-3", "action": "pilot.status"}
            )
            self.assertEqual(res2.status, "done")
            self.assertFalse(res2.result["available"])
            self.assertIn("pilot boom", res2.result["last_error"])

    def test_existing_security_guard_still_rejects_forbidden_payload(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root, pilot_status_provider=lambda: {"state": "idle"})
            res = watcher.execute_job_dict(
                {
                    "request_id": "pilot-forbidden",
                    "action": "pilot.status",
                    "payload": {"cmd": "powershell whoami"},
                }
            )
            self.assertEqual(res.status, "failed")
            self.assertIn("forbidden", res.error_code or "")


class TestPilotHudAndTray(unittest.TestCase):
    def test_hud_panel_pilot_status_rows(self) -> None:
        from aki_agent.hud_window import PANEL_LABELS, build_panel_rows, build_pilot_status_text

        self.assertIn("Pilot", PANEL_LABELS)
        base_snap = {
            "stats": {"cpu_percent": 10.0},
            "wake": {"state": "running"},
            "voice_id": {"enabled": False},
        }
        # pilot 키가 없으면 기본 '대기'
        d0 = dict(build_panel_rows(base_snap))
        self.assertEqual(d0["Pilot"], "대기")
        self.assertEqual(build_pilot_status_text(None), "대기")

        states = {
            "idle": "대기",
            "running": "실행 중",
            "approval_pending": "승인 대기",
            "stopped": "중단됨",
        }
        for state, label in states.items():
            snap = dict(base_snap, pilot={"state": state, "state_label": label, "steps_executed": 2, "max_steps": 8})
            d = dict(build_panel_rows(snap))
            self.assertIn(label, d["Pilot"], state)
        # 실행 중에는 스텝 수 표시
        d_run = dict(build_panel_rows(dict(base_snap, pilot={"state": "running", "steps_executed": 3, "max_steps": 8})))
        self.assertEqual(d_run["Pilot"], "실행 중 (3/8)")
        # 중단 사유 표시
        d_stop = dict(
            build_panel_rows(dict(base_snap, pilot={"state": "stopped", "last_stop_reason": "kill_switch_esc"}))
        )
        self.assertIn("중단됨", d_stop["Pilot"])
        self.assertIn("kill_switch_esc", d_stop["Pilot"])
        # 깨진 값에도 크래시 없음
        for bad in (None, {}, {"pilot": "x"}, {"pilot": {"state": "constructor"}}):
            rows = build_panel_rows(bad)
            self.assertEqual(len(rows), len(PANEL_LABELS))
            self.assertEqual(dict(rows)["Pilot"], "대기")

    def test_hud_module_source_voice_only(self) -> None:
        src = _strip_module_docstring((PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8"))
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser"):
            self.assertNotIn(banned, src, banned)
        self.assertIn("QPushButton", src)
        self.assertIn("긴급 정지", src)

    def test_tray_controller_pilot_snapshot_and_emergency_stop(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.pilot_loop import PilotConfig, PilotEngine
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)

            # 기본 컨트롤러에도 PilotEngine이 만들어지고 idle 스냅샷을 돌려준다
            ctrl = TrayController(base_dir=root, cfg=cfg)
            self.assertIsNotNone(ctrl.pilot_engine)
            snap = ctrl.pilot_status_snapshot()
            self.assertEqual(snap["state"], "idle")
            self.assertEqual(snap["state_label"], "대기")
            hud_snap = ctrl.hud_snapshot()
            self.assertIn("pilot", hud_snap)
            self.assertEqual(hud_snap["pilot"]["state"], "idle")

            # 주입한 엔진으로 긴급 정지·상태 반영 확인
            class SpyEngine(PilotEngine):
                def __init__(self):
                    super().__init__(FakeDriver([_el("r1", "button", "저장")]), config=PilotConfig())
                    self.stop_calls: list[str] = []

                def emergency_stop(self, reason: str = "manual_stop"):
                    self.stop_calls.append(reason)
                    return super().emergency_stop(reason)

            spy = SpyEngine()
            ctrl2 = TrayController(base_dir=root, cfg=cfg, pilot_engine=spy)
            out = ctrl2.emergency_stop_pilot("manual_stop")
            self.assertEqual(spy.stop_calls, ["manual_stop"])
            self.assertEqual(out["state"], "stopped")
            self.assertEqual(out["state_label"], "중단됨")
            self.assertEqual(ctrl2.pilot_status_snapshot()["state"], "stopped")

    def test_tray_source_menu_and_wiring_tokens(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for token in (
            "pilot_status_provider=self.pilot_status_snapshot",
            "def pilot_status_snapshot",
            "def emergency_stop_pilot",
            "def _build_pilot_engine",
            "menu.addAction(act_pilot_state)",
            "menu.addAction(act_pilot_stop)",
            "act_pilot_stop.triggered.connect(_on_pilot_stop)",
            "on_emergency_stop=lambda: controller.emergency_stop_pilot(\"manual_stop\")",
        ):
            self.assertIn(token, src, token)


class TestHudWindowPilotQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")

    def test_hud_stop_button_and_pilot_row_without_text_inputs(self) -> None:
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit

        from aki_agent.hud_window import PANEL_LABELS, create_hud_window

        clicks: list[int] = []
        snap = {
            "stats": {"cpu_percent": 5.0},
            "wake": {"state": "running", "device": "Mic"},
            "voice_id": {"enabled": False},
            "pilot": {"state": "running", "state_label": "실행 중", "steps_executed": 2, "max_steps": 8},
        }
        win = create_hud_window(lambda: snap, refresh_ms=300, on_emergency_stop=lambda: clicks.append(1))
        try:
            self.assertEqual(len(win.value_labels), len(PANEL_LABELS))
            self.assertIn("Pilot", win.value_labels)
            self.assertEqual(win.findChildren(QLineEdit), [])
            self.assertEqual(win.findChildren(QTextEdit), [])
            self.assertEqual(win.findChildren(QPlainTextEdit), [])
            self.assertIn("긴급 정지", win.stop_button.text())
            win.apply_snapshot(snap)
            self.assertEqual(win.value_labels["Pilot"].text(), "실행 중 (2/8)")
            win.stop_button.click()
            self.app.processEvents()
            self.assertEqual(clicks, [1])

            snap2 = dict(snap, pilot={"state": "approval_pending", "state_label": "승인 대기"})
            win.apply_snapshot(snap2)
            self.assertEqual(win.value_labels["Pilot"].text(), "승인 대기")
            snap3 = dict(snap, pilot={"state": "stopped", "state_label": "중단됨", "last_stop_reason": "max_steps"})
            win.apply_snapshot(snap3)
            self.assertIn("중단됨", win.value_labels["Pilot"].text())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_hud_stop_button_without_callback_is_safe(self) -> None:
        from aki_agent.hud_window import create_hud_window

        win = create_hud_window(None)
        try:
            self.assertIsNone(win.trigger_emergency_stop())
            win.stop_button.click()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
