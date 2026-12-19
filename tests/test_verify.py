import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.commands import CommandResult
from aegis.research import ResearchError
from aegis.verify import (
    verify_file_exists,
    verify_file_sha256,
    verify_subprocess_exit,
    verify_text_contains,
    verify_quote,
)


class TestVerifiers(unittest.TestCase):
    def test_file_exists_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ok.txt"
            path.write_text("ok", encoding="utf-8")
            self.assertTrue(verify_file_exists(path).verified)
            self.assertFalse(verify_file_exists(Path(tmp) / "missing").verified)

    def test_sha256_match_mismatch_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ok.txt"
            data = b"hello"
            path.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            self.assertTrue(verify_file_sha256(path, digest.upper()).verified)
            self.assertFalse(verify_file_sha256(path, "0" * 64).verified)
            self.assertFalse(verify_file_sha256(Path(tmp) / "missing", digest).verified)

    def test_text_contains_bound_and_too_large(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "text.txt"
            path.write_text("alpha beta", encoding="utf-8")
            self.assertTrue(verify_text_contains(path, "beta").verified)
            self.assertFalse(verify_text_contains(path, "gamma").verified)
            path.write_text("x" * 100, encoding="utf-8")
            bounded = verify_text_contains(path, "x", max_bytes=10)
            self.assertFalse(bounded.verified)
            self.assertTrue(bounded.evidence["truncated"])

    def test_subprocess_exit(self):
        ok = CommandResult(
            "git.head", 0, "a", "b", 1, 1, False, False, False, 1, None
        )
        bad = CommandResult(
            "git.head", 1, "a", "b", 1, 1, False, False, False, 1, None
        )
        timeout = CommandResult(
            "git.head", -1, "a", "b", 0, 0, False, False, True, 10, "timed out"
        )
        self.assertTrue(verify_subprocess_exit(ok).verified)
        self.assertFalse(verify_subprocess_exit(bad).verified)
        self.assertFalse(verify_subprocess_exit(timeout).verified)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            verify_file_sha256(Path("x"), "no")
        with self.assertRaises(ValueError):
            verify_text_contains(Path("x"), "", max_bytes=10)
        with self.assertRaises(ValueError):
            verify_subprocess_exit(object())

    def test_quote_wrapper_and_research_error(self):
        with patch("aegis.verify.research_verify_quote", return_value={"quote_found": True}):
            result = verify_quote(Path("."), "src_123", "A sufficiently long quote")
        self.assertTrue(result.verified)
        with patch("aegis.verify.research_verify_quote", side_effect=ResearchError("missing")):
            failed = verify_quote(Path("."), "src_123", "A sufficiently long quote")
        self.assertFalse(failed.verified)
        self.assertEqual(failed.evidence["quote_found"], False)


if __name__ == "__main__":
    unittest.main()
