import logging
import unittest

from tgstream.handlers.status import _LOG_LINE_RE
from tgstream.logger import ConsoleFormatter, _file_formatter


class TestLoggerFormatting(unittest.TestCase):
    def test_console_formatter_aligned_and_color_modes(self):
        rec_info = logging.LogRecord("tgstream.main", logging.INFO, "main.py", 42, "Booted %s", ("ok",), None)
        rec_warn = logging.LogRecord("tgstream.web", logging.WARNING, "very_long_filename_module.py", 123, "Port busy", (), None)

        plain_fmt = ConsoleFormatter(use_color=False)
        p_info = plain_fmt.format(rec_info)
        p_warn = plain_fmt.format(rec_warn)
        self.assertIn("| INFO  | main.py:42                 | Booted ok", p_info)
        self.assertIn("| WARN  |", p_warn)
        self.assertNotIn("\x1b[", p_info)

        color_fmt = ConsoleFormatter(use_color=True)
        c_info = color_fmt.format(rec_info)
        self.assertIn("\x1b[92mINFO ", c_info)
        self.assertIn("Booted ok", c_info)

    def test_file_formatter_remains_compatible_with_log_viewer_regex(self):
        rec = logging.LogRecord("tgstream.main", logging.ERROR, "status.py", 99, "Boom", (), None)
        formatted = _file_formatter.format(rec)
        self.assertRegex(formatted, _LOG_LINE_RE)


if __name__ == "__main__":
    unittest.main()
