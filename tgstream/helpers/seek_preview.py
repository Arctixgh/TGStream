import asyncio
import os
import shutil
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Dict, Optional

from pyrogram import Client

from tgstream.helpers.byteStreamer import ByteStreamer


_PREVIEW_LOCKS: Dict[tuple[int, int, int], asyncio.Lock] = {}
_PREVIEW_CACHE_DIR = Path("hls") / "_seek_previews"
_PREVIEW_CACHE_TTL_SEC = 30 * 60
_PREVIEW_STREAMERS: Dict[int, ByteStreamer] = {}
_PREVIEW_OWNED_STREAMERS: set[int] = set()
_PREVIEW_STREAMER_LOCK = asyncio.Lock()
_PREVIEW_CLEANER_TASK: Optional[asyncio.Task] = None


class PreviewMediaSource:
    def __init__(self, streamer: ByteStreamer, file_id, file_size: int, mime_type: str):
        self.streamer = streamer
        self.file_id = file_id
        self.file_size = file_size
        self.mime_type = mime_type
        self.stopped = False
        self.bytes_fed = 0
        self._slot_event = asyncio.Event()
        self._slot_event.set()

    async def wait_buffer_slot(self):
        await self._slot_event.wait()

    def on_bytes_fed(self, count: int, **kwargs):
        self.bytes_fed += count


def _cleanup_preview_cache() -> None:
    now = time.time()
    if not _PREVIEW_CACHE_DIR.exists():
        return
    for path in _PREVIEW_CACHE_DIR.glob("*.jpg"):
        try:
            if now - path.stat().st_mtime > _PREVIEW_CACHE_TTL_SEC:
                path.unlink(missing_ok=True)
        except OSError:
            pass


async def _seek_preview_cache_cleaner(interval_seconds: float) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        _cleanup_preview_cache()


async def start_seek_preview_cache_cleaner(interval_seconds: Optional[float] = None) -> None:
    global _PREVIEW_CLEANER_TASK
    if _PREVIEW_CLEANER_TASK is not None and not _PREVIEW_CLEANER_TASK.done():
        return

    interval = (
        max(1.0, float(_PREVIEW_CACHE_TTL_SEC))
        if interval_seconds is None
        else max(0.01, float(interval_seconds))
    )
    _PREVIEW_CLEANER_TASK = asyncio.create_task(
        _seek_preview_cache_cleaner(interval),
        name="seek-preview-cache-cleaner",
    )


async def stop_seek_preview_cache_cleaner() -> None:
    global _PREVIEW_CLEANER_TASK
    task = _PREVIEW_CLEANER_TASK
    _PREVIEW_CLEANER_TASK = None
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def clear_seek_preview_cache() -> None:
    try:
        if _PREVIEW_CACHE_DIR.exists():
            shutil.rmtree(_PREVIEW_CACHE_DIR, ignore_errors=True)
        _PREVIEW_LOCKS.clear()

        streamers = [
            streamer
            for streamer in _PREVIEW_STREAMERS.values()
            if id(streamer) in _PREVIEW_OWNED_STREAMERS
        ]
        _PREVIEW_STREAMERS.clear()
        _PREVIEW_OWNED_STREAMERS.clear()
        await asyncio.gather(*(streamer.stop() for streamer in streamers), return_exceptions=True)
    except Exception:
        pass


async def _get_preview_streamer(
    client: Client,
    client_index: int,
) -> ByteStreamer:
    pool_key = client_index if client_index >= 0 else id(client)

    async with _PREVIEW_STREAMER_LOCK:
        if client_index >= 0:
            existing = ByteStreamer._instances.get(client_index)
            if existing is not None and getattr(existing, "_running", False):
                _PREVIEW_STREAMERS[pool_key] = existing
                _PREVIEW_OWNED_STREAMERS.discard(id(existing))
                return existing

        pooled = _PREVIEW_STREAMERS.get(pool_key)
        if pooled is not None and getattr(pooled, "_running", False):
            return pooled
        if pooled is not None:
            _PREVIEW_OWNED_STREAMERS.discard(id(pooled))

        streamer = ByteStreamer(client, client_index=client_index, prewarm=False)
        _PREVIEW_STREAMERS[pool_key] = streamer
        _PREVIEW_OWNED_STREAMERS.add(id(streamer))
        return streamer


async def extract_seek_preview(
    client: Client,
    cid: int,
    msg_id: int,
    seek_seconds: float,
    timeout: float = 120.0,
    client_index: int = -1,
) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed or is not available in PATH")

    from tgstream.helpers import web_server

    if not web_server.web_server_ready.is_set():
        await asyncio.wait_for(web_server.web_server_ready.wait(), timeout=5.0)

    seek_seconds = max(0.0, float(seek_seconds))
    cache_key = (int(cid), int(msg_id), int(round(seek_seconds)))
    _PREVIEW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_preview_cache()
    output_path = _PREVIEW_CACHE_DIR / f"{cid}_{msg_id}_{cache_key[2]}.jpg"

    lock = _PREVIEW_LOCKS.setdefault(cache_key, asyncio.Lock())
    async with lock:
        if output_path.is_file() and output_path.stat().st_size > 0:
            os.utime(output_path, None)
            return output_path

        streamer = await _get_preview_streamer(client, client_index)
        job_id = f"preview_{cid}_{msg_id}_{uuid.uuid4().hex}"
        try:
            file_id, metadata = await streamer.get_media_info(cid, msg_id)
            file_size = int(getattr(file_id, "file_size", 0) or metadata.get("file_size", 0) or 0)
            if file_size <= 0:
                raise RuntimeError("Telegram returned an empty or unknown file size")

            duration = float(metadata.get("duration") or 0.0)
            if duration > 0:
                seek_seconds = max(0.0, min(seek_seconds, duration))

            source = PreviewMediaSource(
                streamer=streamer,
                file_id=file_id,
                file_size=file_size,
                mime_type=metadata.get("mime_type") or "application/octet-stream",
            )
            web_server.register_media_source(job_id, source)
            input_url = f"http://127.0.0.1:{web_server.ACTIVE_PORT}/_internal/media/{job_id}"
            tmp_path = output_path.with_suffix(".part.jpg")

            command = [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{seek_seconds:.3f}",
                "-i",
                input_url,
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                "-an",
                "-y",
                str(tmp_path),
            ]

            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
            if process.returncode != 0:
                raise RuntimeError(
                    stderr.decode("utf-8", "replace").strip()
                    or "FFmpeg frame extraction failed"
                )
            if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
                raise RuntimeError("FFmpeg produced no preview frame")

            os.replace(tmp_path, output_path)
            return output_path
        finally:
            web_server.unregister_media_source(job_id)
