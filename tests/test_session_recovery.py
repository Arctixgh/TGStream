import asyncio
import os
import sqlite3
import tempfile
import unittest

from tgstream.helpers.tgstream_client import ClientManager


class _RecoverableApp:
    def __init__(self, first_error=None):
        self.first_error = first_error
        self.start_count = 0
        self.closed = False
        self.storage = self

    async def start(self):
        self.start_count += 1
        if self.first_error is not None:
            error = self.first_error
            self.first_error = None
            raise error

    async def close(self):
        self.closed = True


class SessionRecoveryTests(unittest.TestCase):
    def test_corrupt_session_is_removed_and_retried(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmpdir:
                original_dir = ClientManager.SESSION_DIR
                try:
                    ClientManager.SESSION_DIR = tmpdir
                    stale = os.path.join(tmpdir, "tgStream-Test.session")
                    with open(stale, "wb") as file:
                        file.write(b"corrupt")

                    app = _RecoverableApp(
                        sqlite3.OperationalError("database disk image is malformed")
                    )
                    await ClientManager._start_with_recovery(
                        app,
                        "tgStream-Test",
                    )

                    self.assertEqual(app.start_count, 2)
                    self.assertTrue(app.closed)
                    self.assertFalse(os.path.exists(stale))
                finally:
                    ClientManager.SESSION_DIR = original_dir

        asyncio.run(run())

    def test_unrelated_start_error_is_not_retried(self):
        async def run():
            app = _RecoverableApp(sqlite3.OperationalError("authentication failed"))
            with self.assertRaises(sqlite3.OperationalError):
                await ClientManager._start_with_recovery(
                    app,
                    "tgStream-Test",
                )
            self.assertEqual(app.start_count, 1)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
