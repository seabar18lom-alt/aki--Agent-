"""aki-agent v1.7.0 테스트 — 장기 기억 · 리마인더 · 스케줄러.

1. 버전/문서/예시 설정/스펙 계약(1.7.0) + v1.2.0 보이스 전용 회귀 없음
2. 장기 기억 저장소: 저장·검색·목록·삭제·중복·상한·재시작 영속성, 민감정보 저장 거부, format_memory_context
3. 리마인더: once/daily/weekly 파싱·생성·취소·완료·도래 발화(주입 시계)·과거/모호 거부·폴러 스레드 정리
4. ToolRegistry & tool_loop: 도구 등록/정책, LLM tool-call 루프 종단(한국어 답), 삭제 도구 승인 대기
5. TrayController 배선: 도구·기억 주입·발화 알림/TTS/AppearanceBridge 신호·상태 스냅샷
6. 원격 우체통 reminder.status: 읽기 전용·원문 비노출·예외 안전
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

PKG_ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 29, 22, 27, 19, tzinfo=KST)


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


class MutableClock:
    """테스트용 주입 시계 — `.now`를 바꾸면 스케줄러/저장소가 즉시 반영한다."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


# ---------------------------------------------------------------------------
# 모의 tool-call 클라이언트
# ---------------------------------------------------------------------------


class ScriptedClient:
    provider = "scripted"
    estimated_cost_usd = 0.0

    def __init__(self, turns: list, model_name: str = "mock-tool-model") -> None:
        self.turns = deque(turns)
        self.model_name = model_name
        self.calls: list[tuple[list[dict], list[dict]]] = []

    def complete(self, messages, tools):
        self.calls.append(([dict(m) for m in messages], list(tools)))
        if not self.turns:
            raise AssertionError("예상보다 많은 LLM 호출이 일어났습니다")
        item = self.turns.popleft()
        if isinstance(item, BaseException):
            raise item
        return item

    def assistant_message(self, turn):
        if turn.tool_calls:
            return {
                "role": "assistant",
                "content": turn.text,
                "tool_calls": [
                    {"id": c.call_id or c.name, "function": {"name": c.name, "arguments": c.arguments}}
                    for c in turn.tool_calls
                ],
            }
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {
            "role": "tool",
            "tool_call_id": call.call_id or call.name,
            "name": call.name,
            "content": content,
        }


def _call_request(name: str, args: dict | None = None, call_id: str = ""):
    from aki_agent.tool_loop import ToolCallRequest

    return ToolCallRequest(name=name, arguments=dict(args or {}), call_id=call_id or name)


def _tool_turn(*calls, text: str = ""):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text, tool_calls=list(calls))


def _final_turn(text: str):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text)


def _raw_cfg(**overrides) -> dict:
    raw = {
        "brain": {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
        "file_access": {"enabled": True, "allowed_roots": ["workspace"], "max_list_entries": 50},
        "tools": {"disabled": []},
    }
    raw.update(overrides)
    return raw


def _registry(tmp: Path, *, memory_store=None, reminder_scheduler=None):
    from aki_agent.tool_loop import build_assistant_tool_registry

    (tmp / "workspace").mkdir(parents=True, exist_ok=True)
    return build_assistant_tool_registry(
        _raw_cfg(),
        base_dir=tmp,
        stats_provider=SimpleNamespace(get=lambda **_: {"cpu_percent": 1.0}),
        ollama_lister=lambda: {"models": []},
        switch_model=lambda model: {"ok": True, "model": model},
        memory_store=memory_store,
        reminder_scheduler=reminder_scheduler,
    )


def _brain(tmp: Path, registry, client=None, *, memory_store=None, approval_queue=None):
    from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

    cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "tool_loop": {"enabled": True, "max_tool_rounds": 4, "provider": "ollama"},
    }
    mem = LocalMemory(tmp / "memory")
    tracker = DailyCostTracker(tmp / "api_usage.json", 0.5)
    return Brain(
        cfg,
        {"identity": {"name_ko": "아키"}},
        mem,
        tracker,
        tool_registry=registry,
        approval_queue=approval_queue,
        tool_loop_client=client,
        memory_store=memory_store,
    )


# ---------------------------------------------------------------------------
# 1. 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV170Contract(unittest.TestCase):
    def test_version_example_config_changelog_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.17.0")
        example = _example()
        self.assertEqual(example["version"], "1.17.0")
        mem = example["memory"]
        self.assertIs(mem["enabled"], True)
        self.assertTrue(str(mem["db_path"]).endswith("aki_memory.db"))
        self.assertEqual(mem["max_entries"], 500)
        self.assertEqual(mem["max_content_chars"], 500)
        self.assertEqual(mem["context_limit"], 3)
        self.assertIn("note", mem)
        rem = example["reminders"]
        self.assertIs(rem["enabled"], True)
        self.assertTrue(str(rem["db_path"]).endswith("aki_reminders.db"))
        self.assertGreaterEqual(rem["poll_interval_sec"], 15)
        self.assertLessEqual(rem["poll_interval_sec"], 30)
        self.assertEqual(rem["max_pending"], 100)
        self.assertIs(rem["speak"], True)
        self.assertIn("note", rem)
        # 이전 버전 설정 유지
        self.assertIs(example["brain"]["tool_loop"]["enabled"], True)
        self.assertEqual(example["pilot"]["max_steps"], 8)

        changelog = PKG_ROOT / "CHANGELOG_v1.7.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "memory_store.py",
            "reminder_scheduler.py",
            "memory.save",
            "memory.search",
            "memory.forget",
            "reminder.add",
            "reminder.list",
            "reminder.cancel",
            "reminder.status",
            "format_memory_context",
            "SensitiveMemoryError",
            "once",
            "daily",
            "weekly",
            "AppearanceBridge",
            "TTS",
            "보이스 전용",
            "v1.2.0",
        ):
            self.assertIn(token, text, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        for module in ("aki_agent.memory_store", "aki_agent.reminder_scheduler", "aki_agent.tool_loop"):
            self.assertIn(module, spec_text, module)

        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        req_lines = "\n".join(
            line for line in req.splitlines() if line.strip() and not line.strip().startswith("#")
        ).lower()
        for heavy in ("torch", "onnxruntime", "pynput", "uiautomation", "winocr", "playwright", "sentence-transformers"):
            self.assertNotIn(heavy, req_lines, heavy)

    def test_readme_and_config_load(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.17.0", readme)
        self.assertIn("v1.7.0 핵심 변경 (기억 · 리마인더 · 스케줄러", readme)
        self.assertIn("v1.6.0 핵심 변경 (LLM tool-call 루프", readme)
        self.assertIn("v1.5.0 핵심 변경 (Pilot 1", readme)
        self.assertIn("v1.2.0 핵심 변경 (보이스 전용 전환)", readme)
        self.assertIn("v1.2.0에서 `대화창 열기`도 제거", readme)
        self.assertIn("CHANGELOG_v1.7.0.md", readme)
        for token in (
            "memory_store.py",
            "reminder_scheduler.py",
            "memory.save",
            "memory.search",
            "memory.forget",
            "reminder.add",
            "reminder.list",
            "reminder.cancel",
            "reminder.status",
            "format_memory_context",
            "AppearanceBridge",
            "보이스 전용",
        ):
            self.assertIn(token, readme, token)

        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.17.0")
        self.assertIs(cfg.memory["enabled"], True)
        self.assertIs(cfg.reminders["enabled"], True)
        self.assertEqual(cfg.reminders["poll_interval_sec"], 20)

    def test_old_config_without_new_sections_loads_defaults(self) -> None:
        from aki_agent.config import load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.6.0", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.raw["user_custom"], "keep-me")
            self.assertIs(cfg.memory["enabled"], True)
            self.assertIs(cfg.reminders["enabled"], True)

    def test_invalid_memory_and_reminder_config_rejected(self) -> None:
        from aki_agent.config import ConfigError, load_config

        bad_cases = [
            {"memory": {"enabled": "yes"}},
            {"memory": {"max_entries": 0}},
            {"memory": {"max_content_chars": "abc"}},
            {"memory": {"context_limit": -1}},
            {"reminders": {"enabled": 1}},
            {"reminders": {"speak": "yes"}},
            {"reminders": {"poll_interval_sec": "abc"}},
            {"reminders": {"poll_interval_sec": 0}},
            {"reminders": {"max_pending": 0}},
        ]
        for i, extra in enumerate(bad_cases):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                payload = {"version": "1.8.0"}
                payload.update(extra)
                _copy_config_tree(root, agent_json=payload)
                with self.assertRaises(ConfigError, msg=f"case {i}: {extra}"):
                    load_config(base_dir=root)

    def test_voice_only_regression_guard(self) -> None:
        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)
        for name in ("memory_store.py", "reminder_scheduler.py", "tool_loop.py"):
            src = (PKG_ROOT / "aki_agent" / name).read_text(encoding="utf-8")
            for banned in ("QTextEdit", "QPlainTextEdit", "chat_dlg", "대화창 열기", "QDialog"):
                self.assertNotIn(banned, src, f"{name}: {banned}")
        for token in (
            "def memory_store_instance",
            "def reminder_scheduler_instance",
            "def start_reminder_scheduler",
            "def stop_reminder_scheduler",
            "def _on_reminder_due",
            "reminder_notify_hook",
            'self.appearance_bridge.emit(base="talking", emotion="happy", duration_ms=3000)',
            "reminder_status_provider=self.reminder_status_snapshot",
            "memory_store=memory_store",
            "reminder_scheduler=reminder_scheduler",
            "controller.reminder_notify_hook = lambda title, body: bridge.notify.emit(title, body)",
            "controller.start_reminder_scheduler()",
            "self.stop_reminder_scheduler()",
        ):
            self.assertIn(token, tray_src, token)


# ---------------------------------------------------------------------------
# 2. 장기 기억 저장소
# ---------------------------------------------------------------------------


class TestMemoryStore(unittest.TestCase):
    def _store(self, tmp: Path, **kwargs):
        from aki_agent.memory_store import MemoryStore

        return MemoryStore(tmp / "data" / "aki_memory.db", **kwargs)

    def test_remember_search_list_forget_and_persistence(self) -> None:
        from aki_agent.memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store = self._store(tmp)
            self.assertTrue((tmp / "data" / "aki_memory.db").is_file())
            e1 = store.remember("하연이는 광주 광산구 신가동에 살아", kind="fact", tags=["주소", "광주"])
            e2 = store.remember("하연이는 국밥을 좋아해", kind="선호")
            e3 = store.remember("Favorite drink is iced americano", kind="preference", tags=["drink"])
            self.assertEqual(e1.kind, "fact")
            self.assertEqual(e2.kind, "preference")
            self.assertEqual(store.count(), 3)

            # 한국어 키워드 + 조사 떼기
            ko_hits = store.search("광주에 사는 곳")
            self.assertEqual([h.id for h in ko_hits], [e1.id])
            self.assertGreater(ko_hits[0].score, 0)
            # 영어 대소문자 무시
            en_hits = store.search("ICED AMERICANO")
            self.assertEqual([h.id for h in en_hits], [e3.id])
            # 태그 검색
            tag_hits = store.search("drink")
            self.assertEqual([h.id for h in tag_hits], [e3.id])
            # 목록 최근순
            recent = store.list_recent()
            self.assertEqual(len(recent), 3)
            self.assertEqual(recent[0].id, e3.id)
            self.assertEqual(store.list_recent(kind="fact")[0].id, e1.id)
            # 삭제(id)
            res = store.forget(e2.id)
            self.assertTrue(res["deleted"])
            self.assertEqual(res["entry"]["id"], e2.id)
            self.assertEqual(store.count(), 2)
            # 없는 id
            self.assertFalse(store.forget(9999)["deleted"])
            # 삭제(query)
            res2 = store.forget(query="광주에 사는 곳")
            self.assertTrue(res2["deleted"])
            self.assertEqual(res2["entry"]["id"], e1.id)
            self.assertEqual(store.count(), 1)
            self.assertFalse(store.forget(query="없는 기억")["deleted"])
            with self.assertRaises(Exception):
                store.forget()

            # 재시작 영속성(새 인스턴스)
            store2 = MemoryStore(tmp / "data" / "aki_memory.db")
            self.assertEqual(store2.count(), 1)
            self.assertEqual(store2.search("americano")[0].content, "Favorite drink is iced americano")
            # 종류 필터
            self.assertEqual(len(store2.search("americano", kind="preference")), 1)
            self.assertEqual(len(store2.search("americano", kind="fact")), 0)

    def test_duplicate_updates_instead_of_duplicating(self) -> None:
        clock = MutableClock(NOW)
        with tempfile.TemporaryDirectory() as td:
            store = self._store(Path(td), now_provider=clock)
            first = store.remember("하연이는 국밥을 좋아해", kind="note", tags=["음식"])
            self.assertFalse(first.deduplicated)
            clock.advance(minutes=5)
            second = store.remember("  하연이는   국밥을 좋아해 ", kind="preference", tags=["음식", "국밥"])
            self.assertTrue(second.deduplicated)
            self.assertEqual(second.id, first.id)
            self.assertEqual(store.count(), 1)
            self.assertEqual(second.kind, "preference")
            self.assertIn("국밥", second.tags)
            self.assertEqual(second.created_at, first.created_at)
            self.assertNotEqual(second.updated_at, first.updated_at)

    def test_max_entries_prunes_oldest(self) -> None:
        clock = MutableClock(NOW)
        with tempfile.TemporaryDirectory() as td:
            store = self._store(Path(td), max_entries=3, now_provider=clock)
            ids = []
            for i in range(3):
                ids.append(store.remember(f"기억 {i}번 내용").id)
                clock.advance(minutes=1)
            self.assertEqual(store.count(), 3)
            fourth = store.remember("기억 3번 내용")
            self.assertEqual(fourth.pruned, 1)
            self.assertEqual(store.count(), 3)
            remaining = [e.id for e in store.list_recent()]
            self.assertNotIn(ids[0], remaining)
            self.assertIn(fourth.id, remaining)
            self.assertIn(ids[2], remaining)

    def test_content_validation(self) -> None:
        from aki_agent.memory_store import MemoryStoreError

        with tempfile.TemporaryDirectory() as td:
            store = self._store(Path(td), max_content_chars=30)
            with self.assertRaises(MemoryStoreError):
                store.remember("   ")
            with self.assertRaises(MemoryStoreError):
                store.remember("가" * 31)
            with self.assertRaises(MemoryStoreError):
                store.remember("정상 내용", kind="unknown-kind")
            self.assertEqual(store.count(), 0)
            self.assertEqual(store.remember("가" * 30).kind, "note")

    def test_sensitive_refused_all_patterns(self) -> None:
        from aki_agent.memory_store import SensitiveMemoryError, detect_sensitive_memory

        samples = [
            "내 비밀번호는 abcd1234 이야",
            "password: hunter2pass",
            "api key sk-proj-abcdefghijklmnop1234",
            "AIzaSyA1234567890abcdefghijklmnopqrstuv",
            "ghp_abcdefghijklmnopqrstuvwxyz123456",
            "AKIAIOSFODNN7EXAMPLE",
            "주민번호는 900101-1234567",
            "카드 1234-5678-9012-3456",
            "otp 123456",
            "계좌번호 110-123-456789",
            "-----BEGIN RSA PRIVATE KEY-----",
        ]
        with tempfile.TemporaryDirectory() as td:
            store = self._store(Path(td))
            for sample in samples:
                self.assertTrue(detect_sensitive_memory(sample), sample)
                with self.assertRaises(SensitiveMemoryError, msg=sample) as ctx:
                    store.remember(sample)
                # 오류 메시지에 원문 비밀 값이 다시 새지 않는다
                self.assertNotIn("abcd1234", str(ctx.exception))
                self.assertNotIn("hunter2pass", str(ctx.exception))
            self.assertEqual(store.count(), 0)

            # 민감정보가 아닌 보통 문장은 저장된다
            for ok_text in ("하연이는 광주에 살아", "회의는 3시", "비밀번호를 잊어버렸어"):
                self.assertEqual(detect_sensitive_memory(ok_text), "", ok_text)
                store.remember(ok_text)
            self.assertEqual(store.count(), 3)

    def test_format_memory_context_relevance_and_length(self) -> None:
        from aki_agent.memory_store import format_memory_context

        clock = MutableClock(NOW)
        with tempfile.TemporaryDirectory() as td:
            store = self._store(Path(td), now_provider=clock)
            store.remember("하연이 생일은 2월 5일이야", kind="fact")
            clock.advance(minutes=1)
            store.remember("생일 케이크는 딸기 생크림을 좋아해", kind="preference")
            clock.advance(minutes=1)
            store.remember("광주 광산구 신가동에 살아", kind="fact")
            store.remember("아키 목소리는 내 목소리로 만들어", kind="note")

            ctx = store.format_memory_context("하연이 생일")
            self.assertTrue(ctx.startswith("[저장된 기억]"))
            lines = ctx.splitlines()
            self.assertEqual(lines[0], "[저장된 기억] 사용자가 이전에 기억해 달라고 한 참고 내용입니다:")
            self.assertIn("하연이 생일은 2월 5일이야", lines[1])
            self.assertIn("딸기 생크림", lines[2])
            self.assertNotIn("광주", ctx)
            self.assertNotIn("목소리", ctx)

            # limit 제한
            ctx1 = store.format_memory_context("생일", limit=1)
            self.assertEqual(len(ctx1.splitlines()), 2)
            self.assertIn("딸기 생크림", ctx1)  # 더 최근 기억이 동점 tie-break로 먼저

            # max_chars 엄격 제한
            short = store.format_memory_context("하연이 생일", max_chars=60)
            self.assertLessEqual(len(short), 60)
            self.assertTrue(short.startswith("[저장된 기억]"))

            # 관련 기억 없음 → 빈 문자열
            self.assertEqual(store.format_memory_context("우주선 발사 일정"), "")
            self.assertEqual(store.format_memory_context(""), "")

            # 모듈 수준 헬퍼
            self.assertEqual(format_memory_context(store, "하연이 생일"), store.format_memory_context("하연이 생일"))
            self.assertEqual(format_memory_context(None, "하연이 생일"), "")

    def test_brain_injects_memory_context_into_system_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store = self._store(tmp)
            store.remember("하연이는 수완병원 보안팀에서 일해", kind="fact")
            registry = _registry(tmp, memory_store=store)
            brain = _brain(tmp, registry, memory_store=store)

            msgs = brain._build_messages("수완병원 어디서 일해?")
            memory_msgs = [m for m in msgs if m["role"] == "system" and m["content"].startswith("[저장된 기억]")]
            self.assertEqual(len(memory_msgs), 1)
            self.assertIn("수완병원 보안팀", memory_msgs[0]["content"])
            # 사용자 메시지는 항상 마지막
            self.assertEqual(msgs[-1], {"role": "user", "content": "수완병원 어디서 일해?"})

            # 관련 없는 질문에는 주입하지 않는다
            msgs2 = brain._build_messages("오늘 날씨 어때?")
            self.assertFalse(any(m["content"].startswith("[저장된 기억]") for m in msgs2))

            # 저장소가 없으면 기존과 동일하게 주입 없음
            brain_no_store = _brain(tmp, registry)
            msgs3 = brain_no_store._build_messages("수완병원 어디서 일해?")
            self.assertFalse(any(m["content"].startswith("[저장된 기억]") for m in msgs3))


# ---------------------------------------------------------------------------
# 3. 리마인더 파싱 · 저장소 · 폴러
# ---------------------------------------------------------------------------


class TestReminderParsing(unittest.TestCase):
    def test_parse_once_daily_weekly_expressions(self) -> None:
        from aki_agent.reminder_scheduler import parse_reminder_when, parse_when

        p = parse_reminder_when("10분 뒤", now=NOW)
        self.assertEqual(p.schedule, "once")
        self.assertEqual(p.due_at, NOW + timedelta(minutes=10))
        self.assertEqual(p.due_at.tzinfo, KST)

        self.assertEqual(parse_when("1시간 30분 뒤", now=NOW), NOW + timedelta(minutes=90))
        self.assertEqual(parse_when("2시간 15분 뒤", now=NOW), NOW + timedelta(minutes=135))
        self.assertEqual(parse_when("30초 뒤", now=NOW), NOW + timedelta(seconds=30))
        self.assertEqual(parse_when("in 10 minutes", now=NOW), NOW + timedelta(minutes=10))
        self.assertEqual(parse_when("10 minutes later", now=NOW), NOW + timedelta(minutes=10))

        p_tomorrow = parse_reminder_when("내일 09:00", now=NOW)
        self.assertEqual(p_tomorrow.schedule, "once")
        self.assertEqual(p_tomorrow.due_at, datetime(2026, 12, 30, 9, 0, tzinfo=KST))

        self.assertEqual(
            parse_when("모레 아침 7시", now=NOW), datetime(2026, 12, 31, 7, 0, tzinfo=KST)
        )
        self.assertEqual(parse_when("오늘 23:30", now=NOW), datetime(2026, 12, 29, 23, 30, tzinfo=KST))
        self.assertEqual(
            parse_when("내일 오후 9시 30분", now=NOW), datetime(2026, 12, 30, 21, 30, tzinfo=KST)
        )
        self.assertEqual(
            parse_when("2026-12-31 09:00", now=NOW), datetime(2026, 12, 31, 9, 0, tzinfo=KST)
        )
        # 시간대가 붙은 ISO는 KST로 변환
        self.assertEqual(
            parse_when("2026-12-31T00:00:00Z", now=NOW), datetime(2026, 12, 31, 9, 0, tzinfo=KST)
        )
        self.assertEqual(
            parse_when("tomorrow 09:00", now=NOW), datetime(2026, 12, 30, 9, 0, tzinfo=KST)
        )

        daily = parse_reminder_when("매일 07:00", now=NOW)
        self.assertEqual(daily.schedule, "daily")
        self.assertEqual(daily.time_of_day, "07:00")
        self.assertEqual(daily.due_at, datetime(2026, 12, 30, 7, 0, tzinfo=KST))

        daily2 = parse_reminder_when("매일 아침 7시", now=NOW)
        self.assertEqual(daily2.schedule, "daily")
        self.assertEqual(daily2.due_at, datetime(2026, 12, 30, 7, 0, tzinfo=KST))

        # 지금이 07:00 이전이면 오늘 07:00이 다음 회차
        early = datetime(2026, 12, 29, 6, 0, tzinfo=KST)
        self.assertEqual(parse_when("매일 07:00", now=early), datetime(2026, 12, 29, 7, 0, tzinfo=KST))

        weekly = parse_reminder_when("매주 월요일 09:00", now=NOW)
        self.assertEqual(weekly.schedule, "weekly")
        self.assertEqual(weekly.weekday, 0)
        self.assertEqual(weekly.time_of_day, "09:00")
        # 2026-12-29는 화요일 → 다음 월요일은 2027-01-04
        self.assertEqual(weekly.due_at, datetime(2027, 1, 4, 9, 0, tzinfo=KST))
        self.assertEqual(weekly.due_at.weekday(), 0)

    def test_past_and_ambiguous_rejected(self) -> None:
        from aki_agent.reminder_scheduler import ReminderTimeError, parse_reminder_when

        bad = [
            "",
            "   ",
            "내일",
            "모레",
            "매일",
            "매주 9시",
            "매주 월요일",
            "2026-12-30",
            "2026-12-01 09:00",
            "2026-12-29 22:00",
            "오늘 09:00",
            "오늘 22:00",
            "9시",
            "내일 25:00",
            "오후 15시",
            "오전 13시",
            "0분 뒤",
            "뭔가 이상한 말",
            "우주 끝",
        ]
        for text in bad:
            with self.assertRaises(ReminderTimeError, msg=repr(text)):
                parse_reminder_when(text, now=NOW)


class TestReminderScheduler(unittest.TestCase):
    def _sched(self, tmp: Path, *, clock=None, on_due=None, **kwargs):
        from aki_agent.reminder_scheduler import ReminderScheduler

        clock = clock or MutableClock(NOW)
        return ReminderScheduler(
            tmp / "data" / "aki_reminders.db",
            now_provider=clock,
            on_reminder_due=on_due,
            **kwargs,
        )

    def test_add_list_cancel_mark_fired(self) -> None:
        from aki_agent.reminder_scheduler import ReminderError, ReminderScheduler, ReminderTimeError

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sched = self._sched(tmp)
            r_once = sched.add("약 먹기", "10분 뒤")
            r_daily = sched.add("아침 약", "매일 07:00")
            r_weekly = sched.add("주간 정리", "매주 월요일 09:00")
            self.assertEqual(r_once.schedule, "once")
            self.assertEqual(r_daily.schedule, "daily")
            self.assertEqual(r_weekly.schedule, "weekly")
            self.assertEqual(r_weekly.weekday, 0)
            self.assertEqual(r_once.due_at, (NOW + timedelta(minutes=10)).timestamp())
            self.assertEqual(r_daily.due_at, datetime(2026, 12, 30, 7, 0, tzinfo=KST).timestamp())

            pending = sched.list_pending()
            self.assertEqual([p.id for p in pending], [r_once.id, r_daily.id, r_weekly.id])
            self.assertEqual(sched.count_pending(), 3)
            d = r_once.to_dict()
            self.assertEqual(d["text"], "약 먹기")
            self.assertIn("due_at_ko", d)

            # 취소
            self.assertTrue(sched.cancel(r_weekly.id))
            self.assertFalse(sched.cancel(r_weekly.id))
            self.assertEqual(sched.count_pending(), 2)
            self.assertEqual(sched.get(r_weekly.id).status, "cancelled")
            self.assertNotIn(r_weekly.id, [p.id for p in sched.list_pending()])

            # 1회성 완료 처리
            done = sched.mark_fired(r_once.id)
            self.assertEqual(done.status, "done")
            self.assertEqual(done.fire_count, 1)
            self.assertIsNotNone(done.last_fired_at)
            self.assertEqual(sched.count_pending(), 1)
            self.assertEqual(len(sched.list_pending()), 1)

            # 반복(매일) 완료 처리 → 다음 날로 이동하고 계속 pending
            fired_at = datetime(2026, 12, 30, 7, 0, tzinfo=KST)
            nxt = sched.mark_fired(r_daily.id, fired_at=fired_at)
            self.assertEqual(nxt.status, "pending")
            self.assertEqual(nxt.fire_count, 1)
            self.assertEqual(nxt.due_at, datetime(2026, 12, 31, 7, 0, tzinfo=KST).timestamp())

            self.assertIsNone(sched.mark_fired(99999))

            # 직접 due_at + schedule로 추가
            direct = sched.add(
                "직접 예약", schedule="weekly", due_at=datetime(2027, 1, 5, 8, 30, tzinfo=KST)
            )
            self.assertEqual(direct.schedule, "weekly")
            self.assertEqual(direct.time_of_day, "08:30")
            self.assertEqual(direct.weekday, 1)

            # 오류들
            with self.assertRaises(ReminderTimeError):
                sched.add("과거", schedule="once", due_at=NOW - timedelta(minutes=1))
            with self.assertRaises(ReminderError):
                sched.add("   ", "10분 뒤")
            with self.assertRaises(ReminderError):
                sched.add("가" * 300, "10분 뒤")
            with self.assertRaises(ReminderError):
                sched.add("이상한 반복", "10분 뒤", schedule="weekly")
            with self.assertRaises(ReminderError):
                sched.cancel("abc")

            # 재시작 영속성
            sched2 = ReminderScheduler(tmp / "data" / "aki_reminders.db", now_provider=MutableClock(NOW))
            self.assertEqual(sched2.count_pending(), 2)
            self.assertEqual(sched2.get(r_daily.id).due_at, datetime(2026, 12, 31, 7, 0, tzinfo=KST).timestamp())

    def test_max_pending_cap(self) -> None:
        from aki_agent.reminder_scheduler import ReminderError

        with tempfile.TemporaryDirectory() as td:
            sched = self._sched(Path(td), max_pending=2)
            sched.add("첫 번째", "10분 뒤")
            sched.add("두 번째", "20분 뒤")
            with self.assertRaises(ReminderError):
                sched.add("세 번째", "30분 뒤")
            self.assertEqual(sched.count_pending(), 2)

    def test_check_due_fires_only_due_and_reschedules(self) -> None:
        clock = MutableClock(NOW)
        fired: list = []
        with tempfile.TemporaryDirectory() as td:
            sched = self._sched(Path(td), clock=clock, on_due=lambda r: fired.append(r))
            once = sched.add("약 먹기", "10분 뒤")
            daily = sched.add("아침 약", "매일 07:00")

            # 아직 도래 전
            self.assertEqual(sched.check_due(), [])
            self.assertEqual(fired, [])

            # 1회성 도래
            clock.now = NOW + timedelta(minutes=10)
            ev1 = sched.check_due()
            self.assertEqual(len(ev1), 1)
            self.assertEqual(ev1[0].id, once.id)
            self.assertEqual(ev1[0].text, "약 먹기")
            self.assertEqual(ev1[0].due_at, (NOW + timedelta(minutes=10)).timestamp())
            self.assertIsNone(ev1[0].next_due_at)
            self.assertEqual(fired[0].text, "약 먹기")
            self.assertEqual(sched.get(once.id).status, "done")
            self.assertEqual(sched.count_pending(), 1)
            # 다시 확인해도 중복 발화 없음
            self.assertEqual(sched.check_due(), [])

            # 매일 리마인더: 다음 날 07:00에 발화 → 다음 회차는 모레 07:00
            clock.now = datetime(2026, 12, 30, 7, 0, 5, tzinfo=KST)
            ev2 = sched.check_due()
            self.assertEqual(len(ev2), 1)
            self.assertEqual(ev2[0].id, daily.id)
            self.assertEqual(ev2[0].due_at, datetime(2026, 12, 30, 7, 0, tzinfo=KST).timestamp())
            self.assertEqual(ev2[0].next_due_at, datetime(2026, 12, 31, 7, 0, tzinfo=KST).timestamp())
            self.assertEqual(ev2[0].fire_count, 1)
            cur = sched.get(daily.id)
            self.assertEqual(cur.status, "pending")
            self.assertEqual(cur.due_at, datetime(2026, 12, 31, 7, 0, tzinfo=KST).timestamp())

    def test_repeating_missed_runs_fire_once_and_skip_to_next(self) -> None:
        clock = MutableClock(NOW)
        fired: list = []
        with tempfile.TemporaryDirectory() as td:
            sched = self._sched(Path(td), clock=clock, on_due=lambda r: fired.append(r))
            daily = sched.add("아침 약", "매일 07:00")
            # PC가 3일 넘게 꺼져 있다가 2027-01-01 10:00에 켜짐
            clock.now = datetime(2027, 1, 1, 10, 0, tzinfo=KST)
            ev = sched.check_due()
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0].id, daily.id)
            self.assertEqual(ev[0].fire_count, 1)
            # 다음 회차는 지금(10:00)보다 뒤인 다음 날 07:00
            self.assertEqual(ev[0].next_due_at, datetime(2027, 1, 2, 7, 0, tzinfo=KST).timestamp())
            self.assertEqual(sched.check_due(), [])

    def test_weekly_reschedule_and_callback_exception_does_not_break(self) -> None:
        clock = MutableClock(NOW)
        seen: list = []

        def flaky(rem):
            seen.append(rem.text)
            if rem.text == "터지는 알림":
                raise RuntimeError("callback boom")

        with tempfile.TemporaryDirectory() as td:
            sched = self._sched(Path(td), clock=clock, on_due=flaky)
            a = sched.add("터지는 알림", "10분 뒤")
            b = sched.add("정상 알림", "10분 뒤")
            clock.advance(minutes=10)
            ev = sched.check_due()  # 예외가 밖으로 전파되지 않는다
            self.assertEqual(len(ev), 2)
            self.assertEqual(seen, ["터지는 알림", "정상 알림"])
            self.assertEqual(sched.get(a.id).status, "done")
            self.assertEqual(sched.get(b.id).status, "done")

            w = sched.add("주간 회의", "매주 월요일 09:00")
            clock.now = datetime(2027, 1, 4, 9, 0, 1, tzinfo=KST)
            ev_w = sched.check_due()
            self.assertEqual(len(ev_w), 1)
            self.assertEqual(ev_w[0].id, w.id)
            self.assertEqual(ev_w[0].next_due_at, datetime(2027, 1, 11, 9, 0, tzinfo=KST).timestamp())

    def test_thread_start_poll_stop_cleanup_and_restart(self) -> None:
        from aki_agent.reminder_scheduler import ReminderScheduler

        done_event = threading.Event()
        fired: list = []

        def on_due(rem):
            fired.append(rem.text)
            done_event.set()

        with tempfile.TemporaryDirectory() as td:
            sched = ReminderScheduler(
                Path(td) / "r.db", poll_interval_sec=0.05, on_reminder_due=on_due
            )
            self.assertFalse(sched.is_running)
            self.assertTrue(sched.stop())  # 시작 전 정지도 안전

            due_at = datetime.now().astimezone() + timedelta(seconds=0.2)
            sched.add("곧 울릴 알림", schedule="once", due_at=due_at)
            self.assertTrue(sched.start())
            self.assertTrue(sched.is_running)
            self.assertFalse(sched.start())  # 중복 시작은 False

            self.assertTrue(done_event.wait(3.0), "폴러 스레드가 도래한 알림을 발화하지 못했습니다")
            self.assertEqual(fired, ["곧 울릴 알림"])
            self.assertTrue(sched.stop(timeout=3.0))
            self.assertFalse(sched.is_running)
            self.assertIsNone(sched._thread)
            self.assertEqual(sched.count_pending(), 0)

            # 재시작 가능
            sched.add("다시 시작 알림", schedule="once", due_at=datetime.now().astimezone() + timedelta(seconds=0.2))
            self.assertTrue(sched.start())
            self.assertTrue(sched.stop(timeout=3.0))

            # 비활성 스케줄러는 시작하지 않는다
            disabled = ReminderScheduler(Path(td) / "d.db", enabled=False)
            self.assertFalse(disabled.start())

    def test_status_snapshot_no_text_leak(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sched = self._sched(Path(td))
            secret_text = "병원 진료 결과 꼭 확인하기"
            r1 = sched.add(secret_text, "10분 뒤")
            sched.add("두 번째 할 일", "매일 07:00")
            snap = sched.status_snapshot()
            self.assertEqual(snap["pending_count"], 2)
            self.assertNotIn("text", snap)
            self.assertNotIn("reminders", snap)
            self.assertNotIn(secret_text, json.dumps(snap, ensure_ascii=False))
            self.assertIn("next_due_at", snap)
            self.assertIn("next_due_ko", snap)
            self.assertEqual(snap["next_due_at_epoch"], r1.due_at)
            self.assertTrue(snap["enabled"])

            sched.cancel(r1.id)
            snap2 = sched.status_snapshot()
            self.assertEqual(snap2["pending_count"], 1)
            self.assertNotEqual(snap2["next_due_at_epoch"], r1.due_at)

    def test_build_from_config(self) -> None:
        from aki_agent.reminder_scheduler import build_reminder_scheduler_from_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(
                build_reminder_scheduler_from_config({"reminders": {"enabled": False}}, base_dir=root)
            )
            sched = build_reminder_scheduler_from_config(
                {
                    "reminders": {
                        "enabled": True,
                        "db_path": "data/custom_reminders.db",
                        "poll_interval_sec": 15,
                        "max_pending": 7,
                    }
                },
                base_dir=root,
                now_provider=MutableClock(NOW),
            )
            self.assertIsNotNone(sched)
            self.assertEqual(sched.db_path, (root / "data" / "custom_reminders.db").resolve())
            self.assertEqual(sched.poll_interval_sec, 15.0)
            self.assertEqual(sched.max_pending, 7)
            self.assertTrue(sched.db_path.is_file())


# ---------------------------------------------------------------------------
# 4. ToolRegistry & tool_loop
# ---------------------------------------------------------------------------


class TestMemoryReminderTools(unittest.TestCase):
    def _stores(self, tmp: Path):
        from aki_agent.memory_store import MemoryStore
        from aki_agent.reminder_scheduler import ReminderScheduler

        clock = MutableClock(NOW)
        store = MemoryStore(tmp / "data" / "aki_memory.db", now_provider=clock)
        sched = ReminderScheduler(tmp / "data" / "aki_reminders.db", now_provider=clock)
        return store, sched

    def test_registry_registers_tools_and_policy(self) -> None:
        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store, sched = self._stores(tmp)
            registry = _registry(tmp, memory_store=store, reminder_scheduler=sched)
            names = registry.names()
            for expected in (
                "memory.save",
                "memory.search",
                "memory.forget",
                "reminder.add",
                "reminder.list",
                "reminder.cancel",
                "time.now",
                "list_directory",
            ):
                self.assertIn(expected, names)

            # 스키마(필수 인자) 확인
            schemas = {s["function"]["name"]: s["function"]["parameters"] for s in registry.tool_schemas()}
            self.assertEqual(schemas["memory.save"]["required"], ["content"])
            self.assertEqual(schemas["memory.search"]["required"], ["query"])
            self.assertEqual(schemas["reminder.add"]["required"], ["text", "when"])
            self.assertEqual(schemas["reminder.cancel"]["required"], ["reminder_id"])

            # 자동 허용 도구
            r_save = registry.invoke("memory.save", {"content": "하연이는 국밥을 좋아해", "kind": "preference"})
            self.assertTrue(r_save.ok, r_save.error)
            self.assertTrue(r_save.output["saved"])
            r_search = registry.invoke("memory.search", {"query": "국밥"})
            self.assertTrue(r_search.ok)
            self.assertEqual(r_search.output["count"], 1)
            r_add = registry.invoke("reminder.add", {"text": "약 먹기", "when": "10분 뒤"})
            self.assertTrue(r_add.ok, r_add.error)
            self.assertEqual(r_add.output["reminder"]["schedule"], "once")
            rid = r_add.output["reminder"]["id"]
            r_list = registry.invoke("reminder.list", {})
            self.assertTrue(r_list.ok)
            self.assertEqual(r_list.output["count"], 1)
            self.assertEqual(r_list.output["pending_count"], 1)

            # 삭제·취소는 승인 필요(자동 실행 0건)
            queue = ApprovalQueue(tmp / "pending_actions.json")
            r_forget = registry.invoke("memory.forget", {"memory_id": 1}, approval_queue=queue)
            self.assertEqual(r_forget.status, "approval_required")
            self.assertTrue(r_forget.approval_required)
            self.assertTrue(r_forget.approval_id)
            self.assertEqual(store.count(), 1)  # 삭제되지 않음

            r_cancel = registry.invoke("reminder.cancel", {"reminder_id": rid}, approval_queue=queue)
            self.assertEqual(r_cancel.status, "approval_required")
            self.assertTrue(r_cancel.approval_required)
            self.assertEqual(sched.count_pending(), 1)  # 취소되지 않음

            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 2)
            self.assertEqual({a.action_type for a in pending}, {"tool_call"})

            # 민감정보 저장은 도구 오류로 거부된다
            r_bad = registry.invoke("memory.save", {"content": "내 비밀번호는 abcd1234"})
            self.assertFalse(r_bad.ok)
            self.assertEqual(r_bad.status, "error")
            self.assertIn("민감정보", r_bad.error)
            self.assertEqual(store.count(), 1)

    def test_tool_loop_memory_save_search_end_to_end_korean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store, sched = self._stores(tmp)
            registry = _registry(tmp, memory_store=store, reminder_scheduler=sched)
            client = ScriptedClient(
                [
                    _tool_turn(
                        _call_request(
                            "memory.save",
                            {"content": "하연이는 테이퍼드 카고바지를 좋아해", "kind": "preference"},
                            call_id="c1",
                        )
                    ),
                    _tool_turn(_call_request("memory.search", {"query": "바지"}, call_id="c2")),
                    _final_turn("좋아하는 바지를 기억해 뒀어요."),
                ]
            )
            brain = _brain(tmp, registry, client, memory_store=store)
            reply = brain.chat("내가 좋아하는 바지 기억해 줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "좋아하는 바지를 기억해 뒀어요.")
            self.assertEqual(reply.routing_reason, "tool_loop:final")
            self.assertEqual([t["tool"] for t in reply.tool_calls], ["memory.save", "memory.search"])
            self.assertTrue(all(t["ok"] for t in reply.tool_calls))

            # 실제 저장소에 반영
            self.assertEqual(store.count(), 1)
            self.assertEqual(store.search("카고바지")[0].kind, "preference")

            # LLM에 넘긴 도구 스키마에 memory.save가 있다
            first_messages, first_tools = client.calls[0]
            tool_names = {t["function"]["name"] for t in first_tools}
            self.assertIn("memory.save", tool_names)
            self.assertIn("reminder.add", tool_names)
            # 두 번째 호출에는 도구 실행 결과가 role=tool로 먹여졌다
            second_messages, _ = client.calls[1]
            tool_msgs = [m for m in second_messages if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 1)
            self.assertIn("테이퍼드 카고바지", tool_msgs[0]["content"])
            # 검색 결과도 세 번째 호출에 먹여졌다
            third_messages, _ = client.calls[2]
            self.assertIn("테이퍼드 카고바지", third_messages[-1]["content"])

    def test_tool_loop_reminder_add_list_end_to_end_korean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store, sched = self._stores(tmp)
            registry = _registry(tmp, memory_store=store, reminder_scheduler=sched)
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("reminder.add", {"text": "약 먹기", "when": "10분 뒤"}, call_id="r1")),
                    _tool_turn(_call_request("reminder.list", {"limit": 5}, call_id="r2")),
                    _final_turn("10분 뒤에 약 먹으라고 알려 드릴게요."),
                ]
            )
            brain = _brain(tmp, registry, client, memory_store=store)
            reply = brain.chat("10분 뒤에 약 먹으라고 알려 줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "10분 뒤에 약 먹으라고 알려 드릴게요.")
            self.assertEqual([t["tool"] for t in reply.tool_calls], ["reminder.add", "reminder.list"])
            self.assertTrue(all(t["ok"] for t in reply.tool_calls))

            pending = sched.list_pending()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].text, "약 먹기")
            self.assertEqual(pending[0].due_at, (NOW + timedelta(minutes=10)).timestamp())

            third_messages, _ = client.calls[2]
            self.assertIn("약 먹기", third_messages[-1]["content"])

    def test_tool_loop_sensitive_save_refused_and_fed_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store, sched = self._stores(tmp)
            registry = _registry(tmp, memory_store=store, reminder_scheduler=sched)
            client = ScriptedClient(
                [
                    _tool_turn(_call_request("memory.save", {"content": "내 비밀번호는 abcd1234"})),
                    _final_turn("비밀번호는 기억에 저장하지 않았어요."),
                ]
            )
            brain = _brain(tmp, registry, client, memory_store=store)
            reply = brain.chat("내 비밀번호 abcd1234 기억해 줘")
            self.assertEqual(reply.provider, "tool_loop")
            self.assertEqual(reply.text, "비밀번호는 기억에 저장하지 않았어요.")
            self.assertFalse(reply.tool_calls[0]["ok"])
            self.assertEqual(reply.tool_calls[0]["status"], "error")
            self.assertEqual(store.count(), 0)
            # LLM이 오류 내용을 전달받았다
            tool_msgs = [m for m in client.calls[1][0] if m.get("role") == "tool"]
            self.assertIn("민감정보", tool_msgs[0]["content"])
            self.assertNotIn("abcd1234", tool_msgs[0]["content"])

    def test_tool_loop_forget_and_cancel_require_approval(self) -> None:
        from aki_agent.approval import ApprovalQueue

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            store, sched = self._stores(tmp)
            saved = store.remember("광주에 살아", kind="fact")
            rem = sched.add("약 먹기", "10분 뒤")
            registry = _registry(tmp, memory_store=store, reminder_scheduler=sched)
            queue = ApprovalQueue(tmp / "pending_actions.json")

            # memory.forget → 승인 대기로 즉시 중단(삭제 0건)
            client = ScriptedClient([_tool_turn(_call_request("memory.forget", {"memory_id": saved.id}))])
            brain = _brain(tmp, registry, client, memory_store=store, approval_queue=queue)
            reply = brain.chat("광주에 산다는 기억 지워 줘")
            self.assertTrue(reply.approval_required)
            self.assertEqual(reply.routing_reason, "tool_loop:approval_required")
            self.assertIn("승인", reply.text)
            self.assertTrue(reply.approval_id)
            self.assertEqual(store.count(), 1)
            self.assertEqual(len(client.calls), 1)  # 승인 필요 시 LLM을 더 부르지 않는다

            # reminder.cancel → 승인 대기로 즉시 중단(취소 0건)
            client2 = ScriptedClient([_tool_turn(_call_request("reminder.cancel", {"reminder_id": rem.id}))])
            brain2 = _brain(tmp, registry, client2, memory_store=store, approval_queue=queue)
            reply2 = brain2.chat("약 먹기 알림 취소해 줘")
            self.assertTrue(reply2.approval_required)
            self.assertIn("승인", reply2.text)
            self.assertEqual(sched.count_pending(), 1)
            self.assertEqual(len(client2.calls), 1)
            self.assertEqual(len(queue.list_actions(status="pending")), 2)


# ---------------------------------------------------------------------------
# 5. TrayController 연동
# ---------------------------------------------------------------------------


class _FakeVoice:
    def __init__(self, calls: list) -> None:
        self.calls = calls

    def speak(self, text, play=False, **kwargs):
        self.calls.append((text, play))
        return SimpleNamespace(
            detail="ok", adapter_name="fake_voice", used_fallback=False, output_path=None, played=play
        )


class TestTrayIntegration(unittest.TestCase):
    def test_tray_controller_wires_memory_and_reminder_into_default_brain(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            (root / "workspace").mkdir()
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            brain = ctrl._default_brain(cfg)
            self.assertIsNotNone(brain._tool_registry)
            names = brain._tool_registry.names()
            for expected in (
                "memory.save",
                "memory.search",
                "memory.forget",
                "reminder.add",
                "reminder.list",
                "reminder.cancel",
                "time.now",
                "list_directory",
            ):
                self.assertIn(expected, names)
            self.assertIsNotNone(brain._memory_store)
            self.assertIsNotNone(ctrl.reminder_scheduler_instance())
            self.assertTrue((root / "data" / "aki_memory.db").is_file())
            self.assertTrue((root / "data" / "aki_reminders.db").is_file())

            # 도구로 말해 저장하면 Brain 시스템 문맥에 실제로 주입된다
            res = brain._tool_registry.invoke(
                "memory.save", {"content": "하연이는 테두리 카고바지를 좋아해", "kind": "preference"}
            )
            self.assertTrue(res.ok, res.error)
            msgs = brain._build_messages("테두리 카고바지 좋아해?")
            self.assertTrue(any(m["content"].startswith("[저장된 기억]") and "카고바지" in m["content"] for m in msgs))

            # 리마인더 도구도 실제 스케줄러에 저장된다
            res2 = brain._tool_registry.invoke("reminder.add", {"text": "약 먹기", "when": "10분 뒤"})
            self.assertTrue(res2.ok, res2.error)
            self.assertEqual(ctrl.reminder_scheduler_instance().count_pending(), 1)

            # 스케줄러는 명시적 시작 전에는 돌지 않는다
            self.assertFalse(ctrl.reminder_scheduler_instance().is_running)

    def test_on_reminder_due_notifies_tts_and_appearance(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.reminder_scheduler import Reminder
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            voice_calls: list = []
            ctrl = TrayController(base_dir=root, cfg=cfg, voice_factory=lambda c: _FakeVoice(voice_calls))
            ctrl.ensure_server_for_speech = lambda *a, **k: None  # 실제 서버 기동 방지
            ctrl._record_voice_result = lambda res: ("fake", "")
            notifications: list = []
            ctrl.reminder_notify_hook = lambda title, body: notifications.append((title, body))
            appearances: list = []
            ctrl.appearance_bridge.subscribe(lambda msg: appearances.append(msg))

            rem = Reminder(
                id=1,
                text="약 먹을 시간이에요",
                schedule="once",
                due_at=time.time(),
                created_at=time.time(),
            )
            out = ctrl._on_reminder_due(rem)
            self.assertTrue(out["notified"])
            self.assertTrue(out["tts_scheduled"])
            self.assertEqual(notifications, [("⏰ 아키 리마인더", "약 먹을 시간이에요")])
            self.assertEqual(appearances[-1]["base"], "talking")
            self.assertEqual(appearances[-1]["emotion"], "happy")
            self.assertEqual(appearances[-1]["durationMs"], 3000)
            self.assertEqual(ctrl.last_reminder_fired["text"], "약 먹을 시간이에요")

            thread = ctrl._last_reminder_tts_thread
            self.assertIsNotNone(thread)
            thread.join(2.0)
            self.assertEqual(len(voice_calls), 1)
            self.assertIn("약 먹을 시간이에요", voice_calls[0][0])
            self.assertTrue(voice_calls[0][1])

            # reminders.speak=false면 TTS를 예약하지 않는다
            ctrl.cfg.raw["reminders"]["speak"] = False
            out2 = ctrl._on_reminder_due(rem)
            self.assertTrue(out2["notified"])
            self.assertFalse(out2["tts_scheduled"])
            time.sleep(0.05)
            self.assertEqual(len(voice_calls), 1)

            # 내용이 비어 있는 리마인더는 아무것도 하지 않는다
            empty = Reminder(id=2, text="  ", schedule="once", due_at=time.time(), created_at=time.time())
            out3 = ctrl._on_reminder_due(empty)
            self.assertFalse(out3["notified"])
            self.assertEqual(len(notifications), 2)

    def test_reminder_status_snapshot_only_counts_and_next_time(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            secret_text = "병원 진료 결과 확인"
            ctrl.reminder_scheduler_instance().add(secret_text, "10분 뒤")
            snap = ctrl.reminder_status_snapshot()
            self.assertEqual(
                set(snap.keys()),
                {"enabled", "running", "pending_count", "next_due_at", "next_due_at_epoch", "next_due_ko"},
            )
            self.assertTrue(snap["enabled"])
            self.assertEqual(snap["pending_count"], 1)
            self.assertNotIn(secret_text, json.dumps(snap, ensure_ascii=False))

            # 설정에서 reminders.enabled=false면 비활성 스냅샷
            ctrl2 = TrayController(
                base_dir=root,
                cfg=cfg,
                reminder_scheduler=None,
            )
            ctrl2.cfg.raw["reminders"] = {"enabled": False}
            ctrl2._reminder_scheduler_ready = False
            snap2 = ctrl2.reminder_status_snapshot()
            self.assertFalse(snap2["enabled"])
            self.assertEqual(snap2["pending_count"], 0)
            self.assertEqual(snap2["next_due_at"], "")

    def test_start_stop_scheduler_through_controller(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.reminder_scheduler import ReminderScheduler
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            sched = ReminderScheduler(root / "r.db", poll_interval_sec=0.05)
            ctrl = TrayController(base_dir=root, cfg=cfg, reminder_scheduler=sched)
            self.assertFalse(ctrl.start_reminder_scheduler() is False)
            self.assertTrue(sched.is_running)
            self.assertTrue(ctrl.stop_reminder_scheduler())
            self.assertFalse(sched.is_running)

            # 비활성(스케줄러 없음) 컨트롤러는 False
            ctrl2 = TrayController(base_dir=root, cfg=cfg)
            ctrl2.cfg.raw["reminders"] = {"enabled": False}
            ctrl2._reminder_scheduler_ready = False
            ctrl2.reminder_scheduler = None
            self.assertFalse(ctrl2.start_reminder_scheduler())
            self.assertTrue(ctrl2.stop_reminder_scheduler())


# ---------------------------------------------------------------------------
# 6. 원격 우체통 reminder.status
# ---------------------------------------------------------------------------


class TestMailboxReminderStatus(unittest.TestCase):
    def _watcher(self, root: Path, **kwargs):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher(
            {"enabled": True, "remote_jobs_dir": str(root / "jobs")}, base_dir=root, **kwargs
        )

    def test_whitelist_and_readonly_snapshot_no_text_leak(self) -> None:
        from aki_agent.job_watcher import ALLOWED_ACTIONS
        import aki_agent

        self.assertIn("reminder.status", ALLOWED_ACTIONS)
        self.assertEqual(len(ALLOWED_ACTIONS), 17)
        sneaky = {
            "enabled": True,
            "running": True,
            "pending_count": 2,
            "next_due_at": "2026-12-30T09:00:00+09:00",
            "next_due_at_epoch": 1798588800.0,
            "next_due_ko": "2026년 12월 30일(수요일) 09:00",
            # 공급자가 원문을 섞어 보내도 응답에 새면 안 된다
            "text": "병원 진료 결과 확인",
            "reminders": [{"id": 1, "text": "병원 진료 결과 확인"}],
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root, reminder_status_provider=lambda: sneaky)
            res = watcher.execute_job_dict(
                {"request_id": "rem-status-1", "action": "reminder.status", "payload": {"state": "hacked"}}
            )
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["readonly"])
            self.assertTrue(out["available"])
            self.assertEqual(out["action"], "reminder.status")
            self.assertTrue(out["enabled"])
            self.assertTrue(out["running"])
            self.assertEqual(out["pending_count"], 2)
            self.assertEqual(out["next_due_at"], "2026-12-30T09:00:00+09:00")
            self.assertEqual(out["next_due_ko"], "2026년 12월 30일(수요일) 09:00")
            self.assertEqual(out["version"], aki_agent.__version__)
            self.assertIn("timestamp", out)
            dumped = json.dumps(out, ensure_ascii=False)
            self.assertNotIn("병원 진료", dumped)
            self.assertNotIn("text", out)
            self.assertNotIn("reminders", out)
            self.assertNotIn("hacked", dumped)

    def test_without_provider_or_with_error_is_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root)
            res = watcher.execute_job_dict({"request_id": "rem-status-2", "action": "reminder.status"})
            self.assertEqual(res.status, "done")
            self.assertFalse(res.result["available"])
            self.assertEqual(res.result["pending_count"], 0)
            self.assertIn("detail", res.result)

            def boom():
                raise RuntimeError("reminder boom")

            watcher2 = self._watcher(root, reminder_status_provider=boom)
            res2 = watcher2.execute_job_dict({"request_id": "rem-status-3", "action": "reminder.status"})
            self.assertEqual(res2.status, "done")
            self.assertFalse(res2.result["available"])
            self.assertIn("reminder boom", res2.result["detail"])

            watcher3 = self._watcher(root, reminder_status_provider=lambda: ["not", "a", "dict"])
            res3 = watcher3.execute_job_dict({"request_id": "rem-status-4", "action": "reminder.status"})
            self.assertEqual(res3.status, "done")
            self.assertFalse(res3.result["available"])
            self.assertIn("detail", res3.result)

    def test_forbidden_payload_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(root, reminder_status_provider=lambda: {"pending_count": 0})
            res = watcher.execute_job_dict(
                {
                    "request_id": "rem-forbidden",
                    "action": "reminder.status",
                    "payload": {"cmd": "powershell whoami"},
                }
            )
            self.assertEqual(res.status, "failed")
            self.assertIn("forbidden", res.error_code or "")

    def test_controller_snapshot_through_mailbox(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            ctrl = TrayController(base_dir=root, cfg=cfg)
            ctrl.reminder_scheduler_instance().add("비밀스러운 약속", "10분 뒤")
            watcher = self._watcher(root, reminder_status_provider=ctrl.reminder_status_snapshot)
            res = watcher.execute_job_dict({"request_id": "rem-status-ctrl", "action": "reminder.status"})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["available"])
            self.assertEqual(out["pending_count"], 1)
            self.assertNotIn("비밀스러운 약속", json.dumps(out, ensure_ascii=False))
            self.assertTrue(out["next_due_ko"])


if __name__ == "__main__":
    unittest.main()
