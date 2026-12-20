import hashlib
from contextlib import closing
import ipaddress
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis import api
from aegis.research_store import research_source_db
from aegis.research import (
    FetchedPage, ResearchError, _resolve_public_ip, _download, canonical_https_url,
    fetch_and_store, fetch_public_page, verify_quote,
)

class TestResearchSecurity(unittest.TestCase):
    def test_reject_unsafe_urls(self):
        urls = [
            "http://example.org/a", "https://127.0.0.1/x",
            "https://[::1]/", "https://localhost/", "https://intranet/",
            "https://example.local/a", "https://example.org:8443/",
            "https://name:secret@example.org/", "file:///etc/passwd",
            "https://example.org/\r\nHost:evil",
        ]
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ResearchError):
                canonical_https_url(url)

    def test_canonical_url_strips_fragment(self):
        self.assertEqual(canonical_https_url("https://Example.org/path?a=1#text"),
                         ("https://example.org/path?a=1", "example.org", "/path?a=1"))

    def test_dns_private_or_mixed_rejected(self):
        for ips in (["127.0.0.1"], ["8.8.8.8", "10.0.0.5"], ["::1"]):
            answers = [(None, None, None, None, (ip, 443)) for ip in ips]
            with patch("aegis.research.socket.getaddrinfo", return_value=answers):
                with self.assertRaises(ResearchError):
                    _resolve_public_ip("example.org")

    def test_dns_public_allowed(self):
        a = [(None, None, None, None, ("8.8.8.8", 443))]
        with patch("aegis.research.socket.getaddrinfo", return_value=a):
            self.assertEqual(_resolve_public_ip("example.org"), "8.8.8.8")

    def test_html_strips_scripts(self):
        with patch("aegis.research._resolve_public_ip", return_value="8.8.8.8"), \
             patch("aegis.research._download", return_value=(
                 "text/html; charset=utf-8", b"<title>Funding</title><h1>Apply online</h1><script>steal secrets</script><p>Schools may apply.</p>"
             )):
            page = fetch_public_page("https://example.org/grants")
            self.assertEqual(page.title, "Funding")
            self.assertIn("Schools may apply.", page.text)
            self.assertNotIn("steal secrets", page.text)

    def test_empty_page_rejected(self):
        with patch("aegis.research._resolve_public_ip", return_value="8.8.8.8"), \
             patch("aegis.research._download", return_value=("text/html", b"<script>hidden</script>")):
            with self.assertRaises(ResearchError):
                fetch_public_page("https://example.org/")

class TestDownloadBounds(unittest.TestCase):
    def _conn(self, *, status=200, mime="text/html", encoding="identity", size=None,
              body=b"Page content"):
        from unittest.mock import MagicMock
        connection = MagicMock()
        response = MagicMock()
        response.status = status
        response.getheader.side_effect = lambda key: {
            "Content-Type": mime, "Content-Encoding": encoding,
            "Content-Length": size,
        }.get(key)
        response.read.return_value = body
        connection.getresponse.return_value = response
        return connection

    def test_redirect_is_rejected(self):
        connection = self._conn(status=302)
        with patch("aegis.research._PinnedHTTPS", return_value=connection):
            with self.assertRaises(ResearchError):
                _download("example.org", "/", "8.8.8.8")
        connection.getresponse.return_value.read.assert_not_called()

    def test_declared_oversized_page_is_rejected(self):
        connection = self._conn(size="512001")
        with patch("aegis.research._PinnedHTTPS", return_value=connection):
            with self.assertRaises(ResearchError):
                _download("example.org", "/", "8.8.8.8")
        connection.getresponse.return_value.read.assert_not_called()

    def test_response_bytes_are_limited(self):
        connection = self._conn(body=b"x"*512001)
        with patch("aegis.research._PinnedHTTPS", return_value=connection):
            with self.assertRaises(ResearchError):
                _download("example.org", "/", "8.8.8.8")
        connection.getresponse.return_value.read.assert_called_once_with(512001)


class TestResearchProvenance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name)
        self.appdata = Path(self.tmp.name) / "appdata"
        env = patch.dict(os.environ, {"AEGIS_DATA_DIR": str(self.appdata)})
        env.start()
        self.addCleanup(env.stop)
        self.page_text = "Applications from rural schools are open through 30 December."
        self.page = FetchedPage(
            "https://example.org/funding", "Funding", self.page_text,
            hashlib.sha256(self.page_text.encode()).hexdigest())

    def test_only_stored_quotes_verify(self):
        with patch("aegis.research.fetch_public_page", return_value=self.page):
            info = fetch_and_store(self.page.url, self.workspace)
        self.assertTrue(info["source_id"].startswith("src_"))
        self.assertTrue(verify_quote(self.workspace, info["source_id"],
                                     "Applications from rural schools are open")["quote_found"])
        self.assertFalse(verify_quote(self.workspace, info["source_id"],
                                      "All organizations receive automatic funding")["quote_found"])

    def test_literal_entities_survive_extraction_and_quote_verification(self):
        literal = "Use &amp;amp; to display a literal entity in markup."
        decoded = literal.replace("&amp;amp;", "&amp;")
        for mime, body, expected in (("text/plain", literal, literal),
                                     ("text/html", f"<p>{literal}</p>", decoded)):
            with self.subTest(mime=mime), \
                    patch("aegis.research._resolve_public_ip", return_value="8.8.8.8"), \
                    patch("aegis.research._download", return_value=(mime, body.encode())):
                source = fetch_and_store(self.page.url, self.workspace)
                sid = source["source_id"]
                self.assertTrue(verify_quote(self.workspace, sid, source["preview"])["quote_found"])
                self.assertEqual(source["preview"], expected)
                altered = expected.replace("&amp;", "&")
                self.assertFalse(verify_quote(self.workspace, sid, altered)["quote_found"])

    def test_unknown_source_rejected(self):
        with self.assertRaises(ResearchError):
            verify_quote(self.workspace, "src_" + "a" * 32, "Fake citation quote text")

    def test_source_integrity_tamper_detected(self):
        with patch("aegis.research.fetch_public_page", return_value=self.page):
            info = fetch_and_store(self.page.url, self.workspace)
        with closing(sqlite3.connect(research_source_db(self.workspace))) as conn, conn:
            conn.execute("UPDATE sources SET text=? WHERE id=?",
                         ("changed source", info["source_id"]))
        with self.assertRaises(ResearchError):
            verify_quote(self.workspace, info["source_id"], "Applications from rural schools")

    def test_reject_malformed_source_id_and_short_quote(self):
        for source_id, quote in [("../x", "a long fake quote"), ("src_" + "a"*32, "short")]:
            with self.assertRaises(ResearchError):
                verify_quote(self.workspace, source_id, quote)

    def test_api_routes_with_no_external_network(self):
        from fastapi import HTTPException
        # Call actual route handlers without requiring optional httpx/TestClient.
        paths = {route.path for route in api.app.routes}
        self.assertTrue({"/research/fetch", "/research/verify"}.issubset(paths))
        with patch("aegis.api.workspace", return_value=self.workspace), \
             patch("aegis.research.fetch_public_page", return_value=self.page) as fetch_mock:
            with self.assertRaises(HTTPException) as ctx:
                api.research_fetch(api.FetchRequest(url=self.page.url))
            self.assertEqual(ctx.exception.status_code, 410)
            fetch_mock.assert_not_called()
            self.assertEqual(list(self.workspace.iterdir()), [])
        with patch("aegis.api.workspace", return_value=self.workspace), \
             patch("aegis.research.fetch_public_page", return_value=self.page):
            source_id = fetch_and_store(self.page.url, self.workspace)["source_id"]
            response2 = api.research_verify(api.QuoteRequest(
                source_id=source_id, quote="Applications from rural schools are open"))
            self.assertTrue(response2["quote_found"])
            self.assertEqual(api.health()["status"], "ok")
            self.assertTrue(isinstance(api.tools()["tools"], list))

if __name__ == "__main__":
    unittest.main()
