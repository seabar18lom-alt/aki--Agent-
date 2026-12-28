import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

import aki_agent
import check_env
import run_tray
from aki_agent.approval import ApprovalQueue, PendingAction
from aki_agent.brain import Brain, BrainError, DailyCostTracker, LocalMemory
from aki_agent.cmd_worker import CmdAccessError, CmdWorker
from aki_agent.config import load_config
from aki_agent.env_check import (
    check_fallback_api_key,
    check_gpt_sovits_ref,
    check_ollama,
    check_updater_channel,
    format_env_report,
)
from aki_agent.file_worker import FileAccessError, FileWorker
from aki_agent.tray_app import (
    TrayController,
    TraySettings,
    effective_app_version,
    format_chat_bubble_html,
    format_model_badges,
    load_tray_settings,
    save_tray_settings,
)
from aki_agent.updater import (
    UpdateError,
    UpdateInfo,
    check_for_update,
    download_update_zip,
    perform_update,
    write_updater_bat,
)
from aki_agent.voice import AudioPlaybackController, SynthesisResult

PKG_ROOT = Path(__file__).resolve().parent.parent


class _FakeResp:
    def __init__(self, payload=None, status_code=200, content=b"", chunks=None):
        self._payload = payload
        self.status_code = status_code
        self.content = content
        self._chunks = chunks

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.exceptions.HTTPError(f"HTTP {self.status_code}")
            err.response = self
            raise err

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def iter_content(self, chunk_size=1024):
        if self._chunks is not None:
            for c in self._chunks:
                yield c
        elif self.content:
            yield self.content


class _FakePlaybackProc:
    def __init__(self, block_event: threading.Event | None = None, rc: int = 0):
        self._block = block_event
        self._rc = rc
        self.terminated = False
        self.killed = False
        self._done = False

    def poll(self):
        return None if not self._done else self._rc

    def terminate(self):
        self.terminated = True
        self._done = True
        if self._block is not None:
            self._block.set()

    def kill(self):
        self.killed = True
        self._done = True
        if self._block is not None:
            self._block.set()

    def wait(self, timeout=None):
        if self._block is not None:
            self._block.wait(timeout=timeout)
        self._done = True
        return self._rc


class TestV050VersionAndDefaults(unittest.TestCase):
    def test_version_and_example_defaults_match_v050_contract(self):
        self.assertEqual(aki_agent.__version__, "0.9.1")
        cfg = load_config(base_dir=PKG_ROOT, config_path=PKG_ROOT / "config" / "agent.example.json")
        self.assertEqual(cfg.version, aki_agent.__version__)
        self.assertTrue(cfg.updater["enabled"])
        self.assertEqual(
            cfg.updater["manifest_url"],
            "https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest",
        )
        self.assertFalse(cfg.updater["auto_apply"])
        gs = cfg.voice["gpt_sovits"]
        self.assertEqual(gs["ref_audio_path"], "assets/18_ref_cut.wav")
        self.assertEqual(gs["text_split_method"], "cut1")
        self.assertEqual(gs["extra_params"]["temperature"], 1)
        self.assertTrue((PKG_ROOT / "CHANGELOG_v0.5.0.md").exists())
        self.assertTrue((PKG_ROOT / "assets" / "18_ref_cut.wav").exists())


class TestV050TraySettingsAndUX(unittest.TestCase):
    def test_all_settings_save_reload_and_persist_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
            (cfg_dir / "agent.example.json").write_text(json.dumps(example, ensure_ascii=False), encoding="utf-8")
            (cfg_dir / "persona.aki.example.json").write_text(
                (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            ctrl = TrayController(base_dir=root)
            new_st = TraySettings(
                voice_enabled=True,
                gpt_sovits_enabled=True,
                server_auto_start=False,
                server_install_dir="D:/Apps/GPT-SoVITS",
                server_python_exe="runtime/python311.exe",
                server_yaml="GPT_SoVITS/configs/custom_infer.yaml",
                sovits_weights_path="D:/Models/aki_v5.pth",
                gpt_weights_path="D:/Models/aki_v5.ckpt",
                ref_audio_path="assets/18_ref_cut.wav",
                text_split_method="cut2",
                temperature=0.8,
                auto_play=False,
                updater_enabled=True,
                updater_manifest_url="https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest",
                updater_auto_apply=True,
                ollama_host="http://127.0.0.1:11435",
                ollama_model="qwen2.5:14b",
                hybrid_enabled=False,
                fallback_api_enabled=True,
                fallback_api_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                fallback_api_model="gemini-2.5-pro",
                fallback_api_key_env="CUSTOM_GEMINI_KEY",
            )
            save_tray_settings(root, new_st)

            # 즉시 반영 검증
            ctrl.reload_config()
            self.assertEqual(ctrl.server.install_dir_raw, "D:/Apps/GPT-SoVITS")
            self.assertEqual(ctrl.server.python_exe_raw, "runtime/python311.exe")
            self.assertEqual(ctrl.server.yaml_raw, "GPT_SoVITS/configs/custom_infer.yaml")
            self.assertFalse(ctrl.server.auto_start)
            self.assertEqual(ctrl.cfg.brain["ollama_host"], "http://127.0.0.1:11435")
            self.assertEqual(ctrl.cfg.brain["ollama_model"], "qwen2.5:14b")
            self.assertFalse(ctrl.cfg.brain["hybrid"]["enabled"])
            self.assertEqual(ctrl.cfg.brain["fallback_api"]["model"], "gemini-2.5-pro")
            self.assertEqual(ctrl.cfg.brain["fallback_api"]["api_key_env"], "CUSTOM_GEMINI_KEY")

            # 재시작 시 유지 검증 (새로 load_config)
            restarted_cfg = load_config(base_dir=root)
            loaded = load_tray_settings(restarted_cfg)
            self.assertEqual(loaded.server_install_dir, "D:/Apps/GPT-SoVITS")
            self.assertEqual(loaded.sovits_weights_path, "D:/Models/aki_v5.pth")
            self.assertEqual(loaded.gpt_weights_path, "D:/Models/aki_v5.ckpt")
            self.assertEqual(loaded.text_split_method, "cut2")
            self.assertEqual(loaded.temperature, 0.8)
            self.assertTrue(loaded.updater_auto_apply)
            self.assertEqual(loaded.ollama_host, "http://127.0.0.1:11435")
            self.assertEqual(loaded.ollama_model, "qwen2.5:14b")
            self.assertFalse(loaded.hybrid_enabled)
            self.assertEqual(loaded.fallback_api_model, "gemini-2.5-pro")
            self.assertEqual(loaded.fallback_api_key_env, "CUSTOM_GEMINI_KEY")
            # 기존 YouTube 보안 키 보존
            self.assertEqual(restarted_cfg.youtube["default_privacy_status"], "private")

            badges = format_model_badges(restarted_cfg, "정상 (gpt_sovits)")
            self.assertEqual(badges["pth"], "aki_v5.pth")
            self.assertEqual(badges["ckpt"], "aki_v5.ckpt")
            self.assertEqual(badges["wav"], "18_ref_cut.wav")
            self.assertEqual(badges["voice_status"], "정상 (gpt_sovits)")

    def test_chat_bubble_html_escapes_and_preserves_multiline(self):
        user_html = format_chat_bubble_html("user", "첫 줄\n<script>alert(1)</script>")
        self.assertIn("첫 줄<br>&lt;script&gt;alert(1)&lt;/script&gt;", user_html)
        self.assertNotIn("<script>", user_html)
        aki_html = format_chat_bubble_html("assistant", "반가워요!\n둘째 줄", "ollama:qwen2.5:7b")
        self.assertIn("반가워요!<br>둘째 줄", aki_html)
        self.assertIn("ollama:qwen2.5:7b", aki_html)

    def test_audio_playback_stop_and_replay_controller(self):
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "sample.wav"
            wav.write_bytes(b"RIFFtest")

            block_evt = threading.Event()
            procs: list[_FakePlaybackProc] = []

            def fake_popen(cmd, **kwargs):
                proc = _FakePlaybackProc(block_event=block_evt if len(procs) == 0 else None, rc=0)
                procs.append(proc)
                return proc

            playback = AudioPlaybackController(popen=fake_popen)
            with mock.patch("aki_agent.voice._build_play_command", return_value=["dummy-player", str(wav)]):
                # 1) 비동기 재생 시작 후 중지 검증
                results: list[bool] = []
                t = threading.Thread(target=lambda: results.append(playback.play(wav, blocking=True)))
                t.start()
                for _ in range(50):
                    if playback.is_playing():
                        break
                    time.sleep(0.01)
                self.assertTrue(playback.stop())
                t.join(timeout=2)
                self.assertEqual(results, [False])
                self.assertTrue(procs[0].terminated)

                # 2) TrayController의 다시듣기 연결 검증
                cfg = load_config(base_dir=PKG_ROOT)
                ctrl = TrayController(base_dir=PKG_ROOT, cfg=cfg, playback=playback)
                ok_empty, msg_empty = ctrl.replay_last_audio()
                self.assertFalse(ok_empty)
                self.assertIn("없어요", msg_empty)

                ctrl.last_audio_path = wav
                ok_replay, msg_replay = ctrl.replay_last_audio()
                self.assertTrue(ok_replay)
                self.assertIn("sample.wav", msg_replay)

    def test_tray_send_chat_handles_brain_error_without_crashing_and_tracks_audio(self):
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "reply.wav"
            wav.write_bytes(b"RIFFok")

            class _FailingBrain:
                def chat(self, text):
                    raise BrainError("로컬 Ollama 서버에 연결할 수 없어요.")

            cfg = load_config(base_dir=PKG_ROOT)
            ctrl_fail = TrayController(base_dir=PKG_ROOT, cfg=cfg, brain_factory=lambda c: _FailingBrain())
            reply, note = ctrl_fail.send_chat("안녕", speak=False)
            self.assertIn("Ollama", reply)
            self.assertEqual(note, "응답 실패")

            class _OkBrain:
                def chat(self, text):
                    from aki_agent.brain import BrainReply

                    return BrainReply(text="안녕!", provider="ollama", model="qwen2.5:7b")

            class _OkVoice:
                def speak(self, text, play=True):
                    return SynthesisResult(
                        text=text,
                        output_path=wav,
                        adapter_name="gpt_sovits",
                        used_fallback=False,
                        played=True,
                        detail="ok",
                    )

            ctrl_ok = TrayController(
                base_dir=PKG_ROOT,
                cfg=cfg,
                brain_factory=lambda c: _OkBrain(),
                voice_factory=lambda c: _OkVoice(),
            )
            reply2, note2 = ctrl_ok.send_chat("안녕", speak=True)
            self.assertEqual(reply2, "안녕!")
            self.assertEqual(ctrl_ok.last_audio_path, wav)
            self.assertIn("gpt_sovits", note2)

    def test_run_tray_resolve_base_dir_handles_dist_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "aki-agent"
            (root / "config").mkdir(parents=True)
            exe = root / "dist" / "AkiAgent.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            with mock.patch.object(run_tray.sys, "frozen", True, create=True), mock.patch.object(
                run_tray.sys, "executable", str(exe)
            ):
                self.assertEqual(run_tray._resolve_base_dir(), root.resolve())


class TestV050UpdaterEdgeCases(unittest.TestCase):
    def test_effective_app_version_prevents_post_update_loop(self):
        self.assertEqual(effective_app_version("0.4.2", "0.5.0"), "0.5.0")
        self.assertEqual(effective_app_version("0.6.0", "0.5.0"), "0.6.0")
        self.assertEqual(effective_app_version("", "0.5.0"), "0.5.0")

    def test_network_errors_return_friendly_korean_update_error(self):
        with self.assertRaises(UpdateError) as ctx1:
            check_for_update(
                {"enabled": True, "manifest_url": "https://example.invalid/latest"},
                "0.5.0",
                http_get=lambda url, timeout=10: (_ for _ in ()).throw(requests.exceptions.Timeout("t")),
            )
        self.assertIn("시간 초과", str(ctx1.exception))

        with self.assertRaises(UpdateError) as ctx2:
            check_for_update(
                {"enabled": True, "manifest_url": "https://example.invalid/latest"},
                "0.5.0",
                http_get=lambda url, timeout=10: (_ for _ in ()).throw(requests.exceptions.ConnectionError("c")),
            )
        self.assertIn("연결할 수 없습니다", str(ctx2.exception))

        with self.assertRaises(UpdateError) as ctx3:
            check_for_update(
                {"enabled": True, "manifest_url": "https://example.invalid/latest"},
                "0.5.0",
                http_get=lambda url, timeout=10: _FakeResp(status_code=403),
            )
        self.assertIn("403", str(ctx3.exception))

    def test_empty_or_invalid_digest_falls_back_to_release_body_sha256(self):
        sha = "d" * 64
        payload = {
            "tag_name": "v0.5.1",
            "body": f"## Release\n- SHA-256: `{sha}`\n",
            "assets": [
                {
                    "name": "other.zip",
                    "browser_download_url": "https://example.invalid/other.zip",
                    "digest": "",
                },
                {
                    "name": "aki-agent-0.5.1.zip",
                    "browser_download_url": "https://example.invalid/aki-agent-0.5.1.zip",
                    "digest": "sha256:invalid-short",
                },
            ],
        }
        info = check_for_update(
            {"enabled": True, "manifest_url": "https://api.github.com/repos/o/r/releases/latest"},
            "0.5.0",
            http_get=lambda url, timeout=10: _FakeResp(payload),
        )
        self.assertTrue(info.has_update)
        self.assertTrue(info.download_url.endswith("aki-agent-0.5.1.zip"))
        self.assertEqual(info.sha256, sha)

    def test_perform_update_skips_when_already_latest(self):
        upd = UpdateInfo(
            current_version="0.5.0",
            latest_version="v0.5.0",
            download_url="https://example.invalid/aki.zip",
            sha256="a" * 64,
            has_update=False,
        )
        called = []
        with tempfile.TemporaryDirectory() as td:
            res = perform_update(
                upd,
                Path(td),
                http_get=lambda *a, **kw: called.append(a),
            )
            self.assertEqual(res["mode"], "up_to_date")
            self.assertFalse(res["requires_exit"])
            self.assertEqual(called, [])

    def test_download_rejects_empty_sha_and_empty_stream_and_cleans_files(self):
        with tempfile.TemporaryDirectory() as td:
            dl = Path(td)
            with self.assertRaises(UpdateError):
                download_update_zip("https://example.invalid/a.zip", dl, "")

            with self.assertRaises(UpdateError) as ctx:
                download_update_zip(
                    "https://example.invalid/a.zip",
                    dl,
                    "a" * 64,
                    http_get=lambda url, stream=True, timeout=10: _FakeResp(chunks=[b""]),
                )
            self.assertIn("비어 있습니다", str(ctx.exception))
            self.assertFalse((dl / "update_download.zip.part").exists())
            self.assertFalse((dl / "update_download.zip").exists())

    def test_updater_bat_is_pure_ascii_crlf_even_under_korean_directory(self):
        with tempfile.TemporaryDirectory() as td:
            korean_dir = Path(td) / "사용자_폴더" / "aki-agent"
            staging = korean_dir / ".update_staging"
            staging.mkdir(parents=True)
            bat = write_updater_bat(korean_dir, staging)
            raw = bat.read_bytes()
            # 순수 ASCII 확인
            text = raw.decode("ascii")
            self.assertIn("\r\n", text)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
            self.assertIn("tasklist", text)
            self.assertIn("robocopy", text)
            self.assertIn(".backup_prev", text)
            self.assertIn("dist\\AkiAgent.exe", text)
            self.assertIn("%~dp0", text)


class TestV050BrainAndSecurity(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.mem = LocalMemory(self.root / "memory")
        self.tracker = DailyCostTracker(self.root / "usage.json", 1.0)

    def tearDown(self):
        self.td.cleanup()

    def test_brain_korean_guidance_for_ollama_down_timeout_404_and_missing_key(self):
        os.environ.pop("TEST_MISSING_GEMINI_KEY", None)
        cfg = {
            "ollama_host": "http://127.0.0.1:11434",
            "ollama_model": "qwen2.5:7b",
            "ollama_timeout_sec": 15,
            "fallback_api": {
                "enabled": True,
                "api_key_env": "TEST_MISSING_GEMINI_KEY",
                "model": "gemini-2.5-flash",
            },
        }
        # 1) Ollama 미기동 + Gemini 키 없음
        b_down = Brain(
            cfg,
            {},
            self.mem,
            self.tracker,
            http_post=lambda *a, **kw: (_ for _ in ()).throw(requests.exceptions.ConnectionError("refused")),
        )
        safe_res = b_down.chat_safe("안녕")
        self.assertEqual(safe_res.provider, "error_notice")
        self.assertIn("Ollama", safe_res.text)
        self.assertIn("TEST_MISSING_GEMINI_KEY", safe_res.text)

        # 2) Ollama 타임아웃
        b_to = Brain(
            {**cfg, "fallback_api": {"enabled": False}},
            {},
            self.mem,
            self.tracker,
            http_post=lambda *a, **kw: (_ for _ in ()).throw(requests.exceptions.Timeout("read timeout")),
        )
        with self.assertRaises(BrainError) as ctx_to:
            b_to.chat("안녕")
        self.assertIn("초과", str(ctx_to.exception))

        # 3) Ollama 404 (모델 미설치)
        b_404 = Brain(
            {**cfg, "fallback_api": {"enabled": False}},
            {},
            self.mem,
            self.tracker,
            http_post=lambda *a, **kw: _FakeResp(status_code=404),
        )
        with self.assertRaises(BrainError) as ctx_404:
            b_404.chat("안녕")
        self.assertIn("ollama pull qwen2.5:7b", str(ctx_404.exception))

    def test_file_and_cmd_security_gates_and_traversal_blocks(self):
        ws = self.root / "workspace"
        ws.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("no", encoding="utf-8")
        (ws / "agent.json").write_text("{}", encoding="utf-8")
        (ws / "persona.aki.json").write_text("{}", encoding="utf-8")
        (ws / "note.txt").write_text("hi", encoding="utf-8")

        q = ApprovalQueue(self.root / "pending.json")
        fw = FileWorker({"enabled": True, "allowed_roots": ["workspace"], "allow_delete": True}, self.root, approval_queue=q)
        # agent.json / persona.aki.json 차단
        with self.assertRaises(FileAccessError):
            fw.read_text("agent.json")
        with self.assertRaises(FileAccessError):
            fw.read_text("persona.aki.json")
        # 백슬래시 경로 탈출 차단
        with self.assertRaises(FileAccessError):
            fw.read_text("..\\outside\\secret.txt")
        # 승인된 삭제 payload 변조 차단
        del_res = fw.delete("note.txt")
        act = q.get(del_res.action_id)
        act.payload["path"] = str(outside / "secret.txt")
        q.approve(del_res.action_id)
        with self.assertRaises(FileAccessError):
            fw.execute_approved_delete(act)
        self.assertTrue((outside / "secret.txt").exists())

        # cmd_worker 승인 후 cwd 탈출 변조 차단
        cw = CmdWorker({}, self.root, fw, approval_queue=q)
        tampered = PendingAction(
            action_id="cmd1",
            action_type="cmd_execute",
            summary="tampered cwd",
            payload={"command": "echo ok", "cwd": str(outside), "timeout_sec": 5},
        )
        with self.assertRaises(CmdAccessError):
            cw.execute_approved(tampered)


class TestV050EnvCheck(unittest.TestCase):
    def test_check_env_components_and_korean_report(self):
        cfg = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))

        # 18_ref_cut.wav 확인
        ok_ref, msg_ref = check_gpt_sovits_ref(cfg, base_dir=PKG_ROOT)
        self.assertTrue(ok_ref)
        self.assertIn("18_ref_cut.wav", msg_ref)

        # GEMINI_API_KEY 설정/미설정 확인 (값 노출 금지)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "secret-val-do-not-print"}):
            ok_key, msg_key = check_fallback_api_key(cfg)
            self.assertTrue(ok_key)
            self.assertIn("GEMINI_API_KEY", msg_key)
            self.assertNotIn("secret-val-do-not-print", msg_key)

        # 업데이트 채널 확인 (최신 / 새 버전 / 오프라인)
        ok_up, msg_up = check_updater_channel(
            cfg,
            current_version="0.5.0",
            check_remote=True,
            http_get=lambda url, timeout=4: _FakeResp(
                {
                    "tag_name": "v0.5.0",
                    "body": "",
                    "assets": [{"name": "aki-agent-0.5.0.zip", "browser_download_url": "https://x/a.zip", "digest": f"sha256:{'a'*64}"}],
                }
            ),
        )
        self.assertTrue(ok_up)
        self.assertIn("최신 버전", msg_up)

        ok_new, msg_new = check_updater_channel(
            cfg,
            current_version="0.5.0",
            check_remote=True,
            http_get=lambda url, timeout=4: _FakeResp(
                {
                    "tag_name": "v0.5.1",
                    "body": "",
                    "assets": [{"name": "aki-agent-0.5.1.zip", "browser_download_url": "https://x/a.zip", "digest": f"sha256:{'b'*64}"}],
                }
            ),
        )
        self.assertTrue(ok_new)
        self.assertIn("v0.5.1", msg_new)

        ok_off, msg_off = check_updater_channel(
            cfg,
            current_version="0.5.0",
            check_remote=True,
            http_get=lambda url, timeout=4: (_ for _ in ()).throw(requests.exceptions.ConnectionError("offline")),
        )
        self.assertFalse(ok_off)
        self.assertIn("원격 확인 불가", msg_off)

        # 통합 리포트에 필수 항목 모두 한국어 출력 확인
        report = format_env_report(base_dir=PKG_ROOT, cfg=cfg, check_remote_updater=False)
        for token in (f"aki-agent v{aki_agent.__version__}", "Python", "Ollama", "GPT-SoVITS", "18_ref_cut.wav", "GEMINI_API_KEY", "업데이트 채널"):
            self.assertIn(token, report)

        # check_env.py re-export 확인
        self.assertIs(check_env.check_updater_channel, check_updater_channel)
        self.assertIs(check_env.check_ollama, check_ollama)


if __name__ == "__main__":
    unittest.main()
