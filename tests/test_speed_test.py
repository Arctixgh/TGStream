import asyncio
from concurrent.futures import ThreadPoolExecutor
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
        self._orig_load_cursor = ClientManager._least_loaded_cursor

    def tearDown(self):
        ClientManager.multi_clients = self._orig_clients
        ClientManager.work_loads = self._orig_loads
        ClientManager.client_dc_map = self._orig_dc
        ClientManager._least_loaded_cursor = self._orig_load_cursor

    def test_least_loaded_selection_rotates_ties_and_respects_active_loads(self):
        ClientManager.multi_clients = {
            1: SimpleNamespace(),
            2: SimpleNamespace(),
            3: SimpleNamespace(),
        }
        ClientManager.work_loads = {1: 0, 2: 0, 3: 0}
        ClientManager._least_loaded_cursor = 0

        selected = [ClientManager.get_least_loaded()[0] for _ in range(6)]
        self.assertEqual(selected, [1, 2, 3, 1, 2, 3])

        ClientManager.work_loads = {1: 4, 2: 1, 3: 1}
        selected = [ClientManager.get_least_loaded()[0] for _ in range(4)]
        self.assertEqual(set(selected), {2, 3})
        self.assertEqual(selected.count(2), selected.count(3))

    def test_least_loaded_selection_deduplicates_worker_ids(self):
        ClientManager.multi_clients = {
            1: SimpleNamespace(),
            2: SimpleNamespace(),
        }
        ClientManager.work_loads = {1: 0, 2: 0}
        ClientManager._least_loaded_cursor = 0

        selected = [
            ClientManager.get_least_loaded([1, 1, 2])[0]
            for _ in range(6)
        ]

        self.assertEqual(selected, [1, 2, 1, 2, 1, 2])

        with ThreadPoolExecutor(max_workers=8) as executor:
            concurrent = list(
                executor.map(
                    lambda _: ClientManager.get_least_loaded([1, 2])[0],
                    range(100),
                )
            )

        self.assertEqual(concurrent.count(1), 50)
        self.assertEqual(concurrent.count(2), 50)

    def test_load_counter_updates_are_thread_safe(self):
        worker_count = 8
        updates_per_worker = 200
        ClientManager.work_loads = {21: 0}

        def update_loads(update):
            operation, count = update
            for _ in range(count):
                operation(21)

        updates = [
            (ClientManager.add_load, updates_per_worker)
            for _ in range(worker_count)
        ]
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            list(executor.map(update_loads, updates))

        self.assertEqual(ClientManager.work_loads[21], worker_count * updates_per_worker)

        updates = [
            (ClientManager.remove_load, updates_per_worker)
            for _ in range(worker_count)
        ]
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            list(executor.map(update_loads, updates))

        self.assertEqual(ClientManager.work_loads[21], 0)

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

    def test_speed_cmd_accepts_post_link_and_ids(self):
        from unittest.mock import AsyncMock
        from tgstream.handlers import speed as speed_mod

        self.assertEqual(
            speed_mod.parse_speed_post_link("https://t.me/c/1611113667/872"),
            (-1001611113667, 872),
        )
        self.assertEqual(
            speed_mod.parse_speed_post_link("https://t.me/c/1611113667/12/872?single"),
            (-1001611113667, 872),
        )
        self.assertEqual(
            speed_mod.parse_speed_post_link("https://t.me/somechannel/42"),
            ("somechannel", 42),
        )
        self.assertIsNone(speed_mod.parse_speed_post_link("not-a-link"))

        async def run():
            mock_run = AsyncMock(return_value=[])
            mock_reply = AsyncMock(return_value=SimpleNamespace(id=1))
            mock_edit = AsyncMock()
            with (
                patch.object(speed_mod, "run_speed_test", mock_run),
                patch.object(speed_mod, "reply_rich", mock_reply),
                patch.object(speed_mod, "edit_rich", mock_edit),
            ):
                msg = SimpleNamespace(text="/speed https://t.me/c/1611113667/872")
                await speed_mod.speed_test_cmd.__wrapped__(None, msg)
                mock_run.assert_awaited_once()
                self.assertEqual(mock_run.call_args.kwargs["chat_id"], -1001611113667)
                self.assertEqual(mock_run.call_args.kwargs["message_id"], 872)
                result_markup = mock_edit.await_args.kwargs["reply_markup"]
                result_copies = [
                    button.copy_text.text
                    for row in result_markup.inline_keyboard
                    for button in row
                    if button.copy_text is not None
                ]
                self.assertEqual(result_copies, ["-1001611113667", "872"])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
