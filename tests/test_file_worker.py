import os
import tempfile
import unittest
from pathlib import Path

from aki_agent.approval import ApprovalQueue
from aki_agent.file_worker import FileAccessError, FileWorker


class TestFileWorker(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.workspace = self.base / "workspace"
        (self.workspace / "notes").mkdir(parents=True)
        (self.workspace / "notes" / "todo.txt").write_text("첫 줄\n둘째 줄 회의 준비\n", encoding="utf-8")
        (self.workspace / "hello.txt").write_text("안녕하세요", encoding="utf-8")
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("바깥 파일", encoding="utf-8")
        self.queue = ApprovalQueue(self.base / "pending_actions.json")
        self.db_cfg = {"enabled": True, "allowed_roots": ["workspace"]}

    def tearDown(self):
        self.td.cleanup()

    def _worker(self, **cfg_overrides):
        cfg = dict(self.db_cfg)
        cfg.update(cfg_overrides)
        return FileWorker(cfg, self.base, approval_queue=self.queue)

    def test_list_read_search_and_new_file_write(self):
        fw = self._worker()
        entries = fw.list_dir(".")
        names = {e["name"] for e in entries}
        self.assertIn("notes", names)
        self.assertIn("hello.txt", names)

        res = fw.read_text("notes/todo.txt")
        self.assertIn("회의 준비", res.text)
        self.assertIn("utf-8", res.encoding)

        hits = fw.search_text("회의")
        self.assertEqual(len(hits), 1)
        self.assertIn("todo.txt", hits[0].path)
        self.assertEqual(hits[0].line_no, 2)

        # 새 파일은 승인 없이 바로 쓰기 가능
        w = fw.write_text("notes/new.txt", "새 메모")
        self.assertEqual(w.status, "written")
        self.assertTrue((self.workspace / "notes" / "new.txt").exists())
        self.assertEqual((self.workspace / "notes" / "new.txt").read_text(encoding="utf-8"), "새 메모")

        # workspace\... 형태의 상대경로도 허용 루트 안으로 해석
        w2 = fw.write_text("workspace/notes/new2.txt", "두 번째")
        self.assertEqual(w2.status, "written")
        self.assertTrue((self.workspace / "notes" / "new2.txt").exists())

    def test_path_escape_and_outside_absolute_blocked(self):
        fw = self._worker()
        outside_file = self.outside / "secret.txt"
        with self.assertRaises(FileAccessError):
            fw.read_text("../outside/secret.txt")
        with self.assertRaises(FileAccessError):
            fw.read_text(str(outside_file))
        with self.assertRaises(FileAccessError):
            fw.write_text("../outside/evil.txt", "x")
        with self.assertRaises(FileAccessError):
            fw.write_text(str(self.outside / "evil.txt"), "x")
        with self.assertRaises(FileAccessError):
            fw.list_dir("..")
        self.assertFalse((self.outside / "evil.txt").exists())

    def test_symlink_escape_blocked(self):
        fw = self._worker()
        link = self.workspace / "link_out"
        try:
            os.symlink(self.outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink not supported")
        with self.assertRaises(FileAccessError):
            fw.read_text("link_out/secret.txt")
        with self.assertRaises(FileAccessError):
            fw.write_text("link_out/evil.txt", "x")
        # list_dir는 허용 루트 밖을 가리키는 심볼릭 링크를 제외한다
        names = {e["name"] for e in fw.list_dir(".")}
        self.assertNotIn("link_out", names)

    def test_sensitive_files_blocked_for_read_and_write(self):
        fw = self._worker()
        sensitive = [
            ".env",
            "client_secrets.json",
            "token.json",
            "id.key",
            "cert.pem",
            "credentials.json",
            "my_secret.txt",
            "password.txt",
            "notes/.env.local",
        ]
        for name in sensitive:
            target = self.workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("dummy", encoding="utf-8")
            with self.assertRaises(FileAccessError, msg=f"read {name}"):
                fw.read_text(name)
            with self.assertRaises(FileAccessError, msg=f"write {name}"):
                fw.write_text(name, "x", overwrite=True)
        # 민감 파일은 검색 결과에서도 제외된다
        self.assertEqual(fw.search_text("dummy"), [])
        # 민감 파일 목록에도 표시하지 않는다
        names = {e["name"] for e in fw.list_dir(".")}
        self.assertNotIn(".env", names)
        self.assertNotIn("client_secrets.json", names)

    def test_read_size_limit(self):
        fw = self._worker(max_read_bytes=100)
        big = self.workspace / "big.txt"
        big.write_text("가" * 60, encoding="utf-8")  # 180 bytes > 100
        with self.assertRaises(FileAccessError):
            fw.read_text("big.txt")
        # 한도 override 가능
        self.assertTrue(fw.read_text("big.txt", max_bytes=1000).text.startswith("가"))

    def test_overwrite_requires_approval_then_executes(self):
        fw = self._worker()
        target = self.workspace / "hello.txt"
        res = fw.write_text("hello.txt", "바뀐 인사")
        self.assertEqual(res.status, "pending_approval")
        self.assertTrue(res.action_id)
        self.assertEqual(target.read_text(encoding="utf-8"), "안녕하세요")  # 아직 안 바뀜

        items = self.queue.list_actions(status="pending")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].action_type, "file_overwrite")

        self.queue.approve(res.action_id)
        done = self.queue.execute_approved(res.action_id, fw.execute_approved_overwrite)
        self.assertEqual(done.status, "executed")
        self.assertEqual(target.read_text(encoding="utf-8"), "바뀐 인사")

        # 명시적 overwrite=True는 바로 덮어쓰기
        res2 = fw.write_text("hello.txt", "직접 덮어쓰기", overwrite=True)
        self.assertEqual(res2.status, "written")
        self.assertEqual(target.read_text(encoding="utf-8"), "직접 덮어쓰기")

    def test_write_size_limit(self):
        fw = self._worker(max_write_bytes=10)
        with self.assertRaises(FileAccessError):
            fw.write_text("too_big.txt", "0123456789가")

    def test_delete_disabled_by_default(self):
        fw = self._worker()
        with self.assertRaises(FileAccessError):
            fw.delete("hello.txt")
        self.assertTrue((self.workspace / "hello.txt").exists())

    def test_delete_enabled_requires_approval(self):
        fw = self._worker(allow_delete=True)
        res = fw.delete("hello.txt")
        self.assertEqual(res.status, "pending_approval")
        self.assertTrue((self.workspace / "hello.txt").exists())
        self.queue.approve(res.action_id)
        self.queue.execute_approved(res.action_id, fw.execute_approved_delete)
        self.assertFalse((self.workspace / "hello.txt").exists())

    def test_execute_approved_overwrite_rechecks_path_and_hash(self):
        fw = self._worker()
        res = fw.write_text("hello.txt", "새 내용")
        action = self.queue.get(res.action_id)
        # 승인 후 payload 경로를 허용 루트 밖으로 바꾼 경우 거부
        action.payload["path"] = str(self.outside / "evil.txt")
        self.queue.approve(res.action_id)
        with self.assertRaises(FileAccessError):
            fw.execute_approved_overwrite(action)
        self.assertFalse((self.outside / "evil.txt").exists())

    def test_fs_root_not_allowed_as_allowed_root(self):
        with self.assertRaises(FileAccessError):
            FileWorker({"allowed_roots": [str(Path(self.base.anchor))]}, self.base)


if __name__ == "__main__":
    unittest.main()
