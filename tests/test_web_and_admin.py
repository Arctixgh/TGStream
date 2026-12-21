import asyncio
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from types import SimpleNamespace
from unittest.mock import patch

import uvicorn

from tgstream.config import Telegram
from tgstream.helpers import admin_web, web_server
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import _file_handler


class TestWebAndAdmin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = uvicorn.Config(web_server.app, host="127.0.0.1", port=8895, log_level="warning")
        cls.srv = web_server._NoSignalServer(cls.cfg)
        cls.thread = threading.Thread(target=cls.srv.run, daemon=True)
        cls.thread.start()
        import time

        for _ in range(100):
            if cls.srv.started:
                break
            time.sleep(0.05)
        assert cls.srv.started, "Test Uvicorn server failed to start"
        cls.base = "http://127.0.0.1:8895"

    @classmethod
    def tearDownClass(cls):
        cls.srv.should_exit = True
        cls.thread.join(timeout=5)

    def setUp(self):
        admin_web._login_failures.clear()
        admin_web._login_locked_until.clear()

    def test_config_and_logger_hardening(self):
        self.assertGreaterEqual(len(Telegram.ADMIN_SESSION_SECRET), 32)
        self.assertNotEqual(Telegram.ADMIN_SESSION_SECRET, "tgstream-admin-secret-WU9gRRrh42caUoO1")
        self.assertIsInstance(_file_handler, RotatingFileHandler)

        cors = [m for m in web_server.app.user_middleware if m.cls.__name__ == "CORSMiddleware"]
        self.assertTrue(cors)
        self.assertFalse(cors[0].kwargs.get("allow_credentials", True))

    def test_templates_assets_and_js_syntax(self):
        node = shutil.which("node") or r"C:\Program Files\nodejs\node.EXE"
        if not os.path.exists(node):
            self.skipTest("node executable not available for JS check")

        for url in ("/", "/hls", "/admin", "/assets/theme.css", "/assets/common.js"):
            with urllib.request.urlopen(self.base + url) as r:
                self.assertEqual(r.status, 200)
                body = r.read().decode("utf-8")
                self.assertNotRegex(body, r"__[A-Z0-9_]+__")
                if url in ("/", "/hls"):
                    self.assertIn("Live HLS Studio Player", body)
                    self.assertIn("chLogoCache", body)
                if url == "/assets/common.js":
                    for k in (
                        "classic_dark", "graphite_amber", "amoled_midnight", "obsidian_emerald",
                        "royal_violet", "slate_ocean", "tiffany_noir", "carbon_crimson",
                        "phantom_blue", "onyx_copper", "midnight_plum", "high_contrast",
                        "amber_terminal", "synthwave", "solarized_dark", "ocean_deep", "forest_pine",
                        "fresh_canopy", "forest_moss", "mocha_roast", "sandstone",
                        "slate_graphite", "burgundy_velvet", "arctic_dusk", "deep_teal",
                        "charcoal_violet", "ember_glow", "nord", "dracula", "gruvbox_dark",
                        "catppuccin_mocha", "tokyo_night", "rose_pine", "one_dark",
                        "everforest", "kanagawa", "aurora", "bordeaux", "espresso",
                        "minimal_white", "rose_quartz", "daylight_sky", "sage_linen",
                        "golden_hour", "lavender_haze", "arctic_mist", "peach_blossom",
                        "ocean_breeze", "warm_ivory", "catppuccin_latte", "solarized_light",
                        "dawn", "sand_dune", "sky_breeze",
                    ):
                        self.assertIn(k, body)
                if url in ("/", "/hls", "/admin"):
                    for js in re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", body):
                        if not js.strip():
                            continue
                        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                            tf.write(js)
                            path = tf.name
                        try:
                            res = subprocess.run([node, "--check", path], capture_output=True, text=True)
                            self.assertEqual(res.returncode, 0, res.stderr)
                        finally:
                            os.unlink(path)

        # Also validate authenticated Admin Console HTML & inline JS syntax
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        login_req = urllib.request.Request(
            self.base + "/api/admin/login",
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
        )
        with opener.open(login_req) as r:
            self.assertEqual(r.status, 200)
        with opener.open(self.base + "/admin") as r:
            self.assertEqual(r.status, 200)
            console_html = r.read().decode("utf-8")
            self.assertIn("Admin Console", console_html)
            self.assertNotRegex(console_html, r"__[A-Z0-9_]+__")
            for js in re.findall(r"<script(?:\s+[^>]*)?>([\s\S]*?)</script>", console_html):
                if not js.strip():
                    continue
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                    tf.write(js)
                    path = tf.name
                try:
                    res = subprocess.run([node, "--check", path], capture_output=True, text=True)
                    self.assertEqual(res.returncode, 0, res.stderr)
                finally:
                    os.unlink(path)

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/assets/..%2Fconfig.py")
        self.assertIn(ctx.exception.code, (400, 404))

    def test_auth_login_rate_limit_and_logout(self):
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(self.base + "/api/admin/overview")
        self.assertEqual(ctx.exception.code, 401)

        # Trigger rate-limit after 5 failed attempts
        for _ in range(5):
            req = urllib.request.Request(
                self.base + "/api/admin/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": "bad", "password": "bad"}).encode("utf-8"),
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req)
            self.assertEqual(ctx.exception.code, 401)

        req_locked = urllib.request.Request(
            self.base + "/api/admin/login",
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps(
                {"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}
            ).encode("utf-8"),
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(req_locked)
        self.assertEqual(ctx.exception.code, 429)
        self.assertIn("Retry-After", ctx.exception.headers)

        # Clear lock and perform valid login -> console -> logout
        admin_web._clear_login_failures("127.0.0.1")
        req_ok = urllib.request.Request(
            self.base + "/api/admin/login",
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps(
                {"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}
            ).encode("utf-8"),
        )
        with opener.open(req_ok) as r:
            self.assertEqual(r.status, 200)

        with opener.open(self.base + "/admin") as r:
            body = r.read().decode("utf-8")
            self.assertIn("Admin Console", body)
            self.assertIn("channels-grid", body)
            self.assertIn("ch-breakdown", body)
            self.assertIn("syncChannelCover", body)
            self.assertIn("syncChannelAvatar", body)
            self.assertIn("pl-avatar", body)
            self.assertIn("pl-auto-btn", body)
            self.assertIn("pl-stats-grid", body)
            self.assertIn("pl-track-card", body)
            self.assertIn("pl-ranges-panel", body)
            self.assertIn("jumpToCurrentPlaylistPage", body)
            self.assertIn("seekTo", body)
            self.assertIn("seekDelta", body)
            self.assertIn("jm-seek-preview-btn", body)
            self.assertIn("previewJumpFrame", body)
            self.assertIn("startSeekDrag", body)
            self.assertIn("toggleSeekConfirm", body)
            self.assertIn("SEEK_COOLDOWN_MS", body)
            self.assertIn("seek-thumb", body)
            self.assertIn("jm-start-at", body)

        with opener.open(self.base + "/api/admin/overview") as r:
            ov = json.loads(r.read().decode("utf-8"))
            self.assertIn("system", ov)

        req_logout = urllib.request.Request(self.base + "/api/admin/logout", method="POST", data=b"")
        with opener.open(req_logout) as r:
            self.assertEqual(r.status, 200)

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(self.base + "/api/admin/overview")
        self.assertEqual(ctx.exception.code, 401)

    def test_log_tailing_truncation_and_filtering(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = os.path.join(tmpdir, "big.log")
            pad_line = ("[17-Dec-26 07:00:00 PM] [INFO] app:1 - " + ("X" * 180) + "\n").encode("utf-8")
            with open(log_file, "wb") as f:
                # Write > 1.2 MB
                for _ in range(6000):
                    f.write(pad_line)
                f.write(b"[17-Dec-26 07:10:00 PM] [WARNING] app:2 - Minor warning\n")
                f.write(b"[17-Dec-26 07:10:01 PM] [ERROR] app:3 - Fatal test error\n")

            res_all = admin_web._read_log_page(log_file, mode="all", page=0, per_page=20)
            self.assertTrue(res_all["truncated"])
            self.assertGreaterEqual(res_all["errors"], 1)
            self.assertGreaterEqual(res_all["warnings"], 1)
            self.assertIn("Fatal test error", res_all["lines"][-1])

            res_err = admin_web._read_log_page(log_file, mode="err", page=0, per_page=20)
            self.assertEqual(len(res_err["lines"]), 2)

    def test_admin_seek_and_jump_start_at_endpoints(self):
        cid = -100555
        recorded = []

        class _FakeCtrl:
            playlist_managers = {cid: SimpleNamespace(channel_name="SeekCh")}

            def status(self, _cid):
                return {
                    "playback": {"elapsed_sec": 45.0, "duration_sec": 300.0},
                    "stream": {"msg_id": 10},
                }

            def seek(self, _cid, seconds=None, delta=None):
                recorded.append(("seek", _cid, seconds, delta))
                if delta is not None:
                    return 45.0 + float(delta)
                return float(seconds or 0.0)

            def play_now(self, _cid, msg_id, start_at=0.0):
                recorded.append(("play_now", _cid, msg_id, start_at))
                return msg_id == 10

        fake_ctrl = _FakeCtrl()

        async def run():
            with (
                patch.object(admin_web, "_ctrl", lambda: fake_ctrl),
                patch.object(admin_web, "_build_overview", lambda: {"ok": True}),
            ):
                r1 = await admin_web.admin_channel_seek(
                    cid, admin_web.SeekPayload(position="50%"), "admin"
                )
                d1 = json.loads(r1.body.decode("utf-8"))
                self.assertEqual(d1["seek_sec"], 150.0)
                self.assertEqual(d1["seek_label"], "2:30")

                r2 = await admin_web.admin_channel_seek(
                    cid, admin_web.SeekPayload(delta=-30.0), "admin"
                )
                d2 = json.loads(r2.body.decode("utf-8"))
                self.assertEqual(d2["seek_sec"], 15.0)

                r3 = await admin_web.admin_channel_jump(
                    cid,
                    admin_web.JumpPayload(msg_id=10, position="01:30", duration_sec=300.0),
                    "admin",
                )
                d3 = json.loads(r3.body.decode("utf-8"))
                self.assertEqual(d3["start_at"], 90.0)

        asyncio.run(run())
        self.assertEqual(
            recorded,
            [
                ("seek", cid, 150.0, None),
                ("seek", cid, None, -30.0),
                ("play_now", cid, 10, 90.0),
            ],
        )

    def test_admin_seek_preview_accepts_position_target(self):
        cid = -100555
        preview_calls = []
        client = object()
        message = SimpleNamespace(
            document=None,
            photo=None,
            video=SimpleNamespace(duration=300, file_name="test.mp4"),
            audio=None,
            voice=None,
            video_note=None,
            sticker=None,
            animation=None,
        )

        class _FakeCtrl:
            playlist_managers = {cid: object()}

            def status(self, _cid):
                return {"playback": {"msg_id": 10}}

        async def fetch_message(_cid, _msg_id):
            return message, client

        async def extract_preview(**kwargs):
            preview_calls.append(kwargs)
            return os.path.abspath(__file__)

        async def run():
            with (
                patch.object(admin_web, "_ctrl", lambda: _FakeCtrl()),
                patch.object(admin_web, "_fetch_admin_channel_message", fetch_message),
                patch.object(admin_web, "extract_seek_preview", extract_preview),
                patch.object(admin_web, "schedule_log_alert"),
                patch.object(ClientManager, "multi_clients", {}),
            ):
                response = await admin_web.admin_channel_seek_preview(
                    cid, msg_id=10, position="50%", _="admin"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(preview_calls[-1]["seek_seconds"], 150.0)

                with self.assertRaises(admin_web.HTTPException) as ctx:
                    await admin_web.admin_channel_seek_preview(
                        cid, msg_id=10, position="not-a-time", _="admin"
                    )
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertEqual(len(preview_calls), 1)

        asyncio.run(run())

    def test_admin_seek_preview_rejects_removed_channel(self):
        class _FakeCtrl:
            playlist_managers = {}

            def status(self, _cid):
                raise AssertionError("status must not be queried for a removed channel")

        async def run():
            with patch.object(admin_web, "_ctrl", lambda: _FakeCtrl()):
                with self.assertRaises(admin_web.HTTPException) as ctx:
                    await admin_web.admin_channel_seek_preview(
                        -100555, msg_id=10, seconds=30.0, _="admin"
                    )
                self.assertEqual(ctx.exception.status_code, 404)

        asyncio.run(run())

    def test_client_manager_creates_missing_session_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_dir = os.path.join(tmpdir, "nested", "session")
            self.assertFalse(os.path.exists(missing_dir))
            orig_dir = ClientManager.SESSION_DIR
            try:
                ClientManager.SESSION_DIR = missing_dir
                with patch.object(Telegram, "API_ID", 12345), patch.object(Telegram, "API_HASH", "0123456789abcdef"):
                    client = ClientManager._make_live_client("tgStream-Test", "12345:TEST")
                self.assertTrue(os.path.isdir(missing_dir))
                self.assertEqual(client.name, f"{missing_dir}/tgStream-Test")
            finally:
                ClientManager.SESSION_DIR = orig_dir


if __name__ == "__main__":
    unittest.main()
