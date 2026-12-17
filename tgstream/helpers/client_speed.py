import time
import asyncio
from typing import List, Dict, Optional
from pyrogram import Client, raw
from tgstream.helpers.byteStreamer import ByteStreamer
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger

LOGGER = get_logger("tgstream.client_speed")

TEST_CHUNK_SIZE = 10 * 1024 * 1024
CHUNK_SIZE = 512 * 1024
MAX_CONCURRENT_CHUNKS = 8
REQUEST_TIMEOUT = 15.0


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
        file_id = await streamer.get_file_properties(chat_id, message_id)

        media_session = await streamer._get_media_session(file_id)
        location = await ByteStreamer._get_location(file_id)

        # ===== PING TEST =====
        ping_start = time.perf_counter()

        tiny = await media_session.send(
            raw.functions.upload.GetFile(
                location=location,
                offset=0,
                limit=4096
            )
        )

        ping_end = time.perf_counter()
        result["ping_ms"] = round((ping_end - ping_start) * 1000, 2)

        if not getattr(tiny, "bytes", None):
            result["error"] = "No data on ping probe"
            return result

        # ===== DOWNLOAD TEST =====
        dl_start = time.perf_counter()
        total_bytes = 0
        last_progress_time = dl_start
        eof_reached = False

        queue = asyncio.Queue()

        for offset in range(0, TEST_CHUNK_SIZE, CHUNK_SIZE):
            await queue.put(offset)

        lock = asyncio.Lock()

        async def worker():
            nonlocal total_bytes, last_progress_time, eof_reached

            while not eof_reached:
                try:
                    offset = await queue.get()
                except asyncio.CancelledError:
                    break

                fetch_size = min(CHUNK_SIZE, TEST_CHUNK_SIZE - offset)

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
                        continue

                    bytes_got = len(chunk)

                    async with lock:
                        total_bytes += bytes_got

                    if bytes_got < fetch_size:
                        eof_reached = True

                    now = time.perf_counter()
                    if progress_callback and (now - last_progress_time) >= 1.0:
                        elapsed = now - dl_start

                        if elapsed > 0:
                            speed = (total_bytes / (1024 * 1024)) / elapsed

                            progress_data = dict(result)
                            progress_data.update({
                                "bytes_downloaded": total_bytes,
                                "time_taken_sec": round(elapsed, 3),
                                "speed_mbps": round(speed, 3),
                            })

                            if asyncio.iscoroutinefunction(progress_callback):
                                asyncio.create_task(progress_callback(progress_data))
                            else:
                                progress_callback(progress_data)

                        last_progress_time = now

                except asyncio.TimeoutError:
                    LOGGER.debug(
                        "Timeout client=%s offset=%s",
                        client_index, offset
                    )

                except Exception as e:
                    LOGGER.debug(
                        "Error client=%s offset=%s: %s",
                        client_index, offset, e
                    )

                finally:
                    queue.task_done()

        workers = [
            asyncio.create_task(worker())
            for _ in range(MAX_CONCURRENT_CHUNKS)
        ]

        await queue.join()

        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

        elapsed = max(time.perf_counter() - dl_start, 1e-6)

        speed_mbps = (total_bytes / (1024 * 1024)) / elapsed

        result.update({
            "bytes_downloaded": total_bytes,
            "time_taken_sec": round(elapsed, 3),
            "speed_mbps": round(speed_mbps, 3),
        })

    except Exception as e:
        result["error"] = str(e)
        LOGGER.warning(
            "Speed test failed client=%s (DC %s): %s",
            client_index, dc_id, e
        )

    finally:
        if streamer:
            try:
                await streamer.stop()
            except Exception:
                pass
        # ✅ REMOVE LOAD (VERY IMPORTANT)
        ClientManager.remove_load(client_index)

    return result


# ================= MAIN ENTRY =================
async def run_speed_test(chat_id: int, message_id: int, progress_callback=None) -> List[dict]:
    if not ClientManager.multi_clients:
        return [{"error": "No bot clients connected"}]

    tasks = [
        _speed_test_single_client(client, idx, chat_id, message_id, progress_callback)
        for idx, client in ClientManager.multi_clients.items()
    ]

    results = await asyncio.gather(*tasks)

    results.sort(
        key=lambda r: r.get("speed_mbps") or -1,
        reverse=True,
    )

    return results