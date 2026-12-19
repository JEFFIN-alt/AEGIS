import sys
import unittest
from unittest.mock import patch

from aegis import gui


class TestGuiObservation(unittest.TestCase):
    def test_non_windows_returns_unavailable(self):
        with patch.object(gui.sys, "platform", "linux"):
            obs = gui.observe_gui()
        self.assertFalse(obs.available)
        self.assertEqual(obs.platform, "linux")
        self.assertIsNone(obs.active_window)
        self.assertEqual(obs.windows, [])

    def test_to_dict_shape(self):
        obs = gui.GuiObservation(
            True, "win32", None,
            gui.WindowInfo("Notepad", "Notepad", 123),
            [gui.WindowInfo("Notepad", "Notepad", 123)],
            {"width": 1920, "height": 1080}, False,
        )
        data = obs.to_dict()
        self.assertTrue(data["available"])
        self.assertEqual(data["active_window"]["title"], "Notepad")
        self.assertEqual(data["screen"]["width"], 1920)

    def test_limits_are_bounded_constants(self):
        self.assertGreaterEqual(gui.MAX_WINDOWS, 1)
        self.assertLessEqual(gui.MAX_WINDOWS, 50)
        self.assertLessEqual(gui.MAX_TITLE_CHARS, 300)
        self.assertLessEqual(gui.MAX_CLASS_CHARS, 200)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only live observation")
    def test_live_windows_observation_is_bounded(self):
        obs = gui.observe_gui()
        if not obs.available:
            self.skipTest(obs.reason or "observation unavailable in this session")
        self.assertLessEqual(len(obs.windows), gui.MAX_WINDOWS)
        self.assertIsNotNone(obs.screen)
        self.assertGreater(obs.screen["width"], 0)
        self.assertGreater(obs.screen["height"], 0)


if __name__ == "__main__":
    unittest.main()