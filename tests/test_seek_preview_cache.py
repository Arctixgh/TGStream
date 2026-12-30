import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tgstream.helpers import seek_preview, web_server
from tgstream.helpers.tgstream_client import ClientManager


class SeekPreviewCacheTest(unittest.TestCase):
    def test_unassigned_preview_streamer_does_not_increment_worker_load(self):
        async def run_test():
            streamer = seek_preview.ByteStreamer(object(), client_index=-1, prewarm=False)
            streamer._get_media_session = AsyncMock(side_effect=RuntimeError("stop before transfer"))
            with (
                patch.object(ClientManager, "add_load") as add_load,
                patch.object(ClientManager, "remove_load") as remove_load,
            ):
                with self.assertRaisesRegex(RuntimeError, "stop before transfer"):
                    stream = await streamer.yield_stream(
                        file_id=object(),
                        client_index=-1,
                        first_part_cut=0,
                        last_part_cut=0,
                        part_count=1,
                        chunk_size=1024,
                    )
                    async for _ in stream:
                        pass
                add_load.assert_not_called()
                remove_load.assert_not_called()
            await streamer.stop()

        asyncio.run(run_test())

    def test_worker_preview_streamer_does_not_track_load_when_setup_fails(self):
        async def run_test():
            worker_index = 21
            streamer = seek_preview.ByteStreamer(
                object(), client_index=worker_index, prewarm=False
            )
            streamer._get_media_session = AsyncMock(side_effect=RuntimeError("stop before transfer"))
            with (
                patch.object(ClientManager, "add_load") as add_load,
                patch.object(ClientManager, "remove_load") as remove_load,
            ):
                with self.assertRaisesRegex(RuntimeError, "stop before transfer"):
                    stream = await streamer.yield_stream(
                        file_id=object(),
                        client_index=worker_index,
                        first_part_cut=0,
                        last_part_cut=0,
                        part_count=1,
                        chunk_size=1024,
                    )
                    async for _ in stream:
                        pass
                add_load.assert_not_called()
                remove_load.assert_not_called()
            await streamer.stop()

        asyncio.run(run_test())

    def test_unconsumed_stream_does_not_hold_worker_load(self):
        async def run_test():
            worker_index = 22
            streamer = seek_preview.ByteStreamer(
                object(), client_index=worker_index, prewarm=False
            )
            streamer._get_media_session = AsyncMock(return_value=object())
            streamer._get_location = AsyncMock(return_value=object())
            with (
                patch.object(ClientManager, "add_load") as add_load,
                patch.object(ClientManager, "remove_load") as remove_load,
            ):
                stream = await streamer.yield_stream(
                    file_id=object(),
                    client_index=worker_index,
                    first_part_cut=0,
                    last_part_cut=0,
                    part_count=1,
                    chunk_size=1024,
                )
                await stream.aclose()
                add_load.assert_not_called()
                remove_load.assert_not_called()
            await streamer.stop()

        asyncio.run(run_test())

    def test_owned_preview_streamer_stops_after_idle_but_waits_for_active_use(self):
        async def run_test():
            class _FakeStreamer:
                _instances = {}

                def __init__(self, client, client_index=-1, prewarm=False):
                    self.client = client
                    self.client_index = client_index
                    self._running = True
                    self.stop_calls = 0

                async def stop(self):
                    self._running = False
                    self.stop_calls += 1

            clients = [object(), object()]
            keys = [id(client) for client in clients]
            with patch.object(seek_preview, "ByteStreamer", _FakeStreamer), patch.object(
                seek_preview, "_PREVIEW_STREAMER_IDLE_TIMEOUT_SEC", 0.02
            ):
                first = await seek_preview._get_preview_streamer(clients[0], -1)
                await seek_preview._release_preview_streamer(first, -1, clients[0])
                await asyncio.sleep(0.06)
                self.assertEqual(first.stop_calls, 1)
                self.assertNotIn(keys[0], seek_preview._PREVIEW_STREAMERS)

                active = await seek_preview._get_preview_streamer(clients[1], -1)
                await seek_preview._release_preview_streamer(active, -1, clients[1])
                reused = await seek_preview._get_preview_streamer(clients[1], -1)
                self.assertIs(reused, active)
                await asyncio.sleep(0.06)
                self.assertEqual(active.stop_calls, 0)
                await seek_preview._release_preview_streamer(reused, -1, clients[1])
                await asyncio.sleep(0.06)
                self.assertEqual(active.stop_calls, 1)
                self.assertNotIn(keys[1], seek_preview._PREVIEW_STREAMERS)

        asyncio.run(run_test())

    def test_preview_streamer_does_not_stop_shared_worker_streamer(self):
        async def run_test():
            class _FakeStreamer:
                _instances = {}

                def __init__(self, client, client_index=-1, prewarm=False):
                    self.client = client
                    self.client_index = client_index
                    self._running = True
                    self.stop_calls = 0

                async def stop(self):
                    self._running = False
                    self.stop_calls += 1

            worker_index = 987654
            client = object()
            shared = _FakeStreamer(client, worker_index)
            _FakeStreamer._instances[worker_index] = shared
            with patch.object(seek_preview, "ByteStreamer", _FakeStreamer), patch.object(
                seek_preview, "_PREVIEW_STREAMER_IDLE_TIMEOUT_SEC", 0.01
            ):
                streamer = await seek_preview._get_preview_streamer(client, worker_index)
                await seek_preview._release_preview_streamer(streamer, worker_index, client)
                await asyncio.sleep(0.04)
            self.assertIs(streamer, shared)
            self.assertEqual(shared.stop_calls, 0)
            self.assertNotIn(worker_index, seek_preview._PREVIEW_OWNED_STREAMERS)
            seek_preview._PREVIEW_STREAMERS.pop(worker_index, None)

        asyncio.run(run_test())

    def test_document_video_metadata_probe_extracts_stream_details(self):
        async def run_test():
            ready = asyncio.Event()
            ready.set()
            process = SimpleNamespace(
                returncode=0,
                communicate=AsyncMock(
                    return_value=(
                        json.dumps(
                            {
                                "format": {"duration": "90.5"},
                                "streams": [{"width": 1280, "height": 720}],
                            }
                        ).encode(),
                        b"",
                    )
                ),
            )
            streamer = object()
            file_id = SimpleNamespace(file_size=1024)
            metadata = {"file_size": 1024, "mime_type": "video/mp4"}
            get_streamer = AsyncMock(return_value=streamer)
            with (
                patch.object(seek_preview.shutil, "which", return_value="ffprobe.exe"),
                patch.object(seek_preview, "_get_preview_streamer", get_streamer),
                patch.object(seek_preview, "_get_media_info", AsyncMock(return_value=(file_id, metadata))),
                patch.object(seek_preview.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)),
                patch.object(web_server, "web_server_ready", ready),
                patch.object(web_server, "ACTIVE_PORT", 8080),
                patch.object(web_server, "register_media_source") as register_source,
                patch.object(web_server, "unregister_media_source") as unregister_source,
            ):
                client = object()
                details = await seek_preview.probe_video_metadata(
                    client, -100123, 456, client_index=6
                )

            self.assertEqual(details, {"duration": 90.5, "width": 1280, "height": 720})
            get_streamer.assert_awaited_once_with(client, 6)
            register_source.assert_called_once()
            unregister_source.assert_called_once_with(register_source.call_args.args[0])

        asyncio.run(run_test())

    def test_cleaner_removes_expired_preview(self):
        async def run_test():
            original_dir = seek_preview._PREVIEW_CACHE_DIR
            original_ttl = seek_preview._PREVIEW_CACHE_TTL_SEC

            try:
                with tempfile.TemporaryDirectory() as temp_dir:
                    seek_preview._PREVIEW_CACHE_DIR = Path(temp_dir)
                    seek_preview._PREVIEW_CACHE_TTL_SEC = 0.05
                    preview = seek_preview._PREVIEW_CACHE_DIR / "expired.jpg"
                    preview.write_bytes(b"preview")
                    os.utime(preview, (0, 0))

                    await seek_preview.start_seek_preview_cache_cleaner(interval_seconds=0.02)
                    await asyncio.sleep(0.08)
                    await seek_preview.stop_seek_preview_cache_cleaner()

                    self.assertFalse(preview.exists())
            finally:
                await seek_preview.stop_seek_preview_cache_cleaner()
                seek_preview._PREVIEW_CACHE_DIR = original_dir
                seek_preview._PREVIEW_CACHE_TTL_SEC = original_ttl

        asyncio.run(run_test())
