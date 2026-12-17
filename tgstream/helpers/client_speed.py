import asyncio
import time
from typing import List

from pyrogram import Client, raw
from tgstream.helpers.byteStreamer import ByteStreamer
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger

LOGGER = get_logger("tgstream.client_speed")

TEST_CHUNK_SIZE = 10 * 1024 * 1024
CHUNK_SIZE = 512 * 1024
MAX_CONCURRENT_CHUNKS = 8
REQUEST_TIMEOUT = 15.0
OVERALL_CLIENT_TIMEOUT = 45.0


def _short_error(err: Exception) -> str:
    msg = str(err or type(err).__name__)
    upper = msg.upper()
    if any(k in upper for k in ("CHANNEL_INVALID", "CHANNEL_PRIVATE", "USER_NOT_PARTICIPANT", "PEER_ID_INVALID")):
        return "No channel access"
    if any(k in upper for k in ("MESSAGE_ID_INVALID", "NOT FOUND", "EMPTY")):
        return "Message not found"
    if isinstance(err, asyncio.TimeoutError) or "TIMEOUT" in upper:
        return "Timed out"
    return (msg[:42] + "…") if len(msg) > 43 else msg


async def _emit_progress(progress_callback, data: dict) -> None:
    if not progress_callback:
        return
    try:
        if asyncio.iscoroutinefunction(progress_callback):
            await progress_callback(data)
        else:
            progress_callback(data)
    except Exception:
        pass


async def _speed_test_single_client(
    client: Client,
    client_index: int,
    chat_id: int,
    message_id: int,
    progress_callback=None,
) -> dict:
    ClientManager.add_load(client_index)
    dc_id = ClientManager.client_dc_map.get(client_index, "?")

    result = {
        "client_index": client_index,
        "dc_id": dc_id,
        "ping_ms": None,
        "speed_mbps": None,
        "time_taken_sec": None,
        "bytes_downloaded": 0,
        "error": None,
    }

    streamer = None
    try:
        streamer = ByteStreamer(client)
        file_id = await asyncio.wait_for(
            streamer.get_file_properties(chat_id, message_id),
            timeout=REQUEST_TIMEOUT,
        )
        media_session = await asyncio.wait_for(
            streamer._get_media_session(file_id),
            timeout=REQUEST_TIMEOUT,
        )
        location = await ByteStreamer._get_location(file_id)

        # ===== PING TEST =====
        ping_start = time.perf_counter()
        tiny = await asyncio.wait_for(
            media_session.send(
                raw.functions.upload.GetFile(
                    location=location,
                    offset=0,
                    limit=4096,
                )
            ),
            timeout=REQUEST_TIMEOUT,
        )
        ping_end = time.perf_counter()
        result["ping_ms"] = round((ping_end - ping_start) * 1000, 2)

        if not getattr(tiny, "bytes", None):
            result["error"] = "No data on ping probe"
            await _emit_progress(progress_callback, dict(result))
            return result

        # ===== DOWNLOAD TEST =====
        file_size = getattr(file_id, "file_size", 0) or 0
        target_bytes = min(TEST_CHUNK_SIZE, file_size) if file_size > 0 else TEST_CHUNK_SIZE

        dl_start = time.perf_counter()
        total_bytes = 0
        last_progress_time = dl_start
        eof_reached = False
        chunk_errors = 0

        queue: asyncio.Queue[int] = asyncio.Queue()
        for offset in range(0, target_bytes, CHUNK_SIZE):
            queue.put_nowait(offset)

        lock = asyncio.Lock()

        async def worker():
            nonlocal total_bytes, last_progress_time, eof_reached, chunk_errors

            while not eof_reached:
                try:
                    offset = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

                fetch_size = min(CHUNK_SIZE, target_bytes - offset)
                try:
                    r = await asyncio.wait_for(
                        media_session.send(
                            raw.functions.upload.GetFile(
                                location=location,
                                offset=offset,
                                limit=fetch_size,
                            )
                        ),
                        timeout=REQUEST_TIMEOUT,
                    )

                    chunk = getattr(r, "bytes", None)
                    if not chunk:
                        eof_reached = True
                        break

                    bytes_got = len(chunk)
                    async with lock:
                        total_bytes += bytes_got
                        current_total = total_bytes

                    if bytes_got < fetch_size:
                        eof_reached = True

                    now = time.perf_counter()
                    if progress_callback and (now - last_progress_time) >= 1.0:
                        last_progress_time = now
                        elapsed_now = max(now - dl_start, 1e-6)
                        speed_now = (current_total / (1024 * 1024)) / elapsed_now
                        pdata = dict(result)
                        pdata.update({
                            "bytes_downloaded": current_total,
                            "time_taken_sec": round(elapsed_now, 3),
                            "speed_mbps": round(speed_now, 3),
                        })
                        asyncio.create_task(_emit_progress(progress_callback, pdata))

                except asyncio.TimeoutError:
                    chunk_errors += 1
                    LOGGER.debug("Timeout client=%s offset=%s", client_index, offset)
                except Exception as e:
                    chunk_errors += 1
                    LOGGER.debug("Error client=%s offset=%s: %s", client_index, offset, e)

        worker_count = min(MAX_CONCURRENT_CHUNKS, max(1, queue.qsize()))
        workers = [asyncio.create_task(worker()) for _ in range(worker_count)]
        await asyncio.gather(*workers, return_exceptions=True)

        elapsed = max(time.perf_counter() - dl_start, 1e-6)
        if total_bytes == 0 and chunk_errors > 0:
            result["error"] = "Download failed / timed out"
        else:
            speed_mbps = (total_bytes / (1024 * 1024)) / elapsed
            result.update({
                "bytes_downloaded": total_bytes,
                "time_taken_sec": round(elapsed, 3),
                "speed_mbps": round(speed_mbps, 3),
            })

        await _emit_progress(progress_callback, dict(result))

    except Exception as e:
        result["error"] = _short_error(e)
        LOGGER.warning(
            "Speed test failed client=%s (DC %s): %s",
            client_index,
            dc_id,
            e,
        )
        await _emit_progress(progress_callback, dict(result))

    finally:
        if streamer:
            try:
                await streamer.stop()
            except Exception:
                pass
        ClientManager.remove_load(client_index)

    return result


async def _run_with_cap(
    client: Client,
    idx: int,
    chat_id: int,
    message_id: int,
    progress_callback=None,
) -> dict:
    try:
        return await asyncio.wait_for(
            _speed_test_single_client(client, idx, chat_id, message_id, progress_callback),
            timeout=OVERALL_CLIENT_TIMEOUT,
        )
    except asyncio.TimeoutError:
        dc_id = ClientManager.client_dc_map.get(idx, "?")
        LOGGER.warning("Speed test timed out client=%s (DC %s)", idx, dc_id)
        return {
            "client_index": idx,
            "dc_id": dc_id,
            "ping_ms": None,
            "speed_mbps": None,
            "time_taken_sec": None,
            "bytes_downloaded": 0,
            "error": f"Timed out (>{int(OVERALL_CLIENT_TIMEOUT)}s)",
        }


# ================= MAIN ENTRY =================
async def run_speed_test(chat_id: int, message_id: int, progress_callback=None) -> List[dict]:
    if not ClientManager.multi_clients:
        return [{"error": "No bot clients connected"}]

    tasks = [
        _run_with_cap(client, idx, chat_id, message_id, progress_callback)
        for idx, client in ClientManager.multi_clients.items()
    ]

    results = await asyncio.gather(*tasks)
    results.sort(
        key=lambda r: r.get("speed_mbps") if r.get("speed_mbps") is not None else -1,
        reverse=True,
    )
    return results
