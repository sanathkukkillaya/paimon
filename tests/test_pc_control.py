"""PC-control safety tests."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import pc_control  # noqa: E402


class SafetyTests(unittest.TestCase):
    def test_rejects_shell_metacharacters(self):
        for evil in ["notepad & calc", "notepad;calc", "notepad|calc", "notepad\ncalc", "notepad`calc", "a>b", "a$b"]:
            self.assertTrue(
                pc_control.open_application(evil).startswith("Error:"),
                evil,
            )

    def test_empty_name(self):
        self.assertIn("No application name provided", pc_control.open_application(""))
        self.assertIn("No application name provided", pc_control.open_application(None))

    def test_unknown_app_not_allowed_by_default(self):
        out = pc_control.open_application("definitely-not-a-real-app-xyz")
        self.assertIn("not allowed", out)

    def test_screenshot_filename_sanitized(self):
        # Path traversal in filename must not escape data/screenshots.
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(pc_control, "SCREENSHOTS_DIR", Path(tmp_dir)):
                out = pc_control.take_screenshot("../../evil.png")
            self.assertNotIn("..", out.replace("screenshot", ""))  # name sanitized
            # never crashes regardless of screenshot support

    def test_system_status_returns_text(self):
        out = pc_control.get_system_status()
        self.assertIsInstance(out, str)
        self.assertTrue(out)


if __name__ == "__main__":
    unittest.main()
