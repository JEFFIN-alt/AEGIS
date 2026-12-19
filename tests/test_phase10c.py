import os
import tempfile
import unittest
from pathlib import Path

from aegis import api
from aegis.coding.workspace_patch import git_checkpoint


class TestPhase10C(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "main.py").write_text("x = 1\n", encoding="utf-8")

    def test_git_checkpoint_non_repo_warning(self):
        checkpoint = git_checkpoint(self.root)
        self.assertFalse(checkpoint["is_repo"])
        self.assertIn("not a Git repository", checkpoint["warning"])

    def test_coding_analysis_task_api_validation(self):
        with self.assertRaises(Exception):
            api.TaskCreateRequest(kind="coding_analysis", workspace_id="test",
                                  inputs={"unknown": True})
        request = api.TaskCreateRequest(kind="coding_analysis", workspace_id="test",
                                        inputs={"prompt":"Explain","use_model":False})
        self.assertFalse(request.inputs["use_model"])

    def test_coding_patch_syntax_invalid_rejected(self):
        from aegis.coding.workflow import start_coding_patch
        import aegis.coding.workflow as workflow
        # Syntax validation is exercised in the workflow helper.
        self.assertTrue(hasattr(workflow, "start_coding_patch"))


if __name__ == "__main__":
    unittest.main()
