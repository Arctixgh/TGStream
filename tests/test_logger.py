import logging
import os
import tempfile
import unittest
from logging.handlers import RotatingFileHandler

from tgstream.handlers.status import _LOG_LINE_RE
from tgstream.logger import ConsoleAdaptiveFormatter, _formatter, banner_bar, reset_log_file


class TestLoggerFormatting(unittest.TestCase):
    def test_file_formatter_full_detail_and_no_ansi(self):
        rec = logging.LogRecord("tgstream.main", logging.INFO, "main.py", 42, "Booted %s", ("ok",), None)
        formatted = _formatter.format(rec)
        self.assertNotIn("\x1b[", formatted)
        self.assertIn("[INFO] main.py:42 - Booted ok", formatted)
        self.assertRegex(formatted, _LOG_LINE_RE)

    def test_console_adaptive_switches_between_narrow_termux_and_wide_desktop(self):
        rec_info = logging.LogRecord("tgstream.main", logging.INFO, "main.py", 42, "Ready", (), None)
        rec_warn = logging.LogRecord("tgstream.web", logging.WARNING, "web_server.py", 12, "Port busy", (), None)

        narrow = ConsoleAdaptiveFormatter(columns=42)
        n_info = narrow.format(rec_info)
        n_warn = narrow.format(rec_warn)
        self.assertRegex(n_info, r"^\d{2}:\d{2}:\d{2} \[INF\] Ready$")
        self.assertRegex(n_warn, r"^\d{2}:\d{2}:\d{2} \[WRN\] Port busy$")
        self.assertNotIn("\x1b[", n_info)

        wide = ConsoleAdaptiveFormatter(columns=120)
        w_info = wide.format(rec_info)
        self.assertIn("[INFO] main.py:42 - Ready", w_info)
        self.assertRegex(w_info, _LOG_LINE_RE)

    def test_banner_bar_scales_for_narrow_terminal(self):
        self.assertLessEqual(len(banner_bar(columns=42)), 32)
        self.assertEqual(len(banner_bar(columns=120)), 52)

    def test_reset_log_file_truncates_old_runs_and_stale_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "log.txt")
            backup_path = log_path + ".1"
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("old run line 1\nold run line 2\n")
            with open(backup_path, "w", encoding="utf-8") as f:
                f.write("stale backup\n")

            handler = RotatingFileHandler(log_path, maxBytes=1024 * 1024, backupCount=1, encoding="utf-8")
            try:
                reset_log_file(handler)
                self.assertFalse(os.path.exists(backup_path))
                with open(log_path, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), "")

                rec = logging.LogRecord("tgstream.main", logging.INFO, "main.py", 10, "Fresh run", (), None)
                handler.emit(rec)
                handler.flush()
                with open(log_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("Fresh run", content)
                self.assertNotIn("old run line", content)
            finally:
                handler.close()


if __name__ == "__main__":
    unittest.main()
