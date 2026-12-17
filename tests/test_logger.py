import logging
import unittest

from tgstream.handlers.status import _LOG_LINE_RE
from tgstream.logger import _formatter


class TestLoggerFormatting(unittest.TestCase):
    def test_plain_formatter_no_ansi_and_matches_log_viewer_regex(self):
        rec = logging.LogRecord("tgstream.main", logging.INFO, "main.py", 42, "Booted %s", ("ok",), None)
        formatted = _formatter.format(rec)
        self.assertNotIn("\x1b[", formatted)
        self.assertIn("[INFO] main.py:42 - Booted ok", formatted)
        self.assertRegex(formatted, _LOG_LINE_RE)


if __name__ == "__main__":
    unittest.main()
