import asyncio
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from pyrogram import types

from tgstream.handlers import status as status_mod


class TestInteractiveJumpPicker(unittest.TestCase):
    def setUp(self):
        status_mod.jump_sessions.clear()
        status_mod.remote_intervals.clear()

    def tearDown(self):
        for k in list(status_mod.jump_sessions.keys()):
            status_mod._cleanup_jump_session(k)
        status_mod.remote_intervals.clear()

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
                self.assertEqual(pdata["thumb_url"], f"/api/admin/channel/{cid}/message/{target_mid}/thumb")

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


if __name__ == "__main__":
    unittest.main()
