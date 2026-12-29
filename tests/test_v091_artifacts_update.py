"""v0.9.1 테스트 — ① 스크린샷 Drive(results/) 자동 복사 ② 원격 업데이트 agent.update.

- (a) 스크린샷 복사 → results/ + artifacts JSON/MD 링크
- (b) 이미지 아님·스크린샷 폴더 밖·심볼릭 링크 탈출·25MB 초과·원본 없음 → 안전 거부 + 경고
- (c) 복사 실패(디스크 오류) → 작업은 status ok 유지 + artifact_warnings 기록
- (d) skydive.task 응답의 스크린샷도 results/로 복사 + 결과 .json/.md 기록
- (e) agent.update check_only / 이미 최신 / 새 버전 핸드오버(results 먼저 기록) / URL 강제 차단
- (f) 실제 stage_update_for_launcher 경로: SHA-256 검증 + config/agent.json·persona.aki.json 보존
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

import aki_agent
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.job_watcher import ALLOWED_ACTIONS, JobWatcher
from aki_agent.remote_task import (
    DEFAULT_MAX_ARTIFACT_BYTES,
    SCREENSHOT_EXTENSIONS,
    collect_result_screenshot_paths,
    copy_screenshot_artifacts,
    extract_screenshot_paths,
    render_result_markdown,
    resolve_screenshot_dir,
)

PKG_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_URL = "https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest"
JPG_BYTES = b"\xff\xd8\xff\xe0JFIF\x00\x01small"


class _Resp:
    def __init__(self, status_code: int = 200, data: dict | None = None, content: bytes = b"") -> None:
        self.status_code = status_code
        self._data = data
        self.content = content
        self.headers = {"Content-Length": str(len(content))} if content else {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = requests.HTTPError(f"HTTP {self.status_code}")
            err.response = self
            raise err

    def json(self) -> dict:
        if self._data is None:
            raise ValueError("no json body")
        return self._data

    def iter_content(self, chunk_size: int = 1024):
        step = max(1, min(chunk_size, len(self.content) or 1))
        for i in range(0, len(self.content), step):
            yield self.content[i : i + step]


def _write_json_inbox(inbox: Path, filename: str, obj: object) -> Path:
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / filename
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _make_brain(root: Path, *, skydive_handler=None) -> Brain:
    brain_cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "ollama_timeout_sec": 5,
        "hybrid": {"enabled": False},
        "fallback_api": {"enabled": False},
        "max_history_messages": 20,
        "auto_summarize_after": 16,
    }
    persona = {"identity": {"name_ko": "아키"}, "user_display_name": "하연"}
    memory = LocalMemory(root / "memory")
    tracker = DailyCostTracker(root / "api_usage.json", 0.5)
    return Brain(brain_cfg, persona, memory, tracker, skydive_handler=skydive_handler)


def _screenshot_reply(path: str | Path, kind: str = "screenshot"):
    def _handler(text: str):
        reply = (
            "화면을 찍었어요.\n"
            f"화면 캡처 저장: {path}\n"
            "모니터 1 · 원본 1920×1080 · 이미지 960×540 · 좌표 배율 2×2\n"
        )
        return SimpleNamespace(ok=True, kind=kind, text=reply, needs_approval=False, action_id="")

    return _handler


# ---------------------------------------------------------------------------
# ① 스크린샷 자동 복사
# ---------------------------------------------------------------------------


class TestScreenshotArtifactCopy(unittest.TestCase):
    def _make_dirs(self, root: Path) -> tuple[Path, Path]:
        shot_dir = root / "outputs" / "skydive"
        results_dir = root / "drive_jobs" / "results"
        shot_dir.mkdir(parents=True, exist_ok=True)
        results_dir.mkdir(parents=True, exist_ok=True)
        return shot_dir, results_dir

    def test_a_agent_task_screenshot_is_copied_to_results_with_json_and_md_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot_dir, results_dir = self._make_dirs(root)
            source = shot_dir / "skydive_m1_20261229-001122.jpg"
            source.write_bytes(JPG_BYTES)

            from aki_agent.remote_task import RemoteTaskRunner

            brain = _make_brain(root, skydive_handler=_screenshot_reply(source))
            runner = RemoteTaskRunner(brain)
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(root / "drive_jobs")},
                base_dir=root,
                task_runner=runner,
                screenshot_dir=shot_dir,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "shot1.json",
                {
                    "request_id": "shot-task-1",
                    "action": "agent.task",
                    "payload": {"prompt": "지금 화면 스크린샷 찍어줘", "title": "화면 캡처"},
                },
            )
            results = watcher.poll_once()
            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")
            self.assertEqual(res.result["brain"], "skydive")

            # results/에 복사된 이미지 파일 확인
            copied = [p for p in results_dir.iterdir() if p.suffix.lower() == ".jpg"]
            self.assertEqual(len(copied), 1, list(results_dir.iterdir()))
            copied_file = copied[0]
            self.assertEqual(copied_file.read_bytes(), JPG_BYTES)
            self.assertRegex(
                copied_file.name,
                r"^shot-task-1_\d{8}-\d{6}_skydive_m1_20261229-001122\.jpg$",
            )

            # 결과 JSON: artifacts 메타데이터
            result_jsons = list(results_dir.glob("shot-task-1_*.json"))
            result_mds = list(results_dir.glob("shot-task-1_*.md"))
            self.assertEqual(len(result_jsons), 1)
            self.assertEqual(len(result_mds), 1)
            doc = json.loads(result_jsons[0].read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["artifact_warnings"], [])
            self.assertEqual(len(doc["artifacts"]), 1)
            art = doc["artifacts"][0]
            self.assertEqual(art["kind"], "screenshot")
            self.assertEqual(art["name"], copied_file.name)
            self.assertEqual(art["path"], copied_file.name)
            self.assertEqual(art["size_bytes"], len(JPG_BYTES))
            self.assertEqual(art["sha256"], hashlib.sha256(JPG_BYTES).hexdigest())

            # 결과 MD: 파일 이름/마크다운 링크 포함
            md = result_mds[0].read_text(encoding="utf-8")
            self.assertIn("## 캡처 파일", md)
            self.assertIn(f"[{copied_file.name}]({copied_file.name})", md)
            self.assertIn("screenshot", md)

    def test_b_non_image_outside_dir_oversized_missing_are_refused_with_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot_dir, results_dir = self._make_dirs(root)
            (shot_dir / "notes.txt").write_text("not an image", encoding="utf-8")
            (shot_dir / "big.jpg").write_bytes(b"x" * 64)
            (shot_dir / "ok.jpg").write_bytes(JPG_BYTES)
            outside = root / "secret.png"
            outside.write_bytes(b"PNGDATA-outside")
            link = shot_dir / "link.png"
            symlink_made = False
            try:
                link.symlink_to(outside)
                symlink_made = True
            except (OSError, NotImplementedError):
                symlink_made = False

            paths = [
                str(shot_dir / "notes.txt"),
                str(shot_dir / "big.jpg"),
                str(outside),
                str(shot_dir / "missing.jpg"),
                "https://evil.example.com/x.jpg",
                str(shot_dir / "ok.jpg"),
            ]
            if symlink_made:
                paths.append(str(link))

            artifacts, warnings = copy_screenshot_artifacts(
                paths,
                screenshot_dir=shot_dir,
                results_dir=results_dir,
                request_id="req-safe",
                base_dir=root,
                max_bytes=32,
                now=lambda: datetime(2026, 12, 29, 0, 30, 0, tzinfo=timezone.utc),
            )
            # 허용된 ok.jpg 하나만 복사되고 나머지는 경고만 남긴다.
            self.assertEqual(len(artifacts), 1, artifacts)
            self.assertEqual(artifacts[0]["name"], "req-safe_20261229-003000_ok.jpg")
            self.assertEqual((results_dir / artifacts[0]["name"]).read_bytes(), JPG_BYTES)
            self.assertFalse(any(p.name.startswith("req-safe_") and p.suffix == ".txt" for p in results_dir.iterdir()))
            joined = "\n".join(warnings)
            self.assertIn("이미지(jpg·jpeg·png·webp) 파일이 아니어서", joined)  # notes.txt
            self.assertIn("너무 커서", joined)  # big.jpg (64B > 32B)
            self.assertIn("스크린샷 폴더 밖", joined)  # secret.png
            self.assertIn("찾을 수 없어요", joined)  # missing.jpg / URL
            if symlink_made:
                # 심볼릭 링크는 resolve 후 스크린샷 폴더 밖 → 거부
                self.assertEqual(joined.count("스크린샷 폴더 밖"), 2, joined)

            # 확장자 허용 목록·기본 한도 확인
            self.assertEqual(SCREENSHOT_EXTENSIONS, frozenset({".jpg", ".jpeg", ".png", ".webp"}))
            self.assertEqual(DEFAULT_MAX_ARTIFACT_BYTES, 25 * 1024 * 1024)

    def test_b2_agent_task_mentioning_outside_file_does_not_copy_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot_dir, results_dir = self._make_dirs(root)
            outside = root / "secret.png"
            outside.write_bytes(b"PNG-OUTSIDE")

            from aki_agent.remote_task import RemoteTaskRunner

            brain = _make_brain(root, skydive_handler=_screenshot_reply(outside))
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(root / "drive_jobs")},
                base_dir=root,
                task_runner=RemoteTaskRunner(brain),
                screenshot_dir=shot_dir,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "outside.json",
                {"request_id": "shot-outside", "action": "agent.task", "payload": {"prompt": "화면 보여줘"}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")
            self.assertEqual(res.result.get("artifacts"), [])
            self.assertTrue(res.result.get("artifact_warnings"))
            self.assertIn("스크린샷 폴더 밖", "\n".join(res.result["artifact_warnings"]))
            self.assertEqual([p for p in results_dir.iterdir() if p.suffix.lower() == ".png"], [])

    def test_c_copy_failure_degrades_gracefully_without_breaking_task_status_ok(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot_dir, results_dir = self._make_dirs(root)
            source = shot_dir / "skydive_m1_20261229-010000.jpg"
            source.write_bytes(JPG_BYTES)

            from aki_agent.remote_task import RemoteTaskRunner

            brain = _make_brain(root, skydive_handler=_screenshot_reply(source))
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(root / "drive_jobs")},
                base_dir=root,
                task_runner=RemoteTaskRunner(brain),
                screenshot_dir=shot_dir,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "failcopy.json",
                {"request_id": "shot-copyfail", "action": "agent.task", "payload": {"prompt": "스크린샷 찍어줘"}},
            )
            with mock.patch(
                "aki_agent.remote_task.shutil.copy2",
                side_effect=OSError("disk full (mock)"),
            ):
                res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")
            self.assertIn("화면을 찍었어요", res.result["response"])
            self.assertEqual(res.result.get("artifacts"), [])
            warnings = res.result.get("artifact_warnings") or []
            self.assertTrue(warnings)
            self.assertIn("복사에 실패", "\n".join(warnings))

            doc = json.loads(next(results_dir.glob("shot-copyfail_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["artifacts"], [])
            self.assertTrue(any("복사에 실패" in w for w in doc["artifact_warnings"]))
            md = next(results_dir.glob("shot-copyfail_*.md")).read_text(encoding="utf-8")
            self.assertIn("ok (성공)", md)
            self.assertIn("## 캡처 복사 경고", md)

    def test_c2_no_overwrite_when_same_name_exists(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot_dir, results_dir = self._make_dirs(root)
            source = shot_dir / "same.png"
            source.write_bytes(b"png-data")
            fixed = lambda: datetime(2026, 12, 29, 2, 0, 0, tzinfo=timezone.utc)
            a1, w1 = copy_screenshot_artifacts(
                [str(source)], screenshot_dir=shot_dir, results_dir=results_dir, request_id="r1", now=fixed
            )
            a2, w2 = copy_screenshot_artifacts(
                [str(source)], screenshot_dir=shot_dir, results_dir=results_dir, request_id="r1", now=fixed
            )
            self.assertEqual(w1 + w2, [])
            self.assertEqual(a1[0]["name"], "r1_20261229-020000_same.png")
            self.assertEqual(a2[0]["name"], "r1_20261229-020000_same_2.png")
            self.assertTrue((results_dir / a1[0]["name"]).is_file())
            self.assertTrue((results_dir / a2[0]["name"]).is_file())

    def test_d_skydive_task_screenshot_is_copied_and_results_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shot_dir, results_dir = self._make_dirs(root)
            source = shot_dir / "skydive_m1_20261229-020202.png"
            source.write_bytes(b"PNG-PAYLOAD")

            def fake_post(url, json=None, timeout=30):  # noqa: A002
                self.assertEqual(url, "http://127.0.0.1:8766/task")
                return _Resp(200, {"ok": True, "screenshot_path": str(source), "note": "done"})

            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(root / "drive_jobs")},
                base_dir=root,
                http_post=fake_post,
                screenshot_dir=shot_dir,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "sky.json",
                {"request_id": "sky-shot-1", "action": "skydive.task", "payload": {"task": "take screenshot"}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(len(res.result.get("artifacts") or []), 1)
            name = res.result["artifacts"][0]["name"]
            self.assertRegex(name, r"^sky-shot-1_\d{8}-\d{6}_skydive_m1_20261229-020202\.png$")
            self.assertEqual((results_dir / name).read_bytes(), b"PNG-PAYLOAD")
            doc = json.loads(next(results_dir.glob("sky-shot-1_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["action"], "skydive.task")
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["artifacts"][0]["name"], name)
            md = next(results_dir.glob("sky-shot-1_*.md")).read_text(encoding="utf-8")
            self.assertIn(f"[{name}]({name})", md)

    def test_extract_and_collect_helpers(self) -> None:
        text = "화면을 찍었어요.\n화면 캡처 저장: /tmp/x/outputs/skydive/a.jpg\n모니터 1"
        self.assertEqual(extract_screenshot_paths(text), ["/tmp/x/outputs/skydive/a.jpg"])
        result = {
            "prompt": "화면 캡처 저장: /tmp/evil/in-prompt.jpg",
            "tool_calls": [{"tool": "skydive", "action": "screenshot", "summary": text}],
            "artifacts": [{"kind": "screenshot", "name": "old.jpg"}],
        }
        found = collect_result_screenshot_paths(result)
        self.assertEqual(found, ["/tmp/x/outputs/skydive/a.jpg"])
        self.assertEqual(resolve_screenshot_dir("outputs/skydive", "/tmp/base"), Path("/tmp/base/outputs/skydive").resolve())
        self.assertEqual(resolve_screenshot_dir(None, "/tmp/base"), Path("/tmp/base/outputs/skydive").resolve())
        md = render_result_markdown(
            {
                "request_id": "r",
                "status": "ok",
                "artifacts": [{"kind": "screenshot", "name": "a.jpg", "size_bytes": 1234}],
                "artifact_warnings": ["경고 하나"],
            }
        )
        self.assertIn("[a.jpg](a.jpg)", md)
        self.assertIn("경고 하나", md)


# ---------------------------------------------------------------------------
# ② 원격 업데이트 agent.update
# ---------------------------------------------------------------------------


def _manifest(latest: str = "1.12.2", *, download_url: str | None = None, digest: str | None = "a" * 64) -> dict:
    url = download_url or f"https://github.com/seabar18lom-alt/aki--Agent-/releases/download/v{latest}/aki-agent-{latest}.zip"
    asset: dict = {"name": f"aki-agent-{latest}.zip", "browser_download_url": url}
    if digest:
        asset["digest"] = f"sha256:{digest}"
    return {"tag_name": f"v{latest}", "assets": [asset], "body": f"release notes v{latest}"}


def _zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class TestAgentUpdateAction(unittest.TestCase):
    def _watcher(self, root: Path, **kwargs) -> JobWatcher:
        cfg = {
            "enabled": True,
            "remote_jobs_dir": str(root / "drive_jobs"),
        }
        upd_cfg = kwargs.pop(
            "updater_cfg",
            {"enabled": True, "manifest_url": MANIFEST_URL, "timeout_sec": 5},
        )
        return JobWatcher(cfg, base_dir=root, updater_cfg=upd_cfg, **kwargs)

    def test_allowed_actions_include_agent_update(self) -> None:
        self.assertIn("agent.update", ALLOWED_ACTIONS)
        self.assertEqual(aki_agent.__version__, "1.12.1")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.12.1")
        self.assertTrue((PKG_ROOT / "CHANGELOG_v0.9.1.md").exists())

    def test_a_check_only_reports_available_version_without_applying(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls: list[str] = []

            def fake_get(url, timeout=None, **kw):
                calls.append(url)
                return _Resp(200, _manifest("1.12.2"))

            stager = mock.Mock(side_effect=AssertionError("check_only에서는 stage하면 안 됨"))
            handover = mock.Mock(side_effect=AssertionError("check_only에서는 핸드오버하면 안 됨"))
            restart = mock.Mock(side_effect=AssertionError("check_only에서는 재시작하면 안 됨"))
            watcher = self._watcher(
                root,
                http_get=fake_get,
                update_stager=stager,
                update_handover=handover,
                restart_handler=restart,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-check", "action": "agent.update", "payload": {"check_only": True}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")
            self.assertTrue(res.result["check_only"])
            self.assertFalse(res.result["updated"])
            self.assertEqual(res.result["current_version"], "1.12.1")
            self.assertEqual(res.result["latest_version"], "1.12.2")
            self.assertIn("1.12.2", res.result["message"])
            self.assertEqual(calls, [MANIFEST_URL])
            stager.assert_not_called()
            handover.assert_not_called()
            restart.assert_not_called()

            doc = json.loads(next(watcher.results_dir.glob("upd-check_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertFalse(doc["updated"])
            self.assertTrue(doc["check_only"])
            self.assertEqual(doc["latest_version"], "1.12.2")
            md = next(watcher.results_dir.glob("upd-check_*.md")).read_text(encoding="utf-8")
            self.assertIn("check_only=True", md)
            self.assertIn("1.12.2", md)

    def test_b_already_up_to_date_writes_ok_updated_false(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stager = mock.Mock(side_effect=AssertionError("최신 버전이면 stage 금지"))
            handover = mock.Mock(side_effect=AssertionError("최신 버전이면 핸드오버 금지"))
            watcher = self._watcher(
                root,
                http_get=lambda url, timeout=None, **kw: _Resp(200, _manifest("1.12.1")),
                update_stager=stager,
                update_handover=handover,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-latest", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertFalse(res.result["updated"])
            self.assertEqual(res.result["current_version"], "1.12.1")
            self.assertEqual(res.result["latest_version"], "1.12.1")
            self.assertIn("이미 최신", res.result["message"])
            stager.assert_not_called()
            handover.assert_not_called()
            doc = json.loads(next(watcher.results_dir.glob("upd-latest_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertFalse(doc["updated"])
            self.assertEqual(doc["current_version"], "1.12.1")
            self.assertEqual(doc["latest_version"], "1.12.1")
            self.assertTrue(next(watcher.results_dir.glob("upd-latest_*.md")).is_file())

    def test_c_newer_version_writes_results_before_handover_and_preserves_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            events: list[str] = []
            seen_stage_kwargs: dict = {}

            def fake_stager(info, target_dir, **kwargs):
                events.append("stage")
                seen_stage_kwargs.update(kwargs)
                self.assertEqual(info.latest_version, "1.12.2")
                self.assertTrue(str(info.sha256))
                self.assertEqual(Path(target_dir).resolve(), root.resolve())
                return {
                    "mode": "staged_for_launcher",
                    "staging_dir": str(root / ".update_staging"),
                    "pending_file": str(root / ".update_pending.json"),
                }

            def fake_handover(target_dir, parent_pid, **kwargs):
                events.append("handover")
                # 핸드오버를 띄우기 전에 results/에 "restarting": true 결과가 먼저 기록돼 있어야 한다.
                docs = list((root / "drive_jobs" / "results").glob("upd-apply_*.json"))
                self.assertEqual(len(docs), 1, docs)
                pre = json.loads(docs[0].read_text(encoding="utf-8"))
                self.assertEqual(pre["status"], "ok")
                self.assertTrue(pre["updated"])
                self.assertTrue(pre["restarting"])
                self.assertEqual(pre["target_version"], "1.12.2")
                self.assertTrue(pre["sha256_verified"])
                self.assertEqual(Path(target_dir).resolve(), root.resolve())
                return {"spawned": True, "temp_exe": "C:/Temp/aki_updater/AkiAgentUpdater.exe", "error": ""}

            def fake_restart(message: str) -> None:
                events.append("restart")
                self.assertIn("1.12.2", message)

            watcher = self._watcher(
                root,
                http_get=lambda url, timeout=None, **kw: _Resp(200, _manifest("1.12.2")),
                update_stager=fake_stager,
                update_handover=fake_handover,
                restart_handler=fake_restart,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-apply", "action": "agent.update", "payload": {"check_only": False}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(events, ["stage", "handover", "restart"])
            # config/agent.json · persona.aki.json 보존 목록이 스테이저에 전달된다.
            preserve = tuple(seen_stage_kwargs.get("preserve_paths") or ())
            self.assertIn("config/agent.json", preserve)
            self.assertIn("config/persona.aki.json", preserve)
            # 기본 예약본 .update_pending.json 은 건드리지 않고 그대로 쓴다.
            self.assertTrue(res.result["updated"])
            self.assertEqual(res.result["target_version"], "1.12.2")
            self.assertTrue(res.result["sha256_verified"])
            self.assertTrue(res.result["restarting"])
            self.assertTrue(res.result["handover"]["spawned"])
            self.assertTrue(watcher.restart_requested)

            docs = list(watcher.results_dir.glob("upd-apply_*.json"))
            self.assertEqual(len(docs), 1)  # 사전 기록 + 최종 갱신이 같은 파일에 덮어써진다
            doc = json.loads(docs[0].read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertTrue(doc["updated"])
            self.assertEqual(doc["target_version"], "1.12.2")
            self.assertTrue(doc["sha256_verified"])
            self.assertTrue(doc["restarting"])
            self.assertTrue(doc["handover"]["spawned"])
            md = next(watcher.results_dir.glob("upd-apply_*.md")).read_text(encoding="utf-8")
            self.assertIn("SHA-256 검증", md)
            self.assertIn("재시작 예약", md)
            self.assertIn("1.12.2", md)

    def test_c2_handover_spawn_failure_rewrites_results_with_restarting_false(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(
                root,
                http_get=lambda url, timeout=None, **kw: _Resp(200, _manifest("1.12.2")),
                update_stager=lambda info, target_dir, **kw: {"mode": "staged_for_launcher", "staging_dir": "s", "pending_file": "p"},
                update_handover=lambda target_dir, parent_pid, **kw: {"spawned": False, "temp_exe": "", "error": "런처 없음"},
                restart_handler=mock.Mock(side_effect=AssertionError("핸드오버 실패 시 재시작 요청 금지")),
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-nolaunch", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertTrue(res.result["updated"])
            self.assertFalse(res.result["restarting"])
            self.assertIn("런처 없음", res.result["message"])
            self.assertFalse(watcher.restart_requested)
            doc = json.loads(next(watcher.results_dir.glob("upd-nolaunch_*.json")).read_text(encoding="utf-8"))
            self.assertFalse(doc["restarting"])
            self.assertFalse(doc["handover"]["spawned"])
            self.assertIn("런처 없음", doc["handover"]["error"])

    def test_d_arbitrary_url_override_in_payload_is_refused(self) -> None:
        for key in ("url", "manifest_url", "download_url", "repo_url", "sha256", "host"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                network = mock.Mock(side_effect=AssertionError("URL 강제 시 네트워크 호출 금지"))
                watcher = self._watcher(
                    root,
                    http_get=network,
                    update_stager=mock.Mock(side_effect=AssertionError("stage 금지")),
                    update_handover=mock.Mock(side_effect=AssertionError("handover 금지")),
                )
                _write_json_inbox(
                    watcher.inbox_dir,
                    "upd.json",
                    {
                        "request_id": f"upd-untrusted-{key}",
                        "action": "agent.update",
                        "payload": {"check_only": True, key: "https://evil.example.com/aki-agent-0.9.9.zip"},
                    },
                )
                res = watcher.poll_once()[0]
                self.assertEqual(res.status, "failed")
                self.assertEqual(res.result["error_code"], "untrusted_update_source", res.result)
                self.assertEqual(res.error_code, "untrusted_update_source")
                network.assert_not_called()
                doc = json.loads(next(watcher.results_dir.glob(f"upd-untrusted-{key}_*.json")).read_text(encoding="utf-8"))
                self.assertEqual(doc["status"], "failed")
                self.assertEqual(doc["error_code"], "untrusted_update_source")

    def test_d2_untrusted_configured_manifest_or_download_url_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            network = mock.Mock(side_effect=AssertionError("신뢰할 수 없는 주소로는 네트워크 호출 금지"))
            watcher = self._watcher(
                root,
                updater_cfg={"enabled": True, "manifest_url": "https://evil.example.com/releases/latest"},
                http_get=network,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-badcfg", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.result["error_code"], "untrusted_update_source")
            network.assert_not_called()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(
                root,
                http_get=lambda url, timeout=None, **kw: _Resp(
                    200, _manifest("1.12.2", download_url="https://evil.example.com/aki-agent-1.12.1.zip")
                ),
                update_stager=mock.Mock(side_effect=AssertionError("stage 금지")),
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-baddl", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.result["error_code"], "untrusted_update_source")

    def test_e_stage_failure_is_recorded_as_failed_update(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watcher = self._watcher(
                root,
                http_get=lambda url, timeout=None, **kw: _Resp(200, _manifest("1.12.2")),
                update_stager=mock.Mock(side_effect=RuntimeError("SHA-256 불일치!")),
                update_handover=mock.Mock(side_effect=AssertionError("stage 실패 시 handover 금지")),
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-stageerr", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.result["error_code"], "update_apply_failed")
            self.assertIn("SHA-256", res.result["error"])
            doc = json.loads(next(watcher.results_dir.glob("upd-stageerr_*.json")).read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["error_code"], "update_apply_failed")

    def test_f_real_stage_download_sha256_verify_and_preserve_user_config(self) -> None:
        """실제 stage_update_for_launcher: zip SHA-256 검증, config/agent.json·persona.aki.json 미포함(보존)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir(parents=True)
            user_cfg = '{"version": "1.2.0", "user_custom": "keep-me"}'
            user_persona = '{"persona_custom": "keep-me-too"}'
            (root / "config" / "agent.json").write_text(user_cfg, encoding="utf-8")
            (root / "config" / "persona.aki.json").write_text(user_persona, encoding="utf-8")
            (root / "dist").mkdir()
            (root / "dist" / "AkiAgentLauncher.exe").write_bytes(b"LAUNCHER")
            new_remote_task = b"# v1.12.1 remote_task\nVERSION = '1.12.1'\n"
            zip_data = _zip_bytes(
                {
                    "aki-agent/aki_agent/remote_task.py": new_remote_task,
                    "aki-agent/aki_agent/__init__.py": '__version__ = "1.12.2"\n',
                    "aki-agent/config/agent.json": '{"hacked": true}',
                    "aki-agent/config/persona.aki.json": '{"hacked": true}',
                    "aki-agent/dist/AkiAgent.exe": b"NEW-EXE",
                    "aki-agent/dist/AkiAgentLauncher.exe": b"NEW-LAUNCHER",
                }
            )
            sha = hashlib.sha256(zip_data).hexdigest()
            dl_url = "https://github.com/seabar18lom-alt/aki--Agent-/releases/download/v1.12.1/aki-agent-1.12.1.zip"

            def fake_get(url, timeout=None, stream=False, headers=None, **kw):
                if url == MANIFEST_URL:
                    return _Resp(200, _manifest("1.12.2", download_url=dl_url, digest=sha))
                if url == dl_url:
                    return _Resp(200, content=zip_data)
                raise AssertionError(f"예상치 못한 URL: {url}")

            handover_calls: list[tuple] = []

            def fake_handover(target_dir, parent_pid, **kwargs):
                # 핸드오버 시점: 스테이징 완료 + 예약 파일 존재 + results/ 선기록 완료
                self.assertTrue((root / ".update_pending.json").is_file())
                docs = list((root / "drive_jobs" / "results").glob("upd-real_*.json"))
                self.assertEqual(len(docs), 1)
                self.assertTrue(json.loads(docs[0].read_text(encoding="utf-8"))["restarting"])
                handover_calls.append((target_dir, parent_pid))
                return {"spawned": True, "temp_exe": "C:/Temp/AkiAgentUpdater.exe", "error": ""}

            watcher = self._watcher(
                root,
                http_get=fake_get,
                update_handover=fake_handover,
                restart_handler=lambda _msg: None,
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-real", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertTrue(res.result["updated"])
            self.assertEqual(res.result["target_version"], "1.12.2")
            self.assertTrue(res.result["sha256_verified"])

            pending = json.loads((root / ".update_pending.json").read_text(encoding="utf-8"))
            self.assertEqual(pending["version"], "1.12.2")
            self.assertEqual(pending["sha256"], sha)
            staging = root / ".update_staging"
            self.assertEqual((staging / "aki_agent" / "remote_task.py").read_bytes(), new_remote_task)
            # 사용자 설정은 스테이징에 포함되지 않는다(적용 단계에서도 보존 목록으로 제외).
            self.assertFalse((staging / "config" / "agent.json").exists())
            self.assertFalse((staging / "config" / "persona.aki.json").exists())
            # 설치 폴더의 사용자 설정·영구 런처는 그대로다.
            self.assertEqual((root / "config" / "agent.json").read_text(encoding="utf-8"), user_cfg)
            self.assertEqual((root / "config" / "persona.aki.json").read_text(encoding="utf-8"), user_persona)
            self.assertEqual((root / "dist" / "AkiAgentLauncher.exe").read_bytes(), b"LAUNCHER")
            self.assertEqual(len(handover_calls), 1)

    def test_g_sha256_mismatch_aborts_before_handover_and_results(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zip_data = _zip_bytes({"aki-agent/aki_agent/__init__.py": '__version__ = "1.12.2"\n'})
            good_sha = hashlib.sha256(zip_data).hexdigest()
            # manifest 해시만 다른 값으로 바꿔 다운로드 검증 실패를 유도
            bad_sha = ("0" if good_sha[0] != "0" else "1") + good_sha[1:]
            dl_url = "https://github.com/seabar18lom-alt/aki--Agent-/releases/download/v1.12.1/aki-agent-1.12.1.zip"

            def fake_get(url, timeout=None, stream=False, headers=None, **kw):
                if url == MANIFEST_URL:
                    return _Resp(200, _manifest("1.12.2", download_url=dl_url, digest=bad_sha))
                if url == dl_url:
                    return _Resp(200, content=zip_data)
                raise AssertionError(url)

            handover = mock.Mock(side_effect=AssertionError("검증 실패 시 핸드오버 금지"))
            watcher = self._watcher(root, http_get=fake_get, update_handover=handover)
            _write_json_inbox(
                watcher.inbox_dir,
                "upd.json",
                {"request_id": "upd-badsha", "action": "agent.update", "payload": {}},
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.result["error_code"], "update_apply_failed")
            self.assertIn("SHA-256", res.result["error"])
            self.assertFalse((root / ".update_pending.json").exists())
            self.assertFalse((root / ".update_staging").exists())
            handover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
