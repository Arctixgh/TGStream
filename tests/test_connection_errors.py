import unittest

from tgstream.helpers.tgstream_client import _is_tg_conn_error


class TelegramConnectionErrorTests(unittest.TestCase):
    def test_builtin_connection_error_is_detected(self):
        self.assertTrue(_is_tg_conn_error(ConnectionError("closed")))
        self.assertTrue(_is_tg_conn_error(TimeoutError()))

    def test_known_connection_message_is_detected(self):
        self.assertTrue(_is_tg_conn_error(RuntimeError("Connection closed")))
        self.assertTrue(_is_tg_conn_error(RuntimeError("The session is stopped")))
        self.assertTrue(_is_tg_conn_error(RuntimeError("OSError: broken pipe")))

    def test_unrelated_error_is_not_detected(self):
        self.assertFalse(_is_tg_conn_error(RuntimeError("PEER_ID_INVALID")))


if __name__ == "__main__":
    unittest.main()
