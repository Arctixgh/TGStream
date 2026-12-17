import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram import types

from tgstream.config import Telegram
from tgstream.helpers import alerts, bootup
from tgstream.helpers.tgstream_client import ClientManager


class TestRemoteAlerts(unittest.TestCase):
    def setUp(self):
        alerts._last_sent.clear()
        self._orig_helper = ClientManager.helper
        self._orig_bot = ClientManager.bot
        self._orig_failed = dict(ClientManager.failed_workers)
        self._orig_log_ch = Telegram.LOG_CHANNEL
        self._orig_owner = Telegram.OWNER_ID

    def tearDown(self):
        ClientManager.helper = self._orig_helper
        ClientManager.bot = self._orig_bot
        ClientManager.failed_workers = self._orig_failed
        Telegram.LOG_CHANNEL = self._orig_log_ch
        Telegram.OWNER_ID = self._orig_owner

    def test_build_alert_rich_serializes(self):
        rich = alerts.build_alert_rich(
            "Segment Stall (>60s)",
            [("Channel", -100123), ("Msg ID", 45)],
            level="ERROR",
        )
        self.assertIsInstance(rich, types.InputRichMessage)
        self.assertTrue(rich.write())

    def test_send_log_alert_targets_log_channel_and_respects_cooldown(self):
        Telegram.LOG_CHANNEL = -100999888
        Telegram.OWNER_ID = 111
        ClientManager.helper = SimpleNamespace()
        mock_send = AsyncMock()

        async def run():
            with patch.object(alerts, "send_rich", mock_send):
                ok1 = await alerts.send_log_alert(
                    "Stream Error",
                    [("Channel", -1001)],
                    level="ERROR",
                    key="err:-1001",
                    cooldown=60.0,
                )
                ok2 = await alerts.send_log_alert(
                    "Stream Error",
                    [("Channel", -1001)],
                    level="ERROR",
                    key="err:-1001",
                    cooldown=60.0,
                )
                self.assertTrue(ok1)
                self.assertFalse(ok2)
                mock_send.assert_awaited_once()
                self.assertEqual(mock_send.call_args.args[1], -100999888)

        asyncio.run(run())

    def test_bootup_includes_failed_workers_and_notifies_log_channel(self):
        Telegram.OWNER_ID = 111
        Telegram.LOG_CHANNEL = -100777
        ClientManager.helper = SimpleNamespace()
        ClientManager.BNAME = "mainbot"
        ClientManager.HNAME = "helperbot"
        ClientManager.failed_workers = {1: "SessionRevoked", 14: "UserDeactivatedBan"}

        rich = bootup.build_bootup_message()
        self.assertTrue(rich.write())
        # Verify Failed Workers row appears inside the Startup Summary table
        tables = [b for b in rich.blocks if isinstance(b, types.InputRichBlockTable)]
        self.assertEqual(len(tables), 1)
        rendered_cells = str([c.text for r in tables[0].rows for c in r])
        self.assertIn("Failed Workers", rendered_cells)
        self.assertIn("UserDeactivatedBan", rendered_cells)

        mock_send = AsyncMock()

        async def run():
            with patch.object(bootup, "send_rich", mock_send):
                await bootup.send_bootup_notification()

        asyncio.run(run())
        self.assertEqual(mock_send.await_count, 2)
        sent_targets = [c.args[1] for c in mock_send.await_args_list]
        self.assertEqual(sent_targets, [111, -100777])


if __name__ == "__main__":
    unittest.main()
