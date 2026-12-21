# tgstream/helpers/hls_session.py

import asyncio
import math
import os
import shutil
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, Optional, Tuple

from tgstream.logger import format_channel_label, get_logger
from tgstream.content import LOG_LIVE_HLS_STARTED, LOG_LIVE_HLS_STOPPING, LOG_MESSAGES

LOGGER = get_logger("tgstream.hls")

_PTS_MASK = 0x1FFFFFFFF


def _parse_ts33(buf: bytes | bytearray, off: int) -> int:
    return (
        ((buf[off] & 0x0E) << 29)
        | (buf[off + 1] << 22)
        | ((buf[off + 2] & 0xFE) << 14)
        | (buf[off + 3] << 7)
        | ((buf[off + 4] & 0xFE) >> 1)
    )


def _write_ts33(buf: bytearray, off: int, val: int) -> None:
    val &= _PTS_MASK
    buf[off] = (buf[off] & 0xF1) | ((val >> 29) & 0x0E)
    buf[off + 1] = (val >> 22) & 0xFF
    buf[off + 2] = ((val >> 14) & 0xFE) | (buf[off + 2] & 0x01)
    buf[off + 3] = (val >> 7) & 0xFF
    buf[off + 4] = ((val << 1) & 0xFE) | (buf[off + 4] & 0x01)


def _extract_pmt_signature(data: bytes | bytearray) -> Optional[Tuple[Tuple[int, int, str], ...]]:
    """Extract ((stream_type, elem_pid, lang), ...) from the TS PAT/PMT."""
    pmt_pid: Optional[int] = None
    n = len(data) - 187

    for i in range(0, n, 188):
        if data[i] != 0x47:
            continue
        pid = ((data[i + 1] & 0x1F) << 8) | data[i + 2]
        pusi = (data[i + 1] & 0x40) != 0
        afc = (data[i + 3] >> 4) & 0x03
        if not pusi or afc not in (1, 3):
            continue
        pos = i + 4 + ((1 + data[i + 4]) if afc == 3 else 0)
        if pos >= i + 188:
            continue
        t = pos + 1 + data[pos]
        if t + 8 > i + 188:
            continue

        if pid == 0x0000 and data[t] == 0x00 and pmt_pid is None:
            sec_len = ((data[t + 1] & 0x0F) << 8) | data[t + 2]
            end = min(t + 3 + sec_len - 4, i + 188)
            p = t + 8
            while p + 4 <= end:
                prog_num = (data[p] << 8) | data[p + 1]
                cand_pid = ((data[p + 2] & 0x1F) << 8) | data[p + 3]
                if prog_num != 0:
                    pmt_pid = cand_pid
                    break
                p += 4
        elif pmt_pid is not None and pid == pmt_pid and data[t] == 0x02:
            if t + 12 > i + 188:
                continue
            sec_len = ((data[t + 1] & 0x0F) << 8) | data[t + 2]
            prog_info_len = ((data[t + 10] & 0x0F) << 8) | data[t + 11]
            p = t + 12 + prog_info_len
            end = min(t + 3 + sec_len - 4, i + 188)
            streams = []
            while p + 5 <= end:
                stype = data[p]
                epid = ((data[p + 1] & 0x1F) << 8) | data[p + 2]
                es_len = ((data[p + 3] & 0x0F) << 8) | data[p + 4]
                d = p + 5
                d_end = min(d + es_len, end)
                lang = ""
                while d + 2 <= d_end:
                    d_tag = data[d]
                    d_len = data[d + 1]
                    if d_tag == 0x0A and d + 2 + 3 <= d_end and d_len >= 3:
                        lang = bytes(data[d + 2 : d + 5]).decode("ascii", errors="ignore")
                        break
                    d += 2 + d_len
                streams.append((stype, epid, lang))
                p += 5 + es_len
            return tuple(streams) if streams else None
    return None


def _inspect_ts_segment(path: str) -> Tuple[Optional[int], Optional[int], Optional[Tuple[Tuple[int, int, str], ...]]]:
    with open(path, "rb") as f:
        data = f.read()
    min_pts: Optional[int] = None
    max_pts: Optional[int] = None
    n = len(data) - 187
    for i in range(0, n, 188):
        if data[i] != 0x47:
            continue
        pusi = (data[i + 1] & 0x40) != 0
        afc = (data[i + 3] >> 4) & 0x03
        if not pusi or afc not in (1, 3):
            continue
        pos = i + 4 + ((1 + data[i + 4]) if afc == 3 else 0)
        if pos + 14 > i + 188:
            continue
        if data[pos] == 0 and data[pos + 1] == 0 and data[pos + 2] == 1 and data[pos + 3] >= 0xC0:
            flags2 = (data[pos + 7] >> 6) & 0x03
            if flags2 in (2, 3):
                pts = _parse_ts33(data, pos + 9)
                if min_pts is None or pts < min_pts:
                    min_pts = pts
                if max_pts is None or pts > max_pts:
                    max_pts = pts
    sig = _extract_pmt_signature(data)
    return min_pts, max_pts, sig


def _rebase_and_write_ts(
    src_path: str,
    dst_path: str,
    pts_delta: int,
    cc_state: Dict[int, int],
) -> Tuple[Optional[int], Optional[int]]:
    with open(src_path, "rb") as f:
        buf = bytearray(f.read())

    min_pts: Optional[int] = None
    max_pts: Optional[int] = None
    n = len(buf) - 187
    for i in range(0, n, 188):
        if buf[i] != 0x47:
            continue
        pid = ((buf[i + 1] & 0x1F) << 8) | buf[i + 2]
        afc = (buf[i + 3] >> 4) & 0x03
        if afc in (1, 3):
            cc = (cc_state.get(pid, -1) + 1) & 0x0F
            cc_state[pid] = cc
            buf[i + 3] = (buf[i + 3] & 0xF0) | cc

        pos = i + 4
        if afc in (2, 3):
            af_len = buf[pos]
            if pts_delta and af_len >= 7 and (buf[pos + 1] & 0x10):
                pcr_base = (
                    (buf[pos + 2] << 25)
                    | (buf[pos + 3] << 17)
                    | (buf[pos + 4] << 9)
                    | (buf[pos + 5] << 1)
                    | (buf[pos + 6] >> 7)
                )
                new_pcr = (pcr_base + pts_delta) & _PTS_MASK
                buf[pos + 2] = (new_pcr >> 25) & 0xFF
                buf[pos + 3] = (new_pcr >> 17) & 0xFF
                buf[pos + 4] = (new_pcr >> 9) & 0xFF
                buf[pos + 5] = (new_pcr >> 1) & 0xFF
                buf[pos + 6] = ((new_pcr & 0x01) << 7) | (buf[pos + 6] & 0x7F)
            pos += 1 + af_len

        if (buf[i + 1] & 0x40) and afc in (1, 3) and pos + 14 <= i + 188:
            if buf[pos] == 0 and buf[pos + 1] == 0 and buf[pos + 2] == 1 and buf[pos + 3] >= 0xC0:
                pts_flags = (buf[pos + 7] >> 6) & 0x03
                if pts_flags in (2, 3):
                    new_pts = (_parse_ts33(buf, pos + 9) + pts_delta) & _PTS_MASK
                    if pts_delta:
                        _write_ts33(buf, pos + 9, new_pts)
                    if min_pts is None or new_pts < min_pts:
                        min_pts = new_pts
                    if max_pts is None or new_pts > max_pts:
                        max_pts = new_pts
                if pts_delta and pts_flags == 3 and pos + 19 <= i + 188:
                    _write_ts33(buf, pos + 14, _parse_ts33(buf, pos + 14) + pts_delta)

    tmp_dst = f"{dst_path}.tmp"
    with open(tmp_dst, "wb") as f:
        f.write(buf)
    os.replace(tmp_dst, dst_path)
    try:
        os.remove(src_path)
    except OSError:
        pass
    return min_pts, max_pts


@dataclass
class PublishedSegment:
    name: str
    duration: float
    discontinuity: bool


class HLSStreamSession:
    """
    Real-time live HLS playlist publisher.
    Maintains a sliding window of .ts segments with monotonic media/discontinuity
    sequences, atomic m3u8 updates, and exact playback pacing so video transitions
    occur with zero gap.
    """

    def __init__(
        self,
        cid: int,
        output_root: str = "hls",
        hls_time: int = 2,
        list_size: int = 10,
        delete_threshold: int = 3,
    ):
        self.cid = cid
        self.output_root = output_root
        self.output_dir = os.path.join(output_root, str(cid))
        self.hls_time = hls_time
        self.list_size = list_size
        self.delete_threshold = delete_threshold

        self.running = False
        self.paused = False
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._interrupt_event = asyncio.Event()

        self.media_sequence = 0
        self.discontinuity_sequence = 0
        self.next_seg_num = 0
        self.window: Deque[PublishedSegment] = deque()
        self._grace_files: Deque[str] = deque()
        self.latest_playlist: str = ""
        self._next_publish_at: Optional[float] = None
        self._startup_segments_needed = 2
        self._active_job_id: Optional[str] = None
        self._active_sig: Optional[Tuple[Tuple[int, int, str], ...]] = None
        self._job_pts_delta: int = 0
        self._last_end_pts: Optional[int] = None
        self._cc_state: Dict[int, int] = {}
        self.current_job_published_sec: float = 0.0

    @property
    def playlist_path(self) -> str:
        return os.path.join(self.output_dir, "index.m3u8")

    async def start(self) -> None:
        await self.cleanup()
        os.makedirs(self.output_dir, exist_ok=True)
        os.makedirs(os.path.join(self.output_dir, "_staging"), exist_ok=True)

        self.media_sequence = 0
        self.discontinuity_sequence = 0
        self.next_seg_num = 0
        self.window.clear()
        self._grace_files.clear()
        self.latest_playlist = ""
        self._next_publish_at = None
        self._startup_segments_needed = 2
        self._active_job_id = None
        self._active_sig = None
        self._job_pts_delta = 0
        self._last_end_pts = None
        self._cc_state.clear()
        self.current_job_published_sec = 0.0

        self.paused = False
        self._resume_event.set()
        self._interrupt_event.clear()
        self.running = True

        LOGGER.info(f"[{format_channel_label(self.cid)}] {LOG_LIVE_HLS_STARTED}")

    def pause(self) -> None:
        self.paused = True
        self._resume_event.clear()

    def resume(self) -> None:
        self.paused = False
        self._next_publish_at = None
        self._resume_event.set()

    def interrupt_wait(self) -> None:
        """Wake up any sleep between segments immediately (e.g. skip/stop)."""
        self._interrupt_event.set()

    def clear_interrupt(self) -> None:
        self._interrupt_event.clear()

    def prepare_after_skip(self) -> None:
        """Reset pacing after a manual skip/jump so the next video publishes immediately."""
        self._interrupt_event.clear()
        self._next_publish_at = None

    async def _wait_until_publish_time(self) -> bool:
        """
        Wait until _next_publish_at while respecting pause & interrupts.
        Returns False if interrupted or stopped.
        """
        loop = asyncio.get_running_loop()

        while self.running:
            if self._interrupt_event.is_set():
                return False

            if self.paused:
                wait_resume = asyncio.create_task(self._resume_event.wait())
                wait_intr = asyncio.create_task(self._interrupt_event.wait())
                done, pending = await asyncio.wait(
                    [wait_resume, wait_intr],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if self._interrupt_event.is_set() or not self.running:
                    return False
                self._next_publish_at = loop.time()

            if self._next_publish_at is None:
                return True

            remaining = self._next_publish_at - loop.time()
            if remaining <= 0.005:
                return True

            try:
                await asyncio.wait_for(self._interrupt_event.wait(), timeout=remaining)
                return False
            except asyncio.TimeoutError:
                return True

        return False

    async def _move_segment(self, src_path: str, dst_path: str) -> None:
        for attempt in range(5):
            try:
                await asyncio.to_thread(os.replace, src_path, dst_path)
                return
            except PermissionError:
                if attempt == 4:
                    await asyncio.to_thread(shutil.copyfile, src_path, dst_path)
                    try:
                        os.remove(src_path)
                    except OSError:
                        pass
                    return
                await asyncio.sleep(0.05)

    def _build_playlist_text(self) -> str:
        target_dur = max(
            [math.ceil(seg.duration) for seg in self.window] + [self.hls_time]
        )
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{target_dur}",
            f"#EXT-X-MEDIA-SEQUENCE:{self.media_sequence}",
            f"#EXT-X-DISCONTINUITY-SEQUENCE:{self.discontinuity_sequence}",
            "#EXT-X-INDEPENDENT-SEGMENTS",
        ]
        for seg in self.window:
            if seg.discontinuity:
                lines.append("#EXT-X-DISCONTINUITY")
            lines.append(f"#EXTINF:{seg.duration:.6f},")
            lines.append(seg.name)
        return "\n".join(lines) + "\n"

    async def _write_playlist_atomic(self, content: str) -> None:
        self.latest_playlist = content
        tmp_path = os.path.join(self.output_dir, "index.m3u8.tmp")
        target_path = self.playlist_path

        def _write():
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp_path, target_path)

        for _ in range(3):
            try:
                await asyncio.to_thread(_write)
                return
            except PermissionError:
                await asyncio.sleep(0.03)

    async def publish_segment(
        self,
        src_path: str,
        duration: float,
        discontinuity: bool = False,
        job_id: Optional[str] = None,
    ) -> bool:
        """
        Pace and publish a single completed .ts segment into index.m3u8.
        Keeps PTS/DTS/PCR and MPEG-TS continuity counters continuous across videos
        whose stream layout matches so players preserve Track 1/2 without muting.
        Returns True if published, False if interrupted/stopped before publish.
        """
        if not self.running:
            return False

        if self._startup_segments_needed > 0:
            self._startup_segments_needed -= 1
            if self._startup_segments_needed == 0:
                self._next_publish_at = asyncio.get_running_loop().time() + duration
        else:
            ok = await self._wait_until_publish_time()
            if not ok:
                return False

            now = asyncio.get_running_loop().time()
            if self._next_publish_at is None or self._next_publish_at < now - max(duration, 2.0):
                self._next_publish_at = now + duration
            else:
                self._next_publish_at += duration

        min_pts, _max_pts, seg_sig = await asyncio.to_thread(_inspect_ts_segment, src_path)

        is_new_job = (job_id is not None and job_id != self._active_job_id) or (
            job_id is None and discontinuity
        )
        emit_disc = False

        if self._active_job_id is None:
            self._active_job_id = job_id or "_first"
            self._active_sig = seg_sig
            self._job_pts_delta = 0
            self.current_job_published_sec = 0.0
        elif is_new_job:
            can_stitch = (
                seg_sig is not None
                and self._active_sig is not None
                and seg_sig == self._active_sig
                and self._last_end_pts is not None
                and min_pts is not None
            )
            if can_stitch:
                target_start = (self._last_end_pts + 3600) & _PTS_MASK
                self._job_pts_delta = (target_start - min_pts) & _PTS_MASK
                emit_disc = False
            else:
                self._job_pts_delta = 0
                self._cc_state.clear()
                emit_disc = len(self.window) > 0
            self._active_job_id = job_id or "_next"
            self.current_job_published_sec = 0.0
            if seg_sig is not None:
                self._active_sig = seg_sig

        seg_name = f"segment_{self.next_seg_num:06d}.ts"
        self.next_seg_num += 1
        dst_path = os.path.join(self.output_dir, seg_name)

        try:
            _, new_max_pts = await asyncio.to_thread(
                _rebase_and_write_ts,
                src_path,
                dst_path,
                self._job_pts_delta,
                self._cc_state,
            )
            if new_max_pts is not None:
                self._last_end_pts = new_max_pts
        except Exception:
            await self._move_segment(src_path, dst_path)

        self.window.append(
            PublishedSegment(name=seg_name, duration=duration, discontinuity=emit_disc)
        )

        while len(self.window) > self.list_size:
            old = self.window.popleft()
            self.media_sequence += 1
            if old.discontinuity:
                self.discontinuity_sequence += 1
            self._grace_files.append(old.name)

        while len(self._grace_files) > self.delete_threshold:
            del_name = self._grace_files.popleft()
            del_path = os.path.join(self.output_dir, del_name)
            try:
                if os.path.exists(del_path):
                    os.remove(del_path)
            except OSError:
                pass

        playlist_text = self._build_playlist_text()
        await self._write_playlist_atomic(playlist_text)
        self.current_job_published_sec += float(duration)
        return True

    async def stop(self) -> None:
        was_running = self.running
        self.running = False
        self.paused = False
        self._resume_event.set()
        self._interrupt_event.set()
        self.latest_playlist = ""
        self.current_job_published_sec = 0.0
        if was_running:
            LOGGER.info(f"[{format_channel_label(self.cid)}] {LOG_LIVE_HLS_STOPPING}")
        else:
            LOGGER.info(f"[{format_channel_label(self.cid)}] {LOG_MESSAGES['cleaning_hls_session']}")
        await self.cleanup()

    async def cleanup(self) -> None:
        try:
            if os.path.exists(self.output_dir):
                await asyncio.to_thread(shutil.rmtree, self.output_dir, True)
        except Exception as e:
            LOGGER.warning(f"[{format_channel_label(self.cid)}] cleanup error: {e}")
