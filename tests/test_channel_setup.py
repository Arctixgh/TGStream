import asyncio
import http.cookiejar
import json
import threading
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import uvicorn
from pyrogram import raw, types

from tgstream.config import Telegram
from tgstream.helpers import channel_setup, web_server
from tgstream.helpers.tgstream_client import ClientManager


class _FakeUserClient:
    def __init__(self):
        self.promoted = []
        self.sent_messages = []
        self.created = []
        self.created_groups = []
        self.usernames_set = []

    async def get_chat(self, chat_id):
        return SimpleNamespace(id=chat_id, title="Setup Channel")

    async def get_users(self, ref):
        if str(ref).startswith("@"):
            return SimpleNamespace(id=777001 if "custom" in str(ref) else 555001)
        return SimpleNamespace(id=int(ref))

    async def promote_chat_member(self, chat_id, user_id, privileges=None):
        self.promoted.append((chat_id, user_id, privileges))
        return True

    async def create_channel(self, title, description=""):
        self.created.append((title, description))
        return SimpleNamespace(id=-100909090, title=title, username="")

    async def create_supergroup(self, title, description=""):
        self.created_groups.append((title, description))
        return SimpleNamespace(id=-100919191, title=title, username="")

    async def set_chat_username(self, chat_id, username):
        self.usernames_set.append((chat_id, username))
        return True

    async def get_dialogs(self):
        if False:
            yield None

    async def invoke(self, _rpc):
        return raw.types.messages.Dialogs(
            dialogs=[],
            messages=[],
            chats=[
                raw.types.Channel(
                    id=101,
                    title="My Broadcast",
                    photo=raw.types.ChatPhotoEmpty(),
                    date=0,
                    creator=True,
                    broadcast=True,
                    megagroup=False,
                    username="my_broadcast",
                ),
                raw.types.Channel(
                    id=102,
                    title="Not Admin",
                    photo=raw.types.ChatPhotoEmpty(),
                    date=0,
                    creator=False,
                    admin_rights=None,
                ),
            ],
            users=[],
        )

    async def send_message(self, chat_id, text, disable_web_page_preview=False):
        self.sent_messages.append((chat_id, text, disable_web_page_preview))

    async def stop(self):
        return None


class TestChannelSetup(unittest.TestCase):
    def setUp(self):
        self._orig_multi = dict(ClientManager.multi_clients)
        self._orig_user_sess = Telegram.USER_SESSION
        self._orig_toks = {k: getattr(Telegram, k, "") for k in [f"MULTI_TOKEN{i}" for i in range(1, 16)]}
        Telegram.USER_SESSION = ""
        channel_setup._active_session = None
        channel_setup._qr_attempt = None

    def tearDown(self):
        ClientManager.multi_clients = self._orig_multi
        Telegram.USER_SESSION = self._orig_user_sess
        for k, v in self._orig_toks.items():
            setattr(Telegram, k, v)
        channel_setup._active_session = None
        channel_setup._qr_attempt = None

    def test_build_privileges_respects_flags_and_enforces_minimum(self):
        p_empty = channel_setup.build_privileges({})
        self.assertIsInstance(p_empty, types.ChatPrivileges)
        self.assertTrue(p_empty.can_manage_chat)
        self.assertFalse(p_empty.can_post_messages)

        p_custom = channel_setup.build_privileges({
            "can_manage_chat": True,
            "can_post_messages": True,
            "can_delete_messages": True,
        })
        self.assertTrue(p_custom.can_manage_chat)
        self.assertTrue(p_custom.can_post_messages)
        self.assertTrue(p_custom.can_delete_messages)
        self.assertFalse(p_custom.can_promote_members)

    def test_list_admin_channels_uses_fast_raw_get_dialogs(self):
        fake_client = _FakeUserClient()
        items = asyncio.run(channel_setup.list_admin_channels(fake_client))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], -100101)
        self.assertEqual(items[0]["title"], "My Broadcast")
        self.assertTrue(items[0]["is_creator"])

    def test_list_admin_channels_scans_beyond_first_1000_dialogs(self):
        class _PagedClient:
            page = 0

            async def invoke(self, _rpc):
                page_index = self.page
                self.page += 1
                start_id = page_index * 100 + 1
                count = 100 if page_index < 10 else 1
                chats = [
                    raw.types.Channel(
                        id=channel_id,
                        title=f"Channel {channel_id}",
                        photo=raw.types.ChatPhotoEmpty(),
                        date=0,
                        creator=page_index == 10,
                        access_hash=channel_id + 1000,
                    )
                    for channel_id in range(start_id, start_id + count)
                ]
                dialogs = [
                    raw.types.Dialog(
                        peer=raw.types.PeerChannel(channel_id=chat.id),
                        top_message=1,
                        read_inbox_max_id=0,
                        read_outbox_max_id=0,
                        unread_count=0,
                        unread_mentions_count=0,
                        unread_reactions_count=0,
                        unread_poll_votes_count=0,
                        notify_settings=raw.types.PeerNotifySettings(),
                    )
                    for chat in chats
                ]
                return raw.types.messages.DialogsSlice(
                    count=1001,
                    dialogs=dialogs,
                    messages=[],
                    chats=chats,
                    users=[],
                )

        fake_client = _PagedClient()
        scan_state = channel_setup._AdminChannelScan()

        async def _scan_in_batches():
            first_batch = await channel_setup.list_admin_channels(fake_client, scan_state=scan_state)
            self.assertEqual(first_batch, [])
            self.assertEqual(fake_client.page, 10)
            self.assertFalse(scan_state.complete)
            return await channel_setup.list_admin_channels(fake_client, scan_state=scan_state)

        items = asyncio.run(_scan_in_batches())

        self.assertEqual(fake_client.page, 11)
        self.assertEqual([item["id"] for item in items], [-1001001])
        self.assertTrue(scan_state.complete)

    def test_add_workers_promotes_configured_and_custom_and_notifies_saved_messages(self):
        Telegram.MULTI_TOKEN1 = "111111:ExistingWorkerTokenValue12345"
        Telegram.MULTI_TOKEN2 = ""
        ClientManager.multi_clients = {
            1: SimpleNamespace(me=SimpleNamespace(id=555001, username="existing_worker_bot"))
        }

        fake_client = _FakeUserClient()
        sess = channel_setup._ConnectedUserSession(
            sid="test-sid",
            session_hash="test-hash",
            client=fake_client,
            user_info={"id": 12345, "username": "owner_user"},
        )
        custom_tok = "999999:NewCustomBotTokenXYZ_1234567890"

        async def _fake_resolve(tok):
            self.assertEqual(tok, custom_tok)
            return {"id": 777001, "username": "new_custom_bot", "first_name": "Custom"}

        async def run():
            with (
                patch.object(channel_setup, "resolve_bot_token_info", _fake_resolve),
                patch.object(channel_setup, "list_admin_channels", AsyncMock(return_value=[])),
            ):
                return await channel_setup.add_workers_to_channel(
                    sess=sess,
                    chat_id=-100909090,
                    selected_keys=["worker:1"],
                    custom_tokens=[custom_tok],
                    privilege_flags={"can_manage_chat": True, "can_post_messages": True},
                    register_in_stream=False,
                    notify_user=True,
                )

        res = asyncio.run(run())
        self.assertEqual(res["promoted_count"], 2)
        self.assertEqual(len(res["added"]), 2)
        self.assertEqual(len(res["failed"]), 0)
        self.assertTrue(res["notified_saved_messages"])
        self.assertEqual(res["new_env_vars"], ["MULTI_TOKEN2"])
        self.assertIn("MULTI_TOKEN2=" + custom_tok, res["env_snippet"])
        self.assertEqual(len(fake_client.promoted), 2)
        self.assertEqual(len(fake_client.sent_messages), 1)
        self.assertEqual(fake_client.sent_messages[0][0], "me")
        self.assertIn("MULTI_TOKEN2=" + custom_tok, fake_client.sent_messages[0][1])

    def test_channel_setup_admin_routes_and_auth(self):
        cfg = uvicorn.Config(web_server.app, host="127.0.0.1", port=8896, log_level="warning")
        srv = web_server._NoSignalServer(cfg)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        import time

        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        self.assertTrue(srv.started)
        base = "http://127.0.0.1:8896"
        try:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(base + "/api/admin/channel_setup/state")
            self.assertEqual(ctx.exception.code, 401)

            login_req = urllib.request.Request(
                base + "/api/admin/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
            )
            with opener.open(login_req) as r:
                self.assertEqual(r.status, 200)

            with opener.open(base + "/api/admin/channel_setup/state") as r:
                self.assertEqual(r.status, 200)
                state = json.loads(r.read().decode("utf-8"))
                self.assertFalse(state["connected"])
                self.assertIsInstance(state["configured_bots"], list)
                self.assertTrue(len(state["privilege_defs"]) >= 10)

            fake_client = _FakeUserClient()
            fake_sess = channel_setup._ConnectedUserSession(
                sid="http-sid",
                session_hash="hash-demo",
                client=fake_client,
                user_info={"id": 999, "username": "demo_owner", "first_name": "Demo", "phone": ""},
                channels_cache=[{"id": -1001, "title": "Existing", "username": "", "type": "channel", "is_creator": True, "is_admin": True, "already_registered": False}],
            )
            connect_calls = []

            async def _fake_connect(sess_str):
                connect_calls.append(sess_str)
                channel_setup._active_session = fake_sess
                return fake_sess

            with patch.object(channel_setup, "connect_user_session", _fake_connect):
                conn_req = urllib.request.Request(
                    base + "/api/admin/user_session/connect",
                    method="POST",
                    headers={"Content-Type": "application/json"},
                    data=json.dumps({"session_string": "dummy-session", "use_env": False}).encode(),
                )
                with opener.open(conn_req) as r:
                    data = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(data["connected"])
                    self.assertEqual(data["user"]["username"], "demo_owner")

            create_req = urllib.request.Request(
                base + "/api/admin/user_session/create_channel",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"title": "My New Stream", "description": "Desc"}).encode(),
            )
            with opener.open(create_req) as r:
                data = json.loads(r.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["channel"]["title"], "My New Stream")
                self.assertEqual(data["channel"]["type"], "channel")
                self.assertEqual(data["channel"]["visibility"], "private")
                self.assertEqual(fake_client.created, [("My New Stream", "Desc")])

            # Invalid public username should reject with 400 before creating
            bad_pub_req = urllib.request.Request(
                base + "/api/admin/user_session/create_channel",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({
                    "title": "Bad Public",
                    "channel_type": "supergroup",
                    "visibility": "public",
                    "username": "ab",
                }).encode(),
            )
            with self.assertRaises(urllib.error.HTTPError) as bad_ctx:
                opener.open(bad_pub_req)
            self.assertEqual(bad_ctx.exception.code, 400)
            self.assertEqual(fake_client.created_groups, [])

            # Public supergroup creation sets @username via set_chat_username
            pub_grp_req = urllib.request.Request(
                base + "/api/admin/user_session/create_channel",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({
                    "title": "Public Group",
                    "description": "Group Bio",
                    "channel_type": "supergroup",
                    "visibility": "public",
                    "username": "@my_public_group",
                }).encode(),
            )
            with opener.open(pub_grp_req) as r:
                data = json.loads(r.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["channel"]["type"], "supergroup")
                self.assertEqual(data["channel"]["visibility"], "public")
                self.assertEqual(data["channel"]["username"], "my_public_group")
                self.assertEqual(fake_client.created_groups, [("Public Group", "Group Bio")])
                self.assertEqual(fake_client.usernames_set, [(-100919191, "my_public_group")])

            disc_req = urllib.request.Request(base + "/api/admin/user_session/disconnect", method="POST", data=b"")
            with opener.open(disc_req) as r:
                self.assertEqual(r.status, 200)
            self.assertIsNone(channel_setup._active_session)

            # Verify .env USER_SESSION does NOT auto-connect when a fresh tab/login fetches state
            Telegram.USER_SESSION = "env-session-value"
            cj2 = http.cookiejar.CookieJar()
            opener2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj2))
            login_req2 = urllib.request.Request(
                base + "/api/admin/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
            )
            with opener2.open(login_req2):
                pass
            with opener2.open(base + "/api/admin/channel_setup/state") as r:
                st_no_auto = json.loads(r.read().decode("utf-8"))
                self.assertFalse(st_no_auto["connected"])
                self.assertTrue(st_no_auto["has_env_session"])

            # Explicit connect via tab 1 is shared immediately with tab 2 (single connection)
            with patch.object(channel_setup, "connect_user_session", _fake_connect):
                conn_env_req = urllib.request.Request(
                    base + "/api/admin/user_session/connect",
                    method="POST",
                    headers={"Content-Type": "application/json"},
                    data=json.dumps({"session_string": "", "use_env": True}).encode(),
                )
                with opener.open(conn_env_req) as r:
                    data = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(data["connected"])

            with opener2.open(base + "/api/admin/channel_setup/state") as r:
                st_shared = json.loads(r.read().decode("utf-8"))
                self.assertTrue(st_shared["connected"])
                self.assertEqual(st_shared["user"]["username"], "demo_owner")

            async def _fake_resolve_bot(tok):
                return {"id": 888001, "username": "custom_verified_bot", "first_name": "VerifiedBot"}

            with patch.object(channel_setup, "resolve_bot_token_info", _fake_resolve_bot):
                res_req = urllib.request.Request(
                    base + "/api/admin/user_session/resolve_bots",
                    method="POST",
                    headers={"Content-Type": "application/json"},
                    data=json.dumps({"tokens": ["888001:AAFakeBotTokenForTest123456"]}).encode(),
                )
                with opener.open(res_req) as r:
                    rdata = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(rdata["ok"])
                    self.assertEqual(len(rdata["resolved"]), 1)
                    self.assertEqual(rdata["resolved"][0]["username"], "custom_verified_bot")
        finally:
            srv.should_exit = True
            t.join(timeout=5)

    def test_qr_svg_and_qr_login_flow_connects_and_sends_rich_saved_message(self):
        from tgstream.utils.qr_svg import render_qr_svg, encode_qr_matrix

        mat = encode_qr_matrix("tg://login?token=AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA")
        self.assertGreaterEqual(len(mat), 29)
        self.assertEqual(len(mat), len(mat[0]))
        svg = render_qr_svg("tg://login?token=AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA")
        self.assertIn("<svg", svg)
        self.assertIn("<path", svg)

        class _FakeStorage:
            def __init__(self):
                self._uid = None
                self._bot = None
                self._api_id = 12345
                self._key = b"\x01" * 256

            async def user_id(self, v=None):
                if v is not None:
                    self._uid = v
                return self._uid

            async def is_bot(self, v=None):
                if v is not None:
                    self._bot = v
                return self._bot

            async def api_id(self, v=None):
                if v is not None:
                    self._api_id = v
                return self._api_id

            async def auth_key(self, v=None):
                if v is not None:
                    self._key = v
                return self._key

            async def dc_id(self, _v=None):
                return 5

            async def server_address(self, _v=None):
                return "149.154.171.5"

            async def port(self, _v=None):
                return 443

        class _FakeQrClient:
            def __init__(self, **_kwargs):
                self.storage = _FakeStorage()
                self.ipv6 = False
                self.api_id = 12345
                self.session = SimpleNamespace(auth_key=b"\x01" * 256, stop=AsyncMock())
                self.stopped = False
                self._poll_count = 0

            async def connect(self):
                return False

            async def invoke(self, rpc):
                if isinstance(rpc, raw.functions.auth.ExportLoginToken):
                    self._poll_count += 1
                    if self._poll_count == 1:
                        return raw.types.auth.LoginToken(expires=9999999999, token=b"\x10\x20\x30\x40")
                    return raw.types.auth.LoginTokenSuccess(
                        authorization=raw.types.auth.Authorization(
                            user=raw.types.User(id=4242, first_name="QrUser", username="qr_tester")
                        )
                    )
                raise AssertionError(f"Unexpected RPC: {rpc}")

            async def export_session_string(self):
                return "EXPORTED_WZ_SESSION_STRING_ABC"

            async def stop(self):
                self.stopped = True

        saved_calls = []

        async def _fake_send_user_rich(client, chat_id, rich_content, fallback_html):
            saved_calls.append((client, chat_id, rich_content, fallback_html))
            return "rich"

        fake_live_client = _FakeUserClient()
        fake_sess = channel_setup._ConnectedUserSession(
            sid="qr-live",
            session_hash="qr-hash",
            client=fake_live_client,
            user_info={"id": 4242, "username": "qr_tester", "first_name": "QrUser", "phone": ""},
            channels_cache=[{"id": -100101, "title": "My Broadcast", "username": "", "type": "channel", "is_creator": True, "is_admin": True, "already_registered": False}],
        )

        async def _run():
            with (
                patch.object(channel_setup, "Client", _FakeQrClient),
                patch.object(channel_setup, "connect_user_session", AsyncMock(return_value=fake_sess)) as mock_conn,
                patch.object(channel_setup, "send_user_rich", _fake_send_user_rich),
            ):
                st = await channel_setup.start_qr_login()
                self.assertEqual(st["status"], "pending")
                self.assertTrue(st["qr_url"].startswith("tg://login?token="))
                self.assertIn("<svg", st["qr_svg"])

                done = await channel_setup.poll_qr_login(st["qr_id"])
                self.assertEqual(done["status"], "authorized")
                self.assertTrue(done["connected"])
                self.assertTrue(done["saved_notified"])
                self.assertEqual(done["saved_mode"], "rich")
                self.assertEqual(done["user"]["username"], "qr_tester")
                mock_conn.assert_awaited_once_with("EXPORTED_WZ_SESSION_STRING_ABC")

        asyncio.run(_run())
        self.assertEqual(len(saved_calls), 1)
        _cl, chat_id, rich_msg, fallback_html = saved_calls[0]
        self.assertEqual(chat_id, "me")
        self.assertIsInstance(rich_msg, types.InputRichMessage)
        self.assertIn("EXPORTED_WZ_SESSION_STRING_ABC", fallback_html)


if __name__ == "__main__":
    unittest.main()
