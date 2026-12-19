import unittest
from unittest.mock import patch

from fastapi.routing import APIRoute

from aegis import api, gui


class TestGuiApi(unittest.TestCase):
    def test_route_exists_and_is_gated(self):
        routes = {r.path: r for r in api.app.routes if isinstance(r, APIRoute)}
        self.assertIn("/gui/observe", routes)
        route = routes["/gui/observe"]
        self.assertTrue(
            any(d.dependency is api._local_only for d in route.dependencies)
        )

    def test_observe_returns_dict(self):
        mock_obs = gui.GuiObservation(
            True,
            "win32",
            None,
            gui.WindowInfo("Notepad", "Notepad", 123),
            [gui.WindowInfo("Notepad", "Notepad", 123)],
            {"width": 1920, "height": 1080},
            False,
        )
        with patch.object(api, "observe_gui", return_value=mock_obs):
            result = api.gui_observe()
        self.assertTrue(result["available"])
        self.assertEqual(result["platform"], "win32")
        self.assertEqual(result["active_window"]["title"], "Notepad")
        self.assertEqual(result["screen"]["width"], 1920)

    def test_observe_unavailable_shape(self):
        mock_obs = gui.GuiObservation(
            False,
            "linux",
            "Windows-only Phase 1 observation",
            None,
            [],
            None,
            False,
        )
        with patch.object(api, "observe_gui", return_value=mock_obs):
            result = api.gui_observe()
        self.assertFalse(result["available"])
        self.assertEqual(result["platform"], "linux")
        self.assertIsNone(result["active_window"])
        self.assertEqual(result["windows"], [])


if __name__ == "__main__":
    unittest.main()