import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram import types

from tgstream.handlers import status as status_mod
from tgstream.helpers.tgstream_client import ClientManager


class TestCheckCommand(unittest.TestCase):
    def setUp(self):
        self._orig_mem = dict(ClientManager.channel_membership)

    def tearDown(self):
        ClientManager.channel_membership = self._orig_mem

    def test_build_check_rich_for_explicit_unregistered_channel(self):
        cid = -1003367132411
        ClientManager.channel_membership[cid] = {
            "cid": cid,
            "title": "Test Archive",
            "main": {"present": True, "username": "mainbot", "status": "ADMINISTRATOR"},
            "helper": {"present": True, "username": "helperbot", "status": "MEMBER"},
            "workers": {
                11: {"present": False, "username": "w11bot", "status": "ChannelInvalid"},
            },
            "ready_workers": [],
            "total_workers": 1,
            "missing": ["Worker #11 (@w11bot) [ChannelInvalid]"],
        }

        rich = status_mod._build_check_rich([cid])
        self.assertIsInstance(rich, types.InputRichMessage)
        # Re-check button embeds the explicit channel ID
        btn_blocks = [b for b in rich.blocks if isinstance(b, types.InputRichBlockButtons)]
        self.assertEqual(len(btn_blocks), 1)
        self.assertEqual(btn_blocks[0].buttons[0].callback_data, f"check_cb:refresh:{cid}")
        self.assertEqual(btn_blocks[0].buttons[1].copy_text.text, str(cid))

    def test_check_cmd_and_callback_accept_channel_id(self):
        cid = -1003367132411
        ClientManager.channel_membership[cid] = {
            "cid": cid,
            "title": "Target",
            "main": {"present": True, "username": "m", "status": "MEMBER"},
            "helper": {"present": True, "username": "h", "status": "MEMBER"},
            "workers": {},
            "ready_workers": [],
            "total_workers": 0,
            "missing": [],
        }

        async def run():
            mock_check = AsyncMock(return_value={cid: ClientManager.channel_membership[cid]})
            mock_reply = AsyncMock()
            mock_edit = AsyncMock()

            msg = SimpleNamespace(text=f"/check {cid}")
            query = SimpleNamespace(
                data=f"check_cb:refresh:{cid}",
                message=SimpleNamespace(),
                answer=AsyncMock(),
            )

            with (
                patch.object(ClientManager, "check_channels_membership", mock_check),
                patch.object(status_mod, "reply_rich", mock_reply),
                patch.object(status_mod, "safe_edit", mock_edit),
            ):
                await status_mod.check_cmd.__wrapped__(None, msg)
                mock_check.assert_awaited_once_with([cid])
                mock_reply.assert_awaited_once()

                mock_check.reset_mock()
                await status_mod.check_callback.__wrapped__(None, query)
                mock_check.assert_awaited_once_with([cid])
                mock_edit.assert_awaited_once()

        asyncio.run(run())

    def test_addchannel_edits_single_status_message_in_place(self):
        cid = -100555666777
        ClientManager.channel_membership[cid] = {
            "cid": cid,
            "title": "New Stream",
            "main": {"present": True, "username": "m", "status": "ADMINISTRATOR"},
            "helper": {"present": True, "username": "h", "status": "MEMBER"},
            "workers": {},
            "ready_workers": [1],
            "total_workers": 1,
            "missing": [],
        }

        async def run():
            sent_msg = SimpleNamespace(id=999)
            mock_reply = AsyncMock(return_value=sent_msg)
            mock_edit = AsyncMock()
            fake_ctrl = SimpleNamespace(
                playlist_managers={},
                add_channel=AsyncMock(),
            )
            msg = SimpleNamespace(text=f"/addchannel {cid}")
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", mock_reply),
                patch.object(status_mod, "safe_edit", mock_edit),
            ):
                await status_mod.addchannel_cmd.__wrapped__(None, msg)
                fake_ctrl.add_channel.assert_awaited_once_with(cid, start_now=True)
                mock_reply.assert_awaited_once()
                mock_edit.assert_awaited_once()
                self.assertIs(mock_edit.call_args.args[0], sent_msg)
                copy_texts = [
                    button.copy_text.text
                    for row in mock_edit.call_args.kwargs["reply_markup"].inline_keyboard
                    for button in row
                    if button.copy_text is not None
                ]
                self.assertIn(str(cid), copy_texts)

        asyncio.run(run())

    def test_removechannel_without_id_shows_channel_list_and_callbacks(self):
        from tgstream.config import Telegram
        from tgstream.handlers import channel_check as cc_mod

        cid = -100888999
        orig_owner = Telegram.OWNER_ID
        Telegram.OWNER_ID = 111

        async def run():
            fake_ctrl = SimpleNamespace(
                playlist_managers={
                    cid: SimpleNamespace(channel_name="Anime Stream", playlist=[1, 2, 3]),
                },
                remove_channel=AsyncMock(return_value=True),
            )
            mock_reply = AsyncMock()
            mock_edit = AsyncMock()

            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", mock_reply),
                patch.object(status_mod, "safe_edit", mock_edit),
            ):
                # 1. /removechannel with no args shows channel list + buttons
                await cc_mod.removechannel_cmd.__wrapped__(None, SimpleNamespace(text="/removechannel"))
                mock_reply.assert_awaited_once()
                markup = mock_reply.call_args.kwargs.get("reply_markup")
                self.assertIsNotNone(markup)
                cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
                self.assertIn(f"removech_cb:ask:{cid}", cbs)
                self.assertIn("removech_cb:refresh", cbs)
                self.assertIn("removech_cb:close", cbs)

                # 2. Non-owner is rejected on callback
                non_owner_q = SimpleNamespace(
                    data=f"removech_cb:ask:{cid}",
                    from_user=SimpleNamespace(id=999),
                    message=SimpleNamespace(),
                    answer=AsyncMock(),
                )
                await cc_mod.removechannel_callback.__wrapped__(None, non_owner_q)
                non_owner_q.answer.assert_awaited_once()
                self.assertTrue(non_owner_q.answer.call_args.kwargs.get("show_alert"))
                mock_edit.assert_not_awaited()

                # 3. Owner ask -> shows confirmation with 60s timer
                ask_q = SimpleNamespace(
                    data=f"removech_cb:ask:{cid}",
                    from_user=SimpleNamespace(id=111),
                    message=SimpleNamespace(chat=SimpleNamespace(id=777), id=888),
                    answer=AsyncMock(),
                )
                await cc_mod.removechannel_callback.__wrapped__(None, ask_q)
                mock_edit.assert_awaited_once()
                ask_rich = mock_edit.call_args.args[1]
                self.assertIn("60s", str(ask_rich))
                ask_cbs = [
                    b.callback_data
                    for row in mock_edit.call_args.kwargs["reply_markup"].inline_keyboard
                    for b in row
                ]
                self.assertIn(f"removech_cb:yes:{cid}", ask_cbs)
                ask_copies = [
                    b.copy_text.text
                    for row in mock_edit.call_args.kwargs["reply_markup"].inline_keyboard
                    for b in row
                    if b.copy_text is not None
                ]
                self.assertIn(str(cid), ask_copies)

                # 4. Owner confirm -> removes channel
                yes_q = SimpleNamespace(
                    data=f"removech_cb:yes:{cid}",
                    from_user=SimpleNamespace(id=111),
                    message=SimpleNamespace(chat=SimpleNamespace(id=777), id=888),
                    answer=AsyncMock(),
                )
                await cc_mod.removechannel_callback.__wrapped__(None, yes_q)
                fake_ctrl.remove_channel.assert_awaited_once_with(cid)

                # 5. /removechannel with no channels configured shows empty state
                fake_ctrl.playlist_managers = {}
                mock_reply.reset_mock()
                await cc_mod.removechannel_cmd.__wrapped__(None, SimpleNamespace(text="/removechannel"))
                mock_reply.assert_awaited_once()
                self.assertIsNone(mock_reply.call_args.kwargs.get("reply_markup"))

        try:
            asyncio.run(run())
        finally:
            Telegram.OWNER_ID = orig_owner

    def test_telegram_add_and_remove_buttons_present_in_panels(self):
        from tgstream.handlers import channel_check as cc_mod
        from tgstream.handlers import playlist as ppl_mod

        cid = -100123456
        fake_pm = SimpleNamespace(
            channel_name="TestCh",
            playlist=[10],
            running=True,
            _paused=False,
            status=lambda: {"channel_name": "TestCh", "state": "idle", "playlist_size": 1},
        )
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: fake_pm},
            states={cid: {"running": True, "paused": False}},
            status=lambda _cid: {
                "controller": {"running": True, "paused": False},
                "stream": {"running": True},
                "player": {"current_index": 0, "playlist_size": 1, "current_id": 321},
                "playlist": {"channel_name": "TestCh"},
                "playback": None,
            },
        )

        with (
            patch.object(status_mod, "controller", fake_ctrl),
            patch("tgstream.controller", fake_ctrl),
        ):
            _, dash_markup = status_mod.build_dashboard()
            dash_cbs = [b.callback_data for row in dash_markup.inline_keyboard for b in row]
            self.assertIn("remote_add_channel", dash_cbs)
            self.assertIn("remote_remove_list", dash_cbs)

            ch_markup = status_mod.build_channel_buttons(cid)
            ch_cbs = [b.callback_data for row in ch_markup.inline_keyboard for b in row]
            self.assertIn(f"remote_confirm:remove:{cid}", ch_cbs)
            self.assertIn(f"remote_qnext_pick:{cid}", ch_cbs)
            self.assertIn(f"remote_skip:{cid}", ch_cbs)
            copies = [
                button.copy_text.text
                for row in ch_markup.inline_keyboard
                for button in row
                if button.copy_text is not None
            ]
            self.assertIn(str(cid), copies)
            self.assertIn("321", copies)
            skip_buttons = [
                b for row in ch_markup.inline_keyboard for b in row
                if b.callback_data == f"remote_skip:{cid}"
            ]
            self.assertEqual(len(skip_buttons), 1)
            self.assertTrue(skip_buttons[0].text.startswith("⏹"))
            jump_buttons = [
                b for row in ch_markup.inline_keyboard for b in row
                if b.callback_data == f"remote_jump:{cid}"
            ]
            self.assertEqual(len(jump_buttons), 1)

            ppl_list_cbs = [b.callback_data for row in ppl_mod._channel_list_keyboard().inline_keyboard for b in row]
            self.assertIn("ppl|add|0", ppl_list_cbs)
            self.assertIn("ppl|remove_list|0", ppl_list_cbs)

            ppl_panel_markup = ppl_mod._panel_keyboard(cid, fake_pm)
            ppl_panel_cbs = [b.callback_data for row in ppl_panel_markup.inline_keyboard for b in row]
            self.assertIn(f"ppl|remove_ask|{cid}", ppl_panel_cbs)
            ppl_panel_copies = [
                button.copy_text.text
                for row in ppl_panel_markup.inline_keyboard
                for button in row
                if button.copy_text is not None
            ]
            self.assertIn(str(cid), ppl_panel_copies)
            header_row = ppl_panel_markup.inline_keyboard[0]
            first_body_row = ppl_panel_markup.inline_keyboard[1]
            self.assertFalse(any(button.copy_text is not None for button in header_row))
            self.assertEqual(len(first_body_row), 1)
            self.assertIsNotNone(first_body_row[0].copy_text)

        self.assertEqual(cc_mod._parse_channel_ids("-1001, -1002 -1001"), [-1001, -1002])
        self.assertEqual(
            cc_mod._parse_channel_ids("https://t.me/c/1611113667/872, -100999"),
            [-1001611113667, -100999],
        )
        with self.assertRaises(ValueError):
            cc_mod._parse_channel_ids("abc")
        with self.assertRaises(ValueError):
            cc_mod._parse_channel_ids("0")

    def test_playlist_channel_list_keyboard_paginates(self):
        from tgstream.handlers import playlist as ppl_mod

        channels = {}
        for index in range(ppl_mod.CHANNEL_LIST_PAGE_SIZE * 2 + 3):
            cid = -1001000 - index
            channels[cid] = SimpleNamespace(
                status=lambda cid=cid: {
                    "state": "idle",
                    "channel_name": f"Channel {cid}",
                    "playlist_size": 1,
                }
            )
        fake_ctrl = SimpleNamespace(playlist_managers=channels)

        def callbacks(markup):
            return [
                button.callback_data
                for row in markup.inline_keyboard
                for button in row
                if button.callback_data
            ]

        with patch("tgstream.controller", fake_ctrl):
            first = callbacks(ppl_mod._channel_list_keyboard())
            second = callbacks(ppl_mod._channel_list_keyboard(1))
            last = callbacks(ppl_mod._channel_list_keyboard(2))

        first_channels = [callback for callback in first if callback.startswith("ppl|open|")]
        second_channels = [callback for callback in second if callback.startswith("ppl|open|")]
        last_channels = [callback for callback in last if callback.startswith("ppl|open|")]
        self.assertEqual(len(first_channels), ppl_mod.CHANNEL_LIST_PAGE_SIZE)
        self.assertEqual(len(second_channels), ppl_mod.CHANNEL_LIST_PAGE_SIZE)
        self.assertEqual(len(last_channels), 3)
        self.assertIn("ppl|list_page|1", first)
        self.assertNotIn("ppl|list_page|0", first)
        self.assertIn("ppl|list_page|0", second)
        self.assertIn("ppl|list_page|2", second)
        self.assertIn("ppl|list_page|1", last)
        self.assertNotIn("ppl|list_page|3", last)

        async def run_page_callback():
            key = (900, 901)
            query = SimpleNamespace(
                data="ppl|list_page|1",
                message=SimpleNamespace(
                    chat=SimpleNamespace(id=key[0]),
                    id=key[1],
                ),
                answer=AsyncMock(),
            )
            safe_edit = AsyncMock()
            try:
                with (
                    patch("tgstream.controller", fake_ctrl),
                    patch.object(ppl_mod, "_safe_edit", safe_edit),
                ):
                    await ppl_mod.playlist_panel_callback.__wrapped__(None, query)
                self.assertEqual(ppl_mod.panel_view_state[key]["list_page"], 1)
                safe_edit.assert_awaited_once()
            finally:
                ppl_mod.panel_view_state.pop(key, None)

        asyncio.run(run_page_callback())

    def test_jump_and_channel_commands_accept_post_links(self):
        cid = -1001611113667
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace(channel_name="LinkCh")},
            last_client={},
            play_now=lambda _cid, _mid: True,
            status=lambda _cid: {
                "controller": {"running": True, "paused": False},
                "stream": {"running": True},
                "playlist": {"channel_name": "LinkCh"},
                "player": {"current_index": 0, "playlist_size": 1},
            },
        )

        async def run():
            mock_reply = AsyncMock()
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", mock_reply),
                patch.object(fake_ctrl, "play_now", wraps=fake_ctrl.play_now) as spy_play,
            ):
                await status_mod.jump_cmd.__wrapped__(
                    None,
                    SimpleNamespace(text="/jump https://t.me/c/1611113667/872"),
                )
                spy_play.assert_called_once_with(cid, 872)

                resolved = await status_mod._resolve_target_channel(
                    SimpleNamespace(),
                    "https://t.me/c/1611113667/872",
                    "/pause <channel_id>",
                )
                self.assertEqual(resolved, cid)

                # Mismatched channel in /jump <cid_A> <link_to_B> is rejected
                spy_play.reset_mock()
                mock_reply.reset_mock()
                await status_mod.jump_cmd.__wrapped__(
                    None,
                    SimpleNamespace(text=f"/jump {cid} https://t.me/c/9999999999/872"),
                )
                spy_play.assert_not_called()
                self.assertIn("Channel Mismatch", str(mock_reply.call_args.args[1]))

        asyncio.run(run())

    def test_commands_without_channel_id_show_channel_list_buttons(self):
        cid1, cid2 = -100111, -100222
        fake_ctrl = SimpleNamespace(
            playlist_managers={
                cid1: SimpleNamespace(channel_name="Ch1"),
                cid2: SimpleNamespace(channel_name="Ch2"),
            }
        )

        async def run():
            mock_reply = AsyncMock()
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", mock_reply),
            ):
                for cmd_fn, text, prefix in (
                    (status_mod.pause_cmd, "/pause", "remote_pause"),
                    (status_mod.resume_cmd, "/resume", "remote_resume"),
                    (status_mod.next_cmd, "/next", "remote_next"),
                    (status_mod.prev_cmd, "/prev", "remote_prev"),
                    (status_mod.skip_cmd, "/skip", "remote_skip"),
                    (status_mod.jump_cmd, "/jump", "remote_jump"),
                    (status_mod.seek_cmd, "/seek", "remote_seek_prompt"),
                    (status_mod.seekpreview_cmd, "/seekpreview", "remote_seek_preview"),
                ):
                    mock_reply.reset_mock()
                    await cmd_fn.__wrapped__(None, SimpleNamespace(text=text))
                    mock_reply.assert_awaited_once()
                    markup = mock_reply.call_args.kwargs.get("reply_markup")
                    self.assertIsNotNone(markup, msg=f"Missing channel picker markup for {text}")
                    cbs = [b.callback_data for row in markup.inline_keyboard for b in row]
                    suffix = ":picker" if text in ("/jump", "/seek", "/seekpreview") else ""
                    self.assertIn(f"{prefix}:{cid1}{suffix}", cbs)
                    self.assertIn(f"{prefix}:{cid2}{suffix}", cbs)

                # Opening Jump from /jump picker and cancelling returns to /jump picker
                mock_edit = AsyncMock()
                fake_ctrl.playlist_players = {}
                msg_obj = SimpleNamespace(chat=SimpleNamespace(id=99), id=100)
                with patch.object(status_mod, "safe_edit", mock_edit):
                    q_open = SimpleNamespace(
                        data=f"remote_jump:{cid1}:picker",
                        from_user=SimpleNamespace(id=1, is_bot=False),
                        message=msg_obj,
                        answer=AsyncMock(),
                    )
                    await status_mod.control_callback.__wrapped__(None, q_open)
                    q_cancel = SimpleNamespace(
                        data=f"remote_jump_cancel:{cid1}",
                        from_user=SimpleNamespace(id=1, is_bot=False),
                        message=msg_obj,
                        answer=AsyncMock(),
                    )
                    await status_mod.control_callback.__wrapped__(None, q_cancel)
                    restored_cbs = [
                        b.callback_data
                        for row in mock_edit.call_args.kwargs["reply_markup"].inline_keyboard
                        for b in row
                    ]
                    self.assertIn(f"remote_jump:{cid1}:picker", restored_cbs)

        asyncio.run(run())

    def test_add_channel_prompt_adds_channel_before_stop_propagation(self):
        from pyrogram import StopPropagation
        from tgstream.handlers import channel_check as cc_mod

        cid = -1001611113667
        handlers = []

        class _FakeClient:
            def add_handler(self, handler, group=0):
                handlers.append(handler)

            def remove_handler(self, handler, group=0):
                if handler in handlers:
                    handlers.remove(handler)

        fake_ctrl = SimpleNamespace(
            playlist_managers={},
            add_channel=AsyncMock(),
        )

        async def run():
            mock_edit = AsyncMock()
            mock_del = AsyncMock()
            prompt_msg = SimpleNamespace(chat=SimpleNamespace(id=55), id=66)
            query = SimpleNamespace(
                from_user=SimpleNamespace(id=111, is_bot=False),
                message=prompt_msg,
            )

            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "safe_edit", mock_edit),
                patch.object(status_mod, "delete_message", mock_del),
            ):
                await cc_mod.handle_add_channel_prompt(
                    _FakeClient(),
                    query,
                    back_cb="remote_add_cancel",
                    add_again_cb="remote_add_channel",
                    close_cb="remote_close",
                    restore_fn=AsyncMock(),
                )
                self.assertEqual(len(handlers), 1)
                typed_handler = handlers[0]

                def _raise_stop():
                    raise StopPropagation()

                user_msg = SimpleNamespace(
                    text=str(cid),
                    chat=SimpleNamespace(id=55),
                    from_user=SimpleNamespace(id=111),
                    stop_propagation=_raise_stop,
                )
                with self.assertRaises(StopPropagation):
                    await typed_handler.callback(None, user_msg)

                fake_ctrl.add_channel.assert_awaited_once_with(cid, start_now=True)
                mock_del.assert_awaited_once_with(user_msg)
                self.assertGreaterEqual(mock_edit.await_count, 3)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
