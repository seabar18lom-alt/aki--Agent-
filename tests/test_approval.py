import tempfile
import unittest
from pathlib import Path

from aki_agent.approval import ApprovalError, ApprovalQueue


class TestApprovalQueue(unittest.TestCase):
    def test_enqueue_approve_and_execute(self):
        with tempfile.TemporaryDirectory() as td:
            q = ApprovalQueue(Path(td) / "pending_actions.json")
            item = q.enqueue("youtube_upload", "Upload test", {"video_path": "a.mp4"})
            self.assertEqual(item.status, "pending")

            # 승인 전 실행 차단 확인
            with self.assertRaises(ApprovalError):
                q.execute_approved(item.action_id, lambda a: {"ok": True})

            approved = q.approve(item.action_id, note="ok")
            self.assertEqual(approved.status, "approved")

            done = q.execute_approved(item.action_id, lambda a: {"video_id": "vid123"})
            self.assertEqual(done.status, "executed")
            self.assertEqual(done.execution_result["video_id"], "vid123")

    def test_reject_blocks_execution(self):
        with tempfile.TemporaryDirectory() as td:
            q = ApprovalQueue(Path(td) / "pending_actions.json")
            item = q.enqueue("youtube_reply_comment", "Reply test", {"text": "감사합니다"})
            rejected = q.reject(item.action_id, note="보류")
            self.assertEqual(rejected.status, "rejected")
            with self.assertRaises(ApprovalError):
                q.execute_approved(item.action_id, lambda a: {"ok": True})


if __name__ == "__main__":
    unittest.main()
