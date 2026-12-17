import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace

from tgstream.handlers.status import fmt_playback_end
from tgstream.helpers.hls_session import HLSStreamSession
from tgstream.helpers.stream_controller import StreamController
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
        ctrl.byte_streamers[cid] = _DummyStreamer(duration=120.0)
        ctrl.hls_sessions[cid] = SimpleNamespace(running=True, current_job_published_sec=30.0)
        ctrl.playlist_managers[cid] = SimpleNamespace(status=lambda: {"channel_name": "Test"})
        ctrl.playlist_players[cid] = SimpleNamespace(status=lambda: {"current_index": 0, "playlist_size": 1})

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


if __name__ == "__main__":
    unittest.main()
