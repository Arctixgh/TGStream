import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from tgstream.helpers import seek_preview


class SeekPreviewCacheTest(unittest.TestCase):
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
