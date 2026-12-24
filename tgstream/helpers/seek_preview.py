import asyncio
from collections import OrderedDict
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Dict, Optional

from pyrogram import Client

from tgstream.helpers.byteStreamer import ByteStreamer

log = logging.getLogger(__name__)

_PREVIEW_CACHE_DIR = Path("hls") / "_seek_previews"
_PREVIEW_CACHE_TTL_SEC = 30 * 60
_PREVIEW_SEEK_BUCKET_SEC = 2
VIDEO_COVER_SEEK_SECONDS = 5.0
_PREVIEW_STREAMER_IDLE_TIMEOUT_SEC = 120.0
_PREVIEW_MAX_CONCURRENT_FFMPEG = max(2, (os.cpu_count() or 2))

_PREVIEW_LOCKS: Dict[tuple, asyncio.Lock] = {}
_PREVIEW_LOCK_REFS: Dict[tuple, int] = {}
_PREVIEW_LOCKS_GUARD = asyncio.Lock()

_PREVIEW_FFMPEG_SEM = asyncio.Semaphore(_PREVIEW_MAX_CONCURRENT_FFMPEG)

_PREVIEW_STREAMERS: Dict[int, ByteStreamer] = {}
_PREVIEW_OWNED_STREAMERS: set[int] = set()
_PREVIEW_STREAMER_ACTIVE: Dict[int, int] = {}
_PREVIEW_STREAMER_IDLE_TASKS: Dict[int, asyncio.Task] = {}
_PREVIEW_STREAMER_LOCK = asyncio.Lock()
_PREVIEW_CLEANER_TASK: Optional[asyncio.Task] = None

# Metadata cache: file_unique_id -> {duration, width, height} (bounded LRU)
_METADATA_CACHE_MAX = 1000
_METADATA_CACHE: OrderedDict[str, dict] = OrderedDict()


def cache_video_metadata(
    cache_key: Optional[str],
    *,
    duration: float = 0.0,
    width: int = 0,
    height: int = 0,
) -> dict:
    """Merge and store video metadata in a bounded LRU cache."""
    if not cache_key:
        return {"duration": max(0.0, float(duration or 0.0)), "width": int(width or 0), "height": int(height or 0)}
    prev = _METADATA_CACHE.get(cache_key) or {}
    merged = {
        "duration": float(duration) if float(duration or 0.0) > 0 else float(prev.get("duration") or 0.0),
        "width": int(width) if int(width or 0) > 0 else int(prev.get("width") or 0),
        "height": int(height) if int(height or 0) > 0 else int(prev.get("height") or 0),
    }
    _METADATA_CACHE[cache_key] = merged
    _METADATA_CACHE.move_to_end(cache_key)
    while len(_METADATA_CACHE) > _METADATA_CACHE_MAX:
        _METADATA_CACHE.popitem(last=False)
    return merged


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

    async def wait_buffer_slot(self) -> None:
        await self._slot_event.wait()

    def on_bytes_fed(self, count: int, **kwargs):
        self.bytes_fed += count


def _cleanup_preview_cache() -> None:
    if not _PREVIEW_CACHE_DIR.exists():
        return
    now = time.time()
    for path in _PREVIEW_CACHE_DIR.glob("*.jpg"):
        try:
            if now - path.stat().st_mtime > _PREVIEW_CACHE_TTL_SEC:
                path.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("Could not remove preview %s: %s", path, exc)


async def _seek_preview_cache_cleaner(interval_seconds: float) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            _cleanup_preview_cache()
        except Exception:
            log.exception("Seek preview cache cleanup failed")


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
        _PREVIEW_LOCK_REFS.clear()
        _METADATA_CACHE.clear()
        async with _PREVIEW_STREAMER_LOCK:
            idle_tasks = list(_PREVIEW_STREAMER_IDLE_TASKS.values())
            _PREVIEW_STREAMER_IDLE_TASKS.clear()
            for task in idle_tasks:
                task.cancel()
            streamers = [
                streamer
                for streamer in _PREVIEW_STREAMERS.values()
                if id(streamer) in _PREVIEW_OWNED_STREAMERS
            ]
            _PREVIEW_STREAMERS.clear()
            _PREVIEW_OWNED_STREAMERS.clear()
            _PREVIEW_STREAMER_ACTIVE.clear()

        for task in idle_tasks:
            with suppress(asyncio.CancelledError):
                await task
        results = await asyncio.gather(
            *(streamer.stop() for streamer in streamers), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                log.warning("Failed to stop preview streamer: %s", result)
    except Exception:
        log.exception("Failed to clear seek preview cache")


async def _get_preview_streamer(client: Client, client_index: int) -> ByteStreamer:
    pool_key = client_index if client_index >= 0 else id(client)

    async with _PREVIEW_STREAMER_LOCK:
        pooled = _PREVIEW_STREAMERS.get(pool_key)
        if pooled is not None and getattr(pooled, "_running", False):
            idle_task = _PREVIEW_STREAMER_IDLE_TASKS.pop(pool_key, None)
            if idle_task is not None:
                idle_task.cancel()
                with suppress(asyncio.CancelledError):
                    await idle_task
            if id(pooled) in _PREVIEW_OWNED_STREAMERS:
                _PREVIEW_STREAMER_ACTIVE[pool_key] = (
                    _PREVIEW_STREAMER_ACTIVE.get(pool_key, 0) + 1
                )
            return pooled

        if client_index >= 0:
            existing = ByteStreamer._instances.get(client_index)
            if existing is not None and getattr(existing, "_running", False):
                _PREVIEW_STREAMERS[pool_key] = existing
                _PREVIEW_OWNED_STREAMERS.discard(id(existing))
                return existing

        if pooled is not None:
            idle_task = _PREVIEW_STREAMER_IDLE_TASKS.pop(pool_key, None)
            if idle_task is not None:
                idle_task.cancel()
                with suppress(asyncio.CancelledError):
                    await idle_task
            _PREVIEW_OWNED_STREAMERS.discard(id(pooled))
        _PREVIEW_STREAMER_ACTIVE.pop(pool_key, None)

        streamer = ByteStreamer(client, client_index=client_index, prewarm=False)
        _PREVIEW_STREAMERS[pool_key] = streamer
        _PREVIEW_OWNED_STREAMERS.add(id(streamer))
        _PREVIEW_STREAMER_ACTIVE[pool_key] = 1
        return streamer


async def _stop_preview_streamer_after_idle(
    pool_key: int,
    streamer: ByteStreamer,
) -> None:
    current_task = asyncio.current_task()
    try:
        await asyncio.sleep(_PREVIEW_STREAMER_IDLE_TIMEOUT_SEC)
    except asyncio.CancelledError:
        return

    async with _PREVIEW_STREAMER_LOCK:
        if _PREVIEW_STREAMER_IDLE_TASKS.get(pool_key) is current_task:
            _PREVIEW_STREAMER_IDLE_TASKS.pop(pool_key, None)
        if (
            _PREVIEW_STREAMERS.get(pool_key) is not streamer
            or _PREVIEW_STREAMER_ACTIVE.get(pool_key, 0) > 0
            or id(streamer) not in _PREVIEW_OWNED_STREAMERS
        ):
            return
        _PREVIEW_STREAMERS.pop(pool_key, None)
        _PREVIEW_STREAMER_ACTIVE.pop(pool_key, None)
        _PREVIEW_OWNED_STREAMERS.discard(id(streamer))

    await streamer.stop()


async def _release_preview_streamer(
    streamer: ByteStreamer,
    client_index: int,
    client: Client,
) -> None:
    pool_key = client_index if client_index >= 0 else id(client)
    async with _PREVIEW_STREAMER_LOCK:
        if (
            _PREVIEW_STREAMERS.get(pool_key) is not streamer
            or id(streamer) not in _PREVIEW_OWNED_STREAMERS
        ):
            return
        active = max(0, _PREVIEW_STREAMER_ACTIVE.get(pool_key, 1) - 1)
        _PREVIEW_STREAMER_ACTIVE[pool_key] = active
        if active == 0:
            previous = _PREVIEW_STREAMER_IDLE_TASKS.pop(pool_key, None)
            if previous is not None:
                previous.cancel()
            _PREVIEW_STREAMER_IDLE_TASKS[pool_key] = asyncio.create_task(
                _stop_preview_streamer_after_idle(pool_key, streamer),
                name=f"seek-preview-streamer-idle-{pool_key}",
            )


async def _get_media_info(streamer: ByteStreamer, cid: int, msg_id: int):
    return await streamer.get_media_info(cid, msg_id)


async def _acquire_preview_lock(key: tuple) -> asyncio.Lock:
    async with _PREVIEW_LOCKS_GUARD:
        lock = _PREVIEW_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _PREVIEW_LOCKS[key] = lock
            _PREVIEW_LOCK_REFS[key] = 0
        _PREVIEW_LOCK_REFS[key] += 1
    return lock


async def _release_preview_lock(key: tuple) -> None:
    async with _PREVIEW_LOCKS_GUARD:
        refs = _PREVIEW_LOCK_REFS.get(key, 1) - 1
        if refs <= 0:
            _PREVIEW_LOCK_REFS.pop(key, None)
            _PREVIEW_LOCKS.pop(key, None)
        else:
            _PREVIEW_LOCK_REFS[key] = refs


async def extract_seek_preview(
    client: Client,
    cid: int,
    msg_id: int,
    seek_seconds: float,
    timeout: float = 120.0,
    client_index: int = -1,
    exact_seek: bool = False,
) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed or is not available in PATH")

    from tgstream.helpers import web_server

    if not web_server.web_server_ready.is_set():
        await asyncio.wait_for(web_server.web_server_ready.wait(), timeout=5.0)

    seek_seconds = max(0.0, float(seek_seconds))
    bucket = _PREVIEW_SEEK_BUCKET_SEC
    bucketed = int(seek_seconds // bucket) * bucket
    target_seconds = seek_seconds if exact_seek else float(bucketed)
    cache_token = f"{target_seconds:.3f}" if exact_seek else str(bucketed)

    _PREVIEW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    output_path = _PREVIEW_CACHE_DIR / f"{cid}_{msg_id}_{cache_token}.jpg"

    # Fast path: cache hit, no lock or Telegram access needed.
    if output_path.is_file() and output_path.stat().st_size > 0:
        with suppress(OSError):
            os.utime(output_path, None)
        return output_path

    lock_key = (cid, msg_id, cache_token)
    lock = await _acquire_preview_lock(lock_key)
    try:
        async with lock:
            # Re-check after acquiring the lock in case another request just finished.
            if output_path.is_file() and output_path.stat().st_size > 0:
                with suppress(OSError):
                    os.utime(output_path, None)
                return output_path

            streamer = await _get_preview_streamer(client, client_index)
            job_id = f"preview_{cid}_{msg_id}_{uuid.uuid4().hex}"
            try:
                file_id, metadata = await _get_media_info(streamer, cid, msg_id)
                file_size = int(
                    getattr(file_id, "file_size", 0) or metadata.get("file_size", 0) or 0
                )
                if file_size <= 0:
                    raise RuntimeError("Telegram returned an empty or unknown file size")

                duration = float(metadata.get("duration") or 0.0)
                if duration <= 0:
                    meta_cache_key = getattr(file_id, "unique_id", None)
                    cached_meta = _METADATA_CACHE.get(meta_cache_key) if meta_cache_key else None
                    if cached_meta:
                        duration = float(cached_meta.get("duration") or 0.0)
                target = target_seconds
                if duration > 0:
                    duration_limit = max(0.0, duration - 0.5) if exact_seek else duration
                    target = max(0.0, min(target, duration_limit))

                source = PreviewMediaSource(
                    streamer=streamer,
                    file_id=file_id,
                    file_size=file_size,
                    mime_type=metadata.get("mime_type") or "application/octet-stream",
                )
                web_server.register_media_source(job_id, source)
                input_url = (
                    f"http://127.0.0.1:{web_server.ACTIVE_PORT}/_internal/media/{job_id}"
                )
                tmp_path = output_path.with_name(output_path.stem + f".{uuid.uuid4().hex}.part.jpg")

                async def _run_ffmpeg_frame(seek_at: float):
                    command = [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{seek_at:.3f}",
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
                    async with _PREVIEW_FFMPEG_SEM:
                        proc = await asyncio.create_subprocess_exec(
                            *command,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        try:
                            _, err = await asyncio.wait_for(
                                proc.communicate(), timeout=timeout
                            )
                        except asyncio.TimeoutError:
                            with suppress(ProcessLookupError):
                                proc.kill()
                            await proc.wait()
                            raise
                    return proc.returncode, err

                rc, stderr = await _run_ffmpeg_frame(target)
                if (
                    target > 0.0
                    and (rc != 0 or not tmp_path.is_file() or tmp_path.stat().st_size <= 0)
                ):
                    with suppress(OSError):
                        tmp_path.unlink(missing_ok=True)
                    rc, stderr = await _run_ffmpeg_frame(0.0)

                if rc != 0:
                    raise RuntimeError(
                        stderr.decode("utf-8", "replace").strip()
                        or "FFmpeg frame extraction failed"
                    )
                if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
                    raise RuntimeError("FFmpeg produced no preview frame")

                os.replace(tmp_path, output_path)
                return output_path
            finally:
                try:
                    web_server.unregister_media_source(job_id)
                finally:
                    with suppress(OSError):
                        if "tmp_path" in locals():
                            tmp_path.unlink(missing_ok=True)
                    await _release_preview_streamer(streamer, client_index, client)
    finally:
        await _release_preview_lock(lock_key)


async def probe_video_metadata(
    client: Client,
    cid: int,
    msg_id: int,
    timeout: float = 20.0,
    client_index: int = -1,
) -> dict:
    # First, fetch the media info to get the file_unique_id for cache lookup
    streamer = await _get_preview_streamer(client, client_index)
    file_id, metadata = await _get_media_info(streamer, cid, msg_id)
    cache_key = getattr(file_id, "unique_id", None)

    # Return cached metadata only when complete (duration, width, height)
    if cache_key and cache_key in _METADATA_CACHE:
        cached = _METADATA_CACHE[cache_key]
        if (
            float(cached.get("duration") or 0.0) > 0
            and int(cached.get("width") or 0) > 0
            and int(cached.get("height") or 0) > 0
        ):
            await _release_preview_streamer(streamer, client_index, client)
            return cached

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        await _release_preview_streamer(streamer, client_index, client)
        raise RuntimeError("FFprobe is not installed or is not available in PATH")

    from tgstream.helpers import web_server

    if not web_server.web_server_ready.is_set():
        await asyncio.wait_for(web_server.web_server_ready.wait(), timeout=5.0)

    job_id = f"metadata_{cid}_{msg_id}_{uuid.uuid4().hex}"
    process = None
    source_registered = False
    try:
        file_size = int(getattr(file_id, "file_size", 0) or metadata.get("file_size", 0) or 0)
        if file_size <= 0:
            raise RuntimeError("Telegram returned an empty or unknown file size")

        source = PreviewMediaSource(
            streamer=streamer,
            file_id=file_id,
            file_size=file_size,
            mime_type=metadata.get("mime_type") or "application/octet-stream",
        )
        web_server.register_media_source(job_id, source)
        source_registered = True
        input_url = f"http://127.0.0.1:{web_server.ACTIVE_PORT}/_internal/media/{job_id}"
        command = [
            ffprobe,
            "-v", "error",
            "-analyzeduration", "5000000",
            "-probesize", "5000000",
            "-select_streams", "v:0",
            "-show_entries", "format=duration:stream=width,height,duration",
            "-of", "json",
            input_url,
        ]
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise RuntimeError("FFprobe timed out while reading document video metadata") from exc

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(detail or "FFprobe could not read document video metadata")

        data = json.loads(stdout.decode("utf-8", "replace") or "{}")
        streams = data.get("streams") or []
        video = streams[0] if streams else {}
        fmt = data.get("format") or {}
        duration_value = fmt.get("duration") or video.get("duration") or 0
        try:
            duration = float(duration_value)
        except (TypeError, ValueError):
            duration = 0.0
        try:
            width = int(video.get("width") or 0)
        except (TypeError, ValueError):
            width = 0
        try:
            height = int(video.get("height") or 0)
        except (TypeError, ValueError):
            height = 0

        result = {
            "duration": duration,
            "width": width,
            "height": height,
        }
        if cache_key:
            return cache_video_metadata(
                cache_key,
                duration=duration,
                width=width,
                height=height,
            )
        return result
    finally:
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        if source_registered:
            web_server.unregister_media_source(job_id)
        await _release_preview_streamer(streamer, client_index, client)