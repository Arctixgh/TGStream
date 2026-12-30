import asyncio
import os
import tempfile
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
        alerts._pending_alerts.clear()
        self._orig_helper = ClientManager.helper
        self._orig_bot = ClientManager.bot
        self._orig_workers = dict(ClientManager.multi_clients)
        self._orig_loads = dict(ClientManager.work_loads)
        self._orig_failed = dict(ClientManager.failed_workers)
        self._orig_log_ch = Telegram.LOG_CHANNEL
        self._orig_owner = Telegram.OWNER_ID

    def tearDown(self):
        ClientManager.helper = self._orig_helper
        ClientManager.bot = self._orig_bot
        ClientManager.multi_clients = self._orig_workers
        ClientManager.work_loads = self._orig_loads
        ClientManager.failed_workers = self._orig_failed
        Telegram.LOG_CHANNEL = self._orig_log_ch
        Telegram.OWNER_ID = self._orig_owner

    def test_schedule_update_schedules_alert(self):
        from tgstream.helpers import stream_controller as sc_mod

        cid = -100777
        pm = SimpleNamespace(
            schedule={"enabled": False, "start_at": "", "pause_at": "", "slots": []},
            set_schedule=lambda enabled, start_at, pause_at, slots=None: {
                "enabled": enabled,
                "start_at": start_at,
                "pause_at": pause_at,
                "slots": slots or [],
            },
        )
        async def run():
            ctrl = sc_mod.StreamController(asyncio.get_running_loop())
            ctrl.playlist_managers[cid] = pm
            calls = []

            def _cap(title, details, level="WARNING", key=None, cooldown=120.0):
                calls.append((title, level, dict(details)))

            with patch.object(sc_mod, "schedule_log_alert", _cap):
                ctrl.set_schedule(cid, True, "19:00", "23:00")

            return calls

        calls = asyncio.run(run())
        self.assertEqual(calls[0][0], "Channel Schedule Updated")
        self.assertEqual(calls[0][1], "INFO")
        self.assertEqual(calls[0][2]["Enabled"], "True")
        self.assertEqual(calls[0][2]["Start"], "19:00")
        self.assertEqual(calls[0][2]["Pause"], "23:00")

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
            from pyrogram import raw

            tables = [b for b in rich.blocks if isinstance(b, types.InputRichBlockTable)]
            rendered_cells = str([c.text for r in tables[0].rows for c in r])
            self.assertIn("Anime Stream", rendered_cells)
            self.assertIn("(-100123)", rendered_cells)
            self.assertIn("tg://privatepost?channel=123&post=45", rendered_cells)
            ch_cell_parts = next(r[1].text.texts for r in tables[0].rows if "Channel" in str(r[0].text))
            ch_urls = [p for p in ch_cell_parts if isinstance(p, raw.types.TextUrl)]
            self.assertEqual(len(ch_urls), 1)
            self.assertEqual(ch_urls[0].text.text, "Anime Stream")
            self.assertEqual(ch_urls[0].url, "tg://privatepost?channel=123&post=45")

            rich_prefmt = alerts.build_alert_rich(
                "Playlist Updated",
                [("Channel", "Show (-100987654)"), ("Videos", 10)],
                level="INFO",
            )
            self.assertTrue(rich_prefmt.write())
            tbl2 = [b for b in rich_prefmt.blocks if isinstance(b, types.InputRichBlockTable)][0]
            ch2_parts = next(r[1].text.texts for r in tbl2.rows if "Channel" in str(r[0].text))
            ch2_urls = [p for p in ch2_parts if isinstance(p, raw.types.TextUrl)]
            self.assertEqual(len(ch2_urls), 1)
            self.assertEqual(ch2_urls[0].text.text, "Show")
            self.assertEqual(ch2_urls[0].url, "tg://privatepost?channel=987654&post=1")
        finally:
            if orig_pm is None:
                controller.playlist_managers.pop(-100123, None)
            else:
                controller.playlist_managers[-100123] = orig_pm

    def test_send_log_alert_falls_back_from_helper_to_main_bot_only(self):
        Telegram.LOG_CHANNEL = -100999888
        Telegram.OWNER_ID = 111
        helper = SimpleNamespace(name="helper")
        bot = SimpleNamespace(name="main")
        worker = SimpleNamespace(name="worker")
        ClientManager.helper = helper
        ClientManager.bot = bot
        ClientManager.multi_clients = {7: worker}
        ClientManager.work_loads = {7: 0}
        mock_send = AsyncMock(
            side_effect=[
                RuntimeError("helper has no access"),
                None,
            ]
        )

        async def run():
            with patch.object(alerts, "send_rich", mock_send):
                return await alerts.send_log_alert(
                    "Worker Alert",
                    [],
                    key="worker-fallback",
                    cooldown=60.0,
                )

        self.assertTrue(asyncio.run(run()))
        self.assertEqual(
            [call.args[0] for call in mock_send.await_args_list],
            [helper, bot],
        )

    def test_failed_alert_send_does_not_consume_cooldown(self):
        Telegram.LOG_CHANNEL = -100999888
        ClientManager.helper = SimpleNamespace(name="helper")
        ClientManager.bot = None
        mock_send = AsyncMock(
            side_effect=[RuntimeError("temporary failure"), None]
        )

        async def run():
            with patch.object(alerts, "send_rich", mock_send):
                first = await alerts.send_log_alert(
                    "Retry Alert",
                    [],
                    key="retry-alert",
                    cooldown=60.0,
                )
                second = await alerts.send_log_alert(
                    "Retry Alert",
                    [],
                    key="retry-alert",
                    cooldown=60.0,
                )
            return first, second

        self.assertEqual(asyncio.run(run()), (False, True))
        self.assertEqual(mock_send.await_count, 2)

    def test_build_alert_rich_includes_seek_preview_details(self):
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as preview:
            preview.write(b"\xff\xd8\xff")
            preview_path = preview.name

        try:
            rich = alerts.build_alert_rich(
                "Seek Preview Created",
                [("Channel", -100123), ("Msg ID", 45), ("Timestamp", "03:20")],
                level="INFO",
                preview_path=preview_path,
            )
            details = [
                block
                for block in rich.blocks
                if isinstance(block, types.InputRichBlockDetails)
            ]
            self.assertEqual(len(details), 1)
            self.assertTrue(rich.write())
            self.assertIsInstance(details[0].blocks[0], types.InputRichBlockPhoto)
        finally:
            if os.path.exists(preview_path):
                os.unlink(preview_path)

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
        # Verify Failed Workers and Database rows appear inside the Startup Summary table
        tables = [b for b in rich.blocks if isinstance(b, types.InputRichBlockTable)]
        self.assertEqual(len(tables), 1)
        rendered_cells = str([c.text for r in tables[0].rows for c in r])
        self.assertIn("Failed Workers", rendered_cells)
        self.assertIn("UserDeactivatedBan", rendered_cells)
        self.assertIn("Database", rendered_cells)

        with patch.object(Telegram, "DB_MODE", "mongodb"), patch.object(Telegram, "DB_NAME", "custom_db"):
            mongo_rich = bootup.build_bootup_message()
            mongo_tables = [b for b in mongo_rich.blocks if isinstance(b, types.InputRichBlockTable)]
            self.assertIn("MongoDB (custom_db)", str([c.text for r in mongo_tables[0].rows for c in r]))

        with patch.object(Telegram, "DB_MODE", "bridge"), patch.object(Telegram, "DB_NAME", "edge_db"):
            bridge_rich = bootup.build_bootup_message()
            bridge_tables = [b for b in bridge_rich.blocks if isinstance(b, types.InputRichBlockTable)]
            self.assertIn("Bridge / CF Worker (edge_db)", str([c.text for r in bridge_tables[0].rows for c in r]))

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

    def test_admin_action_failed_emits_alert(self):
        calls = []

        def _cap(title, details, level="WARNING", key=None, cooldown=120.0):
            calls.append((title, level, dict(details)))

        with patch.object(admin_web, "schedule_log_alert", _cap):
            admin_web._schedule_admin_action_failed(
                "seek",
                "Invalid seek target",
                -1001719899162,
            )

        self.assertEqual(calls[0][0], "Admin Action Failed")
        self.assertEqual(calls[0][1], "ERROR")
        self.assertEqual(calls[0][2]["Action"], "seek")
        self.assertEqual(calls[0][2]["Channel"], -1001719899162)
        self.assertEqual(calls[0][2]["Error"], "Invalid seek target")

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

        from tgstream.helpers.playlist_player import PlaylistPlayer

        with tempfile.TemporaryDirectory() as tmpdir:
            sc = sc_mod.StreamController(SimpleNamespace(), channels_file=f"{tmpdir}/channels.json")
        cid = -100321
        pm = SimpleNamespace(
            playlist=[10, 20, 30],
            current_index=0,
            channel_name="ActionCh",
            save=lambda: None,
            remove_id=lambda mid: mid == 10,
            clear=lambda: None,
        )
        sc.playlist_managers[cid] = pm
        sc.playlist_players[cid] = PlaylistPlayer(pm)
        sc.last_client[cid] = 2
        sc.byte_streamers[cid] = SimpleNamespace(get_status=lambda: {"file_name": "Ep01.mkv"})
        sc.prebuffer_jobs[cid] = SimpleNamespace(msg_id=30, file_name="Ep03.Next.1080p.mkv")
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
            sc.next_video(cid)
            sc.previous_video(cid)
            sc.skip(cid)

        self.assertEqual([c[0] for c in calls], [
            "Channel Stream Paused",
            "Channel Stream Resumed",
            "Manual Track Jump",
            "Next Track",
            "Previous Track",
            "Stream Skipped",
        ])
        self.assertEqual(calls[2][3]["Msg ID"], 20)
        self.assertEqual(calls[3][3]["Msg ID"], 30)
        self.assertEqual(calls[3][3]["Playing File"], "Ep03.Next.1080p.mkv")
        self.assertEqual(calls[3][3]["Track"], "3/3")
        self.assertEqual(calls[3][3]["Previous"], "#2 (Msg 20)")
        self.assertEqual(calls[5][0], "Stream Skipped")
        self.assertEqual(calls[3][3]["Previous File"], "Ep01.mkv")
        self.assertEqual(calls[4][3]["Msg ID"], 20)
        self.assertEqual(calls[4][3]["Track"], "2/3")
        self.assertEqual(calls[4][3]["Previous"], "#3 (Msg 30)")

        # Verify background alert enrichment resolves Playing File from Telegram when not pre-buffered
        Telegram.LOG_CHANNEL = -100999888
        ClientManager.helper = SimpleNamespace(
            get_messages=AsyncMock(
                return_value=SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(file_name="Ep02.Resolved.mkv"),
                    document=None,
                    photo=None,
                )
            )
        )
        sent_rich_msgs = []

        async def _fake_send(_client, _chat_id, rich_msg):
            sent_rich_msgs.append(rich_msg)

        async def run_bg_lookup():
            with patch.object(alerts, "send_rich", _fake_send):
                ok = await alerts.send_log_alert(
                    "Previous Track",
                    [("Channel", cid), ("Msg ID", 20), ("Track", "2/3")],
                    level="INFO",
                )
                self.assertTrue(ok)

        asyncio.run(run_bg_lookup())
        tbl = [b for b in sent_rich_msgs[-1].blocks if isinstance(b, types.InputRichBlockTable)][0]
        self.assertIn("Ep02.Resolved.mkv", str([c.text for r in tbl.rows for c in r]))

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

    def test_admin_playlist_start_rejects_scheduled_off_hours(self):
        from fastapi import HTTPException

        cid = -100123
        fake_controller = SimpleNamespace(is_scheduled_off=lambda target: target == cid)

        async def run_admin_action():
            with (
                patch.object(admin_web, "_ctrl", lambda: fake_controller),
                patch.object(admin_web, "_get_pm", return_value=SimpleNamespace()),
            ):
                with self.assertRaises(HTTPException) as raised:
                    await admin_web.admin_channel_playlist(cid, "start")
            self.assertEqual(raised.exception.status_code, 409)

        asyncio.run(run_admin_action())



if __name__ == "__main__":
    unittest.main()
