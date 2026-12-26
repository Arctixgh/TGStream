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


if __name__ == "__main__":
    unittest.main()
