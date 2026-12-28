"""v0.8.0 자동 업데이트 핸드오버(임시 업데이터 사본 → PID 대기 → 교체 → 재실행) · 진행률 연동 테스트."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import aki_bootstrap as lb
from aki_agent.progress import STATE_DONE, ProgressTracker, compute_percent
from aki_agent.updater import (
    APPLY_RELAUNCH_FLAG,
    WAIT_PID_FLAG,
    UpdateInfo,
    download_update_zip,
    perform_update,
    spawn_update_handover,
)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


class _FakeDownloadResp:
    def __init__(self, data: bytes, headers: dict[str, str] | None = None) -> None:
        self._data = data
        self.headers = headers if headers is not None else {"Content-Length": str(len(data))}

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size: int = 1024):
        # 실제 응답은 256KB 청크를 요청받더라도 작은 파일은 한 번에 올 수 있다 → 중간 진행률을 보기 위해 작게 나눠 준다.
        step = max(1, min(max(1, chunk_size), len(self._data) // 4 or 1))
        for i in range(0, len(self._data), step):
            yield self._data[i : i + step]


def _zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_app(root: Path, version: str = "0.7.3") -> Path:
    app = root / "aki-agent"
    (app / "dist").mkdir(parents=True, exist_ok=True)
    (app / "aki_agent").mkdir(parents=True, exist_ok=True)
    (app / "config").mkdir(parents=True, exist_ok=True)
    (app / "memory").mkdir(parents=True, exist_ok=True)
    (app / "aki_agent" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (app / "aki_agent" / "sample.py").write_text("VERSION = 'old'\n", encoding="utf-8")
    (app / "dist" / "AkiAgent.exe").write_bytes(b"OLD-APP-EXE")
    (app / "dist" / "AkiAgentLauncher.exe").write_bytes(b"OLD-LAUNCHER-EXE")
    (app / "config" / "agent.json").write_text('{"custom": true}', encoding="utf-8")
    (app / "memory" / "chat.jsonl").write_text("keep-memory", encoding="utf-8")
    return app


def _stage_pending(app: Path, version: str = "0.8.0") -> None:
    stg = app / ".update_staging"
    (stg / "aki_agent").mkdir(parents=True)
    (stg / "aki_agent" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (stg / "aki_agent" / "sample.py").write_text("VERSION = 'new'\n", encoding="utf-8")
    (stg / "dist").mkdir()
    (stg / "dist" / "AkiAgent.exe").write_bytes(b"NEW-APP-EXE")
    (stg / "dist" / "AkiAgentLauncher.exe").write_bytes(b"NEW-LAUNCHER-EXE")
    (app / ".update_pending.json").write_text(
        json.dumps({"version": version, "sha256": "b" * 64, "staging_dir": ".update_staging"}),
        encoding="utf-8",
    )


class TestSpawnHandover(unittest.TestCase):
    def test_spawn_copies_launcher_to_temp_and_uses_detached_args(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            tmp = root / "temp"
            calls = []

            def popen(args, **kwargs):
                calls.append((list(args), kwargs))
                return object()

            res = spawn_update_handover(app, 4321, temp_dir=tmp, popen_fn=popen)
            self.assertTrue(res["spawned"])
            self.assertEqual(res["error"], "")
            temp_exe = Path(res["temp_exe"])
            self.assertTrue(temp_exe.is_file())
            self.assertEqual(temp_exe.name, "AkiAgentUpdater.exe")
            self.assertEqual(temp_exe.read_bytes(), b"OLD-LAUNCHER-EXE")  # 복사 원본은 영구 런처
            self.assertEqual(len(calls), 1)
            args, kwargs = calls[0]
            self.assertEqual(args[0], str(temp_exe))
            self.assertIn(APPLY_RELAUNCH_FLAG, args)
            self.assertEqual(args[args.index(APPLY_RELAUNCH_FLAG) + 1], str(app.resolve()))
            self.assertIn(WAIT_PID_FLAG, args)
            self.assertEqual(args[args.index(WAIT_PID_FLAG) + 1], "4321")
            self.assertEqual(kwargs["cwd"], str(app.resolve()))
            self.assertTrue(kwargs.get("start_new_session") or "creationflags" in kwargs)
            # 영구 런처는 삭제·이동되지 않았다
            self.assertTrue((app / "dist" / "AkiAgentLauncher.exe").is_file())
            self.assertEqual((app / "dist" / "AkiAgentLauncher.exe").read_bytes(), b"OLD-LAUNCHER-EXE")

    def test_spawn_prefers_staged_new_launcher_over_old_installed(self):
        """기존 설치 런처가 v0.7.3(새 플래그 미지원)이어도 스테이징된 새 런처로 핸드오버한다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            _stage_pending(app, "0.8.0")  # .update_staging/dist/AkiAgentLauncher.exe (NEW)
            tmp = root / "temp"
            calls = []
            res = spawn_update_handover(app, 777, temp_dir=tmp, popen_fn=lambda a, **k: calls.append(a))
            self.assertTrue(res["spawned"])
            self.assertEqual(Path(res["temp_exe"]).read_bytes(), b"NEW-LAUNCHER-EXE")
            # 기존 영구 런처는 건드리지 않음
            self.assertEqual((app / "dist" / "AkiAgentLauncher.exe").read_bytes(), b"OLD-LAUNCHER-EXE")

    def test_spawn_missing_launcher_returns_error_without_raising(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))
            (app / "dist" / "AkiAgentLauncher.exe").unlink()
            calls = []
            res = spawn_update_handover(app, 1, temp_dir=Path(td) / "tmp", popen_fn=lambda a, **k: calls.append(a))
            self.assertFalse(res["spawned"])
            self.assertIn("AkiAgentLauncher.exe", res["error"])
            self.assertEqual(calls, [])

    def test_spawn_copy_failure_returns_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))

            def bad_copy(src, dst):
                raise OSError("disk full")

            res = spawn_update_handover(app, 1, temp_dir=Path(td) / "tmp", copy_fn=bad_copy)
            self.assertFalse(res["spawned"])
            self.assertIn("disk full", res["error"])

    def test_spawn_popen_failure_returns_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))

            def bad_popen(args, **kwargs):
                raise OSError("access denied")

            res = spawn_update_handover(app, 1, temp_dir=Path(td) / "tmp", popen_fn=bad_popen)
            self.assertFalse(res["spawned"])
            self.assertIn("access denied", res["error"])


class TestPerformUpdateWithHandoverAndProgress(unittest.TestCase):
    def test_frozen_update_stages_spawns_handover_and_reports_real_download_progress(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            zdata = _zip_bytes(
                {
                    "aki-agent/aki_agent/__init__.py": '__version__ = "0.8.0"\n',
                    "aki-agent/dist/AkiAgent.exe": b"NEW-APP-EXE",
                    "aki-agent/dist/AkiAgentLauncher.exe": b"NEW-LAUNCHER-EXE",
                    "aki-agent/config/agent.json": '{"should_not": "overwrite"}',
                    "aki-agent/memory/chat.jsonl": "overwrite",
                }
            )
            sha = hashlib.sha256(zdata).hexdigest()
            upd = UpdateInfo(
                current_version="0.7.3",
                latest_version="0.8.0",
                download_url="https://example.invalid/aki-agent-0.8.0.zip",
                sha256=sha,
                has_update=True,
            )
            tracker = ProgressTracker(clock=_FakeClock())
            seen_percents: list[int | None] = []
            seen_states: list[str] = []
            tracker.subscribe(lambda s: (seen_states.append(s.state), seen_percents.append(s.percent)))

            calls = []
            res = perform_update(
                upd,
                app,
                is_frozen_exe=True,
                http_get=lambda url, stream=True, timeout=60: _FakeDownloadResp(zdata),
                progress=tracker,
                parent_pid=5555,
                temp_dir=root / "temp",
                launcher=lambda args, **kw: calls.append((list(args), kw)),
            )
            self.assertEqual(res["mode"], "staged_for_launcher")
            self.assertTrue(res["requires_exit"])
            self.assertIn("자동으로 다시 켜집니다", res["message"])
            self.assertTrue(res["handover"]["spawned"])
            self.assertEqual(len(calls), 1)
            args, kwargs = calls[0]
            self.assertEqual(args[args.index(WAIT_PID_FLAG) + 1], "5555")
            self.assertTrue(Path(args[0]).is_file())
            # 임시 업데이터는 스테이징된 새 런처(플래그 지원)를 복사한 것
            self.assertEqual(Path(args[0]).read_bytes(), b"NEW-LAUNCHER-EXE")
            # 스테이징·예약 파일 준비
            self.assertTrue((app / ".update_staging" / "aki_agent" / "__init__.py").is_file())
            pending = json.loads((app / ".update_pending.json").read_text(encoding="utf-8"))
            self.assertEqual(pending["version"], "0.8.0")
            # 실행 중 앱은 건들지 않았고 영구 런처도 그대로
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"OLD-APP-EXE")
            self.assertEqual((app / "dist" / "AkiAgentLauncher.exe").read_bytes(), b"OLD-LAUNCHER-EXE")
            # 진행률: 실제 바이트 기준 중간 퍼센트(0<p<100)가 관측되고 마지막은 완료 100%
            mid = [p for p in seen_percents if p is not None and 0 < p < 100]
            self.assertTrue(mid, f"mid percents not observed: {seen_percents}")
            snap = tracker.snapshot()
            self.assertEqual(snap.state, STATE_DONE)
            self.assertEqual(snap.percent, 100)
            self.assertEqual(snap.bytes_total, len(zdata))
            self.assertEqual(snap.stage_total, 3)
            self.assertIn("업데이트 v0.8.0", snap.title)

    def test_frozen_update_without_launcher_reports_handover_failure_but_keeps_staging(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            (app / "dist" / "AkiAgentLauncher.exe").unlink()
            zdata = _zip_bytes({"aki-agent/aki_agent/__init__.py": '__version__ = "0.8.0"\n'})
            sha = hashlib.sha256(zdata).hexdigest()
            upd = UpdateInfo("0.7.3", "0.8.0", "https://example.invalid/a.zip", sha, has_update=True)
            res = perform_update(
                upd,
                app,
                is_frozen_exe=True,
                http_get=lambda url, stream=True, timeout=60: _FakeDownloadResp(zdata),
                parent_pid=1,
                temp_dir=root / "temp",
                launcher=lambda args, **kw: (_ for _ in ()).throw(AssertionError("should not spawn")),
            )
            self.assertEqual(res["mode"], "staged_for_launcher")
            self.assertFalse(res["handover"]["spawned"])
            self.assertIn("자동 업데이터를 시작하지 못했어요", res["message"])
            self.assertTrue((app / ".update_staging").is_dir())
            self.assertTrue((app / ".update_pending.json").is_file())

    def test_download_progress_callback_uses_content_length(self):
        zdata = b"x" * 1000
        sha = hashlib.sha256(zdata).hexdigest()
        seen: list[tuple[int, int]] = []
        with tempfile.TemporaryDirectory() as td:
            path = download_update_zip(
                "https://example.invalid/a.zip",
                Path(td),
                sha,
                http_get=lambda url, stream=True, timeout=60: _FakeDownloadResp(zdata, {"Content-Length": "1000"}),
                progress_cb=lambda d, t: seen.append((d, t)),
            )
            self.assertTrue(path.is_file())
        self.assertEqual(seen[0], (0, 1000))
        self.assertEqual(seen[-1], (1000, 1000))
        self.assertTrue(any(0 < d < 1000 for d, _ in seen))
        self.assertEqual(compute_percent(seen[-1][0], seen[-1][1]), 100)

    def test_download_progress_without_content_length_has_no_fake_percent(self):
        zdata = b"y" * 600
        sha = hashlib.sha256(zdata).hexdigest()
        seen: list[tuple[int, int]] = []
        with tempfile.TemporaryDirectory() as td:
            download_update_zip(
                "https://example.invalid/a.zip",
                Path(td),
                sha,
                http_get=lambda url, stream=True, timeout=60: _FakeDownloadResp(zdata, {}),
                progress_cb=lambda d, t: seen.append((d, t)),
            )
        self.assertTrue(seen)
        self.assertTrue(all(t == 0 for _, t in seen))
        self.assertIsNone(compute_percent(seen[-1][0], seen[-1][1]))


class TestApplyPendingAndRelaunch(unittest.TestCase):
    def test_full_handover_applies_replaces_app_preserves_launcher_and_relaunches(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            _stage_pending(app, "0.8.0")
            alive_calls = {"n": 0}

            def alive(pid):
                self.assertEqual(pid, 9999)
                alive_calls["n"] += 1
                return alive_calls["n"] <= 2  # 두 번 살아 있음 → 세 번째엔 종료

            popped = []
            res = lb.run_apply_pending_and_relaunch(
                app,
                9999,
                pid_alive_fn=alive,
                sleep_fn=lambda s: None,
                popen_fn=lambda args, **kw: popped.append((list(args), kw)),
            )
            self.assertEqual(res.action, "pending_applied_relaunched")
            self.assertTrue(res.launched)
            self.assertEqual(res.updated_from, "0.7.3")
            self.assertEqual(res.updated_to, "0.8.0")
            self.assertEqual(len(popped), 1)
            args, kwargs = popped[0]
            self.assertTrue(args[0].endswith("AkiAgent.exe"))
            self.assertIn(lb.LAUNCH_APP_FLAG, args)
            self.assertEqual(kwargs["env"][lb.LAUNCHER_ENV], "1")
            # 새 버전 적용
            self.assertEqual(lb.read_local_version(app), "0.8.0")
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"NEW-APP-EXE")
            self.assertEqual((app / "aki_agent" / "sample.py").read_text(encoding="utf-8"), "VERSION = 'new'\n")
            # 영구 런처는 자동 핸드오버에서 교체·삭제·이동하지 않고 그대로 유지
            self.assertTrue((app / "dist" / "AkiAgentLauncher.exe").is_file())
            self.assertEqual((app / "dist" / "AkiAgentLauncher.exe").read_bytes(), b"OLD-LAUNCHER-EXE")
            self.assertFalse((app / "dist" / "AkiAgentLauncher.exe.new").exists())
            # 사용자 데이터 보존
            self.assertEqual((app / "config" / "agent.json").read_text(encoding="utf-8"), '{"custom": true}')
            self.assertEqual((app / "memory" / "chat.jsonl").read_text(encoding="utf-8"), "keep-memory")
            # 예약본 정리 + 로그 + 마지막 오류 없음
            self.assertFalse((app / ".update_pending.json").exists())
            self.assertFalse((app / ".update_staging").exists())
            self.assertIsNone(lb.read_last_error(app))
            log = (app / "outputs" / "logs" / "launcher.log").read_text(encoding="utf-8")
            self.assertIn("apply-pending-and-relaunch start", log)
            self.assertIn("영구 런처는 자동 핸드오버에서 그대로 유지", log)
            self.assertIn("예약 업데이트 자동 적용 완료: 0.7.3 → 0.8.0", log)

    def test_pid_wait_timeout_defers_and_preserves_pending(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            _stage_pending(app, "0.8.0")
            sleeps: list[float] = []
            popped = []
            res = lb.run_apply_pending_and_relaunch(
                app,
                77,
                pid_alive_fn=lambda pid: True,  # 끝나지 않음
                sleep_fn=sleeps.append,
                wait_timeout_sec=1.0,
                popen_fn=lambda args, **kw: popped.append(args),
            )
            self.assertEqual(len(sleeps), 4)  # 1.0 / 0.25 = 4회 대기 후 포기
            self.assertEqual(res.action, "apply_deferred_parent_alive")
            self.assertFalse(res.launched)
            self.assertEqual(popped, [])
            # 기존 앱·예약본을 건드리지 않는다(다음 실행 때 적용)
            self.assertEqual(lb.read_local_version(app), "0.7.3")
            self.assertTrue((app / ".update_pending.json").is_file())
            self.assertTrue((app / ".update_staging").is_dir())
            self.assertIn("업데이트 적용을 미뤘습니다", lb.read_last_error(app)["message"])
            log = (app / "outputs" / "logs" / "launcher.log").read_text(encoding="utf-8")
            self.assertIn("종료되지 않아", log)

    def test_apply_failure_rolls_back_records_last_error_and_relaunches_old_version(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = _make_app(root)
            _stage_pending(app, "0.8.0")
            # 손상된 스테이징: 파일이 있어야 할 자리에 폴더가 와서 교체가 실패한다
            bad = app / ".update_staging" / "aki_agent" / "sample.py" / "blocker"
            (app / ".update_staging" / "aki_agent" / "sample.py").unlink()  # 파일 자리에 폴더를 만들어 손상
            bad.parent.mkdir(parents=True)
            bad.write_text("x", encoding="utf-8")
            sleeps: list[float] = []
            popped = []
            res = lb.run_apply_pending_and_relaunch(
                app,
                77,
                pid_alive_fn=lambda pid: False,
                sleep_fn=sleeps.append,
                max_apply_attempts=2,
                apply_retry_delay_sec=0.5,
                popen_fn=lambda args, **kw: popped.append(args),
            )
            self.assertEqual(res.action, "apply_failed_launched")
            self.assertTrue(res.launched)
            self.assertIn("업데이트 적용 실패", res.error)
            self.assertEqual(res.updated_from, "")  # 적용 성공 기록 없음
            # 롤백: 원래 버전 유지
            self.assertEqual(lb.read_local_version(app), "0.7.3")
            self.assertEqual((app / "aki_agent" / "sample.py").read_text(encoding="utf-8"), "VERSION = 'old'\n")
            self.assertEqual((app / "dist" / "AkiAgent.exe").read_bytes(), b"OLD-APP-EXE")
            self.assertEqual(len(popped), 1)  # 원래 앱 재실행
            self.assertEqual(len(sleeps), 1)  # 재시도 사이 1번 대기
            # 실패를 다음 앱 실행 때 알 수 있게 기록 + 손상된 예약본 정리
            err = lb.read_last_error(app)
            self.assertIsNotNone(err)
            self.assertIn("업데이트 적용 실패", err["message"])
            self.assertFalse((app / ".update_pending.json").exists())
            self.assertFalse((app / ".update_staging").exists())

    def test_missing_staging_relaunches_old_app_and_clears_pending(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))
            (app / ".update_pending.json").write_text(json.dumps({"version": "0.8.0"}), encoding="utf-8")
            popped = []
            res = lb.run_apply_pending_and_relaunch(
                app, 1, pid_alive_fn=lambda pid: False, sleep_fn=lambda s: None, popen_fn=lambda a, **k: popped.append(a)
            )
            self.assertEqual(res.action, "pending_missing_launched")
            self.assertTrue(res.launched)
            self.assertFalse((app / ".update_pending.json").exists())
            self.assertEqual(len(popped), 1)
            self.assertEqual(lb.read_local_version(app), "0.7.3")

    def test_no_pending_at_all_still_launches_app(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))
            popped = []
            res = lb.run_apply_pending_and_relaunch(
                app, None, popen_fn=lambda a, **k: popped.append(a), sleep_fn=lambda s: None
            )
            self.assertEqual(res.action, "pending_missing_launched")
            self.assertTrue(res.launched)
            self.assertEqual(len(popped), 1)

    def test_missing_app_exe_after_apply_sets_error_and_last_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))
            _stage_pending(app, "0.8.0")
            (app / "dist" / "AkiAgent.exe").unlink()  # 새 zip에는 exe가 있으므로 적용 후엔 생기지만,
            # 스테이징에서 exe를 빼서 재실행 실패 상황을 만든다
            (app / ".update_staging" / "dist" / "AkiAgent.exe").unlink()
            res = lb.run_apply_pending_and_relaunch(
                app, 1, pid_alive_fn=lambda pid: False, sleep_fn=lambda s: None, popen_fn=lambda a, **k: None
            )
            self.assertEqual(res.action, "pending_applied_relaunched")
            self.assertFalse(res.launched)
            self.assertIn("다시 실행하지 못했습니다", res.error)
            self.assertIsNotNone(lb.read_last_error(app))

    def test_main_apply_relaunch_flag_dispatch(self):
        captured = {}

        def fake_run(app_dir, wait_pid=None):
            captured["app_dir"] = app_dir
            captured["wait_pid"] = wait_pid
            return lb.RunResult(action="pending_applied_relaunched", launched=True)

        orig = lb.run_apply_pending_and_relaunch
        lb.run_apply_pending_and_relaunch = fake_run  # type: ignore[assignment]
        try:
            rc = lb.main([APPLY_RELAUNCH_FLAG, "/tmp/aki-app", WAIT_PID_FLAG, "1234"])
            self.assertEqual(rc, 0)
            self.assertEqual(captured, {"app_dir": "/tmp/aki-app", "wait_pid": 1234})
            lb.run_apply_pending_and_relaunch = lambda app_dir, wait_pid=None: lb.RunResult(
                action="apply_failed_launched", launched=False
            )  # type: ignore[assignment]
            rc2 = lb.main([APPLY_RELAUNCH_FLAG, "/tmp/aki-app"])
            self.assertEqual(rc2, 1)
        finally:
            lb.run_apply_pending_and_relaunch = orig  # type: ignore[assignment]

    def test_launcher_download_and_verify_reports_progress(self):
        zdata = b"z" * 600_000
        sha = hashlib.sha256(zdata).hexdigest()
        seen: list[tuple[int, int]] = []

        class Resp:
            status = 200
            headers = {"Content-Length": str(len(zdata))}

            def __init__(self):
                self._buf = io.BytesIO(zdata)

            def read(self, n=-1):
                # 256KB 요청이어도 100KB 단위로 나눠 돌려준다(중간 진행률 관찰)
                return self._buf.read(min(n, 100_000) if n and n > 0 else n)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "a.zip"
            lb.download_and_verify(
                "https://example.invalid/a.zip",
                dest,
                sha,
                opener=lambda req, timeout=10: Resp(),
                progress_cb=lambda d, t: seen.append((d, t)),
            )
            self.assertTrue(dest.is_file())
        self.assertEqual(seen[0], (0, 600_000))
        self.assertEqual(seen[-1], (600_000, 600_000))
        self.assertTrue(any(0 < d < 600_000 for d, _ in seen))

    def test_self_replace_keeps_target_file_present(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(Path(td))
            target = app / "dist" / "AkiAgentLauncher.exe"
            target.write_bytes(b"OLD")
            popped = []
            res = lb.run_self_replace(
                target,
                1,
                app / "dist" / "AkiAgent.exe",
                app,
                pid_alive_fn=lambda pid: False,
                sleep_fn=lambda s: None,
                popen_fn=lambda a, **k: popped.append(a),
            )
            self.assertEqual(res.action, "self_replace_handoff")
            self.assertTrue(target.is_file())
            self.assertFalse(target.with_name(target.name + ".swap").exists())
            self.assertEqual(len(popped), 1)


class TestTrayLastUpdateError(unittest.TestCase):
    def test_pop_update_last_error_reads_once_and_deletes(self):
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "config").mkdir()
            pkg = Path(__file__).resolve().parent.parent
            (root / "config" / "agent.example.json").write_text(
                (pkg / "config" / "agent.example.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
            (root / "config" / "persona.aki.example.json").write_text(
                (pkg / "config" / "persona.aki.example.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
            cfg = load_config(base_dir=root)

            class _DummyServer:
                stop_on_exit = False

                def ensure_running(self):
                    return None

            ctrl = TrayController(base_dir=root, cfg=cfg, server_manager=_DummyServer())
            (root / ".update_last_error.json").write_text(
                json.dumps({"time": "2026-12-28T20:00:00+09:00", "message": "SHA-256 불일치"}),
                encoding="utf-8",
            )
            self.assertEqual(ctrl.pop_update_last_error(), "SHA-256 불일치")
            self.assertEqual(ctrl.pop_update_last_error(), "")
            self.assertFalse((root / ".update_last_error.json").exists())


if __name__ == "__main__":
    unittest.main()
