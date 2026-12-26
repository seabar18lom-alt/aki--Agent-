import tempfile
import unittest
from pathlib import Path

from aki_agent.approval import ApprovalQueue
from aki_agent.youtube_worker import (
    DEFAULT_EXPECTED_CHANNEL_ID,
    UploadLedger,
    YouTubeSafetyError,
    YouTubeWorker,
    build_upload_body,
    format_youtube_error,
)


class _FakeReq:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class _FakeUploadReq:
    def __init__(self, video_id: str = "uploaded_999", fail_once: bool = False):
        self._video_id = video_id
        self._fail_once = fail_once
        self._calls = 0

    def next_chunk(self):
        self._calls += 1
        if self._fail_once and self._calls == 1:
            raise ConnectionError("network drop")
        return None, {"id": self._video_id}


class _FakeChannels:
    def __init__(self, channel_id: str):
        self._channel_id = channel_id

    def list(self, part, mine):
        return _FakeReq({"items": [{"id": self._channel_id}]})


class _FakeVideos:
    def __init__(self, upload_req: _FakeUploadReq):
        self._upload_req = upload_req

    def insert(self, part, body, media_body):
        return self._upload_req


class _FakeComments:
    def insert(self, part, body):
        return _FakeReq({"id": "reply_001"})


class _FakeCommentThreads:
    def __init__(self, pages: dict):
        self._pages = pages

    def list(self, **kwargs):
        token = kwargs.get("pageToken", "PAGE1")
        return _FakeReq(self._pages.get(token, {"items": []}))


class _FakeService:
    def __init__(
        self,
        channel_id: str = DEFAULT_EXPECTED_CHANNEL_ID,
        upload_req: _FakeUploadReq | None = None,
        comment_pages: dict | None = None,
    ):
        self._channel_id = channel_id
        self._upload_req = upload_req or _FakeUploadReq()
        self._comment_pages = comment_pages or {}

    def channels(self):
        return _FakeChannels(self._channel_id)

    def videos(self):
        return _FakeVideos(self._upload_req)

    def comments(self):
        return _FakeComments()

    def commentThreads(self):
        return _FakeCommentThreads(self._comment_pages)


class TestYouTubeSafety(unittest.TestCase):
    def test_build_upload_body_defaults(self):
        body = build_upload_body("제목", "설명")
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertFalse(body["status"]["selfDeclaredMadeForKids"])

    def test_build_upload_body_blocks_made_for_kids(self):
        with self.assertRaises(YouTubeSafetyError):
            build_upload_body("제목", "설명", made_for_kids=True)

    def test_verify_channel_id_mismatch_raises(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=UploadLedger(root / "ledger.json"),
                approval_queue=ApprovalQueue(root / "pending.json"),
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService("UC_WRONG_CHANNEL_ID"),
            )
            with self.assertRaises(YouTubeSafetyError):
                worker.verify_channel_id()

    def test_verify_channel_id_match_ok(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=UploadLedger(root / "ledger.json"),
                approval_queue=ApprovalQueue(root / "pending.json"),
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService(DEFAULT_EXPECTED_CHANNEL_ID),
            )
            self.assertEqual(worker.verify_channel_id(), DEFAULT_EXPECTED_CHANNEL_ID)

    def test_queue_upload_blocks_duplicate_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "dup.mp4"
            video.write_bytes(b"same-content")
            ledger = UploadLedger(root / "ledger.json")
            queue = ApprovalQueue(root / "pending.json")
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=ledger,
                approval_queue=queue,
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService(DEFAULT_EXPECTED_CHANNEL_ID),
            )
            action = worker.queue_upload(video, "Title", "Desc")
            self.assertEqual(action.status, "pending")
            self.assertEqual(action.payload["body"]["status"]["privacyStatus"], "private")

            ledger.record_upload(
                sha256_hash=action.payload["sha256"],
                video_id="vid_dup",
                title="Title",
                file_name=video.name,
                privacy_status="private",
                channel_id=DEFAULT_EXPECTED_CHANNEL_ID,
            )
            with self.assertRaises(YouTubeSafetyError):
                worker.queue_upload(video, "Title 2", "Desc 2")

    def test_execute_approved_upload_success_records_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "song.mp4"
            video.write_bytes(b"unique-song-content")
            ledger = UploadLedger(root / "ledger.json")
            queue = ApprovalQueue(root / "pending.json")
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=ledger,
                approval_queue=queue,
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService(DEFAULT_EXPECTED_CHANNEL_ID, _FakeUploadReq("vid_ok_1")),
                media_factory=lambda p: {"mock_media": str(p)},
            )
            action = worker.queue_upload(video, "신곡", "설명")
            queue.approve(action.action_id)
            done = worker.execute_approved_upload(action.action_id)
            self.assertEqual(done.status, "executed")
            self.assertEqual(done.execution_result["video_id"], "vid_ok_1")
            self.assertEqual(len(ledger.list_uploads()), 1)

    def test_execute_approved_upload_retryable_on_network_error(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "retry.mp4"
            video.write_bytes(b"retry-song-content")
            ledger = UploadLedger(root / "ledger.json")
            queue = ApprovalQueue(root / "pending.json")
            upload_req = _FakeUploadReq("vid_retry_ok", fail_once=True)
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=ledger,
                approval_queue=queue,
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService(DEFAULT_EXPECTED_CHANNEL_ID, upload_req),
                media_factory=lambda p: {"mock_media": str(p)},
            )
            action = worker.queue_upload(video, "재시도곡", "설명")
            queue.approve(action.action_id)
            with self.assertRaises(YouTubeSafetyError):
                worker.execute_approved_upload(action.action_id)
            self.assertEqual(queue.get(action.action_id).status, "retryable")

            # 재시도 성공 확인
            done = worker.execute_approved_upload(action.action_id)
            self.assertEqual(done.status, "executed")
            self.assertEqual(done.execution_result["video_id"], "vid_retry_ok")

    def test_fetch_comments_pagination(self):
        pages = {
            "PAGE1": {
                "items": [
                    {
                        "snippet": {
                            "topLevelComment": {
                                "id": "c1",
                                "snippet": {"authorDisplayName": "A", "textDisplay": "첫 댓글", "publishedAt": "2026-01-01"},
                            }
                        }
                    }
                ],
                "nextPageToken": "PAGE2",
            },
            "PAGE2": {
                "items": [
                    {
                        "snippet": {
                            "topLevelComment": {
                                "id": "c2",
                                "snippet": {"authorDisplayName": "B", "textDisplay": "두 번째 댓글", "publishedAt": "2026-01-02"},
                            }
                        }
                    }
                ]
            },
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=UploadLedger(root / "ledger.json"),
                approval_queue=ApprovalQueue(root / "pending.json"),
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService(DEFAULT_EXPECTED_CHANNEL_ID, comment_pages=pages),
            )
            comments = worker.fetch_comments("vid_1", max_results=10)
            self.assertEqual([c.comment_id for c in comments], ["c1", "c2"])

    def test_execute_approved_reply_success(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = ApprovalQueue(root / "pending.json")
            worker = YouTubeWorker(
                yt_cfg={"expected_channel_id": DEFAULT_EXPECTED_CHANNEL_ID},
                ledger=UploadLedger(root / "ledger.json"),
                approval_queue=queue,
                client_secrets_file=root / "client_secrets.json",
                token_file=root / "token.json",
                service=_FakeService(DEFAULT_EXPECTED_CHANNEL_ID),
            )
            action = worker.queue_comment_reply("c1", "감사합니다!", author_hint="A")
            queue.approve(action.action_id)
            done = worker.execute_approved_reply(action.action_id)
            self.assertEqual(done.status, "executed")
            self.assertEqual(done.execution_result["reply_id"], "reply_001")

    def test_format_youtube_error_korean(self):
        msg = format_youtube_error(RuntimeError("insufficientPermissions"))
        self.assertIn("youtube.force-ssl", msg)
        msg2 = format_youtube_error(RuntimeError("invalid_grant"))
        self.assertIn("7일", msg2)


if __name__ == "__main__":
    unittest.main()
