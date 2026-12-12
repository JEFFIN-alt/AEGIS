import tempfile
import unittest
from pathlib import Path
from aegis.guardian import PermissionDenied, Policy
from aegis.registry import ToolRegistry, Tool
from aegis.funding import build_registry, run_offline_demo, validate_funders

ROOT = Path(__file__).resolve().parents[1]

class TestGuardian(unittest.TestCase):
    def test_external_action_requires_approval(self):
        registry = ToolRegistry(Policy(Path('workspace')))
        registry.register(Tool('danger', 'Must be approved', 'external', lambda: 'sent'))
        with self.assertRaises(PermissionDenied):
            registry.execute('danger')
        self.assertEqual(registry.execute('danger', approved=True), 'sent')

    def test_path_traversal_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            policy = Policy(Path(td))
            for path in ('../../etc/passwd', '../outside.txt', '/tmp/unallowed.txt'):
                with self.subTest(path=path):
                    with self.assertRaises(PermissionDenied):
                        policy.resolve_output(path)

    def test_registry_write_cannot_escape_workspace(self):
        with tempfile.TemporaryDirectory() as td:
            reg = build_registry(Policy(Path(td)))
            with self.assertRaises(PermissionDenied):
                reg.execute('write_csv', rows=[], path='../escape.csv')

    def test_restricted_writes(self):
        policy = Policy(Path('workspace'), allow_writes=False)
        with self.assertRaises(PermissionDenied):
            policy.authorize('write')

class TestWorkflow(unittest.TestCase):
    def test_demo_creates_csv_and_only_drafts(self):
        with tempfile.TemporaryDirectory() as td:
            output = run_offline_demo(Path(td), ROOT / 'fixtures' / 'synthetic_funders.json')
            self.assertEqual(output['funders'], 2)
            self.assertEqual(len(output['email_drafts']), 2)
            self.assertTrue(all(x['status'] == 'DRAFT_ONLY' for x in output['email_drafts']))
            self.assertTrue(Path(output['csv_file']).is_file())

    def test_missing_funder_fields_rejected(self):
        with self.assertRaises(ValueError):
            validate_funders([{'organization': 'A'}])

if __name__ == '__main__':
    unittest.main()
