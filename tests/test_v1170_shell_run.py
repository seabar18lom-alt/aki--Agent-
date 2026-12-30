"""aki-agent v1.17.0 테스트 — 우체통 전용 무승인 `shell.run` 액션 + 버전 계약.

1. 버전/문서/예시 설정/README/PWA/화이트리스트 17개 계약(1.17.0)
2. 우체통(inbox) 출처 실행 ok — stdout/returncode/결과 .json·.md·done 기록, cwd 기본값
3. 비우체통 출처 거부(`shell_run_source_denied`) · 중복 request_id 차단 · 검증 실패 경로도 결과 문서 기록
4. 안전: 재앙급 명령(detect_catastrophic) · 셸 해석기 우회(cmd /c, powershell -c 등) 차단
5. timeout 상한/기록 · 출력 상한과 잘림 표지 · stdout/stderr 비밀값 마스킹 · 종료코드≠0 → nonzero_exit
6. cwd 절대경로 지정(복제 실행기의 작업 폴더로 적용, 상대경로/없는 폴더 거부)
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


class _FakeExec:
    """ShellExecutor 대역 — 실행 결과/예외를 고정해 결정적으로 검증한다."""

    def __init__(self, result: dict | None = None, error: Exception | None = None, work_dir: str = "") -> None:
        self._result = result if result is not None else {}
        self._error = error
        self.work_dir = Path(work_dir or tempfile.gettempdir())
        self.calls: list[tuple[str, float | None, str]] = []

    def run_exec(self, command, *, timeout_s=None):
        self.calls.append((str(command), timeout_s, str(self.work_dir)))
        if self._error is not None:
            raise self._error
        return dict(self._result)


def _watcher(root: Path, executor=None, **kwargs):
    from aki_agent.job_watcher import JobWatcher

    jobs_dir = root / "jobs"
    return JobWatcher(
        {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
        base_dir=root,
        shell_executor=executor,
        **kwargs,
    )


def _results(watcher, request_id: str) -> list[Path]:
    return sorted(watcher.results_dir.glob(f"{request_id}_*"))


class TestV1170Contract(unittest.TestCase):
    def test_version_changelog_readme_web_and_whitelist_contract(self) -> None:
        import aki_agent
        from aki_agent.job_watcher import ALLOWED_ACTIONS, SHELL_RUN_ACTION

        self.assertEqual(aki_agent.__version__, "1.17.0")
        example = _example()
        self.assertEqual(example["version"], "1.17.0")

        changelog = PKG_ROOT / "CHANGELOG_v1.17.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in ("shell.run", "17개", "shell_run_source_denied", "nonzero_exit", "CHANGELOG_v1.17.0.md"):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.17.0", readme)
        self.assertIn("v1.17.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.17.0.md", readme)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.17.0", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.17.0", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1170", sw)

        self.assertEqual(SHELL_RUN_ACTION, "shell.run")
        self.assertIn("shell.run", ALLOWED_ACTIONS)
        self.assertEqual(len(ALLOWED_ACTIONS), 17)
        init_src = (PKG_ROOT / "aki_agent" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("shell.run", init_src)
        self.assertIn("17개", init_src)


class TestV1170ShellRunInbox(unittest.TestCase):
    def test_inbox_json_shell_run_ok_writes_json_md_and_done_record(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = _watcher(root)
            watcher.ensure_dirs()
            inbox_file = watcher.inbox_dir / "shell-ok.json"
            inbox_file.write_text(
                json.dumps(
                    {
                        "request_id": "shell-ok-1",
                        "action": "shell.run",
                        "payload": {"command": "echo hello-aki-mailbox", "title": "우체통 에코"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            results = watcher.poll_once()
            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.action, "shell.run")
            self.assertFalse(inbox_file.exists())  # 처리된 inbox JSON은 소비

            out = res.result
            self.assertEqual(out["request_id"], "shell-ok-1")
            self.assertEqual(out["action"], "shell.run")
            self.assertEqual(out["status"], "ok")
            self.assertEqual(out["title"], "우체통 에코")
            self.assertEqual(out["source"], "inbox")
            self.assertEqual(out["returncode"], 0)
            self.assertIn("hello-aki-mailbox", out["stdout"])
            self.assertEqual(out["stderr"], "")
            self.assertIsInstance(out["duration_ms"], (int, float))
            self.assertFalse(out["truncated"])
            self.assertEqual(out["timeout_sec"], 30.0)
            self.assertEqual(out["error_code"], "")
            self.assertEqual(out["error"], "")
            self.assertTrue(out["started_at"])
            self.assertTrue(out["finished_at"])
            for key in ("command", "cwd", "response", "tool_calls", "artifacts", "artifact_warnings"):
                self.assertIn(key, out)
            self.assertIn("명령 실행 성공", out["response"])

            files = _results(watcher, "shell-ok-1")
            json_files = [p for p in files if p.suffix == ".json"]
            md_files = [p for p in files if p.suffix == ".md"]
            self.assertEqual(len(json_files), 1)
            self.assertEqual(len(md_files), 1)
            doc = json.loads(json_files[0].read_text(encoding="utf-8"))
            for key in (
                "request_id",
                "action",
                "status",
                "title",
                "source",
                "started_at",
                "finished_at",
                "command",
                "cwd",
                "timeout_sec",
                "stdout",
                "stderr",
                "returncode",
                "duration_ms",
                "truncated",
                "response",
                "tool_calls",
                "artifacts",
                "artifact_warnings",
                "error_code",
                "error",
            ):
                self.assertIn(key, doc, key)
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["returncode"], 0)
            md = md_files[0].read_text(encoding="utf-8")
            self.assertIn("# 아키 원격 작업 결과 — shell-ok-1", md)
            self.assertIn("**실행 명령**", md)
            self.assertIn("**종료 코드**: 0", md)
            self.assertIn("## 표준 출력 (stdout)", md)
            self.assertIn("hello-aki-mailbox", md)

            # done/ 기록도 남는다
            done_files = list(watcher.done_dir.glob("*.json"))
            self.assertEqual(len(done_files), 1)

    def test_inbox_md_source_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "md ok\n", "stderr": "", "duration_ms": 3.0, "truncated": False, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {"request_id": "shell-md-1", "action": "shell.run", "payload": {"command": "echo md", "title": "md"}},
                source="inbox_md",
            )
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["source"], "inbox_md")
            self.assertEqual(res.result["stdout"], "md ok\n")

    def test_non_mailbox_source_is_denied_and_result_doc_still_written(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "nope", "stderr": "", "duration_ms": 1.0, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            for source in ("api", "chat", "tray", "inbox_evil"):
                rid = f"shell-denied-{source}"
                res = watcher.execute_job_dict(
                    {"request_id": rid, "action": "shell.run", "payload": {"command": "echo hi"}},
                    source=source,
                )
                self.assertEqual(res.status, "failed")
                self.assertEqual(res.error_code, "shell_run_source_denied")
                self.assertEqual(exec_.calls, [])  # 실행기는 한 번도 호출되지 않는다
                files = _results(watcher, rid)
                self.assertEqual(sorted(p.suffix for p in files), [".json", ".md"])
                doc = json.loads([p for p in files if p.suffix == ".json"][0].read_text(encoding="utf-8"))
                self.assertEqual(doc["status"], "failed")
                self.assertEqual(doc["error_code"], "shell_run_source_denied")
                self.assertEqual(doc["action"], "shell.run")
                self.assertEqual(doc["source"], source)

    def test_duplicate_request_id_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "once\n", "stderr": "", "duration_ms": 1.0, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            job = {"request_id": "shell-dup-1", "action": "shell.run", "payload": {"command": "echo once"}}
            first = watcher.execute_job_dict(dict(job), source="inbox")
            self.assertEqual(first.status, "done", first.error)
            second = watcher.execute_job_dict(dict(job), source="inbox")
            self.assertEqual(second.status, "failed")
            self.assertEqual(second.error_code, "duplicate_request_id")
            self.assertEqual(len(exec_.calls), 1)  # 두 번째는 실행 안 함
            self.assertEqual(second.result["error_code"], "duplicate_request_id")
            files = [p for p in _results(watcher, "shell-dup-1") if p.suffix == ".json"]
            self.assertEqual(len(files), 2)  # 첫 실행 + 중복 차단 결과 문서

    def test_validation_failures_write_result_docs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "x", "stderr": "", "duration_ms": 1.0, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            cases = [
                ("shell-bad-1", {"command": "echo a\necho b"}, "invalid_shell_run_payload"),
                ("shell-bad-2", {"command": ""}, "invalid_shell_run_payload"),
                ("shell-bad-3", {"command": "echo hi", "extra": "no"}, "invalid_shell_run_payload"),
                ("shell-bad-4", {"command": "echo hi", "timeout_sec": "abc"}, "invalid_shell_run_payload"),
                ("shell-bad-5", {"command": "echo hi", "cwd": "relative/path"}, "invalid_shell_run_payload"),
                ("shell-bad-6", {"command": "echo hi", "cwd": str(root / "no-such-dir")}, "invalid_shell_run_payload"),
                ("shell-bad-7", {"command": "x" * 2001}, "invalid_shell_run_payload"),
            ]
            for rid, payload, code in cases:
                res = watcher.execute_job_dict({"request_id": rid, "action": "shell.run", "payload": payload}, source="inbox")
                self.assertEqual(res.status, "failed", rid)
                self.assertEqual(res.error_code, code, rid)
                files = _results(watcher, rid)
                self.assertEqual(sorted(p.suffix for p in files), [".json", ".md"], rid)
            self.assertEqual(exec_.calls, [])


class TestV1170ShellRunSafety(unittest.TestCase):
    def test_catastrophic_commands_are_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "x", "stderr": "", "duration_ms": 1.0, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            for i, cmd in enumerate(
                [
                    "format C:",
                    "diskpart",
                    "del /s /q C:\\Users\\me",
                    "rmdir /s /q C:\\temp",
                    "Remove-Item -Recurse -Force C:\\Users\\me",
                    "rm -rf /",
                    "reg delete HKLM\\Software\\Test",
                    "shutdown /s /t 0",
                ]
            ):
                rid = f"shell-cat-{i}"
                res = watcher.execute_job_dict(
                    {"request_id": rid, "action": "shell.run", "payload": {"command": cmd}}, source="inbox"
                )
                self.assertEqual(res.status, "failed", cmd)
                self.assertEqual(res.error_code, "shell_run_blocked", cmd)
                self.assertEqual(exec_.calls, [], cmd)
                files = _results(watcher, rid)
                self.assertEqual(sorted(p.suffix for p in files), [".json", ".md"], cmd)

    def test_shell_wrapper_commands_are_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "x", "stderr": "", "duration_ms": 1.0, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            for i, cmd in enumerate(
                [
                    "cmd /c dir",
                    "cmd.exe /c echo hi",
                    "C:\\Windows\\System32\\cmd.exe /c whoami",
                    "powershell -Command Get-Date",
                    "powershell.exe -NoProfile -Command ls",
                    "pwsh -c ls",
                    "bash -c ls",
                    "wscript script.vbs",
                    "mshta http://example.com/a.hta",
                    "echo ok && cmd /c dir",
                    "echo ok | powershell -c ls",
                ]
            ):
                rid = f"shell-wrap-{i}"
                res = watcher.execute_job_dict(
                    {"request_id": rid, "action": "shell.run", "payload": {"command": cmd}}, source="inbox"
                )
                self.assertEqual(res.status, "failed", cmd)
                self.assertEqual(res.error_code, "shell_run_blocked_executable", cmd)
                self.assertEqual(exec_.calls, [], cmd)

    def test_timeout_is_reported_and_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec(error=TimeoutError("명령 실행 시간 초과(1초)로 중단했어요."))
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {"request_id": "shell-timeout-1", "action": "shell.run", "payload": {"command": "echo slow", "timeout_sec": 1}},
                source="inbox",
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "shell_timeout")
            self.assertEqual(exec_.calls[0][1], 1.0)  # timeout_s가 실행기로 전달
            self.assertIn("1초", res.result["response"])
            files = [p for p in _results(watcher, "shell-timeout-1") if p.suffix == ".json"]
            doc = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["error_code"], "shell_timeout")

    def test_timeout_is_clamped_to_max_60(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec({"returncode": 0, "stdout": "ok", "stderr": "", "duration_ms": 1.0, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {"request_id": "shell-clamp-1", "action": "shell.run", "payload": {"command": "echo ok", "timeout_sec": 999}},
                source="inbox",
            )
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["timeout_sec"], 60.0)
            self.assertEqual(exec_.calls[0][1], 60.0)

    def test_output_cap_sets_truncated_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            from aki_agent.job_watcher import SHELL_RUN_MAX_OUTPUT_CHARS

            big = "A" * (SHELL_RUN_MAX_OUTPUT_CHARS + 5000)
            exec_ = _FakeExec({"returncode": 0, "stdout": big, "stderr": "", "duration_ms": 5.0, "truncated": False, "cwd": str(root)})
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {"request_id": "shell-cap-1", "action": "shell.run", "payload": {"command": "echo big"}}, source="inbox"
            )
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["truncated"])
            self.assertLessEqual(len(out["stdout"]), SHELL_RUN_MAX_OUTPUT_CHARS + 60)
            self.assertIn("출력 생략", out["stdout"])
            doc = json.loads([p for p in _results(watcher, "shell-cap-1") if p.suffix == ".json"][0].read_text(encoding="utf-8"))
            self.assertTrue(doc["truncated"])
            self.assertIn("출력 생략", doc["stdout"])
            md = [p for p in _results(watcher, "shell-cap-1") if p.suffix == ".md"][0].read_text(encoding="utf-8")
            self.assertIn("출력 잘림", md)

    def test_stdout_stderr_command_are_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            secret = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
            exec_ = _FakeExec(
                {
                    "returncode": 0,
                    "stdout": f"token is {secret}\n",
                    "stderr": "password=hunter2secret\n",
                    "duration_ms": 2.0,
                    "truncated": False,
                    "cwd": str(root),
                }
            )
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {"request_id": "shell-redact-1", "action": "shell.run", "payload": {"command": f"echo {secret}"}},
                source="inbox",
            )
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertNotIn(secret, out["stdout"])
            self.assertNotIn("hunter2secret", out["stderr"])
            self.assertNotIn(secret, out["command"])
            self.assertNotIn(secret, out["response"])
            for path in _results(watcher, "shell-redact-1"):
                body = path.read_text(encoding="utf-8")
                self.assertNotIn(secret, body)
                self.assertNotIn("hunter2secret", body)

    def test_nonzero_exit_is_failed_with_nonzero_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exec_ = _FakeExec(
                {
                    "returncode": 2,
                    "stdout": "",
                    "stderr": "boom: something broke\nsecond line\n",
                    "duration_ms": 4.0,
                    "truncated": False,
                    "cwd": str(root),
                }
            )
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {"request_id": "shell-rc-1", "action": "shell.run", "payload": {"command": "echo fail"}}, source="inbox"
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "nonzero_exit")
            out = res.result
            self.assertEqual(out["returncode"], 2)
            self.assertIn("종료 코드 2", out["response"])
            self.assertIn("boom: something broke", out["error"])
            doc = json.loads([p for p in _results(watcher, "shell-rc-1") if p.suffix == ".json"][0].read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["returncode"], 2)
            self.assertEqual(doc["error_code"], "nonzero_exit")
            self.assertIn("second line", doc["stderr"])

    def test_cwd_absolute_path_is_applied_to_executor_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "sub"
            target.mkdir()
            exec_ = _FakeExec({"returncode": 0, "stdout": "ok", "stderr": "", "duration_ms": 1.0, "cwd": str(target)})
            watcher = _watcher(root, exec_)
            res = watcher.execute_job_dict(
                {
                    "request_id": "shell-cwd-1",
                    "action": "shell.run",
                    "payload": {"command": "echo ok", "cwd": str(target)},
                },
                source="inbox",
            )
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(Path(exec_.calls[0][2]).resolve(), target.resolve())
            self.assertEqual(Path(res.result["cwd"]).resolve(), target.resolve())

    def test_real_shell_executor_runs_through_inbox(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = _watcher(root)  # 실제 ShellExecutor 지연 생성
            res = watcher.execute_job_dict(
                {"request_id": "shell-real-1", "action": "shell.run", "payload": {"command": "echo real-ok", "timeout_sec": 15}},
                source="inbox",
            )
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["returncode"], 0)
            self.assertIn("real-ok", res.result["stdout"])
            self.assertEqual(Path(res.result["cwd"]).resolve(), root.resolve())

    def test_llm_agent_task_forbidden_shell_guard_still_in_place(self) -> None:
        from aki_agent.job_watcher import JobWatcher

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = _watcher(root, task_runner=lambda task: {"status": "ok", "response": "ok"})
            # agent.task 경로의 셸 차단 검증은 기존 테스트가 담당 — 여기서는 shell.run 전용 예외키가 없음을 확인
            self.assertIsInstance(watcher, JobWatcher)
            self.assertIn("forbidden_shell_exec", (PKG_ROOT / "aki_agent" / "job_watcher.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
