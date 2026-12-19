import tempfile
import unittest
from pathlib import Path

from aegis.doc_index import DocumentIndex
from aegis.readers import read_document


class TestDocumentPhase9(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / "README.md").write_text("# Notes\nThe bounded search phrase appears here.\n", encoding="utf-8")
        (self.root / ".env").write_text("SECRET=do-not-index\n", encoding="utf-8")

    def test_text_reader_and_deny_list(self):
        result = read_document(self.root, self.root / "README.md")
        self.assertEqual(result.kind, "md")
        with self.assertRaises(PermissionError):
            read_document(self.root, self.root / ".env")

    def test_index_search_and_evidence(self):
        import os
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        index = DocumentIndex("test")
        summary = index.index_workspace(self.root)
        self.assertGreaterEqual(summary["indexed"], 1)
        results = index.search("bounded search phrase")
        self.assertTrue(results)
        doc = index.connection.execute(
            "SELECT id FROM documents WHERE path='README.md'"
        ).fetchone()
        evidence = index.get_document_evidence(doc["id"], "bounded search phrase")
        index.close()
        self.assertTrue(evidence["quote_found"])

    def test_missing_excerpt_rejected(self):
        import os
        os.environ["AEGIS_DATA_DIR"] = str(Path(self.tmp.name) / "appdata")
        index = DocumentIndex("test")
        index.index_workspace(self.root)
        doc = index.connection.execute(
            "SELECT id FROM documents WHERE path='README.md'"
        ).fetchone()
        evidence = index.get_document_evidence(doc["id"], "not present")
        self.assertFalse(evidence["quote_found"])
        index.close()


if __name__ == "__main__":
    unittest.main()
