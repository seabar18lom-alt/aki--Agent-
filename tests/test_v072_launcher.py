"""v0.7.2 부트스트랩 런처(aki_bootstrap) 단위 테스트 — 표준 라이브러리 전용 로직."""

import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

import aki_bootstrap as lb
from aki_agent.updater import LAUNCHER_ENV, UPDATE_SKIP_FLAG, launched_by_launcher


def _zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_app(root: Path, version: str = "0.7.1") -> Path:
    app = root / "aki-agent"
    (app / "dist").mkdir(parents=True, exist_ok=True)
    (app / "aki_agent").mkdir(parents=True, exist_ok=True)
    (app / "config").mkdir(parents=True, exist_ok=True)
    (app / "memory").mkdir(parents=True, exist_ok=True)
    (app / "aki_agent" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (app / "aki_agent" / "sample.py").write_text("VERSION = 'old'\n", encoding="utf-8")
    (app / "dist" / "AkiAgent.exe").write_bytes(b"OLD-APP-EXE")
    (app / "dist" / "AkiAgentLauncher.exe").write_bytes(b"OLD-LAUNCHER-EXE")
    (app / "config" / "agent.example.json").write_text(
        json.dumps({"version": version, "updater": {"enabled": True, "manifest_url": "https://api.github.com/repos/o/r/releases/latest", "timeout_sec": 5}}),
        encoding="utf-8",
    )
    (app / "config" / "agent.json").write_text(
        json.dumps({"updater": {"enabled": True}, "voice": {"gpt_sovits": {"server": {"install_dir": ""}}}}),
        encoding="utf-8",
    )
    (app / "memory" / "chat.jsonl").write_text("keep-memory", encoding="utf-8")
    return app


class _FakeResp:
    def __init__(self, data: bytes, status: int = 200):
        self._buf = io.BytesIO(data)
        self.status = status

    def read(self, n: int = -1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestVersionAndConfig(unittest.TestCase):
    def test_read_version_and_compare(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            self.assertEqual(lb.read_local_version(app), "0.7.1")
            self.assertTrue(lb.is_newer_version("0.7.1", "v0.7.2"))
            self.assertFalse(lb.is_newer_version("0.7.2", "v0.7.2"))
            self.assertFalse(lb.is_newer_version("0.7.2", "0.7.1"))

    def test_resolve_app_dir_and_exe(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            launcher = app / "dist" / "AkiAgentLauncher.exe"
            # Windows 8.3 짧은 경로(RUNNER~1)와 긴 경로가 섞여도 같은 폴더/파일인지로 비교한다
            self.assertTrue(os.path.samefile(lb.resolve_app_dir(launcher), app))
            self.assertTrue(os.path.samefile(lb.resolve_app_exe(app), app / "dist" / "AkiAgent.exe"))

    def test_load_updater_config_merges_user_over_example(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))
            cfg = lb.load_updater_config(app)
            self.assertTrue(cfg["enabled"])
            self.assertEqual(cfg["timeout_sec"], 5)


class TestReleaseParsingAndDownload(unittest.TestCase):
    def _payload(self, digest=None, body=""):
        asset = {
            "name": "aki-agent-0.7.2.zip",
            "browser_download_url": "https://github.com/o/r/releases/download/v0.7.2/aki-agent-0.7.2.zip",
        }
        if digest is not None:
            asset["digest"] = digest
        return {"tag_name": "v0.7.2", "body": body, "assets": [asset]}

    def test_parse_release_digest_and_body_sha(self):
        sha = "a" * 64
        plan = lb.parse_release_payload(self._payload(digest=f"sha256:{sha}"), "0.7.1")
        self.assertTrue(plan.has_update)
        self.assertEqual(plan.latest_version, "v0.7.2")
        self.assertEqual(plan.sha256, sha)
        self.assertTrue(plan.download_url.endswith("aki-agent-0.7.2.zip"))

        plan2 = lb.parse_release_payload(self._payload(body=f"- SHA-256: sha256: {sha}\n"), "0.7.1")
        self.assertEqual(plan2.sha256, sha)

    def test_check_for_update_requires_sha_and_url(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            with self.assertRaises(lb.LauncherError):
                lb.check_for_update(app, "0.7.1", fetch_fn=lambda url, timeout: self._payload(body="no hash"))
            with self.assertRaises(lb.LauncherError):
                lb.check_for_update(
                    app,
                    "0.7.1",
                    fetch_fn=lambda url, timeout: {"tag_name": "v0.7.2", "body": "", "assets": []},
                )

    def test_check_for_update_disabled_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            (app / "config" / "agent.json").write_text(json.dumps({"updater": {"enabled": False}}), encoding="utf-8")
            called = []
            plan = lb.check_for_update(app, "0.7.1", fetch_fn=lambda u, t: called.append(u))
            self.assertIsNone(plan)
            self.assertEqual(called, [])

    def test_download_verify_success_and_mismatch_cleanup(self):
        data = b"hello-zip-bytes"
        sha = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "update.zip"
            out = lb.download_and_verify("https://example.invalid/a.zip", dest, sha, opener=lambda req, timeout=10: _FakeResp(data))
            self.assertEqual(out, dest)
            self.assertEqual(dest.read_bytes(), data)
            self.assertFalse(dest.with_name("update.zip.part").exists())

            bad = Path(td) / "bad.zip"
            with self.assertRaises(lb.LauncherError):
                lb.download_and_verify("https://example.invalid/a.zip", bad, "0" * 64, opener=lambda req, timeout=10: _FakeResp(data))
            self.assertFalse(bad.exists())
            self.assertFalse(bad.with_name("bad.zip.part").exists())


class TestExtractAndApply(unittest.TestCase):
    def test_extract_strips_prefix_skips_preserved_and_blocks_traversal(self):
        zdata = _zip_bytes(
            {
                "aki-agent/aki_agent/new.py": "NEW",
                "aki-agent/config/agent.json": '{"evil": true}',
                "aki-agent/memory/chat.jsonl": "overwrite",
                "aki-agent/workspace/keep.txt": "keep",
                "aki-agent/dist/AkiAgent.exe": b"NEW-EXE",
            }
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zp = root / "u.zip"
            zp.write_bytes(zdata)
            staging = lb.extract_zip_safe(zp, root / "staging")
            self.assertTrue((staging / "aki_agent" / "new.py").is_file())
            self.assertTrue((staging / "dist" / "AkiAgent.exe").is_file())
            self.assertFalse((staging / "config" / "agent.json").exists())
            self.assertFalse((staging / "memory").exists())
            self.assertFalse((staging / "workspace").exists())

            evil = root / "evil.zip"
            evil.write_bytes(_zip_bytes({"aki-agent/../../evil.txt": "x"}))
            with self.assertRaises(lb.LauncherError):
                lb.extract_zip_safe(evil, root / "staging2")
            self.assertFalse((root / "evil.txt").exists())

    def test_apply_staging_backup_and_preserve_user_data(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            staging = Path(td) / "stg"
            (staging / "aki_agent").mkdir(parents=True)
            (staging / "aki_agent" / "sample.py").write_text("VERSION = 'new'\n", encoding="utf-8")
            (staging / "aki_agent" / "__init__.py").write_text('__version__ = "0.7.2"\n', encoding="utf-8")
            (staging / "aki_agent" / "added.py").write_text("ADDED", encoding="utf-8")
            (staging / "dist").mkdir()
            (staging / "dist" / "AkiAgent.exe").write_bytes(b"NEW-APP-EXE")

            res = lb.apply_staging(app, staging)
            self.assertEqual((app / "aki_agent" / "sample.py").read_text(encoding="utf-8"), "VERSION = 'new'\n")
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"NEW-APP-EXE")
            self.assertTrue((app / "aki_agent" / "added.py").is_file())
            # 백업 확인
            self.assertEqual((app / ".backup_prev" / "aki_agent" / "sample.py").read_text(encoding="utf-8"), "VERSION = 'old'\n")
            self.assertEqual((app / ".backup_prev" / "dist" / "AkiAgent.exe").read_bytes(), b"OLD-APP-EXE")
            # 사용자 데이터는 그대로
            self.assertEqual((app / "memory" / "chat.jsonl").read_text(encoding="utf-8"), "keep-memory")
            self.assertIn("gpt_sovits", (app / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(lb.read_local_version(app), "0.7.2")
            self.assertIn("aki_agent/sample.py", res["applied"])

    def test_apply_staging_rolls_back_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            staging = Path(td) / "stg"
            (staging / "dist").mkdir(parents=True)
            (staging / "aki_agent").mkdir(parents=True)
            (staging / "aki_agent" / "sample.py").write_text("BROKEN", encoding="utf-8")
            (staging / "dist" / "AkiAgent.exe").write_bytes(b"LOCKED-NEW")
            (staging / "aki_agent" / "brand_new.py").write_text("NEW", encoding="utf-8")

            calls = {"n": 0}

            def flaky_copy(src, dst):
                calls["n"] += 1
                # 1차: sample.py 백업, 2차: sample.py 교체 성공, 3차: exe 백업, 4차: exe 교체에서 잠금 실패
                if calls["n"] == 4:
                    raise PermissionError("file is locked")
                Path(dst).parent.mkdir(parents=True, exist_ok=True)
                Path(dst).write_bytes(Path(src).read_bytes())

            with self.assertRaises(PermissionError):
                lb.apply_staging(app, staging, copy_fn=flaky_copy)

            # 원래 버전 유지(롤백)
            self.assertEqual((app / "aki_agent" / "sample.py").read_text(encoding="utf-8"), "VERSION = 'old'\n")
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"OLD-APP-EXE")
            self.assertFalse((app / "aki_agent" / "brand_new.py").exists())
            self.assertEqual(lb.read_local_version(app), "0.7.1")

    def test_running_launcher_is_written_as_new_and_identical_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            running = app / "dist" / "AkiAgentLauncher.exe"
            staging = Path(td) / "stg"
            (staging / "dist").mkdir(parents=True)
            (staging / "dist" / "AkiAgentLauncher.exe").write_bytes(b"NEW-LAUNCHER-EXE")
            (staging / "aki_agent").mkdir()
            (staging / "aki_agent" / "sample.py").write_text("VERSION = 'new'\n", encoding="utf-8")
            res = lb.apply_staging(app, staging, running_exe=running)
            self.assertEqual(running.read_bytes(), b"OLD-LAUNCHER-EXE")  # 실행 중 파일은 그대로
            self.assertEqual((app / "dist" / "AkiAgentLauncher.exe.new").read_bytes(), b"NEW-LAUNCHER-EXE")
            self.assertTrue(res["launcher_new"].endswith("AkiAgentLauncher.exe.new"))

            # 내용이 같으면 .new를 만들지 않는다
            (app / "dist" / "AkiAgentLauncher.exe.new").unlink()
            staging2 = Path(td) / "stg2"
            (staging2 / "dist").mkdir(parents=True)
            (staging2 / "dist" / "AkiAgentLauncher.exe").write_bytes(b"OLD-LAUNCHER-EXE")
            res2 = lb.apply_staging(app, staging2, running_exe=running)
            self.assertEqual(res2["launcher_new"], "")
            self.assertFalse((app / "dist" / "AkiAgentLauncher.exe.new").exists())

    def test_pending_update_applied_and_cleaned(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            stg = app / ".update_staging"
            (stg / "aki_agent").mkdir(parents=True)
            (stg / "aki_agent" / "__init__.py").write_text('__version__ = "0.7.2"\n', encoding="utf-8")
            (app / ".update_pending.json").write_text(
                json.dumps({"version": "0.7.2", "sha256": "a" * 64, "staging_dir": ".update_staging"}),
                encoding="utf-8",
            )
            res = lb.apply_pending_if_any(app)
            self.assertIsNotNone(res)
            self.assertEqual(res["version"], "0.7.2")
            self.assertEqual(lb.read_local_version(app), "0.7.2")
            self.assertFalse((app / ".update_pending.json").exists())
            self.assertFalse((app / ".update_staging").exists())


class TestRunLauncher(unittest.TestCase):
    def _run(self, app, **kw):
        launched = []
        dialogs = []

        def popen(args, **kwargs):
            launched.append((list(args), kwargs))
            return None

        res = lb.run_launcher(
            app,
            launcher_exe=None,
            old_pid=4242,
            popen_fn=popen,
            error_dialog_fn=lambda t, m: dialogs.append((t, m)),
            meipass_temp_dir=kw.pop("mei_dir", Path(app) / "no_mei"),
            **kw,
        )
        return res, launched, dialogs

    def test_already_running_exits_without_launch_or_update(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            called = []
            res, launched, _ = self._run(
                app,
                is_app_running_fn=lambda: True,
                check_fn=lambda d, v, t: called.append("check"),
            )
            self.assertEqual(res.action, "already_running")
            self.assertFalse(res.launched)
            self.assertEqual(launched, [])
            self.assertEqual(called, [])

    def test_no_update_launches_app_with_skip_flag_and_env(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.2")
            res, launched, _ = self._run(
                app,
                is_app_running_fn=lambda: False,
                check_fn=lambda d, v, t: lb.UpdatePlan(custom := v, "v0.7.2", "", "", has_update=False),
            )
            self.assertEqual(res.action, "launched")
            self.assertTrue(res.launched)
            self.assertEqual(len(launched), 1)
            args, kwargs = launched[0]
            self.assertTrue(args[0].endswith("AkiAgent.exe"))
            self.assertIn(UPDATE_SKIP_FLAG, args)
            self.assertEqual(kwargs["env"][LAUNCHER_ENV], "1")

    def test_update_downloaded_verified_applied_and_app_launched(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            zdata = _zip_bytes(
                {
                    "aki-agent/aki_agent/__init__.py": '__version__ = "0.7.2"\n',
                    "aki-agent/aki_agent/sample.py": "VERSION = 'new'\n",
                    "aki-agent/dist/AkiAgent.exe": b"NEW-APP-EXE",
                    "aki-agent/config/agent.json": '{"should_not": "overwrite"}',
                    "aki-agent/memory/chat.jsonl": "overwrite",
                }
            )
            sha = hashlib.sha256(zdata).hexdigest()
            dl_urls = []

            def fake_download(url, dest, exp_sha, timeout):
                dl_urls.append((url, exp_sha))
                Path(dest).write_bytes(zdata)
                return Path(dest)

            res, launched, dialogs = self._run(
                app,
                is_app_running_fn=lambda: False,
                check_fn=lambda d, v, t: lb.UpdatePlan(
                    v, "v0.7.2", "https://example.invalid/aki-agent-0.7.2.zip", sha, has_update=True
                ),
                download_fn=fake_download,
            )
            self.assertEqual(res.action, "updated_launched")
            self.assertEqual(res.updated_from, "0.7.1")
            self.assertEqual(res.updated_to, "v0.7.2")
            self.assertEqual(dl_urls[0][1], sha)
            self.assertEqual(lb.read_local_version(app), "0.7.2")
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"NEW-APP-EXE")
            self.assertEqual((app / "dist" / "AkiAgent.exe").exists(), True)
            # 사용자 데이터 보존
            self.assertEqual((app / "memory" / "chat.jsonl").read_text(encoding="utf-8"), "keep-memory")
            self.assertNotIn("should_not", (app / "config" / "agent.json").read_text(encoding="utf-8"))
            # 백업 존재
            self.assertEqual((app / ".backup_prev" / "dist" / "AkiAgent.exe").read_bytes(), b"OLD-APP-EXE")
            self.assertEqual(dialogs, [])
            self.assertEqual(len(launched), 1)

    def test_offline_or_api_error_still_launches_old_version(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")

            def raising_check(d, v, t):
                raise lb.URLError("offline")

            res, launched, dialogs = self._run(app, is_app_running_fn=lambda: False, check_fn=raising_check)
            self.assertEqual(res.action, "launched")
            self.assertEqual(len(launched), 1)
            self.assertEqual(dialogs, [])
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"OLD-APP-EXE")

    def test_hash_mismatch_keeps_old_version_and_shows_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            zdata = _zip_bytes({"aki-agent/aki_agent/sample.py": "VERSION = 'evil'\n"})

            def fake_download(url, dest, exp_sha, timeout):
                return lb.download_and_verify(
                    url, dest, "0" * 64, opener=lambda req, timeout=10: _FakeResp(zdata)
                )

            res, launched, dialogs = self._run(
                app,
                is_app_running_fn=lambda: False,
                check_fn=lambda d, v, t: lb.UpdatePlan(v, "v0.7.2", "https://example.invalid/a.zip", "0" * 64, has_update=True),
                download_fn=fake_download,
            )
            self.assertEqual(res.action, "launched")
            self.assertEqual((app / "aki_agent" / "sample.py").read_text(encoding="utf-8"), "VERSION = 'old'\n")
            self.assertEqual(lb.read_local_version(app), "0.7.1")
            self.assertEqual(len(dialogs), 1)
            self.assertIn("SHA-256", dialogs[0][1])
            self.assertEqual(len(launched), 1)

    def test_pending_staged_update_skips_network(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            stg = app / ".update_staging"
            (stg / "aki_agent").mkdir(parents=True)
            (stg / "aki_agent" / "__init__.py").write_text('__version__ = "0.7.2"\n', encoding="utf-8")
            (stg / "dist").mkdir()
            (stg / "dist" / "AkiAgent.exe").write_bytes(b"STAGED-EXE")
            (app / ".update_pending.json").write_text(
                json.dumps({"version": "0.7.2", "sha256": "b" * 64, "staging_dir": ".update_staging"}),
                encoding="utf-8",
            )
            called = []

            def check(d, v, t):
                called.append(v)
                return None

            res, launched, _ = self._run(app, is_app_running_fn=lambda: False, check_fn=check)
            self.assertEqual(called, [])
            self.assertEqual(res.action, "updated_launched")
            self.assertEqual(res.updated_to, "0.7.2")
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"STAGED-EXE")
            self.assertEqual(len(launched), 1)

    def test_launcher_self_replace_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            launcher = app / "dist" / "AkiAgentLauncher.exe"
            zdata = _zip_bytes(
                {
                    "aki-agent/aki_agent/__init__.py": '__version__ = "0.7.2"\n',
                    "aki-agent/dist/AkiAgentLauncher.exe": b"NEW-LAUNCHER-EXE",
                }
            )

            def fake_download(url, dest, exp_sha, timeout):
                Path(dest).write_bytes(zdata)
                return Path(dest)

            popen_calls = []

            def popen(args, **kwargs):
                popen_calls.append((list(args), kwargs))
                return None

            res = lb.run_launcher(
                app,
                launcher_exe=launcher,
                old_pid=777,
                is_app_running_fn=lambda: False,
                check_fn=lambda d, v, t: lb.UpdatePlan(v, "v0.7.2", "https://example.invalid/a.zip", "c" * 64, has_update=True),
                download_fn=fake_download,
                popen_fn=popen,
                error_dialog_fn=lambda t, m: None,
                meipass_temp_dir=app / "no_mei",
            )
            self.assertEqual(res.action, "self_replace_handoff")
            self.assertEqual(len(popen_calls), 1)
            args = popen_calls[0][0]
            self.assertIn(lb.SELF_REPLACE_FLAG, args)
            self.assertTrue(os.path.samefile(args[2], launcher))
            self.assertEqual(args[3], "777")
            self.assertEqual((launcher).read_bytes(), b"OLD-LAUNCHER-EXE")
            # 임시 복사본 정리
            tmp_copy = Path(args[0])
            try:
                self.assertTrue(tmp_copy.exists())
            finally:
                tmp_copy.unlink(missing_ok=True)

    def test_self_replace_child_waits_then_launches_app(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.2")
            target = app / "dist" / "AkiAgentLauncher.exe"
            app_exe = app / "dist" / "AkiAgent.exe"
            alive_checks = {"n": 0}

            def alive(pid):
                alive_checks["n"] += 1
                return alive_checks["n"] <= 2

            launched = []
            res = lb.run_self_replace(
                target,
                1234,
                app_exe,
                app,
                pid_alive_fn=alive,
                sleep_fn=lambda s: None,
                timeout_sec=1.0,
                popen_fn=lambda args, **kw: launched.append((list(args), kw)),
            )
            self.assertEqual(res.action, "self_replace_handoff")
            self.assertTrue(res.launched)
            self.assertGreaterEqual(alive_checks["n"], 3)
            self.assertEqual(len(launched), 1)
            self.assertTrue(launched[0][0][0].endswith("AkiAgent.exe"))

    def test_cleanup_stale_mei_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            old = root / "_MEI11111"
            fresh = root / "_MEI22222"
            other = root / "keepdir"
            for d in (old, fresh, other):
                d.mkdir()
                (d / "x.txt").write_text("x", encoding="utf-8")
            old_time = 1_000_000_000
            os.utime(old, (old_time, old_time))
            os.utime(other, (old_time, old_time))
            removed = lb.cleanup_stale_mei_dirs(root, min_age_hours=24)
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(other.exists())

    def test_missing_app_exe_reports_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td), "0.7.1")
            (app / "dist" / "AkiAgent.exe").unlink()
            res, launched, dialogs = self._run(app, is_app_running_fn=lambda: False)
            self.assertEqual(res.action, "error")
            self.assertFalse(res.launched)
            self.assertEqual(launched, [])
            self.assertEqual(len(dialogs), 1)


class TestUpdaterLauncherHelpers(unittest.TestCase):
    def test_launched_by_launcher_flag_and_env(self):
        self.assertTrue(launched_by_launcher([UPDATE_SKIP_FLAG], {}))
        self.assertTrue(launched_by_launcher([], {LAUNCHER_ENV: "1"}))
        self.assertFalse(launched_by_launcher([], {}))


if __name__ == "__main__":
    unittest.main()
