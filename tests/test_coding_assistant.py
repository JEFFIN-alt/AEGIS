import ast
import tempfile
import unittest
from pathlib import Path

from aegis.coding.repo_scan import scan_repo
from aegis.coding.stacktrace import parse_stacktrace
from aegis.coding.patches import build_patch
from aegis.coding.patch_apply import apply_patch_atomic


class TestCodingAssistant(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "good.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "bad.py").write_text("def broken(\n", encoding="utf-8")
        (self.root / ".env").write_text("SECRET=x\n", encoding="utf-8")

    def test_repo_scan_syntax_and_deny_list(self):
        result = scan_repo(self.root)
        paths = {item["path"] for item in result["files"]}
        self.assertIn("good.py", paths)
        self.assertNotIn(".env", paths)
        self.assertTrue(result["syntax_errors"])

    def test_stacktrace_parser(self):
        result = parse_stacktrace(
            'Traceback (most recent call last):\n'
            '  File "pkg/a.py", line 12, in run\n'
            'ValueError: bad\n'
        )
        self.assertEqual(result["frames"][0]["line"], 12)
        self.assertEqual(result["exception"]["type"], "ValueError")

    def test_patch_diff_and_atomic_apply(self):
        target = self.root / "good.py"
        proposal = build_patch(self.root, "good.py", "x = 2\n")
        self.assertIn("-x = 1", proposal["diff"])
        applied = apply_patch_atomic(
            self.root, "good.py", "x = 2\n", proposal["old_sha256"]
        )
        self.assertEqual(target.read_text(encoding="utf-8"), "x = 2\n")
        self.assertEqual(applied["sha256"], proposal["new_sha256"])

    def test_patch_rejects_traversal_deny_and_old_hash(self):
        with self.assertRaises(ValueError):
            build_patch(self.root, "../x.py", "x")
        with self.assertRaises(ValueError):
            build_patch(self.root, ".env", "x")
        proposal = build_patch(self.root, "good.py", "x = 2\n")
        with self.assertRaises(ValueError):
            apply_patch_atomic(self.root, "good.py", "x = 3\n", "0" * 64)


if __name__ == "__main__":
    unittest.main()
