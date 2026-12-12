import tempfile
import unittest
from pathlib import Path
from aegis.brain import (BrainError, ScriptedBackend, LlamaServerBackend,
                         run_once, validate_decision)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'fixtures' / 'synthetic_funders.json'

class TestBrain(unittest.TestCase):
    def invoke(self, payload):
        with tempfile.TemporaryDirectory() as temp:
            return run_once('Please help', ScriptedBackend(payload), Path(temp), FIXTURE)

    def test_safe_text_reply(self):
        answer = self.invoke({'action': 'answer', 'message': 'Research is not available yet'})
        self.assertEqual(answer['action'], 'answer')
        self.assertIsNone(answer['result'])

    def test_tool_descriptions(self):
        reply = self.invoke({'action': 'list_tools', 'message': ''})
        self.assertTrue(any(item['name'] == 'write_csv' for item in reply['result']))

    def test_offline_demo_cannot_send_email(self):
        reply = self.invoke({'action': 'offline_demo', 'message': ''})
        self.assertEqual(reply['result']['funders'], 2)
        self.assertTrue(all(x['status'] == 'DRAFT_ONLY' for x in reply['result']['email_drafts']))

    def test_unknown_action_rejected(self):
        with self.assertRaises(BrainError):
            self.invoke({'action': 'send_email', 'message': 'Do it'})

    def test_model_cannot_supply_tool_args_or_approval(self):
        with self.assertRaises(BrainError):
            self.invoke({'action': 'offline_demo', 'message': 'ok', 'approved': True})

    def test_malformed_decisions_rejected(self):
        for value in (None, [], {'action': 'answer'},
                      {'action': 'answer', 'message': 123},
                      {'action': 'answer', 'message': 'x'*2001}):
            with self.subTest(value=str(value)[:25]):
                with self.assertRaises(BrainError):
                    validate_decision(value)

    def test_invalid_port_rejected(self):
        with self.assertRaises(ValueError):
            LlamaServerBackend(port=99999)

    def test_invalid_prompt_rejected(self):
        with self.assertRaises(ValueError):
            run_once('', ScriptedBackend({'action':'answer','message':''}),
                     ROOT / 'workspace', FIXTURE)

if __name__ == '__main__':
    unittest.main()
