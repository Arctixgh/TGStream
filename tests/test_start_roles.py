import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from tgstream.config import Telegram
from tgstream.content import PRISMPLAY_TEXT
from tgstream.handlers import start as start_mod
from tgstream.handlers import status as status_mod
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.utils.prismplay import prismplay_link


def _flatten_rich_text(rich_msg) -> str:
    parts = []
    for blk in (getattr(rich_msg, "blocks", None) or []):
        for attr in ("text", "title", "caption", "code"):
            v = getattr(blk, attr, None)
            if v is not None:
                parts.append(str(v))
        for row in (getattr(blk, "rows", None) or []):
            for cell in row:
                parts.append(str(getattr(cell, "text", cell)))
    return "\n".join(parts)


def _btn_texts_and_urls(markup):
    if not markup:
        return [], []
    btns = [b for row in markup.inline_keyboard for b in row]
    return [b.text for b in btns], [getattr(b, "url", None) for b in btns if getattr(b, "url", None)]


def _btn_copy_texts(markup):
    if not markup:
        return []
    return [
        button.copy_text.text
        for row in markup.inline_keyboard
        for button in row
        if getattr(button, "copy_text", None) is not None
    ]


class TestStartAndHelpRoles(unittest.TestCase):
    def setUp(self):
        self._orig_owner = Telegram.OWNER_ID
        self._orig_auth = list(Telegram.AUTHORIZED_USERS)
        self._orig_bot = ClientManager.bot
        self._orig_helper = ClientManager.helper
        self._orig_bname = ClientManager.BNAME
        self._orig_hname = ClientManager.HNAME
        Telegram.OWNER_ID = 1001
        Telegram.AUTHORIZED_USERS = [2002]
        ClientManager.BNAME = "main_test_bot"
        ClientManager.HNAME = "helper_test_bot"
        ClientManager.bot = SimpleNamespace(name="main")
        ClientManager.helper = SimpleNamespace(name="helper")

    def tearDown(self):
        Telegram.OWNER_ID = self._orig_owner
        Telegram.AUTHORIZED_USERS = self._orig_auth
        ClientManager.bot = self._orig_bot
        ClientManager.helper = self._orig_helper
        ClientManager.BNAME = self._orig_bname
        ClientManager.HNAME = self._orig_hname

    def test_role_classification(self):
        self.assertEqual(start_mod.get_user_role(1001), "owner")
        self.assertEqual(start_mod.get_user_role(2002), "authorized")
        self.assertEqual(start_mod.get_user_role(9999), "guest")
        self.assertEqual(start_mod.get_user_role(None), "guest")

    def test_prismplay_link_encodes_nested_url_query(self):
        self.assertEqual(
            prismplay_link("stream", "https://example.com/video.mp4?token=abc&t=120"),
            "prismplay://stream?url=https%3A%2F%2Fexample.com%2Fvideo.mp4%3Ftoken%3Dabc%26t%3D120",
        )

    def test_start_and_help_tailored_per_role(self):
        with patch.object(start_mod.web_server, "get_base_urls", return_value=("http://127.0.0.1:8080", "http://192.168.1.50:8080")):
            # Owner sees Admin Web UI + Admin Panel button
            owner_rich = start_mod._build_start_main_rich("Boss", role="owner")
            owner_kb = start_mod._build_start_main_buttons(role="owner")
            owner_helper_kb = start_mod._build_start_helper_buttons(role="owner")
            owner_txt = _flatten_rich_text(owner_rich)
            _, owner_urls = _btn_texts_and_urls(owner_kb)
            self.assertIn("http://192.168.1.50:8080/admin", owner_txt)
            self.assertIn("http://192.168.1.50:8080/admin", owner_urls)
            self.assertIn("http://192.168.1.50:8080/playlist.m3u", _btn_copy_texts(owner_kb))
            self.assertIn(
                "http://192.168.1.50:8080/playlist.m3u",
                _btn_copy_texts(owner_helper_kb),
            )
            self.assertIn(
                "http://192.168.1.50:8080/open/prismplay/playlist",
                owner_urls,
            )

            owner_help = _flatten_rich_text(start_mod._build_help_main_rich(role="owner"))
            self.assertIn("/addchannel", owner_help)
            owner_h_help = _flatten_rich_text(start_mod._build_help_helper_rich(role="owner"))
            self.assertIn("/speed", owner_h_help)

            # Authorized user does NOT see /admin link, Admin Panel button, or Owner-only commands
            auth_rich = start_mod._build_start_main_rich("Mod", role="authorized")
            auth_kb = start_mod._build_start_main_buttons(role="authorized")
            auth_helper_kb = start_mod._build_start_helper_buttons(role="authorized")
            auth_txt = _flatten_rich_text(auth_rich)
            auth_btn_txt, auth_urls = _btn_texts_and_urls(auth_kb)
            self.assertNotIn("/admin", auth_txt)
            self.assertFalse(any("/admin" in u for u in auth_urls))
            self.assertFalse(any("Admin Panel" in t for t in auth_btn_txt))
            self.assertIn("http://192.168.1.50:8080/playlist.m3u", _btn_copy_texts(auth_kb))
            self.assertIn(
                "http://192.168.1.50:8080/playlist.m3u",
                _btn_copy_texts(auth_helper_kb),
            )
            self.assertIn("http://192.168.1.50:8080/", auth_urls)
            self.assertIn(
                "http://192.168.1.50:8080/open/prismplay/playlist",
                auth_urls,
            )

            auth_help = _flatten_rich_text(start_mod._build_help_main_rich(role="authorized"))
            self.assertIn("/control", auth_help)
            self.assertNotIn("/addchannel", auth_help)
            auth_h_help = _flatten_rich_text(start_mod._build_help_helper_rich(role="authorized"))
            self.assertIn("/ask", auth_h_help)
            self.assertNotIn("/load", auth_h_help)

            # Guest / anyone does NOT see /admin link, Helper Bot button, or control/owner commands
            for fn_rich, fn_kb in (
                (start_mod._build_start_main_rich, start_mod._build_start_main_buttons),
                (start_mod._build_start_helper_rich, start_mod._build_start_helper_buttons),
            ):
                g_txt = _flatten_rich_text(fn_rich("Stranger", role="guest"))
                g_btn_txt, g_urls = _btn_texts_and_urls(fn_kb(role="guest"))
                self.assertNotIn("/admin", g_txt)
                self.assertFalse(any("/admin" in u for u in g_urls))
                self.assertFalse(any("Admin Panel" in t for t in g_btn_txt))
                if fn_kb is start_mod._build_start_main_buttons:
                    self.assertIn(
                        "http://192.168.1.50:8080/playlist.m3u",
                        _btn_copy_texts(fn_kb(role="guest")),
                    )
                    self.assertIn(
                        "http://192.168.1.50:8080/open/prismplay/playlist",
                        g_urls,
                    )
                else:
                    self.assertFalse(_btn_copy_texts(fn_kb(role="guest")))

            g_help = _flatten_rich_text(start_mod._build_help_main_rich(role="guest"))
            self.assertIn("/start", g_help)
            self.assertNotIn("/control", g_help)
            self.assertNotIn("/addchannel", g_help)
            g_h_help = _flatten_rich_text(start_mod._build_help_helper_rich(role="guest"))
            self.assertNotIn("/speed", g_h_help)
            self.assertNotIn("/ask", g_h_help)

    def test_handlers_and_help_callback_respect_user_role(self):
        async def run():
            replies = []
            edits = []

            async def _fake_reply(_msg, rich, reply_markup=None):
                replies.append((rich, reply_markup))

            async def _fake_edit(_msg, rich, reply_markup=None):
                edits.append((rich, reply_markup))

            guest_msg = SimpleNamespace(from_user=SimpleNamespace(id=9999, first_name="Public"))
            owner_msg = SimpleNamespace(from_user=SimpleNamespace(id=1001, first_name="Boss"))
            guest_q = SimpleNamespace(data="help", message=SimpleNamespace(), from_user=SimpleNamespace(id=9999, first_name="Public"), answer=AsyncMock())

            with (
                patch.object(start_mod, "reply_rich", AsyncMock(side_effect=_fake_reply)),
                patch.object(start_mod, "edit_rich", AsyncMock(side_effect=_fake_edit)),
                patch.object(start_mod.web_server, "get_base_urls", return_value=("http://127.0.0.1:8080", "http://192.168.1.50:8080")),
            ):
                await start_mod.start_handler_main.__wrapped__(ClientManager.bot, guest_msg)
                await start_mod.start_handler_main.__wrapped__(ClientManager.bot, owner_msg)
                await start_mod.help_callback.__wrapped__(ClientManager.bot, guest_q)
                guest_q.data = "help_back"
                await start_mod.help_callback.__wrapped__(ClientManager.bot, guest_q)

            self.assertNotIn("/admin", _flatten_rich_text(replies[0][0]))
            self.assertIn("/admin", _flatten_rich_text(replies[1][0]))
            self.assertNotIn("/control", _flatten_rich_text(edits[0][0]))
            self.assertNotIn("/admin", _flatten_rich_text(edits[1][0]))

        asyncio.run(run())

    def test_streams_cmd_hides_admin_link_from_non_owner(self):
        fake_ctrl = SimpleNamespace(
            playlist_managers={-1001: SimpleNamespace()},
            status=lambda _cid: {
                "controller": {"running": True, "paused": False},
                "stream": {"running": True},
                "playlist": {"channel_name": "Ch1"},
                "player": {"current_index": 0, "playlist_size": 10},
            },
        )

        async def run():
            replies = []

            async def _fake_reply(_msg, rich, reply_markup=None):
                replies.append((rich, reply_markup))

            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", AsyncMock(side_effect=_fake_reply)),
                patch.object(status_mod.web_server, "get_base_urls", return_value=("http://127.0.0.1:8080", "http://192.168.1.50:8080")),
            ):
                await status_mod.streams_cmd.__wrapped__(None, SimpleNamespace(from_user=SimpleNamespace(id=2002)))
                await status_mod.streams_cmd.__wrapped__(None, SimpleNamespace(from_user=SimpleNamespace(id=1001)))

            auth_txt = _flatten_rich_text(replies[0][0])
            auth_btn_text, auth_urls = _btn_texts_and_urls(replies[0][1])
            self.assertNotIn("/admin", auth_txt)
            self.assertFalse(any("/admin" in u for u in auth_urls))
            self.assertIn(
                "http://192.168.1.50:8080/playlist.m3u",
                _btn_copy_texts(replies[0][1]),
            )
            self.assertIn(PRISMPLAY_TEXT["telegram_stream_button"].format(channel="Ch1"), auth_btn_text)
            self.assertIn(
                "http://192.168.1.50:8080/open/prismplay/stream/-1001",
                auth_urls,
            )
            self.assertIn(
                "http://192.168.1.50:8080/open/prismplay/playlist",
                auth_urls,
            )

            own_txt = _flatten_rich_text(replies[1][0])
            _, own_urls = _btn_texts_and_urls(replies[1][1])
            self.assertIn("/admin", own_txt)
            self.assertTrue(any("/admin" in u for u in own_urls))
            self.assertIn(
                "http://192.168.1.50:8080/playlist.m3u",
                _btn_copy_texts(replies[1][1]),
            )

        asyncio.run(run())

    def test_worker_start_handler_shows_worker_purpose_and_stats(self):
        async def run():
            replies = []

            async def _fake_reply(_msg, rich, reply_markup=None):
                replies.append((rich, reply_markup))

            worker = SimpleNamespace(me=SimpleNamespace(username="worker1_bot"))
            guest_msg = SimpleNamespace(from_user=SimpleNamespace(id=9999, first_name="Alex"))
            auth_msg = SimpleNamespace(from_user=SimpleNamespace(id=2002, first_name="Mod"))
            owner_msg = SimpleNamespace(from_user=SimpleNamespace(id=1001, first_name="Boss"))

            orig_multi = dict(ClientManager.multi_clients)
            orig_dc = dict(ClientManager.client_dc_map)
            orig_loads = dict(ClientManager.work_loads)
            try:
                ClientManager.multi_clients = {2: worker}
                ClientManager.client_dc_map = {2: 5}
                ClientManager.work_loads = {2: 3}
                with patch.object(start_mod, "reply_rich", AsyncMock(side_effect=_fake_reply)):
                    await start_mod.start_handler_worker.__wrapped__(worker, guest_msg)
                    await start_mod.start_handler_worker.__wrapped__(worker, auth_msg)
                    await start_mod.start_handler_worker.__wrapped__(worker, owner_msg)
            finally:
                ClientManager.multi_clients = orig_multi
                ClientManager.client_dc_map = orig_dc
                ClientManager.work_loads = orig_loads

            self.assertEqual(len(replies), 3)

            guest_txt = _flatten_rich_text(replies[0][0])
            _, guest_urls = _btn_texts_and_urls(replies[0][1])
            self.assertIn("background worker bot", guest_txt)
            self.assertNotIn("DC 5", guest_txt)
            self.assertNotIn("Active Load", guest_txt)
            self.assertIn("https://t.me/main_test_bot", guest_urls)
            self.assertNotIn("https://t.me/helper_test_bot", guest_urls)

            auth_txt = _flatten_rich_text(replies[1][0])
            _, auth_urls = _btn_texts_and_urls(replies[1][1])
            self.assertIn("Worker #2", auth_txt)
            self.assertNotIn("DC 5", auth_txt)
            self.assertIn("https://t.me/main_test_bot", auth_urls)
            self.assertIn("https://t.me/helper_test_bot", auth_urls)

            owner_txt = _flatten_rich_text(replies[2][0])
            _, owner_urls = _btn_texts_and_urls(replies[2][1])
            self.assertIn("Worker #2", owner_txt)
            self.assertIn("DC 5", owner_txt)
            self.assertIn("Active Load", owner_txt)
            self.assertIn("parallel media downloading", owner_txt)
            self.assertIn("https://t.me/main_test_bot", owner_urls)
            self.assertIn("https://t.me/helper_test_bot", owner_urls)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
