import asyncio
import json
import os
import threading
from time import time
from traceback import format_exc
from typing import AsyncGenerator, Dict, List, Optional
from pyrogram.errors import FloodWait, MessageIdInvalid
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.storage import get_storage
from tgstream.helpers.tgstream_client import ClientManager, USER_FLOOD_LOCKS
from tgstream.helpers.telegram_recovery import (
    RecoveryKind,
    classify_telegram_exception,
)
from tgstream.logger import format_channel_label, get_logger
from tgstream.content import ALERT_TITLES, LOG_PLAYLIST_UPDATED

LOGGER = get_logger("tgstream.main")

PLAYLIST_DIR = "playlist"


class PlaylistManager:
    def __init__(
        self,
        chat_id: int | str,
        channel_name: Optional[str] = None,
        check_interval: int = 600,
        limit: int = 2000,
        playlist_dir: str = PLAYLIST_DIR,
    ):
        self.current_index = 0
        self.chat_id = chat_id
        self.channel_name = channel_name
        self.last_known_channel_name: Optional[str] = None  # Track changes manually
        self.check_interval = check_interval
        self.limit = limit

        self.save_dir = playlist_dir
        self.save_path = os.path.join(playlist_dir, f"{chat_id}.json")

        self.playlist: List[int] = []
        self.latest_id: int = 0
        self.playback_mode: str = "loop-all"
        self.audio_lang: str = ""
        self.video_quality: str = "auto"
        self.category: str = ""
        self.sort_order: int = 0
        self.play_next_queue: List[int] = []
        self.schedule: Dict = {"enabled": False, "start_at": "", "pause_at": "", "slots": []}
        self.track_meta: Dict[int, Dict] = {}
        self.failed_tracks: Dict[int, Dict] = {}

        self.running = False
        self._task: Optional[asyncio.Task] = None

        self._lock = asyncio.Lock()
        self._save_lock = threading.Lock()
        self.batch_size = 200

        self._paused = False
        self._pause_event = asyncio.Event()
        self._pause_event.set()

        self._force_event = asyncio.Event()
        self._scanning = False

        self._next_scan_at: Optional[float] = None
        self._force_update_now = False
        self._saved_remaining: Optional[float] = None
        
        self._scan_count = 0

    async def start(self):
        loaded = self.load()

        previous_name = self.channel_name
        await self.fetch_channel_name()
        if self.channel_name and self.channel_name != previous_name:
            self.save()

        if not loaded:
            LOGGER.info_debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] No saved playlist found — building from scratch",
                chat_id=self.chat_id,
            )
            await self.build(emit_alerts=False)
        else:
            LOGGER.info_debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] Playlist loaded — {len(self.playlist)} videos | latest_id={self.latest_id}",
                chat_id=self.chat_id,
                size=len(self.playlist),
                latest_id=self.latest_id,
            )
            await self.update_playlist(emit_alerts=False)

        if self.running:
            LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] PlaylistManager is already running.")
            return

        self.running = True
        self._paused = False
        self._pause_event.set()
        self._force_event.clear()
        self._task = asyncio.create_task(self._loop())

        LOGGER.info_debug(
            f"[{format_channel_label(self.chat_id, self.channel_name)}] PlaylistManager started — auto-check every {self.check_interval}s",
            chat_id=self.chat_id,
            interval=self.check_interval,
        )

    async def stop(self):
        self.running = False
        self._paused = False
        self._scanning = False
        self._next_scan_at = None
        self._force_update_now = False
        self._saved_remaining = None
        self._pause_event.set()
        self._force_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        LOGGER.info_debug(
            f"[{format_channel_label(self.chat_id, self.channel_name)}] PlaylistManager stopped",
            chat_id=self.chat_id,
        )

    async def restart(self):
        LOGGER.info_debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] Restarting PlaylistManager", chat_id=self.chat_id)
        await self.stop()
        get_storage().delete_playlist(self.chat_id, save_path=self.save_path)
        self.playlist = []
        self.latest_id = 0
        self.current_index = 0
        await self.start()

    def pause(self):
        """Pause the auto-update loop."""
        if not self.running:
            LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] Cannot pause — PlaylistManager is not running.")
            return
        if self._paused:
            LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] Cannot pause — already paused.")
            return
        self._paused = True
        if self._next_scan_at is not None:
            now = asyncio.get_event_loop().time()
            self._saved_remaining = self._next_scan_at - now
            self._next_scan_at = None
        self._pause_event.clear()
        LOGGER.info_debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] PlaylistManager paused", chat_id=self.chat_id)

    def resume(self):
        """Resume a paused loop."""
        if not self._paused:
            LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] Cannot resume — PlaylistManager is not paused.")
            return
        self._paused = False
        if self._saved_remaining is not None:
            now = asyncio.get_event_loop().time()
            self._next_scan_at = now + self._saved_remaining
            self._saved_remaining = None
        self._pause_event.set()
        LOGGER.info_debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] PlaylistManager resumed", chat_id=self.chat_id)

    def force_update(self):
        if not self.running:
            LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] Cannot force update — PlaylistManager is not running.")
            return
        self._force_update_now = True
        self._force_event.set()
        LOGGER.info_debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] Force update triggered", chat_id=self.chat_id)

    def clear(self):
        self.playlist = []
        self.latest_id = 0
        self.current_index = 0
        if get_storage().delete_playlist(self.chat_id, save_path=self.save_path):
            LOGGER.info_debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] Playlist cleared", chat_id=self.chat_id)

    VALID_PLAYBACK_MODES = ("loop-all", "shuffle", "loop-one", "stop-after-current")
    VALID_VIDEO_QUALITIES = ("auto", "copy", "h264", "1080p", "720p", "480p")

    def set_video_quality(self, quality: str, save_now: bool = True) -> str:
        norm = str(quality or "auto").strip().lower()
        if norm not in self.VALID_VIDEO_QUALITIES:
            norm = "auto"
        self.video_quality = norm
        if save_now:
            self.save()
        return self.video_quality

    def set_category(self, category: str, save_now: bool = True) -> str:
        norm = " ".join(str(category or "").replace('"', "'").split())[:48]
        self.category = norm
        if save_now:
            self.save()
        return self.category

    def set_sort_order(self, sort_order: int, save_now: bool = True) -> int:
        try:
            norm = int(sort_order)
        except (TypeError, ValueError):
            norm = 0
        self.sort_order = max(-9999, min(9999, norm))
        if save_now:
            self.save()
        return self.sort_order

    def set_schedule(
        self,
        enabled: bool,
        start_at: str = "",
        pause_at: str = "",
        slots: Optional[List[Dict]] = None,
        save_now: bool = True,
    ) -> Dict:
        def _norm_hhmm(val: str) -> str:
            s = str(val or "").strip()
            if len(s) == 5 and s[2] == ":":
                try:
                    hh, mm = int(s[:2]), int(s[3:])
                    if 0 <= hh <= 23 and 0 <= mm <= 59:
                        return f"{hh:02d}:{mm:02d}"
                except ValueError:
                    pass
            return ""

        norm_slots: List[Dict] = []
        if isinstance(slots, list):
            for item in slots[:12]:
                if not isinstance(item, dict):
                    continue
                st = _norm_hhmm(item.get("start_at", ""))
                pa = _norm_hhmm(item.get("pause_at", ""))
                slot_en = bool(item.get("enabled", True))
                if st or pa:
                    norm_slots.append({"enabled": slot_en, "start_at": st, "pause_at": pa})
        else:
            st = _norm_hhmm(start_at)
            pa = _norm_hhmm(pause_at)
            if st or pa:
                norm_slots.append({"enabled": True, "start_at": st, "pause_at": pa})

        first = norm_slots[0] if norm_slots else {"start_at": "", "pause_at": ""}
        self.schedule = {
            "enabled": bool(enabled),
            "start_at": first["start_at"],
            "pause_at": first["pause_at"],
            "slots": norm_slots,
        }
        if save_now:
            self.save()
        return dict(self.schedule)

    def queue_next(self, message_id: int, save_now: bool = True) -> bool:
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return False
        if mid not in self.playlist:
            return False
        if mid not in self.play_next_queue:
            self.play_next_queue.append(mid)
            if save_now:
                self.save()
        return True

    def unqueue_next(self, message_id: int, save_now: bool = True) -> bool:
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return False
        if mid not in self.play_next_queue:
            return False
        self.play_next_queue = [queued_id for queued_id in self.play_next_queue if queued_id != mid]
        if save_now:
            self.save()
        return True

    def clear_play_next_queue(self, save_now: bool = True) -> int:
        cnt = len(self.play_next_queue)
        if cnt:
            self.play_next_queue.clear()
            if save_now:
                self.save()
        return cnt

    @staticmethod
    def _extract_msg_meta(msg) -> tuple[str, float]:
        media = getattr(msg, "video", None) or getattr(msg, "document", None)
        fname = str(getattr(media, "file_name", None) or "").strip() if media else ""
        if not fname:
            cap = str(getattr(msg, "caption", None) or "").strip()
            if cap:
                fname = cap.splitlines()[0].strip()[:120]
        dur = float(getattr(media, "duration", 0.0) or 0.0) if media else 0.0
        return fname, dur

    def _cache_msg_meta(self, msg) -> bool:
        try:
            mid = int(getattr(msg, "id", 0))
        except (TypeError, ValueError):
            return False
        if not mid:
            return False
        fname, dur = self._extract_msg_meta(msg)
        if not fname and dur <= 0:
            return False
        prev = self.track_meta.get(mid) or {}
        merged_name = fname or str(prev.get("file_name") or "").strip()
        merged_dur = round(max(0.0, dur or float(prev.get("duration_sec") or 0.0)), 1)
        if prev.get("file_name") == merged_name and float(prev.get("duration_sec") or 0.0) == merged_dur:
            return False
        self.track_meta[mid] = {
            "file_name": merged_name,
            "duration_sec": merged_dur,
        }
        return True

    async def ensure_track_meta(self, message_ids: List[int]) -> int:
        """Batch-fetch and cache metadata for playlist message IDs missing from track_meta."""
        playlist_set = set(self.playlist)
        attempted = getattr(self, "_meta_attempted_ids", None)
        if attempted is None:
            attempted = set()
            self._meta_attempted_ids = attempted

        missing: List[int] = []
        for raw_id in message_ids:
            try:
                mid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if mid not in playlist_set or mid in attempted:
                continue
            meta = self.track_meta.get(mid) or {}
            if meta.get("file_name"):
                continue
            missing.append(mid)

        if not missing:
            return 0

        batch = missing[:20]
        attempted.update(batch)
        try:
            _, client = ClientManager.get_least_loaded()
        except Exception:
            client = ClientManager.main or ClientManager.helper
        if not client:
            return 0

        try:
            msgs = await client.get_messages(self.chat_id, batch)
        except Exception as e:
            LOGGER.debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] ensure_track_meta failed: {e}")
            return 0

        if not isinstance(msgs, list):
            msgs = [msgs] if msgs else []
        updated = 0
        for msg in msgs:
            if msg and not getattr(msg, "empty", False) and self._is_video(msg):
                if self._cache_msg_meta(msg):
                    updated += 1
        if updated:
            self.save()
        return updated

    def cache_track_meta(self, message_id: int, file_name: str = "", duration_sec: float = 0.0) -> None:
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return
        if mid not in self.playlist:
            return
        prev = self.track_meta.get(mid) or {}
        fn = str(file_name or prev.get("file_name") or "").strip()
        dur = round(max(0.0, float(duration_sec or prev.get("duration_sec") or 0.0)), 1)
        if fn or dur > 0:
            self.track_meta[mid] = {
                "file_name": fn,
                "duration_sec": dur,
            }

    def set_playback_mode(self, mode: str, save_now: bool = True) -> str:
        norm = str(mode or "loop-all").strip().lower()
        if norm not in self.VALID_PLAYBACK_MODES:
            norm = "loop-all"
        self.playback_mode = norm
        if save_now:
            self.save()
        return self.playback_mode

    def set_audio_lang(self, lang: str, save_now: bool = True) -> str:
        norm = str(lang or "").strip().lower()
        self.audio_lang = norm
        if save_now:
            self.save()
        return self.audio_lang

    def record_failed_track(self, message_id: int, reason: str, file_name: str = "") -> None:
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return
        prev = self.failed_tracks.get(mid) or {}
        count = int(prev.get("count", 0)) + 1
        self.failed_tracks[mid] = {
            "msg_id": mid,
            "reason": str(reason or "Playback error")[:200],
            "file_name": str(file_name or prev.get("file_name") or ""),
            "failed_at": int(time()),
            "count": count,
        }

    def clear_failed_track(self, message_id: int, save_now: bool = True) -> bool:
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return False
        if mid in self.failed_tracks:
            self.failed_tracks.pop(mid, None)
            if save_now:
                self.save()
            return True
        return False

    def clear_all_failed_tracks(self, save_now: bool = True) -> int:
        cnt = len(self.failed_tracks)
        if cnt:
            self.failed_tracks.clear()
            if save_now:
                self.save()
        return cnt

    def get_failed_tracks(self) -> List[Dict]:
        return sorted(
            self.failed_tracks.values(),
            key=lambda x: int(x.get("failed_at", 0)),
            reverse=True,
        )

    def remove_id(self, message_id: int) -> bool:
        self.failed_tracks.pop(message_id, None)
        self.track_meta.pop(message_id, None)
        if message_id in self.play_next_queue:
            self.play_next_queue = [m for m in self.play_next_queue if m != message_id]
        if message_id in self.playlist:
            idx = self.playlist.index(message_id)
            self.playlist.pop(idx)
            if idx < self.current_index:
                self.current_index -= 1
            if self.playlist:
                self.current_index = max(0, min(self.current_index, len(self.playlist) - 1))
            else:
                self.current_index = 0
            self.save()
            LOGGER.info_debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] Removed message_id={message_id} from playlist",
                chat_id=self.chat_id,
                message_id=message_id,
            )
            return True
        LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] message_id={message_id} not found in playlist.")
        return False
   
    async def prune_dead_ids(self) -> int:
        async with self._lock:
            ids = list(self.playlist)
            if not ids:
                return 0
            alive: set[int] = set()
            try:
                _, client = ClientManager.get_least_loaded()
                for i in range(0, len(ids), 200):
                    msgs = await client.get_messages(self.chat_id, ids[i:i + 200])
                    if not isinstance(msgs, list):
                        msgs = [msgs]
                    alive.update(m.id for m in msgs if m and not getattr(m, "empty", False))
            except Exception:
                LOGGER.error(f"[{format_channel_label(self.chat_id, self.channel_name)}] Prune check failed:\n{format_exc()}")
                return 0

            dead = [mid for mid in ids if mid not in alive]
            if not dead:
                return 0

            dead_set = set(dead)
            cur_id = self.playlist[self.current_index] if 0 <= self.current_index < len(self.playlist) else None
            self.playlist = [mid for mid in self.playlist if mid not in dead_set]
            if cur_id is not None and cur_id in self.playlist:
                self.current_index = self.playlist.index(cur_id)
            else:
                self.current_index = max(0, min(self.current_index, len(self.playlist) - 1)) if self.playlist else 0
            self.save()

            LOGGER.info_debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] Pruned {len(dead)} deleted video(s) from playlist",
                chat_id=self.chat_id,
                removed=len(dead),
            )
            schedule_log_alert(
                ALERT_TITLES["deleted_videos_pruned"],
                [
                    ("Channel", f"{self.channel_name or self.chat_id} ({self.chat_id})"),
                    ("Removed", len(dead)),
                    ("Dead IDs", ", ".join(str(d) for d in dead[:20]) + (" ..." if len(dead) > 20 else "")),
                    ("Playlist Size", len(self.playlist)),
                ],
                level="WARNING",
                key=f"pl_prune:{self.chat_id}",
                cooldown=60.0,
            )
            return len(dead)
    
    def status(self) -> Dict:
        if self._paused:
            state = "paused"
        elif self._scanning:
            state = "scanning"
        elif self.running:
            state = "idle"
        else:
            state = "stopped"

        if self._paused and self._saved_remaining is not None:
            next_scan_in = int(self._saved_remaining)
        elif self._next_scan_at is not None:
            remaining = self._next_scan_at - asyncio.get_event_loop().time()
            next_scan_in = max(0, int(remaining))
        else:
            next_scan_in = None

        return {
            "chat_id": self.chat_id,
            "channel_name": self.channel_name,
            "state": state,
            "playlist_size": len(self.playlist),
            "latest_id": self.latest_id,
            "check_interval": self.check_interval,
            "batch_size": self.batch_size,
            "save_path": self.save_path,
            "next_scan_in": next_scan_in,
        }

    async def _loop(self):
        """Main auto-update loop."""
        try:
            while self.running:
                loop = asyncio.get_event_loop()
                if self._next_scan_at is None:
                    self._next_scan_at = loop.time() + self.check_interval

                while self.running:
                    now = loop.time()
                    remaining = self._next_scan_at - now

                    if remaining <= 0 or self._force_event.is_set():
                        self._force_event.clear()
                        break  # time to scan

                    try:
                        await asyncio.wait_for(
                            self._force_event.wait(),
                            timeout=max(0.0, remaining),
                        )
                        self._force_event.clear()
                        break
                    except asyncio.TimeoutError:
                        break

                await self._pause_event.wait()
                self._next_scan_at = None

                if not self.running:
                    break

                if self._force_update_now or not self._paused:
                    self._force_update_now = False
                    await self.update_playlist()
                    self._scan_count += 1
                    if self._scan_count % 6 == 0:
                        await self.prune_dead_ids()

        except asyncio.CancelledError:
            pass
        finally:
            self._next_scan_at = None
            self._saved_remaining = None
            LOGGER.info_debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] PlaylistManager loop exited",
                chat_id=self.chat_id,
            )

    async def fetch_channel_name(self) -> Optional[str]:
        """Fetch and cache the channel/chat title from Telegram."""
        try:
            _, client = ClientManager.get_least_loaded()
            chat = await client.get_chat(self.chat_id)
            name = chat.title or chat.first_name or str(self.chat_id)
            if self.channel_name is not None and name != self.channel_name:
                # Channel name changed
                LOGGER.info(
                    f"[{format_channel_label(self.chat_id, name)}] Channel name changed: "
                    f"'{self.channel_name}' → '{name}'"
                )
                schedule_log_alert(
                    ALERT_TITLES["channel_name_changed"],
                    [
                        ("Channel", f"{self.chat_id}"),
                        ("Old Name", self.channel_name),
                        ("New Name", name),
                    ],
                    level="INFO",
                    key=f"channel_name_changed:{self.chat_id}",
                    cooldown=120.0,
                )
            self.channel_name = name
            self.last_known_channel_name = name
            LOGGER.debug(f"[{format_channel_label(self.chat_id, self.channel_name)}] Resolved channel name: {name}")
            return name
        except Exception:
            LOGGER.error(f"[{format_channel_label(self.chat_id, self.channel_name)}] Failed to fetch channel name:\n{format_exc()}")
            return None

    def check_channel_name_change(self) -> Optional[str]:
        """
        Check if the channel name has changed from the last known value.
        Returns the new name if changed, otherwise None.
        Does NOT automatically fetch - must be called explicitly.
        """
        if self.channel_name is None or self.last_known_channel_name is None:
            return None
        if self.channel_name != self.last_known_channel_name:
            new_name = self.channel_name
            LOGGER.info(
                f"[{format_channel_label(self.chat_id, new_name)}] Channel name changed: "
                f"'{self.last_known_channel_name}' → '{new_name}'"
            )
            schedule_log_alert(
                ALERT_TITLES["channel_name_changed"],
                [
                    ("Channel", f"{self.chat_id}"),
                    ("Old Name", self.last_known_channel_name),
                    ("New Name", new_name),
                ],
                level="INFO",
                key=f"channel_name_changed:{self.chat_id}",
                cooldown=120.0,
            )
            self.last_known_channel_name = new_name
            return new_name
        return None

    def record_channel_name(self, new_name: str) -> None:
        """Record a channel name change (call after manual verification)."""
        if new_name and new_name != self.last_known_channel_name:
            LOGGER.info(
                f"[{format_channel_label(self.chat_id, new_name)}] Channel name updated to: {new_name}"
            )
            self.channel_name = new_name
            self.last_known_channel_name = new_name

    async def iter_messages(
        self,
        limit: int,
        offset_id: int = 0,
        stop_on_empty_batch: bool = False,
    ) -> AsyncGenerator:
        excluded_workers: set[int] = set()
        temporary_failures = 0
        flood_failures = 0
        while True:
            try:
                cid, client = ClientManager.get_healthy_worker(excluded_workers)
            except RuntimeError:
                cid, client = ClientManager.get_least_loaded()
            ClientManager.add_load(cid)
            LOGGER.debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] Using client {cid} | loads={ClientManager.work_loads}"
            )
            try:
                await USER_FLOOD_LOCKS[f"worker:{cid}"].wait_if_locked()
                async for msg in client.iter_messages(
                    self.chat_id,
                    limit=limit,
                    offset=offset_id,
                    stop_on_empty_batch=stop_on_empty_batch,
                ):
                    yield msg
                break
            except FloodWait as e:
                flood_failures += 1
                LOGGER.warning(f"[{format_channel_label(self.chat_id, self.channel_name)}] FloodWait — retrying after {e.value}s")
                USER_FLOOD_LOCKS[f"worker:{cid}"].set_lock(e.value + 1)
                if e.value >= 10:
                    schedule_log_alert(
                        ALERT_TITLES["telegram_floodwait"],
                        [
                            ("Channel", f"{self.channel_name} ({self.chat_id})" if self.channel_name else self.chat_id),
                            ("Client", f"#{cid}"),
                            ("Wait", f"{e.value}s"),
                        ],
                        level="WARNING",
                        key=f"flood:{self.chat_id}",
                        cooldown=120.0,
                    )
                await USER_FLOOD_LOCKS[f"worker:{cid}"].wait_if_locked()
                if flood_failures >= 3:
                    excluded_workers.add(cid)
                    LOGGER.warning(
                        "[%s] Excluding worker #%s after %d bounded FloodWait retries",
                        format_channel_label(self.chat_id, self.channel_name),
                        cid,
                        flood_failures,
                    )
                    break
                excluded_workers.add(cid)
                continue
            except Exception as exc:
                decision = classify_telegram_exception(exc)
                if decision.kind in (
                    RecoveryKind.AUTH_SESSION,
                    RecoveryKind.PERMANENT_ACCESS,
                    RecoveryKind.PERMANENT_INVALID_REQUEST,
                ):
                    excluded_workers.add(cid)
                    LOGGER.error(
                        "[%s] Permanent Telegram playlist failure: kind=%s exception=%s",
                        format_channel_label(self.chat_id, self.channel_name),
                        decision.kind.value,
                        type(exc).__name__,
                        exc_info=(type(exc), exc, exc.__traceback__),
                    )
                    break
                if decision.retry and temporary_failures < 3:
                    temporary_failures += 1
                    excluded_workers.add(cid)
                    try:
                        next_cid, _ = ClientManager.get_healthy_worker(exclude_worker_ids=[cid])
                        LOGGER.warning(
                            "[%s] Switching playlist worker after %s from #%s to #%s",
                            format_channel_label(self.chat_id, self.channel_name),
                            type(exc).__name__,
                            cid,
                            next_cid,
                        )
                    except RuntimeError:
                        pass
                    await asyncio.sleep(min(0.5 * (2 ** (temporary_failures - 1)), 4.0))
                    continue
                if decision.kind == RecoveryKind.UNKNOWN:
                    LOGGER.error(
                        "[%s] Unknown Telegram playlist error:\n%s",
                        format_channel_label(self.chat_id, self.channel_name),
                        format_exc(),
                    )
                    break
                if decision.kind != RecoveryKind.UNKNOWN:
                    LOGGER.warning(
                        "[%s] Temporary Telegram playlist failure: kind=%s exception=%s",
                        format_channel_label(self.chat_id, self.channel_name),
                        decision.kind.value,
                        type(exc).__name__,
                    )
                break
            finally:
                ClientManager.remove_load(cid)
                LOGGER.debug(
                    f"[{format_channel_label(self.chat_id, self.channel_name)}] Released client {cid} | loads={ClientManager.work_loads}"
                )

    @staticmethod
    def _is_video(msg) -> bool:
        return msg.video or (
            msg.document
            and msg.document.mime_type
            and msg.document.mime_type.startswith("video/")
        )

    async def build(self, emit_alerts: bool = True):
        self._scanning = True
        try:
            temp: List[int] = []
            latest = 0
            last_log = 0
            async for msg in self.iter_messages(
                limit=self.limit,
                offset_id=1,
                stop_on_empty_batch=True,
            ):
                if getattr(msg, "empty", False):
                    continue
                if self._is_video(msg):
                    temp.append(msg.id)
                    self._cache_msg_meta(msg)
                    latest = max(latest, msg.id)
                    if len(temp) - last_log >= 200:
                        last_log = len(temp)
                        LOGGER.info(
                            f"[{format_channel_label(self.chat_id, self.channel_name)}] Scanning playlist... {len(temp)} videos found (latest_id={latest})"
                        )
            self.playlist = sorted(set(temp))
            self.latest_id = latest
            self.save()
            LOGGER.info(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] Playlist build complete — {len(self.playlist)} videos | latest_id={self.latest_id}"
            )
            if emit_alerts:
                schedule_log_alert(
                    ALERT_TITLES["playlist_built"],
                    [
                        ("Channel", f"{self.channel_name or self.chat_id} ({self.chat_id})"),
                        ("Videos", len(self.playlist)),
                        ("Latest ID", self.latest_id),
                    ],
                    level="INFO",
                    key=f"pl_build:{self.chat_id}",
                    cooldown=60.0,
                )
                schedule_log_alert(
                    ALERT_TITLES["playlist_scan_completed"],
                    [
                        ("Channel", f"{self.channel_name or self.chat_id} ({self.chat_id})"),
                        ("New Videos", len(self.playlist)),
                        ("Total Videos", len(self.playlist)),
                        ("Latest ID", self.latest_id),
                    ],
                    level="INFO",
                    key=f"pl_scan:{self.chat_id}",
                    cooldown=60.0,
                )
        finally:
            self._scanning = False

    async def update_playlist(self, emit_alerts: bool = True):
        async with self._lock:
            self._scanning = True
            try:
                previous_name = self.channel_name
                await self.fetch_channel_name()
                if self.channel_name and self.channel_name != previous_name:
                    self.save()

                new_ids: List[int] = []
                start = self.latest_id + 1
                end = start + self.batch_size
                playlist_set = set(self.playlist)
                local_latest = self.latest_id

                async for msg in self.iter_messages(limit=end, offset_id=start):
                    if msg.id <= self.latest_id:
                        break
                    if self._is_video(msg) and msg.id not in playlist_set:
                        new_ids.append(msg.id)
                        playlist_set.add(msg.id)
                        self._cache_msg_meta(msg)
                        local_latest = max(local_latest, msg.id)

                if not new_ids:
                    if emit_alerts:
                        schedule_log_alert(
                            ALERT_TITLES["playlist_scan_completed"],
                            [
                                ("Channel", f"{self.channel_name or self.chat_id} ({self.chat_id})"),
                                ("New Videos", 0),
                                ("Total Videos", len(self.playlist)),
                                ("Latest ID", self.latest_id),
                            ],
                            level="INFO",
                            key=f"pl_scan:{self.chat_id}",
                            cooldown=60.0,
                        )
                    return

                cur_id = (
                    self.playlist[self.current_index]
                    if 0 <= self.current_index < len(self.playlist)
                    else None
                )
                self.playlist.extend(new_ids)
                self.playlist = sorted(set(self.playlist))
                if cur_id is not None and cur_id in self.playlist:
                    self.current_index = self.playlist.index(cur_id)
                self.latest_id = local_latest
                self.save()
                LOGGER.info_debug(
                    f"[{format_channel_label(self.chat_id, self.channel_name)}] {LOG_PLAYLIST_UPDATED} — {len(new_ids)} new video(s) added | latest_id={self.latest_id}",
                    chat_id=self.chat_id,
                    added=len(new_ids),
                    latest_id=self.latest_id,
                )
                if emit_alerts:
                    schedule_log_alert(
                        ALERT_TITLES["playlist_updated"],
                        [
                            ("Channel", f"{self.channel_name or self.chat_id} ({self.chat_id})"),
                            ("New Videos", f"+{len(new_ids)} (total {len(self.playlist)})"),
                            ("Latest ID", self.latest_id),
                        ],
                        level="INFO",
                        key=f"pl_upd:{self.chat_id}",
                        cooldown=60.0,
                    )
            finally:
                self._scanning = False

    def set_elapsed_sec(self, elapsed_sec: float, save_now: bool = False) -> None:
        self.saved_elapsed_sec = round(max(0.0, float(elapsed_sec or 0.0)), 1)
        if save_now:
            self.save()

    async def save_async(self) -> None:
        """Persist playlist JSON off the asyncio event loop."""
        await asyncio.to_thread(self.save)

    def save(self):
        with self._save_lock:
            current_id = (
                self.playlist[self.current_index]
                if 0 <= self.current_index < len(self.playlist)
                else None
            )
            data = {
                "chat_id": self.chat_id,
                "channel_name": self.channel_name,
                "latest_id": self.latest_id,
                "playlist": self.playlist,
                "playback_mode": self.playback_mode,
                "audio_lang": self.audio_lang,
                "video_quality": self.video_quality,
                "category": self.category,
                "sort_order": self.sort_order,
                "play_next_queue": list(self.play_next_queue),
                "schedule": dict(self.schedule),
                "track_meta": {str(k): v for k, v in self.track_meta.items()},
                "failed_tracks": {str(k): v for k, v in self.failed_tracks.items()},
                "player": {
                    "current_index": self.current_index,
                    "current_id": current_id,
                    "elapsed_sec": round(max(0.0, float(getattr(self, "saved_elapsed_sec", 0.0) or 0.0)), 1),
                    "mode": self.playback_mode,
                },
            }
            if get_storage().save_playlist(self.chat_id, data, save_path=self.save_path):
                LOGGER.debug(
                    f"[{format_channel_label(self.chat_id, self.channel_name)}] Playlist saved — {len(self.playlist)} video(s)",
                )

    def load(self) -> bool:
        data = get_storage().load_playlist(self.chat_id, save_path=self.save_path)
        if not data:
            return False
        try:
            if data.get("chat_id") != self.chat_id:
                LOGGER.warning(
                    f"[{format_channel_label(self.chat_id, self.channel_name)}] chat_id mismatch in saved file — rebuilding playlist."
                )
                return False
            self.playlist = sorted(data.get("playlist", []))
            self.latest_id = data.get("latest_id", 0)
            self.channel_name = data.get("channel_name", self.channel_name)
            player_data = data.get("player", {}) or {}
            raw_mode = str(data.get("playback_mode") or player_data.get("mode") or "loop-all").strip().lower()
            self.playback_mode = raw_mode if raw_mode in self.VALID_PLAYBACK_MODES else "loop-all"
            self.audio_lang = str(data.get("audio_lang") or "").strip().lower()
            raw_qual = str(data.get("video_quality") or "auto").strip().lower()
            self.video_quality = raw_qual if raw_qual in self.VALID_VIDEO_QUALITIES else "auto"
            self.category = " ".join(str(data.get("category") or "").replace('"', "'").split())[:48]
            try:
                self.sort_order = max(-9999, min(9999, int(data.get("sort_order") or 0)))
            except (TypeError, ValueError):
                self.sort_order = 0
            pl_set = set(self.playlist)
            raw_q = data.get("play_next_queue") or []
            self.play_next_queue = [int(m) for m in raw_q if isinstance(m, (int, str)) and str(m).lstrip("-").isdigit() and int(m) in pl_set]
            raw_sched = data.get("schedule") or {}
            if isinstance(raw_sched, dict):
                self.set_schedule(
                    bool(raw_sched.get("enabled")),
                    str(raw_sched.get("start_at") or ""),
                    str(raw_sched.get("pause_at") or ""),
                    slots=raw_sched.get("slots") if isinstance(raw_sched.get("slots"), list) else None,
                    save_now=False,
                )
            else:
                self.schedule = {"enabled": False, "start_at": "", "pause_at": "", "slots": []}
            raw_meta = data.get("track_meta") or {}
            loaded_meta: Dict[int, Dict] = {}
            if isinstance(raw_meta, dict):
                for k, v in raw_meta.items():
                    try:
                        mid = int(k)
                    except (TypeError, ValueError):
                        continue
                    if mid in pl_set and isinstance(v, dict):
                        loaded_meta[mid] = {
                            "file_name": str(v.get("file_name") or ""),
                            "duration_sec": round(max(0.0, float(v.get("duration_sec") or 0.0)), 1),
                        }
            self.track_meta = loaded_meta
            raw_failed = data.get("failed_tracks") or {}
            loaded_failed: Dict[int, Dict] = {}
            if isinstance(raw_failed, dict):
                for k, v in raw_failed.items():
                    try:
                        mid = int(k)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(v, dict):
                        loaded_failed[mid] = dict(v, msg_id=mid)
            self.failed_tracks = loaded_failed
            saved_id = player_data.get("current_id")
            if saved_id is not None and saved_id in self.playlist:
                self.current_index = self.playlist.index(saved_id)
                self.saved_elapsed_sec = round(max(0.0, float(player_data.get("elapsed_sec", 0.0) or 0.0)), 1)
            else:
                raw_idx = int(player_data.get("current_index", 0) or 0)
                if self.playlist:
                    self.current_index = max(0, min(raw_idx, len(self.playlist) - 1))
                else:
                    self.current_index = 0
                self.saved_elapsed_sec = 0.0
            LOGGER.debug(
                f"[{format_channel_label(self.chat_id, self.channel_name)}] Playlist loaded — {len(self.playlist)} video(s)",
            )
            return True
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
            LOGGER.error(f"[{format_channel_label(self.chat_id, self.channel_name)}] Failed to load playlist: {e}")
            return False