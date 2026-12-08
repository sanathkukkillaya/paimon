import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from paimon import is_daily_briefing_request  # noqa: E402


class ConsoleUxTests(unittest.TestCase):
    def test_daily_briefing_requests_use_direct_path(self):
        self.assertTrue(is_daily_briefing_request("Give me my daily briefing"))
        self.assertTrue(is_daily_briefing_request("today status briefing please"))
        self.assertTrue(is_daily_briefing_request("morning briefing"))

    def test_non_briefing_requests_stay_on_chat_path(self):
        self.assertFalse(is_daily_briefing_request("hello"))
        self.assertFalse(is_daily_briefing_request("what is the weather"))
        self.assertFalse(is_daily_briefing_request("brief me on this code"))


if __name__ == "__main__":
    unittest.main()
