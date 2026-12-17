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

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
