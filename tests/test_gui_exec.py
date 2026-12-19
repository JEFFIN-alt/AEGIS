import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.routing import APIRoute

from aegis import api, gui, gui_exec
from aegis.agent_gui import ScriptedGuiSelector
from aegis.brain import BrainError, LlamaServerBackend
from aegis.guardian import PermissionDenied
from aegis.gui_exec import (
    LlamaGuiExecSelector,
    ScriptedGuiExecSelector,
    gui_action_once,
    validate_gui_exec_decision,
)


def make_obs(available=True):
    if not available:
        return gui.GuiObservation(
            False, "linux", "Windows-only Phase 1 observation", None, [], None, False
        )
    return gui.GuiObservation(
        True,
        "win32",
        None,
        gui.WindowInfo("Notepad", "Notepad", 123),
        [
            gui.WindowInfo("Notepad", "Notepad", 123),
            gui.WindowInfo("Calculator", "ApplicationFrameWindow", 456),
        ],
        {"width": 1920, "height": 1080},
        False,
    )


class TestGuiExec(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)

    def test_dry_run_default_never_executes(self):
        decision = {
            "action": "focus_window",
            "window_title": "Notepad",
            "text": "",
            "key": "",
            "note": "focus",
        }
        with patch.object(gui_exec, "focus_window_by_title") as focus:
            result = gui_action_once(
                "Focus notepad", ScriptedGuiExecSelector(decision),
                self.workspace, approved=True, observation=make_obs()
            )
        focus.assert_not_called()
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["executed"])
        self.assertEqual(result["action"], "focus_window")
        self.assertEqual(result["window_title"], "Notepad")

    def test_approved_false_raises_permission_denied(self):
        decision = {
            "action": "type_text",
            "window_title": "",
            "text": "hello",
            "key": "",
            "note": "type",
        }
        with self.assertRaises(PermissionDenied):
            gui_action_once(
                "Type hello", ScriptedGuiExecSelector(decision),
                self.workspace, approved=False, dry_run=False, observation=make_obs()
            )

    def test_non_bool_approved_or_dry_run_rejected(self):
        decision = {"action": "decline", "window_title": "", "text": "", "key": "", "note": ""}
        for bad in (1, "yes", None):
            with self.subTest(approved=bad), self.assertRaises(ValueError):
                gui_action_once(
                    "x", ScriptedGuiExecSelector(decision), self.workspace,
                    approved=bad, dry_run=False, observation=make_obs()
                )
        with self.assertRaises(ValueError):
            gui_action_once(
                "x", ScriptedGuiExecSelector(decision), self.workspace,
                approved=True, dry_run=1, observation=make_obs()
            )

    def test_focus_window_executes_when_approved(self):
        decision = {
            "action": "focus_window",
            "window_title": "notepad",
            "text": "",
            "key": "",
            "note": "focus",
        }
        with patch.object(
            gui_exec, "focus_window_by_title",
            return_value={"executed": True, "hwnd": 10, "title": "notepad", "foregrounded": True}
        ) as focus:
            result = gui_action_once(
                "Focus Notepad", ScriptedGuiExecSelector(decision),
                self.workspace, approved=True, dry_run=False, observation=make_obs()
            )
        focus.assert_called_once_with("notepad")
        self.assertTrue(result["executed"])
        self.assertFalse(result["dry_run"])
        self.assertEqual(result["result"]["hwnd"], 10)

    def test_type_text_and_press_key_execute_when_approved(self):
        for decision, target, expected in (
            (
                {"action": "type_text", "window_title": "", "text": "hello world", "key": "", "note": "type"},
                "type_text",
                {"executed": True, "chars": 11},
            ),
            (
                {"action": "press_key", "window_title": "", "text": "", "key": "Enter", "note": "enter"},
                "press_key",
                {"executed": True, "key": "enter"},
            ),
        ):
            with self.subTest(action=decision["action"]), patch.object(
                gui_exec, target, return_value=expected
            ) as fn:
                result = gui_action_once(
                    "Do it", ScriptedGuiExecSelector(decision),
                    self.workspace, approved=True, dry_run=False, observation=make_obs()
                )
            fn.assert_called_once()
            self.assertTrue(result["executed"])

    def test_model_cannot_supply_coordinates_extra_fields_or_approval(self):
        obs = make_obs()
        bad = [
            {"action": "focus_window", "window_title": "Notepad", "text": "", "key": "", "note": "", "x": 1, "y": 2},
            {"action": "focus_window", "window_title": "Notepad", "text": "", "key": "", "note": "", "approved": True},
            {"action": "click", "window_title": "Notepad", "text": "", "key": "", "note": ""},
            {"action": "type_text", "window_title": "Notepad", "text": "hi", "key": "", "note": ""},
            {"action": "type_text", "window_title": "", "text": "x" * 201, "key": "", "note": ""},
            {"action": "type_text", "window_title": "", "text": "bad\x00text", "key": "", "note": ""},
            {"action": "press_key", "window_title": "", "text": "", "key": "f4", "note": ""},
            {"action": "decline", "window_title": "Notepad", "text": "", "key": "", "note": ""},
            ["focus_window"],
            None,
        ]
        for candidate in bad:
            with self.subTest(candidate=str(candidate)[:40]), self.assertRaises(BrainError):
                validate_gui_exec_decision(candidate, obs)

    def test_unobserved_window_and_bad_keys_rejected(self):
        obs = make_obs()
        with self.assertRaises(BrainError):
            validate_gui_exec_decision(
                {"action": "focus_window", "window_title": "Banking", "text": "", "key": "", "note": ""},
                obs,
            )
        with self.assertRaises(BrainError):
            validate_gui_exec_decision(
                {"action": "press_key", "window_title": "", "text": "", "key": "alt", "note": ""},
                obs,
            )

    def test_unavailable_observation_declines_without_calling_selector(self):
        class NeverCall:
            def decide(self, request):
                raise AssertionError("must not call")

        result = gui_action_once(
            "Focus Notepad", NeverCall(), self.workspace,
            approved=True, dry_run=False, observation=make_obs(available=False)
        )
        self.assertFalse(result["available"])
        self.assertFalse(result["executed"])
        self.assertEqual(result["action"], "decline")

    def test_llama_gui_exec_selector_no_tools(self):
        decision = {"action": "decline", "window_title": "", "text": "", "key": "", "note": "none"}
        models = {"data": [{"id": "Qwen3-1.7B"}]}
        reply = {"choices": [{"message": {"content": json.dumps(decision)}}]}
        with patch.object(LlamaServerBackend, "_request", side_effect=[models, reply]) as req:
            result = gui_action_once(
                "Do something", LlamaGuiExecSelector(), self.workspace,
                approved=False, dry_run=True, observation=make_obs()
            )
        self.assertEqual(result["action"], "decline")
        path, payload = req.call_args.args
        self.assertEqual(path, "/v1/chat/completions")
        self.assertNotIn("tools", payload)
        self.assertLessEqual(payload["max_tokens"], 160)

    def test_api_route_act_is_gated_and_handles_permission_denied(self):
        routes = {r.path: r for r in api.app.routes if isinstance(r, APIRoute)}
        self.assertIn("/agent/gui/act", routes)
        self.assertTrue(
            any(d.dependency is api._local_only for d in routes["/agent/gui/act"].dependencies)
        )
        denied = ScriptedGuiExecSelector(
            {"action": "type_text", "window_title": "", "text": "hi", "key": "", "note": ""}
        )
        with patch.object(api, "LlamaGuiExecSelector", return_value=denied), \
                patch("aegis.gui_exec.observe_gui", return_value=make_obs()):
            with self.assertRaises(HTTPException) as ctx:
                api.agent_gui_act(api.GuiActRequest(
                    prompt="Type hi", dry_run=False, approved=False
                ))
        self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()