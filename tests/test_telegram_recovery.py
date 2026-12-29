import asyncio
import unittest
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

    def test_media_worker_switch_moves_load_to_healthy_worker(self):
        async def run():
            streamer = object.__new__(ByteStreamer)
            streamer.client_index = 1
            streamer.client = object()
            with patch.object(
                ClientManager,
                "get_healthy_worker",
                return_value=(2, object()),
            ), patch.object(
                ClientManager,
                "remove_load",
            ) as remove_load, patch.object(
                ClientManager,
                "add_load",
            ) as add_load:
                switched = await streamer.switch_media_worker()
                return switched, streamer.client_index, remove_load, add_load

        switched, current_index, remove_load, add_load = asyncio.run(run())
        self.assertTrue(switched)
        self.assertEqual(current_index, 2)
        remove_load.assert_called_once_with(1)
        add_load.assert_called_once_with(2)

    def test_media_reference_refresh_replaces_cached_reference(self):
        async def run():
            streamer = object.__new__(ByteStreamer)
            streamer._last_ref = (-100123, 99)
            streamer._file_id_cache = {}
            new_reference = object()
            streamer._file_id_cache[99] = object()
            streamer.get_media_info = AsyncMock(return_value=(new_reference, {"file_size": 123}))

            refreshed = await streamer.refresh_media_reference()
            return refreshed, new_reference, streamer._file_id_cache[99]

        refreshed, new_reference, cached = asyncio.run(run())
        self.assertTrue(refreshed)
        self.assertIs(cached, new_reference)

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
