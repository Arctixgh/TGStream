import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tgstream.helpers import seek_preview, web_server


class SeekPreviewCacheTest(unittest.TestCase):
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
            with (
                patch.object(seek_preview.shutil, "which", return_value="ffprobe.exe"),
                patch.object(seek_preview, "_get_preview_streamer", AsyncMock(return_value=streamer)),
                patch.object(seek_preview, "_get_media_info", AsyncMock(return_value=(file_id, metadata))),
                patch.object(seek_preview.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)),
                patch.object(web_server, "web_server_ready", ready),
                patch.object(web_server, "ACTIVE_PORT", 8080),
                patch.object(web_server, "register_media_source") as register_source,
                patch.object(web_server, "unregister_media_source") as unregister_source,
            ):
                details = await seek_preview.probe_video_metadata(object(), -100123, 456)

            self.assertEqual(details, {"duration": 90.5, "width": 1280, "height": 720})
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
