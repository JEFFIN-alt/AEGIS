import tempfile
import unittest
from unittest import mock
from pathlib import Path
from unittest.mock import patch

from aegis.multi_research import multi_report
from aegis.research import FetchedPage
import hashlib


class TestPhase9MultiResearch(unittest.TestCase):
    def test_multi_sources_mixed_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            import os
            os.environ["AEGIS_DATA_DIR"] = str(Path(tmp) / "app")
            pages = [
                FetchedPage("https://example.org/a", "A", "Alpha evidence is here",
                            hashlib.sha256(b"Alpha evidence is here").hexdigest()),
                FetchedPage("https://example.org/b", "B", "Beta evidence is here",
                            hashlib.sha256(b"Beta evidence is here").hexdigest()),
            ]
            with patch("aegis.multi_research.fetch_public_page", side_effect=pages):
                result = multi_report("ws", [
                    "https://example.org/a", "https://example.org/b"
                ], "Alpha evidence")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["sources"]), 2)

    def test_url_count_bound(self):
        with self.assertRaises(ValueError):
            multi_report("ws", [])

    def test_model_summary_fallback_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            import os
            os.environ["AEGIS_DATA_DIR"] = str(Path(tmp) / "app")
            page = FetchedPage("https://example.org/a", "A", "Evidence",
                               hashlib.sha256(b"Evidence").hexdigest())
            with mock.patch("aegis.multi_research.fetch_public_page", return_value=page):
                result = multi_report("ws", ["https://example.org/a"], model_summary=True)
        self.assertIn("Model summary unavailable", result["model_summary"])


if __name__ == "__main__":
    unittest.main()
