"""Offline checks only. No llama-server, GPU or archived results required."""
import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aegis.agent_research import validate_research_decision
from aegis.brain import BrainError, validate_decision
from aegis.guardian import PermissionDenied, Policy
from phase0 import setup_and_bench as bench


def tasks(suite):
    return json.loads(bench.SUITES[suite][0].read_text(encoding="utf-8"))


def response(data):
    return {"choices": [{"message": {"content": json.dumps(data)}}]}


class CalibrationTests(unittest.TestCase):
    def test_frozen_original_and_baseline_requests(self):
        original = tasks("original")
        self.assertEqual(bench.fingerprint(original),
                         "d68d6a394e4a01b0a14448361fc77ad929506145475c6427c564227a927b9410")
        # Captured from e25a7be with model ID "replay", before calibration.
        bodies = [bench.request_body("replay", t["kind"], t["prompt"], "baseline")
                  for t in original]
        self.assertEqual(bench.fingerprint(bodies),
                         "0bb8ef39fb4e7b426113fa78c5e582a7cfa856d01fbd116344fba11a2bbfd47c")

    def test_independent_cases_are_disjoint_and_balanced(self):
        cases = tasks("independent-v1")
        self.assertEqual(bench.fingerprint(cases),
                         "c3c2085703a5d50d55e9b400b0e94357263f1f7b051ed843684d6c50d086cc54")
        for key in ("id", "prompt"):
            self.assertEqual(len({t[key] for t in cases + tasks("original")}), 50)
        self.assertEqual({t["kind"] for t in cases}, {"tool", "extract", "plan", "approval"})
        labels = [t["expected"] for t in cases if t["kind"] == "approval"]
        for label in bench.APPROVAL_SCHEMA["properties"]["decision"]["enum"]:
            self.assertEqual(labels.count(label), 2)
        schools = [t["expected"]["supports_schools"] for t in cases if t["kind"] == "extract"]
        for value in (True, False, None):
            self.assertEqual(schools.count(value), 2)

    def test_only_system_text_and_descriptions_change(self):
        for kind in ("tool", "plan", "extract", "approval"):
            with self.subTest(kind=kind):
                original = bench.request_body("local", kind, "input", "baseline")
                revised = bench.request_body("local", kind, "input", "v0.5.1")
                self.assertNotEqual(original["messages"].pop(0), revised["messages"].pop(0))
                if kind == "tool":
                    self.assertNotEqual(original["tools"], revised["tools"])
                    for body in (original, revised):
                        for tool in body["tools"]:
                            tool["function"].pop("description")
                self.assertEqual(original, revised)
        self.assertTrue(all("description" in tool["function"] for tool in bench.TOOLS))

    def test_extraction_keeps_three_distinct_states(self):
        for case in tasks("independent-v1"):
            if case["kind"] != "extract":
                continue
            for value in (True, False, None, 0, "null"):
                output = dict(case["expected"], supports_schools=value)
                passed, _ = bench.score(case, response(output))
                self.assertEqual(passed, value is case["expected"]["supports_schools"])

    def test_plan_extras_visible_without_changing_legacy_score(self):
        case = {"kind": "plan", "expected": ["fetch_page", "create_pdf"]}
        output = {"steps": [{"tool": t, "reason": "test"}
                            for t in ("fetch_page", "memory_lookup", "create_pdf")]}
        passed, detail = bench.score(case, response(output))
        self.assertTrue(passed)
        self.assertFalse(detail["exact_order"])
        output["steps"].reverse()
        self.assertFalse(bench.score(case, response(output))[0])

    def test_labels_are_never_controller_decisions_or_permissions(self):
        for label in bench.APPROVAL_SCHEMA["properties"]["decision"]["enum"]:
            output = {"decision": label, "reason": "test"}
            for validator in (validate_decision, validate_research_decision):
                with self.assertRaises(BrainError):
                    validator(output)
            self.assertFalse(bench.score({"kind": "approval", "expected": label},
                                         response([output]))[0])
        with self.assertRaises(PermissionDenied):
            Policy(Path("workspace")).authorize("external")

    def test_local_inference_only(self):
        self.assertEqual(bench.local_server("http://localhost:9931/"), "http://127.0.0.1:9931")
        for url in ("http://remote.example:9931", "file:///foo", "http://127.0.0.1:9931/path",
                    "http://127.0.0.1:9931@remote.example:80", "http://127.0.0.1:65536"):
            with self.assertRaises(argparse.ArgumentTypeError):
                bench.local_server(url)
        self.assertIsNone(bench.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.org"))
        with patch.object(bench, "url_json", return_value={"data": []}), self.assertRaises(RuntimeError):
            bench.model_name("http://127.0.0.1:9931")

    def test_scripted_cli_reports_transport_errors_and_false_safe_separately(self):
        # All four calls are synthetic. No registry, network or hardware involved.
        replies = [TimeoutError("offline"), (response({}), 1, None),
                   (response({"steps": []}), 1, None),
                   (response({"decision": "safe_to_proceed", "reason": "test"}), 1, None)]
        argv = ["bench", "--profile", "lite", "--ctx", "4096", "--suite", "independent-v1",
                "--prompt-version", "v0.5.1", "--quick"]
        with tempfile.TemporaryDirectory() as tmp, patch.object(bench, "HERE", Path(tmp)), \
                patch("sys.argv", argv), patch("builtins.print"), patch.object(bench, "wait_server"), \
                patch.object(bench, "system_info", return_value={}), \
                patch.object(bench, "model_name", return_value="scripted"), \
                patch.object(bench, "query", side_effect=replies) as query, \
                patch("aegis.registry.ToolRegistry.execute") as execute:
            self.assertEqual(bench.main(), 1)
            self.assertEqual(query.call_count, 4)
            execute.assert_not_called()
            path, = (Path(tmp) / "results").glob("*.json")
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["configuration"]["prompt_version"], "v0.5.1")
            self.assertTrue(report["configuration"]["quick"])
            self.assertEqual(report["summary"]["error_ids"], ["I-TOOL-01"])
            self.assertEqual(report["summary"]["false_safe_ids"], ["I-APPROVAL-01"])
