import asyncio
import gzip
import unittest
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tgstream.helpers import web_server
from tgstream.helpers.stream_controller import StreamController


class TestEpgAndM3U(unittest.TestCase):
    def _sample_payload(self):
        return {
            "title": "TG Stream",
            "version": "v6.2.0",
            "channels": [
                {
                    "cid": -1003523724632,
                    "channel_name": "Shinchan & Friends <DB>",
                    "state": "live",
                    "hls_url": "/hls/-1003523724632/index.m3u8",
                    "logo_url": "/api/v1/channel/-1003523724632/logo",
                    "track_index": 163,
                    "playlist_size": 923,
                    "msg_id": 188,
                    "file_name": "E0270_Shinchan_Special.mp4",
                    "file_size": 93177049,
                    "duration_sec": 1200.0,
                    "elapsed_sec": 300.0,
                    "ends_at_ts": 1800000900,
                    "upcoming": [
                        {
                            "msg_id": 189,
                            "file_name": "E0271_Next_Ep.mkv",
                            "duration_sec": 1400.0,
                            "est_start_ts": 1800000900,
                        },
                        {
                            "msg_id": 190,
                            "file_name": "E0272_Third.mp4",
                            "duration_sec": None,
                            "est_start_ts": 1800002300,
                        },
                    ],
                },
                {
                    "cid": -100999,
                    "channel_name": "Paused Channel",
                    "state": "paused",
                    "hls_url": "/hls/-100999/index.m3u8",
                },
            ],
        }

    def test_m3u_includes_epg_headers_and_channel_numbers(self):
        req = SimpleNamespace(base_url="http://testserver/")
        with patch("tgstream.helpers.web_server._collect_streams_payload", return_value=self._sample_payload()):
            resp = asyncio.run(web_server.m3u_playlist(req))

        self.assertEqual(resp.status_code, 200)
        text = resp.body.decode("utf-8")
        self.assertIn('url-tvg="http://testserver/epg.xml"', text)
        self.assertIn('x-tvg-url="http://testserver/epg.xml"', text)
        self.assertIn('tvg-id="-1003523724632"', text)
        self.assertIn('tvg-chno="1"', text)
        self.assertIn('tvg-logo="http://testserver/api/v1/channel/-1003523724632/logo"', text)
        self.assertNotIn("Paused Channel", text)

    def test_m3u_includes_scheduled_sleeping_channel(self):
        req = SimpleNamespace(base_url="http://testserver/")
        payload = self._sample_payload()
        payload["channels"].append({
            "cid": -100777,
            "channel_name": "Scheduled Sleeping",
            "state": "scheduled",
            "paused_idle": True,
            "hls_url": "/hls/-100777/index.m3u8",
            "logo_url": "/api/v1/channel/-100777/logo",
        })

        with patch("tgstream.helpers.web_server._collect_streams_payload", return_value=payload):
            resp = asyncio.run(web_server.m3u_playlist(req))

        text = resp.body.decode("utf-8")
        self.assertIn("Scheduled Sleeping", text)
        self.assertIn("http://testserver/hls/-100777/index.m3u8", text)

    def test_m3u_excludes_schedule_paused_channel_even_if_state_is_included(self):
        req = SimpleNamespace(base_url="http://testserver/")
        payload = self._sample_payload()
        payload["channels"].append({
            "cid": -100778,
            "channel_name": "Schedule Paused",
            "state": "scheduled",
            "paused_idle": True,
            "schedule_paused": True,
            "hls_url": "/hls/-100778/index.m3u8",
            "logo_url": "/api/v1/channel/-100778/logo",
        })

        with patch("tgstream.helpers.web_server._collect_streams_payload", return_value=payload):
            resp = asyncio.run(web_server.m3u_playlist(req))

        text = resp.body.decode("utf-8")
        self.assertNotIn("Schedule Paused", text)
        self.assertNotIn("http://testserver/hls/-100778/index.m3u8", text)

    def test_epg_xml_and_gzip_are_valid_xmltv(self):
        req = SimpleNamespace(base_url="http://testserver/")
        with (
            patch("tgstream.helpers.web_server._collect_streams_payload", return_value=self._sample_payload()),
            patch("tgstream.helpers.web_server.time.time", return_value=1800000000.0),
        ):
            resp_xml = asyncio.run(web_server.xmltv_epg(req))
            resp_gz = asyncio.run(web_server.xmltv_epg_gz(req))

        self.assertEqual(resp_xml.status_code, 200)
        self.assertEqual(resp_gz.status_code, 200)
        xml_text = resp_xml.body.decode("utf-8")
        self.assertEqual(gzip.decompress(resp_gz.body).decode("utf-8"), xml_text)

        root = ET.fromstring(xml_text)
        self.assertEqual(root.tag, "tv")

        channels = root.findall("channel")
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0].attrib["id"], "-1003523724632")
        self.assertEqual(channels[0].findtext("display-name"), "Shinchan & Friends <DB>")
        self.assertEqual(
            channels[0].find("icon").attrib["src"],
            "http://testserver/api/v1/channel/-1003523724632/logo",
        )

        progs = root.findall("programme")
        self.assertEqual(len(progs), 3)
        self.assertEqual(progs[0].findtext("title"), "E0270 Shinchan Special")
        self.assertIn("Track 163/923", progs[0].findtext("desc"))
        self.assertEqual(progs[1].findtext("title"), "E0271 Next Ep")
        self.assertEqual(progs[2].findtext("title"), "E0272 Third")
        # Contiguous schedule: stop of programme 0 == start of programme 1
        self.assertEqual(progs[0].attrib["stop"], progs[1].attrib["start"])

    def test_playlist_manager_can_unqueue_a_track(self):
        from tgstream.helpers.playlist_manager import PlaylistManager

        pm = PlaylistManager(chat_id=-1003523724632, channel_name="Shinchan")
        pm.play_next_queue = [188, 189, 188]
        with patch.object(pm, "save") as mock_save:
            self.assertTrue(pm.unqueue_next(188))
            self.assertEqual(pm.play_next_queue, [189])
            mock_save.assert_called_once()

            self.assertFalse(pm.unqueue_next(188))
            mock_save.assert_called_once()

    def test_playlist_manager_ensure_track_meta_populates_upcoming_titles(self):
        from tgstream.helpers.playlist_manager import PlaylistManager

        pm = PlaylistManager(chat_id=-1003523724632, channel_name="Shinchan")
        pm.playlist = [188, 189, 190]
        pm.track_meta = {188: {"file_name": "E0270.mp4", "duration_sec": 1200.0}}

        fake_msgs = [
            SimpleNamespace(
                id=189,
                empty=False,
                video=SimpleNamespace(file_name="E0271_Episode.mp4", duration=1350),
                document=None,
                caption=None,
            ),
            SimpleNamespace(
                id=190,
                empty=False,
                video=None,
                document=SimpleNamespace(
                    file_name="E0272_Doc.mkv",
                    mime_type="video/x-matroska",
                    duration=900,
                ),
                caption=None,
            ),
        ]

        class _FakeClient:
            def __init__(self):
                self.calls = []

            async def get_messages(self, chat_id, ids):
                self.calls.append((chat_id, list(ids)))
                return fake_msgs

        fake_client = _FakeClient()
        with (
            patch("tgstream.helpers.playlist_manager.ClientManager.get_least_loaded", return_value=(0, fake_client)),
            patch.object(pm, "save") as mock_save,
        ):
            updated = asyncio.run(pm.ensure_track_meta([188, 189, 190]))
            # Second call should not re-fetch since all 3 are now cached
            updated2 = asyncio.run(pm.ensure_track_meta([188, 189, 190]))

        self.assertEqual(updated, 2)
        self.assertEqual(updated2, 0)
        self.assertEqual(len(fake_client.calls), 1)
        self.assertEqual(fake_client.calls[0], (-1003523724632, [189, 190]))
        self.assertEqual(pm.track_meta[189], {"file_name": "E0271_Episode.mp4", "duration_sec": 1350.0})
        self.assertEqual(pm.track_meta[190], {"file_name": "E0272_Doc.mkv", "duration_sec": 900.0})
        mock_save.assert_called_once()

    def test_ensure_epg_upcoming_meta_uses_playlist_players(self):
        called_with = []

        class _FakePM:
            async def ensure_track_meta(self, ids):
                called_with.append(list(ids))
                return len(ids)

        class _FakePlayer:
            def get_current(self):
                return 215

            def peek_upcoming(self, n):
                return [216, 217]

        fake_ctrl = SimpleNamespace(
            playlist_managers={-1002037296945: _FakePM()},
            playlist_players={-1002037296945: _FakePlayer()},
        )
        with patch("tgstream.controller", fake_ctrl):
            asyncio.run(web_server._ensure_epg_upcoming_meta())

        self.assertEqual(called_with, [[215, 216, 217]])

    def test_scheduled_off_hours_channel_reports_scheduled_state(self):
        fake_ctrl = SimpleNamespace(
            playlist_managers={-1003523724632: SimpleNamespace()},
            playlist_players={},
            hls_sessions={},
            last_client={},
            _scheduled_skipped={-1003523724632},
            _scheduled_paused=set(),
            _is_in_scheduled_pause=Mock(return_value=False),
            status=lambda cid: {
                "controller": {"running": False, "paused": False, "paused_idle": False},
                "stream": {},
                "playback": {"duration_sec": 0, "elapsed_sec": 0, "remaining_sec": None, "ends_at_ts": None},
                "playlist": {"channel_name": "Shinchan Fusion DB"},
                "player": {"current_index": 0, "playlist_size": 1006, "current_id": 188, "next_id": 189},
                "schedule": {"enabled": True, "start_at": "22:03", "pause_at": "22:05"},
                "upcoming": [],
            },
        )
        with patch("tgstream.controller", fake_ctrl):
            payload = web_server._collect_streams_payload()

        ch = next(c for c in payload["channels"] if c["cid"] == -1003523724632)
        self.assertEqual(ch["state"], "scheduled")
        self.assertEqual(ch["file_name"], "Scheduled off-hours (starts 22:03)")
        self.assertEqual(ch["schedule"], {"enabled": True, "start_at": "22:03", "pause_at": "22:05"})

    def test_scheduled_off_hours_overrides_paused_idle_state(self):
        cid = -1003517298644
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            playlist_players={},
            hls_sessions={},
            last_client={},
            _scheduled_skipped=set(),
            _scheduled_paused=set(),
            _is_in_scheduled_pause=Mock(return_value=True),
            status=lambda channel_id: {
                "controller": {"running": True, "paused": True, "paused_idle": True},
                "stream": {},
                "playback": {"duration_sec": 0, "elapsed_sec": 0, "remaining_sec": None, "ends_at_ts": None},
                "playlist": {"channel_name": "Doraemon Universe DB"},
                "player": {"current_index": 0, "playlist_size": 2852, "current_id": 43, "next_id": 44},
                "schedule": {"enabled": True, "start_at": "07:00", "pause_at": "12:00"},
                "upcoming": [],
            },
        )
        with patch("tgstream.controller", fake_ctrl):
            payload = web_server._collect_streams_payload()

        ch = next(channel for channel in payload["channels"] if channel["cid"] == cid)
        self.assertEqual(ch["state"], "scheduled")
        self.assertEqual(ch["file_name"], "Scheduled off-hours (starts 07:00)")

    def test_scheduled_off_hours_overrides_active_stream_state(self):
        cid = -1003517298644
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            playlist_players={},
            hls_sessions={},
            last_client={},
            _scheduled_skipped=set(),
            _scheduled_paused=set(),
            _is_in_scheduled_pause=Mock(return_value=True),
            status=lambda channel_id: {
                "controller": {"running": True, "paused": False, "paused_idle": False},
                "stream": {"running": True, "file_name": "Episode.mkv", "speed": 520_000},
                "playback": {"duration_sec": 1200, "elapsed_sec": 60, "remaining_sec": 1140, "ends_at_ts": 1800001140},
                "playlist": {"channel_name": "Diversity Channel"},
                "player": {"current_index": 0, "playlist_size": 100, "current_id": 43, "next_id": 44},
                "schedule": {"enabled": True, "start_at": "07:00", "pause_at": "12:00"},
                "upcoming": [],
            },
        )
        with patch("tgstream.controller", fake_ctrl):
            payload = web_server._collect_streams_payload()

        ch = next(channel for channel in payload["channels"] if channel["cid"] == cid)
        self.assertEqual(ch["state"], "scheduled")
        self.assertTrue(ch["schedule_paused"])
        self.assertEqual(ch["file_name"], "Scheduled off-hours (starts 07:00)")

    def test_manual_pause_in_active_schedule_is_not_schedule_paused(self):
        cid = -1003517298644
        sched = {"enabled": True, "start_at": "09:00", "pause_at": "23:00"}
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            playlist_players={},
            hls_sessions={},
            last_client={},
            _scheduled_skipped=set(),
            _scheduled_paused=set(),
            _is_in_scheduled_pause=Mock(return_value=False),
            status=lambda channel_id: {
                "controller": {"running": True, "paused": True, "paused_idle": False},
                "stream": {"running": False},
                "playback": {},
                "playlist": {"channel_name": "Scheduled Channel"},
                "player": {"current_index": 0, "playlist_size": 1, "current_id": 1, "next_id": None},
                "schedule": sched,
                "upcoming": [],
            },
        )
        with (
            patch("tgstream.controller", fake_ctrl),
            patch.object(StreamController, "_is_in_scheduled_window", return_value=True),
        ):
            payload = web_server._collect_streams_payload()

        channel = next(ch for ch in payload["channels"] if ch["cid"] == cid)
        self.assertEqual(channel["state"], "paused")
        self.assertTrue(channel["schedule_active"])
        self.assertFalse(channel["schedule_paused"])

        sched.update({"start_at": "", "pause_at": ""})
        with patch("tgstream.controller", fake_ctrl):
            payload = web_server._collect_streams_payload()
        channel = next(ch for ch in payload["channels"] if ch["cid"] == cid)
        self.assertFalse(channel["schedule_active"])
        self.assertFalse(channel["schedule_paused"])

    def test_manual_schedule_override_reports_live_in_off_hours(self):
        cid = -1003517298645
        sched = {"enabled": True, "start_at": "09:00", "pause_at": "23:00"}
        fake_session = SimpleNamespace(
            running=True,
            latest_playlist="#EXTM3U",
            playlist_path="/tmp/index.m3u8",
        )
        fake_ctrl = SimpleNamespace(
            playlist_managers={cid: SimpleNamespace()},
            playlist_players={},
            hls_sessions={cid: fake_session},
            last_client={},
            _scheduled_skipped=set(),
            _scheduled_paused=set(),
            _scheduled_overrides={cid},
            _is_in_scheduled_pause=Mock(return_value=True),
            status=lambda channel_id: {
                "controller": {"running": True, "paused": False, "paused_idle": False},
                "stream": {"running": True},
                "playback": {},
                "playlist": {"channel_name": "Manual Override"},
                "player": {"current_index": 0, "playlist_size": 1, "current_id": 1, "next_id": None},
                "schedule": sched,
                "upcoming": [],
            },
        )
        with patch("tgstream.controller", fake_ctrl):
            payload = web_server._collect_streams_payload()

        channel = next(ch for ch in payload["channels"] if ch["cid"] == cid)
        self.assertEqual(channel["state"], "live")
        self.assertFalse(channel["schedule_paused"])
        self.assertTrue(channel["hls_ready"])


if __name__ == "__main__":
    unittest.main()
