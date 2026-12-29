import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tgstream.handlers.status import fmt_playback_end
from tgstream.helpers.hls_cleaner import VideoSegmentJob
from tgstream.helpers.hls_session import HLSStreamSession
from tgstream.helpers import stream_controller as sc_mod
from tgstream.helpers.stream_controller import StreamController
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import enrich_log_channel_ids, format_channel_label
from tgstream.utils.pro import format_seek_ts, parse_seek_spec
from tests.test_hls_pts import (
    _build_pat_packet,
    _build_pes_pts_packet,
    _build_pmt_packet,
)


class _DummyStreamer:
    def __init__(self, duration: float):
        self._duration = duration

    def get_status(self):
        return {"running": True, "duration": self._duration, "progress": 25.0}


class TestPlaybackETA(unittest.TestCase):
    def test_format_channel_label_keeps_cid_and_truncates_long_name(self):
        cid = -100123456789
        self.assertEqual(format_channel_label(cid, "My Channel"), "My Channel (-100123456789)")
        long_name = "A very long Telegram channel name that should not overflow logs"
        label = format_channel_label(cid, long_name)
        self.assertIn(str(cid), label)
        self.assertIn("…", label)
        self.assertLessEqual(len(label), 32 + len(str(cid)) + 3)
        self.assertEqual(format_channel_label(cid, ""), str(cid))

    def test_enrich_log_channel_ids_replaces_exact_cid_brackets(self):
        cid = -100555
        text = f"[{cid}] Live HLS session started"
        enriched = enrich_log_channel_ids(text)
        self.assertIn(str(cid), enriched)
        self.assertTrue(enriched.startswith("["))

    def test_hls_session_tracks_published_seconds_and_resets_per_job(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmpdir:
                sess = HLSStreamSession(-100777, output_root=tmpdir, hls_time=2)
                await sess.start()
                try:
                    raw_ts = (
                        _build_pat_packet()
                        + _build_pmt_packet()
                        + _build_pes_pts_packet(0x0100, 0xE0, 90_000)
                    )
                    seg1 = os.path.join(tmpdir, "s1.ts")
                    seg2 = os.path.join(tmpdir, "s2.ts")
                    seg3 = os.path.join(tmpdir, "s3.ts")
                    for p in (seg1, seg2, seg3):
                        with open(p, "wb") as f:
                            f.write(raw_ts)

                    self.assertTrue(await sess.publish_segment(seg1, duration=2.5, job_id="job_a"))
                    self.assertTrue(await sess.publish_segment(seg2, duration=2.0, job_id="job_a"))
                    self.assertAlmostEqual(sess.current_job_published_sec, 4.5)

                    # New video resets elapsed counter
                    self.assertTrue(await sess.publish_segment(seg3, duration=3.0, job_id="job_b"))
                    self.assertAlmostEqual(sess.current_job_published_sec, 3.0)
                finally:
                    await sess.stop()

        asyncio.run(run())

    def test_controller_status_and_formatter_compute_remaining_and_paused(self):
        ctrl = StreamController(loop=None, channels_file="unused.json")
        cid = -100555
        ctrl.states[cid] = {"running": True, "paused": False}
        streamer = _DummyStreamer(duration=120.0)
        ctrl.byte_streamers[cid] = streamer
        ctrl.active_jobs[cid] = SimpleNamespace(
            msg_id=99,
            start_offset_sec=0.0,
            streamer=streamer,
        )
        ctrl.hls_sessions[cid] = SimpleNamespace(running=True, current_job_published_sec=30.0)
        ctrl.playlist_managers[cid] = SimpleNamespace(status=lambda: {"channel_name": "Test"})
        ctrl.playlist_players[cid] = SimpleNamespace(
            get_current=lambda: 99,
            status=lambda: {"current_index": 0, "playlist_size": 1},
        )

        st = ctrl.status(cid)
        pb = st["playback"]
        self.assertEqual(pb["duration_sec"], 120.0)
        self.assertEqual(pb["elapsed_sec"], 30.0)
        self.assertEqual(pb["remaining_sec"], 90.0)
        self.assertIsNotNone(pb["ends_at_ts"])

        pos, ends, compact = fmt_playback_end(st["controller"], pb)
        self.assertEqual(pos, "00:30 / 02:00")
        self.assertIn("01:30 left", ends)
        self.assertIn("01:30", compact)

        ctrl.states[cid]["paused"] = True
        st_paused = ctrl.status(cid)
        self.assertIsNone(st_paused["playback"]["ends_at_ts"])
        _, ends_paused, compact_paused = fmt_playback_end(st_paused["controller"], st_paused["playback"])
        self.assertIn("Paused", ends_paused)
        self.assertEqual(compact_paused, "Paused")

    def test_controller_status_uses_current_prebuffer_during_next_transition(self):
        ctrl = StreamController(loop=None, channels_file="unused.json")
        cid = -100555
        old_streamer = SimpleNamespace(
            get_status=lambda: {"msg_id": 41, "duration": 60.0}
        )
        next_streamer = SimpleNamespace(
            get_status=lambda: {"msg_id": 42, "duration": 180.0}
        )
        active_job = SimpleNamespace(
            msg_id=41,
            start_offset_sec=0.0,
            streamer=old_streamer,
        )
        prebuffer_job = SimpleNamespace(
            msg_id=42,
            start_offset_sec=0.0,
            streamer=next_streamer,
        )
        ctrl.states[cid] = {"running": True, "paused": False}
        ctrl.byte_streamers[cid] = old_streamer
        ctrl.active_jobs[cid] = active_job
        ctrl.prebuffer_jobs[cid] = prebuffer_job
        ctrl.hls_sessions[cid] = SimpleNamespace(
            running=True,
            current_job_published_sec=55.0,
        )
        ctrl.playlist_players[cid] = SimpleNamespace(
            get_current=lambda: 42,
            status=lambda: {"current_index": 1, "playlist_size": 2},
        )
        ctrl.playlist_managers[cid] = SimpleNamespace(status=lambda: {})

        data = ctrl.status(cid)

        self.assertEqual(data["stream"]["msg_id"], 42)
        self.assertEqual(data["playback"]["duration_sec"], 180.0)
        self.assertEqual(data["playback"]["elapsed_sec"], 0.0)
        self.assertEqual(data["playback"]["remaining_sec"], 180.0)

    def test_stream_worker_selection_uses_least_loaded_channel_ready_workers(self):
        cid = -100555
        ctrl = StreamController(loop=None, channels_file="unused.json")
        ctrl.last_client[cid] = 2
        workers = {
            1: SimpleNamespace(name="not-ready"),
            2: SimpleNamespace(name="previous"),
            3: SimpleNamespace(name="least-loaded"),
        }
        with (
            patch.object(ClientManager, "multi_clients", workers),
            patch.object(ClientManager, "work_loads", {1: 0, 2: 2, 3: 2}),
            patch.object(
                ClientManager,
                "channel_membership",
                {cid: {"ready_workers": [2, 3]}},
            ),
            patch.object(ClientManager, "_least_loaded_cursor", 0),
        ):
            worker_id, client = ctrl._get_next_client(cid)

        # Ready workers [2,3] both have load 2, but worker 1 (not ready) has load 0.
        # The improved logic expands to all workers and picks the idle worker 1.
        self.assertEqual(worker_id, 1)
        self.assertIs(client, workers[1])

    def test_stream_worker_selection_distributes_evenly_across_idle_workers(self):
        cid = -100555
        ctrl = StreamController(loop=None, channels_file="unused.json")
        ctrl.last_client[cid] = 6
        ctrl.active_jobs[-100111] = SimpleNamespace(client_index=6)
        ctrl.prebuffer_jobs[-100111] = SimpleNamespace(client_index=7)
        workers = {i: SimpleNamespace(name=f"w{i}") for i in range(1, 8)}
        with (
            patch.object(ClientManager, "multi_clients", workers),
            patch.object(ClientManager, "work_loads", {i: 0 for i in range(1, 8)}),
            patch.object(ClientManager, "channel_membership", {}),
            patch.object(ClientManager, "_least_loaded_cursor", 0),
        ):
            picked = []
            for idx in range(5):
                w_id, _ = ctrl._get_next_client(cid)
                ctrl.active_jobs[-100200 - idx] = SimpleNamespace(client_index=w_id)
                picked.append(w_id)

        # Workers 6 and 7 already have active/prebuffer jobs, so all 5 idle workers 1..5 are picked once each.
        self.assertEqual(sorted(picked), [1, 2, 3, 4, 5])

    def test_playback_uses_video_stream_duration_when_format_duration_missing(self):
        class _FakeProbe:
            returncode = 0

            async def communicate(self):
                return (
                    b'{"streams":[{"codec_name":"h264","pix_fmt":"yuv420p","duration":"123.5"}]}',
                    b"",
                )

        async def run():
            with tempfile.TemporaryDirectory() as tmpdir:
                job = VideoSegmentJob(
                    cid=-100555,
                    msg_id=44,
                    client=SimpleNamespace(),
                    client_index=0,
                    output_root=tmpdir,
                )
                job.streamer._status = {"duration": 0.0}
                with (
                    patch(
                        "tgstream.helpers.hls_cleaner.Telegram.HLS_VIDEO_MODE",
                        "auto",
                    ),
                    patch(
                        "asyncio.create_subprocess_exec",
                        new=AsyncMock(return_value=_FakeProbe()),
                    ) as mock_exec,
                    patch(
                        "tgstream.helpers.hls_cleaner.probe_video_metadata",
                        new=AsyncMock(),
                    ) as mock_metadata_fallback,
                ):
                    transcode = await job._needs_video_transcode(
                        "http://127.0.0.1/internal"
                    )

                probe_args = mock_exec.await_args.args
                entries = probe_args[probe_args.index("-show_entries") + 1]
                self.assertIn("format=duration", entries)
                self.assertIn(
                    "stream=index,codec_type,codec_name,pix_fmt,width,height,duration,channels",
                    entries,
                )
                self.assertIn("stream_tags=language,title", entries)
                mock_metadata_fallback.assert_not_awaited()
                return transcode, job.duration, job.streamer._status["duration"]

        transcode, job_duration, status_duration = asyncio.run(run())
        self.assertFalse(transcode)
        self.assertEqual(job_duration, 123.5)
        self.assertEqual(status_duration, 123.5)

    def test_playback_falls_back_to_jump_metadata_probe_when_duration_is_missing(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmpdir:
                client = SimpleNamespace()
                job = VideoSegmentJob(
                    cid=-100555,
                    msg_id=44,
                    client=client,
                    client_index=3,
                    output_root=tmpdir,
                )
                job.streamer._status = {"duration": 0.0}
                with (
                    patch(
                        "tgstream.helpers.hls_cleaner.Telegram.HLS_VIDEO_MODE",
                        "auto",
                    ),
                    patch.object(
                        job,
                        "_probe_media",
                        new=AsyncMock(return_value=("h264", "yuv420p", 0.0)),
                    ),
                    patch(
                        "tgstream.helpers.hls_cleaner.probe_video_metadata",
                        new=AsyncMock(return_value={"duration": 123.5}),
                    ) as mock_metadata,
                ):
                    transcode = await job._needs_video_transcode(
                        "http://127.0.0.1/internal"
                    )

                mock_metadata.assert_awaited_once_with(
                    client,
                    -100555,
                    44,
                    client_index=3,
                )
                return transcode, job.duration, job.streamer._status["duration"]

        transcode, job_duration, status_duration = asyncio.run(run())
        self.assertFalse(transcode)
        self.assertEqual(job_duration, 123.5)
        self.assertEqual(status_duration, 123.5)

    def test_parse_seek_spec_variants(self):
        self.assertEqual(parse_seek_spec("90", 10.0, 200.0), 90.0)
        self.assertEqual(parse_seek_spec("90s", 10.0, 200.0), 90.0)
        self.assertEqual(parse_seek_spec("1.5h", 10.0, 7200.0), 5400.0)
        self.assertEqual(parse_seek_spec("1:2:3", 0.0, 4000.0), 3723.0)
        self.assertEqual(parse_seek_spec("02:30", 0.0, 300.0), 150.0)
        self.assertEqual(parse_seek_spec("1:05:10", 0.0, 5000.0), 3910.0)
        self.assertEqual(parse_seek_spec("+30s", 40.0, 200.0), 70.0)
        self.assertEqual(parse_seek_spec("-25", 10.0, 200.0), 0.0)
        self.assertEqual(parse_seek_spec("+2m", 60.0, 100.0), 98.0)  # clamped to dur - 2.0
        self.assertEqual(parse_seek_spec("50%", 0.0, 240.0), 120.0)
        self.assertEqual(format_seek_ts(3910.0), "1:05:10")
        self.assertEqual(format_seek_ts(95.0), "1:35")
        with self.assertRaises(ValueError):
            parse_seek_spec("50%", 0.0, 0.0)
        with self.assertRaises(ValueError):
            parse_seek_spec("bad:xx:00", 0.0, 100.0)

    def test_ffmpeg_launch_places_ss_before_input_and_controller_tracks_offset(self):
        captured_cmds = []

        class _FakeProc:
            pid = 9991
            returncode = 0
            stderr = SimpleNamespace(readline=AsyncMock(return_value=b""))

            async def wait(self):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        async def _fake_exec(*cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            return _FakeProc()

        async def run():
            with tempfile.TemporaryDirectory() as tmpdir:
                job = VideoSegmentJob(
                    cid=-100555,
                    msg_id=42,
                    client=SimpleNamespace(),
                    client_index=0,
                    output_root=tmpdir,
                    start_offset_sec=95.0,
                )
                os.makedirs(job.staging_dir, exist_ok=True)
                with patch("asyncio.create_subprocess_exec", _fake_exec):
                    rc, _ = await job._launch_ffmpeg(transcode_video=False)
                self.assertEqual(rc, 0)

        asyncio.run(run())
        self.assertEqual(len(captured_cmds), 1)
        cmd = captured_cmds[0]
        self.assertIn("-ss", cmd)
        ss_idx = cmd.index("-ss")
        i_idx = cmd.index("-i")
        self.assertLess(ss_idx, i_idx)
        self.assertEqual(cmd[ss_idx + 1], "95.000")

        # Verify StreamController.seek() + offset-aware status() & Stream Seeked alert
        ctrl = StreamController(loop=None, channels_file="unused.json")
        cid = -100555
        ctrl.states[cid] = {"running": True, "paused": False}
        ctrl.last_client[cid] = 1
        ctrl.skip_flags[cid] = False
        ctrl.manual_jump[cid] = False
        ctrl._interrupt_events[cid] = asyncio.Event()
        streamer = _DummyStreamer(duration=300.0)
        ctrl.active_jobs[cid] = SimpleNamespace(
            msg_id=42,
            file_name="Ep42.mkv",
            start_offset_sec=90.0,
            streamer=streamer,
        )
        ctrl.byte_streamers[cid] = streamer
        ctrl.hls_sessions[cid] = SimpleNamespace(
            running=True,
            current_job_published_sec=15.0,
            interrupt_wait=lambda: None,
        )
        ctrl.playlist_managers[cid] = SimpleNamespace(status=lambda: {"channel_name": "Test"})
        ctrl.playlist_players[cid] = SimpleNamespace(
            status=lambda: {"current_index": 0, "playlist_size": 1},
            get_current=lambda: 42,
            set_current_by_id=lambda mid: mid == 42,
            next=lambda: None,
            previous=lambda: None,
        )

        st = ctrl.status(cid)
        self.assertEqual(st["playback"]["start_offset_sec"], 90.0)
        self.assertEqual(st["playback"]["elapsed_sec"], 105.0)
        self.assertEqual(st["playback"]["remaining_sec"], 195.0)
        self.assertEqual(st["stream"]["progress"], 35.0)

        alerts_captured = []
        with patch.object(sc_mod, "schedule_log_alert", lambda title, details, **kw: alerts_captured.append((title, dict(details), kw))):
            target = ctrl.seek(cid, delta=30.0)
        self.assertEqual(target, 135.0)
        self.assertEqual(ctrl.pending_seek[cid], 135.0)
        self.assertTrue(ctrl.manual_jump[cid])
        self.assertTrue(ctrl._interrupt_events[cid].is_set())
        self.assertEqual(alerts_captured[-1][0], "Stream Seeked")
        self.assertEqual(alerts_captured[-1][1]["Playing File"], "Ep42.mkv")
        self.assertIn("2:15", alerts_captured[-1][1]["Seek To"])

    def test_seek_bytes_sent_aligns_with_seek_offset_and_ignores_probes(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmpdir:
                job = VideoSegmentJob(
                    cid=-100555,
                    msg_id=43,
                    client=SimpleNamespace(),
                    client_index=0,
                    output_root=tmpdir,
                    start_offset_sec=150.0,
                )
                job.duration = 300.0
                job.file_size = 200 * 1024 * 1024
                job.part_count = 200
                job._refresh_seek_baseline()
                job._start_time = asyncio.get_running_loop().time() - 2.0

                # Probe traffic must not alter bytes_sent
                job._probing = True
                job.on_bytes_fed(1024 * 1024, byte_pos=1024 * 1024, req_start=0, req_sent=1024 * 1024)
                job._probing = False
                self.assertEqual(job._bytes_fed, 0)

                # Small header/moov probes keep Size near estimated 50% baseline (100 MB)
                job.on_bytes_fed(256 * 1024, byte_pos=256 * 1024, req_start=0, req_sent=256 * 1024)
                job.on_bytes_fed(512 * 1024, byte_pos=200 * 1024 * 1024, req_start=199 * 1024 * 1024, req_sent=512 * 1024)
                self.assertAlmostEqual(
                    job.streamer._status["bytes_sent"],
                    100 * 1024 * 1024 + 768 * 1024,
                    delta=4096,
                )

                # Main sequential range at VBR offset 108 MB -> Size locks onto actual cursor
                job.on_bytes_fed(
                    2 * 1024 * 1024,
                    byte_pos=110 * 1024 * 1024,
                    req_start=108 * 1024 * 1024,
                    req_sent=2 * 1024 * 1024,
                )
                self.assertEqual(job.streamer._status["bytes_sent"], 110 * 1024 * 1024)
                self.assertEqual(job.streamer._status["current_part"], 110)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
