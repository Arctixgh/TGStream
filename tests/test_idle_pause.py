import asyncio
import types
import unittest
from collections import deque
from unittest.mock import patch

from tgstream.helpers.stream_controller import StreamController
from tgstream.helpers.web_server import hls_files


class _FakePlaylistManager:
    def __init__(self, cid: int):
        self.chat_id = cid
        self.channel_name = f"Channel {cid}"
        self.playlist = [101, 102]
        self.current_index = 0
        self.saved_elapsed_sec = 0.0
        self.playback_mode = "loop-all"
        self.play_next_queue = []
        self.failed_tracks = {}
        self.track_meta = {}
        self.schedule = {"enabled": False, "start_at": "", "pause_at": ""}

    async def start(self):
        return None

    async def stop(self):
        return None

    def save(self):
        return None

    async def save_async(self):
        return None

    def set_elapsed_sec(self, sec: float, save_now: bool = True):
        self.saved_elapsed_sec = float(sec)

    def clear_failed_track(self, msg_id: int, save_now: bool = False):
        self.failed_tracks.pop(msg_id, None)

    def status(self):
        return {"channel_name": self.channel_name}


class _FakeHLS:
    def __init__(self, cid: int, list_size: int = 10):
        self.cid = cid
        self.list_size = list_size
        self.running = False
        self.window = deque()
        self.latest_playlist = ""
        self.current_job_published_sec = 0.0
        self.prepare_after_skip_calls = 0

    async def start(self):
        self.running = True
        self.window.clear()
        self.latest_playlist = ""
        self.current_job_published_sec = 0.0

    async def stop(self):
        self.running = False
        self.latest_playlist = ""

    def interrupt_wait(self):
        return None

    def prepare_after_skip(self):
        self.prepare_after_skip_calls += 1

    async def publish_segment(self, src_path: str, duration: float, discontinuity: bool = False, job_id: str | None = None):
        self.window.append(types.SimpleNamespace(name=src_path, duration=duration, discontinuity=discontinuity))
        self.current_job_published_sec += float(duration)
        self.latest_playlist = f"#EXTM3U\n#EXTINF:{duration},\n{src_path}\n"
        return True


class _FakeJob:
    def __init__(self, msg_id: int, seek_sec: float, seg_count: int = 10):
        self.msg_id = msg_id
        self.start_offset_sec = seek_sec
        self.duration = 60.0
        self.file_name = f"video_{msg_id}.mp4"
        self.client_index = 1
        self.stopped = False
        self.streamer = types.SimpleNamespace(get_status=lambda: {"running": True, "duration": 60.0})
        self._bytes_fed = 1024
        self._seg_count = seg_count
        self._produced = 0

    async def next_segment(self):
        await asyncio.sleep(0.01)
        if self.stopped or self._produced >= self._seg_count:
            return None
        self._produced += 1
        return types.SimpleNamespace(
            path=f"seg_{self.msg_id}_{self._produced}.ts",
            duration=2.0,
            job_id=f"job_{self.msg_id}_{self.start_offset_sec}",
        )

    async def stop(self):
        self.stopped = True

    def reset_stats_clock(self):
        return None

    def last_stderr(self):
        return ""


class TestIdlePause(unittest.TestCase):
    def test_init_channels_loads_saved_schedule_before_bulk_start(self):
        async def _run():
            loop = asyncio.get_running_loop()
            ctrl = StreamController(loop)

            class _FakeManager:
                def __init__(self, **kwargs):
                    self.chat_id = kwargs["chat_id"]
                    self.schedule = {"enabled": False, "start_at": "", "pause_at": "", "slots": []}

                def load(self):
                    self.schedule = {
                        "enabled": True,
                        "start_at": "09:00",
                        "pause_at": "10:00",
                        "slots": [{"enabled": True, "start_at": "09:00", "pause_at": "10:00"}],
                    }
                    return True

            with patch("tgstream.helpers.stream_controller.PlaylistManager", _FakeManager):
                await ctrl.init_channels([-100777])

            self.assertTrue(ctrl.playlist_managers[-100777].schedule["enabled"])

        asyncio.run(_run())

    def test_viewer_does_not_wake_channel_paused_by_schedule(self):
        loop = asyncio.new_event_loop()
        try:
            ctrl = StreamController(loop)
            cid = -100777
            pm = _FakePlaylistManager(cid)
            pm.schedule = {
                "enabled": True,
                "start_at": "09:00",
                "pause_at": "10:00",
                "slots": [{"enabled": True, "start_at": "09:00", "pause_at": "10:00"}],
            }
            ctrl.playlist_managers[cid] = pm
            ctrl.states[cid] = {"running": True, "paused": True, "paused_idle": True}
            ctrl._scheduled_paused.add(cid)
            ctrl._viewer_events[cid] = asyncio.Event()

            with patch.object(StreamController, "_is_in_scheduled_pause", return_value=True):
                ctrl.touch_viewer(cid)

            self.assertNotIn(cid, ctrl.last_viewer_at)
            self.assertFalse(ctrl._viewer_events[cid].is_set())
        finally:
            loop.close()

    def test_bulk_start_does_not_initialize_scheduled_off_channel(self):
        async def _run():
            loop = asyncio.get_running_loop()
            ctrl = StreamController(loop)
            cid = -100777
            pm = _FakePlaylistManager(cid)
            pm.schedule = {
                "enabled": True,
                "start_at": "09:00",
                "pause_at": "10:00",
                "slots": [{"enabled": True, "start_at": "09:00", "pause_at": "10:00"}],
            }
            ctrl.playlist_managers[cid] = pm
            ctrl.states[cid] = {"running": False, "paused": False, "paused_idle": False}

            init_calls = []

            async def _fake_init(target_cid):
                init_calls.append(target_cid)

            ctrl.init_hls = _fake_init
            with patch.object(StreamController, "_is_in_scheduled_pause", return_value=True):
                await ctrl.start()

            self.assertEqual(init_calls, [])
            self.assertIn(cid, ctrl._scheduled_skipped)

        asyncio.run(_run())

    def test_is_idle_disabled_when_zero(self):
        loop = asyncio.new_event_loop()
        try:
            ctrl = StreamController(loop)
            ctrl.idle_pause_sec = 0.0
            hls = _FakeHLS(-1001, list_size=10)
            hls.window.extend(["a", "b", "c", "d"])
            self.assertFalse(ctrl._is_idle(-1001, hls))
        finally:
            loop.close()

    def test_is_idle_respects_warmup_and_touch_viewer(self):
        loop = asyncio.new_event_loop()
        try:
            ctrl = StreamController(loop)
            ctrl.idle_pause_sec = 5.0
            ctrl._viewer_events[-1001] = asyncio.Event()
            hls = _FakeHLS(-1001, list_size=10)

            now = [100.0]
            with patch("tgstream.helpers.stream_controller.monotonic", side_effect=lambda: now[0]):
                # Fewer than 3 segments -> never idle
                hls.window.extend(["s1", "s2"])
                self.assertFalse(ctrl._is_idle(-1001, hls))
                self.assertIsNone(ctrl._warmed_up_at.get(-1001))

                # 3 segments -> warmup timestamp recorded, not idle yet
                hls.window.append("s3")
                self.assertFalse(ctrl._is_idle(-1001, hls))
                self.assertEqual(ctrl._warmed_up_at.get(-1001), 100.0)

                # Viewer touches at t=103 -> resets idle window
                now[0] = 103.0
                ctrl.touch_viewer(-1001)
                self.assertTrue(ctrl._viewer_events[-1001].is_set())

                now[0] = 107.0
                self.assertFalse(ctrl._is_idle(-1001, hls))

                # Past 5s after last viewer -> idle
                now[0] = 108.5
                self.assertTrue(ctrl._is_idle(-1001, hls))
        finally:
            loop.close()

    def test_runner_pauses_on_idle_and_wakes_on_viewer(self):
        async def _run():
            loop = asyncio.get_running_loop()
            ctrl = StreamController(loop)
            ctrl.idle_pause_sec = 0.05
            cid = -100222

            pm = _FakePlaylistManager(cid)
            from tgstream.helpers.playlist_player import PlaylistPlayer

            ctrl.playlist_managers[cid] = pm
            ctrl.playlist_players[cid] = PlaylistPlayer(pm)
            ctrl.hls_sessions[cid] = _FakeHLS(cid)
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": False}
            ctrl.skip_flags[cid] = False
            ctrl.manual_jump[cid] = False
            ctrl._interrupt_events[cid] = asyncio.Event()
            ctrl._viewer_events[cid] = asyncio.Event()

            prepared_calls: list[tuple[int, float]] = []

            async def _fake_prepare(target_cid: int, msg_id: int, seek_sec: float = 0.0):
                prepared_calls.append((msg_id, seek_sec))
                return _FakeJob(msg_id, seek_sec=seek_sec, seg_count=20)

            ctrl._prepare_job = _fake_prepare

            real_sleep = asyncio.sleep

            async def _fast_sleep(delay, *args, **kwargs):
                if delay >= 0.5:
                    return None
                return await real_sleep(delay, *args, **kwargs)

            with patch("tgstream.helpers.stream_controller.asyncio.sleep", side_effect=_fast_sleep):
                runner_task = asyncio.create_task(ctrl._runner(cid))

                # Wait until channel enters paused_idle
                for _ in range(100):
                    if ctrl.states[cid].get("paused_idle"):
                        break
                    await real_sleep(0.02)

                self.assertTrue(ctrl.states[cid].get("paused_idle"))
                self.assertGreaterEqual(len(ctrl.hls_sessions[cid].window), 3)
                self.assertTrue(bool(ctrl.hls_sessions[cid].latest_playlist))
                saved_pos = pm.saved_elapsed_sec
                self.assertGreaterEqual(saved_pos, 6.0)
                self.assertEqual(len(prepared_calls), 2)  # initial + 1 prebuffer attempt

                # Wake up by simulating a viewer requesting index.m3u8
                ctrl.touch_viewer(cid)
                for _ in range(100):
                    if not ctrl.states[cid].get("paused_idle") and len(prepared_calls) >= 3:
                        break
                    await real_sleep(0.02)

                self.assertFalse(ctrl.states[cid].get("paused_idle"))
                # Resumed job should start at saved_pos on the same msg_id (101)
                resumed_msg, resumed_seek = prepared_calls[2]
                self.assertEqual(resumed_msg, 101)
                self.assertAlmostEqual(resumed_seek, saved_pos, places=1)

                # Clean stop
                ctrl.states[cid]["running"] = False
                ctrl._trigger_skip(cid)
                await asyncio.wait_for(runner_task, timeout=2.0)

        asyncio.run(_run())

    def test_hls_endpoint_touches_viewer(self):
        import tgstream

        touched = []
        fake_session = types.SimpleNamespace(latest_playlist="#EXTM3U\n#EXTINF:2.0,\nseg.ts\n")
        fake_ctrl = types.SimpleNamespace(
            hls_sessions={-100333: fake_session},
            touch_viewer=lambda cid: touched.append(cid),
        )
        with patch.object(tgstream, "controller", fake_ctrl):
            resp = asyncio.run(hls_files("-100333", "index.m3u8"))
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(touched, [-100333])

    def test_hls_endpoint_blocks_schedule_paused_channel(self):
        import tgstream

        touched = []
        fake_session = types.SimpleNamespace(latest_playlist="#EXTM3U\n#EXTINF:2.0,\nseg.ts\n")
        fake_pm = _FakePlaylistManager(-100334)
        fake_pm.schedule = {"enabled": True, "start_at": "09:00", "pause_at": "23:00"}
        fake_ctrl = types.SimpleNamespace(
            hls_sessions={-100334: fake_session},
            playlist_managers={-100334: fake_pm},
            _scheduled_skipped=set(),
            _scheduled_paused={-100334},
            _is_in_scheduled_pause=lambda sched, now_hm: True,
            status=lambda cid: {
                "controller": {"running": True, "paused": True, "paused_idle": False},
                "stream": {"running": False},
                "schedule": fake_pm.schedule,
            },
            touch_viewer=lambda cid: touched.append(cid),
        )
        with patch.object(tgstream, "controller", fake_ctrl):
            with self.assertRaises(Exception) as ctx:
                asyncio.run(hls_files("-100334", "index.m3u8"))
            self.assertEqual(getattr(ctx.exception, "status_code", None), 409)
        self.assertEqual(touched, [])

    def test_status_formatters_paused_idle(self):
        from tgstream.handlers.status_formatters import fmt_playback_end, state_icon

        ctrl = {"running": True, "paused": False, "paused_idle": True}
        self.assertEqual(state_icon(ctrl, {"running": False}), ("💤", "Sleeping"))
        pos, detail, compact = fmt_playback_end(
            ctrl, {"duration_sec": 120.0, "elapsed_sec": 30.0, "remaining_sec": 90.0}
        )
        self.assertEqual(pos, "00:30 / 02:00")
        self.assertIn("Sleeping", detail)
        self.assertEqual(compact, "Sleeping")

    def test_resume_wakes_paused_idle_channel(self):
        loop = asyncio.new_event_loop()
        try:
            ctrl = StreamController(loop)
            cid = -100444
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": True}
            ctrl._viewer_events[cid] = asyncio.Event()
            ctrl.resume(cid)
            self.assertTrue(ctrl._viewer_events[cid].is_set())
        finally:
            loop.close()

    def test_idle_wake_alerts_distinguish_viewer_from_manual_resume(self):
        async def run_wake(manual: bool) -> list[str]:
            cid = -100445
            ctrl = StreamController(asyncio.get_running_loop())
            ctrl.idle_pause_sec = 30
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": False}
            ctrl._viewer_events[cid] = asyncio.Event()

            with patch("tgstream.helpers.stream_controller.schedule_log_alert") as alert:
                waiting = asyncio.create_task(ctrl._wait_if_idle(cid))
                await asyncio.sleep(0)
                self.assertTrue(ctrl.states[cid]["paused_idle"])

                if manual:
                    ctrl.resume(cid)
                else:
                    ctrl.touch_viewer(cid)

                self.assertTrue(await asyncio.wait_for(waiting, timeout=1))
                self.assertFalse(ctrl.states[cid]["paused_idle"])
                self.assertFalse(ctrl._manual_idle_wake_alerts)
                return [call.args[0] for call in alert.call_args_list]

        manual_alerts = asyncio.run(run_wake(True))
        viewer_alerts = asyncio.run(run_wake(False))
        self.assertEqual(manual_alerts.count("Channel Stream Resumed"), 1)
        self.assertNotIn("Channel Viewer Wake-Up", manual_alerts)
        self.assertEqual(viewer_alerts.count("Channel Viewer Wake-Up"), 1)
        self.assertNotIn("Channel Stream Resumed", viewer_alerts)

    def test_status_while_sleeping_preserves_track_metadata_without_switching(self):
        from tgstream.helpers.playlist_player import PlaylistPlayer

        loop = asyncio.new_event_loop()
        try:
            ctrl = StreamController(loop)
            cid = -100555
            pm = _FakePlaylistManager(cid)
            pm.playlist = [53, 55]
            pm.track_meta[53] = {
                "file_name": "Ben_10_S04E12.mkv",
                "duration_sec": 1200.0,
                "file_size": 415037952,
            }
            ctrl.playlist_managers[cid] = pm
            ctrl.playlist_players[cid] = PlaylistPlayer(pm)
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": True}
            ctrl.pending_seek[cid] = 300.0

            st = ctrl.status(cid)
            self.assertEqual(st["stream"]["msg_id"], 53)
            self.assertEqual(st["stream"]["file_name"], "Ben_10_S04E12.mkv")
            self.assertEqual(st["stream"]["duration"], 1200.0)
            self.assertEqual(st["stream"]["progress"], 25.0)
            self.assertEqual(st["playback"]["elapsed_sec"], 300.0)
            self.assertIsNone(st["playback"]["ends_at_ts"])
        finally:
            loop.close()

    def test_concurrent_seek_during_idle_cleanup_is_not_swallowed(self):
        async def _run():
            loop = asyncio.get_running_loop()
            ctrl = StreamController(loop)
            ctrl.idle_pause_sec = 0.02
            cid = -100666

            pm = _FakePlaylistManager(cid)
            from tgstream.helpers.playlist_player import PlaylistPlayer

            ctrl.playlist_managers[cid] = pm
            ctrl.playlist_players[cid] = PlaylistPlayer(pm)
            ctrl.hls_sessions[cid] = _FakeHLS(cid)
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": False}
            ctrl.skip_flags[cid] = False
            ctrl.manual_jump[cid] = False
            ctrl._interrupt_events[cid] = asyncio.Event()
            ctrl._viewer_events[cid] = asyncio.Event()

            prepared_calls: list[tuple[int, float]] = []

            class _SlowStopJob(_FakeJob):
                async def stop(self):
                    if not self.stopped:
                        self.stopped = True
                        # Simulate a seek arriving while current_job.stop() is awaiting
                        if len(prepared_calls) == 2:
                            ctrl.manual_jump[cid] = True
                            ctrl.pending_seek[cid] = 42.0
                            ctrl._trigger_skip(cid)

            async def _fake_prepare(target_cid: int, msg_id: int, seek_sec: float = 0.0):
                prepared_calls.append((msg_id, seek_sec))
                return _SlowStopJob(msg_id, seek_sec=seek_sec, seg_count=20)

            ctrl._prepare_job = _fake_prepare
            real_sleep = asyncio.sleep

            async def _fast_sleep(delay, *args, **kwargs):
                if delay >= 0.5:
                    return None
                return await real_sleep(delay, *args, **kwargs)

            with patch("tgstream.helpers.stream_controller.asyncio.sleep", side_effect=_fast_sleep):
                runner_task = asyncio.create_task(ctrl._runner(cid))
                for _ in range(100):
                    if len(prepared_calls) >= 3:
                        break
                    await real_sleep(0.02)

                self.assertGreaterEqual(len(prepared_calls), 3)
                self.assertEqual(prepared_calls[2], (101, 42.0))
                self.assertFalse(ctrl.manual_jump[cid])

                ctrl.states[cid]["running"] = False
                ctrl._trigger_skip(cid)
                await asyncio.wait_for(runner_task, timeout=2.0)

        asyncio.run(_run())

    def test_is_in_scheduled_pause_window(self):
        day_sched = {"enabled": True, "start_at": "09:00", "pause_at": "23:00"}
        self.assertTrue(StreamController._is_in_scheduled_pause(day_sched, "23:30"))
        self.assertTrue(StreamController._is_in_scheduled_pause(day_sched, "02:00"))
        self.assertFalse(StreamController._is_in_scheduled_pause(day_sched, "09:00"))
        self.assertFalse(StreamController._is_in_scheduled_pause(day_sched, "14:00"))

        night_sched = {"enabled": True, "start_at": "22:00", "pause_at": "06:00"}
        self.assertTrue(StreamController._is_in_scheduled_pause(night_sched, "08:00"))
        self.assertFalse(StreamController._is_in_scheduled_pause(night_sched, "23:00"))
        self.assertTrue(StreamController._is_in_scheduled_window(night_sched, "23:00"))
        self.assertFalse(StreamController._is_in_scheduled_window(night_sched, "08:00"))
        self.assertFalse(StreamController._is_in_scheduled_pause({"enabled": False, "start_at": "09:00", "pause_at": "23:00"}, "02:00"))

    def test_playlist_m3u_excludes_idle_and_paused_channels(self):
        from tgstream.helpers.web_server import m3u_playlist

        fake_payload = {
            "channels": [
                {"cid": -1001, "channel_name": "Live Ch", "state": "live", "hls_url": "/hls/-1001/index.m3u8"},
                {"cid": -1002, "channel_name": "Sleeping Ch", "state": "sleeping", "hls_url": "/hls/-1002/index.m3u8"},
                {"cid": -1003, "channel_name": "Scheduled Off Ch", "state": "idle", "hls_url": "/hls/-1003/index.m3u8"},
                {"cid": -1004, "channel_name": "Paused Ch", "state": "paused", "hls_url": "/hls/-1004/index.m3u8"},
            ]
        }
        fake_req = types.SimpleNamespace(base_url="http://127.0.0.1:8080/")
        with patch("tgstream.helpers.web_server._collect_streams_payload", return_value=fake_payload):
            resp = asyncio.run(m3u_playlist(fake_req))
            body = resp.body.decode("utf-8")
            self.assertIn("Live Ch", body)
            self.assertIn("Sleeping Ch", body)
            self.assertNotIn("Scheduled Off Ch", body)
            self.assertNotIn("Paused Ch", body)

    def test_multiple_schedule_slots_window_and_persistence(self):
        from tgstream.helpers.playlist_manager import PlaylistManager

        pm = PlaylistManager.__new__(PlaylistManager)
        pm.schedule = {"enabled": False, "start_at": "", "pause_at": "", "slots": []}
        pm.save = lambda: None
        sched = pm.set_schedule(
            True,
            slots=[
                {"start_at": "09:00", "pause_at": "12:00"},
                {"start_at": "18:00", "pause_at": "23:00"},
            ],
            save_now=False,
        )
        self.assertEqual(sched["start_at"], "09:00")
        self.assertEqual(sched["pause_at"], "12:00")
        self.assertEqual(len(sched["slots"]), 2)

        # Active in either slot; paused outside both slots
        self.assertFalse(StreamController._is_in_scheduled_pause(sched, "10:00"))
        self.assertTrue(StreamController._is_in_scheduled_pause(sched, "15:00"))
        self.assertFalse(StreamController._is_in_scheduled_pause(sched, "20:00"))
        self.assertTrue(StreamController._is_in_scheduled_pause(sched, "23:30"))

        # Disabled individual slot is ignored while other slot stays active
        sched_partial = pm.set_schedule(
            True,
            slots=[
                {"enabled": False, "start_at": "09:00", "pause_at": "12:00"},
                {"enabled": True, "start_at": "18:00", "pause_at": "23:00"},
            ],
            save_now=False,
        )
        self.assertTrue(StreamController._is_in_scheduled_pause(sched_partial, "10:00"))
        self.assertFalse(StreamController._is_in_scheduled_pause(sched_partial, "20:00"))

    def test_status_formatters_schedule_display(self):
        from tgstream.handlers.status_formatters import fmt_schedule, state_icon

        sched = {
            "enabled": True,
            "slots": [
                {"start_at": "09:00", "pause_at": "12:00"},
                {"start_at": "18:00", "pause_at": "23:00"},
            ],
        }
        self.assertEqual(fmt_schedule(sched, in_sched_pause=True), "09:00–12:00, 18:00–23:00 (Off-hours)")
        self.assertEqual(fmt_schedule(sched, in_sched_pause=False), "09:00–12:00, 18:00–23:00 (Active)")
        self.assertEqual(
            fmt_schedule(sched, in_sched_pause=False, now_hm="20:00"),
            "09:00–12:00, 18:00–23:00 (Active) · Next: Pause at 23:00",
        )
        self.assertEqual(
            fmt_schedule(sched, in_sched_pause=True, now_hm="23:30"),
            "09:00–12:00, 18:00–23:00 (Off-hours) · Next: Start at 09:00",
        )
        self.assertEqual(fmt_schedule({"enabled": False}, in_sched_pause=False), "Off")
        self.assertEqual(state_icon({"running": False, "paused": False}, {}, in_sched_pause=True), ("⏰", "Scheduled"))
        self.assertEqual(
            state_icon({"running": True, "paused": True}, {}, in_sched_pause=True, schedule_paused=True),
            ("⏰", "Schedule Paused"),
        )
        self.assertEqual(
            state_icon(
                {"running": True, "paused": True, "paused_idle": True},
                {},
                in_sched_pause=True,
                schedule_paused=True,
            ),
            ("⏰", "Schedule Paused"),
        )
        self.assertEqual(
            state_icon(
                {"running": True, "paused": False, "paused_idle": False},
                {"running": True},
                schedule_active=True,
            ),
            ("▶️", "Live"),
        )
        self.assertEqual(
            state_icon(
                {"running": True, "paused": True, "paused_idle": False},
                {"running": False},
                schedule_active=True,
            ),
            ("⏸", "Paused"),
        )

    def test_schedule_status_tracks_pause_resume_and_restart(self):
        async def run():
            cid = -100654
            ctrl = StreamController(asyncio.get_running_loop())
            ctrl.playlist_managers[cid] = types.SimpleNamespace(
                schedule={"enabled": True, "start_at": "09:00", "pause_at": "23:00"}
            )
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": False}
            stream = {"running": True}

            async def stop_channel(_cid):
                ctrl.states[cid] = {"running": False, "paused": False, "paused_idle": False}

            async def start_channel(_cid):
                ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": False}

            ctrl.stop = stop_channel
            ctrl.start = start_channel

            with patch("tgstream.helpers.stream_controller.schedule_log_alert"):
                self.assertEqual(state_icon(ctrl.states[cid], stream, schedule_active=True)[1], "Live")
                ctrl.pause(cid)
                self.assertEqual(state_icon(ctrl.states[cid], stream, schedule_active=True)[1], "Paused")
                ctrl.resume(cid)
                self.assertEqual(state_icon(ctrl.states[cid], stream, schedule_active=True)[1], "Live")
                ctrl.pause(cid)
                await ctrl.restart(cid)
                self.assertEqual(
                    state_icon(
                        ctrl.states[cid],
                        stream,
                        schedule_active=True,
                        schedule_paused=cid in ctrl._scheduled_paused,
                    )[1],
                    "Schedule Paused",
                )

        from tgstream.handlers.status_formatters import state_icon

        asyncio.run(run())

    def test_disabling_schedule_auto_starts_skipped_and_resumes_paused(self):
        async def _run():
            loop = asyncio.get_running_loop()
            ctrl = StreamController(loop)
            cid_skip = -100777
            cid_pause = -100888

            pm_skip = _FakePlaylistManager(cid_skip)
            pm_skip.schedule = {"enabled": False, "start_at": "", "pause_at": "", "slots": []}
            pm_pause = _FakePlaylistManager(cid_pause)
            pm_pause.schedule = {"enabled": False, "start_at": "", "pause_at": "", "slots": []}

            ctrl.playlist_managers[cid_skip] = pm_skip
            ctrl.playlist_managers[cid_pause] = pm_pause
            ctrl.states[cid_skip] = {"running": False, "paused": False, "paused_idle": False}
            ctrl.states[cid_pause] = {"running": True, "paused": True, "paused_idle": False}
            ctrl._scheduled_skipped.add(cid_skip)
            ctrl._scheduled_paused.add(cid_pause)

            started = []
            resumed = []

            async def _fake_start(cid=None):
                started.append(cid)

            ctrl.start = _fake_start
            ctrl.resume = lambda cid: resumed.append(cid)

            await ctrl.apply_schedule_update(cid_skip)
            await ctrl.apply_schedule_update(cid_pause)

            self.assertEqual(started, [cid_skip])
            self.assertEqual(resumed, [cid_pause])
            self.assertNotIn(cid_skip, ctrl._scheduled_skipped)
            self.assertNotIn(cid_pause, ctrl._scheduled_paused)

            # Saving an off-hours schedule on a running channel pauses it immediately
            pm_live = _FakePlaylistManager(-100999)
            pm_live.schedule = {
                "enabled": True,
                "start_at": "09:00",
                "pause_at": "10:00",
                "slots": [{"enabled": True, "start_at": "09:00", "pause_at": "10:00"}],
            }
            ctrl.playlist_managers[-100999] = pm_live
            ctrl.states[-100999] = {"running": True, "paused": False, "paused_idle": False}
            paused_calls = []
            ctrl.pause = lambda cid: paused_calls.append(cid)
            with patch.object(StreamController, "_is_in_scheduled_pause", return_value=True):
                await ctrl.apply_schedule_update(-100999)
            self.assertEqual(paused_calls, [-100999])
            self.assertIn(-100999, ctrl._scheduled_paused)

        asyncio.run(_run())

    def test_schedule_pauses_and_resumes_playlist_scanner(self):
        async def _run():
            ctrl = StreamController(asyncio.get_running_loop())
            cid = -100123
            pm = _FakePlaylistManager(cid)
            pm.schedule = {"off": True}
            pm.running = True
            pm._paused = False
            pm.pause = lambda: setattr(pm, "_paused", True)
            pm.resume = lambda: setattr(pm, "_paused", False)
            ctrl.playlist_managers[cid] = pm
            ctrl.states[cid] = {"running": True, "paused": False, "paused_idle": False}
            ctrl._persist_playback_position = lambda *_args, **_kwargs: None

            with (
                patch.object(
                    StreamController,
                    "_is_in_scheduled_pause",
                    side_effect=lambda schedule, _now: schedule.get("off", False),
                ),
                patch("tgstream.helpers.stream_controller.schedule_log_alert"),
            ):
                await ctrl.apply_schedule_update(cid)
                self.assertTrue(pm._paused)
                self.assertIn(cid, ctrl._scheduled_scanners_paused)
                self.assertIn(cid, ctrl._scheduled_paused)

                pm.schedule["off"] = False
                await ctrl.apply_schedule_update(cid)

            self.assertFalse(pm._paused)
            self.assertNotIn(cid, ctrl._scheduled_scanners_paused)
            self.assertFalse(ctrl.states[cid]["paused"])

        asyncio.run(_run())

    def test_telegram_schedule_slot_parser(self):
        from tgstream.handlers.status import _parse_schedule_slot_spec

        self.assertEqual(_parse_schedule_slot_spec("09:00-23:00"), ("09:00", "23:00"))
        self.assertEqual(_parse_schedule_slot_spec("9:05 18:30"), ("09:05", "18:30"))
        self.assertIsNone(_parse_schedule_slot_spec("25:00-10:00"))
        self.assertIsNone(_parse_schedule_slot_spec("invalid"))

    def test_fmt_schedule_countdown(self):
        from datetime import datetime
        from tgstream.handlers.status_formatters import fmt_schedule_countdown

        sched = {
            "enabled": True,
            "slots": [{"enabled": True, "start_at": "09:00", "pause_at": "23:00"}],
        }
        now_dt = datetime(2026, 12, 26, 21, 15, 0)
        ic, compact, detail = fmt_schedule_countdown(sched, now_dt)
        self.assertEqual(ic, "⏸")
        self.assertEqual(compact, "1h 45m")
        self.assertIn("Pause at 23:00", detail)
        self.assertEqual(fmt_schedule_countdown({"enabled": False}, now_dt), ("", "", ""))

    def test_state_icon_precedence_and_next_start_helper(self):
        from tgstream.handlers.status_formatters import fmt_next_schedule_start, state_icon

        # Active stream overrides scheduled off-hours
        self.assertEqual(
            state_icon({"running": True, "paused": False, "paused_idle": False}, {"running": True}, in_sched_pause=True),
            ("▶️", "Live"),
        )
        self.assertEqual(
            state_icon({"running": True, "paused": False, "paused_idle": False}, {"running": False}, in_sched_pause=True),
            ("⏳", "Buffering"),
        )
        self.assertEqual(
            state_icon({"running": True, "paused": False, "paused_idle": True}, {"running": False}, in_sched_pause=True),
            ("⏰", "Scheduled • Sleeping"),
        )
        # Scheduled off-hours overrides idle-sleeping
        self.assertEqual(
            state_icon({"running": True, "paused": False, "paused_idle": True}, {}, in_sched_pause=True),
            ("⏰", "Scheduled • Sleeping"),
        )
        self.assertEqual(
            state_icon({"running": True, "paused": False, "paused_idle": True}, {}, in_sched_pause=False),
            ("💤", "Sleeping"),
        )
        self.assertEqual(
            state_icon(
                {"running": True, "paused": False, "paused_idle": True},
                {},
                in_sched_pause=False,
                schedule_active=True,
            ),
            ("⏰", "Schedule • Sleeping"),
        )

        multi_sched = {
            "enabled": True,
            "start_at": "07:00",
            "pause_at": "10:00",
            "slots": [
                {"enabled": False, "start_at": "07:00", "pause_at": "10:00"},
                {"enabled": True, "start_at": "14:00", "pause_at": "16:00"},
                {"enabled": True, "start_at": "20:00", "pause_at": "23:00"},
            ],
        }
        self.assertEqual(fmt_next_schedule_start(multi_sched, "15:00"), "20:00")
        self.assertEqual(fmt_next_schedule_start(multi_sched, "21:00"), "14:00")
        self.assertEqual(fmt_next_schedule_start({"enabled": False, "start_at": "09:00"}, "08:00"), "")

    def test_channel_buttons_and_bulk_targets_respect_schedule_rules(self):
        from tgstream.handlers import status as status_mod

        cid_live = -100111
        cid_sched_stop = -100222
        cid_sched_pause = -100333
        cid_sched_sleep = -100444
        cid_idle = -100555

        pms = {
            cid_live: types.SimpleNamespace(schedule={"enabled": False}),
            cid_sched_stop: types.SimpleNamespace(schedule={"enabled": True, "start_at": "18:00", "pause_at": "22:00"}),
            cid_sched_pause: types.SimpleNamespace(schedule={"enabled": True, "start_at": "18:00", "pause_at": "22:00"}),
            cid_sched_sleep: types.SimpleNamespace(schedule={"enabled": True, "start_at": "18:00", "pause_at": "22:00"}),
            cid_idle: types.SimpleNamespace(schedule={"enabled": False}),
        }
        states = {
            cid_live: {"running": True, "paused": False, "paused_idle": False},
            cid_sched_stop: {"running": False, "paused": False, "paused_idle": False},
            cid_sched_pause: {"running": True, "paused": True, "paused_idle": False},
            cid_sched_sleep: {"running": True, "paused": False, "paused_idle": True},
            cid_idle: {"running": False, "paused": False, "paused_idle": False},
        }
        fake_ctrl = types.SimpleNamespace(
            playlist_managers=pms,
            states=states,
            _scheduled_skipped={cid_sched_stop},
            _scheduled_paused={cid_sched_pause},
            status=lambda c: {"controller": states[c], "playback_mode": "loop-all", "play_next_queue": []},
        )

        with (
            patch.object(status_mod, "controller", fake_ctrl),
            patch.object(StreamController, "_is_in_scheduled_pause", side_effect=lambda s, _hm: bool(s and s.get("enabled"))),
        ):
            bulk = status_mod._dashboard_bulk_targets()
            self.assertEqual(bulk["start"], [cid_idle])
            self.assertEqual(bulk["pause"], [cid_live])
            self.assertEqual(bulk["resume"], [])
            self.assertEqual(bulk["restart"], [cid_live])
            self.assertEqual(set(bulk["stop"]), {cid_live, cid_sched_pause, cid_sched_sleep})

            # Idle -> Start (not Pause, not Stop)
            idle_btns = [b for row in status_mod.build_channel_buttons(cid_idle).inline_keyboard for b in row]
            idle_cbs = [b.callback_data for b in idle_btns]
            self.assertIn(f"remote_start:{cid_idle}", idle_cbs)
            self.assertNotIn(f"remote_pause:{cid_idle}", idle_cbs)
            self.assertNotIn(f"remote_confirm:stop:{cid_idle}", idle_cbs)

            # Scheduled stopped -> Start Now
            sched_stop_btns = [b for row in status_mod.build_channel_buttons(cid_sched_stop).inline_keyboard for b in row]
            self.assertTrue(any(b.callback_data == f"remote_start:{cid_sched_stop}" and "Start Now" in b.text for b in sched_stop_btns))

            # Scheduled paused -> Resume Now + Stop (not Pause)
            sched_pause_btns = [b for row in status_mod.build_channel_buttons(cid_sched_pause).inline_keyboard for b in row]
            sched_pause_cbs = [b.callback_data for b in sched_pause_btns]
            self.assertTrue(any(b.callback_data == f"remote_resume:{cid_sched_pause}" and "Resume Now" in b.text for b in sched_pause_btns))
            self.assertIn(f"remote_confirm:stop:{cid_sched_pause}", sched_pause_cbs)
            self.assertNotIn(f"remote_pause:{cid_sched_pause}", sched_pause_cbs)


if __name__ == "__main__":
    unittest.main()
