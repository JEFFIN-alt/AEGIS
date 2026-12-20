import inspect
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.workflows import project_health


class TestPhase10D7ProjectHealthBounds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / "README.md").write_text("# Project\n", encoding="utf-8")
        (self.root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
        (self.root / "requirements.txt").write_text("fastapi==1\n", encoding="utf-8")
        (self.root / ".github" / "workflows").mkdir(parents=True)
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "name: CI\npermissions: read-all\n", encoding="utf-8"
        )
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_sample.py").write_text(
            "def test_sample(): pass\n", encoding="utf-8"
        )

    def test_all_scans_use_the_single_bounded_walker(self):
        source = inspect.getsource(project_health)
        self.assertNotIn("rglob(", source)
        self.assertNotIn("iterdir(", source)
        self.assertNotIn(".glob(", source)
        self.assertEqual(source.count("os.walk("), 1)

    def test_normal_structure_docs_deps_ci_and_tests_remain_detectable(self):
        structure = project_health.scan_structure(self.root)
        self.assertIn("README.md", structure["evidence"]["readme"])
        self.assertIn("LICENSE", structure["evidence"]["license"])
        self.assertTrue(structure["evidence"]["tests"])
        self.assertTrue(structure["evidence"]["ci"])
        self.assertEqual(project_health.scan_docs(self.root)["status"], "ok")
        self.assertEqual(project_health.scan_license(self.root)["status"], "ok")
        self.assertEqual(project_health.scan_dependencies(self.root)["status"], "ok")
        self.assertEqual(project_health.scan_ci(self.root)["status"], "ok")
        tests = project_health.scan_tests(self.root)
        self.assertIn("tests/test_sample.py", tests["evidence"]["detected_tests"])
        self.assertFalse(tests["evidence"]["executed"])

    def test_file_and_depth_caps_are_enforced(self):
        for index in range(6):
            (self.root / f"file{index}.txt").write_text("x", encoding="utf-8")
        deep = self.root
        for index in range(5):
            deep = deep / f"d{index}"
            deep.mkdir()
        (deep / "deep.txt").write_text("deep", encoding="utf-8")
        with patch.object(project_health, "MAX_FILES", 3), \
             patch.object(project_health, "MAX_DEPTH", 2):
            files, warnings = project_health.safe_walk(self.root)
        self.assertLessEqual(len(files), 3)
        reasons = {warning["reason"] for warning in warnings}
        self.assertTrue({"file_cap", "depth_cap"} & reasons)

    def test_large_files_are_reported_without_unbounded_read(self):
        large = self.root / "large.bin"
        with large.open("wb") as stream:
            stream.truncate(project_health.LARGE_FILE_BYTES + 1)
        finding = project_health.scan_large_files(self.root)
        self.assertEqual(finding["status"], "warning")
        self.assertTrue(any(item["path"] == "large.bin" for item in finding["evidence"]["files"]))

    def test_deny_listed_files_are_never_read_and_secret_values_are_omitted(self):
        (self.root / ".env").write_text("TOKEN=ghp_SHOULD_NOT_APPEAR", encoding="utf-8")
        (self.root / "private.key").write_text(
            "-----BEGIN PRIVATE KEY-----\nSECRET_VALUE\n", encoding="utf-8"
        )
        finding = project_health.scan_secrets(self.root)
        rendered = str(finding["evidence"])
        self.assertNotIn("ghp_SHOULD_NOT_APPEAR", rendered)
        self.assertNotIn("SECRET_VALUE", rendered)
        self.assertFalse(any(match["path"] in {".env", "private.key"}
                             for match in finding["evidence"]["matches"]))

    def test_symlink_escape_is_excluded_and_warned(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("TOKEN=ghp_OUTSIDE_SECRET", encoding="utf-8")
        link = self.root / "linked.txt"
        link.write_text(outside.read_text(encoding="utf-8"), encoding="utf-8")
        with patch.object(Path, "is_symlink", autospec=True,
                          side_effect=lambda path: path.name == "linked.txt"):
            files, warnings = project_health.safe_walk(self.root)
            rendered = str(project_health.scan_secrets(self.root)["evidence"])
        self.assertNotIn(link, files)
        self.assertTrue(any(item["reason"] == "linked_or_escape" for item in warnings))
        self.assertNotIn("ghp_OUTSIDE_SECRET", rendered)

    def test_secret_scan_has_text_file_cap_and_git_uses_allowlist(self):
        for index in range(5):
            (self.root / f"text{index}.txt").write_text(
                f"token = value{index}\n", encoding="utf-8"
            )
        with patch.object(project_health, "MAX_TEXT_FILES", 2):
            finding = project_health.scan_secrets(self.root)
        self.assertLessEqual(finding["evidence"]["count"], 2)
        with patch("aegis.workflows.project_health.run_command",
                   wraps=project_health.run_command) as runner:
            project_health.scan_git(self.root)
        self.assertEqual(
            [call.args[0] for call in runner.call_args_list],
            ["git.is_repo", "git.status", "git.head", "git.log5"],
        )


if __name__ == "__main__":
    unittest.main()
