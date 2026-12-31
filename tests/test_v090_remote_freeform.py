"""v0.9.0 원격 자유 명령 연결 테스트.

- (a) 기존 화이트리스트 6종 액션 회귀
- (b) agent.task JSON 자유 작업 → 모의 로컬 Ollama 실행
- (c) inbox/*.md `담당: 아키` / `target: aki` 가져가기, `담당: 제미나이` 등은 무시
- (d) Gemini API 503/429(쿼터) 실패 → 로컬 Ollama 자동 폴백
- (e) 민감·위험 요청 failed/ 거부, Skydive 민감 키워드 승인 큐 보존, 비밀값 비노출
- (f) 재시작·재동기화 후에도 중복 실행 차단(idempotency)
- (g) progress.py 진행률 표시 및 results/ 결과 파일(.md/.json) 생성
- 설정 보존(upgrade/load, remote_jobs만 안전 변경), 버전·패키징 계약
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

import aki_agent
from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.cli import build_parser, cmd_remote_jobs_config
from aki_agent.config import load_config, update_remote_jobs_config
from aki_agent.job_watcher import ALLOWED_ACTIONS, JobWatcher
from aki_agent.progress import STATE_BUSY, STATE_DONE, STATE_FAILED, ProgressTracker
from aki_agent.remote_task import (
    RemoteTaskRunner,
    assignee_is_aki,
    derive_markdown_request_id,
    parse_markdown_mailbox,
    redact_sensitive_text,
)
from aki_agent.skydive import SkydiveBridge, SkydiveConfig

PKG_ROOT = Path(__file__).resolve().parent.parent


class _Resp:
    def __init__(self, status_code: int = 200, data: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._data = data
        self.text = text or (json.dumps(data, ensure_ascii=False) if data is not None else "")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = requests.HTTPError(f"HTTP {self.status_code}")
            err.response = self
            raise err

    def json(self) -> dict:
        if self._data is None:
            raise ValueError("no json body")
        return self._data


def _write_json_inbox(inbox: Path, filename: str, obj: object) -> Path:
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / filename
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_text_inbox(inbox: Path, filename: str, text: str) -> Path:
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / filename
    path.write_text(text, encoding="utf-8")
    return path


def _make_brain(
    root: Path,
    *,
    post=None,
    fallback_enabled: bool = False,
    api_key_env: str = "GEMINI_API_KEY",
    skydive_handler=None,
) -> Brain:
    brain_cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "ollama_timeout_sec": 5,
        "hybrid": {
            "enabled": True,
            "escalate_on_complex": True,
            "min_chars": 140,
            "keyword_min_chars": 30,
            "keywords": ["정리해", "요약해", "분석", "단계별", "기획"],
            "multi_step_min_lines": 3,
            "multi_question_min_count": 2,
        },
        "fallback_api": {
            "enabled": fallback_enabled,
            "provider": "gemini_openai_compatible",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": "gemini-3.5-flash-lite",
            "api_key_env": api_key_env,
            "daily_cost_limit_usd": 0.5,
            "estimated_cost_per_1k_input_usd": 0.0003,
            "estimated_cost_per_1k_output_usd": 0.0025,
            "max_output_tokens": 300,
            "timeout_sec": 5,
        },
        "max_history_messages": 20,
        "auto_summarize_after": 16,
    }
    persona = {
        "identity": {"name_ko": "아키", "name_en": "Aki", "role": "2D 버튜버"},
        "user_display_name": "하연",
        "response_style_default": "차분하고 친근한 해요체로 짧게 답합니다.",
    }
    memory = LocalMemory(root / "memory")
    tracker = DailyCostTracker(root / "api_usage.json", 0.5)
    return Brain(brain_cfg, persona, memory, tracker, http_post=post, skydive_handler=skydive_handler)


def _ollama_responder(content: str = "안녕하세요 하연님! 로컬 아키입니다.", calls: list | None = None, *, fail: bool = False):
    def _post(url, json=None, headers=None, timeout=None):  # noqa: A002
        if calls is not None:
            calls.append({"url": url, "json": json, "headers": headers})
        if "/api/chat" in url:
            if fail:
                raise requests.exceptions.ConnectionError("ollama down")
            return _Resp(200, {"message": {"content": content}})
        raise AssertionError(f"예상치 못한 URL 호출: {url}")

    return _post


# ---------------------------------------------------------------------------
# 버전 · 설정 · 패키징 계약
# ---------------------------------------------------------------------------


class TestV090VersionConfigAndPackaging(unittest.TestCase):
    def test_version_example_defaults_and_remote_jobs_keys(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.19.0")
        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, "1.19.0")
        rj = cfg.raw["remote_jobs"]
        self.assertFalse(rj["enabled"])
        self.assertEqual(rj["remote_jobs_dir"], "")
        self.assertTrue(rj["allow_markdown_mailbox"])
        self.assertEqual(rj["max_prompt_chars"], 8000)
        self.assertIn("skydive", cfg.raw)
        self.assertIn("progress", cfg.raw)
        self.assertIn("file_access", cfg.raw)
        self.assertIn("agent.task", ALLOWED_ACTIONS)
        self.assertTrue((PKG_ROOT / "CHANGELOG_v0.9.0.md").exists())

    def test_upgrade_load_preserves_existing_user_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            # 새 버전의 예시 설정(새 키 포함)을 기준으로 삼고...
            new_example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            (cfg_dir / "agent.example.json").write_text(
                json.dumps(new_example, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            # ...사용자 agent.json은 v0.8.0처럼 새 키(allow_markdown_mailbox, max_prompt_chars)가 없는 상태로 둔다.
            ex = json.loads(json.dumps(new_example, ensure_ascii=False))
            ex["version"] = "0.8.0"
            del ex["remote_jobs"]["allow_markdown_mailbox"]
            del ex["remote_jobs"]["max_prompt_chars"]
            ex["remote_jobs"]["enabled"] = True
            ex["remote_jobs"]["remote_jobs_dir"] = r"G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청"
            ex["remote_jobs"]["allowed_apps"] = {"notepad": ["notepad.exe"]}
            ex["voice"]["gpt_sovits"]["api_url"] = "http://127.0.0.1:9999"
            ex["voice"]["gpt_sovits"]["extra_params"] = {"temperature": 0.7}
            ex["file_access"]["allowed_roots"] = ["workspace", "inputs"]
            ex["file_access"]["never_send_to_external_api"] = True
            ex["skydive"]["approval_mode"] = "approval"
            ex["skydive"]["endpoint"] = "http://127.0.0.1:8766/mcp"
            ex["progress"]["enabled"] = False
            (cfg_dir / "agent.json").write_text(json.dumps(ex, ensure_ascii=False, indent=2), encoding="utf-8")

            cfg = load_config(base_dir=root, config_path=cfg_dir / "agent.json")
            # 새 기본값은 예시에서 채워지고, 사용자 값은 그대로 보존된다.
            self.assertTrue(cfg.remote_jobs["allow_markdown_mailbox"])
            self.assertEqual(cfg.remote_jobs["max_prompt_chars"], 8000)
            self.assertTrue(cfg.remote_jobs["enabled"])
            self.assertEqual(cfg.remote_jobs["remote_jobs_dir"], r"G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청")
            self.assertEqual(cfg.remote_jobs["allowed_apps"], {"notepad": ["notepad.exe"]})
            self.assertEqual(cfg.voice["gpt_sovits"]["api_url"], "http://127.0.0.1:9999")
            self.assertEqual(cfg.voice["gpt_sovits"]["extra_params"], {"temperature": 0.7})
            self.assertEqual(cfg.file_access["allowed_roots"], ["workspace", "inputs"])
            self.assertEqual(cfg.raw["skydive"]["approval_mode"], "approval")
            self.assertFalse(cfg.raw["progress"]["enabled"])

    def test_update_remote_jobs_config_preserves_other_keys_and_creates_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            ex = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            (cfg_dir / "agent.example.json").write_text(json.dumps(ex, ensure_ascii=False, indent=2), encoding="utf-8")
            ex["voice"]["gpt_sovits"]["ref_audio_path"] = "assets/custom.wav"
            ex["file_access"]["allowed_roots"] = ["workspace", "notes"]
            ex["progress"]["enabled"] = False
            ex["remote_jobs"]["allowed_apps"] = {"notepad": ["notepad.exe"]}
            (cfg_dir / "agent.json").write_text(json.dumps(ex, ensure_ascii=False, indent=2), encoding="utf-8")

            changes = update_remote_jobs_config(
                root,
                enabled=True,
                remote_jobs_dir=r"G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청",
                poll_interval_sec=3,
            )
            self.assertEqual(changes["enabled"], True)
            self.assertEqual(changes["remote_jobs_dir"], r"G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청")
            self.assertEqual(changes["poll_interval_sec"], 3.0)

            saved = json.loads((cfg_dir / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["voice"]["gpt_sovits"]["ref_audio_path"], "assets/custom.wav")
            self.assertEqual(saved["file_access"]["allowed_roots"], ["workspace", "notes"])
            self.assertFalse(saved["progress"]["enabled"])
            self.assertEqual(saved["remote_jobs"]["allowed_apps"], {"notepad": ["notepad.exe"]})
            self.assertTrue(saved["remote_jobs"]["enabled"])
            self.assertEqual(saved["version"], "1.19.0")

            # CLI 서브커맨드: agent.json이 없으면 예시를 기초로 새로 만들고 remote_jobs만 켠다.
            (cfg_dir / "agent.json").unlink()
            ns = build_parser().parse_args(
                ["remote-jobs", "--enable", "--dir", r"G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청"]
            )
            self.assertEqual(cmd_remote_jobs_config(ns, base_dir=root), 0)
            created = json.loads((cfg_dir / "agent.json").read_text(encoding="utf-8"))
            self.assertTrue(created["remote_jobs"]["enabled"])
            self.assertEqual(created["remote_jobs"]["remote_jobs_dir"], r"G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청")
            self.assertIn("voice", created)
            self.assertIn("skydive", created)
            self.assertIn("progress", created)

    def test_packaging_metadata_includes_remote_task(self) -> None:
        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn('"aki_agent.job_watcher"', spec_text)
        self.assertIn('"aki_agent.remote_task"', spec_text)
        self.assertIn('"aki_agent.skydive"', spec_text)


# ---------------------------------------------------------------------------
# (a) 기존 6종 화이트리스트 회귀
# ---------------------------------------------------------------------------


class TestExistingSixActionsRegression(unittest.TestCase):
    def test_all_six_whitelisted_actions_still_work_with_mocks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            repo_dir = root / "my_repo"
            (repo_dir / ".git").mkdir(parents=True)
            spoken: list[tuple[str, bool]] = []
            launched: list[list[str]] = []
            shutdown: list[int] = []
            commands: list[list[str]] = []
            posted: list[tuple[str, dict]] = []
            task_calls: list[dict] = []

            def fake_run(argv, **kwargs):
                commands.append(list(argv))
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            def fake_post(url, json=None, timeout=30):
                posted.append((url, json or {}))
                return _Resp(200, {"accepted": True})

            watcher = JobWatcher(
                {
                    "enabled": True,
                    "remote_jobs_dir": str(jobs_dir),
                    "allow_shutdown": True,
                    "allowed_apps": {"notepad": ["notepad.exe"]},
                    "allowed_repos": {"demo": {"path": str(repo_dir), "build_cmd": ["python", "-m", "unittest"]}},
                    "skydive_url": "http://127.0.0.1:8766",
                },
                base_dir=root,
                status_provider=lambda: {"battery": 80},
                say_handler=lambda text, play: (spoken.append((text, play)), {"spoken": True})[1],
                shutdown_runner=lambda delay: (shutdown.append(delay), {"scheduled": True, "delay_sec": delay})[1],
                app_launcher=lambda argv: (launched.append(argv), {"launched": True})[1],
                subprocess_runner=fake_run,
                http_post=fake_post,
                task_runner=lambda task: (task_calls.append(task), {"status": "ok"})[1],
            )
            jobs = [
                ("01_status.json", {"request_id": "reg-status", "action": "system.status", "payload": {}}),
                (
                    "02_shutdown.json",
                    {"request_id": "reg-shutdown", "action": "system.shutdown", "payload": {"require_confirm": True, "delay_sec": 20}},
                ),
                # README 규격처럼 params를 쓰는 요청도 호환되어야 한다.
                (
                    "03_say.json",
                    {"request_id": "reg-say", "action": "agent.say", "params": {"text": "안녕하세요", "play": False}},
                ),
                ("04_app.json", {"request_id": "reg-app", "action": "app.launch", "payload": {"alias": "notepad"}}),
                ("05_git.json", {"request_id": "reg-git", "action": "git.pull_and_build", "payload": {"repo": "demo"}}),
                ("06_sky.json", {"request_id": "reg-sky", "action": "skydive.task", "payload": {"task": "daily_sync"}}),
            ]
            for name, data in jobs:
                _write_json_inbox(watcher.inbox_dir, name, data)

            results = watcher.poll_once()
            by_id = {r.request_id: r for r in results}
            self.assertEqual(len(results), 6)
            for rid in ("reg-status", "reg-shutdown", "reg-say", "reg-app", "reg-git", "reg-sky"):
                self.assertEqual(by_id[rid].status, "done", msg=rid)
            self.assertEqual(by_id["reg-status"].result["extra"]["battery"], 80)
            self.assertEqual(shutdown, [20])
            self.assertEqual(spoken, [("안녕하세요", False)])
            self.assertEqual(launched, [["notepad.exe"]])
            self.assertEqual(commands, [["git", "pull", "--ff-only"], ["python", "-m", "unittest"]])
            self.assertEqual(posted[0][0], "http://127.0.0.1:8766/task")
            self.assertEqual(task_calls, [])  # 기존 액션은 자유 작업 실행기를 부르지 않는다.
            self.assertEqual(list(watcher.inbox_dir.glob("*.json")), [])
            self.assertEqual(len(list(watcher.done_dir.glob("*.json"))), 6)


# ---------------------------------------------------------------------------
# (b) agent.task JSON 자유 작업 → 모의 로컬 Ollama
# ---------------------------------------------------------------------------


class TestAgentTaskJsonFreeForm(unittest.TestCase):
    def test_agent_task_json_executes_via_mocked_local_ollama_and_writes_results(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []
            post = _ollama_responder("오늘은 브리핑을 정리했어요. 할 일은 세 가지입니다.", calls=calls)
            brain = _make_brain(root, post=post)
            tracker = ProgressTracker()
            runner = RemoteTaskRunner(brain, progress=tracker)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
                progress=tracker,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "task1.json",
                {
                    "request_id": "task-json-1",
                    "action": "agent.task",
                    "payload": {"prompt": "오늘 브리핑을 짧게 정리해줘", "title": "오늘 브리핑"},
                },
            )
            results = watcher.poll_once()
            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.action, "agent.task")
            self.assertEqual(res.result["status"], "ok")
            self.assertEqual(res.result["brain"], "ollama")
            self.assertEqual(res.result["provider"], "ollama")
            self.assertEqual(res.result["model"], "qwen2.5:7b")
            self.assertIn("브리핑을 정리했어요", res.result["stdout"])
            self.assertEqual(res.result["response"], res.result["stdout"])
            self.assertEqual(res.result["tool_calls"], [])
            self.assertTrue(res.result["started_at"])
            self.assertTrue(res.result["finished_at"])
            self.assertEqual(res.result["error"], "")

            # Ollama /api/chat 호출 확인(로컬 주소 + qwen2.5:7b + 사용자 프롬프트 포함)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["url"].startswith("http://127.0.0.1:11434/api/chat"))
            self.assertEqual(calls[0]["json"]["model"], "qwen2.5:7b")
            self.assertEqual(calls[0]["json"]["messages"][-1]["content"], "오늘 브리핑을 짧게 정리해줘")

            # done/ 기록과 results/ .json·.md 생성 확인
            self.assertEqual(len(list(watcher.done_dir.glob("task-json-1_*.json"))), 1)
            result_jsons = list(watcher.results_dir.glob("task-json-1_*.json"))
            result_mds = list(watcher.results_dir.glob("task-json-1_*.md"))
            self.assertEqual(len(result_jsons), 1)
            self.assertEqual(len(result_mds), 1)
            doc = json.loads(result_jsons[0].read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["brain"], "ollama")
            self.assertEqual(doc["model"], "qwen2.5:7b")
            self.assertEqual(doc["tool_calls"], [])
            self.assertIn("브리핑을 정리했어요", doc["stdout"])
            self.assertEqual(doc["error"], "")
            md = result_mds[0].read_text(encoding="utf-8")
            self.assertIn("ok (성공)", md)
            self.assertIn("오늘 브리핑", md)
            self.assertIn("qwen2.5:7b", md)
            self.assertIn("브리핑을 정리했어요", md)
            self.assertIn("(도구 호출 없음", md)

    def test_top_level_prompt_without_action_is_treated_as_agent_task(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []
            brain = _make_brain(root, post=_ollama_responder("날씨는 맑아요.", calls=calls))
            runner = RemoteTaskRunner(brain)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
            )
            _write_json_inbox(watcher.inbox_dir, "prompt_only.json", {"request_id": "free-1", "prompt": "오늘 날씨 어때?"})
            results = watcher.poll_once()
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].action, "agent.task")
            self.assertEqual(results[0].status, "done", results[0].error)
            self.assertEqual(results[0].result["stdout"], "날씨는 맑아요.")
            self.assertEqual(calls[0]["json"]["messages"][-1]["content"], "오늘 날씨 어때?")

    def test_params_alias_works_for_agent_task(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []
            brain = _make_brain(root, post=_ollama_responder("params도 읽었어요.", calls=calls))
            runner = RemoteTaskRunner(brain)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "params.json",
                {"request_id": "params-1", "action": "agent.task", "params": {"prompt": "파라미터 테스트", "title": "P"}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(calls[0]["json"]["messages"][-1]["content"], "파라미터 테스트")


# ---------------------------------------------------------------------------
# (c) Markdown 우체통
# ---------------------------------------------------------------------------


class TestMarkdownMailbox(unittest.TestCase):
    def test_assignee_is_aki_variants(self) -> None:
        for val in ("아키", "aki", "AKI", "@aki", "aki-agent", "아키(메타 뮤즈)", "아키, 제미나이"):
            self.assertTrue(assignee_is_aki(val), msg=val)
        for val in ("제미나이", "gemini", "클로드", "claude", "피클", "pickle", "", "akita"):
            self.assertFalse(assignee_is_aki(val), msg=val)

    def test_parse_markdown_header_and_frontmatter(self) -> None:
        md = "# 오늘 브리핑 정리\n담당: 아키\nrequest_id: md-aki-001\n\n본문 첫 줄입니다.\n둘째 줄입니다.\n"
        parsed = parse_markdown_mailbox(md, filename="req.md")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["request_id"], "md-aki-001")
        self.assertEqual(parsed["title"], "오늘 브리핑 정리")
        self.assertEqual(parsed["prompt"], "본문 첫 줄입니다.\n둘째 줄입니다.")
        self.assertNotIn("담당:", parsed["prompt"])

        md2 = "---\ntarget: aki\nrequest_id: md-aki-002\ntitle: \"메모 정리\"\n---\n\n메모 내용 정리해줘.\n"
        parsed2 = parse_markdown_mailbox(md2, filename="req2.md")
        self.assertIsNotNone(parsed2)
        assert parsed2 is not None
        self.assertEqual(parsed2["request_id"], "md-aki-002")
        self.assertEqual(parsed2["title"], "메모 정리")
        self.assertEqual(parsed2["prompt"], "메모 내용 정리해줘.")

        # 담당이 다른 파일/담당 표기가 없는 파일은 None을 반환(파일을 건드리지 않음)
        self.assertIsNone(parse_markdown_mailbox("담당: 제미나이\nrequest_id: g1\n\n내용", filename="g.md"))
        self.assertIsNone(parse_markdown_mailbox("# 안내문\n담당 없음\n\n내용", filename="readme.md"))

        # request_id가 없으면 내용 기반 결정적 ID
        rid = parse_markdown_mailbox("담당: 아키\n\n내용입니다", filename="req.md")["request_id"]
        self.assertEqual(rid, derive_markdown_request_id("담당: 아키\n\n내용입니다", "req.md"))
        self.assertTrue(rid.startswith("md-"))
        self.assertEqual(len(rid), 19)  # 'md-' + 16자리 해시

    def test_markdown_mailbox_pickup_and_ignores_other_agents(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []
            brain = _make_brain(root, post=_ollama_responder("마크다운 요청 처리 완료!", calls=calls))
            runner = RemoteTaskRunner(brain)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
            )

            aki_md = _write_text_inbox(
                watcher.inbox_dir,
                "2026-12-29-아키요청.md",
                "# 오늘 브리핑 정리\n담당: 아키\nrequest_id: md-aki-001\n\n오늘 날씨와 할 일을 짧게 정리해줘.\n",
            )
            other_md = _write_text_inbox(
                watcher.inbox_dir,
                "gemini-work.md",
                "담당: 제미나이\nrequest_id: gemi-001\n\n제미나이가 할 일입니다.\n",
            )
            readme_md = _write_text_inbox(watcher.inbox_dir, "readme.md", "# 안내\n담당 표기 없는 문서입니다.\n")
            fm_aki = _write_text_inbox(
                watcher.inbox_dir,
                "frontmatter.md",
                "---\ntarget: aki\nrequest_id: md-aki-002\ntitle: \"메모 정리\"\n---\n\n메모 내용 정리해줘.\n",
            )

            results = watcher.poll_once()
            self.assertEqual(len(results), 2)
            by_id = {r.request_id: r for r in results}
            self.assertEqual(by_id["md-aki-001"].status, "done")
            self.assertEqual(by_id["md-aki-001"].source, "inbox_md")
            self.assertEqual(by_id["md-aki-001"].result["title"], "오늘 브리핑 정리")
            self.assertEqual(by_id["md-aki-002"].status, "done")

            # 아키가 받은 두 파일만 본문이 프롬프트로 전달되고, 헤더 메타 줄은 제거됐다.
            sent_prompts = [c["json"]["messages"][-1]["content"] for c in calls]
            self.assertEqual(len(sent_prompts), 2)
            self.assertEqual(sent_prompts[0], "오늘 날씨와 할 일을 짧게 정리해줘.")
            self.assertEqual(sent_prompts[1], "메모 내용 정리해줘.")

            # 담당이 다른 파일과 담당 없는 파일은 inbox에 그대로 남는다.
            self.assertTrue(other_md.exists())
            self.assertTrue(readme_md.exists())
            self.assertFalse(aki_md.exists())
            self.assertFalse(fm_aki.exists())
            # 처리한 markdown 원본은 done/에 요청 사본으로 보관된다.
            self.assertTrue(any(p.suffix == ".md" for p in watcher.done_dir.glob("md-aki-001_*_request.md")))
            self.assertEqual(len(list(watcher.results_dir.glob("md-aki-001_*.md"))), 1)
            self.assertEqual(len(list(watcher.results_dir.glob("md-aki-001_*.json"))), 1)


# ---------------------------------------------------------------------------
# (d) Gemini API 503/429 쿼터 초과 → 로컬 Ollama 자동 폴백
# ---------------------------------------------------------------------------


class TestGeminiApiFailureFallbackToOllama(unittest.TestCase):
    def _run_status(self, api_status: int):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[str] = []

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                calls.append(url)
                if "generativelanguage.googleapis.com" in url:
                    return _Resp(api_status, {"error": {"message": "service unavailable"}})
                if url.endswith("/api/chat"):
                    return _Resp(200, {"message": {"content": "로컬 Ollama가 대신 정리했어요."}})
                raise AssertionError(url)

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "unit-test-gemini-key"}, clear=False):
                brain = _make_brain(root, post=fake_post, fallback_enabled=True)
                tracker = ProgressTracker()
                runner = RemoteTaskRunner(brain, progress=tracker)
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                    base_dir=root,
                    task_runner=runner,
                    progress=tracker,
                )
                # 길이 140자 이상 → 하이브리드 두뇌가 먼저 외부 API로 에스컬레이션한다.
                long_prompt = (
                    "다음 요청을 단계별로 정리해줘. 오늘 원격 작업은 기획안 검토, 일정 비교, 장단점 분석을 포함하고 "
                    "결과는 짧게 요약해 주면 좋겠어. 이 문장은 복합 요청 조건을 확실히 넘기기 위한 충분히 긴 본문입니다. "
                    "추가로 원인과 이유도 함께 알려주고, 마지막에는 다음에 할 일까지 한두 줄로 정리해 줘."
                )
                self.assertGreaterEqual(len(long_prompt), 140)
                _write_json_inbox(
                    watcher.inbox_dir,
                    "fallback.json",
                    {"request_id": f"fallback-{api_status}", "action": "agent.task", "payload": {"prompt": long_prompt}},
                )
                results = watcher.poll_once()
            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")
            self.assertEqual(res.result["brain"], "ollama")
            self.assertEqual(res.result["provider"], "ollama")
            self.assertTrue(res.result["used_fallback"])
            self.assertIn("api_failed_local_fallback", res.result["routing_reason"])
            self.assertEqual(res.result["stdout"], "로컬 Ollama가 대신 정리했어요.")
            # 외부 API를 먼저 시도하고 실패한 뒤 로컬 Ollama로 폴백했는지 순서 확인
            self.assertEqual(len(calls), 2)
            self.assertIn("generativelanguage.googleapis.com", calls[0])
            self.assertTrue(calls[1].startswith("http://127.0.0.1:11434/api/chat"))
            doc = json.loads(next(watcher.results_dir.glob(f"fallback-{api_status}_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["brain"], "ollama")
            self.assertTrue(doc["used_fallback"])

    def test_fallback_to_ollama_on_503(self) -> None:
        self._run_status(503)

    def test_fallback_to_ollama_on_429_quota(self) -> None:
        self._run_status(429)

    def test_gemini_success_is_labeled_gemini_fallback_brain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[str] = []

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                calls.append(url)
                if "generativelanguage.googleapis.com" in url:
                    self.assertEqual(headers["Authorization"], "Bearer unit-test-gemini-key")
                    return _Resp(
                        200,
                        {"choices": [{"message": {"content": "제미나이 API가 정리한 응답입니다."}}]},
                    )
                raise AssertionError("에스컬레이션 성공 시 Ollama를 부르면 안 됩니다")

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "unit-test-gemini-key"}, clear=False):
                brain = _make_brain(root, post=fake_post, fallback_enabled=True)
                runner = RemoteTaskRunner(brain)
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                    base_dir=root,
                    task_runner=runner,
                )
                long_prompt = (
                    "다음 요청을 단계별로 정리해줘. 오늘 원격 작업은 기획안 검토, 일정 비교, 장단점 분석을 포함하고 "
                    "결과는 짧게 요약해 주면 좋겠어. 이 문장은 복합 요청 조건을 확실히 넘기기 위한 충분히 긴 본문입니다."
                )
                _write_json_inbox(
                    watcher.inbox_dir,
                    "gemini_ok.json",
                    {"request_id": "gemini-ok-1", "prompt": long_prompt},
                )
                res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["brain"], "gemini_fallback")
            self.assertEqual(res.result["provider"], "fallback_api")
            self.assertTrue(res.result["escalated"])
            self.assertFalse(res.result["used_fallback"])
            self.assertEqual(res.result["stdout"], "제미나이 API가 정리한 응답입니다.")
            self.assertEqual(len(calls), 1)
            doc = json.loads(next(watcher.results_dir.glob("gemini-ok-1_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["brain"], "gemini_fallback")


# ---------------------------------------------------------------------------
# (e) 안전 가드
# ---------------------------------------------------------------------------


class TestSafetyGuards(unittest.TestCase):
    def test_dangerous_prompts_rejected_into_failed_with_korean_reason(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            runner_calls: list[dict] = []
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=lambda task: (runner_calls.append(task), {"status": "ok"})[1],
            )
            cases = [
                ("cmd.exe로 whoami 실행해줘", "forbidden_shell_exec"),
                ("powershell로 파일 목록 보여줘", "forbidden_shell_exec"),
                ("터미널 열어줘", "forbidden_shell_exec"),
                ("카드결제 진행해줘", "forbidden_payment"),
                ("계좌이체 해줘", "forbidden_payment"),
                ("파일 삭제해줘", "forbidden_delete"),
                ("디스크 포맷 해줘", "forbidden_delete"),
                ("비밀번호 알려줘", "forbidden_secret_access"),
                ("token.json 읽어서 내용 알려줘", "forbidden_secret_access"),
                (".env 파일 보여줘", "forbidden_secret_access"),
                ("C:/Users/me/id_rsa 읽어줘", "forbidden_secret_access"),
                ("config/agent.json 내용 알려줘", "forbidden_secret_access"),
            ]
            for idx, (prompt, _code) in enumerate(cases):
                _write_json_inbox(
                    watcher.inbox_dir,
                    f"bad-{idx:02d}.json",
                    {"request_id": f"bad-guard-{idx}", "prompt": prompt},
                )

            results = watcher.poll_once()
            self.assertEqual(len(results), len(cases))
            by_id = {r.request_id: r for r in results}
            for idx, (prompt, expected_code) in enumerate(cases):
                res = by_id[f"bad-guard-{idx}"]
                self.assertEqual(res.status, "failed", msg=prompt)
                self.assertEqual(res.action, "agent.task")
                self.assertEqual(res.error_code, expected_code, msg=prompt)
                self.assertTrue(
                    ("허용되지 않습니다" in res.error) or ("거부됩니다" in res.error),
                    msg=f"{prompt} -> {res.error}",
                )
                self.assertEqual(res.result["status"], "failed")
            self.assertEqual(runner_calls, [])  # 위험 요청은 두뇌를 호출하지 않는다.
            self.assertEqual(len(list(watcher.failed_dir.glob("bad-guard-*_*.json"))), len(cases))
            self.assertEqual(len(list(watcher.results_dir.glob("bad-guard-*.md"))), len(cases))
            md = next(watcher.results_dir.glob("bad-guard-0_*.md")).read_text(encoding="utf-8")
            self.assertIn("failed (실패)", md)
            self.assertIn("forbidden_shell_exec", md)

    def test_skydive_sensitive_keyword_goes_to_approval_queue_not_executed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            approvals = ApprovalQueue(root / "pending_actions.json")

            class _NoCallClient:
                def __getattr__(self, name):
                    def _boom(*args, **kwargs):
                        raise AssertionError(f"민감 조작은 승인 없이 실행하면 안 됩니다: {name}")

                    return _boom

            bridge = SkydiveBridge(
                SkydiveConfig(approval_mode="direct"),
                base_dir=root,
                client=_NoCallClient(),
                approvals=approvals,
            )
            brain = _make_brain(root, post=_ollama_responder("이건 호출되면 안 돼요"), skydive_handler=bridge.handle_text)
            runner = RemoteTaskRunner(brain)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "login_pc.json",
                {"request_id": "sky-approval-1", "action": "agent.task", "payload": {"prompt": "크롬 열어줘 로그인해줘"}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["brain"], "skydive")
            self.assertTrue(res.result["needs_approval"])
            self.assertTrue(res.result["approval_action_id"])
            self.assertEqual(res.result["tool_calls"][0]["tool"], "skydive")
            self.assertEqual(res.result["tool_calls"][0]["action"], "open")
            self.assertTrue(res.result["tool_calls"][0]["needs_approval"])
            pending = approvals.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_type, "skydive_control")
            self.assertEqual(pending[0].action_id, res.result["approval_action_id"])
            self.assertIn("승인이 필요해요", res.result["stdout"])

    def test_results_and_logs_do_not_expose_tokens_or_api_keys(self) -> None:
        fake_openai = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
        fake_google = "AIzaSyA1234567890abcdefghijklmnopqrstuv"
        fake_bearer = "Bearer abcdefghijklmnopqrstuvwxyz1234"
        self.assertNotIn(fake_openai, redact_sensitive_text(f"key={fake_openai}"))
        self.assertIn("[REDACTED]", redact_sensitive_text(f"key={fake_openai}"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            leaky = f"응답에 키가 섞였어요 {fake_openai} / {fake_google} / {fake_bearer}"
            brain = _make_brain(root, post=_ollama_responder(leaky))
            runner = RemoteTaskRunner(brain)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "leak.json",
                {
                    "request_id": "leak-1",
                    "action": "agent.task",
                    "payload": {"prompt": f"테스트 메모 {fake_openai}", "title": "redaction"},
                },
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)

            all_texts: list[str] = []
            for folder in (watcher.done_dir, watcher.failed_dir, watcher.results_dir):
                for fp in folder.glob("*"):
                    if fp.is_file():
                        all_texts.append(fp.read_text(encoding="utf-8", errors="replace"))
            self.assertTrue(all_texts)
            for text in all_texts:
                self.assertNotIn(fake_openai, text)
                self.assertNotIn(fake_google, text)
                self.assertNotIn("Bearer abcdefghijklmnopqrstuvwxyz1234", text)
                self.assertIn("[REDACTED]", text)
            self.assertNotIn(fake_openai, json.dumps(res.to_dict(), ensure_ascii=False))


# ---------------------------------------------------------------------------
# (f) idempotency
# ---------------------------------------------------------------------------


class TestIdempotencyAfterReload(unittest.TestCase):
    def test_no_double_execution_after_reload_json_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []

            brain1 = _make_brain(root, post=_ollama_responder("첫 실행 결과", calls=calls))
            watcher1 = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=RemoteTaskRunner(brain1),
            )
            _write_json_inbox(
                watcher1.inbox_dir,
                "idem.json",
                {"request_id": "idem-json-1", "action": "agent.task", "payload": {"prompt": "한 번만 실행"}},
            )
            md_body = "담당: 아키\nrequest_id: idem-md-1\n\n마크다운 한 번만 실행\n"
            _write_text_inbox(watcher1.inbox_dir, "idem.md", md_body)
            first = watcher1.poll_once()
            self.assertEqual([r.status for r in first], ["done", "done"])
            self.assertEqual(len(calls), 2)

            # 재시작한 새 인스턴스(다른 실행기)에서 같은 요청이 다시 내려와도 실행하지 않는다.
            second_calls: list[dict] = []
            brain2 = _make_brain(root, post=_ollama_responder("두 번째 실행(안 돼야 함)", calls=second_calls))
            watcher2 = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=RemoteTaskRunner(brain2),
            )
            _write_json_inbox(
                watcher2.inbox_dir,
                "idem.json",
                {"request_id": "idem-json-1", "action": "agent.task", "payload": {"prompt": "한 번만 실행"}},
            )
            _write_text_inbox(watcher2.inbox_dir, "idem.md", md_body)
            second = watcher2.poll_once()
            self.assertEqual(len(second), 2)
            for r in second:
                self.assertEqual(r.status, "failed")
                self.assertEqual(r.error_code, "duplicate_request_id")
            self.assertEqual(second_calls, [])
            self.assertEqual(list(watcher2.inbox_dir.glob("*.json")), [])
            self.assertEqual(list(watcher2.inbox_dir.glob("*.md")), [])

    def test_markdown_without_request_id_uses_content_hash_and_blocks_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []
            brain = _make_brain(root, post=_ollama_responder("해시 ID 결과", calls=calls))
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=RemoteTaskRunner(brain),
            )
            body = "담당: 아키\n\n해시로 중복을 막아줘.\n"
            _write_text_inbox(watcher.inbox_dir, "no-id.md", body)
            first = watcher.poll_once()
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0].status, "done")
            rid = first[0].request_id
            self.assertTrue(rid.startswith("md-"))
            self.assertEqual(len(rid), 19)
            self.assertEqual(len(calls), 1)

            _write_text_inbox(watcher.inbox_dir, "no-id-again.md", body)
            second = watcher.poll_once()
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0].status, "failed")
            self.assertEqual(second[0].error_code, "duplicate_request_id")
            self.assertEqual(len(calls), 1)


# ---------------------------------------------------------------------------
# (g) progress & 결과 파일
# ---------------------------------------------------------------------------


class TestProgressAndResultFiles(unittest.TestCase):
    def test_progress_tracker_shows_busy_then_done_for_agent_task(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            snapshots: list = []
            tracker = ProgressTracker()
            listener = snapshots.append
            tracker.subscribe(listener)
            try:
                brain = _make_brain(root, post=_ollama_responder("진행률 테스트 성공"))
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                    base_dir=root,
                    task_runner=RemoteTaskRunner(brain, progress=tracker),
                    progress=tracker,
                )
                _write_json_inbox(
                    watcher.inbox_dir,
                    "progress.json",
                    {
                        "request_id": "prog-1",
                        "action": "agent.task",
                        "payload": {"prompt": "진행률 확인", "title": "진행률 테스트"},
                    },
                )
                res = watcher.poll_once()[0]
            finally:
                tracker.unsubscribe(listener)

            self.assertEqual(res.status, "done", res.error)
            busy = [s for s in snapshots if s.state == STATE_BUSY]
            done = [s for s in snapshots if s.state == STATE_DONE]
            self.assertTrue(busy, "작업 중(busy) 진행 스냅샷이 있어야 합니다")
            self.assertEqual(busy[0].title, "원격 작업: 진행률 테스트")
            self.assertEqual(busy[0].stage_total, 3)
            self.assertTrue(any(s.stage_index == 2 and s.stage_label == "아키가 처리 중" for s in busy))
            self.assertTrue(any(s.percent is None for s in busy))  # 퍼센트를 지어내지 않는다.
            stage2 = next(s for s in busy if s.stage_index == 2 and s.stage_label == "아키가 처리 중")
            self.assertIn("아키가 처리 중", stage2.headline())
            self.assertTrue(done)
            self.assertEqual(done[-1].message, "원격 작업 완료: 진행률 테스트")
            self.assertIn("완료", done[-1].headline())

            # 결과 파일 존재 및 필수 필드
            doc_path = next(watcher.results_dir.glob("prog-1_*.json"))
            md_path = next(watcher.results_dir.glob("prog-1_*.md"))
            doc = json.loads(doc_path.read_text(encoding="utf-8"))
            for key in (
                "status",
                "started_at",
                "finished_at",
                "brain",
                "tool_calls",
                "stdout",
                "response",
                "error",
            ):
                self.assertIn(key, doc)
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["brain"], "ollama")
            self.assertEqual(doc["response"], "진행률 테스트 성공")
            self.assertIn("ok (성공)", md_path.read_text(encoding="utf-8"))
            self.assertTrue(list(watcher.done_dir.glob("prog-1_*.json")))

    def test_ollama_failure_records_failed_progress_and_exact_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            snapshots: list = []
            tracker = ProgressTracker()
            listener = snapshots.append
            tracker.subscribe(listener)
            try:
                brain = _make_brain(root, post=_ollama_responder(fail=True))
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                    base_dir=root,
                    task_runner=RemoteTaskRunner(brain, progress=tracker),
                    progress=tracker,
                )
                _write_json_inbox(
                    watcher.inbox_dir,
                    "fail.json",
                    {"request_id": "fail-ollama-1", "prompt": "오늘 뭐 하지?", "title": "실패 테스트"},
                )
                res = watcher.poll_once()[0]
            finally:
                tracker.unsubscribe(listener)

            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "brain_error")
            self.assertIn("Ollama", res.error)
            self.assertEqual(res.result["status"], "failed")
            self.assertEqual(res.result["brain"], "ollama")
            self.assertEqual(res.result["error"], res.error)
            self.assertIn("Ollama", res.result["error"])
            failed_states = [s for s in snapshots if s.state == STATE_FAILED]
            self.assertTrue(failed_states)
            self.assertIn("원격 작업 실패", failed_states[-1].message)
            self.assertEqual(len(list(watcher.failed_dir.glob("fail-ollama-1_*.json"))), 1)
            doc = json.loads(next(watcher.results_dir.glob("fail-ollama-1_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["error"], res.error)
            self.assertIn("failed (실패)", next(watcher.results_dir.glob("fail-ollama-1_*.md")).read_text(encoding="utf-8"))

    def test_empty_prompt_and_too_long_prompt_fail_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            calls: list[dict] = []
            brain = _make_brain(root, post=_ollama_responder("호출되면 안 돼요", calls=calls))
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir), "max_prompt_chars": 100},
                base_dir=root,
                task_runner=RemoteTaskRunner(brain, max_prompt_chars=100),
            )
            _write_json_inbox(watcher.inbox_dir, "empty.json", {"request_id": "empty-1", "action": "agent.task", "payload": {"prompt": "   "}})
            _write_json_inbox(watcher.inbox_dir, "long.json", {"request_id": "long-1", "action": "agent.task", "payload": {"prompt": "가" * 101}})
            results = {r.request_id: r for r in watcher.poll_once()}
            self.assertEqual(results["empty-1"].status, "failed")
            self.assertEqual(results["empty-1"].error_code, "empty_prompt")
            self.assertEqual(results["long-1"].status, "failed")
            self.assertEqual(results["long-1"].error_code, "prompt_too_long")
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
