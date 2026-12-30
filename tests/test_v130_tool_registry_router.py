"""aki-agent v1.3.0 테스트 — 도구 레지스트리·위험 정책 + 즉답 라우터 + 시스템 상태 + Ollama 모델 전환.

1. 버전/문서/예시 설정/스펙 계약(1.3.0) + v1.2.0 보이스 전용 회귀 없음
2. ToolRegistry + RiskPolicy: 정상 실행, 고위험/삭제/결제/외부연락 차단, 승인 큐, 비활성·미등록·타임아웃·예외
3. system_stats: psutil/nvidia-smi 정상, nvidia-smi 없음/시간초과/쓰레기 출력, psutil 없음 폴백, TTL 캐시
4. instant_router: 한국어/영어 시각·날짜·시스템 상태·모델 즉답, 오매칭 방지, 실패 시 None(LLM 폴백)
5. Brain.chat 연계: 즉답 시 LLM 미호출, 라우터 오류 시 LLM 폴백, 설정 없으면 기존 동작 유지
6. ollama_models: API/CLI 목록, VRAM 경고, 설정 보존 저장, 손상 JSON 방어
7. TrayController 원클릭 전환 + 트레이/설정 UI 소스 계약
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

PKG_ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))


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


class TestV130VersionAndDocs(unittest.TestCase):
    def test_version_example_config_spec_changelog_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.0")
        example = _example()
        self.assertEqual(example["version"], "1.18.0")
        # 즉답 라우터 설정(기본 ON) + 도구 비활성 목록
        self.assertTrue(example["brain"]["instant_router"]["enabled"])
        self.assertEqual(example["tools"]["disabled"], [])

        changelog = PKG_ROOT / "CHANGELOG_v1.3.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in ("ToolRegistry", "RiskPolicy", "즉답", "Ollama", "12GB VRAM", "보이스 전용"):
            self.assertIn(token, text, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        for module in (
            "aki_agent.tool_registry",
            "aki_agent.system_stats",
            "aki_agent.instant_router",
            "aki_agent.ollama_models",
        ):
            self.assertIn(module, spec_text)

    def test_readme_and_config_load_keep_voice_only_history(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.0", readme)
        self.assertIn("v1.2.0 핵심 변경 (보이스 전용 전환)", readme)
        self.assertIn("v1.2.0에서 `대화창 열기`도 제거", readme)

        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.18.0")
        self.assertTrue(cfg.brain["instant_router"]["enabled"])
        self.assertIn("disabled", cfg.tools)
        self.assertEqual(cfg.tools["disabled"], [])

    def test_old_config_without_new_sections_still_loads(self) -> None:
        """기존 v1.2.0 agent.json(instant_router/tools 없음)도 병합 로드로 그대로 호환된다."""
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.2.0", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.raw["user_custom"], "keep-me")
            self.assertIn("instant_router", cfg.brain)
            self.assertEqual(cfg.tools.get("disabled"), [])

    def test_voice_only_source_regression_guard(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        popup_src = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)
        self.assertNotIn("self.chat_btn", popup_src)
        self.assertNotIn("self.open_chat_clicked", popup_src)
        self.assertNotIn('QPushButton("대화창 열기")', popup_src)
        # v1.3.0에서 추가한 트레이 서브메뉴·설정 UI
        for token in (
            "🧠 Ollama 모델 전환",
            "ollama_menu",
            "switch_ollama_model",
            "cmb_ollama_pick",
            "lbl_ollama_warn",
            "needs_vram_warning",
        ):
            self.assertIn(token, tray_src, token)


class TestV130ToolRegistry(unittest.TestCase):
    def _registry(self, **kwargs):
        from aki_agent.tool_registry import ToolRegistry

        return ToolRegistry(**kwargs)

    def test_register_metadata_and_schema(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY

        reg = self._registry()
        calls: list[dict] = []
        spec = reg.register(
            name="echo.say",
            description="메아리처럼 되돌려줍니다(읽기 전용).",
            risk_level=RISK_READ_ONLY,
            handler=lambda **kw: calls.append(kw) or kw,
            timeout_s=3.0,
            tags=("demo",),
        )
        self.assertEqual(spec.name, "echo.say")
        self.assertEqual(spec.risk_level, "read_only")
        self.assertEqual(spec.timeout_s, 3.0)
        self.assertEqual(reg.names(), ["echo.say"])
        self.assertIs(reg.get("echo.say"), spec)
        schemas = reg.tool_schemas()
        self.assertEqual(schemas[0]["function"]["name"], "echo.say")
        self.assertEqual(schemas[0]["type"], "function")

    def test_decorator_registration(self) -> None:
        reg = self._registry()

        @reg.tool("math.add", description="두 수를 더합니다(읽기 전용).", risk_level="read_only")
        def _add(a: int, b: int) -> int:
            return a + b

        res = reg.invoke("math.add", {"a": 2, "b": 3})
        self.assertTrue(res.ok)
        self.assertEqual(res.output, 5)

    def test_invalid_registration_is_rejected(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY, ToolRegistryError, ToolSpec

        reg = self._registry()
        with self.assertRaises(ToolRegistryError):
            reg.register(name="", risk_level=RISK_READ_ONLY)
        with self.assertRaises(ToolRegistryError):
            reg.register(name="has space", risk_level=RISK_READ_ONLY)
        with self.assertRaises(ToolRegistryError):
            reg.register(name="bad.risk", risk_level="super_danger")
        with self.assertRaises(ToolRegistryError):
            reg.register(name="bad.timeout", risk_level=RISK_READ_ONLY, timeout_s=0)
        with self.assertRaises(ToolRegistryError):
            reg.register(name="bad.handler", risk_level=RISK_READ_ONLY, handler="not-callable")  # type: ignore[arg-type]
        reg.register(ToolSpec(name="dup.tool", risk_level=RISK_READ_ONLY, handler=lambda: 1))
        with self.assertRaises(ToolRegistryError):
            reg.register(ToolSpec(name="dup.tool", risk_level=RISK_READ_ONLY, handler=lambda: 2))
        # replace=True면 교체 허용
        reg.register(ToolSpec(name="dup.tool", risk_level=RISK_READ_ONLY, handler=lambda: 2), replace=True)
        self.assertEqual(reg.invoke("dup.tool").output, 2)

    def test_read_only_tool_executes_with_kwargs(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY

        reg = self._registry()
        seen: list[dict] = []

        def _handler(**kwargs):
            seen.append(kwargs)
            return {"ok": True, **kwargs}

        reg.register(name="demo.read", description="읽기 전용 데모", risk_level=RISK_READ_ONLY, handler=_handler)
        res = reg.invoke("demo.read", {"path": "a.txt"})
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "executed")
        self.assertEqual(res.output, {"ok": True, "path": "a.txt"})
        self.assertEqual(seen, [{"path": "a.txt"}])
        self.assertFalse(res.approval_required)
        self.assertGreaterEqual(res.elapsed_ms, 0.0)

    def test_local_write_allowed_or_requires_approval_by_policy(self) -> None:
        from aki_agent.tool_registry import RISK_LOCAL_WRITE, RiskPolicy, ToolRegistry

        calls: list[str] = []
        reg = self._registry()
        reg.register(
            name="notes.append",
            description="메모를 저장합니다(로컬 쓰기).",
            risk_level=RISK_LOCAL_WRITE,
            handler=lambda text: calls.append(text) or "saved",
        )
        res = reg.invoke("notes.append", {"text": "hi"})
        self.assertTrue(res.ok)
        self.assertEqual(calls, ["hi"])

        strict = ToolRegistry(policy=RiskPolicy(allow_local_write=False))
        strict.register(
            name="notes.append",
            description="메모를 저장합니다(로컬 쓰기).",
            risk_level=RISK_LOCAL_WRITE,
            handler=lambda text: calls.append(text) or "saved",
        )
        res2 = strict.invoke("notes.append", {"text": "blocked"})
        self.assertFalse(res2.ok)
        self.assertEqual(res2.status, "approval_required")
        self.assertTrue(res2.approval_required)
        self.assertEqual(calls, ["hi"])  # 승인 없이 실행되지 않음

    def test_high_risk_tool_never_auto_executes_without_or_with_queue(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.tool_registry import RISK_HIGH_RISK

        called: list[dict] = []
        reg = self._registry()
        reg.register(
            name="mail.send",
            description="메일을 보냅니다.",
            risk_level=RISK_HIGH_RISK,
            handler=lambda **kw: called.append(kw) or "sent",
        )
        # 승인 큐 없이 호출 → 승인 필요 플래그만 반환, 실행 안 함
        res = reg.invoke("mail.send", {"to": "a@b.c", "body": "hi"})
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "approval_required")
        self.assertTrue(res.approval_required)
        self.assertEqual(res.approval_id, "")
        self.assertEqual(called, [])
        self.assertIn("승인", res.error)

        # 승인 큐와 함께 호출 → 대기 항목 생성, 여전히 실행 안 함
        with tempfile.TemporaryDirectory() as td:
            queue = ApprovalQueue(Path(td) / "pending_actions.json")
            res2 = reg.invoke("mail.send", {"to": "a@b.c"}, approval_queue=queue)
            self.assertFalse(res2.ok)
            self.assertTrue(res2.approval_required)
            self.assertEqual(called, [])
            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_id, res2.approval_id)
            self.assertEqual(pending[0].action_type, "tool_call")
            self.assertEqual(pending[0].payload["tool"], "mail.send")
            self.assertEqual(pending[0].payload["args"], {"to": "a@b.c"})
            self.assertEqual(pending[0].payload["risk_level"], "high_risk")

            # 승인 후 run_approved로만 실행된다
            queue.approve(res2.approval_id, "yes")
            approved_res = reg.run_approved("mail.send", {"to": "a@b.c"}, approval_id=res2.approval_id)
            self.assertTrue(approved_res.ok)
            self.assertEqual(called, [{"to": "a@b.c"}])

    def test_restricted_patterns_escalate_even_if_mislabeled_read_only(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY

        reg = self._registry()
        cases = [
            ("mail.send", "메일 발송 도구"),
            ("send.email", "이메일을 보냅니다"),
            ("file.delete", "파일을 삭제합니다"),
            ("remove.item", "항목을 지우는 도구"),
            ("payment.pay", "결제를 진행합니다"),
            ("order.buy", "구매 주문"),
            ("system.shutdown", "PC 종료"),
            ("comment.reply", "댓글 답글 등록"),
            ("drive.upload", "파일 업로드"),
        ]
        for name, desc in cases:
            called: list[int] = []
            reg.register(name=name, description=desc, risk_level=RISK_READ_ONLY, handler=lambda: called.append(1))
            res = reg.invoke(name)
            self.assertEqual(res.status, "approval_required", f"{name} ({desc})")
            self.assertTrue(res.approval_required, name)
            self.assertEqual(called, [], f"{name} must not execute")

        # 안전한 읽기 도구는 승격되지 않는다(false positive 방지)
        reg.register(name="mail.read", description="최근 메일을 읽습니다(읽기 전용).", risk_level=RISK_READ_ONLY, handler=lambda: "ok")
        ok_res = reg.invoke("mail.read")
        self.assertTrue(ok_res.ok, ok_res.error)
        self.assertEqual(ok_res.status, "executed")

    def test_unknown_risk_level_and_requires_approval_flag(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY, RiskPolicy, ToolSpec

        spec = ToolSpec(name="weird.tool", risk_level="mystery", handler=lambda: "x")
        decision = RiskPolicy().evaluate(spec)
        self.assertTrue(decision.approval_required)
        self.assertEqual(decision.risk_level, "high_risk")
        self.assertEqual(decision.matched_rule, "unknown_risk_level")

        reg = self._registry()
        reg.register(
            name="manual.tool",
            description="수동 승인 도구",
            risk_level=RISK_READ_ONLY,
            requires_approval=True,
            handler=lambda: "x",
        )
        res = reg.invoke("manual.tool")
        self.assertEqual(res.status, "approval_required")

    def test_disabled_unknown_invalid_args_and_handler_errors(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY

        called: list[str] = []
        reg = self._registry(disabled=["demo.off"])
        reg.register(name="demo.off", description="꺼진 도구", risk_level=RISK_READ_ONLY, handler=lambda: called.append("off"))
        self.assertTrue(reg.is_disabled("demo.off"))
        off = reg.invoke("demo.off")
        self.assertFalse(off.ok)
        self.assertEqual(off.status, "disabled")
        self.assertEqual(called, [])

        unknown = reg.invoke("does.not.exist")
        self.assertEqual(unknown.status, "not_found")

        reg.register(name="demo.read", description="읽기", risk_level=RISK_READ_ONLY, handler=lambda **kw: kw)
        bad_args = reg.invoke("demo.read", ["not", "a", "dict"])  # type: ignore[arg-type]
        self.assertEqual(bad_args.status, "error")

        def _boom(**kwargs):
            raise RuntimeError("handler exploded")

        reg.register(name="demo.boom", description="오류 도구", risk_level=RISK_READ_ONLY, handler=_boom)
        err = reg.invoke("demo.boom")
        self.assertFalse(err.ok)
        self.assertEqual(err.status, "error")
        self.assertIn("handler exploded", err.error)

        reg.register(name="demo.nohandler", description="핸들러 없음", risk_level=RISK_READ_ONLY)
        no_handler = reg.invoke("demo.nohandler")
        self.assertEqual(no_handler.status, "error")

        # 비활성 목록은 다시 설정할 수 있다
        reg.set_disabled([])
        self.assertFalse(reg.is_disabled("demo.off"))
        self.assertTrue(reg.invoke("demo.off").ok)
        self.assertEqual(called, ["off"])

    def test_timeout_returns_quickly_without_crashing(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY

        reg = self._registry()
        reg.register(
            name="demo.slow",
            description="느린 도구",
            risk_level=RISK_READ_ONLY,
            handler=lambda: time.sleep(0.5) or "late",
            timeout_s=0.05,
        )
        started = time.perf_counter()
        res = reg.invoke("demo.slow")
        elapsed = time.perf_counter() - started
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "timeout")
        self.assertLess(elapsed, 0.4)

    def test_default_registry_builtin_tools_and_config_disabled(self) -> None:
        from aki_agent.tool_registry import build_default_tool_registry, build_default_tool_registry_from_config

        class _Stats:
            def get(self, **kwargs):
                return {"cpu_percent": 10.0}

        switched: list[str] = []
        reg = build_default_tool_registry(
            stats_provider=_Stats(),
            now_handler=lambda: {"korean": "지금"},
            ollama_lister=lambda: ["qwen2.5:7b"],
            switch_model=lambda model: switched.append(model) or {"ok": True, "model": model},
        )
        self.assertEqual(
            reg.names(),
            ["time.now", "system.stats", "ollama.list_models", "ollama.switch_model"],
        )
        self.assertTrue(reg.invoke("time.now").ok)
        self.assertEqual(reg.invoke("system.stats").output["cpu_percent"], 10.0)
        self.assertEqual(reg.invoke("ollama.list_models").output, ["qwen2.5:7b"])
        sw = reg.invoke("ollama.switch_model", {"model": "qwen2.5:14b-instruct-q4_K_M"})
        self.assertTrue(sw.ok, sw.error)
        self.assertEqual(switched, ["qwen2.5:14b-instruct-q4_K_M"])

        configured = build_default_tool_registry_from_config(
            {"tools": {"disabled": ["time.now", "ollama.list_models"]}},
            stats_provider=_Stats(),
            ollama_lister=lambda: [],
            switch_model=lambda model: model,
        )
        self.assertTrue(configured.is_disabled("time.now"))
        self.assertTrue(configured.is_disabled("ollama.list_models"))
        self.assertEqual(configured.invoke("time.now").status, "disabled")
        self.assertEqual([s["function"]["name"] for s in configured.tool_schemas()], ["system.stats", "ollama.switch_model"])

        # 기본 time.now는 실제 현재 시각을 반환한다
        real = build_default_tool_registry()
        now_res = real.invoke("time.now")
        self.assertTrue(now_res.ok)
        self.assertIn("년", now_res.output["korean"])


class TestV130SystemStats(unittest.TestCase):
    class _VM:
        total = 16 * 1024 ** 3
        used = 6 * 1024 ** 3
        percent = 37.5

    class _FakePsutil:
        @staticmethod
        def cpu_percent(interval=None):
            return 12.5

        @staticmethod
        def virtual_memory():
            return TestV130SystemStats._VM()

    def test_psutil_and_nvidia_smi_normal_path(self) -> None:
        from aki_agent.system_stats import collect_system_stats, format_stats_ko

        stats = collect_system_stats(
            psutil_mod=self._FakePsutil,
            nvidia_smi_runner=lambda t: "NVIDIA GeForce RTX 3060, 12288, 8293, 3816\n",
        )
        self.assertTrue(stats["psutil_available"])
        self.assertEqual(stats["cpu_percent"], 12.5)
        self.assertEqual(stats["cpu_source"], "psutil")
        self.assertEqual(stats["ram_total_gb"], 16.0)
        self.assertEqual(stats["ram_used_gb"], 6.0)
        self.assertEqual(stats["ram_percent"], 37.5)
        self.assertEqual(stats["gpu"]["name"], "NVIDIA GeForce RTX 3060")
        self.assertEqual(stats["gpu"]["vram_total_mb"], 12288.0)
        self.assertEqual(stats["gpu"]["vram_free_mb"], 3816.0)
        self.assertEqual(stats["gpu_error"], "")

        text = format_stats_ko(stats)
        self.assertIn("CPU 12%", text)
        self.assertIn("RAM 6.0GB / 16.0GB (38%)", text)
        self.assertIn("NVIDIA GeForce RTX 3060", text)
        self.assertIn("VRAM 8.1GB / 12.0GB", text)
        self.assertIn("여유 3.7GB", text)

        self.assertIn("CPU 사용량은 12%", format_stats_ko(stats, want_cpu=True, want_ram=False, want_gpu=False))
        self.assertIn("RAM은 6.0GB / 16.0GB", format_stats_ko(stats, want_cpu=False, want_ram=True, want_gpu=False))
        gpu_only = format_stats_ko(stats, want_cpu=False, want_ram=False, want_gpu=True)
        self.assertIn("GPU는 NVIDIA GeForce RTX 3060", gpu_only)

    def test_nvidia_smi_missing_timeout_and_garbage_are_safe(self) -> None:
        from aki_agent.system_stats import collect_system_stats, format_stats_ko

        def _missing(_t):
            raise FileNotFoundError("nvidia-smi")

        def _timeout(_t):
            raise subprocess.TimeoutExpired(cmd="nvidia-smi", timeout=1)

        def _garbage(_t):
            return "not,a,valid\nrow\n???"

        for runner, expected in (
            (_missing, "nvidia-smi"),
            (_timeout, "시간 초과"),
            (_garbage, "해석하지 못했습니다"),
        ):
            stats = collect_system_stats(psutil_mod=self._FakePsutil, nvidia_smi_runner=runner)
            self.assertIsNone(stats["gpu"])
            self.assertEqual(stats["gpus"], [])
            self.assertIn(expected, stats["gpu_error"])
            # CPU/RAM은 정상 유지
            self.assertEqual(stats["cpu_percent"], 12.5)
            self.assertEqual(stats["ram_total_gb"], 16.0)
            text = format_stats_ko(stats, want_cpu=False, want_ram=False, want_gpu=True)
            self.assertIn("GPU 정보를 읽을 수 없어요", text)

    def test_psutil_missing_uses_stdlib_fallback(self) -> None:
        from aki_agent.system_stats import collect_system_stats, parse_meminfo

        with tempfile.TemporaryDirectory() as td:
            meminfo = Path(td) / "meminfo"
            meminfo.write_text(
                "MemTotal:       16777216 kB\nMemFree:         1048576 kB\nMemAvailable:   12582912 kB\n",
                encoding="utf-8",
            )
            total, used = parse_meminfo(meminfo.read_text(encoding="utf-8"))
            self.assertEqual(round(total / 1024 ** 3, 1), 16.0)
            self.assertEqual(round(used / 1024 ** 3, 1), 4.0)

            stats = collect_system_stats(
                psutil_mod=None,
                nvidia_smi_runner=lambda t: "NVIDIA GeForce RTX 3060, 12288, 8293, 3816\n",
                meminfo_path=meminfo,
            )
            self.assertFalse(stats["psutil_available"])
            # psutil 없이도 CPU는 loadavg 추정치 또는 None(예외 없음), RAM은 /proc/meminfo 폴백
            self.assertTrue(stats["cpu_percent"] is None or isinstance(stats["cpu_percent"], float))
            self.assertIn(stats["cpu_source"], ("loadavg", "unavailable"))
            self.assertEqual(stats["ram_total_gb"], 16.0)
            self.assertEqual(stats["ram_used_gb"], 4.0)
            self.assertEqual(stats["ram_percent"], 25.0)
            self.assertEqual(stats["ram_source"], "proc_meminfo")

        # MemAvailable이 없는 오래된 meminfo도 MemFree+Buffers+Cached로 계산
        total2, used2 = parse_meminfo("MemTotal: 1000 kB\nMemFree: 200 kB\nBuffers: 100 kB\nCached: 100 kB\n")
        self.assertEqual(total2, 1000 * 1024)
        self.assertEqual(used2, 600 * 1024)
        self.assertEqual(parse_meminfo(""), (0.0, 0.0))

    def test_stats_provider_ttl_cache_and_partial_request_reuse(self) -> None:
        from aki_agent.system_stats import SystemStatsProvider

        clock = {"now": 100.0}
        calls: list[tuple] = []

        def collector(**kwargs):
            calls.append((kwargs["include_cpu"], kwargs["include_ram"], kwargs["include_gpu"]))
            return {"cpu_percent": 1.0, "ram_percent": 2.0, "gpu": None}

        provider = SystemStatsProvider(ttl_s=2.0, clock=lambda: clock["now"], collector=collector)
        first = provider.get(include_cpu=True, include_ram=True, include_gpu=True)
        second = provider.get(include_cpu=True, include_ram=True, include_gpu=True)
        self.assertIs(first, second)
        self.assertEqual(len(calls), 1)
        # 더 넓은 캐시가 부분 요청을 커버한다
        partial = provider.get(include_cpu=True, include_ram=False, include_gpu=False)
        self.assertEqual(len(calls), 1)
        self.assertEqual(partial["cpu_percent"], 1.0)
        # TTL 경과 후에는 다시 수집
        clock["now"] += 3.0
        provider.get(include_cpu=True, include_ram=True, include_gpu=True)
        self.assertEqual(len(calls), 2)
        # force=True도 재수집
        provider.get(include_cpu=True, include_ram=True, include_gpu=True, force=True)
        self.assertEqual(len(calls), 3)

    def test_stats_provider_default_collector_without_psutil_or_nvidia(self) -> None:
        from aki_agent.system_stats import SystemStatsProvider

        def _missing(_t):
            raise FileNotFoundError("no nvidia-smi")

        provider = SystemStatsProvider(psutil_mod=None, nvidia_smi_runner=_missing, timeout_s=0.2)
        stats = provider.get()
        self.assertFalse(stats["psutil_available"])
        self.assertIsNone(stats["gpu"])
        self.assertIn("nvidia-smi", stats["gpu_error"])


class TestV130InstantRouter(unittest.TestCase):
    NOW = datetime(2026, 12, 29, 21, 8, tzinfo=KST)
    STATS = {
        "cpu_percent": 12.0,
        "ram_total_gb": 15.9,
        "ram_used_gb": 5.8,
        "ram_percent": 36.0,
        "gpu": {
            "name": "NVIDIA GeForce RTX 3060",
            "vram_total_mb": 12288.0,
            "vram_used_mb": 8293.0,
            "vram_free_mb": 3816.0,
        },
        "gpu_error": "",
    }

    class _StatsProvider:
        def __init__(self, data=None, exc=None):
            self.data = data
            self.exc = exc
            self.requests: list[tuple] = []

        def get(self, *, include_cpu=True, include_ram=True, include_gpu=True, force=False):
            self.requests.append((include_cpu, include_ram, include_gpu))
            if self.exc is not None:
                raise self.exc
            return self.data if self.data is not None else TestV130InstantRouter.STATS

    def _router(self, *, stats=None, now=None, model="qwen2.5:7b", lister=None, clock=None):
        from aki_agent.instant_router import InstantRouter

        return InstantRouter(
            stats_provider=stats or self._StatsProvider(),
            now_provider=lambda: (now or self.NOW),
            model_provider=(model if callable(model) else (lambda: model)),
            ollama_lister=lister,
            clock=clock,
        )

    def test_korean_time_date_datetime(self) -> None:
        router = self._router()
        ans = router.route("지금 몇 시야?")
        self.assertIsNotNone(ans)
        self.assertEqual(ans.intent, "time")
        self.assertEqual(ans.text, "지금은 오후 9시 8분이에요.")

        ans2 = router.route("지금 몇 시지")
        self.assertEqual(ans2.intent, "time")
        self.assertIn("오후 9시 8분", ans2.text)

        midnight = datetime(2026, 12, 29, 0, 0, tzinfo=KST)
        r2 = self._router(now=midnight)
        ans3 = r2.route("현재 시각")
        self.assertEqual(ans3.intent, "time")
        self.assertIn("오전 12시 정각", ans3.text)

        ans4 = router.route("오늘 날짜")
        self.assertEqual(ans4.intent, "date")
        self.assertEqual(ans4.text, "오늘은 2026년 12월 29일 화요일이에요.")

        ans5 = router.route("오늘 무슨 요일이야?")
        self.assertEqual(ans5.intent, "date")
        self.assertIn("화요일", ans5.text)

        ans6 = router.route("지금 몇 시이고 오늘 무슨 요일?")
        self.assertEqual(ans6.intent, "datetime")
        self.assertIn("2026년 12월 29일 화요일", ans6.text)
        self.assertIn("오후 9시 8분", ans6.text)

    def test_english_time_date_and_model(self) -> None:
        router = self._router()
        t = router.route("what time is it?")
        self.assertEqual(t.intent, "time")
        self.assertIn("오후 9시 8분", t.text)
        d = router.route("what's the date today?")
        self.assertEqual(d.intent, "date")
        self.assertIn("2026년 12월 29일", d.text)
        m = router.route("which model are you using?")
        self.assertEqual(m.intent, "model")
        self.assertIn("qwen2.5:7b", m.text)

    def test_no_false_positive_routing(self) -> None:
        router = self._router()
        for text in (
            "몇 시간 걸려?",
            "내일 날씨 어때?",
            "노래 추천해줘",
            "오늘 일정 알려줘",
            "GPU가 뭐야?",
            "왜 CPU가 높아?",
            "CPU 상태 그리고 날씨도 알려줘",
            "메모리 카드 뭐 사야 돼?",
            "지금 몇 시인지 그리고 오늘 날씨도 알려줘",
            "가" * 120 + " CPU 사용량",
            "",
            "   ",
        ):
            self.assertIsNone(router.route(text), msg=text)

    def test_stats_targets_and_answers(self) -> None:
        stats = self._StatsProvider()
        router = self._router(stats=stats)

        ans = router.route("CPU 사용량 알려줘")
        self.assertEqual(ans.intent, "stats")
        self.assertIn("CPU 사용량은 12%", ans.text)
        self.assertEqual(stats.requests[-1], (True, False, False))

        ans_gpu = router.route("GPU 상태")
        self.assertEqual(ans_gpu.intent, "stats")
        self.assertIn("RTX 3060", ans_gpu.text)
        self.assertEqual(stats.requests[-1], (False, False, True))

        ans_vram = router.route("VRAM 남았어?")
        self.assertEqual(ans_vram.intent, "stats")
        self.assertIn("여유 3.7GB", ans_vram.text)
        self.assertEqual(stats.requests[-1], (False, False, True))

        ans_ram = router.route("램 얼마나 썼어?")
        self.assertEqual(ans_ram.intent, "stats")
        self.assertIn("5.8GB / 15.9GB", ans_ram.text)
        self.assertEqual(stats.requests[-1], (False, True, False))

        ans_all = router.route("시스템 상태")
        self.assertEqual(ans_all.intent, "stats")
        self.assertIn("CPU 12%", ans_all.text)
        self.assertIn("RTX 3060", ans_all.text)
        self.assertEqual(stats.requests[-1], (True, True, True))

        # GPU가 없는 환경: 솔직한 안내
        no_gpu = dict(self.STATS)
        no_gpu["gpu"] = None
        no_gpu["gpu_error"] = "nvidia-smi를 찾을 수 없습니다"
        r_no = self._router(stats=self._StatsProvider(data=no_gpu))
        ans_nogpu = r_no.route("GPU 상태")
        self.assertIn("GPU 정보를 읽을 수 없어요", ans_nogpu.text)
        self.assertIn("nvidia-smi", ans_nogpu.text)

    def test_stats_failure_falls_back_to_none(self) -> None:
        router = self._router(stats=self._StatsProvider(exc=RuntimeError("stats failed")))
        self.assertIsNone(router.route("CPU 사용량 알려줘"))

    def test_model_answers_and_14b_vram_warning(self) -> None:
        r7 = self._router(model="qwen2.5:7b")
        ans = r7.route("지금 무슨 모델 쓰고 있어?")
        self.assertEqual(ans.intent, "model")
        self.assertIn("qwen2.5:7b", ans.text)
        self.assertNotIn("12GB VRAM", ans.text)

        r14 = self._router(model="qwen2.5:14b-instruct-q4_K_M")
        ans14 = r14.route("모델 뭐 쓰고 있어")
        self.assertEqual(ans14.intent, "model")
        self.assertIn("qwen2.5:14b-instruct-q4_K_M", ans14.text)
        self.assertIn("12GB VRAM", ans14.text)
        self.assertIn("79 MiB", ans14.text)

        def _boom():
            raise RuntimeError("model provider failed")

        self.assertIsNone(self._router(model=_boom).route("지금 무슨 모델 쓰고 있어?"))

    def test_installed_models_list_and_failures(self) -> None:
        from aki_agent.ollama_models import OllamaModelInfo

        models = [
            OllamaModelInfo(name="qwen2.5:7b", size_text="4.7 GB"),
            OllamaModelInfo(name="qwen2.5:14b-instruct-q4_K_M", size_text="9.5 GB"),
        ]
        router = self._router(lister=lambda: (models, "ok"))
        ans = router.route("ollama에 설치된 모델 목록")
        self.assertEqual(ans.intent, "installed_models")
        self.assertIn("qwen2.5:7b", ans.text)
        self.assertIn("qwen2.5:14b-instruct-q4_K_M", ans.text)
        self.assertIn("2개", ans.text)

        r_empty = self._router(lister=lambda: ([], "Ollama 연결 실패"))
        self.assertIsNone(r_empty.route("설치된 모델 뭐 있어?"))

        def _raise():
            raise RuntimeError("lister boom")

        self.assertIsNone(self._router(lister=_raise).route("installed models"))
        # lister가 없으면 LLM 폴백
        self.assertIsNone(self._router(lister=None).route("설치된 모델 뭐 있어?"))

    def test_elapsed_recorded_with_clock_and_route_is_fast(self) -> None:
        ticks = deque([10.0, 10.05])
        router = self._router(clock=lambda: ticks.popleft())
        ans = router.route("지금 몇 시야?")
        self.assertAlmostEqual(ans.elapsed_ms, 50.0)

        # 실제 처리 시간도 0.1초 안쪽(정규식+고정 시각만 사용)
        real = self._router()
        started = time.perf_counter()
        ans2 = real.route("지금 몇 시야?")
        elapsed = time.perf_counter() - started
        self.assertIsNotNone(ans2)
        self.assertLess(elapsed, 0.1)


class TestV130BrainIntegration(unittest.TestCase):
    def _brain(self, cfg, *, http_post=None, instant_router=None, now_provider=None):
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        mem = LocalMemory(root / "memory", max_history=10, auto_summarize_after=99)
        tracker = DailyCostTracker(root / "usage.json", 0.5)
        if http_post is None:
            def http_post(url, **kwargs):
                raise AssertionError("즉답 경로에서는 LLM을 호출하면 안 됩니다")
        brain = Brain(
            cfg,
            {},
            mem,
            tracker,
            http_post=http_post,
            instant_router=instant_router,
            now_provider=now_provider,
        )
        return brain, mem

    def _cfg(self, **extra):
        cfg = {
            "ollama_host": "http://127.0.0.1:11434",
            "ollama_model": "qwen2.5:7b",
            "hybrid": {"enabled": False},
            "fallback_api": {"enabled": False},
            "instant_router": {"enabled": True},
        }
        cfg.update(extra)
        return cfg

    def test_instant_answer_skips_llm_and_records_memory(self) -> None:
        now = datetime(2026, 12, 29, 21, 8, tzinfo=KST)
        brain, mem = self._brain(self._cfg(), now_provider=lambda: now)
        reply = brain.chat("지금 몇 시야?")
        self.assertEqual(reply.provider, "instant")
        self.assertEqual(reply.model, "time")
        self.assertEqual(reply.routing_reason, "instant:time")
        self.assertIn("오후 9시 8분", reply.text)
        self.assertEqual(reply.estimated_cost_usd, 0.0)
        recent = mem.load_recent()
        self.assertEqual([m["role"] for m in recent], ["user", "assistant"])
        self.assertEqual(recent[0]["content"], "지금 몇 시야?")
        self.assertEqual(recent[1]["content"], reply.text)

    def test_instant_stats_uses_injected_router_without_llm(self) -> None:
        from aki_agent.instant_router import InstantRouter

        class _Stats:
            def get(self, **kwargs):
                return TestV130InstantRouter.STATS

        router = InstantRouter(stats_provider=_Stats(), now_provider=lambda: TestV130InstantRouter.NOW, model_provider=lambda: "qwen2.5:7b")
        brain, _mem = self._brain(self._cfg(), instant_router=router)
        reply = brain.chat("CPU 사용량 알려줘")
        self.assertEqual(reply.provider, "instant")
        self.assertEqual(reply.model, "stats")
        self.assertIn("CPU 사용량은 12%", reply.text)

    def test_router_error_falls_back_to_llm(self) -> None:
        from aki_agent.brain import BrainReply

        class _BrokenRouter:
            def route(self, text):
                raise RuntimeError("router exploded")

        calls: list[str] = []

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": "LLM 응답이에요"}}

        def _fake_post(url, **kwargs):
            calls.append(url)
            return _Resp()

        brain, mem = self._brain(self._cfg(), http_post=_fake_post, instant_router=_BrokenRouter())
        reply = brain.chat("지금 몇 시야?")
        self.assertEqual(reply.provider, "ollama")
        self.assertEqual(reply.text, "LLM 응답이에요")
        self.assertEqual(calls, ["http://127.0.0.1:11434/api/chat"])
        self.assertEqual(len(mem.load_recent()), 2)

    def test_router_returning_none_or_empty_falls_back_to_llm(self) -> None:
        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": "일반 응답"}}

        calls: list[str] = []

        def _fake_post(url, **kwargs):
            calls.append(url)
            return _Resp()

        class _NoneRouter:
            def route(self, text):
                return None

        brain, _ = self._brain(self._cfg(), http_post=_fake_post, instant_router=_NoneRouter())
        reply = brain.chat("자유로운 질문")
        self.assertEqual(reply.provider, "ollama")
        self.assertEqual(len(calls), 1)

        from aki_agent.instant_router import InstantAnswer

        class _EmptyRouter:
            def route(self, text):
                return InstantAnswer(text="  ", intent="time")

        brain2, _ = self._brain(self._cfg(), http_post=_fake_post, instant_router=_EmptyRouter())
        reply2 = brain2.chat("지금 몇 시야?")
        self.assertEqual(reply2.provider, "ollama")
        self.assertEqual(len(calls), 2)

    def test_config_without_instant_router_preserves_legacy_llm_flow(self) -> None:
        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": "지금은 오후 9시예요"}}

        calls: list[str] = []

        def _fake_post(url, **kwargs):
            calls.append(url)
            return _Resp()

        cfg = self._cfg()
        cfg.pop("instant_router")
        brain, _ = self._brain(cfg, http_post=_fake_post)
        reply = brain.chat("지금 몇 시지")
        self.assertEqual(reply.provider, "ollama")
        self.assertEqual(len(calls), 1)

        # enabled=false도 마찬가지로 LLM 흐름 유지
        cfg_off = self._cfg(instant_router={"enabled": False})
        brain2, _ = self._brain(cfg_off, http_post=_fake_post)
        reply2 = brain2.chat("지금 몇 시지")
        self.assertEqual(reply2.provider, "ollama")
        self.assertEqual(len(calls), 2)

    def test_chat_safe_wraps_instant_reply(self) -> None:
        now = datetime(2026, 12, 29, 21, 8, tzinfo=KST)
        brain, _ = self._brain(self._cfg(), now_provider=lambda: now)
        reply = brain.chat_safe("오늘 날짜")
        self.assertEqual(reply.provider, "instant")
        self.assertEqual(reply.model, "date")
        self.assertIn("2026년 12월 29일", reply.text)


class TestV130OllamaModels(unittest.TestCase):
    class _Resp:
        def __init__(self, data, status_code=200):
            self._data = data
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self._data

    def test_size_parsing_and_formatting(self) -> None:
        from aki_agent.ollama_models import format_size_text, parse_size_text

        self.assertEqual(parse_size_text("4.7 GB"), 4_700_000_000)
        self.assertEqual(parse_size_text("9.5GB"), 9_500_000_000)
        self.assertEqual(parse_size_text("512 MB"), 512_000_000)
        self.assertEqual(parse_size_text("bogus"), 0)
        self.assertEqual(parse_size_text(""), 0)
        self.assertEqual(format_size_text(4_700_000_000), "4.7 GB")
        self.assertEqual(format_size_text(0), "")

    def test_list_models_via_api(self) -> None:
        from aki_agent.ollama_models import list_ollama_models

        def fake_get(url, timeout=None):
            self.assertEqual(url, "http://127.0.0.1:11434/api/tags")
            return self._Resp(
                {
                    "models": [
                        {
                            "name": "qwen2.5:7b",
                            "size": 4_700_000_000,
                            "modified_at": "2026-12-27T12:00:00Z",
                            "details": {"parameter_size": "7.6B", "family": "qwen2"},
                        }
                    ]
                }
            )

        models, status = list_ollama_models(http_get=fake_get, timeout_s=0.5)
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0].name, "qwen2.5:7b")
        self.assertEqual(models[0].size_bytes, 4_700_000_000)
        self.assertEqual(models[0].size_text, "4.7 GB")
        self.assertEqual(models[0].parameter_size, "7.6B")
        self.assertEqual(models[0].source, "api")
        self.assertIn("1개", status)

    def test_list_models_api_empty(self) -> None:
        from aki_agent.ollama_models import list_ollama_models

        models, status = list_ollama_models(http_get=lambda url, timeout=None: self._Resp({"models": []}))
        self.assertEqual(models, [])
        self.assertIn("없습니다", status)

    def test_list_models_cli_fallback(self) -> None:
        from aki_agent.ollama_models import list_ollama_models

        def fail_get(url, timeout=None):
            raise ConnectionError("connection refused")

        cli_output = (
            "NAME          ID              SIZE      MODIFIED\n"
            "qwen2.5:7b    845dbda0ea48    4.7 GB    47 hours ago\n"
            "qwen2.5:14b-instruct-q4_K_M    7cdf5a0187d5    9.5 GB    5 minutes ago\n"
        )
        models, status = list_ollama_models(
            http_get=fail_get, cli_runner=lambda timeout_s: cli_output, timeout_s=0.5
        )
        self.assertEqual([m.name for m in models], ["qwen2.5:7b", "qwen2.5:14b-instruct-q4_K_M"])
        self.assertEqual([m.size_text for m in models], ["4.7 GB", "9.5 GB"])
        self.assertTrue(all(m.source == "cli" for m in models))
        self.assertIn("ollama list", status)

    def test_list_models_all_sources_fail_is_safe(self) -> None:
        from aki_agent.ollama_models import list_ollama_models

        def fail_get(url, timeout=None):
            raise ConnectionError("connection refused")

        def fail_cli(timeout_s):
            raise FileNotFoundError("ollama")

        models, status = list_ollama_models(http_get=fail_get, cli_runner=fail_cli, timeout_s=0.5)
        self.assertEqual(models, [])
        self.assertIn("읽지 못했어요", status)

    def test_vram_warning_thresholds_and_message(self) -> None:
        from aki_agent.ollama_models import OllamaModelInfo, needs_vram_warning, vram_warning_ko

        self.assertFalse(needs_vram_warning("qwen2.5:7b"))
        self.assertFalse(needs_vram_warning("llama3.1:8b"))
        self.assertFalse(needs_vram_warning("mistral:latest"))
        self.assertTrue(needs_vram_warning("qwen2.5:14b-instruct-q4_K_M"))
        self.assertTrue(needs_vram_warning("gemma2:27b"))
        self.assertTrue(needs_vram_warning({"name": "unknown-model", "size_bytes": 9_000_000_000}))
        self.assertFalse(needs_vram_warning(OllamaModelInfo(name="qwen2.5:7b", size_bytes=4_700_000_000, size_text="4.7 GB")))
        self.assertTrue(
            needs_vram_warning(
                OllamaModelInfo(name="custom-model", size_bytes=9_500_000_000, size_text="9.5 GB")
            )
        )
        msg = vram_warning_ko("qwen2.5:14b-instruct-q4_K_M")
        for token in ("12GB VRAM", "79 MiB", "3,816 MiB", "61 tok/s", "qwen2.5:7b", "qwen2.5:14b-instruct-q4_K_M"):
            self.assertIn(token, msg)

    def test_save_model_preserves_all_other_fields(self) -> None:
        from aki_agent.ollama_models import save_ollama_model

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            custom = {
                "version": "1.4.0",
                "user_custom": {"keep": "me"},
                "voice": {
                    "gpt_sovits": {
                        "sovits_weights_path": "D:/Models/aki_v5.pth",
                        "gpt_weights_path": "D:/Models/aki_v5.ckpt",
                        "ref_audio_path": "assets/18_ref_cut.wav",
                    }
                },
                "wake_word": {"enabled": True, "phrases": ["아키야", "아키"], "input_device": "USB Mic"},
                "remote_jobs": {"enabled": True, "remote_jobs_dir": "G:/Drive/inbox"},
                "brain": {
                    "ollama_host": "http://127.0.0.1:11434",
                    "ollama_model": "qwen2.5:7b",
                    "hybrid": {"enabled": True},
                    "custom_brain_key": 42,
                },
            }
            _copy_config_tree(root, agent_json=custom)
            cfg_path = root / "config" / "agent.json"

            saved_path = save_ollama_model(root, "qwen2.5:14b-instruct-q4_K_M")
            self.assertEqual(saved_path, cfg_path.resolve())
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")

            # brain.ollama_model 외 모든 값이 그대로 보존됐는지 비교
            expected = json.loads(json.dumps(custom))
            expected["brain"]["ollama_model"] = "qwen2.5:14b-instruct-q4_K_M"
            self.assertEqual(data, expected)

    def test_save_model_creates_config_from_example_when_missing(self) -> None:
        from aki_agent.ollama_models import save_ollama_model

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json=None)
            self.assertFalse((root / "config" / "agent.json").exists())
            save_ollama_model(root, "qwen2.5:7b")
            cfg_path = root / "config" / "agent.json"
            self.assertTrue(cfg_path.is_file())
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["brain"]["ollama_model"], "qwen2.5:7b")
            self.assertEqual(data["version"], "1.18.0")
            self.assertIn("wake_word", data)

    def test_invalid_name_and_corrupted_config_do_not_touch_file(self) -> None:
        from aki_agent.config import ConfigError
        from aki_agent.ollama_models import save_ollama_model

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json=None)
            cfg_path = root / "config" / "agent.json"
            good_text = json.dumps({"version": "1.4.0", "brain": {"ollama_model": "qwen2.5:7b"}}, indent=2)
            cfg_path.write_text(good_text, encoding="utf-8")

            for bad in ("", "   ", "bad model", "line\nbreak", "a" * 200, "model;rm -rf /"):
                with self.assertRaises(ValueError):
                    save_ollama_model(root, bad)
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), good_text)

            # 손상된 JSON은 덮어쓰지 않고 ConfigError
            corrupt = '{"version": "1.4.0", "brain": {"ollama_model": '
            cfg_path.write_text(corrupt, encoding="utf-8")
            with self.assertRaises(ConfigError):
                save_ollama_model(root, "qwen2.5:14b")
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), corrupt)

            # brain이 dict가 아니어도 ConfigError
            bad_brain = json.dumps({"brain": ["not", "a", "dict"]})
            cfg_path.write_text(bad_brain, encoding="utf-8")
            with self.assertRaises(ConfigError):
                save_ollama_model(root, "qwen2.5:14b")
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), bad_brain)


class TestV130TrayModelSwitch(unittest.TestCase):
    def _controller(self, root: Path):
        from aki_agent.tray_app import TrayController

        return TrayController(base_dir=root)

    def test_controller_switch_saves_only_model_and_warns_for_14b(self) -> None:
        from aki_agent.ollama_models import OllamaModelInfo

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            custom = _example()
            custom["version"] = "1.4.0"
            custom["user_custom"] = "keep-me"
            custom["wake_word"]["phrases"] = ["아키야", "아키"]
            custom["voice"]["gpt_sovits"]["sovits_weights_path"] = "D:/Models/aki.pth"
            custom["brain"]["ollama_model"] = "qwen2.5:7b"
            _copy_config_tree(root, agent_json=custom)

            ctrl = self._controller(root)
            self.assertEqual(ctrl.current_ollama_model(), "qwen2.5:7b")

            ok, msg = ctrl.switch_ollama_model("qwen2.5:14b-instruct-q4_K_M")
            self.assertTrue(ok, msg)
            self.assertIn("qwen2.5:14b-instruct-q4_K_M", msg)
            self.assertIn("12GB VRAM", msg)
            self.assertIn("79 MiB", msg)
            self.assertEqual(ctrl.current_ollama_model(), "qwen2.5:14b-instruct-q4_K_M")
            self.assertEqual(ctrl.cfg.brain["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")

            saved = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
            self.assertEqual(saved["user_custom"], "keep-me")
            self.assertEqual(saved["wake_word"]["phrases"], ["아키야", "아키"])
            self.assertEqual(saved["voice"]["gpt_sovits"]["sovits_weights_path"], "D:/Models/aki.pth")

            # 7b로 다시 전환: 경고 없음
            ok2, msg2 = ctrl.switch_ollama_model("qwen2.5:7b")
            self.assertTrue(ok2, msg2)
            self.assertNotIn("12GB VRAM", msg2)
            self.assertEqual(ctrl.current_ollama_model(), "qwen2.5:7b")

            # 잘못된 이름은 거부하고 기존 설정 유지
            before = (root / "config" / "agent.json").read_text(encoding="utf-8")
            bad_ok, bad_msg = ctrl.switch_ollama_model("bad model name")
            self.assertFalse(bad_ok)
            self.assertIn("실패", bad_msg)
            self.assertEqual((root / "config" / "agent.json").read_text(encoding="utf-8"), before)

            # 목록 조회(주입 패치)
            fake_models = [OllamaModelInfo(name="qwen2.5:7b", size_text="4.7 GB")]
            with mock.patch("aki_agent.tray_app.list_ollama_models", return_value=(fake_models, "ok")):
                models, status = ctrl.list_ollama_models()
                self.assertEqual([m.name for m in models], ["qwen2.5:7b"])
                self.assertEqual(status, "ok")

    def test_controller_list_models_handles_exception(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json=_example())
            ctrl = self._controller(root)
            with mock.patch("aki_agent.tray_app.list_ollama_models", side_effect=RuntimeError("boom")):
                models, status = ctrl.list_ollama_models()
                self.assertEqual(models, [])
                self.assertIn("읽지 못했어요", status)


if __name__ == "__main__":
    unittest.main()
