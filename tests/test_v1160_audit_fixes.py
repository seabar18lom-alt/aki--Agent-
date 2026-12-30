"""aki-agent v1.18.1 테스트 — 정밀 점검 일괄 수정 (묶음 A·B·C·D + 실기기 추가 2건).

1. 묶음 A: 승인 origin 기록 · rc!=0 실패 판정 · 결과 인박스 · /api/chat approval_required ·
   /api/approvals/decide 응답 필드 · GET /api/approvals/result/<id> · LocalMemory 기록 · 웹 승인 회신 계약
2. 묶음 B: 24시간 세션 토큰 sha256 해시 디스크 영속화(평문 금지) · 서버 재생성 후 유지 · 만료 거부 · 1회용 PIN 메모리 전용
3. 묶음 C: list_directory 홈 루트 · file.mkdir · PowerShell cmdlet 감지 · ~/Desktop 홈 경로 치환 ·
   shell.read 화이트리스트 확장 · collect_disk_stats/format · InstantRouter 저장공간/네트워크/프로세스/배터리 ·
   중국어·일본어·영어 응답 한국어 1회 재요청
4. 묶음 D: TTS 발음 정규화(normalize_ko_tts_text) · 캡처 실패 사유 노출 · 웹/Android UX 계약
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PKG_ROOT = Path(__file__).resolve().parent.parent


def _shell_cmd(text: str) -> str:
    if os.name == "nt":
        return f"echo {text}"
    return f"printf '%s\\n' {text}"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


class _ScriptedClient:
    """tool_loop 테스트용 스크립트 클라이언트(턴 목록을 순서대로 반환)."""

    provider = "scripted"
    model_name = "mock-model"

    def __init__(self, turns):
        self._turns = list(turns)
        self.calls = []

    def complete(self, messages, tools):
        from aki_agent.tool_loop import ToolTurn

        self.calls.append([dict(m) for m in messages])
        idx = min(len(self.calls) - 1, len(self._turns) - 1)
        turn = self._turns[idx]
        if isinstance(turn, ToolTurn):
            return turn
        return ToolTurn(text=str(turn), raw_assistant={"role": "assistant", "content": str(turn)})

    def assistant_message(self, turn):
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {"role": "tool", "content": content, "tool_name": call.name}


def _call_turn(name, args):
    from aki_agent.tool_loop import ToolCallRequest, ToolTurn

    return ToolTurn(
        text="",
        tool_calls=[ToolCallRequest(name=name, arguments=dict(args), call_id="c1")],
        raw_assistant={"role": "assistant", "content": "", "tool_calls": []},
    )


# --------------------------------------------------------------------------- 계약


class TestV1160Contract(unittest.TestCase):
    def test_version_changelog_readme_web_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.18.1")
        self.assertEqual(_example()["version"], "1.18.1")

        changelog = PKG_ROOT / "CHANGELOG_v1.16.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "approval_results.json",
            "nonzero_exit",
            "remote_sessions.json",
            "file.mkdir",
            "normalize_ko_tts_text",
            "~/Desktop",
            "Desktop",
            "영어",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.18.1", readme)
        self.assertIn("v1.18.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.16.0.md", readme)

        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("aki-agent v1.18.1", index)
        self.assertIn(">v1.18.1<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads((PKG_ROOT / "web" / name).read_text(encoding="utf-8"))
            self.assertIn("v1.18.1", manifest["description"])
        sw = (PKG_ROOT / "web" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("aki-remote-najeon-v1181", sw)


# --------------------------------------------------------------------------- 묶음 A


class TestBundleAApprovalResultPipeline(unittest.TestCase):
    def _fresh(self):
        td = tempfile.TemporaryDirectory()
        tmp = Path(td.name)
        from aki_agent.approval import ApprovalQueue

        queue = ApprovalQueue(tmp / "pending_actions.json")
        return td, tmp, queue

    def _enqueue_shell(self, queue, command: str, origin: dict | None = None):
        payload = {
            "tool": "shell.exec",
            "args": {"command": command},
            "risk_level": "high_risk",
            "reason": "셸 명령 실행은 승인이 필요합니다.",
            "matched_rule": "high_risk",
        }
        if origin is not None:
            payload["origin"] = origin
        return queue.enqueue("tool_call", "도구 'shell.exec' 실행 승인 요청", payload)

    def test_approve_rc0_success_stdout_excerpt_and_inbox(self) -> None:
        from aki_agent.approval_runner import ApprovalRunner, get_approval_result
        from aki_agent.shell_tool import ShellExecutor

        td, tmp, queue = self._fresh()
        try:
            shell = ShellExecutor({"shell_enabled": True, "shell_timeout_sec": 5, "file_roots": [str(tmp)]}, base_dir=tmp)
            runner = ApprovalRunner(queue, shell_executor=shell, base_dir=tmp)
            origin = {"channel": "remote_chat", "user_text": "확인해줘", "want_speak": True}
            a = self._enqueue_shell(queue, _shell_cmd("approval-ok-1160"), origin=origin)
            res = runner.decide(a.action_id, "approve")
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["success"], res)
            self.assertTrue(res["executed"])
            self.assertEqual(res["error_code"], "")
            self.assertIn("approval-ok-1160", res["result_text"])
            self.assertIn("명령 실행 완료", res["result_text"])
            self.assertIn("approval-ok-1160", res["stdout_excerpt"])
            self.assertIn("approval-ok-1160", res["output_excerpt"])
            self.assertEqual(res["origin"]["channel"], "remote_chat")
            self.assertEqual(res["origin"]["user_text"], "확인해줘")
            self.assertTrue(res["chat_message"].startswith("✅"), res["chat_message"])

            inbox = tmp / "data" / "approval_results.json"
            self.assertTrue(inbox.is_file())
            rec = get_approval_result(inbox, a.action_id)
            self.assertIsNotNone(rec)
            self.assertTrue(rec["success"])
            self.assertIn("approval-ok-1160", rec["stdout_excerpt"])
            self.assertEqual(rec["origin"]["channel"], "remote_chat")
        finally:
            td.cleanup()

    def test_approve_rc_nonzero_marks_failure_and_stderr_excerpt(self) -> None:
        from aki_agent.approval_runner import ApprovalRunner, get_approval_result

        class _FakeShell:
            def validate_exec_command(self, command):
                return command

            def execute_approved(self, q, action_id):
                return q.execute_approved(
                    action_id,
                    lambda _a: {
                        "returncode": 1,
                        "stdout": "",
                        "stderr": "New-Item : The term 'New-Item' is not recognized\nmore detail",
                        "duration_ms": 12,
                    },
                )

        td, tmp, queue = self._fresh()
        try:
            runner = ApprovalRunner(queue, shell_executor=_FakeShell(), base_dir=tmp)
            a = self._enqueue_shell(queue, "New-Item -ItemType Directory C:\\Users\\x\\Desktop\\게임")
            res = runner.decide(a.action_id, "approve")
            self.assertFalse(res["ok"])
            self.assertFalse(res["success"])
            self.assertTrue(res["executed"])
            self.assertEqual(res["error_code"], "nonzero_exit")
            self.assertIn("명령 실패 (종료 코드 1)", res["result_text"])
            self.assertIn("New-Item", res["result_text"])
            self.assertIn("New-Item : The term", res["stderr_excerpt"])
            self.assertIn("New-Item : The term", res["output_excerpt"])
            self.assertIn("⚠️", res["chat_message"])
            rec = get_approval_result(tmp / "data" / "approval_results.json", a.action_id)
            self.assertIsNotNone(rec)
            self.assertFalse(rec["success"])
            self.assertEqual(rec["error_code"], "nonzero_exit")
        finally:
            td.cleanup()

    def test_reject_and_blocked_recorded_in_inbox_with_chat_message(self) -> None:
        from aki_agent.approval_runner import ApprovalRunner, get_approval_result

        td, tmp, queue = self._fresh()
        try:
            runner = ApprovalRunner(queue, base_dir=tmp)
            a1 = self._enqueue_shell(queue, _shell_cmd("never"))
            rej = runner.decide(a1.action_id, "reject")
            self.assertTrue(rej["ok"])
            self.assertFalse(rej["success"])
            self.assertIn("거부", rej["chat_message"])
            a2 = self._enqueue_shell(queue, "format C:")
            blocked = runner.decide(a2.action_id, "approve")
            self.assertTrue(blocked["blocked"])
            self.assertFalse(blocked["success"])
            self.assertIn("차단", blocked["chat_message"])
            inbox = tmp / "data" / "approval_results.json"
            self.assertIsNotNone(get_approval_result(inbox, a1.action_id))
            rec2 = get_approval_result(inbox, a2.action_id)
            self.assertIsNotNone(rec2)
            self.assertTrue(rec2["blocked"])
        finally:
            td.cleanup()

    def test_registry_invoke_records_sanitized_origin_in_pending_payload(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.tool_registry import RISK_HIGH_RISK, ToolRegistry, sanitize_origin

        td, tmp, queue = self._fresh()
        try:
            reg = ToolRegistry()
            reg.register(name="shell.exec", description="셸 실행", risk_level=RISK_HIGH_RISK, handler=lambda **_: "ok")
            origin = {
                "channel": "remote_chat",
                "user_text": "비밀번호 password=abc12345 를 확인해줘 " + "가" * 300,
                "want_speak": True,
                "extra_secret": "should-be-dropped",
            }
            res = reg.invoke("shell.exec", {"command": "echo hi"}, approval_queue=queue, origin=origin)
            self.assertTrue(res.approval_required)
            action = queue.get(res.approval_id)
            stored = action.payload["origin"]
            self.assertEqual(stored["channel"], "remote_chat")
            self.assertTrue(stored["want_speak"])
            self.assertNotIn("extra_secret", stored)
            self.assertNotIn("abc12345", stored["user_text"])
            self.assertLessEqual(len(stored["user_text"]), 200)
            self.assertEqual(sanitize_origin(None), {})
        finally:
            td.cleanup()

    def test_tool_loop_and_brain_pass_origin_to_approval_queue(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
        from aki_agent.tool_registry import RISK_HIGH_RISK, ToolRegistry
        from aki_agent.tool_loop import run_tool_loop

        td, tmp, queue = self._fresh()
        try:
            reg = ToolRegistry()
            reg.register(name="shell.exec", description="셸 실행", risk_level=RISK_HIGH_RISK, handler=lambda **_: "ok")
            client = _ScriptedClient([_call_turn("shell.exec", {"command": "echo hi"}), "한국어 최종"])
            outcome = run_tool_loop(
                [{"role": "user", "content": "폴더 만들어"}],
                reg,
                client,
                approval_queue=queue,
                origin={"channel": "remote_chat", "user_text": "폴더 만들어", "want_speak": True},
            )
            self.assertEqual(outcome.status, "approval_required")
            self.assertTrue(outcome.approval_required)
            self.assertTrue(outcome.approval_id)
            action = queue.get(outcome.approval_id)
            self.assertEqual(action.payload["origin"]["user_text"], "폴더 만들어")

            mem = LocalMemory(tmp / "memory")
            tracker = DailyCostTracker(tmp / "api_usage.json", 0.5)
            client2 = _ScriptedClient([_call_turn("shell.exec", {"command": "echo hi"}), "한국어 최종"])
            brain = Brain(
                {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b", "tool_loop": {"enabled": True}},
                {"identity": {"name_ko": "아키"}},
                mem,
                tracker,
                tool_loop_client=client2,
                tool_registry=reg,
                approval_queue=queue,
            )
            reply = brain.chat("PC 채팅 요청", origin={"channel": "pc_chat", "user_text": "PC 채팅 요청"})
            self.assertTrue(reply.approval_required)
            self.assertTrue(reply.approval_id)
            action2 = queue.get(reply.approval_id)
            self.assertEqual(action2.payload["origin"]["channel"], "pc_chat")
        finally:
            td.cleanup()

    def test_tray_record_approval_memory(self) -> None:
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stub = SimpleNamespace(cfg=SimpleNamespace(memory_dir=tmp / "memory", brain={}))
            TrayController._record_approval_memory(
                stub,
                {"action_id": "abc123", "chat_message": "✅ 셸 명령 실행 완료 — 명령 실행 완료 (종료 코드 0) · hi"},
            )
            text = (tmp / "memory" / "conversation.jsonl").read_text(encoding="utf-8")
            self.assertIn("[승인 결과]", text)
            self.assertIn("abc123" if "abc123" in text else "셸 명령 실행 완료", text)
            # action_id가 없으면 기록하지 않는다
            TrayController._record_approval_memory(stub, {"chat_message": "x"})
            self.assertEqual(text, (tmp / "memory" / "conversation.jsonl").read_text(encoding="utf-8"))

    def test_http_decide_result_fields_chat_approval_and_result_endpoint(self) -> None:
        import requests

        from aki_agent.approval import ApprovalQueue
        from aki_agent.approval_runner import ApprovalRunner
        from aki_agent.remote_api import RemoteAPIServer
        from aki_agent.shell_tool import ShellExecutor

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audio_dir = root / "outputs" / "audio"
            audio_dir.mkdir(parents=True)
            wav = audio_dir / "approval_1160.wav"
            wav.write_bytes(b"RIFF....WAVEfmt ")
            queue = ApprovalQueue(root / "pending_actions.json")
            shell = ShellExecutor({"shell_enabled": True, "shell_timeout_sec": 5, "file_roots": [str(root)]}, base_dir=root)
            runner = ApprovalRunner(queue, shell_executor=shell, base_dir=root)
            target = queue.enqueue(
                "tool_call",
                "도구 'shell.exec' 실행 승인 요청",
                {
                    "tool": "shell.exec",
                    "args": {"command": _shell_cmd("web-ok-1160")},
                    "risk_level": "high_risk",
                    "reason": "고위험",
                    "origin": {"channel": "remote_chat", "user_text": "웹에서 실행해줘", "want_speak": True},
                },
            )
            token = "test-token-v1181-abcdefghijklmnop"

            def chat_handler(msg: str, speak: bool):
                return {
                    "reply": "'shell.exec' 작업은 승인이 필요해요. (승인 번호: ab12cd34ef)",
                    "provider": "tool_loop",
                    "model": "qwen2.5:7b",
                    "voice_status": "음성 미요청",
                    "audio_file": "",
                    "approval_required": True,
                    "approval_id": "ab12cd34ef",
                }

            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                audio_dir=audio_dir,
                screenshot_dir=root / "shots",
                web_dir=PKG_ROOT / "web",
                chat_handler=chat_handler,
                approval_list_provider=runner.list_pending,
                approval_decider=runner.decide,
                approval_audio_handler=lambda text: str(wav),
                token=token,
                session_store_path=root / "data" / "remote_sessions_test.json",
            )
            with srv:
                base = srv.base_url
                auth = {"Authorization": f"Bearer {token}", "Origin": base}
                r_chat = requests.post(
                    f"{base}/api/chat", headers=auth, json={"message": "폴더 만들어", "speak": True}, timeout=5
                )
                self.assertEqual(r_chat.status_code, 200)
                body = r_chat.json()
                self.assertTrue(body["approval_required"])
                self.assertEqual(body["approval_id"], "ab12cd34ef")

                r_dec = requests.post(
                    f"{base}/api/approvals/decide",
                    headers=auth,
                    json={"action_id": target.action_id, "decision": "approve"},
                    timeout=5,
                )
                self.assertEqual(r_dec.status_code, 200, r_dec.text)
                dec = r_dec.json()
                for key in ("success", "ok", "error_code", "chat_message", "output_excerpt", "audio_url", "origin"):
                    self.assertIn(key, dec, key)
                self.assertTrue(dec["success"])
                self.assertTrue(dec["ok"])
                self.assertEqual(dec["error_code"], "")
                self.assertIn("web-ok-1160", dec["output_excerpt"])
                self.assertIn("✅", dec["chat_message"])
                self.assertEqual(dec["audio_url"], "/api/audio/approval_1160.wav")
                self.assertEqual(dec["origin"]["channel"], "remote_chat")
                self.assertEqual(dec["origin"]["user_text"], "웹에서 실행해줘")

                # GET /api/approvals/result/<action_id>
                r_res = requests.get(f"{base}/api/approvals/result/{target.action_id}", headers=auth, timeout=5)
                self.assertEqual(r_res.status_code, 200)
                rec = r_res.json()
                self.assertTrue(rec["ok"])
                self.assertTrue(rec["success"])
                self.assertIn("web-ok-1160", rec["stdout_excerpt"])
                self.assertEqual(rec["audio_url"], "/api/audio/approval_1160.wav")
                # 없는 결과/잘못된 id
                self.assertEqual(
                    requests.get(f"{base}/api/approvals/result/nope123456", headers=auth, timeout=5).status_code, 404
                )
                self.assertEqual(
                    requests.get(f"{base}/api/approvals/result/..%2Fsecret", headers=auth, timeout=5).status_code, 400
                )
                # 인증 없으면 401
                self.assertEqual(requests.get(f"{base}/api/approvals/result/{target.action_id}", timeout=5).status_code, 401)

    def test_web_assets_approval_result_ui_contract(self) -> None:
        app_js = (PKG_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (PKG_ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        for token in (
            "approvalResults",
            "handleApprovalResult",
            "playAuthenticatedAudio(res.audio_url)",
            "state.deciding",
            "state.sending",
            "approval_required",
            "appendBubble(\"aki\", text, meta, res.output_excerpt",
            "bubble-detail",
        ):
            self.assertIn(token, app_js, token)
        self.assertIn('id="approvalResults"', index)
        self.assertIn('id="lightbox"', index)
        self.assertNotIn("maximum-scale=1.0", index)
        self.assertIn("position: sticky", css)
        self.assertIn("html.apk body", css)
        self.assertIn(".lightbox", css)


# --------------------------------------------------------------------------- 묶음 B


class TestBundleBSessionPersistence(unittest.TestCase):
    def _server(self, root: Path, store: Path | None = None, token: str | None = None):
        from aki_agent.remote_api import RemoteAPIServer

        kwargs = dict(
            base_dir=root,
            audio_dir=root / "outputs" / "audio",
            screenshot_dir=root / "shots",
            web_dir=PKG_ROOT / "web",
            token=token,
        )
        if store is not None:
            kwargs["session_store_path"] = store
        return RemoteAPIServer({"enabled": True, "host": "127.0.0.1", "port": 0}, **kwargs)

    def test_session_survives_server_recreation_and_disk_has_no_plaintext(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv1 = self._server(root)
            tok = srv1.issue_session_token()
            store = root / "data" / "remote_sessions.json"
            self.assertTrue(store.is_file())
            raw = store.read_text(encoding="utf-8")
            self.assertNotIn(tok, raw)
            self.assertIn(hashlib.sha256(tok.encode("utf-8")).hexdigest(), raw)
            data = json.loads(raw)
            self.assertEqual(data["version"], 1)
            self.assertEqual(len(data["sessions"]), 1)
            self.assertGreater(data["sessions"][0]["expires_at"], 0)
            # 1회용 PIN은 디스크에 저장하지 않는다
            pin_info = srv1.issue_one_time_pin(60)
            self.assertNotIn(pin_info["pin"], store.read_text(encoding="utf-8"))

            # 같은 base_dir로 새 서버(앱 재시작과 동일) → 이전 세션 토큰이 그대로 통과한다
            srv2 = self._server(root)
            self.assertTrue(srv2._verify_token(tok))
            with srv2:
                r = requests.get(
                    f"{srv2.base_url}/api/status",
                    headers={"Authorization": f"Bearer {tok}"},
                    timeout=5,
                )
                self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse(srv2._verify_token("wrong-token-value"))

    def test_pair_http_issued_session_survives_restart_via_custom_store_path(self) -> None:
        import requests

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = root / "custom_dir" / "sessions.json"
            srv1 = self._server(root, store=store, token=None)
            pin_info = srv1.issue_one_time_pin(300)
            with srv1:
                base = srv1.base_url
                r = requests.post(
                    f"{base}/api/pair",
                    headers={"Origin": base},
                    json={"pin": pin_info["pin"]},
                    timeout=5,
                )
                self.assertEqual(r.status_code, 200, r.text)
                token = r.json()["token"]
            self.assertTrue(store.is_file())
            self.assertNotIn(token, store.read_text(encoding="utf-8"))
            # 1회용 PIN은 메모리 전용 — 디스크 어디에도 PIN 평문이 남지 않는다
            self.assertNotIn(pin_info["pin"], store.read_text(encoding="utf-8"))
            # 서버를 새로 만들어도(앱 재시작) 24시간 세션 토큰이 그대로 통과한다
            srv2 = self._server(root, store=store, token=None)
            self.assertTrue(srv2._verify_token(token))
            self.assertFalse(srv2.has_active_one_time_pin())

    def test_expired_sessions_rejected_and_pruned(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = root / "data" / "remote_sessions.json"
            store.parent.mkdir(parents=True)
            tok = "expired-session-token-value"
            payload = {
                "version": 1,
                "sessions": [
                    {"id": hashlib.sha256(tok.encode()).hexdigest(), "expires_at": 1.0},
                ],
            }
            store.write_text(json.dumps(payload), encoding="utf-8")
            srv = self._server(root)
            self.assertFalse(srv._verify_token(tok))
            self.assertEqual(json.loads(store.read_text(encoding="utf-8"))["sessions"], [])

    def test_max_session_tokens_capped(self) -> None:
        from aki_agent import remote_api as ra

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = self._server(root)
            tokens = [srv.issue_session_token() for _ in range(ra.MAX_SESSION_TOKENS + 5)]
            self.assertEqual(len(srv._session_tokens), ra.MAX_SESSION_TOKENS)
            self.assertTrue(srv._verify_token(tokens[-1]))
            self.assertFalse(srv._verify_token(tokens[0]))
            data = json.loads((root / "data" / "remote_sessions.json").read_text(encoding="utf-8"))
            self.assertLessEqual(len(data["sessions"]), ra.MAX_SESSION_TOKENS)


# --------------------------------------------------------------------------- 묶음 C


class TestBundleCPathMkdirShell(unittest.TestCase):
    def test_legacy_allowed_roots_expands_to_home_and_lister_reaches_desktop(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tool_registry import SafeDirectoryLister

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_home = root / "fakehome"
            (fake_home / "Desktop" / "게임").mkdir(parents=True)
            (root / "workspace").mkdir()
            with mock.patch.dict(os.environ, {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
                # 1) 구버전 설정 마이그레이션
                cfg_dir = root / "config"
                cfg_dir.mkdir()
                example = _example()
                (cfg_dir / "agent.example.json").write_text(json.dumps(example, ensure_ascii=False), encoding="utf-8")
                user = {"version": "1.15.4", "file_access": {"allowed_roots": ["workspace"]}}
                (cfg_dir / "agent.json").write_text(json.dumps(user, ensure_ascii=False), encoding="utf-8")
                cfg = load_config(base_dir=root, config_path=cfg_dir / "agent.json")
                self.assertIn("file_access.allowed_roots", cfg.migrations)
                roots = cfg.file_access["allowed_roots"]
                self.assertEqual(roots[0], "workspace")
                self.assertIn(str(fake_home.resolve()), [str(Path(r).resolve()) for r in roots[1:]])

                # 2) SafeDirectoryLister는 구버전 ["workspace"]에도 홈을 함께 허용
                lister = SafeDirectoryLister({"allowed_roots": ["workspace"]}, root)
                out = lister.list(str(fake_home / "Desktop"))
                names = [e["name"] for e in out["entries"]]
                self.assertIn("게임", names)
                # 3) tools.file_roots가 있으면 그 루트 우선
                lister2 = SafeDirectoryLister(
                    {"allowed_roots": ["workspace"]}, root, tools_cfg={"file_roots": [str(fake_home)]}
                )
                self.assertEqual(lister2.roots, [fake_home.resolve()])
                out2 = lister2.list(str(fake_home / "Desktop"))
                self.assertIn("게임", [e["name"] for e in out2["entries"]])
                # 민감 파일은 여전히 숨김
                (fake_home / "Desktop" / ".env").write_text("SECRET=1", encoding="utf-8")
                out3 = lister.list(str(fake_home / "Desktop"))
                self.assertNotIn(".env", [e["name"] for e in out3["entries"]])

    def test_file_mkdir_tool_creates_without_approval_and_blocks_unsafe(self) -> None:
        from aki_agent.approval import ApprovalQueue
        from aki_agent.file_tools import FILE_MKDIR_TOOL_NAME
        from aki_agent.tool_loop import build_assistant_tool_registry

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "workspace").mkdir()
            raw = {
                "brain": {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
                "file_access": {"enabled": True, "allowed_roots": ["workspace"]},
                "tools": {"disabled": [], "file_roots": [str(tmp / "workspace")]},
            }
            reg = build_assistant_tool_registry(raw, base_dir=tmp)
            self.assertIn(FILE_MKDIR_TOOL_NAME, reg.names())
            queue = ApprovalQueue(tmp / "pending.json")

            res = reg.invoke("file.mkdir", {"path": str(tmp / "workspace" / "바탕게임")}, approval_queue=queue)
            self.assertTrue(res.ok, res.error)
            self.assertTrue(res.output["created"])
            self.assertTrue((tmp / "workspace" / "바탕게임").is_dir())
            self.assertEqual(queue.list_actions(status="pending"), [])  # 승인 없이 실행

            again = reg.invoke("file.mkdir", {"path": str(tmp / "workspace" / "바탕게임")})
            self.assertTrue(again.ok)
            self.assertFalse(again.output["created"])
            self.assertTrue(again.output["exists"])

            # 상대경로도 허용 루트 안이면 생성
            rel = reg.invoke("file.mkdir", {"path": "하위/새폴더"})
            self.assertTrue(rel.ok, rel.error)
            self.assertTrue((tmp / "workspace" / "하위" / "새폴더").is_dir())

            # 안전 차단: .. 탈출 · 민감 이름 · 허용 루트 밖 절대경로 · 같은 이름의 파일
            for bad in ("../escape", ".ssh", "secrets", str(tmp / "outside")):
                r = reg.invoke("file.mkdir", {"path": bad})
                self.assertFalse(r.ok, bad)
            (tmp / "workspace" / "파일이름").write_text("x", encoding="utf-8")
            conflict = reg.invoke("file.mkdir", {"path": "파일이름"})
            self.assertFalse(conflict.ok)

    def test_powershell_detection_and_encoded_command(self) -> None:
        from aki_agent.shell_tool import looks_like_powershell_command, powershell_encoded_command_args

        for cmd in (
            "New-Item -ItemType Directory -Path C:\\Users\\me\\Desktop\\게임",
            "Get-ChildItem C:\\Users\\me\\Desktop",
            "Remove-Item C:\\temp\\a.txt",
            "& Get-PSDrive -PSProvider FileSystem",
        ):
            self.assertTrue(looks_like_powershell_command(cmd), cmd)
        for cmd in ("dir C:\\Users\\me", "echo hi", "mkdir 게임", "python --version"):
            self.assertFalse(looks_like_powershell_command(cmd), cmd)
        args = powershell_encoded_command_args("New-Item -Path 'C:\\a b\\c'")
        self.assertEqual(args[0], "powershell.exe")
        self.assertIn("-EncodedCommand", args)
        decoded = base64.b64decode(args[-1]).decode("utf-16-le")
        self.assertEqual(decoded, "New-Item -Path 'C:\\a b\\c'")

    def test_home_path_rewrite_for_shell_read_and_exec(self) -> None:
        from aki_agent.shell_tool import ShellExecutor, rewrite_home_paths

        home = Path.home()
        cases = {
            "dir ~/Desktop": f"dir {home}{os.sep}Desktop" if os.name == "nt" else f"dir {home}/Desktop",
            "Get-ChildItem ~\\Desktop": f"Get-ChildItem {home}/Desktop" if os.name != "nt" else f"Get-ChildItem {home}\\Desktop",
            "$HOME/Desktop": f"{home}/Desktop" if os.name != "nt" else f"{home}\\Desktop",
        }
        for src, expected in cases.items():
            out = rewrite_home_paths(src)
            self.assertEqual(Path(out.replace(os.sep, "/")) if False else out.replace("\\", "/"), expected.replace("\\", "/"), src)
        # 명시 home 인자(Windows 형태)
        self.assertEqual(
            rewrite_home_paths("dir ~/Desktop", home="C:\\Users\\seaba"), "dir C:\\Users\\seaba\\Desktop"
        )
        self.assertEqual(
            rewrite_home_paths("dir ~\\Documents", home="C:\\Users\\seaba"), "dir C:\\Users\\seaba\\Documents"
        )
        self.assertEqual(
            rewrite_home_paths("echo $HOME\\Desktop", home="C:\\Users\\seaba"), "echo C:\\Users\\seaba\\Desktop"
        )
        # shell.read: 허용 루트 안의 ~/Desktop 경로로 검증 통과
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ex = ShellExecutor({"file_roots": [str(tmp)]}, base_dir=tmp)
            res = ex.validate_exec_command("dir ~/Desktop")
            self.assertNotIn("~", res)
            self.assertIn("Desktop", res)
            # shell.exec 치환 전·후 재앙급 검사(rm -rf ~ 는 여전히 차단)
            with self.assertRaises(Exception):
                ex.validate_exec_command("rm -rf ~")

    def test_shell_read_whitelist_expanded_and_pipes_still_blocked(self) -> None:
        from aki_agent.shell_tool import ShellBlockedError, ShellExecutor

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ex = ShellExecutor({"file_roots": [str(tmp)]}, base_dir=tmp)
            for ok_cmd in (
                "Get-PSDrive -PSProvider FileSystem",
                "Get-Volume",
                "Get-NetIPAddress",
                "Get-NetIPConfiguration",
                "Get-CimInstance Win32_LogicalDisk",
                "Get-Date",
                "fsutil volume diskfree C:",
                "fsutil volume list",
                "ipconfig /all",
                "netsh wlan show interfaces",
            ):
                try:
                    ex.validate_read_command(ok_cmd)
                except Exception as exc:  # pragma: no cover
                    self.fail(f"{ok_cmd} should be allowed: {exc}")
            for bad_cmd in (
                "ipconfig /flushdns",
                "netsh advfirewall reset",
                "fsutil file delete C:\\a.txt",
                "Get-PSDrive | Select-Object Name",
                "Get-ChildItem C:\\ ; whoami",
                "fsutil volume diskfree C: & del x",
            ):
                with self.assertRaises(ShellBlockedError, msg=bad_cmd):
                    ex.validate_read_command(bad_cmd)

    def test_disk_stats_collector_and_formatter_and_system_stats_tool(self) -> None:
        from aki_agent.system_stats import collect_disk_stats, format_disk_stats_ko

        class _FakeUsage:
            def __init__(self, total, used, free, percent):
                self.total = total
                self.used = used
                self.free = free
                self.percent = percent

        class _FakePsutil:
            @staticmethod
            def disk_partitions(all=False):
                return [
                    SimpleNamespace(device="C:\\", fstype="NTFS", opts="rw,fixed"),
                    SimpleNamespace(device="D:\\", fstype="NTFS", opts="rw,fixed"),
                    SimpleNamespace(device="E:\\", fstype="", opts="cdrom"),
                ]

            @staticmethod
            def disk_usage(dev):
                if dev == "C:\\":
                    return _FakeUsage(476 * 1024**3, 252 * 1024**3, 224 * 1024**3, 53.0)
                return _FakeUsage(1000 * 1024**3, 400 * 1024**3, 600 * 1024**3, 40.0)

        disks = collect_disk_stats(psutil_mod=_FakePsutil)
        self.assertEqual(len(disks), 2)
        self.assertEqual(disks[0]["drive"], "C:\\")
        self.assertAlmostEqual(disks[0]["total_gb"], 476.0, places=1)
        text = format_disk_stats_ko(disks)
        self.assertIn("C: 전체 476GB", text)
        self.assertIn("남음 224GB", text)
        self.assertIn("53%", text)
        self.assertIn("D:", text)
        self.assertIn("읽을 수 없어요", format_disk_stats_ko([]))

        # system.stats 도구 출력에 disks 포함
        from aki_agent.tool_registry import build_default_tool_registry

        stats_provider = SimpleNamespace(get=lambda: {"cpu_percent": 10.0, "ram_percent": 40.0})
        reg = build_default_tool_registry(stats_provider=stats_provider)
        out = reg.invoke("system.stats").output
        self.assertEqual(out["cpu_percent"], 10.0)
        self.assertIn("disks", out)
        self.assertIsInstance(out["disks"], list)

    def test_instant_router_disks_network_process_battery_and_gpu_attr_deferral(self) -> None:
        from aki_agent.instant_router import InstantRouter, MAX_INSTANT_CHARS
        from aki_agent.system_stats import SystemStatsProvider

        self.assertEqual(MAX_INSTANT_CHARS, 96)
        router = InstantRouter(
            stats_provider=SystemStatsProvider(ttl_s=999.0, nvidia_smi_runner=lambda _t: ""),
            disk_collector=lambda: [
                {"drive": "C:\\", "total_gb": 476.0, "used_gb": 252.0, "free_gb": 224.0, "percent": 53.0},
                {"drive": "D:\\", "total_gb": 1000.0, "used_gb": 400.0, "free_gb": 600.0, "percent": 40.0},
            ],
            network_collector=lambda: [{"name": "Wi-Fi", "ipv4": ["192.168.0.10"], "tailscale_ipv6": []}],
            process_collector=lambda: [{"name": "chrome.exe", "memory_mb": 1234.0}, {"name": "Code.exe", "memory_mb": 800.0}],
            battery_collector=lambda: {"present": False},
        )
        ans = router.route("현재 pc 저장공간들 다 총 저장공간과 남은 저장공간 알려줘")
        self.assertIsNotNone(ans)
        self.assertEqual(ans.intent, "disks")
        self.assertIn("C: 전체 476GB", ans.text)
        self.assertIn("D:", ans.text)
        self.assertEqual(router.route("C 드라이브 용량 알려줘").intent, "disks")

        net = router.route("내 IP 주소 알려줘")
        self.assertIsNotNone(net)
        self.assertEqual(net.intent, "network")
        self.assertIn("192.168.0.10", net.text)

        proc = router.route("지금 실행 중인 프로세스 알려줘")
        self.assertIsNotNone(proc)
        self.assertEqual(proc.intent, "processes")
        self.assertIn("chrome.exe", proc.text)

        bat = router.route("배터리 상태 알려줘")
        self.assertIsNotNone(bat)
        self.assertEqual(bat.intent, "battery")
        self.assertIn("데스크톱", bat.text)

        # 사용량% 질문은 그대로 stats, 속성 질문(GPU 온도 등)은 즉답 보류 → LLM 상세 경로
        self.assertIsNone(router.route("GPU 온도 알려줘"))
        self.assertIsNone(router.route("CPU 몇 코어야"))
        self.assertEqual(router.route("CPU 사용량 알려줘").intent, "stats")

    def test_language_guard_detects_chinese_japanese_english_and_retries_once(self) -> None:
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
        from aki_agent.tool_loop import (
            KOREAN_FALLBACK_NOTICE,
            KOREAN_RETRY_INSTRUCTION,
            ensure_korean_text,
            is_non_korean_response,
            run_tool_loop,
        )
        from aki_agent.tool_registry import RISK_READ_ONLY, ToolRegistry

        self.assertTrue(is_non_korean_response("从提供的文件列表中，我找到了以下文件："))
        self.assertTrue(is_non_korean_response("ファイルが見つかりました。以下をご確認ください。"))
        self.assertTrue(
            is_non_korean_response(
                "It seems there was an error while trying to execute the `dir ~/Desktop` command. Please check the path."
            )
        )
        self.assertFalse(is_non_korean_response("바탕화면 폴더를 확인했어요. 총 3개가 있어요."))
        self.assertFalse(
            is_non_korean_response("`GPU` 사용량은 12%예요. 경로: C:\\Users\\seaba\\Desktop\\게임")
        )
        self.assertFalse(is_non_korean_response('{"action": "wait", "args": {"seconds": 0.1}, "reason": "대기"}'))

        # ensure_korean_text: 1회 재요청 성공 / 재요청도 실패하면 한국어 안내
        self.assertEqual(ensure_korean_text("It seems there was an error.", lambda _p: "다시 정리했어요."), "다시 정리했어요.")
        self.assertEqual(ensure_korean_text("It seems there was an error.", lambda _p: "Still English."), KOREAN_FALLBACK_NOTICE)

        # Brain._call_ollama: 영어 응답 → 한국어 1회 재요청
        calls = []

        class _Resp:
            def __init__(self, content):
                self._content = content

            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": self._content}}

        def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
            calls.append(json)
            if len(calls) == 1:
                return _Resp("It seems there was an error while trying to execute the `dir ~/Desktop` command.")
            return _Resp("바탕화면 경로를 찾지 못했어요. 다시 확인해 볼게요.")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            brain = Brain(
                {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
                {"identity": {"name_ko": "아키"}},
                LocalMemory(tmp / "memory"),
                DailyCostTracker(tmp / "usage.json", 0.5),
                http_post=fake_post,
                instant_router=False,
                tool_registry=None,
            )
            reply = brain.chat("바탕화면 확인해줘")
            self.assertEqual(len(calls), 2)
            self.assertIn(KOREAN_RETRY_INSTRUCTION, calls[1]["messages"][-1]["content"])
            self.assertIn("바탕화면 경로를 찾지 못했어요", reply.text)

            # 재요청도 영어면 짧은 한국어 안내로 대체
            calls.clear()

            def fake_post2(url, json=None, headers=None, timeout=None):  # noqa: A002
                calls.append(json)
                return _Resp("Sorry, I still cannot do that right now.")

            brain2 = Brain(
                {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
                {"identity": {"name_ko": "아키"}},
                LocalMemory(tmp / "memory2"),
                DailyCostTracker(tmp / "usage2.json", 0.5),
                http_post=fake_post2,
                instant_router=False,
            )
            reply2 = brain2.chat("안녕")
            self.assertEqual(len(calls), 2)
            self.assertEqual(reply2.text, KOREAN_FALLBACK_NOTICE)

        # tool_loop 최종 응답 가드: 영어 최종 → 클라이언트에 한국어 재요청 1회
        reg = ToolRegistry()
        reg.register(name="time.now", description="시각", risk_level=RISK_READ_ONLY, handler=lambda **_: {"k": "v"})
        client = _ScriptedClient(
            [
                "It seems there was an error while trying to execute the command.",
                "명령을 실행하지 못했어요. 다시 확인해 주세요.",
            ]
        )
        outcome = run_tool_loop([{"role": "user", "content": "확인해줘"}], reg, client)
        self.assertEqual(outcome.status, "final")
        self.assertEqual(len(client.calls), 2)
        self.assertIn("다시 확인해 주세요", outcome.text)
        self.assertIn(KOREAN_RETRY_INSTRUCTION, client.calls[1][-1]["content"])

    def test_prompt_rules_for_windows_home_paths_and_shell_cwd(self) -> None:
        from aki_agent.brain import build_system_prompt
        from aki_agent.tool_loop import build_tool_loop_guidance_ko

        prompt = build_system_prompt({"identity": {"name_ko": "아키"}})
        for token in ("~/Desktop", "절대경로", "shell.exec", "cd", "file.mkdir", "Desktop"):
            self.assertIn(token, prompt, token)
        guidance = build_tool_loop_guidance_ko()
        for token in ("~/Desktop", "절대경로", "shell.exec", "cd", "file.mkdir"):
            self.assertIn(token, guidance, token)


# --------------------------------------------------------------------------- 묶음 D


class TestBundleDMobileAndTts(unittest.TestCase):
    def test_normalize_ko_tts_text_pronunciation(self) -> None:
        from aki_agent.voice import normalize_ko_tts_text

        src = (
            "지금 PC 상태는 CPU 0%, RAM 14.1GB / 31.1GB (45%), "
            "GPU NVIDIA GeForce RTX 3060 · VRAM 2.7GB / 12.0GB 사용 (여유 9.1GB)예요."
        )
        out = normalize_ko_tts_text(src)
        self.assertIn("피씨", out)
        self.assertIn("씨피유 0%", out)
        self.assertIn("램 14.1기가바이트", out)
        self.assertIn("지피유 엔비디아 지포스 알티엑스 삼공육공", out)
        self.assertIn("브이램 2.7기가바이트", out)
        for leftover in ("CPU", "RAM", "GPU", "VRAM", "NVIDIA", "GeForce", "RTX", "GB"):
            self.assertNotIn(leftover, out, leftover)
        # 단어 경계 기준: 다른 단어 안의 글자열은 건드리지 않는다
        self.assertEqual(normalize_ko_tts_text("skip the programming"), "skip the programming")
        self.assertIn("아이피", normalize_ko_tts_text("IP 주소 알려줘"))
        self.assertIn("핀", normalize_ko_tts_text("PIN 482917"))
        self.assertIn("에이피아이", normalize_ko_tts_text("API 키"))
        self.assertIn("에스에스디", normalize_ko_tts_text("SSD 용량"))
        self.assertIn("오케이", normalize_ko_tts_text("OK 확인"))

    def test_voice_engine_speaks_normalized_text_but_keeps_display_text(self) -> None:
        from aki_agent.voice import SynthesisResult, TTSAdapter, VoiceEngine

        captured = {}

        class _CapAdapter(TTSAdapter):
            name = "cap"

            def synthesize(self, text, output_path):
                captured["text"] = text
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(b"RIFF")
                return SynthesisResult(text=text, output_path=output_path, adapter_name="cap")

        class _NoopPlayback:
            def play(self, path, blocking=True):
                return True

        with tempfile.TemporaryDirectory() as td:
            engine = VoiceEngine(
                {"auto_play": False},
                Path(td),
                adapter=_CapAdapter(),
                fallback_adapter=_CapAdapter(),
                playback=_NoopPlayback(),
            )
            display = "GPU 사용량은 12%이고 VRAM 2.7GB 남았어요."
            res = engine.speak(display, play=False)
            self.assertEqual(res.text, display)
            self.assertIn("지피유", captured["text"])
            self.assertIn("브이램 2.7기가바이트", captured["text"])
            self.assertNotIn("VRAM", captured["text"])

    def test_capture_failure_includes_skydive_reason(self) -> None:
        from aki_agent import remote_api
        from aki_agent.remote_api import RemoteAPIServer

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                screenshot_dir=root / "shots",
                token="tok",
            )

            class _BoomClient:
                def __init__(self, *a, **kw):
                    pass

                def screenshot(self, monitor=1):
                    raise RuntimeError("skydive endpoint unreachable 8766")

            import sys
            import types

            fake_mod = types.ModuleType("aki_agent.skydive")
            fake_mod.SkydiveClient = _BoomClient
            fake_mod.SkydiveConfig = lambda **kw: SimpleNamespace(**kw)
            with mock.patch.dict(sys.modules, {"aki_agent.skydive": fake_mod}):
                with mock.patch.dict(sys.modules, {"PIL": None, "PIL.ImageGrab": None}):
                    out = srv._default_capture_screen()
            self.assertFalse(out["ok"])
            self.assertEqual(out["error_code"], "capture_unavailable")
            self.assertIn("skydive endpoint unreachable 8766", out["error"])
            self.assertIn("Pillow", out["error"])

    def test_web_and_android_ux_contracts(self) -> None:
        app_js = (PKG_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        index = (PKG_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (PKG_ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        main_java = (PKG_ROOT / "android/app/src/main/java/com/aki/remote/MainActivity.java").read_text(encoding="utf-8")
        layout = (PKG_ROOT / "android/app/src/main/res/layout/activity_main.xml").read_text(encoding="utf-8")

        # 웹: 연결 끊김 배지·401 스크롤·KST 포맷·라이트박스·APK 감지
        self.assertIn('setConnBadge("연결 끊김", "err")', app_js)
        self.assertIn("authCard", app_js)
        self.assertIn("scrollIntoView", app_js)
        self.assertIn("formatKstTime", app_js)
        self.assertIn("Asia/Seoul", app_js)
        self.assertIn("openLightbox", app_js)
        self.assertIn("AkiRemoteAndroid", app_js)
        self.assertIn('id="lightboxImg"', index)
        self.assertIn('id="lightboxClose"', index)

        # Android: 토큰 동기화·채팅 로그 유지·UA 표식·플로팅 칩 투명도
        self.assertIn("verifyToken(baseUrl, webToken)", main_java)
        self.assertIn("putString(KEY_TOKEN, webToken)", main_java)
        self.assertIn("resumeWebView", main_java)
        self.assertIn("AkiRemoteAndroid", main_java)
        self.assertIn('android:alpha="0.82"', layout)


if __name__ == "__main__":
    unittest.main()
