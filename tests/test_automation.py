import tempfile
import unittest
from pathlib import Path

from aki_agent.approval import ApprovalQueue
from aki_agent.automation import AutomationLoop, ProcessedSourceStore
from aki_agent.brain import BrainReply
from aki_agent.youtube_worker import (
    CommentItem,
    DEFAULT_EXPECTED_CHANNEL_ID,
    UploadLedger,
    YouTubeWorker,
)


class _FakeVideoWorker:
    def render(self, req, verify_probe=True):
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        req.output_path.write_bytes(b"rendered-mp4")
        return None


class _FakeBrain:
    def chat(self, prompt: str) -> BrainReply:
        return BrainReply(text="들어 주셔서 감사합니다!", provider="ollama", model="mock")


class _FakeVoice:
    def speak(self, text: str, play: bool | None = None):
        return None


class _FakeYT(YouTubeWorker):
    def fetch_comments(self, video_id: str, max_results: int = 100):
        return [
            CommentItem(
                comment_id="cm_101",
                video_id=video_id,
                author="청취자",
                text="노래 정말 좋아요",
                published_at="2026-12-23T00:00:00Z",
            )
        ]


class TestAutomationLoop(unittest.TestCase):
    def test_run_once_renders_queues_upload_and_comment_reply(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            watch_dir = root / "songs"
            out_dir = root / "videos"
            watch_dir.mkdir()
            (watch_dir / "track01.wav").write_bytes(b"wav-bytes")
            (watch_dir / "track01.json").write_text('{"title": "첫 곡", "artist": "Aki"}', encoding="utf-8")

            queue = ApprovalQueue(root / "pending.json")
            ledger = UploadLedger(root / "ledger.json")
            yt = _FakeYT(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=ledger,
                approval_queue=queue,
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
            )
            store = ProcessedSourceStore(root / "processed.json")
            notices: list[tuple[str, str]] = []

            loop = AutomationLoop(
                watch_dir=watch_dir,
                video_output_dir=out_dir,
                video_worker=_FakeVideoWorker(),
                youtube_worker=yt,
                brain=_FakeBrain(),
                voice=_FakeVoice(),
                store=store,
                auto_cfg={"comment_check_video_ids": ["vid_abc"], "windows_toast": False},
                notifier=lambda t, m: notices.append((t, m)),
            )

            report = loop.run_once()
            self.assertEqual(len(report.rendered_and_queued), 1)
            self.assertEqual(len(report.comment_replies_queued), 1)
            self.assertEqual(len(report.errors), 0)
            self.assertEqual(len(queue.list_actions(status="pending")), 2)
            self.assertEqual(len(notices), 2)

            # 2회째 실행 시 중복 렌더/초안 생성 방지
            report2 = loop.run_once()
            self.assertEqual(len(report2.rendered_and_queued), 0)
            self.assertEqual(len(report2.comment_replies_queued), 0)


if __name__ == "__main__":
    unittest.main()
