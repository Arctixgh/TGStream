import asyncio
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from pyrogram import types

from tgstream.handlers import status as status_mod


class TestInteractiveJumpPicker(unittest.TestCase):
    def test_status_page_includes_playback_mode(self):
        cid = -1003613880985
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            states={cid: {"running": True, "paused": False, "paused_idle": False}},
            last_client={cid: 4},
            status=lambda _cid: {
                "controller": {"running": True, "paused": False, "paused_idle": False},
                "stream": {"running": True, "file_name": "Episode.mkv", "msg_id": 9},
                "player": {"current_index": 6, "playlist_size": 1218, "current_id": 9, "next_id": 55},
                "playlist": {"channel_name": "Scheduled Ch"},
                "playback": {"duration_sec": 1200, "elapsed_sec": 100, "remaining_sec": 1100},
                "schedule": {"enabled": False},
                "playback_mode": "shuffle",
            },
        )

        with patch.object(status_mod, "controller", fake_ctrl):
            rich = status_mod.build_status_text()

        self.assertIn("Playback Mode", str(rich))
        self.assertIn("Shuffle", str(rich))

    def test_scheduled_paused_channel_does_not_report_switching(self):
        cid = -1003613880985
        fake_ctrl = SimpleNamespace(
            last_client={cid: 4},
            playlist_managers={cid: SimpleNamespace(schedule={"enabled": True, "start_at": "00:00", "pause_at": "03:30"})},
            states={cid: {"running": True, "paused": True, "paused_idle": False}},
            status=lambda _cid: {
                "controller": {"running": True, "paused": True, "paused_idle": False},
                "stream": {"running": False, "msg_id": 9, "file_name": "Episode.mkv"},
                "player": {"current_index": 6, "playlist_size": 1218, "current_id": 9, "next_id": 55},
                "playlist": {"channel_name": "Scheduled Ch"},
                "playback": {"duration_sec": 1200, "elapsed_sec": 100, "remaining_sec": 1100},
                "schedule": {"enabled": True, "start_at": "00:00", "pause_at": "03:30", "slots": []},
                "play_next_queue": [55],
            },
        )

        with (
            patch.object(status_mod, "controller", fake_ctrl),
            patch.object(status_mod, "_is_channel_scheduled_off", return_value=True),
        ):
            rich = status_mod.build_channel_text(cid)

        text = str(rich)
        self.assertIn("Schedule Paused", text)
        self.assertIn("Episode.mkv", text)
        self.assertNotIn("Switching to", text)

    def setUp(self):
        status_mod.jump_sessions.clear()
        status_mod.seek_sessions.clear()
        status_mod.remote_intervals.clear()
        status_mod.remote_cover_cache.clear()
        status_mod.remote_panel_state.clear()
        status_mod.control_dashboard_pages.clear()
        for interval in list(status_mod.dashboard_intervals.values()):
            interval.cancel()
        status_mod.dashboard_intervals.clear()
        for t in list(status_mod.remote_cover_tasks.values()):
            if t and not t.done():
                t.cancel()
        status_mod.remote_cover_tasks.clear()

    def tearDown(self):
        for k in list(status_mod.jump_sessions.keys()):
            status_mod._cleanup_jump_session(k)
        for k in list(status_mod.seek_sessions.keys()):
            status_mod._cleanup_seek_session(k)
        status_mod.remote_intervals.clear()
        for t in list(status_mod.remote_cover_tasks.values()):
            if t and not t.done():
                t.cancel()
        status_mod.remote_cover_tasks.clear()
        status_mod.remote_panel_state.clear()
        status_mod.control_dashboard_pages.clear()
        for interval in list(status_mod.dashboard_intervals.values()):
            interval.cancel()
        status_mod.dashboard_intervals.clear()
        for v in list(status_mod.remote_cover_cache.values()):
            if v and (os.sep in str(v) or str(v).endswith(".jpg")):
                status_mod._unlink_quiet(str(v))
        status_mod.remote_cover_cache.clear()

    def _make_fake_ctrl(self, cid=-100777, total=15, current_idx=2):
        from tgstream.helpers.playlist_player import PlaylistPlayer

        playlist = [100 + i for i in range(total)]
        played = []
        pm = SimpleNamespace(playlist=playlist, channel_name="Movies HD", current_index=current_idx, save=lambda: None)
        player = PlaylistPlayer(pm)

        class _FakeCtrl:
            def __init__(self):
                self.playlist_managers = {cid: pm}
                self.playlist_players = {cid: player}
                self.last_client = {cid: 2}
                self.played = played

            def play_now(self, target_cid, msg_id):
                if target_cid == cid and player.set_current_by_id(msg_id):
                    self.played.append((target_cid, msg_id))
                    return True
                return False

            def status(self, _cid):
                return {
                    "controller": {"running": True, "paused": False, "client_index": 2},
                    "stream": {"running": True, "msg_id": player.get_current(), "file_name": "Ep.mkv", "bytes_sent": 100, "file_size": 1000, "speed": 500, "current_part": 1, "total_parts": 5, "progress": 10.0},
                    "playback": {"duration_sec": 120.0, "elapsed_sec": 20.0, "remaining_sec": 100.0, "ends_at_ts": None},
                    "playlist": {"channel_name": "Movies HD", "state": "idle", "next_scan_in": 60},
                    "player": player.status(),
                }

        return _FakeCtrl(), playlist

    def test_status_panel_paginates_long_channel_lists(self):
        cids = [-100000 - index for index in range(23)]
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace() for cid in cids}
        )

        with patch.object(status_mod, "controller", fake_ctrl):
            page_one, page, total_pages, total_channels = status_mod._status_page_channels(0)
            self.assertEqual(page_one, cids[:4])
            self.assertEqual((page, total_pages, total_channels), (0, 6, 23))

            page_last, page, _, _ = status_mod._status_page_channels(5)
            self.assertEqual(page_last, cids[20:])
            self.assertEqual(page, 5)

            first_markup = status_mod.build_status_buttons(page=0)
            last_markup = status_mod.build_status_buttons(page=5)
            first_callbacks = [
                button.callback_data
                for row in first_markup.inline_keyboard
                for button in row
            ]
            last_callbacks = [
                button.callback_data
                for row in last_markup.inline_keyboard
                for button in row
            ]
            self.assertIn("status_page:1", first_callbacks)
            self.assertNotIn("status_page:0", first_callbacks)
            self.assertIn("status_page:4", last_callbacks)
            self.assertNotIn("status_page:6", last_callbacks)

    def test_control_dashboard_caps_keyboard_at_ten_rows(self):
        cids = [-100000 - index for index in range(25)]
        states = {cid: {"running": False, "paused": False} for cid in cids}

        class _FakeCtrl:
            last_client = {}

            def status(self, cid):
                return {
                    "controller": states[cid],
                    "stream": {"running": False},
                    "player": {"current_index": 0, "playlist_size": 0},
                    "playlist": {"channel_name": f"Long Channel Name {cid}"},
                }

        fake_ctrl = _FakeCtrl()
        fake_ctrl.playlist_managers = {cid: SimpleNamespace() for cid in cids}
        fake_ctrl.states = states
        with patch.object(status_mod, "controller", fake_ctrl):
            _, markup = status_mod.build_dashboard()
            rows = markup.inline_keyboard
            channel_buttons = [
                button
                for row in rows
                for button in row
                if button.callback_data and button.callback_data.startswith("remote_open:")
            ]
            self.assertEqual(len(channel_buttons), 4)
            self.assertEqual(len(rows), 11)
            self.assertEqual(len(rows[0]), 2)
            self.assertTrue(all(len(row) == 1 for row in rows[1:5]))
            self.assertEqual(len(rows[-2]), 2)
            self.assertEqual(len(rows[-1]), 2)
            callbacks = [button.callback_data for row in rows for button in row]
            self.assertIn("remote_dashboard_page:1", callbacks)
            self.assertIn("remote_dashboard_refresh", callbacks)
            self.assertIn("remote_dashboard_auto_on", callbacks)
            _, active_markup = status_mod.build_dashboard(auto=True)
            active_callbacks = [
                button.callback_data
                for row in active_markup.inline_keyboard
                for button in row
            ]
            self.assertIn("remote_dashboard_auto_off", active_callbacks)
            labels = [button.text for row in rows for button in row]
            self.assertIn("▶️ Start All (25)", labels)
            self.assertIn("⏸ Pause All (0)", labels)
            self.assertIn("▶️ Resume All (0)", labels)
            self.assertIn("🔁 Restart Running (0)", labels)
            self.assertIn("🛑 Stop All (0)", labels)
            self.assertTrue(any("Long Channel Name -100000" in label for label in labels))
            self.assertTrue(any("[1/0]" in label for label in labels))

            states[cids[0]] = {"running": True, "paused": False}
            states[cids[1]] = {"running": True, "paused": True}
            states[cids[2]] = {"running": True, "paused": False}

            class _FakeInterval:
                def cancel(self):
                    pass

            class _FakeClient:
                async def get_messages(self, _chat_id, _msg_id):
                    return SimpleNamespace(empty=False)

            key = (9001, 79)
            status_mod.dashboard_intervals[key] = _FakeInterval()

            async def refresh():
                with (
                    patch.object(status_mod, "_interval_enabled", return_value=True),
                    patch.object(status_mod, "safe_edit", new=AsyncMock()) as mock_edit,
                ):
                    await status_mod.auto_refresh_dashboard(_FakeClient(), *key)
                    return mock_edit.await_args.kwargs["reply_markup"]

            live_markup = asyncio.run(refresh())
            live_labels = [
                button.text
                for row in live_markup.inline_keyboard
                for button in row
            ]
            self.assertIn("▶️ Start All (22)", live_labels)
            self.assertIn("⏸ Pause All (2)", live_labels)
            self.assertIn("▶️ Resume All (1)", live_labels)
            self.assertIn("🔁 Restart Running (2)", live_labels)
            self.assertIn("🛑 Stop All (3)", live_labels)
    def test_control_callback_recovers_when_channel_was_removed(self):
        key = (9001, 77)
        message = SimpleNamespace(chat=SimpleNamespace(id=key[0]), id=key[1])
        query = SimpleNamespace(
            data="remote_open:-100999",
            message=message,
            answer=AsyncMock(),
        )
        dashboard = (object(), object())
        fake_ctrl = SimpleNamespace(playlist_managers={})

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "_dashboard_for_key", return_value=dashboard),
                patch.object(status_mod, "safe_edit", new=AsyncMock()) as mock_edit,
            ):
                await status_mod.control_callback.__wrapped__(SimpleNamespace(), query)

            query.answer.assert_awaited_once_with(
                status_mod.UI_MESSAGES["channel_control_stale"],
                show_alert=True,
            )
            mock_edit.assert_awaited_once_with(
                message,
                dashboard[0],
                reply_markup=dashboard[1],
            )

        asyncio.run(run())
        for callback_data in (
            "remote_pause:-100999",
            "remote_seek:-100999:30",
            "remote_confirm:restart:-100999",
            "remote_jump_play:-100999:42:0",
        ):
            self.assertEqual(status_mod._control_callback_channel_id(callback_data), -100999)

    def test_remote_pause_on_stopped_channel_shows_noop_reason(self):
        cid = -100999
        message = SimpleNamespace(chat=SimpleNamespace(id=9001), id=77)
        query = SimpleNamespace(
            data=f"remote_pause:{cid}",
            message=message,
            answer=AsyncMock(),
        )
        fake_controller = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            states={cid: {"running": False, "paused": False, "paused_idle": False}},
            pause=Mock(),
        )

        async def run():
            with (
                patch.object(status_mod, "controller", fake_controller),
                patch.object(status_mod, "_interval_enabled", return_value=False),
                patch.object(status_mod, "_edit_channel_page", new=AsyncMock()) as edit_page,
            ):
                await status_mod.control_callback.__wrapped__(SimpleNamespace(), query)
            query.answer.assert_awaited_once_with(
                "No active stream to pause; the schedule is unchanged.",
                show_alert=True,
            )
            fake_controller.pause.assert_not_called()
            edit_page.assert_awaited_once()

        asyncio.run(run())

    def test_pause_command_on_stopped_channel_explains_noop(self):
        cid = -100998
        fake_controller = SimpleNamespace(
            status=lambda _cid: {"controller": {"running": False, "paused": False, "paused_idle": False}},
            pause=Mock(),
        )
        response = object()

        async def run():
            with (
                patch.object(status_mod, "_resolve_target_channel", new=AsyncMock(return_value=cid)),
                patch.object(status_mod, "controller", fake_controller),
                patch.object(status_mod, "_build_playback_action_rich", return_value=response) as build_response,
                patch.object(status_mod, "reply_rich", new=AsyncMock()) as reply,
            ):
                await status_mod.pause_cmd.__wrapped__(SimpleNamespace(), SimpleNamespace(text=f"/pause {cid}"))

            build_response.assert_called_once_with(
                "No Change",
                "ℹ️",
                cid,
                "No active stream to pause; the schedule is unchanged.",
            )
            reply.assert_awaited_once()
            fake_controller.pause.assert_not_called()

        asyncio.run(run())

    def test_expired_jump_page_callbacks_cancel_after_releasing_edit_lock(self):
        async def run():
            cases = (
                (status_mod.handle_jump_page, (0,)),
                (status_mod.handle_jump_ranges, (0, 100)),
            )
            for index, (callback, args) in enumerate(cases):
                key = (9001, 82 + index)
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=key[0]),
                    id=key[1],
                )
                query = SimpleNamespace(message=message)
                sess = {
                    "version": 0,
                    "loading": False,
                    "preview_meta": None,
                    "preview_has_photo": False,
                    "selected_id": None,
                    "page": 0,
                    "view": "picker",
                    "range_bounds": (0, 100),
                    "last_tick": 0.0,
                    "edit_lock": asyncio.Lock(),
                }
                status_mod.jump_sessions[key] = sess

                async def cancel_after_unlock(*_args):
                    self.assertFalse(sess["edit_lock"].locked())

                with (
                    patch.object(status_mod, "_jump_remaining", side_effect=[1, 0]),
                    patch.object(
                        status_mod,
                        "handle_jump_cancel",
                        new=AsyncMock(side_effect=cancel_after_unlock),
                    ) as mock_cancel,
                ):
                    await callback(SimpleNamespace(), query, -100999, *args)
                mock_cancel.assert_awaited_once()
                status_mod.jump_sessions.pop(key, None)

        asyncio.run(run())

    def test_start_all_reports_when_every_channel_is_already_running(self):
        key = (9001, 80)
        message = SimpleNamespace(chat=SimpleNamespace(id=key[0]), id=key[1])
        query = SimpleNamespace(
            data="remote_start_all",
            message=message,
            answer=AsyncMock(),
        )
        fake_ctrl = SimpleNamespace(
            playlist_managers={-100999: SimpleNamespace()},
            states={-100999: {"running": True, "paused": False}},
            start=AsyncMock(),
        )

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "_dashboard_for_key", return_value=(object(), object())),
                patch.object(status_mod, "safe_edit", new=AsyncMock()),
            ):
                await status_mod.control_callback.__wrapped__(SimpleNamespace(), query)

            query.answer.assert_awaited_once_with(
                status_mod.UI_MESSAGES["no_channels_to_start"],
                show_alert=True,
            )
            fake_ctrl.start.assert_not_awaited()

        asyncio.run(run())

    def test_bulk_controls_alert_when_no_channel_is_eligible(self):
        cid = -100999
        scenarios = (
            (
                "remote_pause_all",
                {cid: SimpleNamespace()},
                {cid: {"running": False, "paused": False}},
                "no_channels_to_pause",
            ),
            (
                "remote_resume_all",
                {cid: SimpleNamespace()},
                {cid: {"running": True, "paused": False}},
                "no_channels_to_resume",
            ),
            (
                "remote_stop_all",
                {cid: SimpleNamespace()},
                {cid: {"running": False, "paused": False}},
                "no_channels_to_stop",
            ),
            ("remote_restart_all", {}, {}, "no_channels_available"),
        )

        async def run():
            for index, (callback_data, managers, states, message_key) in enumerate(scenarios):
                query = SimpleNamespace(
                    data=callback_data,
                    message=SimpleNamespace(
                        chat=SimpleNamespace(id=9001),
                        id=81 + index,
                    ),
                    answer=AsyncMock(),
                )
                fake_ctrl = SimpleNamespace(
                    playlist_managers=managers,
                    states=states,
                    start=AsyncMock(),
                    stop=AsyncMock(),
                    pause=AsyncMock(),
                    resume=AsyncMock(),
                    restart=AsyncMock(),
                )
                with (
                    patch.object(status_mod, "controller", fake_ctrl),
                    patch.object(status_mod, "_dashboard_for_key", return_value=(object(), object())),
                    patch.object(status_mod, "safe_edit", new=AsyncMock()),
                ):
                    await status_mod.control_callback.__wrapped__(SimpleNamespace(), query)

                query.answer.assert_awaited_once_with(
                    status_mod.UI_MESSAGES[message_key],
                    show_alert=True,
                )
                for action in (fake_ctrl.start, fake_ctrl.stop, fake_ctrl.pause, fake_ctrl.resume, fake_ctrl.restart):
                    action.assert_not_awaited()

        asyncio.run(run())

    def test_bulk_restart_and_stop_require_confirmation(self):
        cid = -100999
        message = SimpleNamespace(chat=SimpleNamespace(id=9001), id=81)
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            states={cid: {"running": True, "paused": False, "paused_idle": False}},
            restart=AsyncMock(),
            stop=AsyncMock(),
        )

        async def run():
            for callback_data, expected_label in (
                ("remote_restart_all", "Restart Running"),
                ("remote_stop_all", "Stop All"),
            ):
                query = SimpleNamespace(
                    data=callback_data,
                    message=message,
                    answer=AsyncMock(),
                )
                with (
                    patch.object(status_mod, "controller", fake_ctrl),
                    patch.object(status_mod, "safe_edit", new=AsyncMock()) as mock_edit,
                ):
                    await status_mod.control_callback.__wrapped__(SimpleNamespace(), query)

                query.answer.assert_awaited_once_with()
                rich = mock_edit.await_args.args[1]
                self.assertIn(expected_label, str(rich))
                fake_ctrl.restart.assert_not_awaited()
                fake_ctrl.stop.assert_not_awaited()

        asyncio.run(run())

    def test_playlist_callback_refreshes_list_when_channel_was_removed(self):
        from tgstream.handlers import playlist as playlist_mod

        message = SimpleNamespace(chat=SimpleNamespace(id=9001), id=78)
        query = SimpleNamespace(
            data="ppl|open|-100999",
            message=message,
            answer=AsyncMock(),
        )
        list_text = object()
        list_markup = object()

        async def run():
            with (
                patch.object(playlist_mod, "_pm", return_value=None),
                patch.object(playlist_mod, "_list_text", return_value=list_text),
                patch.object(playlist_mod, "_channel_list_keyboard", return_value=list_markup),
                patch.object(playlist_mod, "_cancel_panel_auto"),
                patch.object(playlist_mod, "_invalidate_panel_view"),
                patch.object(playlist_mod, "_safe_edit", new=AsyncMock()) as mock_edit,
            ):
                await playlist_mod.playlist_panel_callback.__wrapped__(SimpleNamespace(), query)

            query.answer.assert_awaited_once_with(
                playlist_mod.UI_MESSAGES["channel_unavailable"],
                show_alert=True,
            )
            mock_edit.assert_awaited_once_with(
                message,
                list_text,
                reply_markup=list_markup,
            )

        asyncio.run(run())

    def test_jump_picker_builds_paginated_buttons_and_timeout(self):
        self.assertGreaterEqual(status_mod.JUMP_TIMEOUT, 120)
        cid = -100777
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=15, current_idx=1)

        with patch.object(status_mod, "controller", fake_ctrl):
            rich, markup = status_mod._build_jump_picker(cid, page=0, remaining=120)
            self.assertIsInstance(rich, types.InputRichMessage)
            flat_btns = [b for row in markup.inline_keyboard for b in row]
            cb_data = [b.callback_data for b in flat_btns]
            self.assertIn(f"remote_jump_sel:{cid}:{playlist[0]}:0", cb_data)
            self.assertIn(f"remote_jump_sel:{cid}:{playlist[11]}:0", cb_data)
            self.assertIn(f"remote_jump_page:{cid}:1", cb_data)
            self.assertIn(f"remote_jump_cancel:{cid}", cb_data)
            cur_btn = next(b for b in flat_btns if b.callback_data == f"remote_jump_sel:{cid}:{playlist[1]}:0")
            self.assertTrue(cur_btn.text.startswith("▶ "))

            _, markup2 = status_mod._build_jump_picker(cid, page=1, remaining=120)
            cb2 = [b.callback_data for row in markup2.inline_keyboard for b in row]
            self.assertIn(f"remote_jump_sel:{cid}:{playlist[12]}:1", cb2)
            self.assertIn(f"remote_jump_page:{cid}:0", cb2)

    def test_fetch_preview_with_cover_and_play_flow(self):
        cid = -100777
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=15, current_idx=0)
        target_mid = playlist[5]

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            tf.write(b"\xff\xd8\xff\xe0FAKE_JPEG")
            sample_jpg = tf.name

        class _FakeBotClient:
            def __init__(self):
                self.handlers = []

            def add_handler(self, h, group=0):
                self.handlers.append((h, group))

            def remove_handler(self, h, group=0):
                self.handlers = [(hh, gg) for (hh, gg) in self.handlers if hh is not h]

            async def get_messages(self, _cid, mid):
                if mid != target_mid:
                    return None
                return SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(
                        file_name="Awesome.Episode.S01E06.mkv",
                        file_size=52428800,
                        duration=1420,
                        width=1920,
                        height=1080,
                        mime_type="video/x-matroska",
                        thumbs=[SimpleNamespace(file_id="thumb_id_1")],
                    ),
                    document=None,
                    photo=None,
                    audio=None,
                    voice=None,
                    video_note=None,
                    sticker=None,
                    animation=None,
                    caption="Episode 6 Description",
                )

            async def download_media(self, _fid, file_name):
                with open(file_name, "wb") as out:
                    out.write(b"\xff\xd8\xff\xe0COVER_BYTES")
                return file_name

        fake_client = _FakeBotClient()
        edited = []

        async def _fake_edit(_msg, content, reply_markup=object):
            edited.append((content, reply_markup))

        fake_query = SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=9001), id=55),
            from_user=SimpleNamespace(id=7001, is_bot=False),
        )

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "safe_edit", AsyncMock(side_effect=_fake_edit)),
            ):
                await status_mod.handle_jump(fake_client, fake_query, cid)
                key = (9001, 55)
                self.assertIn(key, status_mod.jump_sessions)
                initial_exp = status_mod.jump_sessions[key]["expires_at"]

                # Paging does NOT reset the single overall timeout
                await status_mod.handle_jump_page(fake_client, fake_query, cid, 1)
                self.assertEqual(status_mod.jump_sessions[key]["expires_at"], initial_exp)

                # Select message ID -> loads cover & video details + Play It button (timeout still unchanged)
                await status_mod.handle_jump_select(fake_client, fake_query, cid, target_mid, 0)
                self.assertEqual(status_mod.jump_sessions[key]["expires_at"], initial_exp)
                self.assertIsNotNone(status_mod.jump_sessions[key].get("preview_meta"))
                preview_rich, preview_markup = edited[-1]
                self.assertIsInstance(preview_rich, types.InputRichMessage)
                self.assertTrue(any(isinstance(b, types.InputRichBlockPhoto) for b in preview_rich.blocks))
                tables = [b for b in preview_rich.blocks if isinstance(b, types.InputRichBlockTable)]
                rendered = str([c.text for r in tables[0].rows for c in r])
                self.assertIn("Awesome.Episode.S01E06.mkv", rendered)
                self.assertIn("50.0 MB", rendered)
                self.assertIn("23:40", rendered)
                self.assertIn("1920×1080", rendered)
                play_cbs = [b.callback_data for row in preview_markup.inline_keyboard for b in row]
                self.assertIn(f"remote_jump_play:{cid}:{target_mid}", play_cbs)
                preview_copies = [
                    b.copy_text.text
                    for row in preview_markup.inline_keyboard
                    for b in row
                    if b.copy_text is not None
                ]
                self.assertIn(str(cid), preview_copies)
                self.assertIn(str(target_mid), preview_copies)

                # Click Play It -> calls play_now & cleans up jump session
                await status_mod.handle_jump_play(fake_client, fake_query, cid, target_mid)
                self.assertNotIn(key, status_mod.jump_sessions)
                self.assertEqual(fake_ctrl.played, [(cid, target_mid)])

                # Simulate overall timeout expiration -> cleans up session & restores channel control page
                await status_mod.handle_jump(fake_client, fake_query, cid)
                self.assertIn(key, status_mod.jump_sessions)
                status_mod.jump_sessions[key]["expires_at"] = 0
                await status_mod.jump_sessions[key]["watch_task"]
                self.assertNotIn(key, status_mod.jump_sessions)
                self.assertEqual(fake_client.handlers, [])

        try:
            asyncio.run(run())
        finally:
            if os.path.exists(sample_jpg):
                os.unlink(sample_jpg)

    def test_video_cover_helpers_prefer_cover_over_thumbs(self):
        from tgstream.utils.pro import get_video_cover, message_has_thumb, get_thumb_download_target

        cover_obj = SimpleNamespace(file_id="custom_cover_fid")
        thumb_obj = SimpleNamespace(file_id="fallback_thumb_fid")
        msg_with_cover = SimpleNamespace(
            video=SimpleNamespace(cover=cover_obj, thumbs=[thumb_obj]),
            document=None,
        )
        msg_thumb_only = SimpleNamespace(
            video=SimpleNamespace(cover=None, thumbs=[thumb_obj]),
            document=None,
        )
        msg_empty = SimpleNamespace(video=None, document=None)

        self.assertIs(get_video_cover(msg_with_cover), cover_obj)
        self.assertTrue(message_has_thumb(msg_with_cover))
        self.assertIs(get_thumb_download_target(msg_with_cover), cover_obj)

        self.assertIsNone(get_video_cover(msg_thumb_only))
        self.assertTrue(message_has_thumb(msg_thumb_only))
        self.assertIs(get_thumb_download_target(msg_thumb_only), thumb_obj)

        self.assertFalse(message_has_thumb(msg_empty))
        self.assertIsNone(get_thumb_download_target(msg_empty))

        downloaded = []

        class _FakeDlClient:
            async def get_messages(self, _cid, _mid):
                return SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(
                        file_name="WithCover.mp4",
                        file_size=1024,
                        duration=60,
                        width=1280,
                        height=720,
                        mime_type="video/mp4",
                        cover=cover_obj,
                        thumbs=[thumb_obj],
                    ),
                    document=None,
                    photo=None,
                    caption="",
                )

            async def download_media(self, fid, file_name):
                downloaded.append(fid)
                with open(file_name, "wb") as f:
                    f.write(b"\xff\xd8\xff\xe0COVER")
                return file_name

        meta = asyncio.run(status_mod._fetch_video_preview(_FakeDlClient(), -100777, 100))
        try:
            self.assertEqual(downloaded, ["custom_cover_fid"])
            self.assertTrue(meta["thumb_path"] and os.path.isfile(meta["thumb_path"]))
        finally:
            if meta.get("thumb_path") and os.path.exists(meta["thumb_path"]):
                os.unlink(meta["thumb_path"])

    def test_document_video_jump_preview_extracts_cover_at_five_seconds(self):
        cid = -100777
        msg_id = 101
        document = SimpleNamespace(
            file_name="Document.mp4",
            file_size=1024,
            duration=30,
            mime_type="video/mp4",
            thumbs=None,
        )
        message = SimpleNamespace(
            empty=False,
            document=document,
            video=None,
            photo=None,
            caption="",
        )

        class _FakeClient:
            async def get_messages(self, _cid, _msg_id):
                return message

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as cover:
            cover_path = cover.name
        try:
            with patch.object(
                status_mod,
                "extract_seek_preview",
                new=AsyncMock(return_value=cover_path),
            ) as extract_preview:
                meta = asyncio.run(status_mod._fetch_video_preview(_FakeClient(), cid, msg_id))

            self.assertEqual(meta["thumb_path"], cover_path)
            self.assertEqual(extract_preview.await_args.kwargs["seek_seconds"], 5.0)
            self.assertTrue(extract_preview.await_args.kwargs["exact_seek"])
        finally:
            status_mod._unlink_quiet(cover_path)

    def test_document_video_status_cover_extracts_at_five_seconds(self):
        cid = -100777
        msg_id = 102
        document = SimpleNamespace(mime_type="video/mp4", thumbs=None)
        message = SimpleNamespace(empty=False, document=document, video=None, photo=None)

        class _FakeClient:
            async def get_messages(self, _cid, _msg_id):
                return message

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as cover:
            cover.write(b"generated cover")
            cover_path = cover.name

        try:
            with patch.object(
                status_mod,
                "extract_seek_preview",
                new=AsyncMock(return_value=cover_path),
            ) as extract_preview:
                cached_cover = asyncio.run(
                    status_mod._ensure_channel_cover(_FakeClient(), cid, msg_id)
                )

            self.assertEqual(cached_cover, cover_path)
            self.assertEqual(status_mod.remote_cover_cache[(cid, msg_id)], cover_path)
            self.assertEqual(extract_preview.await_args.kwargs["seek_seconds"], 5.0)
            self.assertTrue(extract_preview.await_args.kwargs["exact_seek"])
        finally:
            status_mod._unlink_quiet(cover_path)
            status_mod.remote_cover_cache.pop((cid, msg_id), None)

    def test_admin_browser_message_preview_and_in_memory_thumb(self):
        import http.cookiejar
        import io
        import json
        import threading
        import time
        import urllib.error
        import urllib.request
        import uvicorn

        from tgstream import controller
        from tgstream.config import Telegram
        from tgstream.helpers import admin_web, web_server

        cid = -100777
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=5, current_idx=0)
        target_mid = playlist[2]
        cover_obj = SimpleNamespace(file_id="web_cover_fid")

        class _FakeBot:
            async def get_messages(self, _cid, _mid):
                return SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(
                        file_name="BrowserMovie.mkv",
                        file_size=104857600,
                        duration=3661,
                        width=1920,
                        height=1080,
                        mime_type="video/x-matroska",
                        cover=cover_obj,
                        thumbs=[SimpleNamespace(file_id="thumb_low")],
                    ),
                    document=None,
                    photo=None,
                    caption="Browser Preview Test",
                )

            async def download_media(self, fid, in_memory=False):
                self.assert_fid = fid
                self.assert_in_mem = in_memory
                return io.BytesIO(b"\xff\xd8\xff\xe0MEM_THUMB")

        fake_bot = _FakeBot()
        orig_bot = admin_web.ClientManager.bot
        orig_pms = controller.playlist_managers
        orig_pls = controller.playlist_players
        controller.playlist_managers = fake_ctrl.playlist_managers
        controller.playlist_players = fake_ctrl.playlist_players
        admin_web.ClientManager.bot = fake_bot

        cfg = uvicorn.Config(web_server.app, host="127.0.0.1", port=8897, log_level="warning")
        srv = web_server._NoSignalServer(cfg)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)

        base = "http://127.0.0.1:8897"
        try:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(f"{base}/api/admin/channel/{cid}/message/{target_mid}/preview")
            self.assertEqual(ctx.exception.code, 401)

            login_req = urllib.request.Request(
                base + "/api/admin/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
            )
            with opener.open(login_req) as r:
                self.assertEqual(r.status, 200)

            with opener.open(f"{base}/api/admin/channel/{cid}/message/{target_mid}/preview") as r:
                pdata = json.loads(r.read().decode("utf-8"))
                self.assertTrue(pdata["found"])
                self.assertEqual(pdata["file_name"], "BrowserMovie.mkv")
                self.assertEqual(pdata["file_size"], 104857600)
                self.assertEqual(pdata["duration"], 3661)
                self.assertEqual(pdata["width"], 1920)
                self.assertTrue(pdata["has_thumb"])
                self.assertEqual(pdata["thumb_url"], f"/api/v1/admin/channel/{cid}/message/{target_mid}/thumb")

            with opener.open(f"{base}/api/admin/channel/{cid}/message/{target_mid}/thumb") as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers.get("Content-Type"), "image/jpeg")
                self.assertEqual(r.read(), b"\xff\xd8\xff\xe0MEM_THUMB")
                self.assertEqual(fake_bot.assert_fid, "web_cover_fid")
                self.assertTrue(fake_bot.assert_in_mem)
        finally:
            srv.should_exit = True
            t.join(timeout=5)
            admin_web.ClientManager.bot = orig_bot
            controller.playlist_managers = orig_pms
            controller.playlist_players = orig_pls

    def test_large_playlist_jump_ranges_fast_skip_and_typed_shortcuts(self):
        cid = -100888
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=1000, current_idx=499)

        with patch.object(status_mod, "controller", fake_ctrl):
            rich, markup = status_mod._build_jump_picker(cid, page=41, remaining=120)
            self.assertIsInstance(rich, types.InputRichMessage)
            flat = [b for row in markup.inline_keyboard for b in row]
            cbs = [b.callback_data for b in flat]
            self.assertIn(f"remote_jump_page:{cid}:40", cbs)   # Prev
            self.assertIn(f"remote_jump_page:{cid}:42", cbs)   # Next
            self.assertNotIn(f"remote_jump_page:{cid}:31", cbs)
            self.assertNotIn(f"remote_jump_page:{cid}:51", cbs)
            self.assertNotIn(f"remote_jump_page:{cid}:0", cbs)
            self.assertNotIn(f"remote_jump_page:{cid}:83", cbs)
            mid_btn = next(b for b in flat if "42/84" in b.text)
            self.assertEqual(mid_btn.callback_data, f"remote_jump_ranges:{cid}:0:1000")
            self.assertFalse(any("Ranges" in b.text for b in flat))

            r_rich, r_markup = status_mod._build_jump_ranges(cid, 0, 1000, remaining=120, page=41)
            self.assertIsInstance(r_rich, types.InputRichMessage)
            r_cbs = [b.callback_data for row in r_markup.inline_keyboard for b in row]
            # 10 chunks of 100 <= 144 -> direct page links!
            self.assertIn(f"remote_jump_page:{cid}:0", r_cbs)
            self.assertIn(f"remote_jump_page:{cid}:{400 // status_mod.JUMP_PER_PAGE}", r_cbs)

        # Very large playlist (3000 tracks) drills down via sub-ranges
        fake_big, _ = self._make_fake_ctrl(cid=cid, total=3000, current_idx=0)
        with patch.object(status_mod, "controller", fake_big):
            _, big_markup = status_mod._build_jump_ranges(cid, 0, 3000, remaining=120, page=0)
            big_cbs = [b.callback_data for row in big_markup.inline_keyboard for b in row]
            self.assertIn(f"remote_jump_ranges:{cid}:300:600", big_cbs)

        # Typed "p 45" & "#500" shortcuts
        class _FakeClient:
            def __init__(self):
                self.handlers = []

            def add_handler(self, h, group=0):
                self.handlers.append((h, group))

            def remove_handler(self, h, group=0):
                self.handlers = [(hh, gg) for (hh, gg) in self.handlers if hh is not h]

            async def get_messages(self, _cid, mid):
                return SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(
                        file_name=f"Track_{mid}.mp4",
                        file_size=1024,
                        duration=60,
                        width=1280,
                        height=720,
                        mime_type="video/mp4",
                        thumbs=None,
                    ),
                    document=None,
                    photo=None,
                    caption="",
                )

        fake_client = _FakeClient()
        edited = []

        async def _fake_edit(_msg, content, reply_markup=object):
            edited.append((content, reply_markup))

        fake_query = SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=9002), id=77),
            from_user=SimpleNamespace(id=7002, is_bot=False),
        )

        class _FakeMsg:
            def __init__(self, text):
                self.text = text
                self.chat = SimpleNamespace(id=9002)
                self.from_user = SimpleNamespace(id=7002, is_bot=False)
                self.sender_chat = None
                self.stopped = False

            def stop_propagation(self):
                self.stopped = True

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "safe_edit", AsyncMock(side_effect=_fake_edit)),
            ):
                await status_mod.handle_jump(fake_client, fake_query, cid)
                key = (9002, 77)
                handler = fake_client.handlers[0][0]
                m_page = _FakeMsg("p 45")
                await handler.callback(fake_client, m_page)
                self.assertTrue(m_page.stopped)
                self.assertEqual(status_mod.jump_sessions[key]["page"], 44)
                self.assertEqual(status_mod.jump_sessions[key]["view"], "picker")

                m_idx = _FakeMsg("#500")
                await handler.callback(fake_client, m_idx)
                self.assertTrue(m_idx.stopped)
                self.assertEqual(status_mod.jump_sessions[key]["selected_id"], playlist[499])
                self.assertEqual(status_mod.jump_sessions[key]["view"], "preview")

                await status_mod.handle_jump_ranges(fake_client, fake_query, cid, 0, 1000)
                self.assertEqual(status_mod.jump_sessions[key]["view"], "ranges")
                status_mod._cleanup_jump_session(key)

        asyncio.run(run())

    def test_admin_playlist_items_ranges_and_index_search(self):
        import http.cookiejar
        import json
        import threading
        import time
        import urllib.request
        import uvicorn

        from tgstream import controller
        from tgstream.config import Telegram
        from tgstream.helpers import web_server

        cid = -100999
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=1000, current_idx=0)
        fake_pm = fake_ctrl.playlist_managers[cid]
        fake_pm.play_next_queue = [playlist[1]]
        fake_pm.unqueue_next = lambda msg_id: (
            fake_pm.play_next_queue.remove(msg_id) is None
            if msg_id in fake_pm.play_next_queue
            else False
        )
        fake_pm.running = False
        fake_pm._paused = False
        orig_pms = controller.playlist_managers
        orig_pls = controller.playlist_players
        controller.playlist_managers = fake_ctrl.playlist_managers
        controller.playlist_players = fake_ctrl.playlist_players

        cfg = uvicorn.Config(web_server.app, host="127.0.0.1", port=8898, log_level="warning")
        srv = web_server._NoSignalServer(cfg)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)

        base = "http://127.0.0.1:8898"
        try:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            login_req = urllib.request.Request(
                base + "/api/admin/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
            )
            with opener.open(login_req):
                pass

            with patch.object(controller, "status", fake_ctrl.status):
                with opener.open(f"{base}/api/admin/overview") as r:
                    ov = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(ov["channels"]), 1)
                    self.assertEqual(ov["channels"][0]["logo_url"], f"/api/channel/{cid}/logo")
                    st = ov["channels"][0]["stream"]
                    self.assertEqual(st["msg_id"], playlist[0])
                    self.assertEqual(st["thumb_url"], f"/api/v1/admin/channel/{cid}/message/{playlist[0]}/thumb")

                with opener.open(f"{base}/api/streams") as r:
                    st_ov = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(st_ov["channels"][0]["logo_url"], f"/api/v1/channel/{cid}/logo")

            from tgstream.helpers.tgstream_client import ClientManager
            ClientManager.channel_logos.clear()
            logo_bytes = b"\xff\xd8\xff\xe0LOGO_JPEG"
            with patch.object(ClientManager, "get_channel_logo_bytes", AsyncMock(return_value=logo_bytes)):
                with opener.open(f"{base}/api/channel/{cid}/logo") as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.read(), logo_bytes)

            with opener.open(f"{base}/api/admin/channel/{cid}/playlist/items?offset=0&limit=48") as r:
                d1 = json.loads(r.read().decode("utf-8"))
                self.assertEqual(d1["total"], 1000)
                self.assertEqual(d1["full_total"], 1000)
                self.assertEqual(len(d1["items"]), 48)
                self.assertFalse(d1["items"][0]["is_queued"])
                self.assertTrue(d1["items"][1]["is_queued"])
                self.assertGreater(len(d1["ranges"]), 5)
                self.assertEqual(d1["ranges"][0]["offset"], 0)
                self.assertEqual(d1["ranges"][1]["offset"] % 48, 0)

            with opener.open(f"{base}/api/admin/channel/{cid}/playlist/items?offset=0&limit=48&q=%23500") as r:
                d2 = json.loads(r.read().decode("utf-8"))
                self.assertEqual(d2["total"], 1)
                self.assertEqual(d2["items"][0]["index"], 500)
                self.assertEqual(d2["items"][0]["msg_id"], playlist[499])

            unqueue_req = urllib.request.Request(
                f"{base}/api/admin/channel/{cid}/queue-next/{playlist[1]}",
                method="DELETE",
            )
            with patch("tgstream.helpers.admin_web._build_overview", return_value={}):
                with opener.open(unqueue_req) as r:
                    unqueued = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(unqueued["removed"])

            with opener.open(f"{base}/api/admin/channel/{cid}/playlist/items?offset=0&limit=48") as r:
                after_unqueue = json.loads(r.read().decode("utf-8"))
                self.assertFalse(after_unqueue["items"][1]["is_queued"])

        finally:
            srv.should_exit = True
            t.join(timeout=5)
            controller.playlist_managers = orig_pms
            controller.playlist_players = orig_pls


    def test_telegram_control_channel_page_includes_cover_in_details_and_caches_fid(self):
        cid = -100777
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=5, current_idx=0)
        cur_mid = playlist[0]
        dl_calls = []

        class _FakeClient:
            async def get_messages(self, _cid, mid):
                if mid != cur_mid:
                    return None
                return SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(thumbs=[SimpleNamespace(file_id="thumb_fid_ctrl")]),
                    document=None,
                    photo=None,
                )

            async def download_media(self, fid, file_name):
                dl_calls.append(fid)
                await asyncio.sleep(0.02)
                with open(file_name, "wb") as out:
                    out.write(b"\xff\xd8\xff\xe0CTRL_COVER")
                return file_name

        edited = []

        async def _fake_edit(_msg, content, reply_markup=object):
            edited.append((content, reply_markup))
            details_blocks = [b for b in content.blocks if isinstance(b, types.InputRichBlockDetails)]
            nested_photo = details_blocks and details_blocks[0].blocks and isinstance(
                details_blocks[0].blocks[0], types.InputRichBlockPhoto
            )
            if nested_photo:
                return SimpleNamespace(
                    rich_text=SimpleNamespace(
                        blocks=[
                            SimpleNamespace(
                                blocks=[SimpleNamespace(photo=SimpleNamespace(file_id="cached_tg_photo_fid"))]
                            )
                        ]
                    )
                )
            return None

        fake_client = _FakeClient()
        fake_msg = SimpleNamespace(chat=SimpleNamespace(id=9001), id=88)
        panel_key = (9001, 88)

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "safe_edit", AsyncMock(side_effect=_fake_edit)),
            ):
                # 1. Immediate render happens BEFORE cover download finishes
                await status_mod._edit_channel_page(fake_client, fake_msg, cid, auto=False)
                self.assertEqual(len(edited), 1)
                self.assertEqual(len(dl_calls), 0)
                initial_details = [b for b in edited[0][0].blocks if isinstance(b, types.InputRichBlockDetails)]
                self.assertEqual(len(initial_details), 1)
                self.assertFalse(initial_details[0].is_open)

                # 2. Background cover task completes and updates the message with cover photo & caches file_id
                bg_task = status_mod.remote_cover_tasks.get(panel_key)
                self.assertIsNotNone(bg_task)
                await bg_task

                self.assertEqual(len(dl_calls), 1)
                self.assertEqual(status_mod.remote_cover_cache.get((cid, cur_mid)), "cached_tg_photo_fid")
                self.assertEqual(len(edited), 2)

                bg_rich, _ = edited[-1]
                details = [b for b in bg_rich.blocks if isinstance(b, types.InputRichBlockDetails)]
                self.assertEqual(len(details), 1)
                self.assertFalse(details[0].is_open)
                self.assertTrue(isinstance(details[0].blocks[0], types.InputRichBlockPhoto))

                # 3. Subsequent refresh reuses cached file_id immediately without background fetch
                await status_mod._edit_channel_page(fake_client, fake_msg, cid, auto=True)
                self.assertNotIn(panel_key, status_mod.remote_cover_tasks)
                self.assertEqual(len(dl_calls), 1)
                second_rich, _ = edited[-1]
                details2 = [b for b in second_rich.blocks if isinstance(b, types.InputRichBlockDetails)]
                self.assertFalse(details2[0].is_open)
                self.assertEqual(details2[0].blocks[0].photo, "cached_tg_photo_fid")

                # 4. Next track updates cover immediately via player current_id even if stream.msg_id lags behind
                next_mid = playlist[1]

                class _LaggyNextCtrl:
                    def __init__(self):
                        self.playlist_managers = fake_ctrl.playlist_managers
                        self.playlist_players = fake_ctrl.playlist_players
                        self.last_client = fake_ctrl.last_client
                        self.stale_stream_mid = cur_mid

                    def next_video(self, target_cid):
                        self.playlist_players[target_cid].next()

                    def previous_video(self, target_cid):
                        self.playlist_players[target_cid].previous()

                    def status(self, target_cid):
                        return {
                            "controller": {"running": True, "paused": False, "client_index": 2},
                            "stream": {"running": True, "msg_id": self.stale_stream_mid, "file_name": "Old.mkv"},
                            "playback": {"duration_sec": 120.0, "elapsed_sec": 20.0, "remaining_sec": 100.0, "ends_at_ts": None},
                            "playlist": {"channel_name": "Movies HD", "state": "idle", "next_scan_in": 60},
                            "player": self.playlist_players[target_cid].status(),
                        }

                laggy_ctrl = _LaggyNextCtrl()

                class _NextClient:
                    async def get_messages(self, _cid, mid):
                        return SimpleNamespace(
                            empty=False,
                            video=SimpleNamespace(thumbs=[SimpleNamespace(file_id=f"thumb_fid_{mid}")]),
                            document=None,
                            photo=None,
                        )

                    async def download_media(self, fid, file_name):
                        dl_calls.append(fid)
                        with open(file_name, "wb") as out:
                            out.write(b"\xff\xd8\xff\xe0NEXT_COVER")
                        return file_name

                with (
                    patch.object(status_mod, "controller", laggy_ctrl),
                    patch.object(status_mod, "safe_edit", AsyncMock(side_effect=_fake_edit)),
                ):
                    q_next = SimpleNamespace(
                        data=f"remote_next:{cid}",
                        message=fake_msg,
                        answer=AsyncMock(),
                    )
                    await status_mod.control_callback.__wrapped__(_NextClient(), q_next)
                    self.assertIn(panel_key, status_mod.remote_cover_tasks)
                    await status_mod.remote_cover_tasks[panel_key]
                    self.assertIn(f"thumb_fid_{next_mid}", dl_calls)
                    self.assertEqual(status_mod.remote_cover_cache.get((cid, next_mid)), "cached_tg_photo_fid")

                    # Prev returns cleanly to cached Track 0 cover immediately
                    q_prev = SimpleNamespace(
                        data=f"remote_prev:{cid}",
                        message=fake_msg,
                        answer=AsyncMock(),
                    )
                    await status_mod.control_callback.__wrapped__(_NextClient(), q_prev)
                    self.assertNotIn(panel_key, status_mod.remote_cover_tasks)
                    prev_rich, _ = edited[-1]
                    prev_details = [b for b in prev_rich.blocks if isinstance(b, types.InputRichBlockDetails)]
                    self.assertEqual(prev_details[0].blocks[0].photo, "cached_tg_photo_fid")

        asyncio.run(run())

    def test_telegram_status_page_includes_collapsed_cover_in_background(self):
        cid = -100777
        fake_ctrl, playlist = self._make_fake_ctrl(cid=cid, total=5, current_idx=0)
        cur_mid = playlist[0]
        dl_calls = []

        class _FakeClient:
            async def get_messages(self, _cid, mid):
                if mid != cur_mid:
                    return None
                return SimpleNamespace(
                    empty=False,
                    video=SimpleNamespace(thumbs=[SimpleNamespace(file_id="thumb_fid_status")]),
                    document=None,
                    photo=None,
                )

            async def download_media(self, fid, file_name):
                dl_calls.append(fid)
                await asyncio.sleep(0.02)
                with open(file_name, "wb") as out:
                    out.write(b"\xff\xd8\xff\xe0STATUS_COVER")
                return file_name

        sent_msg = SimpleNamespace(chat=SimpleNamespace(id=9002), id=99)
        events = []

        async def _fake_reply(_msg, content, reply_markup=None):
            events.append(("reply", content, reply_markup))
            return sent_msg

        async def _fake_edit(_msg, content, reply_markup=object):
            events.append(("edit", content, reply_markup))
            details_blocks = [b for b in content.blocks if isinstance(b, types.InputRichBlockDetails)]
            if details_blocks and details_blocks[0].blocks and isinstance(
                details_blocks[0].blocks[0], types.InputRichBlockPhoto
            ):
                return SimpleNamespace(
                    rich_text=SimpleNamespace(
                        blocks=[
                            SimpleNamespace(
                                blocks=[SimpleNamespace(photo=SimpleNamespace(file_id="cached_status_fid"))]
                            )
                        ]
                    )
                )
            return None

        fake_client = _FakeClient()
        req_msg = SimpleNamespace(chat=SimpleNamespace(id=9002), id=98)
        status_key = (9002, 99)

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", AsyncMock(side_effect=_fake_reply)),
                patch.object(status_mod, "safe_edit", AsyncMock(side_effect=_fake_edit)),
            ):
                # 1. /status replies immediately without waiting for thumbnail download, collapsed
                await status_mod.status_cmd.__wrapped__(fake_client, req_msg)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0][0], "reply")
                self.assertEqual(len(dl_calls), 0)
                init_details = [b for b in events[0][1].blocks if isinstance(b, types.InputRichBlockDetails)]
                self.assertEqual(len(init_details), 1)
                self.assertFalse(init_details[0].is_open)

                # 2. Background cover task fetches thumb, edits /status keeping is_open=False, and caches file_id
                bg_task = status_mod.remote_cover_tasks.get(status_key)
                self.assertIsNotNone(bg_task)
                await bg_task

                self.assertEqual(len(dl_calls), 1)
                self.assertEqual(status_mod.remote_cover_cache.get((cid, cur_mid)), "cached_status_fid")
                self.assertEqual(len(events), 2)
                self.assertEqual(events[1][0], "edit")
                bg_details = [b for b in events[1][1].blocks if isinstance(b, types.InputRichBlockDetails)]
                self.assertEqual(len(bg_details), 1)
                self.assertFalse(bg_details[0].is_open)
                self.assertTrue(isinstance(bg_details[0].blocks[0], types.InputRichBlockPhoto))

                # 3. Refresh reuses cached file_id immediately and still keeps breakdown closed (is_open=False)
                q_ref = SimpleNamespace(data="status_refresh", message=sent_msg, answer=AsyncMock())
                await status_mod.status_callback.__wrapped__(fake_client, q_ref)
                self.assertNotIn(status_key, status_mod.remote_cover_tasks)
                self.assertEqual(len(dl_calls), 1)
                ref_details = [b for b in events[-1][1].blocks if isinstance(b, types.InputRichBlockDetails)]
                self.assertFalse(ref_details[0].is_open)
                self.assertEqual(ref_details[0].blocks[0].photo, "cached_status_fid")

        asyncio.run(run())

    def test_telegram_panel_shows_channel_logo_when_present_and_caches(self):
        import io
        from tgstream import controller
        from tgstream.handlers import playlist as ppl_mod
        from tgstream.helpers.tgstream_client import ClientManager

        cid_logo = -100501
        cid_nologo = -100502
        fake_pm_logo = SimpleNamespace(
            running=True,
            _paused=False,
            status=lambda: {
                "channel_name": "Logo Channel",
                "state": "idle",
                "playlist_size": 12,
                "latest_id": 120,
                "check_interval": 3600,
                "next_scan_in": 600,
                "batch_size": 200,
            },
        )
        fake_pm_nologo = SimpleNamespace(
            running=False,
            _paused=False,
            status=lambda: {
                "channel_name": "No Logo Channel",
                "state": "stopped",
                "playlist_size": 3,
                "latest_id": 30,
                "check_interval": 3600,
                "next_scan_in": None,
                "batch_size": 200,
            },
        )

        orig_pms = controller.playlist_managers
        controller.playlist_managers = {cid_logo: fake_pm_logo, cid_nologo: fake_pm_nologo}
        ppl_mod.panel_logo_cache.clear()
        ppl_mod.panel_view_state.clear()
        ClientManager.channel_logos.clear()

        dl_calls = []

        class _FakeClient:
            async def get_chat(self, target_cid):
                if int(target_cid) == cid_logo:
                    return SimpleNamespace(
                        photo=SimpleNamespace(big_file_id="big_logo_fid", big_photo_unique_id="u_logo_1")
                    )
                return SimpleNamespace(photo=None)

            async def download_media(self, fid, in_memory=True):
                dl_calls.append(fid)
                return io.BytesIO(b"\xff\xd8\xff\xe0CHANNEL_LOGO")

        edited = []

        async def _fake_edit(_msg, content, reply_markup=object):
            edited.append((content, reply_markup))
            if any(isinstance(b, types.InputRichBlockPhoto) for b in content.blocks):
                return SimpleNamespace(
                    rich_text=SimpleNamespace(
                        blocks=[SimpleNamespace(photo=SimpleNamespace(file_id="cached_panel_logo_fid"))]
                    )
                )
            return None

        fake_client = _FakeClient()
        fake_msg = SimpleNamespace(chat=SimpleNamespace(id=9101), id=77)
        key = (9101, 77)

        async def run():
            with (
                patch.object(ClientManager, "bot", fake_client),
                patch.object(ppl_mod, "_safe_edit", AsyncMock(side_effect=_fake_edit)),
            ):
                # 1. Open channel WITH logo -> renders immediately, fetches logo in background, caches file_id
                cq1 = SimpleNamespace(data=f"ppl|open|{cid_logo}", message=fake_msg, answer=AsyncMock())
                await ppl_mod.playlist_panel_callback.__wrapped__(fake_client, cq1)
                self.assertEqual(len(edited), 1)
                bg_task = ppl_mod.panel_logo_tasks.get(key)
                self.assertIsNotNone(bg_task)
                await bg_task

                self.assertEqual(len(dl_calls), 1)
                self.assertEqual(ppl_mod.panel_logo_cache.get(cid_logo), "cached_panel_logo_fid")
                self.assertTrue(any(isinstance(b, types.InputRichBlockPhoto) for b in edited[-1][0].blocks))
                panel_cbs = [b.callback_data for row in edited[-1][1].inline_keyboard for b in row]
                self.assertIn(f"ppl|refresh|{cid_logo}", panel_cbs)
                self.assertIn(f"ppl|auto|{cid_logo}", panel_cbs)
                list_cbs = [b.callback_data for row in ppl_mod._channel_list_keyboard().inline_keyboard for b in row]
                self.assertIn("ppl|list_refresh|0", list_cbs)
                self.assertNotIn(f"ppl|auto|{cid_logo}", list_cbs)

                # Toggle auto-refresh ON -> adds SetInterval and updates button label, then Back cancels it
                class _TestInterval:
                    def __init__(self, interval, action, *args):
                        self.task = asyncio.get_running_loop().create_task(self._run(interval, action, *args))
                    async def _run(self, interval, action, *args):
                        try:
                            while True:
                                await asyncio.sleep(interval)
                                await action(*args)
                        except asyncio.CancelledError:
                            return
                    def cancel(self):
                        if self.task and not self.task.done():
                            self.task.cancel()

                with patch.object(ppl_mod, "SetInterval", _TestInterval):
                    cq_auto = SimpleNamespace(data=f"ppl|auto|{cid_logo}", message=fake_msg, answer=AsyncMock())
                    await ppl_mod.playlist_panel_callback.__wrapped__(fake_client, cq_auto)
                    self.assertIn(key, ppl_mod.panel_auto_intervals)
                    auto_labels = [b.text for row in edited[-1][1].inline_keyboard for b in row]
                    self.assertIn("⏱ Auto ✅", auto_labels)

                    cq_back = SimpleNamespace(data=f"ppl|back|{cid_logo}", message=fake_msg, answer=AsyncMock())
                    await ppl_mod.playlist_panel_callback.__wrapped__(fake_client, cq_back)
                    self.assertNotIn(key, ppl_mod.panel_auto_intervals)
                    await asyncio.sleep(0)

                # 2. Re-open same channel reuses cached file_id immediately
                await ppl_mod.playlist_panel_callback.__wrapped__(fake_client, cq1)
                self.assertEqual(len(dl_calls), 1)
                photos2 = [b for b in edited[-1][0].blocks if isinstance(b, types.InputRichBlockPhoto)]
                self.assertEqual(len(photos2), 1)
                self.assertEqual(photos2[0].photo, "cached_panel_logo_fid")

                # 3. Open channel WITHOUT logo -> never attaches PHOTO
                cq2 = SimpleNamespace(data=f"ppl|open|{cid_nologo}", message=fake_msg, answer=AsyncMock())
                await ppl_mod.playlist_panel_callback.__wrapped__(fake_client, cq2)
                bg2 = ppl_mod.panel_logo_tasks.get(key)
                if bg2 is not None:
                    await bg2
                self.assertEqual(ppl_mod.panel_logo_cache.get(cid_nologo), "__NONE__")
                self.assertFalse(any(isinstance(b, types.InputRichBlockPhoto) for b in edited[-1][0].blocks))

        try:
            asyncio.run(run())
        finally:
            controller.playlist_managers = orig_pms
            for iv in list(ppl_mod.panel_auto_intervals.values()):
                iv.cancel()
            ppl_mod.panel_auto_intervals.clear()
            ppl_mod.panel_logo_cache.clear()
            ppl_mod.panel_view_state.clear()
            ppl_mod.panel_logo_tasks.clear()
            ClientManager.channel_logos.clear()

    def test_seek_cmd_control_buttons_and_jump_preview_start_at(self):
        cid = -100777111
        ctrl = status_mod.controller
        orig_pms = ctrl.playlist_managers
        orig_status = ctrl.status
        orig_seek = ctrl.seek
        orig_play_now = ctrl.play_now

        seek_calls = []
        play_calls = []
        replies = []
        edits = []

        ctrl.playlist_managers = {
            cid: SimpleNamespace(
                channel_name="SeekBotCh",
                playlist=[101, 102],
                status=lambda: {"channel_name": "SeekBotCh", "state": "idle", "next_scan_in": 10},
            )
        }
        ctrl.status = lambda _cid: {
            "controller": {"running": True, "paused": False, "client_index": 0},
            "stream": {"msg_id": 101, "file_name": "Ep101.mp4", "duration": 240.0, "progress": 25.0},
            "playback": {"elapsed_sec": 60.0, "duration_sec": 240.0, "remaining_sec": 180.0},
            "playlist": {"state": "idle", "next_scan_in": 10},
            "player": {"current_index": 1, "playlist_size": 2, "current_id": 101, "next_id": 102},
        }
        ctrl.seek = lambda _cid, seconds=None, delta=None: (
            seek_calls.append((_cid, seconds, delta)) or (60.0 + float(delta) if delta is not None else float(seconds or 0.0))
        )
        ctrl.play_now = lambda _cid, mid, start_at=0.0: (play_calls.append((_cid, mid, start_at)) or True)

        async def _fake_reply(_msg, rich_msg, **_kw):
            replies.append(rich_msg)

        async def _fake_edit(_msg, rich_msg, reply_markup=None):
            edits.append((rich_msg, reply_markup))
            return True

        fake_msg = SimpleNamespace(chat=SimpleNamespace(id=5050), id=88, text="/seek 01:45")
        fake_client = SimpleNamespace()
        key = (5050, 88)

        async def run():
            with (
                patch.object(status_mod, "reply_rich", AsyncMock(side_effect=_fake_reply)),
                patch.object(status_mod, "safe_edit", AsyncMock(side_effect=_fake_edit)),
            ):
                await status_mod.seek_cmd.__wrapped__(fake_client, fake_msg)

                btn_markup = status_mod.build_channel_buttons(cid, auto=False)
                btn_cbs = [b.callback_data for row in btn_markup.inline_keyboard for b in row]
                self.assertIn(f"remote_pause:{cid}", btn_cbs)
                self.assertNotIn(f"remote_resume:{cid}", btn_cbs)
                self.assertIn(f"remote_seek:{cid}:-30", btn_cbs)
                self.assertIn(f"remote_seek:{cid}:30", btn_cbs)
                self.assertIn(f"remote_seek_prompt:{cid}", btn_cbs)

                ctrl.states[cid] = {"paused": True}
                paused_cbs = [b.callback_data for row in status_mod.build_channel_buttons(cid, auto=True).inline_keyboard for b in row]
                self.assertIn(f"remote_resume:{cid}", paused_cbs)
                self.assertNotIn(f"remote_pause:{cid}", paused_cbs)
                ctrl.states.pop(cid, None)

                cq_delta = SimpleNamespace(data=f"remote_seek:{cid}:30", message=fake_msg, answer=AsyncMock())
                await status_mod.control_callback.__wrapped__(fake_client, cq_delta)

                cq_prompt = SimpleNamespace(
                    data=f"remote_seek_prompt:{cid}",
                    message=fake_msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_mod.control_callback.__wrapped__(fake_client, cq_prompt)
                self.assertIn(key, status_mod.seek_sessions)
                self.assertGreater(status_mod._seek_remaining(status_mod.seek_sessions[key]), 0)
                rich_42, _ = status_mod._build_seek_prompt(cid, remaining=42)
                self.assertIn("⏱ 42s", str(rich_42))

                cq_abs = SimpleNamespace(data=f"remote_seek_abs:{cid}:120", message=fake_msg, answer=AsyncMock())
                await status_mod.control_callback.__wrapped__(fake_client, cq_abs)
                self.assertNotIn(key, status_mod.seek_sessions)

                cq_jump_at = SimpleNamespace(data=f"remote_jump_play:{cid}:102:180", message=fake_msg, answer=AsyncMock())
                await status_mod.control_callback.__wrapped__(fake_client, cq_jump_at)

        try:
            asyncio.run(run())
            self.assertEqual(seek_calls, [(cid, 105.0, None), (cid, None, 30.0), (cid, 120.0, None)])
            self.assertEqual(play_calls, [(cid, 102, 180.0)])
            self.assertEqual(len(replies), 1)
        finally:
            status_mod._cleanup_seek_session(key)
            ctrl.playlist_managers = orig_pms
            ctrl.status = orig_status
            ctrl.seek = orig_seek
            ctrl.play_now = orig_play_now


if __name__ == "__main__":
    unittest.main()
