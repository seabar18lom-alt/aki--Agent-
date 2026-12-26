import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aki_agent.cli import build_parser
from aki_agent.video_worker import RenderRequest, VideoWorker, VideoWorkerError, resolve_video_python


class TestVideoWorker(unittest.TestCase):
    def test_build_command_flags(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            worker = VideoWorker(
                video_cfg={"cli_module": "lyricsync.cli", "default_encoder": "auto"},
                repo_path=repo,
            )
            req = RenderRequest(
                audio_path=Path("song.wav"),
                output_path=Path("out.mp4"),
                lyrics_path=Path("lyrics.txt"),
                background_path=Path("bg.png"),
                size="가로 FHD · 1920×1080",
                encoder="auto",
                title="밤하늘의 기어",
                artist="Aki",
                template="ytlyrics",
                color_theme="dark",
                dim=30,
                accent="#4A90E2",
                lyrics_offset=0.5,
                preview_path=Path("preview.png"),
                preview_time=12.5,
                dry_run=True,
            )
            cmd = worker.build_command(req)
            self.assertIn("lyricsync.cli", cmd)
            self.assertIn("--encoder", cmd)
            self.assertIn("auto", cmd)
            self.assertIn("--preview", cmd)
            self.assertEqual(cmd[cmd.index("--preview") + 1], str(Path("preview.png").resolve()))
            self.assertIn("--preview-time", cmd)
            self.assertEqual(cmd[cmd.index("--preview-time") + 1], "12.5")
            self.assertIn("--title", cmd)
            self.assertEqual(cmd[cmd.index("--title") + 1], "밤하늘의 기어")
            self.assertIn("--artist", cmd)
            self.assertIn("--template", cmd)
            self.assertIn("--color-theme", cmd)
            self.assertIn("--dim", cmd)
            self.assertEqual(cmd[cmd.index("--dim") + 1], "30")
            self.assertIn("--accent", cmd)
            self.assertIn("--lyrics-offset", cmd)
            self.assertIn("--dry-run", cmd)
            self.assertIn("--json", cmd)
            self.assertTrue(Path(cmd[cmd.index("--audio") + 1]).is_absolute())
            self.assertTrue(Path(cmd[cmd.index("--output") + 1]).is_absolute())

    def test_build_command_dim_from_float_config_uses_int_string(self):
        with tempfile.TemporaryDirectory() as td:
            worker = VideoWorker(video_cfg={"default_dim": 30.0}, repo_path=Path(td))
            req = RenderRequest(audio_path=Path("a.wav"), output_path=Path("b.mp4"))
            cmd = worker.build_command(req)
            self.assertEqual(cmd[cmd.index("--dim") + 1], "30")

        with tempfile.TemporaryDirectory() as td:
            worker = VideoWorker(video_cfg={"default_dim": 35.6}, repo_path=Path(td))
            req = RenderRequest(audio_path=Path("a.wav"), output_path=Path("b.mp4"))
            cmd = worker.build_command(req)
            self.assertEqual(cmd[cmd.index("--dim") + 1], "36")

    def test_build_command_dim_invalid_value_raises(self):
        with tempfile.TemporaryDirectory() as td:
            worker = VideoWorker(video_cfg={"default_dim": "어두움"}, repo_path=Path(td))
            req = RenderRequest(audio_path=Path("a.wav"), output_path=Path("b.mp4"))
            with self.assertRaises(VideoWorkerError):
                worker.build_command(req)

    def test_parser_dim_is_int(self):
        parser = build_parser()
        args = parser.parse_args(["video", "--audio", "a.wav", "--output", "b.mp4", "--dim", "30"])
        self.assertEqual(args.dim, 30)
        self.assertIsInstance(args.dim, int)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["video", "--audio", "a.wav", "--output", "b.mp4", "--dim", "30.5"])

    def test_preview_time_without_preview_path_raises(self):
        worker = VideoWorker({}, Path("/tmp/repo"))
        req = RenderRequest(audio_path=Path("a.wav"), output_path=Path("b.mp4"), preview_time=5.0)
        with self.assertRaises(VideoWorkerError):
            worker.build_command(req)

    def test_resolve_video_python_prefers_repo_venv(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "audio-video-program-"
            venv_py = repo / ".venv" / "bin" / "python"
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
            resolved = resolve_video_python(repo, "")
            self.assertEqual(resolved, str(venv_py.resolve()))

    def test_dry_run_validate_parses_json(self):
        def fake_runner(cmd, **kwargs):
            payload = {"status": "ok", "encoder": "h264_nvenc", "size": "가로 FHD · 1920×1080"}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        with tempfile.TemporaryDirectory() as td:
            worker = VideoWorker({}, Path(td), runner=fake_runner)
            req = RenderRequest(audio_path=Path("a.wav"), output_path=Path("b.mp4"))
            result = worker.dry_run_validate(req)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["encoder"], "h264_nvenc")

    def test_probe_media_parses_ffprobe_output(self):
        def fake_runner(cmd, **kwargs):
            probe = {
                "format": {"duration": "12.5", "size": "2048"},
                "streams": [
                    {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(probe), stderr="")

        with tempfile.TemporaryDirectory() as td:
            vp = Path(td) / "out.mp4"
            vp.write_bytes(b"mp4")
            worker = VideoWorker({}, Path(td), runner=fake_runner)
            # ffprobe가 PATH에 없는 CI(Windows)에서도 동작하도록 탐색 결과를 고정한다.
            with mock.patch("aki_agent.video_worker.shutil.which", return_value="/usr/bin/ffprobe"):
                info = worker.probe_media(vp)
            self.assertEqual(info.width, 1920)
            self.assertEqual(info.height, 1080)
            self.assertEqual(info.video_codec, "h264")
            self.assertEqual(info.audio_codec, "aac")
            self.assertAlmostEqual(info.duration_sec, 12.5)


if __name__ == "__main__":
    unittest.main()
