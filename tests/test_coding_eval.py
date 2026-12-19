import json
import unittest
from pathlib import Path

from aegis.coding.stacktrace import parse_stacktrace


class TestCodingEval(unittest.TestCase):
    def test_fixed_synthetic_cases(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures" / "coding_eval" / "cases.json"
        cases = json.loads(fixture.read_text(encoding="utf-8"))
        stack = next(case for case in cases if case["kind"] == "stacktrace")
        parsed = parse_stacktrace(stack["source"])
        self.assertEqual(parsed["frames"][0]["line"], 12)
        self.assertEqual(parsed["exception"]["type"], "ValueError")


if __name__ == "__main__":
    unittest.main()
