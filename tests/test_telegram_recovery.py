import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram.errors import (
    ChannelPrivate,
    FileReferenceExpired,
    FloodWait,
    SessionRevoked,
    Timeout,
)

from tgstream.helpers.telegram_recovery import (
    RecoveryKind,
    classify_telegram_exception,
    retry_telegram_operation,
)
from tgstream.helpers.tgstream_client import ClientManager, TokenParser
from tgstream.helpers.byteStreamer import ByteStreamer


class TestTelegramRecovery(unittest.TestCase):
    def test_flood_wait_respects_server_wait(self):
        decision = classify_telegram_exception(FloodWait(4))
        self.assertEqual(decision.kind, RecoveryKind.FLOOD_WAIT)
        self.assertTrue(decision.retry)
        self.assertGreaterEqual(decision.wait_seconds, 5.0)

    def test_connection_is_retryable_with_bounded_policy(self):
        decision = classify_telegram_exception(Timeout())
        self.assertEqual(decision.kind, RecoveryKind.TEMPORARY_RPC)

        decision = classify_telegram_exception(ConnectionResetError("connection reset"))
        self.assertEqual(decision.kind, RecoveryKind.CONNECTION)
        self.assertTrue(decision.retry)

    def test_revoked_session_is_auth_permanent_and_invalidating(self):
        decision = classify_telegram_exception(SessionRevoked())
        self.assertEqual(decision.kind, RecoveryKind.AUTH_SESSION)
        self.assertFalse(decision.retry)
        self.assertTrue(decision.invalidate_session)
        self.assertTrue(decision.switch_worker)

    def test_expired_file_reference_requests_refresh(self):
        decision = classify_telegram_exception(FileReferenceExpired())
        self.assertEqual(decision.kind, RecoveryKind.FILE_REFERENCE)
        self.assertTrue(decision.refresh_file_reference)

    def test_private_channel_is_permanent_access_failure(self):
        decision = classify_telegram_exception(ChannelPrivate())
        self.assertEqual(decision.kind, RecoveryKind.PERMANENT_ACCESS)
        self.assertFalse(decision.retry)

    def test_unknown_exception_is_not_retried_and_keeps_traceback(self):
        class UnmappedTelegramError(Exception):
            pass

        decision = classify_telegram_exception(UnmappedTelegramError("unknown"))
        self.assertEqual(decision.kind, RecoveryKind.UNKNOWN)
        self.assertFalse(decision.retry)

    def test_retry_exhaustion_is_bounded(self):
        async def run():
            attempts = 0

            async def operation():
                nonlocal attempts
                attempts += 1
                raise Timeout()

            try:
                await retry_telegram_operation(
                    operation,
                    operation_name="test_retry",
                    max_attempts=3,
                    idempotent=True,
                    base_delay=0.001,
                )
            except Timeout:
                return attempts

        attempts = asyncio.run(run())
        self.assertEqual(attempts, 3)

    def test_file_reference_refreshes_before_retry(self):
        async def run():
            attempts = 0
            refreshes = 0

            async def operation():
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise FileReferenceExpired()
                return "ok"

            async def refresh():
                nonlocal refreshes
                refreshes += 1
                return True

            result = await retry_telegram_operation(
                operation,
                operation_name="test_file_reference",
                max_attempts=3,
                idempotent=True,
                refresh_file_reference=refresh,
                base_delay=0.001,
            )
            return result, attempts, refreshes

        result = asyncio.run(run())
        self.assertEqual(result, ("ok", 2, 1))

    def test_non_idempotent_flood_wait_is_not_retried(self):
        async def run():
            attempts = 0

            async def operation():
                nonlocal attempts
                attempts += 1
                raise FloodWait(2)

            try:
                await retry_telegram_operation(
                    operation,
                    operation_name="test_send",
                    max_attempts=3,
                    idempotent=False,
                )
            except FloodWait:
                return attempts

        self.assertEqual(asyncio.run(run()), 1)

    def test_permanent_error_is_not_retried(self):
        async def run():
            attempts = 0

            async def operation():
                nonlocal attempts
                attempts += 1
                raise ChannelPrivate()

            try:
                await retry_telegram_operation(
                    operation,
                    operation_name="test_channel",
                    max_attempts=5,
                    idempotent=True,
                )
            except ChannelPrivate:
                return attempts

        self.assertEqual(asyncio.run(run()), 1)

    def test_worker_failover_excludes_failed_worker(self):
        async def run():
            fake_failed = AsyncMock()
            fake_healthy = object()
            with patch.object(
                ClientManager,
                "multi_clients",
                {1: fake_failed, 2: fake_healthy},
            ), patch.object(
                ClientManager,
                "work_loads",
                {1: 0, 2: 0},
            ), patch.object(
                ClientManager,
                "client_dc_map",
                {1: 2, 2: 4},
            ), patch.object(
                ClientManager,
                "_ensure_worker_recovery_running",
            ):
                await ClientManager.mark_worker_failed(1, "auth_session:SessionRevoked")
                fake_failed.stop.assert_awaited_once()
                cid, client = ClientManager.get_healthy_worker([1])
                return cid, client

        cid, client = asyncio.run(run())
        self.assertEqual(cid, 2)
        self.assertIsInstance(client, object)

    def test_failed_worker_can_be_reactivated(self):
        async def run():
            fake_client = AsyncMock()
            fake_client.stop = AsyncMock()
            fake_client.storage = AsyncMock()
            fake_client.storage.dc_id = AsyncMock(return_value=4)

            async def fake_start(_client, _name, on_started=None):
                if on_started:
                    await on_started()
                return True

            with patch.object(
                TokenParser,
                "parse_from_config",
                return_value={1: "worker-token"},
            ), patch.object(
                ClientManager,
                "_make_live_client",
                return_value=fake_client,
            ), patch.object(
                ClientManager,
                "_start_with_recovery",
                side_effect=fake_start,
            ), patch.object(
                ClientManager,
                "multi_clients",
                {},
            ), patch.object(
                ClientManager,
                "failed_workers",
                {1: "auth_session:SessionRevoked"},
            ), patch.object(
                ClientManager,
                "_worker_recovery_attempts",
                {},
            ):
                reactivated = await ClientManager.reactivate_worker(1)
                return reactivated, 1 in ClientManager.multi_clients, 1 in ClientManager.failed_workers

        reactivated, active, failed = asyncio.run(run())
        self.assertTrue(reactivated)
        self.assertTrue(active)
        self.assertFalse(failed)

    def test_media_worker_switch_only_changes_default_worker(self):
        async def run():
            new_client = object()
            streamer = ByteStreamer(object(), client_index=921, prewarm=False)
            streamer._file_id_cache[(-100123, 99)] = object()
            with patch.object(
                ClientManager,
                "get_healthy_worker",
                return_value=(922, new_client),
            ), patch.object(ClientManager, "remove_load") as remove_load, patch.object(
                ClientManager,
                "add_load",
            ) as add_load:
                switched = await streamer.switch_media_worker()
                result = (
                    switched,
                    streamer.client_index,
                    streamer.client is new_client,
                    dict(streamer._file_id_cache),
                    remove_load,
                    add_load,
                )
            await streamer.stop()
            return result

        switched, current_index, client_updated, cache, remove_load, add_load = asyncio.run(run())
        self.assertTrue(switched)
        self.assertEqual(current_index, 922)
        self.assertTrue(client_updated)
        self.assertFalse(cache)
        remove_load.assert_not_called()
        add_load.assert_not_called()

    def test_file_property_cache_uses_chat_and_message_and_stamps_source(self):
        async def run():
            streamer = object.__new__(ByteStreamer)
            streamer.client = object()
            streamer.client_index = -1
            streamer._worker_switch_lock = asyncio.Lock()
            streamer._file_id_cache = {}
            first = SimpleNamespace()
            second = SimpleNamespace()
            with patch(
                "tgstream.helpers.byteStreamer.get_file_ids",
                new=AsyncMock(side_effect=[first, second]),
            ) as get_file_ids_mock:
                result_a = await streamer.get_file_properties(-100123, 99)
                result_b = await streamer.get_file_properties(-100456, 99)
                cached_a = await streamer.get_file_properties(-100123, 99)
            return (
                result_a,
                result_b,
                cached_a,
                streamer._file_id_cache,
                get_file_ids_mock.await_count,
            )

        result_a, result_b, cached_a, cache, get_count = asyncio.run(run())
        self.assertIs(result_a, cached_a)
        self.assertEqual((result_a.src_chat_id, result_a.src_msg_id), (-100123, 99))
        self.assertEqual((result_b.src_chat_id, result_b.src_msg_id), (-100456, 99))
        self.assertEqual(set(cache), {(-100123, 99), (-100456, 99)})
        self.assertEqual(get_count, 2)

    def test_get_media_info_stamps_source_on_decoded_file_id(self):
        async def run():
            file_id = SimpleNamespace()
            media = SimpleNamespace(
                file_id="encoded",
                file_name="clip.mp4",
                file_size=123,
                mime_type="video/mp4",
                duration=4,
                file_unique_id="unique",
            )
            client = SimpleNamespace(
                get_messages=AsyncMock(return_value=SimpleNamespace(empty=False))
            )
            streamer = object.__new__(ByteStreamer)
            streamer.client = client
            streamer.client_index = -1
            streamer._worker_switch_lock = asyncio.Lock()
            streamer._file_id_cache = {}
            with patch("tgstream.helpers.byteStreamer.is_media", return_value=media), patch(
                "tgstream.helpers.byteStreamer.FileId.decode",
                return_value=file_id,
            ):
                result, metadata = await streamer.get_media_info(-100123, 99)
            return result, metadata, streamer._file_id_cache

        file_id, metadata, cache = asyncio.run(run())
        self.assertEqual((file_id.src_chat_id, file_id.src_msg_id), (-100123, 99))
        self.assertIs(cache[(-100123, 99)], file_id)
        self.assertEqual(metadata["file_size"], 123)

    def test_parallel_streams_refresh_their_own_source_message(self):
        async def run():
            streamer = ByteStreamer(object(), client_index=-1, prewarm=False)
            source_ids = [(-100123, 99), (-100456, 99)]
            file_ids = {
                source: SimpleNamespace(
                    dc_id=4,
                    src_chat_id=source[0],
                    src_msg_id=source[1],
                    marker=f"old-{source[0]}",
                )
                for source in source_ids
            }
            refreshed_ids = {
                source: SimpleNamespace(
                    dc_id=4,
                    src_chat_id=source[0],
                    src_msg_id=source[1],
                    marker=f"new-{source[0]}",
                )
                for source in source_ids
            }
            expired_calls = 0
            expired_lock = asyncio.Lock()
            both_expired = asyncio.Event()
            refreshed_sources = []

            class _Session:
                async def send(self, request):
                    nonlocal expired_calls
                    current_file_id = request.location.file_id
                    if current_file_id.marker.startswith("old-"):
                        async with expired_lock:
                            expired_calls += 1
                            if expired_calls == 2:
                                both_expired.set()
                        await both_expired.wait()
                        raise FileReferenceExpired()
                    return SimpleNamespace(
                        bytes=str(current_file_id.src_chat_id).encode()
                    )

            async def get_session(_file_id, client=None, client_index=None):
                return _Session()

            async def get_location(current_file_id):
                return SimpleNamespace(file_id=current_file_id)

            async def fetch_media_info(_client, _client_index, chat_id, msg_id):
                source = (chat_id, msg_id)
                refreshed_sources.append(source)
                return refreshed_ids[source], {}

            with patch.object(
                streamer,
                "_get_media_session",
                new=AsyncMock(side_effect=get_session),
            ), patch.object(
                streamer,
                "_get_location",
                new=AsyncMock(side_effect=get_location),
            ), patch.object(
                streamer,
                "_fetch_media_info",
                new=AsyncMock(side_effect=fetch_media_info),
            ):
                streams = await asyncio.gather(
                    *(
                        streamer.yield_stream(
                            file_id=file_ids[source],
                            client_index=-1,
                            first_part_cut=0,
                            last_part_cut=64,
                            part_count=1,
                            chunk_size=64,
                            parallelism=1,
                        )
                        for source in source_ids
                    )
                )

                async def collect(stream):
                    return b"".join([chunk async for chunk in stream])

                payloads = await asyncio.gather(*(collect(stream) for stream in streams))
                cache = dict(streamer._file_id_cache)
            await streamer.stop()
            return payloads, refreshed_sources, cache

        payloads, refreshed_sources, cache = asyncio.run(run())
        self.assertEqual(payloads, [b"-100123", b"-100456"])
        self.assertCountEqual(refreshed_sources, [(-100123, 99), (-100456, 99)])
        self.assertEqual(
            cache[(-100123, 99)].marker,
            "new--100123",
        )
        self.assertEqual(
            cache[(-100456, 99)].marker,
            "new--100456",
        )

    def test_concurrent_streams_balance_load_across_repeated_worker_switches(self):
        async def run():
            clients = {1: object(), 2: object(), 3: object()}
            client_indices = {id(client): index for index, client in clients.items()}
            refreshed_ids = []
            initial_ids = [
                SimpleNamespace(
                    dc_id=4,
                    src_chat_id=-100123,
                    src_msg_id=99,
                    worker_index=1,
                ),
                SimpleNamespace(
                    dc_id=4,
                    src_chat_id=-100456,
                    src_msg_id=99,
                    worker_index=1,
                ),
            ]
            streamer = ByteStreamer(clients[1], client_index=1, prewarm=False)

            class _Session:
                def __init__(self, worker_index):
                    self.worker_index = worker_index

                async def send(self, request):
                    if request.location.file_id.worker_index != self.worker_index:
                        raise AssertionError("file reference belongs to another worker")
                    if self.worker_index < 3:
                        raise ConnectionError("simulated worker connection loss")
                    return SimpleNamespace(bytes=b"ok")

            async def get_session(_file_id, client=None, client_index=None):
                return _Session(client_indices[id(client)])

            async def get_location(current_file_id):
                return SimpleNamespace(file_id=current_file_id)

            async def fetch_media_info(_client, worker_index, chat_id, msg_id):
                refreshed_ids.append((worker_index, chat_id, msg_id))
                return SimpleNamespace(
                    dc_id=4,
                    src_chat_id=chat_id,
                    src_msg_id=msg_id,
                    worker_index=worker_index,
                ), {}

            def choose_worker(exclude_worker_ids=None):
                current = exclude_worker_ids[0]
                next_index = current + 1
                return next_index, clients[next_index]

            with (
                patch.object(ClientManager, "work_loads", {1: 0, 2: 0, 3: 0}),
                patch.object(ClientManager, "get_healthy_worker", side_effect=choose_worker),
                patch.object(
                    streamer,
                    "_get_media_session",
                    new=AsyncMock(side_effect=get_session),
                ),
                patch.object(
                    streamer,
                    "_get_location",
                    new=AsyncMock(side_effect=get_location),
                ),
                patch.object(
                    streamer,
                    "_fetch_media_info",
                    new=AsyncMock(side_effect=fetch_media_info),
                ),
                patch.object(streamer, "_reset_media_session", new=AsyncMock()),
            ):
                streams = await asyncio.gather(
                    *(
                        streamer.yield_stream(
                            file_id=file_id,
                            client_index=1,
                            first_part_cut=0,
                            last_part_cut=2,
                            part_count=1,
                            chunk_size=2,
                            parallelism=1,
                        )
                        for file_id in initial_ids
                    )
                )

                async def collect(stream):
                    return b"".join([chunk async for chunk in stream])

                payloads = await asyncio.gather(*(collect(stream) for stream in streams))
                loads = dict(ClientManager.work_loads)
            await streamer.stop()
            return payloads, loads, refreshed_ids

        payloads, loads, refreshed_ids = asyncio.run(run())
        self.assertEqual(payloads, [b"ok", b"ok"])
        self.assertEqual(loads, {1: 0, 2: 0, 3: 0})
        self.assertCountEqual(
            refreshed_ids,
            [
                (2, -100123, 99),
                (3, -100123, 99),
                (2, -100456, 99),
                (3, -100456, 99),
            ],
        )

    def test_idempotent_read_recovery_has_no_duplicate_send_side_effect(self):
        async def run():
            sent_ids = []

            async def operation():
                sent_ids.append("idempotent-read")
                if len(sent_ids) == 1:
                    raise Timeout()
                return [7, 8]

            result = await retry_telegram_operation(
                operation,
                operation_name="test_idempotent_read",
                max_attempts=3,
                idempotent=True,
                base_delay=0.001,
            )
            return result, sent_ids

        result, sent_ids = asyncio.run(run())
        self.assertEqual(result, [7, 8])
        self.assertEqual(sent_ids, ["idempotent-read", "idempotent-read"])


if __name__ == "__main__":
    unittest.main()
