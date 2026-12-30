import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tgstream.config import Telegram
from tgstream.helpers import storage
from tgstream.helpers.playlist_manager import PlaylistManager
from tgstream.helpers.playlist_player import PlaylistPlayer


class TestPlaylistPersistence(unittest.TestCase):
    def setUp(self):
        self._orig_db_mode = Telegram.DB_MODE
        Telegram.DB_MODE = "json"
        storage.reset_storage_cache()

    def tearDown(self):
        Telegram.DB_MODE = self._orig_db_mode
        storage.reset_storage_cache()

    def test_save_and_load_restores_current_id_even_after_shift(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pm = PlaylistManager(chat_id=-100999, playlist_dir=tmpdir)
            pm.playlist = [10, 20, 30, 40]
            pm.latest_id = 40
            player = PlaylistPlayer(pm)

            self.assertTrue(player.set_current_by_id(30))
            self.assertEqual(pm.current_index, 2)

            # Simulate playlist file where item 10 was removed and 5 was prepended externally
            pm2 = PlaylistManager(chat_id=-100999, playlist_dir=tmpdir)
            self.assertTrue(pm2.load())
            self.assertEqual(pm2.playlist[pm2.current_index], 30)

            pm2.playlist = [5, 20, 30, 40]
            pm2.current_index = 2  # points to 30
            pm2.save()

            pm3 = PlaylistManager(chat_id=-100999, playlist_dir=tmpdir)
            self.assertTrue(pm3.load())
            self.assertEqual(pm3.playlist[pm3.current_index], 30)

    def test_player_loops_and_removes_safely(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pm = PlaylistManager(chat_id=-100888, playlist_dir=tmpdir)
            pm.playlist = [100, 200, 300]
            player = PlaylistPlayer(pm)

            self.assertEqual(player.get_current(), 100)
            self.assertEqual(player.previous(), 300)
            self.assertEqual(player.next(), 100)
            self.assertEqual(player.peek_next(), 200)

            self.assertTrue(pm.remove_id(100))
            self.assertEqual(player.get_current(), 200)
            self.assertFalse(pm.remove_id(999))


class TestPlaylistChannelName(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_channel_name_replaces_stale_name_and_tracks_baseline(self):
        pm = PlaylistManager(chat_id=-100999)
        pm.channel_name = "Old Name"
        pm.last_known_channel_name = "Old Name"

        fake_client = SimpleNamespace(
            get_chat=lambda _chat_id: None,
        )

        async def get_chat(_chat_id):
            return SimpleNamespace(title="New Name", first_name=None)

        fake_client.get_chat = get_chat

        with (
            patch(
                "tgstream.helpers.playlist_manager.ClientManager.get_least_loaded",
                return_value=(1, fake_client),
            ),
            patch("tgstream.helpers.playlist_manager.schedule_log_alert"),
        ):
            name = await pm.fetch_channel_name()

        self.assertEqual(name, "New Name")
        self.assertEqual(pm.channel_name, "New Name")
        self.assertEqual(pm.last_known_channel_name, "New Name")

    async def test_manual_name_change_is_recorded_only_once(self):
        pm = PlaylistManager(chat_id=-100999)
        pm.channel_name = "Old Name"
        pm.last_known_channel_name = "Old Name"
        pm.channel_name = "New Name"

        with patch("tgstream.helpers.playlist_manager.schedule_log_alert"):
            first = pm.check_channel_name_change()
            second = pm.check_channel_name_change()

        self.assertEqual(first, "New Name")
        self.assertIsNone(second)

    async def test_start_always_resolves_saved_name(self):
        pm = PlaylistManager(chat_id=-100999)
        fetch_called = False

        async def fetch_name():
            nonlocal fetch_called
            fetch_called = True
            pm.channel_name = "Resolved Name"
            return "Resolved Name"

        async def no_update(*_args, **_kwargs):
            return None

        fake_task = SimpleNamespace(done=lambda: True)

        def close_and_return(coro):
            coro.close()
            return fake_task

        with (
            patch.object(pm, "load", return_value=True),
            patch.object(pm, "fetch_channel_name", side_effect=fetch_name),
            patch.object(pm, "update_playlist", side_effect=no_update),
            patch.object(pm, "save"),
            patch(
                "tgstream.helpers.playlist_manager.asyncio.create_task",
                side_effect=close_and_return,
            ),
        ):
            await pm.start()

        self.assertTrue(fetch_called)


class TestScheduledPlaylistDisplay(unittest.TestCase):
    def test_scheduled_off_is_distinct_from_stopped(self):
        from tgstream.content import UI_STATE_SCHEDULED_OFF
        from tgstream.handlers import playlist as playlist_handler

        fake_controller = SimpleNamespace(
            is_scheduled_off=lambda cid: cid == -100123,
        )
        with patch("tgstream.controller", fake_controller):
            self.assertEqual(
                playlist_handler._display_state(-100123, "stopped"),
                UI_STATE_SCHEDULED_OFF,
            )
            self.assertEqual(
                playlist_handler._display_state(-100456, "stopped"),
                "stopped",
            )

    def test_scanner_actions_are_disabled_during_scheduled_off_hours(self):
        from pyrogram.types import DisabledButton
        from tgstream.handlers import playlist as playlist_handler

        fake_controller = SimpleNamespace(is_scheduled_off=lambda _cid: True)
        stopped_pm = SimpleNamespace(running=False, _paused=False)
        paused_pm = SimpleNamespace(running=True, _paused=True)

        with patch("tgstream.controller", fake_controller):
            stopped_markup = playlist_handler._panel_keyboard(-100123, stopped_pm)
            paused_markup = playlist_handler._panel_keyboard(-100123, paused_pm)

        def all_buttons(markup):
            return [button for row in markup.inline_keyboard for button in row]

        stopped_buttons = all_buttons(stopped_markup)
        self.assertEqual(
            sum(isinstance(button.disabled, DisabledButton) for button in stopped_buttons),
            3,
        )
        self.assertTrue(
            any(button.callback_data == "ppl|clear_ask|-100123" for button in stopped_buttons)
        )

        paused_buttons = all_buttons(paused_markup)
        self.assertEqual(
            sum(isinstance(button.disabled, DisabledButton) for button in paused_buttons),
            3,
        )
        self.assertTrue(any(button.callback_data == "ppl|stop|-100123" for button in paused_buttons))
        self.assertFalse(any(button.callback_data == "ppl|resume|-100123" for button in paused_buttons))


if __name__ == "__main__":
    unittest.main()
