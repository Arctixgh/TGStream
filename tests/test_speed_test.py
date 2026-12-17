import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tgstream.helpers import client_speed
from tgstream.helpers.tgstream_client import ClientManager


class _FakeMediaSession:
    def __init__(self, payload: bytes, delay: float = 0.0):
        self.payload = payload
        self.delay = delay

    async def send(self, req):
        if self.delay:
            await asyncio.sleep(self.delay)
        off = getattr(req, "offset", 0)
        lim = getattr(req, "limit", len(self.payload))
        return SimpleNamespace(bytes=self.payload[off : off + lim])


class _FakeByteStreamer:
    def __init__(self, client):
        self.client = client

    async def get_file_properties(self, chat_id, message_id):
        if self.client.mode == "channel_invalid":
            raise ValueError('Telegram says: [400 CHANNEL_INVALID] - The channel parameter is invalid (caused by "channels.GetChannels")')
        return SimpleNamespace(file_size=len(self.client.payload))

    async def _get_media_session(self, file_id):
        return _FakeMediaSession(self.client.payload, delay=self.client.delay)

    async def stop(self):
        return None


class TestSpeedTest(unittest.TestCase):
    def setUp(self):
        self._orig_clients = dict(ClientManager.multi_clients)
        self._orig_loads = dict(ClientManager.work_loads)
        self._orig_dc = dict(ClientManager.client_dc_map)

    def tearDown(self):
        ClientManager.multi_clients = self._orig_clients
        ClientManager.work_loads = self._orig_loads
        ClientManager.client_dc_map = self._orig_dc

    def test_early_eof_channel_error_and_timeout_do_not_deadlock(self):
        small_payload = b"A" * (600 * 1024)  # < TEST_CHUNK_SIZE (triggers early eof_reached)
        ClientManager.multi_clients = {
            1: SimpleNamespace(mode="ok", payload=small_payload, delay=0.0),
            2: SimpleNamespace(mode="channel_invalid", payload=b"", delay=0.0),
            3: SimpleNamespace(mode="ok", payload=small_payload, delay=0.5),
        }
        ClientManager.work_loads = {1: 0, 2: 0, 3: 0}
        ClientManager.client_dc_map = {1: 1, 2: 1, 3: 5}

        async def _fake_loc(_file_id):
            return object()

        async def run():
            with (
                patch.object(client_speed, "ByteStreamer", _FakeByteStreamer),
                patch.object(client_speed, "OVERALL_CLIENT_TIMEOUT", 0.2),
            ):
                _FakeByteStreamer._get_location = staticmethod(_fake_loc)
                return await asyncio.wait_for(
                    client_speed.run_speed_test(-1003367132411, 1033),
                    timeout=3.0,
                )

        results = asyncio.run(run())
        self.assertEqual(len(results), 3)

        by_id = {r["client_index"]: r for r in results}
        self.assertIsNone(by_id[1]["error"])
        self.assertEqual(by_id[1]["bytes_downloaded"], len(small_payload))
        self.assertGreater(by_id[1]["speed_mbps"], 0)

        self.assertEqual(by_id[2]["error"], "No channel access")
        self.assertIn("Timed out", by_id[3]["error"])
        # Loads cleanly released back to 0
        self.assertEqual(ClientManager.work_loads, {1: 0, 2: 0, 3: 0})


if __name__ == "__main__":
    unittest.main()
