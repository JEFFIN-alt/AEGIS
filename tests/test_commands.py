import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from aegis import commands


class TestCommandInterface(unittest.TestCase):
    def test_unknown_command_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = commands.run_command("rm", Path(tmp))
        self.assertEqual(result.returncode, -1)
        self.assertIn("not allowlisted", result.error)

    def test_allowlisted_commands_on_real_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(
                ["git", "-C", str(repo), "init"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            (repo / "README").write_text("phase 4", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo), "add", "README"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=AEGIS Test",
                 "-c", "user.email=aegis@example.invalid", "commit", "-m", "initial"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            results = commands.run_git_metadata(repo)
        self.assertEqual(set(results), set(commands.ALLOWLIST))
        for result in results.values():
            self.assertIsInstance(result.stdout_sha256, str)
            self.assertIsInstance(result.stdout_bytes, int)
            self.assertIsInstance(result.stderr_sha256, str)

    def test_non_repo_error_and_missing_or_file_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = commands.run_command("git.status", Path(tmp))
            self.assertNotEqual(result.returncode, 0)
            missing = commands.run_command("git.status", Path(tmp) / "missing")
            self.assertIn("missing", (missing.error or "").lower())
            file_path = Path(tmp) / "file"
            file_path.write_text("x", encoding="utf-8")
            as_file = commands.run_command("git.status", file_path)
            self.assertIn("directory", (as_file.error or "").lower())

    def test_static_allowlist_and_command_source_safety(self):
        for name in commands.ALLOWLIST:
            forbidden = ("pytest", "unittest", "npm")
            self.assertFalse(any(part in commands.ALLOWLIST[name].argv_template for part in forbidden))
        source = Path(commands.__file__).read_text(encoding="utf-8")
        self.assertNotIn("shell=True", source)

    def test_timed_out_mock_termination(self):
        import aegis.commands as command_module

        class FakeStream:
            def read(self, _size):
                return b""

        class FakeProcess:
            pid = 12345
            returncode = None
            stdout = FakeStream()
            stderr = FakeStream()

            def poll(self):
                return None

            def wait(self):
                self.returncode = -9
                return -9

            def kill(self):
                self.returncode = -9

        fake = FakeProcess()
        original_spec = commands.ALLOWLIST["git.head"]
        try:
            commands.ALLOWLIST["git.head"] = replace(original_spec, timeout_s=0.001)
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(command_module.subprocess, "Popen", return_value=fake), \
                     mock.patch.object(command_module, "_terminate_process_tree"):
                    result = commands.run_command("git.head", Path(tmp))
        finally:
            commands.ALLOWLIST["git.head"] = original_spec
        self.assertTrue(result.timed_out)


if __name__ == "__main__":
    unittest.main()
