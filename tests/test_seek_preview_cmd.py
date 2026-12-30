import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tgstream.handlers import status as status_handler
from tgstream.helpers import command_handlers
from tgstream.helpers.tgstream_client import ClientManager


def _collect_callbacks(markup) -> list[str]:
    callbacks = []
    if not markup or not getattr(markup, "inline_keyboard", None):
        return callbacks
    for row in markup.inline_keyboard:
        for btn in row:
            cb = getattr(btn, "callback_data", None)
            if cb:
                callbacks.append(cb)
    return callbacks


class SeekPreviewCommandTests(unittest.TestCase):
    def setUp(self):
        status_handler.seek_sessions.clear()
        status_handler.remote_intervals.clear()
        status_handler.remote_panel_state.clear()

    def tearDown(self):
        status_handler.seek_sessions.clear()
        status_handler.remote_intervals.clear()
        status_handler.remote_panel_state.clear()

    def test_control_buttons_include_seek_preview(self):
        with patch.object(status_handler, "controller") as mock_ctrl:
            mock_ctrl.states = {-1001: {"paused": False, "running": True}}
            markup = status_handler.build_channel_buttons(-1001, auto=False)
        callbacks = _collect_callbacks(markup)
        self.assertIn("remote_seek_preview:-1001", callbacks)

    def test_seekpreview_cmd_extracts_frame_and_shows_seek_button(self):
        async def run():
            status_msg = SimpleNamespace(id=50, chat=SimpleNamespace(id=10))
            message = SimpleNamespace(
                text="/seekpreview 01:30",
                chat=SimpleNamespace(id=10),
                from_user=SimpleNamespace(id=1, is_bot=False),
            )
            fake_pm = SimpleNamespace(channel_name="Movies")
            fake_status = {
                "controller": {"running": True, "paused": False},
                "stream": {"msg_id": 42, "file_name": "movie.mp4"},
                "player": {"current_id": 42},
                "playback": {"elapsed_sec": 30.0, "duration_sec": 300.0},
            }

            with (
                patch.object(status_handler, "controller") as mock_ctrl,
                patch.object(
                    status_handler,
                    "reply_rich",
                    new=AsyncMock(return_value=status_msg),
                ) as mock_reply,
                patch.object(
                    status_handler,
                    "safe_edit",
                    new=AsyncMock(),
                ) as mock_edit,
                patch.object(
                    status_handler,
                    "extract_seek_preview",
                    new=AsyncMock(return_value=Path("hls/_seek_previews/-1001_42_90.jpg")),
                ) as mock_extract,
                patch.object(status_handler, "schedule_log_alert") as mock_alert,
                patch.object(ClientManager, "multi_clients", {0: SimpleNamespace(name="w0")}),
                patch.object(ClientManager, "get_least_loaded", return_value=(0, SimpleNamespace(name="w0"))),
            ):
                mock_ctrl.playlist_managers = {-1001: fake_pm}
                mock_ctrl.status.return_value = fake_status

                await status_handler.seekpreview_cmd.__wrapped__(None, message)

                mock_reply.assert_awaited_once()
                mock_extract.assert_awaited_once()
                mock_alert.assert_called_once()
                self.assertEqual(mock_alert.call_args.args[0], "Seek Preview Created")
                self.assertEqual(mock_extract.await_args.kwargs["cid"], -1001)
                self.assertEqual(mock_extract.await_args.kwargs["msg_id"], 42)
                self.assertEqual(mock_extract.await_args.kwargs["seek_seconds"], 90.0)

                mock_edit.assert_awaited_once()
                edited_markup = mock_edit.await_args.kwargs["reply_markup"]
                callbacks = _collect_callbacks(edited_markup)
                self.assertIn("remote_seek_abs:-1001:90", callbacks)
                self.assertIn("remote_close", callbacks)

        asyncio.run(run())

    def test_control_callback_seek_preview_flow(self):
        async def run():
            fake_pm = SimpleNamespace(channel_name="Movies")
            fake_status = {
                "controller": {"running": True, "paused": False},
                "stream": {"msg_id": 42, "file_name": "movie.mp4"},
                "player": {"current_id": 42},
                "playback": {"elapsed_sec": 60.0, "duration_sec": 300.0},
            }
            msg = SimpleNamespace(id=77, chat=SimpleNamespace(id=10))
            client = SimpleNamespace(
                add_handler=MagicMock(),
                remove_handler=MagicMock(),
            )

            with (
                patch.object(status_handler, "controller") as mock_ctrl,
                patch.object(status_handler, "safe_edit", new=AsyncMock()) as mock_edit,
                patch.object(
                    status_handler,
                    "extract_seek_preview",
                    new=AsyncMock(return_value=Path("hls/_seek_previews/-1001_42_90.jpg")),
                ) as mock_extract,
                patch.object(
                    status_handler,
                    "_edit_channel_page",
                    new=AsyncMock(),
                ) as mock_channel_page,
                patch.object(ClientManager, "multi_clients", {0: SimpleNamespace(name="w0")}),
                patch.object(ClientManager, "get_least_loaded", return_value=(0, SimpleNamespace(name="w0"))),
            ):
                mock_ctrl.playlist_managers = {-1001: fake_pm}
                mock_ctrl.status.return_value = fake_status

                query_open = SimpleNamespace(
                    data="remote_seek_preview:-1001",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, query_open)
                self.assertIn((10, 77), status_handler.seek_sessions)
                self.assertEqual(status_handler.seek_sessions[(10, 77)]["mode"], "preview")
                open_callbacks = _collect_callbacks(mock_edit.await_args.kwargs["reply_markup"])
                self.assertIn("remote_seek_preview_rel:-1001:30", open_callbacks)

                query_rel = SimpleNamespace(
                    data="remote_seek_preview_rel:-1001:30",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, query_rel)
                mock_extract.assert_awaited_once()
                self.assertEqual(mock_extract.await_args.kwargs["seek_seconds"], 90.0)
                self.assertFalse(status_handler.seek_sessions[(10, 77)]["loading"])
                self.assertIsNotNone(status_handler.seek_sessions[(10, 77)]["preview_data"])
                self.assertIsNotNone(status_handler.seek_sessions[(10, 77)]["timeout_task"])
                preview_callbacks = _collect_callbacks(mock_edit.await_args.kwargs["reply_markup"])
                self.assertIn("remote_seek_abs:-1001:90", preview_callbacks)
                self.assertIn("remote_seek_preview_cancel:-1001", preview_callbacks)
                preview_copies = [
                    button.copy_text.text
                    for row in mock_edit.await_args.kwargs["reply_markup"].inline_keyboard
                    for button in row
                    if button.copy_text is not None
                ]
                self.assertIn("-1001", preview_copies)
                self.assertIn("42", preview_copies)

                query_cancel = SimpleNamespace(
                    data="remote_seek_preview_cancel:-1001",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, query_cancel)
                self.assertNotIn((10, 77), status_handler.seek_sessions)
                mock_channel_page.assert_awaited_once_with(client, msg, -1001, False)

        asyncio.run(run())

    def test_typed_preview_runs_before_stop_propagation(self):
        async def run():
            from pyrogram import StopPropagation

            fake_pm = SimpleNamespace(channel_name="Movies")
            fake_status = {
                "controller": {"running": True, "paused": False},
                "stream": {"msg_id": 42, "file_name": "movie.mp4"},
                "player": {"current_id": 42},
                "playback": {"elapsed_sec": 60.0, "duration_sec": 300.0},
            }
            msg = SimpleNamespace(id=77, chat=SimpleNamespace(id=10))
            added_handlers = []
            client = SimpleNamespace(
                add_handler=lambda h, group=0: added_handlers.append(h),
                remove_handler=MagicMock(),
            )

            with (
                patch.object(status_handler, "controller") as mock_ctrl,
                patch.object(status_handler, "safe_edit", new=AsyncMock()),
                patch.object(status_handler, "delete_message", new=AsyncMock()),
                patch.object(
                    status_handler,
                    "extract_seek_preview",
                    new=AsyncMock(return_value=Path("hls/_seek_previews/-1001_42_90.jpg")),
                ) as mock_extract,
                patch.object(status_handler, "schedule_log_alert"),
                patch.object(ClientManager, "multi_clients", {0: SimpleNamespace(name="w0")}),
                patch.object(ClientManager, "get_least_loaded", return_value=(0, SimpleNamespace(name="w0"))),
            ):
                mock_ctrl.playlist_managers = {-1001: fake_pm}
                mock_ctrl.status.return_value = fake_status

                query_open = SimpleNamespace(
                    data="remote_seek_preview:-1001",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, query_open)
                self.assertEqual(len(added_handlers), 1)
                on_typed_preview = added_handlers[0].callback

                def raise_stop():
                    raise StopPropagation

                typed_msg = SimpleNamespace(
                    text="01:30",
                    chat=SimpleNamespace(id=10),
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    stop_propagation=raise_stop,
                )
                with self.assertRaises(StopPropagation):
                    await on_typed_preview(client, typed_msg)

                mock_extract.assert_awaited_once()
                self.assertEqual(mock_extract.await_args.kwargs["seek_seconds"], 90.0)
                self.assertFalse(status_handler.seek_sessions[(10, 77)]["loading"])
                self.assertIsNotNone(status_handler.seek_sessions[(10, 77)]["preview_data"])
                self.assertIsNotNone(status_handler.seek_sessions[(10, 77)]["timeout_task"])

        asyncio.run(run())

    def test_stale_edit_guard_skips_preview_after_cancel(self):
        async def run():
            fake_pm = SimpleNamespace(channel_name="Movies")
            fake_status = {
                "controller": {"running": True, "paused": False},
                "stream": {"msg_id": 42, "file_name": "movie.mp4"},
                "player": {"current_id": 42},
                "playback": {"elapsed_sec": 60.0, "duration_sec": 300.0},
            }
            msg = SimpleNamespace(id=78, chat=SimpleNamespace(id=10))
            client = SimpleNamespace(add_handler=MagicMock(), remove_handler=MagicMock())
            gate = asyncio.Event()

            async def slow_extract(**_kwargs):
                await gate.wait()
                return Path("hls/_seek_previews/-1001_42_90.jpg")

            with (
                patch.object(status_handler, "controller") as mock_ctrl,
                patch.object(status_handler, "safe_edit", new=AsyncMock()) as mock_edit,
                patch.object(status_handler, "extract_seek_preview", side_effect=slow_extract),
                patch.object(status_handler, "_edit_channel_page", new=AsyncMock()) as mock_channel_page,
                patch.object(status_handler, "schedule_log_alert"),
                patch.object(ClientManager, "multi_clients", {0: SimpleNamespace(name="w0")}),
                patch.object(ClientManager, "get_least_loaded", return_value=(0, SimpleNamespace(name="w0"))),
            ):
                mock_ctrl.playlist_managers = {-1001: fake_pm}
                mock_ctrl.status.return_value = fake_status

                q_open = SimpleNamespace(
                    data="remote_seek_preview:-1001",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, q_open)

                q_rel = SimpleNamespace(
                    data="remote_seek_preview_rel:-1001:30",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                task = asyncio.create_task(status_handler.control_callback.__wrapped__(client, q_rel))
                await asyncio.sleep(0.05)
                edits_before_cancel = mock_edit.await_count

                q_cancel = SimpleNamespace(
                    data="remote_seek_preview_cancel:-1001",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, q_cancel)
                mock_channel_page.assert_awaited_once()

                gate.set()
                await task
                self.assertEqual(mock_edit.await_count, edits_before_cancel)

        asyncio.run(run())

    def test_jump_preview_previews_selected_track(self):
        async def run():
            fake_pm = SimpleNamespace(channel_name="Movies")
            fake_status = {
                "controller": {"running": True, "paused": False},
                "stream": {"msg_id": 42, "file_name": "active.mp4"},
                "player": {"current_id": 42},
                "playback": {"elapsed_sec": 60.0, "duration_sec": 300.0},
            }
            msg = SimpleNamespace(id=79, chat=SimpleNamespace(id=10))
            client = SimpleNamespace(add_handler=MagicMock(), remove_handler=MagicMock())
            status_handler.jump_sessions[(10, 79)] = {
                "cid": -1001,
                "was_auto": False,
                "edit_lock": asyncio.Lock(),
                "preview_meta": {"duration_sec": 200.0, "file_name": "selected_99.mp4"},
                "version": 1,
            }

            with (
                patch.object(status_handler, "controller") as mock_ctrl,
                patch.object(status_handler, "safe_edit", new=AsyncMock()) as mock_edit,
                patch.object(
                    status_handler,
                    "extract_seek_preview",
                    new=AsyncMock(return_value=Path("hls/_seek_previews/-1001_99_100.jpg")),
                ) as mock_extract,
                patch.object(status_handler, "schedule_log_alert"),
                patch.object(ClientManager, "multi_clients", {0: SimpleNamespace(name="w0")}),
                patch.object(ClientManager, "get_least_loaded", return_value=(0, SimpleNamespace(name="w0"))),
            ):
                mock_ctrl.playlist_managers = {-1001: fake_pm}
                mock_ctrl.status.return_value = fake_status

                q_open = SimpleNamespace(
                    data="remote_jump_preview:-1001:99:2",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, q_open)
                open_cbs = _collect_callbacks(mock_edit.await_args.kwargs["reply_markup"])
                self.assertIn("remote_jump_sel:-1001:99:2", open_cbs)

                q_at = SimpleNamespace(
                    data="remote_seek_preview_at:-1001:100",
                    message=msg,
                    from_user=SimpleNamespace(id=1, is_bot=False),
                    answer=AsyncMock(),
                )
                await status_handler.control_callback.__wrapped__(client, q_at)
                self.assertEqual(mock_extract.await_args.kwargs["msg_id"], 99)
                self.assertEqual(mock_extract.await_args.kwargs["seek_seconds"], 100.0)
                card_cbs = _collect_callbacks(mock_edit.await_args.kwargs["reply_markup"])
                self.assertIn("remote_jump_play:-1001:99:100", card_cbs)
                self.assertIn("remote_jump_sel:-1001:99:2", card_cbs)

        asyncio.run(run())

    def test_seekpreview_command_registered(self):
        self.assertEqual(command_handlers.BotCommands.SeekPreviewCommand, "seekpreview")


if __name__ == "__main__":
    unittest.main()
