import asyncio
import unittest
from unittest.mock import patch

from tgstream.helpers.tgstream_client import FloodController, USER_FLOOD_LOCKS


class FloodControllerTests(unittest.TestCase):
    def test_wait_is_noop_after_lock_expires(self):
        controller = FloodController()
        controller.set_lock(-1)
        asyncio.run(controller.wait_if_locked())

    def test_set_lock_keeps_longer_unlock_time(self):
        controller = FloodController()
        with patch("tgstream.helpers.tgstream_client.time", return_value=100.0):
            controller.set_lock(30)
            controller.set_lock(10)
        self.assertEqual(controller.locked_until, 130.0)

    def test_flood_locks_are_per_key(self):
        USER_FLOOD_LOCKS.clear()
        first = USER_FLOOD_LOCKS["worker:1"]
        second = USER_FLOOD_LOCKS["worker:2"]
        self.assertIsNot(first, second)


if __name__ == "__main__":
    unittest.main()
