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
from pathlib import Path
from logging.handlers import RotatingFileHandler
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import uvicorn

from tgstream.config import Telegram
from tgstream.content import PRISMPLAY_TEXT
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

    def test_base_url_config_override(self):
        with patch.object(Telegram, "BASE_URL", "https://streams.example.com"):
            local_base, network_base = web_server.get_base_urls()
        self.assertEqual(local_base, f"http://127.0.0.1:{web_server.ACTIVE_PORT}")
        self.assertEqual(network_base, "https://streams.example.com")

    def test_config_and_logger_hardening(self):
        self.assertGreaterEqual(len(Telegram.ADMIN_SESSION_SECRET), 32)
        self.assertNotEqual(Telegram.ADMIN_SESSION_SECRET, "tgstream-admin-secret-WU9gRRrh42caUoO1")
        self.assertIsInstance(_file_handler, RotatingFileHandler)

        cors = [m for m in web_server.app.user_middleware if m.cls.__name__ == "CORSMiddleware"]
        self.assertTrue(cors)
        self.assertFalse(cors[0].kwargs.get("allow_credentials", True))
        sessions = [m for m in web_server.app.user_middleware if m.cls.__name__ == "SessionMiddleware"]
        self.assertEqual(sessions[0].kwargs.get("max_age"), 8 * 60 * 60)
        self.assertEqual(sessions[0].kwargs.get("same_site"), "lax")
        self.assertEqual(sessions[0].kwargs.get("session_cookie"), "tgstream_admin")
        self.assertEqual(sessions[0].kwargs.get("https_only"), Telegram.ADMIN_COOKIE_SECURE)

    def test_web_server_rejects_weak_admin_credentials(self):
        with (
            patch.object(Telegram, "ADMIN_USING_DEFAULT_CREDS", True),
            patch.object(Telegram, "ADMIN_PASSWORD", "a-strong-password"),
            self.assertRaises(RuntimeError),
        ):
            web_server._validate_admin_credentials()

        with (
            patch.object(Telegram, "ADMIN_USING_DEFAULT_CREDS", False),
            patch.object(Telegram, "ADMIN_PASSWORD", "short-pass"),
            self.assertRaises(RuntimeError),
        ):
            web_server._validate_admin_credentials()

        with (
            patch.object(Telegram, "ADMIN_USERNAME", " "),
            patch.object(Telegram, "ADMIN_USING_DEFAULT_CREDS", False),
            patch.object(Telegram, "ADMIN_PASSWORD", "a-strong-password"),
            self.assertRaises(RuntimeError),
        ):
            web_server._validate_admin_credentials()

        with (
            patch.object(Telegram, "ADMIN_USING_DEFAULT_CREDS", False),
            patch.object(Telegram, "ADMIN_PASSWORD", "a-strong-password"),
        ):
            web_server._validate_admin_credentials()

    def test_web_server_logs_invalid_credentials_without_raising(self):
        with (
            patch.object(Telegram, "ADMIN_USING_DEFAULT_CREDS", True),
            patch.object(Telegram, "ADMIN_PASSWORD", "a-strong-password"),
            self.assertLogs(web_server.LOGGER.name, level="ERROR") as logs,
        ):
            asyncio.run(web_server.start_web_server())

        self.assertIn("Web server startup skipped", logs.output[0])
        self.assertIn("Admin web credentials are unsafe", logs.output[0])

    def test_admin_console_empty_channel_states(self):
        html = admin_web._render_html("admin_console.html")
        core_js = (web_server.WEB_DIR / "scripts" / "admin" / "core.js").read_text(encoding="utf-8")
        channels_js = (web_server.WEB_DIR / "scripts" / "admin" / "channels.js").read_text(encoding="utf-8")
        playlists_js = (web_server.WEB_DIR / "scripts" / "admin" / "playlists.js").read_text(encoding="utf-8")
        admin_css = (web_server.WEB_DIR / "styles" / "admin.css").read_text(encoding="utf-8")

        self.assertIn('id="channel-bulk-actions" class="channel-bulk-actions" hidden', html)
        self.assertIn('id="pl-no-channels" class="card pl-no-channels"', html)
        self.assertIn("No channels configured yet", html)
        self.assertIn('id="pl-shell" class="pl-shell" hidden', html)
        self.assertIn("bulkActions.hidden = chList.length === 0", core_js)
        self.assertIn('document.getElementById("pl-no-channels").hidden = hasChannels', playlists_js)
        self.assertIn('<span class="kv-key">Size</span>', channels_js)
        self.assertIn('<span class="kv-key">Speed</span>', channels_js)
        self.assertIn(".jump-row {", admin_css)
        self.assertIn("margin-top: auto;", admin_css)
        self.assertIn("align-items: start;", admin_css)
        self.assertIn("white-space: normal;", admin_css)
        self.assertIn("overflow-wrap: anywhere;", admin_css)
        self.assertIn("kv-ends", channels_js)
        self.assertIn("kv-access", channels_js)
        self.assertIn("white-space: nowrap;", admin_css)
        self.assertIn("const combinedState = isSchedulePaused", channels_js)
        self.assertIn("Scheduled off-hours; channel is sleeping until a viewer connects", channels_js)
        self.assertIn('isScheduled && isSleeping ? "scheduled-sleeping"', channels_js)
        self.assertIn('"scheduled-paused"', channels_js)
        self.assertIn('.card[data-state="scheduled-paused"] {\n  border-top: 3px solid #a855f7;', admin_css)
        self.assertIn('#channels-grid .card[data-state="scheduled-paused"] {\n  border-top: 1px solid var(--border-subtle);\n  border-left-color: #a855f7;', admin_css)
        self.assertIn('.card[data-state="scheduled-sleeping"]', admin_css)
        hls_js = (web_server.WEB_DIR / "scripts" / "hls.js").read_text(encoding="utf-8")
        theme_css = (web_server.WEB_DIR / "styles" / "theme.css").read_text(encoding="utf-8")
        self.assertIn('const badgeLabel = isSchedulePaused', hls_js)
        self.assertIn(".badge.scheduled-sleeping", theme_css)
        self.assertIn(".badge.scheduled-paused { color: #d8b4fe;", theme_css)
        self.assertIn(".badge.paused { color: var(--amber);", theme_css)
        hls_css = (web_server.WEB_DIR / "styles" / "hls.css").read_text(encoding="utf-8")
        self.assertIn('card[data-state="scheduled-sleeping"]', hls_css)
        self.assertIn('card[data-state="scheduled-paused"] {\n  border-left: 3px solid #a855f7;', hls_css)
        self.assertIn('card[data-state="buffering"]', hls_css)
        self.assertIn('card[data-state="idle"]', hls_css)
        self.assertIn('card[data-state="scheduled-sleeping"]', admin_css)

    def test_admin_console_configured_channels_section(self):
        html = admin_web._render_html("admin_console.html")

        channels_script = html.index("/assets/scripts/admin/channels.js")
        picker_script = html.index("/assets/scripts/admin/channel_picker.js")
        playlists_script = html.index("/assets/scripts/admin/playlists.js")
        self.assertLess(channels_script, picker_script)
        self.assertLess(picker_script, playlists_script)
        self.assertIn('class="channel-picker-trigger" id="configured-channel-trigger"', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn('id="configured-channel-menu" class="channel-picker-menu configured-channel-menu"', html)
        self.assertIn('id="configured-channel-filter" type="search"', html)
        self.assertIn("Choose Player Channels", html)

    def test_template_loader_reads_updated_template_contents(self):
        from tgstream import web as web_templates

        with tempfile.TemporaryDirectory() as temp_dir:
            template_path = os.path.join(temp_dir, "sample.html")
            with open(template_path, "w", encoding="utf-8") as template:
                template.write("old template")

            with patch.object(web_templates, "WEB_DIR", Path(temp_dir)):
                self.assertEqual(web_templates.load_template("sample.html"), "old template")
                with open(template_path, "w", encoding="utf-8") as template:
                    template.write("updated template")
                self.assertEqual(web_templates.load_template("sample.html"), "updated template")

    def test_admin_overview_includes_unique_env_channels(self):
        fake_controller = SimpleNamespace(playlist_managers={}, hls_sessions={})
        with (
            patch.object(Telegram, "CHANNELSLIST", [-100123, -100456, -100123]),
            patch.object(Telegram, "CHANNELS_DICT", {"-100123": "News"}),
            patch.object(admin_web, "_ctrl", return_value=fake_controller),
        ):
            overview = admin_web._build_overview()

        self.assertEqual(overview["configured_channels"], [-100123, -100456])
        self.assertEqual(overview["channels_dict"], {"-100123": "News"})
        self.assertEqual(overview["channels"], [])

    def test_admin_overview_marks_playlist_scheduled_off(self):
        cid = -100123
        pm = SimpleNamespace(
            running=True,
            _paused=True,
            schedule={"enabled": True, "start_at": "09:00", "pause_at": "22:00"},
            get_failed_tracks=lambda: [],
        )
        fake_controller = SimpleNamespace(
            playlist_managers={cid: pm},
            hls_sessions={},
            last_client={},
            status=lambda _cid: {
                "controller": {"running": False, "paused": False, "paused_idle": False},
                "stream": {},
                "playback": {},
                "player": {},
                "playlist": {"state": "paused", "channel_name": "Scheduled Channel"},
                "schedule": pm.schedule,
            },
        )
        with (
            patch.object(admin_web, "_ctrl", return_value=fake_controller),
            patch.object(web_server, "get_base_urls", return_value=("http://localhost", None)),
            patch.object(web_server, "_is_channel_scheduled_off", return_value=True),
            patch.object(web_server, "_classify_stream_state", return_value="scheduled"),
            patch.object(web_server, "_is_playback_allowed", return_value=False),
            patch.object(admin_web, "_sample_metrics", return_value=[]),
        ):
            overview = admin_web._build_overview()

        self.assertTrue(overview["channels"][0]["playlist"]["scheduled_off"])

    def test_admin_pause_on_stopped_channel_returns_explanation_without_mutating_state(self):
        cid = -100123
        fake_controller = SimpleNamespace(
            states={cid: {"running": False, "paused": False, "paused_idle": False}},
            pause=Mock(),
        )

        async def run():
            with (
                patch.object(admin_web, "_ctrl", return_value=fake_controller),
                patch.object(admin_web, "_get_pm", return_value=SimpleNamespace()),
                patch.object(admin_web, "_build_overview", return_value={"channels": []}),
            ):
                return await admin_web.admin_channel_stream(cid, "pause", "admin")

        response = asyncio.run(run())
        payload = json.loads(response.body.decode("utf-8"))
        self.assertIn("No active stream to pause", payload["message"])
        self.assertIn("schedule is unchanged", payload["message"])
        fake_controller.pause.assert_not_called()

    def test_admin_pause_handles_already_paused_and_active_channels(self):
        cid = -100123
        fake_controller = SimpleNamespace(
            states={cid: {"running": True, "paused": True, "paused_idle": False}},
            pause=Mock(),
        )

        async def run():
            with (
                patch.object(admin_web, "_ctrl", return_value=fake_controller),
                patch.object(admin_web, "_get_pm", return_value=SimpleNamespace()),
                patch.object(admin_web, "_build_overview", return_value={"channels": []}),
            ):
                paused_response = await admin_web.admin_channel_stream(cid, "pause", "admin")
                fake_controller.states[cid] = {"running": True, "paused": False, "paused_idle": False}
                active_response = await admin_web.admin_channel_stream(cid, "pause", "admin")
            return paused_response, active_response

        paused_response, active_response = asyncio.run(run())
        paused_payload = json.loads(paused_response.body.decode("utf-8"))
        active_payload = json.loads(active_response.body.decode("utf-8"))
        self.assertIn("already paused", paused_payload["message"])
        self.assertIn("Playback paused", active_payload["message"])
        fake_controller.pause.assert_called_once_with(cid)

    def test_admin_stop_still_calls_controller_stop(self):
        cid = -100123
        fake_controller = SimpleNamespace(stop=AsyncMock())

        async def run():
            with (
                patch.object(admin_web, "_ctrl", return_value=fake_controller),
                patch.object(admin_web, "_get_pm", return_value=SimpleNamespace()),
                patch.object(admin_web, "_build_overview", return_value={"channels": []}),
            ):
                return await admin_web.admin_channel_stream(cid, "stop", "admin")

        response = asyncio.run(run())
        payload = json.loads(response.body.decode("utf-8"))
        self.assertEqual(payload["action"], "stop")
        self.assertNotIn("message", payload)
        fake_controller.stop.assert_awaited_once_with(cid)

    def test_admin_restart_all_restarts_only_running_unpaused_channels(self):
        running_cid = -100123
        paused_cid = -100456
        stopped_cid = -100789
        fake_controller = SimpleNamespace(
            playlist_managers={
                running_cid: SimpleNamespace(schedule=None),
                paused_cid: SimpleNamespace(schedule=None),
                stopped_cid: SimpleNamespace(schedule=None),
            },
            states={
                running_cid: {"running": True, "paused": False, "paused_idle": False},
                paused_cid: {"running": True, "paused": True, "paused_idle": False},
                stopped_cid: {"running": False, "paused": False, "paused_idle": False},
            },
            restart=AsyncMock(),
        )

        async def run():
            with (
                patch.object(admin_web, "_ctrl", return_value=fake_controller),
                patch.object(admin_web, "_build_overview", return_value={"channels": []}),
                patch.object(admin_web, "schedule_log_alert"),
            ):
                return await admin_web.admin_all_streams("restart_all")

        response = asyncio.run(run())
        payload = json.loads(response.body.decode("utf-8"))
        self.assertTrue(payload["ok"])
        fake_controller.restart.assert_awaited_once_with(running_cid)

    def test_channel_id_parser_reads_comma_separated_env_values(self):
        from tgstream.config import (
            _parse_channel_ids,
            _parse_channel_lists,
            _parse_channel_names,
        )

        self.assertEqual(
            _parse_channel_ids("-100123, 456, invalid, -789, --999"),
            [-100123, 456, -789],
        )
        self.assertEqual(
            _parse_channel_lists("-100123, -100456", ""),
            ([-100123, -100456], []),
        )
        self.assertEqual(
            _parse_channel_lists("", "-100789"),
            ([-100789], [-100789]),
        )

    def test_channel_names_parser_requires_json_mapping_to_names(self):
        from tgstream.config import _parse_channel_names

        self.assertEqual(
            _parse_channel_names('{"-100123":"News"}'),
            {"-100123": "News"},
        )
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            _parse_channel_names("{invalid")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            _parse_channel_names('["News"]')

    def test_admin_console_playlist_channel_picker(self):
        html = admin_web._render_html("admin_console.html")
        playlists_js = (web_server.WEB_DIR / "scripts" / "admin" / "playlists.js").read_text(encoding="utf-8")

        self.assertIn('id="pl-channel-picker"', html)
        self.assertIn('aria-haspopup="listbox"', html)
        self.assertIn('id="pl-channel-menu" role="listbox"', html)
        self.assertIn('id="pl-cid" onchange="plRangesOpen=false;loadPlaylistItems(0)" hidden', html)
        self.assertIn('role="option"', playlists_js)
        self.assertIn("syncChannelAvatar(optionAvatar", playlists_js)
        self.assertIn("handlePlaylistPickerMenuKeydown", playlists_js)
        self.assertIn("selectPlaylistChannel(this.dataset.channelId)", playlists_js)

    def test_admin_console_track_queue_collapsed_by_default(self):
        from tgstream.web import load_template

        html = load_template("partials/admin/admin_tab_playlists.html")
        playlists_js = (web_server.WEB_DIR / "scripts" / "admin" / "playlists.js").read_text(encoding="utf-8")

        self.assertIn('<details class="card pl-track-queue">', html)
        self.assertIn('<summary class="pl-track-header">', html)
        self.assertNotIn('<details class="card pl-track-queue" open', html)
        self.assertIn("Browse tracks", html)
        self.assertIn("playlistQueue.open = false", playlists_js)
        self.assertIn('aria-controls="pl-ranges-panel"', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn('class="pl-page-current" id="pl-page-current"', html)

    def test_admin_login_theme_button_alignment(self):
        html = admin_web._render_html("admin_login.html")
        login_css = (web_server.WEB_DIR / "styles" / "login.css").read_text(encoding="utf-8")

        self.assertRegex(
            login_css,
            r"\.gate-topbar-inner\s*\{[^}]*display:\s*flex;[^}]*align-items:\s*center;[^}]*justify-content:\s*space-between;",
        )
        self.assertIn(".gate-top-actions", login_css)
        self.assertIn('id="theme-btn"', html)

    def test_owner_links_show_first_name_and_target_username(self):
        class _Owner:
            username = "owner_handle"
            first_name = "Alice"

        class _Bot:
            async def get_users(self, user_id):
                self.user_id = user_id
                return _Owner()

        bot = _Bot()
        with (
            patch.object(Telegram, "OWNER_ID", 123456),
            patch.object(ClientManager, "bot", bot),
            patch.object(ClientManager, "OWNER_USERNAME", None),
            patch.object(ClientManager, "OWNER_FIRST_NAME", None),
        ):
            asyncio.run(ClientManager._resolve_owner_profile())
            self.assertEqual(bot.user_id, 123456)
            self.assertEqual(ClientManager.OWNER_USERNAME, "owner_handle")
            self.assertEqual(ClientManager.OWNER_FIRST_NAME, "Alice")
            label, url = ClientManager.get_admin_link()
            self.assertEqual(label, "Alice")
            self.assertEqual(url, "https://t.me/owner_handle")

            login_html = admin_web._render_html("admin_login.html")
            self.assertIn("Alice</a>", login_html)
            self.assertIn('href="https://t.me/owner_handle"', login_html)
            self.assertNotIn("Admin ID (123456)", login_html)
            console_html = admin_web._render_html("admin_console.html")
            self.assertIn('aria-label="Open owner profile: Alice"', console_html)
            self.assertIn('<span class="owner-console-label">Alice</span>', console_html)
            self.assertIn('href="https://t.me/owner_handle"', console_html)

    def test_owner_link_falls_back_to_id_when_username_is_missing(self):
        class _Owner:
            username = None
            first_name = "Alice"

        class _Bot:
            async def get_users(self, _user_id):
                return _Owner()

        with (
            patch.object(Telegram, "OWNER_ID", 123456),
            patch.object(ClientManager, "bot", _Bot()),
            patch.object(ClientManager, "OWNER_USERNAME", None),
            patch.object(ClientManager, "OWNER_FIRST_NAME", None),
            self.assertLogs("tgstream.client", level="WARNING"),
        ):
            asyncio.run(ClientManager._resolve_owner_profile())
            label, url = ClientManager.get_admin_link()

        self.assertEqual(label, "Alice")
        self.assertEqual(url, "tg://openmessage?user_id=123456")

    def test_admin_console_parses_comma_separated_channel_ids(self):
        html = admin_web._render_html("admin_console.html")
        from tgstream.web import load_template

        channel_markup = load_template("partials/admin/admin_tab_channels.html")
        channel_js = (web_server.WEB_DIR / "scripts" / "admin" / "channels.js").read_text(encoding="utf-8")
        self.assertIn('placeholder="Channel IDs (comma-separated)"', channel_markup)
        self.assertIn('aria-label="Channel IDs, comma-separated"', channel_markup)
        parser = re.search(r"function parseChannelIds\(value\) \{[\s\S]*?\n    \}", channel_js)
        add_handler = re.search(r"async function addChannel\(e\) \{[\s\S]*?\n    \}", channel_js)
        self.assertIsNotNone(parser)
        self.assertIsNotNone(add_handler)

        node = shutil.which("node") or r"C:\Program Files\nodejs\node.EXE"
        if not os.path.exists(node):
            self.skipTest("node executable not available for JavaScript check")
        script = (
            parser.group(0)
            + "\n"
            + add_handler.group(0)
            + r"""
const assert = require("assert");
let overviewData = null;
let rendered = 0;
let toast = "";
let toastDuration = 0;
const requested = [];
const input = { value: "-1001, -1002, -1001, -1003", disabled: false };
let buttonMarkup = '<i class="fa-solid fa-plus" aria-hidden="true"></i> Add & Start';
const submitButton = {
  disabled: false,
  get innerHTML() { return buttonMarkup; },
  set innerHTML(value) { buttonMarkup = value; },
  set textContent(value) { buttonMarkup = value; },
  get textContent() { return buttonMarkup.replace(/<[^>]*>/g, ""); }
};
const form = { querySelector: () => submitButton };
const document = { getElementById: () => input };
async function api(_url, options) {
  const cid = JSON.parse(options.body).cid;
  requested.push(cid);
  if (cid === -1002) throw new Error("already registered");
  return { overview: { requested: [...requested] } };
}
function renderOverview() { rendered++; }
function showToast(message, duration) { toast = message; toastDuration = duration; }

(async () => {
  assert.deepStrictEqual(parseChannelIds("-1001, -1002, -1001"), [-1001, -1002]);
  for (const value of ["", "-1001,", "abc, -1002", "0", "9007199254740992"]) {
    assert.throws(() => parseChannelIds(value));
  }
  await addChannel({
    preventDefault() {},
    currentTarget: form
  });
  assert.deepStrictEqual(requested, [-1001, -1002, -1003]);
  assert.strictEqual(input.value, "-1002");
  assert.strictEqual(input.disabled, false);
  assert.strictEqual(submitButton.disabled, false);
  assert.strictEqual(submitButton.innerHTML, '<i class="fa-solid fa-plus" aria-hidden="true"></i> Add & Start');
  assert.strictEqual(rendered, 1);
  assert.deepStrictEqual(overviewData.requested, requested);
  assert.match(toast, /2 added; 1 failed/);
  assert.match(toast, /already registered/);
  assert.strictEqual(toastDuration, 7000);
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""
        )
        result = subprocess.run([node, "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_templates_assets_and_js_syntax(self):
        node = shutil.which("node") or r"C:\Program Files\nodejs\node.EXE"
        if not os.path.exists(node):
            self.skipTest("node executable not available for JS check")

        for url in (
            "/",
            "/hls",
            "/admin",
            "/assets/styles/theme.css",
            "/assets/styles/studio.css",
            "/assets/scripts/common.js",
            "/assets/scripts/hls.js",
        ):
            with urllib.request.urlopen(self.base + url) as r:
                self.assertEqual(r.status, 200)
                body = r.read().decode("utf-8")
                self.assertNotRegex(body, r"__[A-Z0-9_]+__")
                if url in ("/", "/hls", "/admin"):
                    self.assertNotIn("cdn.tailwindcss.com", body)
                    self.assertNotIn("fonts.googleapis.com", body)
                    self.assertIn("/assets/tgstream-icon.png", body)
                if url == "/admin":
                    self.assertIn("/assets/tgstream-wordmark.png", body)
                if url == "/assets/styles/studio.css":
                    self.assertIn("@media (max-width: 640px)", body)
                    self.assertRegex(
                        body,
                        r"\.stats-grid\s*\{\s*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\);",
                    )
                    self.assertIn(".stats-grid .stat-card.bot-stat:nth-child(-n+2) .stat-val", body)
                    self.assertRegex(body, r"\.topbar\s*\{\s*position:\s*static;")
                    self.assertRegex(body, r"\.nav-strip\s*\{\s*position:\s*sticky;\s*top:\s*6px;")
                    self.assertRegex(
                        body,
                        r"\.topbar-inner\s*\{\s*display:\s*grid;\s*grid-template-columns:\s*minmax\(0,\s*1fr\)\s+auto;",
                    )
                    self.assertIn(".stats-grid .stat-card.bot-stat:nth-child(-n+2)", body)
                    self.assertIn(".top-actions .top-action-label", body)
                    self.assertIn(".topbar-inner .brand-text", body)
                    self.assertIn("#theme-btn::after", body)
                    self.assertIn("#tab-playlists .channel-picker {", body)
                    self.assertIn(".pl-track-queue[open] > .pl-track-header", body)
                    self.assertIn(".pl-track-queue:not([open]) > .pl-track-content", body)
                    self.assertIn("#pl-page-btn.chip-btn", body)
                    self.assertIn("#pl-ranges-panel.pl-ranges-panel.open", body)
                    self.assertIn("grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr));", body)
                    self.assertIn("#login-form > .head", body)
                    self.assertIn("#login-form > .head > #theme-btn", body)
                    self.assertRegex(body, r"(?m)^\s*\.top-actions #theme-btn::after")
                    self.assertNotRegex(body, r"(?m)^\s*#theme-btn::after")
                    self.assertIn("font-size: 16px", body)
                    self.assertIn("prefers-reduced-motion", body)
                if url in ("/", "/hls"):
                    self.assertIn("Live Broadcast Hub", body)
                if url == "/assets/scripts/common.js":
                    for k in (
                        "classic_dark", "tgstream_brand", "graphite_amber", "amoled_midnight", "obsidian_emerald",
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
                    self.assertIn('const DEFAULT_THEME = "tgstream_brand"', body)
                    self.assertIn("Filter ${Object.keys(THEMES).length} themes...", body)
                if url == "/assets/scripts/hls.js":
                    self.assertIn("chLogoCache", body)
                if url.endswith(".js"):
                    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                        tf.write(body)
                        path = tf.name
                    try:
                        result = subprocess.run([node, "--check", path], capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                    finally:
                        os.unlink(path)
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

        # Validate the authenticated console markup and its separately served assets.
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
            self.assertIn("Admin Studio", console_html)
            self.assertIn('id="workers-grid"', console_html)
            self.assertIn('id="worker-load-total"', console_html)
            self.assertIn('id="access-grid" aria-live="polite"', console_html)
            self.assertIn('class="stat-card mobile-only-stat"', console_html)
            self.assertIn('id="st-channels"', console_html)
            self.assertNotIn('id="workers-body"', console_html)
            for image in ("main_bot.jpg", "helper_bot.jpg", "worker_bot.jpg"):
                self.assertIn(f"/assets/{image}?v=", console_html)
            self.assertNotRegex(console_html, r"__[A-Z0-9_]+__")
            self.assertIn("/assets/styles/admin.css", console_html)

            script_sources = {}
            for src in re.findall(r'<script\s+src="([^"]+)"', console_html):
                asset_path = src.split("?", 1)[0]
                with opener.open(self.base + asset_path) as asset_response:
                    self.assertEqual(asset_response.status, 200)
                    script = asset_response.read().decode("utf-8")
                script_sources[os.path.basename(asset_path)] = script
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                    tf.write(script)
                    path = tf.name
                try:
                    result = subprocess.run([node, "--check", path], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                finally:
                    os.unlink(path)

            self.assertLess(
                console_html.index("/assets/scripts/admin/channels.js"),
                console_html.index("/assets/scripts/admin/channel_picker.js"),
            )
            self.assertLess(
                console_html.index("/assets/scripts/admin/channel_picker.js"),
                console_html.index("/assets/scripts/admin/playlists.js"),
            )
            console_js = "\n".join(script_sources.values())
            for symbol in (
                "renderChannels",
                "renderConfiguredChannels",
                "syncChannelCover",
                "syncChannelAvatar",
                "pl-track-card",
                "jumpToCurrentPlaylistPage",
                "seekTo",
                "seekDelta",
                "previewJumpFrame",
                "startSeekDrag",
                "toggleSeekConfirm",
                "SEEK_COOLDOWN_MS",
            ):
                self.assertIn(symbol, console_js)

            with opener.open(self.base + "/assets/styles/admin.css") as asset_response:
                self.assertEqual(asset_response.status, 200)
                admin_css = asset_response.read().decode("utf-8")
            self.assertIn(".panel-section.active", admin_css)
            self.assertIn(".configured-channel-panel", admin_css)
            self.assertIn(".pl-track-queue[open]", admin_css)

        for asset_name in (
            "tgstream-icon.png",
            "tgstream-wordmark.png",
            "main_bot.jpg",
            "helper_bot.jpg",
            "worker_bot.jpg",
        ):
            with urllib.request.urlopen(f"{self.base}/assets/{asset_name}") as r:
                self.assertEqual(r.status, 200)
                if asset_name.endswith(".jpg"):
                    self.assertEqual(r.headers.get_content_type(), "image/jpeg")
                    self.assertTrue(r.read(3).startswith(b"\xff\xd8\xff"))
                else:
                    self.assertEqual(r.headers.get_content_type(), "image/png")
                    self.assertEqual(r.read(8), b"\x89PNG\r\n\x1a\n")

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/assets/..%2Fconfig.py")
        self.assertIn(ctx.exception.code, (400, 404))

    def test_prismplay_deep_link_encodes_media_url(self):
        with urllib.request.urlopen(self.base + "/") as response:
            page = response.read().decode("utf-8")
        self.assertIn('onclick="openPrismPlaylist()"', page)
        self.assertIn(PRISMPLAY_TEXT["web_playlist_button"], page)
        self.assertIn('class="lan-row lan-row--url"', page)
        self.assertIn('class="lan-row lan-row--playlist"', page)

        js_path = os.path.join(web_server.WEB_DIR, "scripts", "hls.js")
        with open(js_path, encoding="utf-8") as js_file:
            source = js_file.read()
        self.assertIn('prismPlayUrl("stream", lanUrl)', source)
        match = re.search(r"function prismPlayUrl\(action, mediaUrl\) \{[\s\S]*?\n  \}", source)
        self.assertIsNotNone(match)

        node = shutil.which("node") or r"C:\Program Files\nodejs\node.EXE"
        if not os.path.exists(node):
            self.skipTest("node executable not available for JavaScript check")
        script = (
            match.group(0)
            + r"""
const assert = require("assert");
const mediaUrl = "https://example.com/video.mp4?token=abc&quality=hd";
for (const action of ["stream", "playlist"]) {
  const deepLink = prismPlayUrl(action, mediaUrl);
  assert.ok(deepLink.startsWith(`prismplay://${action}?`));
  assert.strictEqual(new URLSearchParams(deepLink.split("?")[1]).get("url"), mediaUrl);
}
"""
        )
        result = subprocess.run([node, "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_prismplay_handoff_routes_use_https_and_embed_app_links(self):
        self.assertEqual(
            PRISMPLAY_TEXT["apk_url"],
            "https://github.com/Arctixgh/PrismPlay/releases/latest",
        )
        routes = (
            (
                "/open/prismplay/playlist",
                "prismplay://playlist?url=http%3A%2F%2F127.0.0.1%3A8895%2Fplaylist.m3u",
            ),
            (
                "/open/prismplay/stream/-1001",
                "prismplay://stream?url=http%3A%2F%2F127.0.0.1%3A8895%2Fhls%2F-1001%2Findex.m3u8",
            ),
        )
        for path, app_link in routes:
            with urllib.request.urlopen(self.base + path) as response:
                body = response.read().decode("utf-8")
                self.assertEqual(response.headers.get_content_type(), "text/html")
            self.assertIn(f'href="{app_link}"', body)
            self.assertIn(PRISMPLAY_TEXT["apk_button"], body)

    def test_live_grid_row_spacing_and_channel_actions_layout(self):
        with urllib.request.urlopen(self.base + "/assets/styles/hls.css") as response:
            css = response.read().decode("utf-8")
        self.assertRegex(css, r"\.grid\s*\{[^}]*gap:\s*14px;")
        self.assertRegex(
            css,
            r"\.actions\s*\{\s*display:\s*grid;\s*grid-template-columns:\s*repeat\(3,\s*minmax\(0,\s*1fr\)\);\s*column-gap:\s*6px;\s*row-gap:\s*12px;",
        )
        self.assertRegex(css, r"\.actions-wide\s*\{\s*grid-column:\s*1\s*/\s*-1;")

    def test_auth_login_rate_limit_and_logout(self):
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(self.base + "/api/admin/overview")
        self.assertEqual(ctx.exception.code, 401)

        for path in ("/api/v1/admin/overview", "/api/v1/admin/status", "/status"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(self.base + path)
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
            self.assertIn("Admin Studio", body)
            self.assertIn("channels-grid", body)
            self.assertIn("pl-avatar", body)
            self.assertIn("pl-auto-btn", body)
            self.assertIn("pl-stats-grid", body)
            self.assertIn("pl-ranges-panel", body)
            self.assertIn("jm-seek-preview-btn", body)
            self.assertIn("jm-start-at", body)
            script_sources = []
            for src in re.findall(r'<script\s+src="([^"]+)"', body):
                asset_path = src.split("?", 1)[0]
                with urllib.request.urlopen(self.base + asset_path) as asset_response:
                    self.assertEqual(asset_response.status, 200)
                    script_sources.append(asset_response.read().decode("utf-8"))
            admin_js = "\n".join(script_sources)
            for symbol in (
                "ch-breakdown",
                "syncChannelCover",
                "syncChannelAvatar",
                "pl-track-card",
                "jumpToCurrentPlaylistPage",
                "seekTo",
                "seekDelta",
                "previewJumpFrame",
                "startSeekDrag",
                "toggleSeekConfirm",
                "SEEK_COOLDOWN_MS",
                "seek-thumb",
                "access-card",
                "access-member-status",
            ):
                self.assertIn(symbol, admin_js)

        with opener.open(self.base + "/api/admin/overview") as r:
            ov = json.loads(r.read().decode("utf-8"))
            self.assertIn("system", ov)

        with opener.open(self.base + "/api/v1") as r:
            api_index = json.loads(r.read().decode("utf-8"))
            self.assertEqual(api_index["version"], "v1")
            self.assertEqual(api_index["resources"]["streams"], "/api/v1/streams")

        with opener.open(self.base + "/api/v1/health") as r:
            self.assertEqual(json.loads(r.read().decode("utf-8"))["status"], "ok")

        with opener.open(self.base + "/health") as r:
            self.assertIn("workloads", json.loads(r.read().decode("utf-8")))

        with opener.open(self.base + "/openapi.json") as r:
            openapi = json.loads(r.read().decode("utf-8"))
            paths = openapi["paths"]
            self.assertIn("/api/v1/streams", paths)
            self.assertIn("/api/v1/admin/overview", paths)
            self.assertNotIn("/api/streams", paths)
            self.assertTrue(paths["/api/v1/admin/overview"]["get"].get("security"))
            self.assertIn(
                "APIKeyCookie",
                openapi["components"]["securitySchemes"],
            )

        with opener.open(self.base + "/api/v1/admin/overview") as r:
            self.assertEqual(r.status, 200)

        with opener.open(self.base + "/api/v1/admin/status") as r:
            self.assertEqual(r.status, 200)

        with opener.open(self.base + "/status") as r:
            self.assertEqual(r.status, 200)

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
                self.assertEqual(response.headers.get("cache-control"), "private, no-store")
                self.assertEqual(preview_calls[-1]["seek_seconds"], 150.0)

                with self.assertRaises(admin_web.HTTPException) as ctx:
                    await admin_web.admin_channel_seek_preview(
                        cid, msg_id=10, position="not-a-time", _="admin"
                    )
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertEqual(len(preview_calls), 1)

        asyncio.run(run())

    def test_admin_message_preview_returns_document_metadata_pending(self):
        cid = -100556
        msg_id = 42
        client = object()
        message = SimpleNamespace(
            document=SimpleNamespace(
                file_name="document-video.mp4",
                file_size=4096,
                mime_type="video/mp4",
            ),
            video=None,
            photo=None,
            caption="",
        )
        probe_calls = []

        async def fetch_message(_cid, _msg_id):
            return message, client

        async def probe_metadata(probe_client, probe_cid, probe_msg_id):
            probe_calls.append((probe_client, probe_cid, probe_msg_id))
            return {"duration": 120.5, "width": 1280, "height": 720}

        async def run():
            with (
                patch.object(admin_web, "_get_pm", lambda _cid: SimpleNamespace(playlist=[msg_id])),
                patch.object(admin_web, "_fetch_admin_channel_message", fetch_message),
                patch.object(admin_web, "probe_video_metadata", probe_metadata),
            ):
                response = await admin_web.admin_channel_message_preview(
                    cid, msg_id, "admin"
                )
            return json.loads(response.body.decode("utf-8"))

        result = asyncio.run(run())
        self.assertEqual(result["duration"], 0)
        self.assertTrue(result["metadata_pending"])
        self.assertTrue(result["has_thumb"])
        self.assertEqual(
            result["thumb_url"],
            f"/api/v1/admin/channel/{cid}/message/{msg_id}/thumb",
        )
        self.assertEqual(result["file_name"], "document-video.mp4")
        self.assertEqual(probe_calls, [])

    def test_admin_document_video_metadata_is_probed_and_alerted(self):
        cid = -100556
        msg_id = 42
        client = object()
        message = SimpleNamespace(
            document=SimpleNamespace(
                file_name="document-video.mp4",
                duration=0,
                width=0,
                height=0,
                mime_type="video/mp4",
            ),
            video=None,
        )
        alert_calls = []
        worker_index = 7

        async def fetch_message(_cid, _msg_id):
            return message, client

        async def probe_metadata(probe_client, probe_cid, probe_msg_id, client_index=-1):
            self.assertIs(probe_client, client)
            self.assertEqual((probe_cid, probe_msg_id), (cid, msg_id))
            self.assertEqual(client_index, worker_index)
            return {"duration": 120.5, "width": 1280, "height": 720}

        def capture_alert(*args, **kwargs):
            alert_calls.append((args, kwargs))

        async def run():
            with (
                patch.object(admin_web, "_get_pm", lambda _cid: SimpleNamespace(playlist=[msg_id])),
                patch.object(admin_web, "_fetch_admin_channel_message", fetch_message),
                patch.object(admin_web, "probe_video_metadata", probe_metadata),
                patch.object(admin_web, "schedule_log_alert", capture_alert),
                patch.object(ClientManager, "multi_clients", {worker_index: client}),
            ):
                response = await admin_web.admin_channel_message_metadata(
                    cid, msg_id, "admin"
                )
            return json.loads(response.body.decode("utf-8"))

        result = asyncio.run(run())
        self.assertEqual(result["duration"], 120)
        self.assertEqual(result["width"], 1280)
        self.assertEqual(result["height"], 720)
        self.assertEqual(result["metadata_warning"], "")
        self.assertEqual(len(alert_calls), 1)
        alert_args, alert_kwargs = alert_calls[0]
        self.assertEqual(alert_args[0], "Document Video Preview Used")
        self.assertEqual(alert_kwargs["level"], "INFO")
        self.assertEqual(alert_kwargs["key"], f"document_video_preview:{cid}:{msg_id}")
        self.assertEqual(alert_kwargs["cooldown"], 600.0)
        self.assertIn(("Outcome", "Complete"), alert_args[1])
        self.assertIn(("Resolution", "1280×720"), alert_args[1])

    def test_admin_document_video_thumb_falls_back_to_extracted_frame(self):
        cid = -100556
        msg_id = 42
        client = object()
        message = SimpleNamespace(
            document=SimpleNamespace(mime_type="video/mp4", thumbs=None),
            video=None,
            photo=None,
        )
        extracted = []
        worker_index = 9

        async def fetch_message(_cid, _msg_id):
            return message, client

        async def extract_preview(**kwargs):
            extracted.append(kwargs)
            return os.path.abspath(__file__)

        async def run():
            with (
                patch.object(admin_web, "_get_pm", lambda _cid: SimpleNamespace()),
                patch.object(admin_web, "_fetch_admin_channel_message", fetch_message),
                patch.object(admin_web, "extract_seek_preview", extract_preview),
                patch.object(ClientManager, "multi_clients", {worker_index: client}),
            ):
                return await admin_web.admin_channel_message_thumb(cid, msg_id, "admin")

        response = asyncio.run(run())
        self.assertEqual(response.path, os.path.abspath(__file__))
        self.assertEqual(response.media_type, "image/jpeg")
        self.assertEqual(extracted[0]["client"], client)
        self.assertEqual(extracted[0]["seek_seconds"], 5.0)
        self.assertTrue(extracted[0]["exact_seek"])
        self.assertEqual(extracted[0]["client_index"], worker_index)

    def test_admin_document_metadata_failure_alert_includes_reason(self):
        cid = -100556
        msg_id = 42
        message = SimpleNamespace(
            document=SimpleNamespace(
                file_name="broken-video.mp4",
                duration=0,
                width=0,
                height=0,
                mime_type="video/mp4",
            ),
            video=None,
        )
        alert_calls = []

        async def fetch_message(_cid, _msg_id):
            return message, object()

        async def probe_metadata(*_args, **_kwargs):
            raise RuntimeError("ffprobe could not parse stream")

        def capture_alert(*args, **kwargs):
            alert_calls.append((args, kwargs))

        async def run():
            with (
                patch.object(admin_web, "_get_pm", lambda _cid: SimpleNamespace(playlist=[msg_id])),
                patch.object(admin_web, "_fetch_admin_channel_message", fetch_message),
                patch.object(admin_web, "probe_video_metadata", probe_metadata),
                patch.object(admin_web, "schedule_log_alert", capture_alert),
            ):
                with self.assertRaises(admin_web.HTTPException) as ctx:
                    await admin_web.admin_channel_message_metadata(cid, msg_id, "admin")
            return ctx.exception

        error = asyncio.run(run())
        self.assertEqual(error.status_code, 503)
        alert_args, alert_kwargs = alert_calls[0]
        self.assertEqual(alert_kwargs["level"], "WARNING")
        self.assertIn(("Outcome", "Unavailable"), alert_args[1])
        self.assertIn(("Reason", "ffprobe could not parse stream"), alert_args[1])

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

    def test_admin_start_and_resume_schedule_override_and_stopped_guard(self):
        cid = -100123
        fake_pm = SimpleNamespace(schedule={"enabled": True, "start_at": "18:00", "pause_at": "22:00"})
        fake_controller = SimpleNamespace(
            states={cid: {"running": False, "paused": False, "paused_idle": False}},
            _scheduled_skipped={cid},
            _scheduled_paused=set(),
            _is_in_scheduled_pause=lambda _s, _hm: True,
            start=AsyncMock(),
            resume=Mock(),
        )

        async def run():
            with (
                patch.object(admin_web, "_ctrl", return_value=fake_controller),
                patch.object(admin_web, "_get_pm", return_value=fake_pm),
                patch.object(admin_web, "_build_overview", return_value={"channels": []}),
            ):
                resume_stopped = await admin_web.admin_channel_stream(cid, "resume", "admin")
                start_override = await admin_web.admin_channel_stream(cid, "start", "admin")
                fake_controller.states[cid] = {"running": True, "paused": True, "paused_idle": False}
                resume_override = await admin_web.admin_channel_stream(cid, "resume", "admin")
            return resume_stopped, start_override, resume_override

        res_stopped, res_start, res_resume = asyncio.run(run())
        self.assertIn("use Start instead", json.loads(res_stopped.body.decode("utf-8"))["message"])
        fake_controller.resume.assert_called_once_with(cid)
        self.assertIn("manual schedule override", json.loads(res_start.body.decode("utf-8"))["message"])
        fake_controller.start.assert_awaited_once_with(cid)
        self.assertIn("manual schedule override", json.loads(res_resume.body.decode("utf-8"))["message"])

    def test_admin_channels_js_keeps_paused_and_running_independent_of_scheduled_badge(self):
        channels_js = (web_server.WEB_DIR / "scripts" / "admin" / "channels.js").read_text(encoding="utf-8")
        admin_css = (web_server.WEB_DIR / "styles" / "admin.css").read_text(encoding="utf-8")
        self.assertNotIn("const isPaused = !isScheduled &&", channels_js)
        self.assertIn('isScheduled ? "Start Now" : "Start"', channels_js)
        self.assertIn('isScheduled ? "Resume Now" : "Resume"', channels_js)
        self.assertIn('"schedule paused"', channels_js)
        self.assertIn('"scheduled-paused"', channels_js)
        self.assertIn("getNextScheduleStart", channels_js)
        self.assertIn('"schedule • sleeping"', channels_js)
        self.assertIn('"schedule-sleeping"', channels_js)
        self.assertIn("setSchedOpenState", channels_js)
        self.assertIn("rotate(180deg)", channels_js)
        self.assertIn(".ch-breakdown-arrow.is-open", admin_css)


if __name__ == "__main__":
    unittest.main()
