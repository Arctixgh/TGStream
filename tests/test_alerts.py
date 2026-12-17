import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram import types

from tgstream.config import Telegram
from tgstream.helpers import admin_web, alerts, bootup
from tgstream.helpers.playlist_manager import PlaylistManager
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
        from tgstream import controller

        orig_pm = controller.playlist_managers.get(-100123)
        controller.playlist_managers[-100123] = SimpleNamespace(channel_name="Anime Stream")
        try:
            rich = alerts.build_alert_rich(
                "Segment Stall (>60s)",
                [("Channel", -100123), ("Msg ID", 45)],
                level="ERROR",
            )
            self.assertIsInstance(rich, types.InputRichMessage)
            self.assertTrue(rich.write())
            tables = [b for b in rich.blocks if isinstance(b, types.InputRichBlockTable)]
            rendered_cells = str([c.text for r in tables[0].rows for c in r])
            self.assertIn("Anime Stream (-100123)", rendered_cells)
        finally:
            if orig_pm is None:
                controller.playlist_managers.pop(-100123, None)
            else:
                controller.playlist_managers[-100123] = orig_pm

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
        self.assertEqual(mock_send.await_count, 1)
        sent_targets = [c.args[1] for c in mock_send.await_args_list]
        self.assertEqual(sent_targets, [-100777])

        # Without LOG_CHANNEL, bootup notification must NOT fall back to OWNER_ID
        Telegram.LOG_CHANNEL = 0
        mock_send2 = AsyncMock()
        async def run_no_log_ch():
            with patch.object(bootup, "send_rich", mock_send2):
                await bootup.send_bootup_notification()

        asyncio.run(run_no_log_ch())
        mock_send2.assert_not_awaited()

    def test_admin_rate_limit_emits_alert(self):
        admin_web._login_failures.clear()
        admin_web._login_locked_until.clear()
        calls = []

        def _cap(title, details, level="WARNING", key=None, cooldown=120.0):
            calls.append((title, level, key, dict(details)))

        with patch.object(admin_web, "schedule_log_alert", _cap):
            for _ in range(admin_web._LOGIN_MAX_ATTEMPTS):
                admin_web._record_login_failure("10.0.0.9")

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "Admin Login Rate-Limited")
        self.assertEqual(calls[0][1], "WARNING")
        self.assertEqual(calls[0][3]["Source IP"], "10.0.0.9")

    def test_playlist_update_emits_alert_when_new_videos_added(self):
        import tempfile

        async def run():
            calls = []

            def _cap(title, details, level="WARNING", key=None, cooldown=120.0):
                calls.append((title, level, dict(details)))

            with tempfile.TemporaryDirectory() as tmpdir:
                pm = PlaylistManager(chat_id=-100555, channel_name="Ani", playlist_dir=tmpdir)
                pm.playlist = [1, 2]
                pm.latest_id = 2

                async def _fake_iter(**_kwargs):
                    yield SimpleNamespace(id=3, video=True, document=None)
                    yield SimpleNamespace(id=4, video=True, document=None)

                with (
                    patch.object(pm, "iter_messages", _fake_iter),
                    patch("tgstream.helpers.playlist_manager.schedule_log_alert", _cap),
                ):
                    await pm.update_playlist()

            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "Playlist Updated")
            self.assertEqual(calls[0][2]["New Videos"], "+2 (total 4)")

        asyncio.run(run())

    def test_controller_and_admin_actions_emit_alerts(self):
        import tempfile
        from tgstream.helpers import stream_controller as sc_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            sc = sc_mod.StreamController(SimpleNamespace(), channels_file=f"{tmpdir}/channels.json")
        cid = -100321
        pm = SimpleNamespace(
            playlist=[10, 20],
            channel_name="ActionCh",
            remove_id=lambda mid: mid == 10,
            clear=lambda: None,
        )
        sc.playlist_managers[cid] = pm
        sc.playlist_players[cid] = SimpleNamespace(set_current_by_id=lambda mid: mid == 20)
        sc.states[cid] = {"running": True, "paused": False}
        sc.skip_flags[cid] = False
        sc.manual_jump[cid] = False
        sc._interrupt_events[cid] = asyncio.Event()

        calls = []

        def _cap(title, details, level="WARNING", key=None, cooldown=120.0):
            calls.append((title, level, key, dict(details)))

        with patch.object(sc_mod, "schedule_log_alert", _cap):
            sc.pause(cid)
            sc.resume(cid)
            self.assertTrue(sc.play_now(cid, 20))

        self.assertEqual([c[0] for c in calls], [
            "Channel Stream Paused",
            "Channel Stream Resumed",
            "Manual Track Jump",
        ])
        self.assertEqual(calls[2][3]["Msg ID"], 20)

        async def run_admin():
            admin_calls = []

            def _acap(title, details, level="WARNING", key=None, cooldown=120.0):
                admin_calls.append((title, level, dict(details)))

            fake_ctrl = SimpleNamespace(playlist_managers={cid: pm})
            with (
                patch.object(admin_web, "_ctrl", lambda: fake_ctrl),
                patch.object(admin_web, "_build_overview", lambda: {}),
                patch.object(admin_web, "schedule_log_alert", _acap),
            ):
                await admin_web.admin_delete_playlist_item(cid, 10, "admin")
                await admin_web.admin_channel_playlist(cid, "clear", "admin")

            self.assertEqual(admin_calls[0][0], "Playlist Track Removed")
            self.assertEqual(admin_calls[0][1], "WARNING")
            self.assertEqual(admin_calls[0][2]["Msg ID"], 10)
            self.assertEqual(admin_calls[1][0], "Admin Playlist Action")
            self.assertEqual(admin_calls[1][1], "WARNING")
            self.assertEqual(admin_calls[1][2]["Action"], "clear")

        asyncio.run(run_admin())


if __name__ == "__main__":
    unittest.main()
