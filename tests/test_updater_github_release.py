import unittest
from unittest import mock

from aki_agent.updater import (
    GITHUB_API_HEADERS,
    UpdateError,
    check_for_update,
    verify_sha256,
)


class _FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _github_release(digest=None, body=""):
    asset = {
        "name": "aki-agent-0.4.3.zip",
        "browser_download_url": "https://github.com/seabar18lom-alt/aki--Agent-/releases/download/v0.4.3/aki-agent-0.4.3.zip",
    }
    if digest is not None:
        asset["digest"] = digest
    return {
        "tag_name": "v0.4.3",
        "body": body,
        "assets": [
            {"name": "aki-agent-0.4.3.zip.sha256", "browser_download_url": "https://example.invalid/sidecar"},
            asset,
        ],
    }


class TestUpdaterGithubRelease(unittest.TestCase):
    def test_parses_github_release_with_asset_digest(self):
        sha = "a" * 64
        payload = _github_release(digest=f"sha256:{sha}", body="notes")
        info = check_for_update(
            {"enabled": True, "manifest_url": "https://api.github.com/repos/o/r/releases/latest"},
            "0.4.2",
            http_get=lambda url, timeout=10: _FakeResp(payload),
        )
        self.assertIsNotNone(info)
        self.assertTrue(info.has_update)
        self.assertEqual(info.latest_version, "v0.4.3")
        self.assertEqual(info.sha256, sha)
        self.assertTrue(info.download_url.endswith("aki-agent-0.4.3.zip"))
        self.assertEqual(info.release_notes, "notes")

    def test_parses_sha256_from_release_body_when_digest_missing(self):
        sha = "b" * 64
        body = f"## aki-agent v0.4.3\n\n- SHA-256: sha256: {sha}\n"
        payload = _github_release(digest=None, body=body)
        info = check_for_update(
            {"enabled": True, "manifest_url": "https://api.github.com/repos/o/r/releases/latest"},
            "0.4.2",
            http_get=lambda url, timeout=10: _FakeResp(payload),
        )
        self.assertEqual(info.sha256, sha)

    def test_missing_sha256_keeps_verification_strict(self):
        payload = _github_release(digest=None, body="no hash here")
        info = check_for_update(
            {"enabled": True, "manifest_url": "https://api.github.com/repos/o/r/releases/latest"},
            "0.4.2",
            http_get=lambda url, timeout=10: _FakeResp(payload),
        )
        self.assertEqual(info.sha256, "")
        with self.assertRaises(UpdateError):
            verify_sha256(__file__, info.sha256)

    def test_default_http_get_sends_github_user_agent_header(self):
        sha = "c" * 64
        captured = {}

        def fake_get(url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return _FakeResp(_github_release(digest=f"sha256:{sha}"))

        with mock.patch("aki_agent.updater.requests.get", side_effect=fake_get):
            info = check_for_update(
                {"enabled": True, "manifest_url": "https://api.github.com/repos/o/r/releases/latest"},
                "0.4.2",
            )
        self.assertEqual(info.sha256, sha)
        self.assertEqual(captured["headers"]["User-Agent"], "aki-agent-updater")
        self.assertEqual(captured["headers"]["Accept"], GITHUB_API_HEADERS["Accept"])

    def test_updater_manifest_default_points_to_github_releases(self):
        from aki_agent.config import load_config
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        cfg = load_config(base_dir=root, config_path=root / "config" / "agent.example.json")
        self.assertTrue(cfg.updater.get("enabled"))
        self.assertFalse(cfg.updater.get("auto_apply"))
        self.assertEqual(
            cfg.updater.get("manifest_url"),
            "https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest",
        )


if __name__ == "__main__":
    unittest.main()
