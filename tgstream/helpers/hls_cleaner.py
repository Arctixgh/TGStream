import asyncio
from collections import deque
import json
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Set

from pyrogram import Client
from pyrogram.file_id import FileId

from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.byteStreamer import ByteStreamer
from tgstream.helpers.web_server import (
    register_media_source,
    unregister_media_source,
    web_server_ready,
)
from tgstream.helpers.seek_preview import _METADATA_CACHE, cache_video_metadata, probe_video_metadata
from tgstream.logger import format_channel_label, get_logger
from tgstream.content import ALERT_TITLES
from tgstream.content import LOG_SEGMENT_JOB_STARTED
from tgstream.utils.pro import clamp_seek_seconds

LOGGER = get_logger("tgstream.hls_cleaner")


@dataclass
class SegmentItem:
    path: str
    duration: float
    job_id: str


_BENIGN_FFMPEG_WARNINGS = (
    "Error parsing Opus packet header",
    "missing picture in access unit",
    "non-existing PPS",
    "non-existing SPS",
    "pps_id",
    "sps_id",
    "log2_max_frame_num_minus4 out of range",
    "no frame!",
)


_LANG_ALIASES = {
    "eng": ("eng", "en", "english"),
    "hin": ("hin", "hi", "hindi"),
    "jpn": ("jpn", "ja", "jp", "japanese"),
    "tam": ("tam", "ta", "tamil"),
    "tel": ("tel", "te", "telugu"),
    "kor": ("kor", "ko", "korean"),
    "spa": ("spa", "es", "spanish"),
    "fre": ("fre", "fra", "fr", "french"),
    "ger": ("ger", "deu", "de", "german"),
}


class VideoSegmentJob:
    total_ffmpeg_restarts: int = 0
    """
    Streams one Telegram video through an internal seekable HTTP range source
    into FFmpeg's HLS segmenter, producing bounded pre-buffered .ts segments.
    """

    def __init__(
        self,
        cid: int,
        msg_id: int,
        client: Client,
        client_index: int,
        output_root: str = "hls",
        hls_time: int = 2,
        max_buffered_segments: int = 8,
        start_offset_sec: float = 0.0,
        audio_lang: str = "",
        video_quality: str = "auto",
    ):
        self.cid = cid
        self.msg_id = msg_id
        self.client = client
        self.client_index = client_index
        self.hls_time = hls_time
        self.max_buffered_segments = max_buffered_segments
        self.start_offset_sec: float = max(0.0, float(start_offset_sec or 0.0))
        self.audio_lang: str = str(audio_lang or "").strip().lower()
        self.video_quality: str = str(video_quality or "auto").strip().lower()
        self.audio_streams: list[dict] = []
        self.video_info: dict = {}

        self.job_id = f"{abs(cid)}_{msg_id}_{uuid.uuid4().hex[:8]}"
        self.staging_dir = os.path.join(output_root, str(cid), "_staging", self.job_id)
        self.playlist_path = os.path.join(self.staging_dir, "out.m3u8")

        self.streamer = ByteStreamer(client, client_index, prewarm=False)
        self.file_id: Optional[FileId] = None
        self.file_size: int = 0
        self.file_name: str = "Loading..."
        self.mime_type: str = "application/octet-stream"
        self.duration: float = 0.0
        self.part_count: int = 0

        self.segment_queue: asyncio.Queue = asyncio.Queue()
        self._slot_event = asyncio.Event()
        self._slot_event.set()

        self.stopped = False
        self._started = False
        self._run_task: Optional[asyncio.Task] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._probe_proc: Optional[asyncio.subprocess.Process] = None
        self._stderr_lines: deque[str] = deque(maxlen=40)
        self._bytes_fed = 0
        self._seek_base_bytes = 0
        self._active_cursor_bytes = 0
        self._probing = False
        self._start_time = 0.0
        self.segments_produced = 0

    def _refresh_seek_baseline(self) -> None:
        if self.start_offset_sec > 0.05 and self.duration > 0 and self.file_size > 0:
            ratio = max(0.0, min(0.99, self.start_offset_sec / self.duration))
            self._seek_base_bytes = int(self.file_size * ratio)
        else:
            self._seek_base_bytes = 0

    async def prepare(self) -> None:
        """Resolve Telegram file metadata and start background segment production."""
        if self._started:
            return

        file_id, meta = await self.streamer.get_media_info(self.cid, self.msg_id)
        self.file_id = file_id
        self.file_size = getattr(file_id, "file_size", 0) or meta.get("file_size", 0)
        if not self.file_size:
            raise ValueError(f"Empty file_size for msg_id={self.msg_id}")

        self.file_name = meta.get("file_name", f"video_{self.cid}_{self.msg_id}.mp4")
        self.mime_type = meta.get("mime_type") or "application/octet-stream"
        self.duration = float(meta.get("duration") or 0)
        if self.start_offset_sec > 0 and self.duration > 0:
            self.start_offset_sec = clamp_seek_seconds(self.start_offset_sec, self.duration)
        self._refresh_seek_baseline()
        chunk_size = ByteStreamer.CHUNK_SIZE
        self.part_count = max(1, (self.file_size + chunk_size - 1) // chunk_size)
        init_bytes = min(self._seek_base_bytes, self.file_size) if self._seek_base_bytes else 0
        init_part = min((init_bytes + chunk_size - 1) // chunk_size, self.part_count) if init_bytes else 0

        self.streamer._status.update({
            "running": True,
            "file_name": self.file_name,
            "msg_id": self.msg_id,
            "current_part": init_part,
            "total_parts": self.part_count,
            "bytes_sent": init_bytes,
            "file_size": self.file_size,
            "speed": 0,
            "duration": self.duration,
        })

        os.makedirs(self.staging_dir, exist_ok=True)
        register_media_source(self.job_id, self)
        await web_server_ready.wait()

        self._started = True
        self._start_time = asyncio.get_running_loop().time()
        self._run_task = asyncio.create_task(self._run())

        LOGGER.info_debug(
            f"[{format_channel_label(self.cid)}] {LOG_SEGMENT_JOB_STARTED}: {self.file_name} ({self.file_size} bytes, {self.part_count} parts) via client {self.client_index}",
            job_id=self.job_id,
        )

    def reset_stats_clock(self) -> None:
        self._start_time = asyncio.get_running_loop().time()

    async def wait_buffer_slot(self) -> None:
        while not self.stopped and self.segment_queue.qsize() >= self.max_buffered_segments:
            self._slot_event.clear()
            await self._slot_event.wait()

    def on_bytes_fed(
        self,
        byte_count: int,
        byte_pos: Optional[int] = None,
        req_start: int = 0,
        req_sent: int = 0,
    ) -> None:
        if self._probing:
            return

        self._bytes_fed += byte_count
        if self.start_offset_sec > 0.05:
            is_eof_moov = (
                self.file_size > 8 * 1024 * 1024
                and req_start >= self.file_size - 3 * 1024 * 1024
                and self._seek_base_bytes < self.file_size - 6 * 1024 * 1024
            )
            if (
                byte_pos is not None
                and req_sent >= 1024 * 1024
                and not is_eof_moov
                and (req_start > 0 or self._seek_base_bytes == 0)
            ):
                self._active_cursor_bytes = max(self._active_cursor_bytes, int(byte_pos))
            raw_shown = (
                self._active_cursor_bytes
                if self._active_cursor_bytes > 0
                else (self._seek_base_bytes + self._bytes_fed)
            )
        else:
            raw_shown = self._bytes_fed

        shown_bytes = min(raw_shown, self.file_size) if self.file_size else raw_shown
        chunk_size = ByteStreamer.CHUNK_SIZE
        current_part = min(
            (shown_bytes + chunk_size - 1) // chunk_size,
            self.part_count,
        )
        elapsed = max(asyncio.get_running_loop().time() - self._start_time, 1e-3)
        speed = self._bytes_fed / elapsed
        self.streamer._status.update({
            "speed": speed,
            "current_part": current_part,
            "bytes_sent": shown_bytes,
            "total_parts": self.part_count,
        })

    async def next_segment(self) -> Optional[SegmentItem]:
        """Get next completed .ts segment, or None when video ends."""
        item = await self.segment_queue.get()
        if self.segment_queue.qsize() < self.max_buffered_segments:
            self._slot_event.set()
        if isinstance(item, Exception):
            raise item
        return item

    async def _probe_media(self, input_url: str) -> tuple[str, str, float]:
        """Probe video/audio stream metadata and container duration via ffprobe."""
        cmd = [
            "ffprobe",
            "-v", "error",
            "-analyzeduration", "5000000",
            "-probesize", "5000000",
            "-show_entries", "format=duration:stream=index,codec_type,codec_name,pix_fmt,width,height,duration,channels:stream_tags=language,title",
            "-of", "json",
            input_url,
        ]
        self._probing = True
        try:
            self._probe_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(self._probe_proc.communicate(), timeout=20)
            if self._probe_proc.returncode != 0:
                detail = stderr.decode("utf-8", errors="replace").strip()
                LOGGER.warning(
                    f"[{format_channel_label(self.cid)}] FFprobe failed for msg_id={self.msg_id}: "
                    f"{detail or f'exit code {self._probe_proc.returncode}'}"
                )
                return "", "", 0.0
        except asyncio.TimeoutError:
            if self._probe_proc and self._probe_proc.returncode is None:
                try:
                    self._probe_proc.kill()
                    await self._probe_proc.wait()
                except Exception:
                    pass
            LOGGER.warning(
                f"[{format_channel_label(self.cid)}] FFprobe timed out for msg_id={self.msg_id}"
            )
            return "", "", 0.0
        except Exception as exc:
            if self._probe_proc and self._probe_proc.returncode is None:
                try:
                    self._probe_proc.kill()
                    await self._probe_proc.wait()
                except Exception:
                    pass
            LOGGER.warning(
                f"[{format_channel_label(self.cid)}] FFprobe could not inspect msg_id={self.msg_id}: {exc}"
            )
            return "", "", 0.0
        finally:
            self._probe_proc = None
            self._probing = False

        try:
            data = json.loads(stdout.decode("utf-8", errors="ignore") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            LOGGER.warning(
                f"[{format_channel_label(self.cid)}] FFprobe returned invalid metadata for "
                f"msg_id={self.msg_id}: {exc}"
            )
            return "", "", 0.0

        streams = data.get("streams") or []
        v_streams = [s for s in streams if str(s.get("codec_type") or "").lower() == "video"]
        a_streams = [s for s in streams if str(s.get("codec_type") or "").lower() == "audio"]
        stream0 = v_streams[0] if v_streams else (streams[0] if streams else {})

        parsed_audio: list[dict] = []
        for a_idx, ast in enumerate(a_streams):
            tags = ast.get("tags") or {}
            lang = str(tags.get("language") or tags.get("LANGUAGE") or "").strip().lower()
            title = str(tags.get("title") or tags.get("TITLE") or "").strip()
            parsed_audio.append({
                "audio_idx": a_idx,
                "stream_index": ast.get("index"),
                "codec": str(ast.get("codec_name") or "").strip().lower(),
                "channels": int(ast.get("channels") or 0),
                "language": lang,
                "title": title,
            })
        self.audio_streams = parsed_audio

        codec = str(stream0.get("codec_name") or "").strip().lower()
        pix_fmt = str(stream0.get("pix_fmt") or "").strip().lower()
        fmt = data.get("format") or {}
        try:
            duration = float(fmt.get("duration") or stream0.get("duration") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        try:
            width = int(stream0.get("width") or 0)
        except (TypeError, ValueError):
            width = 0
        try:
            height = int(stream0.get("height") or 0)
        except (TypeError, ValueError):
            height = 0
        self.video_info = {
            "codec": codec,
            "pix_fmt": pix_fmt,
            "width": width,
            "height": height,
            "duration": max(0.0, duration),
        }
        if duration <= 0:
            LOGGER.warning(
                f"[{format_channel_label(self.cid)}] FFprobe found no duration for msg_id={self.msg_id}"
            )
        if duration > 0 or (width > 0 and height > 0):
            cache_key = getattr(self.file_id, "unique_id", None)
            if cache_key:
                cache_video_metadata(
                    cache_key,
                    duration=duration,
                    width=width,
                    height=height,
                )
        return codec, pix_fmt, max(0.0, duration)

    async def _needs_video_transcode(self, input_url: str) -> bool:
        """Return True when video codec/pixel format needs H.264 8-bit transcoding for browsers."""
        mode = Telegram.HLS_VIDEO_MODE
        codec, pix_fmt, probed_dur = await self._probe_media(input_url)
        if self.duration <= 0 and probed_dur <= 0:
            cache_key = getattr(self.file_id, "unique_id", None)
            cached = _METADATA_CACHE.get(cache_key) if cache_key else None
            if cached and float(cached.get("duration") or 0.0) > 0:
                probed_dur = float(cached["duration"])
            else:
                try:
                    details = await probe_video_metadata(
                        self.client,
                        self.cid,
                        self.msg_id,
                        client_index=self.client_index,
                    )
                except Exception as exc:
                    LOGGER.warning(
                        f"[{format_channel_label(self.cid)}] Playback metadata fallback failed "
                        f"for msg_id={self.msg_id}: {exc}"
                    )
                else:
                    probed_dur = float(details.get("duration") or 0.0)

        if self.duration <= 0 and probed_dur > 0:
            self.duration = probed_dur
            self.streamer._status["duration"] = probed_dur
            if self.start_offset_sec > 0:
                self.start_offset_sec = clamp_seek_seconds(self.start_offset_sec, self.duration)
            self._refresh_seek_baseline()

        if self.video_quality in ("h264", "1080p", "720p", "480p"):
            return True
        if self.video_quality == "copy":
            return False
        if mode == "h264":
            return True
        if mode == "copy":
            return False
        if not codec:
            return False

        browser_safe = codec == "h264" and pix_fmt in ("yuv420p", "yuvj420p", "nv12", "")
        if not browser_safe:
            LOGGER.info(
                f"[{format_channel_label(self.cid)}] Video codec '{codec}' ({pix_fmt or 'unknown'}) is not browser-MSE safe; transcoding to H.264 yuv420p"
            )
        return not browser_safe

    def _resolve_audio_map(self) -> str:
        pref = str(self.audio_lang or "").strip().lower()
        if not pref or pref == "all":
            return "0:a?"
        if pref.startswith("track:"):
            try:
                idx = max(0, int(pref.split(":", 1)[1]))
                if self.audio_streams and idx >= len(self.audio_streams):
                    return "0:a:0?"
                return f"0:a:{idx}?"
            except (TypeError, ValueError):
                return "0:a:0?"
        aliases = _LANG_ALIASES.get(pref, (pref,))
        for st in self.audio_streams:
            lang = str(st.get("language") or "").lower()
            title = str(st.get("title") or "").lower()
            if lang in aliases or any(al in title for al in aliases):
                return f"0:a:{st['audio_idx']}?"
        return "0:a:0?"

    async def _launch_ffmpeg(self, transcode_video: bool = False) -> tuple[int, str]:
        self._bytes_fed = 0
        self._active_cursor_bytes = 0
        self.reset_stats_clock()
        self._refresh_seek_baseline()
        if self._seek_base_bytes > 0:
            chunk_size = ByteStreamer.CHUNK_SIZE
            init_bytes = min(self._seek_base_bytes, self.file_size) if self.file_size else self._seek_base_bytes
            self.streamer._status.update({
                "bytes_sent": init_bytes,
                "current_part": min((init_bytes + chunk_size - 1) // chunk_size, self.part_count) if self.part_count else 0,
            })
        seg_pattern = Path(self.staging_dir, "seg_%06d.ts").as_posix()
        out_m3u8 = Path(self.playlist_path).as_posix()
        input_url = f"http://127.0.0.1:{web_server.ACTIVE_PORT}/_internal/media/{self.job_id}"

        scale_args = []
        if transcode_video and self.video_quality in ("1080p", "720p", "480p"):
            target_h = {"1080p": 1080, "720p": 720, "480p": 480}[self.video_quality]
            scale_args = ["-vf", f"scale=-2:'min(ih,{target_h})'"]

        vcodec_args = (
            [
                *scale_args,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "23",
                "-pix_fmt", "yuv420p",
                "-profile:v", "high",
                "-level", "4.1",
                "-force_key_frames", f"expr:gte(t,n_forced*{self.hls_time})",
            ]
            if transcode_video
            else ["-c:v", "copy"]
        )

        seek_args = (
            ["-ss", f"{self.start_offset_sec:.3f}"]
            if self.start_offset_sec > 0.05
            else []
        )

        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-err_detect", "ignore_err",
            "-fflags", "+genpts+igndts",
            "-avoid_negative_ts", "make_zero",
            *seek_args,
            "-i", input_url,
            "-map", "0:v:0",
            "-map", self._resolve_audio_map(),
            *vcodec_args,
            "-c:a", "aac",
            "-b:a", "128k",
            "-ac", "2",
            "-ar", "48000",
            "-disposition:a", "0",
            "-disposition:a:0", "default",
            "-mpegts_start_pid", "0x0100",
            "-muxdelay", "0",
            "-max_muxing_queue_size", "4096",
            "-f", "hls",
            "-hls_time", str(self.hls_time),
            "-hls_list_size", "0",
            "-hls_flags", "independent_segments+temp_file",
            "-hls_segment_filename", seg_pattern,
            out_m3u8,
        ]

        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )

        self._stderr_lines.clear()

        async def drain_stderr():
            if not self._proc or not self._proc.stderr:
                return
            try:
                while True:
                    raw_line = await self._proc.stderr.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if line:
                        self._stderr_lines.append(line)
                        if not self.stopped:
                            if any(marker in line for marker in _BENIGN_FFMPEG_WARNINGS):
                                LOGGER.debug(f"[{format_channel_label(self.cid)}] ffmpeg ({self.msg_id}): {line}")
                            else:
                                LOGGER.warning(f"[{format_channel_label(self.cid)}] ffmpeg ({self.msg_id}): {line}")
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        stderr_task = asyncio.create_task(drain_stderr())
        seen_files: Set[str] = set()

        async def scan_playlist():
            if not os.path.isfile(self.playlist_path):
                return
            try:
                content = await asyncio.to_thread(
                    Path(self.playlist_path).read_text, encoding="utf-8", errors="ignore"
                )
            except OSError:
                return

            pending_dur: Optional[float] = None
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if line.startswith("#EXTINF:"):
                    try:
                        pending_dur = float(line[8:].split(",", 1)[0].strip())
                    except ValueError:
                        pending_dur = float(self.hls_time)
                elif line and not line.startswith("#"):
                    if line not in seen_files:
                        seg_path = os.path.join(self.staging_dir, line)
                        if os.path.isfile(seg_path):
                            seen_files.add(line)
                            dur = pending_dur if pending_dur is not None else float(self.hls_time)
                            if dur <= 0:
                                dur = float(self.hls_time)
                            self.segments_produced += 1
                            await self.segment_queue.put(
                                SegmentItem(path=seg_path, duration=dur, job_id=self.job_id)
                            )
                    pending_dur = None

        while not self.stopped:
            if self._proc.returncode is not None:
                break
            await scan_playlist()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=0.08)
                break
            except asyncio.TimeoutError:
                continue

        # Final scan after FFmpeg flushes trailer
        if not self.stopped:
            await scan_playlist()

        try:
            await asyncio.wait_for(stderr_task, timeout=2)
        except BaseException:
            if not stderr_task.done():
                stderr_task.cancel()

        rc = self._proc.returncode if self._proc else -1
        self._proc = None
        return rc, "\n".join(self._stderr_lines).strip()

    def last_stderr(self) -> str:
        return " | ".join(self._stderr_lines) if self._stderr_lines else ""

    async def _run(self) -> None:
        try:
            input_url = f"http://127.0.0.1:{web_server.ACTIVE_PORT}/_internal/media/{self.job_id}"
            use_transcode = await self._needs_video_transcode(input_url)
            if self.stopped:
                return

            rc, err_msg = await self._launch_ffmpeg(transcode_video=use_transcode)

            if not self.stopped and not use_transcode and rc != 0 and self.segments_produced == 0:
                VideoSegmentJob.total_ffmpeg_restarts += 1
                LOGGER.warning(
                    f"[{format_channel_label(self.cid)}] FFmpeg copy failed for msg_id={self.msg_id} ({err_msg}); retrying with H.264 transcode"
                )
                schedule_log_alert(
                    ALERT_TITLES["ffmpeg_fallback"],
                    [
                        ("Channel", self.cid),
                        ("Msg ID", self.msg_id),
                        ("File", self.file_name),
                        ("Reason", (err_msg or "copy failed")[:120]),
                    ],
                    level="WARNING",
                    key=f"xcode:{self.cid}",
                    cooldown=300.0,
                )
                self._clean_staging_files()
                os.makedirs(self.staging_dir, exist_ok=True)
                rc, err_msg = await self._launch_ffmpeg(transcode_video=True)

            if not self.stopped and rc != 0 and self.segments_produced == 0:
                VideoSegmentJob.total_ffmpeg_restarts += 1
                schedule_log_alert(
                    ALERT_TITLES["ffmpeg_failed"],
                    [
                        ("Channel", self.cid),
                        ("Msg ID", self.msg_id),
                        ("Exit Code", rc),
                        ("Error", (err_msg or "unknown")[:140]),
                    ],
                    level="ERROR",
                    key=f"ff_err:{self.cid}",
                    cooldown=120.0,
                )
                await self.segment_queue.put(
                    RuntimeError(f"FFmpeg failed (rc={rc}) for msg_id={self.msg_id}: {err_msg}")
                )
            else:
                if not self.stopped and rc != 0:
                    LOGGER.warning(
                        f"[{format_channel_label(self.cid)}] FFmpeg exited with rc={rc} after {self.segments_produced} segments: {err_msg}"
                    )
                await self.segment_queue.put(None)

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.error(f"[{format_channel_label(self.cid)}] Segment job error for msg_id={self.msg_id}: {exc}")
            schedule_log_alert(
                ALERT_TITLES["segment_job_error"],
                [
                    ("Channel", f"{format_channel_label(self.cid)} ({self.cid})"),
                    ("Msg ID", self.msg_id),
                    ("Error", str(exc)[:140]),
                ],
                level="ERROR",
                key=f"seg_err:{self.cid}",
                cooldown=60.0,
            )
            await self.segment_queue.put(exc)
        finally:
            self.streamer._status.update({"running": False, "speed": 0})
            unregister_media_source(self.job_id)

    def _clean_staging_files(self) -> None:
        try:
            if os.path.exists(self.staging_dir):
                shutil.rmtree(self.staging_dir, ignore_errors=True)
        except Exception:
            pass

    async def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        unregister_media_source(self.job_id)

        for proc_attr in ("_probe_proc", "_proc"):
            proc = getattr(self, proc_attr, None)
            if proc:
                if proc.returncode is None:
                    try:
                        proc.kill()
                        await asyncio.wait_for(proc.wait(), timeout=3)
                    except Exception:
                        pass
                transport = getattr(proc, "_transport", None)
                if transport is not None:
                    try:
                        transport.close()
                    except Exception:
                        pass
                setattr(self, proc_attr, None)

        self._slot_event.set()

        if self._run_task and not self._run_task.done():
            self._run_task.cancel()
            try:
                await self._run_task
            except BaseException:
                pass

        await self.streamer.stop()
        await asyncio.to_thread(self._clean_staging_files)
