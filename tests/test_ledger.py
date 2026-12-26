import tempfile
import unittest
from pathlib import Path

from aki_agent.youtube_worker import UploadLedger, compute_sha256


class TestUploadLedger(unittest.TestCase):
    def test_duplicate_detection_by_sha256(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sample = root / "song.mp4"
            sample.write_bytes(b"aki-test-video-bytes")
            sha = compute_sha256(sample)

            ledger = UploadLedger(root / "upload_ledger.json")
            self.assertIsNone(ledger.is_duplicate(sha))

            ledger.record_upload(
                sha256_hash=sha,
                video_id="abc123",
                title="Test Song",
                file_name=sample.name,
                privacy_status="private",
                channel_id="UC0ddYeG_lC9uwZ_mRhClB-g",
            )
            dup = ledger.is_duplicate(sha)
            self.assertIsNotNone(dup)
            self.assertEqual(dup["video_id"], "abc123")
            self.assertEqual(len(ledger.list_uploads()), 1)


if __name__ == "__main__":
    unittest.main()
