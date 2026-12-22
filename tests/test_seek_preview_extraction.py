import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, patch

from pyrogram import Client

from tgstream.helpers import seek_preview, web_server


class TestSeekPreviewExtraction(unittest.TestCase):
    def test_exact_seek_targets_requested_time_and_keeps_short_clips_before_eof(self):
        commands = []

        class _FakeProcess:
            returncode = 0

            async def communicate(self):
                return b"", b""

        async def create_process(*command, **_kwargs):
            commands.append(command)
            Path(command[-1]).write_bytes(b"frame")
            return _FakeProcess()

        async def run():
            with tempfile.TemporaryDirectory() as temp_dir:
                cache_dir = Path(temp_dir)
                with (
                    patch.object(seek_preview.shutil, "which", return_value="ffmpeg"),
                    patch.object(
                        web_server,
                        "web_server_ready",
                        SimpleNamespace(is_set=lambda: True),
                    ),
                    patch.object(
                        seek_preview,
                        "_get_preview_streamer",
                        new=AsyncMock(return_value=object()),
                    ),
                    patch.object(
                        seek_preview,
                        "_get_media_info",
                        new=AsyncMock(
                            side_effect=[
                                (SimpleNamespace(file_size=100), {"duration": 30.0}),
                                (SimpleNamespace(file_size=100), {"duration": 4.0}),
                                (SimpleNamespace(file_size=100), {"duration": 30.0}),
                            ]
                        ),
                    ),
                    patch.object(seek_preview, "_PREVIEW_CACHE_DIR", cache_dir),
                    patch.object(web_server, "register_media_source"),
                    patch.object(web_server, "unregister_media_source"),
                    patch.object(
                        seek_preview.asyncio,
                        "create_subprocess_exec",
                        side_effect=create_process,
                    ),
                ):
                    client = cast(Client, object())
                    exact_path = await seek_preview.extract_seek_preview(
                        client, 1, 10, 5.0, exact_seek=True
                    )
                    short_path = await seek_preview.extract_seek_preview(
                        client, 1, 11, 5.0, exact_seek=True
                    )
                    manual_path = await seek_preview.extract_seek_preview(
                        client, 1, 12, 5.0
                    )
                    self.assertTrue(exact_path.is_file())
                    self.assertTrue(short_path.is_file())
                    self.assertTrue(manual_path.is_file())
                    self.assertIn("_5.000.jpg", exact_path.name)
                    self.assertIn("_5.000.jpg", short_path.name)
                    self.assertIn("_4.jpg", manual_path.name)

        asyncio.run(run())
        seek_times = [command[command.index("-ss") + 1] for command in commands]
        self.assertEqual(seek_times, ["5.000", "3.500", "4.000"])
