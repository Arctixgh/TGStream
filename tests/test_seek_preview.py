import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from tgstream.helpers.byteStreamer import ByteStreamer
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.helpers import web_server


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

    def on_bytes_fed(self, count: int, **_):
        self.bytes_fed += count


async def extract_frame(chat_id: int, message_id: int, seek_seconds: float, output: str) -> int:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed or is not available in PATH")

    ClientManager.SESSION_DIR = str(ROOT / "session")
    Path(ClientManager.SESSION_DIR).mkdir(parents=True, exist_ok=True)

    await ClientManager.start()
    await ClientManager.start_multi_clients()

    if not ClientManager.multi_clients:
        raise RuntimeError("No Telegram worker clients are available")

    client_index, client = ClientManager.get_least_loaded()

    server_task = asyncio.create_task(web_server.start_web_server())
    await web_server.web_server_ready.wait()

    job_id = f"preview_{chat_id}_{message_id}_{os.getpid()}"
    streamer = ByteStreamer(client, client_index=client_index, prewarm=False)
    file_id, metadata = await streamer.get_media_info(chat_id, message_id)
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

    output_path = Path(output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    input_url = f"http://127.0.0.1:{web_server.ACTIVE_PORT}/_internal/media/{job_id}"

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
        str(output_path),
    ]

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=120.0)
        if process.returncode != 0:
            raise RuntimeError(stderr.decode("utf-8", "replace").strip() or "FFmpeg frame extraction failed")
        if not output_path.is_file() or output_path.stat().st_size <= 0:
            raise RuntimeError("FFmpeg produced no preview frame")

        percent = min(100.0, source.bytes_fed * 100.0 / file_size) if file_size else 0.0
        print(f"Preview: {output_path}")
        print(f"Timestamp: {seek_seconds:.3f}s")
        print(f"Telegram bytes streamed: {source.bytes_fed} / {file_size} ({percent:.2f}%)")
        print(f"Output size: {output_path.stat().st_size} bytes")
        return source.bytes_fed
    finally:
        source.stopped = True
        web_server.unregister_media_source(job_id)
        await streamer.stop()
        await web_server.stop_web_server()
        if not server_task.done():
            server_task.cancel()
            await asyncio.gather(server_task, return_exceptions=True)
        await ClientManager.stop()


def parse_args():
    parser = argparse.ArgumentParser(
        description="Extract a real seek-preview frame from a Telegram video without downloading the whole file."
    )
    parser.add_argument("chat_id", type=int)
    parser.add_argument("message_id", type=int)
    parser.add_argument("seek_seconds", type=float)
    parser.add_argument("output", nargs="?", default="seek_preview.jpg")
    return parser.parse_args()


def main():
    args = parse_args()
    if args.seek_seconds < 0:
        raise SystemExit("seek_seconds must be zero or greater")
    asyncio.run(
        extract_frame(
            chat_id=args.chat_id,
            message_id=args.message_id,
            seek_seconds=args.seek_seconds,
            output=args.output,
        )
    )


if __name__ == "__main__":
    main()
