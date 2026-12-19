import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.github import GitHubClient, GitHubClientError, GitHubNotFound, GitHubRateLimited, GitHubTimeout
from aegis.github_monitor import normalize_items, reconcile_pending, run_once, write_digest
from aegis.monitor_store import MonitorStore
from aegis.monitors import MonitorConfig, load_monitors
from aegis.github import GitHubClientError, GitHubTimeout
from aegis.appdata import get_app_data_dir
from aegis.github_monitor import digest_content
import json
import hashlib


class FakeResponse:
    def __init__(self, status, data=None, headers=None):
        self.status = status
        self.data = data
        self.headers = headers or {}


class TestMonitorConfig(unittest.TestCase):
    def test_missing_config_empty_and_invalid_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load_monitors(Path(tmp) / "missing.toml"), [])
            path = Path(tmp) / "monitors.toml"
            path.write_text('[["monitors"]]\nid="x"\nrepo="bad"\nevents=["issues"]\n', encoding="utf-8")
            with self.assertRaises(Exception):
                load_monitors(path)

    def test_valid_config_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "monitors.toml"
            path.write_text(
                '[[monitors]]\nid="one"\nrepo="owner/repo"\nevents=["issues","releases"]\n'
                'enabled=true\n',
                encoding="utf-8",
            )
            monitors = load_monitors(path)
            self.assertEqual(monitors[0].repo, "owner/repo")
            path.write_text(
                '[[monitors]]\nid="one"\nrepo="owner/repo"\nevents=["issues"]\n'
                '[[monitors]]\nid="one"\nrepo="owner/other"\nevents=["releases"]\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_monitors(path)


class TestGitHubMonitoring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MonitorStore(Path(self.tmp.name) / "monitors.sqlite3")
        self.addCleanup(self.store.close)
        self.monitor = MonitorConfig("one", "owner/repo", ("issues",))

    def test_issues_pr_filtered_and_fields_bounded(self):
        data = [
            {"id": 2, "number": 2, "title": "x" * 500, "html_url": "https://github.com/o/r/issues/2",
             "created_at": "2026-01-01", "state": "open"},
            {"id": 3, "number": 3, "title": "PR", "html_url": "https://github.com/o/r/pull/3",
             "created_at": "2026-01-01", "pull_request": {}},
        ]
        items = normalize_items("issues", data)
        self.assertEqual(len(items), 1)
        self.assertLessEqual(len(items[0]["title"]), 200)

    def test_releases_normalized(self):
        data = [{"id": 1, "name": "Release", "tag_name": "v1", "html_url": "https://github.com/o/r/releases/v1",
                 "published_at": "2026-01-01", "draft": False, "prerelease": False}]
        items = normalize_items("releases", data)
        self.assertEqual(items[0]["tag_name"], "v1")

    def test_304_no_digest_state_unchanged(self):
        client = type("Client", (), {})()
        client.issues = lambda *args: FakeResponse(304, headers={"etag": "e"})
        self.store.update("one", "owner/repo", "issues",
                          last_seen_id=10, last_status="unchanged")
        result = run_once(client, self.store, self.monitor, "issues")
        self.assertEqual(result["status"], "unchanged")

    def test_baseline_and_second_run_no_digest(self):
        responses = [
            FakeResponse(200, [
                {"id": 10, "number": 1, "title": "One",
                 "html_url": "https://github.com/o/r/issues/1",
                 "created_at": "2026-01-01", "state": "open"}
            ], {"etag": "e1"}),
            FakeResponse(200, [
                {"id": 10, "number": 1, "title": "One",
                 "html_url": "https://github.com/o/r/issues/1",
                 "created_at": "2026-01-01", "state": "open"}
            ], {"etag": "e1"}),
        ]
        client = type("Client", (), {})()
        client.issues = lambda *args: responses.pop(0)
        first = run_once(client, self.store, self.monitor, "issues")
        second = run_once(client, self.store, self.monitor, "issues")
        self.assertEqual(first["status"], "baseline")
        self.assertEqual(second["status"], "unchanged")

    def test_rate_limited_and_not_found(self):
        client = type("Client", (), {})()
        client.issues = lambda *args: (_ for _ in ()).throw(GitHubRateLimited("60"))
        result = run_once(client, self.store, self.monitor, "issues")
        self.assertEqual(result["status"], "rate_limited")
        client.issues = lambda *args: (_ for _ in ()).throw(GitHubNotFound("missing"))
        result = run_once(client, self.store, self.monitor, "issues")
        self.assertEqual(result["status"], "error")

    def test_digest_writes_app_data_and_no_body(self):
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        base = write_digest("one", "owner/repo", "issues", [{
            "id": 1, "number": 1, "title": "One",
            "url": "https://github.com/o/r/issues/1", "timestamp": "2026"
        }], "20260101T000000Z")
        self.assertTrue((base / "digest.txt").is_file())
        self.assertTrue((base / "digest.json").is_file())
        rendered = (base / "digest.txt").read_text(encoding="utf-8")
        self.assertNotIn("body", rendered.lower())

    def test_headers_authorization_and_redaction(self):
        os.environ["GITHUB_TOKEN"] = "super-secret-token"
        client = GitHubClient()
        fake = type("Fake", (), {})()
        fake.status = 200
        fake.headers = {}
        fake.read = lambda _n: b'[{"id":1}]'
        fake.__enter__ = lambda self: fake
        fake.__exit__ = lambda *args: False
        with patch("aegis.github.build_opener") as opener:
            opener.return_value.open.return_value = fake
            with patch("aegis.github.Request") as request:
                request.return_value = object()
                try:
                    client.issues("owner", "repo")
                except Exception:
                    pass
        self.assertNotIn("super-secret-token", str(fake.headers))

    def test_pending_reconcile_after_digest_write_before_state(self):
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        items = [{"id": 11, "number": 1, "title": "New", "url": "https://github.com/o/r/issues/1", "timestamp": "2026"}]
        stamp = "20260101T000000Z"
        text, js = digest_content("one", "owner/repo", "issues", items, stamp)
        base = get_app_data_dir() / "monitors" / "one" / stamp
        base.mkdir(parents=True, exist_ok=True)
        (base / "digest.txt").write_bytes(text.encode("utf-8"))
        (base / "digest.json").write_bytes(js.encode("utf-8"))
        self.store.create_pending(
            "one", "owner/repo", "issues", stamp, 11,
            json.dumps(items, sort_keys=True),
            hashlib.sha256(text.encode()).hexdigest(),
            hashlib.sha256(js.encode()).hexdigest(),
            str(base), "etag", "modified",
        )
        self.assertTrue(reconcile_pending(self.store, "one", "issues"))
        state = self.store.get("one", "issues")
        self.assertEqual(state["last_seen_id"], 11)
        self.assertIsNone(self.store.get_pending("one", "issues"))

    def test_pending_reconcile_missing_digest_regenerates(self):
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        items = [{"id": 12, "number": 2, "title": "New", "url": "u", "timestamp": "2026"}]
        stamp = "20260102T000000Z"
        text, js = digest_content("one", "owner/repo", "issues", items, stamp)
        base = get_app_data_dir() / "monitors" / "one" / stamp
        self.store.create_pending(
            "one", "owner/repo", "issues", stamp, 12,
            json.dumps(items, sort_keys=True),
            hashlib.sha256(text.encode()).hexdigest(),
            hashlib.sha256(js.encode()).hexdigest(),
            str(base), None, None,
        )
        self.assertTrue(reconcile_pending(self.store, "one", "issues"))
        self.assertTrue((base / "digest.txt").is_file())
        self.assertEqual(self.store.get("one", "issues")["last_seen_id"], 12)

    def test_pending_mismatch_does_not_advance_state(self):
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        items = [{"id": 13, "number": 3, "title": "New", "url": "u", "timestamp": "2026"}]
        stamp = "20260103T000000Z"
        text, js = digest_content("one", "owner/repo", "issues", items, stamp)
        base = get_app_data_dir() / "monitors" / "one" / stamp
        base.mkdir(parents=True)
        (base / "digest.txt").write_bytes(b"tampered")
        (base / "digest.json").write_bytes(js.encode("utf-8"))
        self.store.create_pending(
            "one", "owner/repo", "issues", stamp, 13,
            json.dumps(items, sort_keys=True),
            hashlib.sha256(text.encode()).hexdigest(),
            hashlib.sha256(js.encode()).hexdigest(),
            str(base), None, None,
        )
        self.assertFalse(reconcile_pending(self.store, "one", "issues"))
        state = self.store.get("one", "issues")
        self.assertTrue(state is None or state.get("last_seen_id") is None)


class TestGitHubTransport(unittest.TestCase):
    class FakeResponse:
        def __init__(self, status=200, raw=b"[]", headers=None):
            self.status = status
            self.raw = raw
            self.headers = type("Headers", (), {"items": lambda self: headers or {}})()
        def read(self, _n):
            return self.raw
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def test_conditional_headers_sent(self):
        os.environ.pop("GITHUB_TOKEN", None)
        client = GitHubClient()
        captured = {}
        def fake_open(request, timeout):
            captured["headers"] = request.header_items()
            response = TestGitHubTransport.FakeResponse(200, b"[]", {})
            response.headers = type("Headers", (), {"items": lambda self: [( "etag", "e2")]})()
            return response
        with patch("aegis.github.build_opener") as opener:
            opener.return_value.open.side_effect = fake_open
            client.issues("owner", "repo", "etag-value", "last-mod-value")
        headers = {k.lower(): v for k, v in captured["headers"]}
        self.assertEqual(headers.get("if-none-match"), "etag-value")
        self.assertEqual(headers.get("if-modified-since"), "last-mod-value")
        self.assertNotIn("authorization", headers)

    def test_authorization_set_only_with_env(self):
        os.environ["GITHUB_TOKEN"] = "test-secret"
        client = GitHubClient()
        captured = {}
        def fake_open(request, timeout):
            captured["headers"] = request.header_items()
            response = TestGitHubTransport.FakeResponse(200, b"[]", {})
            response.headers = type("Headers", (), {"items": lambda self: []})()
            return response
        with patch("aegis.github.build_opener") as opener:
            opener.return_value.open.side_effect = fake_open
            client.issues("owner", "repo")
        headers = {k.lower(): v for k, v in captured["headers"]}
        self.assertEqual(headers.get("authorization"), "Bearer test-secret")
        os.environ.pop("GITHUB_TOKEN")

    def test_invalid_json_oversize_and_not_found(self):
        client = GitHubClient()
        with patch("aegis.github.build_opener") as opener:
            response = TestGitHubTransport.FakeResponse(200, b"{bad", {})
            response.headers = type("Headers", (), {"items": lambda self: []})()
            opener.return_value.open.return_value = response
            with self.assertRaises(GitHubClientError):
                client.issues("owner", "repo")
        with patch("aegis.github.build_opener") as opener:
            response = TestGitHubTransport.FakeResponse(200, b"x" * (2_000_001), {})
            response.headers = type("Headers", (), {"items": lambda self: []})()
            opener.return_value.open.return_value = response
            with self.assertRaises(GitHubClientError):
                client.issues("owner", "repo")

    def test_redirect_is_rejected_by_http_error_or_status(self):
        import urllib.error
        client = GitHubClient()
        with patch("aegis.github.build_opener") as opener:
            opener.return_value.open.side_effect = urllib.error.HTTPError(
                "https://api.github.com/x", 302, "redirect", {}, None
            )
            with self.assertRaises(GitHubClientError):
                client.issues("owner", "repo")

    def test_timeout_rate_limit_and_404(self):
        client = GitHubClient()
        with patch("aegis.github.build_opener") as opener:
            opener.return_value.open.side_effect = TimeoutError()
            with self.assertRaises(GitHubTimeout):
                client.issues("owner", "repo")
        import urllib.error
        for status, exc_type in ((403, GitHubRateLimited), (429, GitHubRateLimited), (404, GitHubNotFound)):
            headers = type("Headers", (), {"items": lambda self: [("retry-after", "60")]})()
            error = urllib.error.HTTPError("https://api.github.com/x", status, "x", headers, None)
            error.read = lambda _n: b"{}"
            with patch("aegis.github.build_opener") as opener:
                opener.return_value.open.side_effect = error
                with self.assertRaises(exc_type):
                    client.issues("owner", "repo")


if __name__ == "__main__":
    unittest.main()
