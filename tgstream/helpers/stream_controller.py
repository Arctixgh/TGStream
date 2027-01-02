import asyncio
import json
import os
from time import monotonic, time
from typing import Dict, Iterable, List, Optional, Set
from pyrogram.errors import MessageIdInvalid

from tgstream.config import Telegram
from tgstream.logger import format_channel_label, get_logger
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.storage import get_storage
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.helpers.byteStreamer import ByteStreamer
from tgstream.helpers.playlist_manager import PlaylistManager
from tgstream.helpers.playlist_player import PlaylistPlayer
from tgstream.helpers.hls_session import HLSStreamSession
from tgstream.helpers.hls_cleaner import VideoSegmentJob
from tgstream.utils.pro import clamp_seek_seconds, format_seek_ts
from tgstream.content import (
    ALERT_CHANNEL_STREAM_PAUSED,
    ALERT_CHANNEL_STREAM_RESUMED,
    ALERT_TITLES,
    LOG_MESSAGES,
)

LOGGER = get_logger("tgstream.controller")


class StreamController:

    def __init__(self, loop, channels_file: str = "playlist/channels.json"):
        self.loop = loop
        self.channels_file = channels_file
        self._env_channels: Set[int] = set()
        self._removed_env: Set[int] = set()

        self.playlist_managers: Dict[int, PlaylistManager] = {}
        self.playlist_players: Dict[int, PlaylistPlayer] = {}
        self.byte_streamers: Dict[int, ByteStreamer] = {}
        self.hls_sessions: Dict[int, HLSStreamSession] = {}

        self.active_jobs: Dict[int, VideoSegmentJob] = {}
        self.prebuffer_jobs: Dict[int, VideoSegmentJob] = {}
        self.runners: Dict[int, asyncio.Task] = {}
        self.states: Dict[int, Dict] = {}

        # client rotation
        self.last_client: Dict[int, int] = {}

        # control flags
        self.skip_flags: Dict[int, bool] = {}
        self.manual_jump: Dict[int, bool] = {}
        self.pending_seek: Dict[int, float] = {}
        self._interrupt_events: Dict[int, asyncio.Event] = {}
        self._buffering_channels: Set[int] = set()
        self._scheduler_task: Optional[asyncio.Task] = None
        self._last_sched_minute: Dict[int, str] = {}
        self._scheduled_skipped: Set[int] = set()
        self._scheduled_paused: Set[int] = set()
        self._scheduled_scanners_paused: Set[int] = set()
        self._scheduled_overrides: Set[int] = set()
        self._manual_idle_wake_alerts: Set[int] = set()

        # auto-pause on viewer inactivity
        self.idle_pause_sec: float = float(getattr(Telegram, "IDLE_PAUSE_SEC", 0) or 0)
        self.last_viewer_at: Dict[int, float] = {}
        self._viewer_events: Dict[int, asyncio.Event] = {}
        self._warmed_up_at: Dict[int, Optional[float]] = {}

        # live viewer & egress analytics (30s active window)
        self._channel_viewers: Dict[int, Dict[str, float]] = {}
        self.channel_peak_viewers: Dict[int, int] = {}
        self.channel_egress_bytes: Dict[int, int] = {}
        self.total_egress_bytes: int = 0

        # worker FloodWait / error cooldowns & failover counter
        self.worker_cooldown_until: Dict[int, float] = {}
        self.worker_failovers: int = 0
        self._digest_task: Optional[asyncio.Task] = None

    def load_channels(self, env_channels: Iterable[int]) -> List[int]:
        """Merge legacy .env CHANNELS with persisted player channel selection."""
        ordered_env = [int(c) for c in env_channels]
        self._env_channels = set(ordered_env)
        saved_channels: List[int] = []
        self._removed_env = set()

        data = get_storage().load_channels(channels_file=self.channels_file)
        if data:
            try:
                saved_channels = [int(c) for c in data.get("channels", [])]
                self._removed_env = {int(c) for c in data.get("removed_env", [])}
            except Exception as e:
                LOGGER.warning(f"Failed parsing persisted channels: {e}")

        merged: List[int] = []
        seen: Set[int] = set()
        for cid in ordered_env:
            if cid not in self._removed_env and cid not in seen:
                merged.append(cid)
                seen.add(cid)
        for cid in saved_channels:
            if cid not in seen:
                merged.append(cid)
                seen.add(cid)
        return merged

    def _save_channels(self) -> None:
        payload = {
            "channels": [int(c) for c in self.playlist_managers.keys()],
            "removed_env": sorted(self._removed_env),
        }
        get_storage().save_channels(payload, channels_file=self.channels_file)

    async def init_channels(self, channels):
        for raw_cid in channels:
            cid = int(raw_cid)
            if cid in self.playlist_managers:
                continue

            manager = PlaylistManager(
                chat_id=cid,
                check_interval=3600,
                limit=5000,
            )
            manager.load()

            player = PlaylistPlayer(manager)

            self.playlist_managers[cid] = manager
            self.playlist_players[cid] = player

            self.states[cid] = {
                "running": False,
                "paused": False,
                "paused_idle": False,
            }

            self.skip_flags[cid] = False
            self.manual_jump[cid] = False
            self._interrupt_events[cid] = asyncio.Event()
            self._viewer_events[cid] = asyncio.Event()

    async def add_channel(self, cid: int, start_now: bool = True) -> None:
        """Register a channel persistently, check bot access, and optionally start streaming."""
        cid = int(cid)
        if cid in self.playlist_managers:
            raise ValueError(f"Channel {cid} already registered")

        await self.init_channels([cid])
        self._removed_env.discard(cid)
        self._save_channels()

        try:
            await ClientManager.check_channels_membership([cid])
        except Exception as e:
            LOGGER.warning(f"[{format_channel_label(cid)}] {LOG_MESSAGES['channel_membership_check_error']}: {e}")
            schedule_log_alert(
                ALERT_TITLES["membership_check_failed"],
                [("Channel", cid), ("Error", str(e)[:140])],
                level="WARNING",
                key=f"membership_check_error:{cid}",
                cooldown=300.0,
            )

        if start_now:
            await self.start(cid)

        schedule_log_alert(
            ALERT_TITLES["channel_added"],
            [
                ("Channel ID", cid),
                ("Auto Start", "Yes" if start_now else "No"),
            ],
            level="INFO",
            key=f"add:{cid}",
            cooldown=10.0,
        )

    async def remove_channel(self, cid: int) -> bool:
        """Stop a channel, unregister all runtime state, and persist removal."""
        cid = int(cid)
        if cid not in self.playlist_managers:
            return False

        pm = self.playlist_managers.get(cid)
        ch_name = getattr(pm, "channel_name", None) or (ClientManager.channel_membership.get(cid) or {}).get("title") or ""

        await self.stop(cid)

        self.playlist_managers.pop(cid, None)
        self.playlist_players.pop(cid, None)
        self.hls_sessions.pop(cid, None)
        self.states.pop(cid, None)
        self.skip_flags.pop(cid, None)
        self.manual_jump.pop(cid, None)
        self._interrupt_events.pop(cid, None)
        self._viewer_events.pop(cid, None)
        self.last_viewer_at.pop(cid, None)
        self._warmed_up_at.pop(cid, None)
        self._scheduled_skipped.discard(cid)
        self._scheduled_paused.discard(cid)
        self._scheduled_scanners_paused.discard(cid)
        self._scheduled_overrides.discard(cid)
        self._manual_idle_wake_alerts.discard(cid)
        self._buffering_channels.discard(cid)
        self.last_client.pop(cid, None)
        self.byte_streamers.pop(cid, None)
        ClientManager.channel_membership.pop(cid, None)

        if cid in self._env_channels:
            self._removed_env.add(cid)
        self._save_channels()
        LOGGER.info(f"[{format_channel_label(cid)}] 🗑 {LOG_MESSAGES['channel_removed']}")
        ch_disp = f"{ch_name} ({cid})" if ch_name and str(ch_name) != str(cid) else cid
        schedule_log_alert(
            ALERT_TITLES["channel_removed"],
            [("Channel", ch_disp)],
            level="INFO",
            key=f"remove:{cid}",
            cooldown=10.0,
        )
        return True

    def _effective_worker_loads(self, worker_ids: list[int]) -> dict[int, int]:
        loads = {w: ClientManager.work_loads.get(w, 0) for w in worker_ids}
        for pool in (self.active_jobs, self.prebuffer_jobs):
            for job in pool.values():
                w_idx = getattr(job, "client_index", None)
                if w_idx in loads:
                    loads[w_idx] += 1
        return loads

    def mark_worker_cooldown(self, worker_id: int, seconds: float, reason: str = "") -> None:
        """Place a worker on cooldown for `seconds` so _get_next_client avoids it."""
        if seconds <= 0:
            return
        until = monotonic() + float(seconds)
        prev = self.worker_cooldown_until.get(worker_id, 0.0)
        if until > prev:
            self.worker_cooldown_until[worker_id] = until
        LOGGER.warning(f"Worker #{worker_id} cooled down for {seconds:.1f}s ({reason or 'rate limit'})")

    def get_worker_cooldown_remaining(self, worker_id: int) -> float:
        """Return remaining cooldown seconds for a worker (0.0 if healthy)."""
        until = self.worker_cooldown_until.get(worker_id, 0.0)
        rem = until - monotonic()
        if rem <= 0:
            self.worker_cooldown_until.pop(worker_id, None)
            return 0.0
        return rem

    def trigger_worker_failover(
        self,
        cid: int,
        bad_worker_id: int,
        cooldown_sec: float = 15.0,
        reason: str = "FloodWait",
    ) -> bool:
        """Cooldown `bad_worker_id` and interrupt active job on `cid` so it resumes on a healthy worker."""
        self.mark_worker_cooldown(bad_worker_id, cooldown_sec, reason=reason)
        job = self.active_jobs.get(cid)
        if not job or getattr(job, "client_index", None) != bad_worker_id:
            return False
        if len(ClientManager.multi_clients) <= 1:
            return False

        self.worker_failovers += 1
        status = self.channel_status.get(cid, {})
        elapsed = float(status.get("elapsed_sec") or 0.0)
        if elapsed > 0:
            self.pending_seek[cid] = elapsed

        try:
            job.stopped = True
            if getattr(job, "proc", None) and job.proc.returncode is None:
                job.proc.kill()
        except Exception:
            pass
        LOGGER.warning(f"[{format_channel_label(cid)}] Worker #{bad_worker_id} failover triggered ({reason})")
        return True

    def _get_next_client(self, cid: int, exclude_worker: Optional[int] = None):
        all_workers = list(ClientManager.multi_clients.keys())
        membership = ClientManager.channel_membership.get(cid)
        if membership and membership.get("ready_workers"):
            ready = [w for w in membership["ready_workers"] if w in ClientManager.multi_clients]
            worker_ids = ready or all_workers
        else:
            worker_ids = all_workers

        if not worker_ids:
            raise RuntimeError("No worker clients available")

        if exclude_worker is not None and len(worker_ids) > 1:
            filtered = [w for w in worker_ids if w != exclude_worker]
            if filtered:
                worker_ids = filtered

        all_loads = self._effective_worker_loads(all_workers)

        healthy = [w for w in worker_ids if self.get_worker_cooldown_remaining(w) <= 0]
        if not healthy and worker_ids != all_workers:
            healthy = [
                w for w in all_workers
                if w != exclude_worker and self.get_worker_cooldown_remaining(w) <= 0
            ]
            if healthy:
                worker_ids = healthy
        elif healthy:
            worker_ids = healthy
        else:
            soonest_w = min(worker_ids, key=lambda w: self.worker_cooldown_until.get(w, 0.0))
            return soonest_w, ClientManager.multi_clients[soonest_w]

        if worker_ids != all_workers:
            ready_min_load = min(all_loads[w] for w in worker_ids)
            healthy_all = [w for w in all_workers if self.get_worker_cooldown_remaining(w) <= 0] or all_workers
            global_min_load = min(all_loads[w] for w in healthy_all)
            if ready_min_load > global_min_load:
                worker_ids = healthy_all

        min_load = min(all_loads[w] for w in worker_ids)
        least_loaded_ids = [w for w in worker_ids if all_loads[w] == min_load]
        chosen, client = ClientManager.get_least_loaded(least_loaded_ids)
        return chosen, client

    async def init_hls(self, cid: int):
        if cid not in self.hls_sessions:
            self.hls_sessions[cid] = HLSStreamSession(cid)

    @staticmethod
    def _schedule_slots(sched: dict | None) -> list[dict]:
        if not sched:
            return []
        raw_slots = sched.get("slots")
        if isinstance(raw_slots, list) and raw_slots:
            return [s for s in raw_slots if isinstance(s, dict)]
        st = str(sched.get("start_at") or "").strip()
        pa = str(sched.get("pause_at") or "").strip()
        if st or pa:
            return [{"start_at": st, "pause_at": pa}]
        return []

    @staticmethod
    def _schedule_windows(sched: dict | None) -> list[tuple[str, str]]:
        if not sched or not sched.get("enabled"):
            return []
        windows = []
        for slot in StreamController._schedule_slots(sched):
            if slot.get("enabled") is False:
                continue
            start_at = str(slot.get("start_at") or "").strip()
            pause_at = str(slot.get("pause_at") or "").strip()
            if start_at and pause_at and start_at != pause_at:
                windows.append((start_at, pause_at))
        return windows

    @staticmethod
    def _is_in_scheduled_window(sched: dict | None, now_hm: str) -> bool:
        for start_at, pause_at in StreamController._schedule_windows(sched):
            if start_at < pause_at:
                if start_at <= now_hm < pause_at:
                    return True
            elif now_hm >= start_at or now_hm < pause_at:
                return True
        return False

    @staticmethod
    def _is_in_scheduled_pause(sched: dict | None, now_hm: str) -> bool:
        windows = StreamController._schedule_windows(sched)
        if not windows:
            return False
        return not StreamController._is_in_scheduled_window(sched, now_hm)

    def is_scheduled_off(self, cid: int, now_hm: Optional[str] = None) -> bool:
        """Return True if channel is in scheduled off-hours or tracked as skipped/paused by the scheduler."""
        if cid in self._scheduled_overrides:
            return False
        pm = self.playlist_managers.get(cid)
        sched = getattr(pm, "schedule", None) if pm else None
        if now_hm is None:
            from datetime import datetime
            from tgstream import timezone as tz
            now_hm = datetime.now(tz).strftime("%H:%M")
        return bool(
            self._is_in_scheduled_pause(sched, now_hm)
            or cid in self._scheduled_skipped
            or cid in self._scheduled_paused
        )

    def _pause_scheduled_scanner(self, cid: int) -> None:
        pm = self.playlist_managers.get(cid)
        if pm and getattr(pm, "running", False) and not getattr(pm, "_paused", False):
            pm.pause()
            self._scheduled_scanners_paused.add(cid)

    def _resume_scheduled_scanner(self, cid: int) -> None:
        pm = self.playlist_managers.get(cid)
        if cid in self._scheduled_scanners_paused:
            self._scheduled_scanners_paused.discard(cid)
            if pm and getattr(pm, "running", False) and getattr(pm, "_paused", False):
                pm.resume()

    async def start(self, cid: Optional[int] = None):
        self._ensure_scheduler_running()
        targets = [cid] if cid is not None else list(self.playlist_managers.keys())
        now_hm = ""
        if targets:
            from datetime import datetime
            from tgstream import timezone as tz
            now_hm = datetime.now(tz).strftime("%H:%M")

        async def _start_one(target_cid: int):
            if target_cid not in self.states:
                LOGGER.warning(f"[{format_channel_label(target_cid)}] Unknown channel")
                schedule_log_alert(
                    ALERT_TITLES["unknown_channel_start"],
                    [("Channel", target_cid)],
                    level="WARNING",
                    key=f"unknown_start:{target_cid}",
                    cooldown=60.0,
                )
                return
            if self.states[target_cid]["running"]:
                return

            if cid is None:
                sched = getattr(self.playlist_managers[target_cid], "schedule", None)
                if self._is_in_scheduled_pause(sched, now_hm):
                    self._scheduled_skipped.add(target_cid)
                    LOGGER.info(
                        f"[{format_channel_label(target_cid)}] ⏰ Skipping auto-start "
                        f"(scheduled off-hours {sched.get('pause_at')}–{sched.get('start_at')})"
                    )
                    return
            else:
                sched = getattr(self.playlist_managers[target_cid], "schedule", None)
                if not self._is_in_scheduled_pause(sched, now_hm):
                    self._scheduled_overrides.discard(target_cid)

            await self.init_hls(target_cid)
            await self.playlist_managers[target_cid].start()
            self._resume_scheduled_scanner(target_cid)

            if cid is not None:
                sched = getattr(self.playlist_managers[target_cid], "schedule", None)
                if self._is_in_scheduled_pause(sched, now_hm):
                    self._scheduled_overrides.add(target_cid)

            self._scheduled_skipped.discard(target_cid)
            self._scheduled_paused.discard(target_cid)
            self._manual_idle_wake_alerts.discard(target_cid)

            self.skip_flags[target_cid] = False
            self.manual_jump[target_cid] = False
            self._interrupt_events[target_cid].clear()
            self._viewer_events.setdefault(target_cid, asyncio.Event()).clear()
            self._warmed_up_at[target_cid] = None

            self.states[target_cid] = {
                "running": True,
                "paused": False,
                "paused_idle": False,
            }
            if target_cid not in self.pending_seek:
                saved_elapsed = float(
                    getattr(self.playlist_managers[target_cid], "saved_elapsed_sec", 0.0) or 0.0
                )
                if saved_elapsed > 0.05:
                    self.pending_seek[target_cid] = saved_elapsed
                    msg_id = self.playlist_players[target_cid].get_current() if target_cid in self.playlist_players else None
                    schedule_log_alert(
                        ALERT_TITLES["stream_resumed_position"],
                        [
                            ("Channel", target_cid),
                            ("Msg ID", msg_id if msg_id is not None else "—"),
                            ("Resume At", format_seek_ts(saved_elapsed)),
                        ],
                        level="INFO",
                        key=f"resume_pos:{target_cid}",
                        cooldown=5.0,
                    )
            running_loop = asyncio.get_running_loop()
            self.runners[target_cid] = running_loop.create_task(self._runner(target_cid))

            LOGGER.info(f"[{format_channel_label(target_cid)}] {LOG_MESSAGES['controller_started']}")

        if len(targets) == 1:
            await _start_one(targets[0])
        elif targets:
            await asyncio.gather(*(_start_one(c) for c in targets))

    def _ensure_scheduler_running(self) -> None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if not self._scheduler_task or self._scheduler_task.done():
            self._scheduler_task = running_loop.create_task(self._scheduler_loop())
        if not self._digest_task or self._digest_task.done():
            self._digest_task = running_loop.create_task(self._digest_loop())

    async def send_analytics_digest(self, manual: bool = False) -> dict:
        """Send a live viewer, egress, and worker stability digest to LOG_CHANNEL."""
        from tgstream.helpers.flood_controller import FloodController
        from tgstream.helpers.hls_cleaner import VideoSegmentJob
        from tgstream.helpers.alerts import send_log_alert

        stats = self.get_viewer_stats()
        egress = stats["egress_bytes"]
        egress_str = f"{int(egress)} B"
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if egress < 1024 or unit == "TB":
                egress_str = f"{egress:.1f} {unit}" if unit != "B" else f"{int(egress)} B"
                break
            egress /= 1024.0

        rows = [
            ("Trigger", "Manual (/admin)" if manual else "Hourly Digest"),
            ("Active Viewers", stats["active_viewers"]),
            ("Peak Viewers", stats["peak_viewers"]),
            ("Total Egress", egress_str),
            ("Workers Ready", len(ClientManager.multi_clients)),
            ("FloodWaits", FloodController.total_flood_waits),
            ("Worker Failovers", self.worker_failovers),
            ("FFmpeg Restarts", VideoSegmentJob.total_ffmpeg_restarts),
        ]
        sent = await send_log_alert(
            "Analytics & Health Digest",
            rows,
            level="INFO",
            key="analytics_digest" if not manual else None,
            cooldown=0.0 if manual else 3300.0,
        )
        return {"sent": bool(sent), **stats, "worker_failovers": self.worker_failovers}

    async def _digest_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(3600.0)
                if Telegram.LOG_CHANNEL:
                    await self.send_analytics_digest(manual=False)
            except asyncio.CancelledError:
                break
            except Exception as e:
                LOGGER.warning(f"Analytics digest loop error: {e}")

    async def _scheduler_loop(self) -> None:
        from datetime import datetime
        from tgstream import timezone as tz
        while True:
            try:
                await asyncio.sleep(25.0)
                now_hm = datetime.now(tz).strftime("%H:%M")
                for cid, pm in list(self.playlist_managers.items()):
                    sched = getattr(pm, "schedule", None) or {}
                    if not sched.get("enabled"):
                        continue
                    if self._last_sched_minute.get(cid) == now_hm:
                        continue
                    ctrl = self.states.get(cid) or {}
                    enabled_slots = [
                        s for s in self._schedule_slots(sched)
                        if s.get("enabled") is not False
                    ]
                    start_match = any(
                        str(s.get("start_at") or "").strip() == now_hm
                        and str(s.get("start_at") or "").strip() != str(s.get("pause_at") or "").strip()
                        for s in enabled_slots
                        if str(s.get("start_at") or "").strip()
                    )
                    pause_match = (
                        not start_match
                        and any(
                            str(s.get("pause_at") or "").strip() == now_hm
                            and str(s.get("start_at") or "").strip() != str(s.get("pause_at") or "").strip()
                            for s in enabled_slots
                            if str(s.get("pause_at") or "").strip()
                        )
                        and self._is_in_scheduled_pause(sched, now_hm)
                    )
                    if start_match:
                        self._last_sched_minute[cid] = now_hm
                        self._scheduled_skipped.discard(cid)
                        self._scheduled_paused.discard(cid)
                        self._scheduled_overrides.discard(cid)
                        if not ctrl.get("running"):
                            await self.start(cid)
                        elif ctrl.get("paused"):
                            self.resume(cid)
                        self._resume_scheduled_scanner(cid)
                        LOGGER.info(f"[{format_channel_label(cid)}] ⏰ Scheduled start/resume triggered ({now_hm})")
                        schedule_log_alert(
                            ALERT_TITLES["scheduled_action"],
                            [("Channel", cid), ("Action", f"Auto-Start at {now_hm}")],
                            level="INFO",
                            key=f"sched_start:{cid}",
                            cooldown=55.0,
                        )
                    elif pause_match:
                        self._last_sched_minute[cid] = now_hm
                        self._pause_scheduled_scanner(cid)
                        if ctrl.get("running") and not ctrl.get("paused"):
                            self.pause(cid)
                            self._scheduled_paused.add(cid)
                            LOGGER.info(f"[{format_channel_label(cid)}] ⏰ Scheduled pause triggered ({now_hm})")
                            schedule_log_alert(
                                ALERT_TITLES["scheduled_action"],
                                [("Channel", cid), ("Action", f"Auto-Pause at {now_hm}")],
                                level="INFO",
                                key=f"sched_pause:{cid}",
                                cooldown=55.0,
                            )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER.warning(f"Scheduler loop error: {e}")

    def _persist_playback_position(self, cid: int, elapsed_sec: Optional[float] = None) -> None:
        pm = self.playlist_managers.get(cid)
        if not pm or not hasattr(pm, "set_elapsed_sec"):
            return
        if elapsed_sec is None:
            try:
                elapsed_sec = float((self.status(cid).get("playback") or {}).get("elapsed_sec") or 0.0)
            except Exception:
                return
        pm.set_elapsed_sec(elapsed_sec, save_now=True)

    async def _stop_channel(self, target_cid: int) -> None:
        self._persist_playback_position(target_cid)
        self._scheduled_skipped.discard(target_cid)
        self._scheduled_paused.discard(target_cid)
        self._scheduled_scanners_paused.discard(target_cid)
        self._scheduled_overrides.discard(target_cid)
        self._manual_idle_wake_alerts.discard(target_cid)
        self.pending_seek.pop(target_cid, None)
        if target_cid in self.states:
            self.states[target_cid]["running"] = False
            self.states[target_cid]["paused"] = False

        self._trigger_skip(target_cid)

        runner = self.runners.pop(target_cid, None)
        if runner:
            if not runner.done():
                runner.cancel()
            try:
                await runner
            except asyncio.CancelledError:
                pass
        else:
            await self._cleanup_jobs(target_cid)
            hls = self.hls_sessions.get(target_cid)
            if hls and hls.running:
                try:
                    await hls.stop()
                except Exception as e:
                    LOGGER.warning(f"[{format_channel_label(target_cid)}] {LOG_MESSAGES['hls_stop_failed']}: {e}")
                    schedule_log_alert(
                        ALERT_TITLES["hls_stop_failed"],
                        [("Channel", target_cid), ("Error", str(e)[:140])],
                        level="ERROR",
                        key=f"hls_stop_error:{target_cid}",
                        cooldown=120.0,
                    )

        if target_cid in self.playlist_managers:
            await self.playlist_managers[target_cid].stop()

        LOGGER.info(f"[{format_channel_label(target_cid)}] ⏹ {LOG_MESSAGES['controller_stopped']}")
    async def stop(self, cid: Optional[int] = None):
        if cid is not None:
            targets = [cid]
        else:
            seen: dict[int, None] = {}
            for mapping in (
                self.runners,
                self.playlist_managers,
                self.hls_sessions,
                self.active_jobs,
                self.prebuffer_jobs,
            ):
                for key in mapping:
                    seen[key] = None
            targets = list(seen.keys())

        if not targets:
            return
        if cid is None and self._scheduler_task and not self._scheduler_task.done():
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except BaseException:
                pass
            self._scheduler_task = None
        if len(targets) == 1:
            await self._stop_channel(targets[0])
        else:
            await asyncio.gather(
                *(self._stop_channel(c) for c in targets),
                return_exceptions=True,
            )

    def pause(self, cid: int):
        self._scheduled_paused.discard(cid)
        self._scheduled_overrides.discard(cid)
        self._persist_playback_position(cid)
        if cid in self.states:
            self.states[cid]["paused"] = True
        hls = self.hls_sessions.get(cid)
        if hls:
            hls.pause()
        LOGGER.info(f"[{format_channel_label(cid)}] ⏸ {LOG_MESSAGES['stream_paused']}")
        schedule_log_alert(
            ALERT_CHANNEL_STREAM_PAUSED,
            [("Channel", cid)],
            level="INFO",
            key=f"pause:{cid}",
            cooldown=15.0,
        )

    def resume(self, cid: int):
        self._resume_scheduled_scanner(cid)
        self._scheduled_paused.discard(cid)
        pm = self.playlist_managers.get(cid)
        sched = getattr(pm, "schedule", None) if pm else None
        from datetime import datetime
        from tgstream import timezone as tz
        now_hm = datetime.now(tz).strftime("%H:%M")
        if self._is_in_scheduled_pause(sched, now_hm):
            self._scheduled_overrides.add(cid)
        else:
            self._scheduled_overrides.discard(cid)
        was_idle = bool(self.states.get(cid, {}).get("paused_idle"))
        if cid in self.states:
            self.states[cid]["paused"] = False
        hls = self.hls_sessions.get(cid)
        if hls:
            hls.resume()
        if was_idle:
            if self.touch_viewer(cid):
                self._manual_idle_wake_alerts.add(cid)
        LOGGER.info(f"[{format_channel_label(cid)}] {LOG_MESSAGES['stream_resumed']}")
        schedule_log_alert(
            ALERT_CHANNEL_STREAM_RESUMED,
            [("Channel", cid)],
            level="INFO",
            key=f"resume:{cid}",
            cooldown=15.0,
        )

    async def restart(self, cid: int):
        was_paused = bool(self.states.get(cid, {}).get("paused"))
        was_sched_paused = cid in self._scheduled_paused
        await self.stop(cid)
        await self.start(cid)
        if was_paused:
            self.pause(cid)
            if was_sched_paused or self.is_scheduled_off(cid):
                self._scheduled_paused.add(cid)
        LOGGER.info(f"[{format_channel_label(cid)}] {LOG_MESSAGES['stream_restarted']}")
        schedule_log_alert(
            ALERT_TITLES["stream_restarted"],
            [("Channel", cid)],
            level="INFO",
            key=f"restart:{cid}",
            cooldown=30.0,
        )

    async def reset(self, cid: int):
        LOGGER.info(f"[{format_channel_label(cid)}] {LOG_MESSAGES['hard_reset_started']}")
        await self.stop(cid)
        await self.playlist_managers[cid].restart()
        await self.start(cid)
        LOGGER.info(f"[{format_channel_label(cid)}] {LOG_MESSAGES['hard_reset_complete']}")
        schedule_log_alert(
            ALERT_TITLES["stream_hard_reset"],
            [("Channel ID", cid)],
            level="INFO",
            key=f"reset:{cid}",
            cooldown=30.0,
        )

    def touch_viewer(self, cid: int, viewer_key: str = "", bytes_sent: int = 0) -> bool:
        """Record viewer activity, egress bytes, and wake an idle-paused channel."""
        now = monotonic()
        if bytes_sent > 0:
            self.channel_egress_bytes[cid] = self.channel_egress_bytes.get(cid, 0) + int(bytes_sent)
            self.total_egress_bytes += int(bytes_sent)
        if viewer_key:
            vmap = self._channel_viewers.setdefault(cid, {})
            vmap[viewer_key] = now
            cutoff = now - 30.0
            for k in [key for key, ts in vmap.items() if ts < cutoff]:
                vmap.pop(k, None)
            active_cnt = len(vmap)
            if active_cnt > self.channel_peak_viewers.get(cid, 0):
                self.channel_peak_viewers[cid] = active_cnt

        pm = self.playlist_managers.get(cid)
        sched = getattr(pm, "schedule", None) if pm else None
        if sched and (cid in self._scheduled_paused or cid in self._scheduled_skipped):
            from datetime import datetime
            from tgstream import timezone as tz

            now_hm = datetime.now(tz).strftime("%H:%M")
            if self._is_in_scheduled_pause(sched, now_hm):
                return False
        self.last_viewer_at[cid] = now
        ev = self._viewer_events.get(cid)
        if ev is not None:
            ev.set()
        return ev is not None

    def get_viewer_stats(self, cid: Optional[int] = None) -> dict:
        """Return active viewers (30s window), peak viewers, and egress bytes."""
        cutoff = monotonic() - 30.0
        if cid is not None:
            vmap = self._channel_viewers.get(cid, {})
            for k in [key for key, ts in vmap.items() if ts < cutoff]:
                vmap.pop(k, None)
            return {
                "active_viewers": len(vmap),
                "peak_viewers": self.channel_peak_viewers.get(cid, 0),
                "egress_bytes": self.channel_egress_bytes.get(cid, 0),
            }
        total_active = 0
        for ch_id, vmap in list(self._channel_viewers.items()):
            for k in [key for key, ts in vmap.items() if ts < cutoff]:
                vmap.pop(k, None)
            total_active += len(vmap)
        return {
            "active_viewers": total_active,
            "peak_viewers": sum(self.channel_peak_viewers.values()),
            "egress_bytes": self.total_egress_bytes,
        }

    def _is_idle(self, cid: int, hls: HLSStreamSession) -> bool:
        idle_sec = float(self.idle_pause_sec or 0.0)
        if idle_sec <= 0:
            return False
        min_warmup = min(3, max(1, int(getattr(hls, "list_size", 10) or 10)))
        if len(hls.window) < min_warmup:
            return False
        warmed_at = self._warmed_up_at.get(cid)
        if warmed_at is None:
            warmed_at = monotonic()
            self._warmed_up_at[cid] = warmed_at
        last_seen = self.last_viewer_at.get(cid, 0.0)
        anchor = max(last_seen, warmed_at)
        return (monotonic() - anchor) > idle_sec

    async def _wait_if_idle(self, cid: int) -> bool:
        """Sleep with zero CPU until a viewer connects or the channel is stopped/interrupted."""
        idle_sec = float(self.idle_pause_sec or 0.0)
        if idle_sec <= 0 or not self.states.get(cid, {}).get("running"):
            return bool(self.states.get(cid, {}).get("running"))

        viewer_event = self._viewer_events.setdefault(cid, asyncio.Event())
        intr_event = self._interrupt_events.setdefault(cid, asyncio.Event())
        viewer_event.clear()

        last_seen = self.last_viewer_at.get(cid, 0.0)
        if last_seen > 0.0 and (monotonic() - last_seen) <= idle_sec:
            return True

        if cid in self.states:
            self.states[cid]["paused_idle"] = True
        LOGGER.info(
            f"[{format_channel_label(cid)}] 💤 {LOG_MESSAGES['idle_pause_sleeping'].format(idle_sec=idle_sec)}"
        )
        schedule_log_alert(
            ALERT_TITLES["idle_pause"],
            [("Channel", cid), ("Timeout", f"{idle_sec:.0f}s without viewers")],
            level="INFO",
            key=f"idle_pause:{cid}",
            cooldown=15.0,
        )
        try:
            while self.states.get(cid, {}).get("running"):
                if intr_event.is_set() or viewer_event.is_set():
                    break
                wait_viewer = asyncio.create_task(viewer_event.wait())
                wait_intr = asyncio.create_task(intr_event.wait())
                _done, pending = await asyncio.wait(
                    [wait_viewer, wait_intr],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    if not p.done():
                        p.cancel()
                    try:
                        await p
                    except BaseException:
                        pass
                if viewer_event.is_set() or intr_event.is_set():
                    break
        finally:
            if cid in self.states:
                self.states[cid]["paused_idle"] = False

        if not self.states.get(cid, {}).get("running"):
            return False

        manual_wake = cid in self._manual_idle_wake_alerts
        self._manual_idle_wake_alerts.discard(cid)
        if manual_wake:
            LOGGER.info(f"[{format_channel_label(cid)}] ▶ {LOG_MESSAGES['stream_resumed']}")
        else:
            LOGGER.info(f"[{format_channel_label(cid)}] ▶ {LOG_MESSAGES['idle_wake_resuming']}")
            schedule_log_alert(
                ALERT_TITLES["idle_wake"],
                [("Channel", cid), ("Status", "Viewer connected; resuming")],
                level="INFO",
                key=f"idle_wake:{cid}",
                cooldown=15.0,
            )
        return True

    def _trigger_skip(self, cid: int):
        self.skip_flags[cid] = True
        ev = self._interrupt_events.get(cid)
        if ev:
            ev.set()
        hls = self.hls_sessions.get(cid)
        if hls:
            hls.interrupt_wait()

    def _player_snap(self, cid: int) -> dict:
        player = self.playlist_players.get(cid)
        st = player.status() if (player and hasattr(player, "status")) else {}
        streamer = self.byte_streamers.get(cid)
        s_info = streamer.get_status() if (streamer and hasattr(streamer, "get_status")) else {}
        return {
            "id": st.get("current_id"),
            "pos": (st.get("current_index", 0) + 1) if st.get("playlist_size") else 0,
            "total": st.get("playlist_size", 0),
            "next_id": st.get("next_id"),
            "file_name": s_info.get("file_name") or "",
        }

    def _known_file_name(self, cid: int, msg_id) -> str:
        if msg_id is None:
            return ""
        for pool in (self.prebuffer_jobs, self.active_jobs):
            job = pool.get(cid)
            if job and getattr(job, "msg_id", None) == msg_id and getattr(job, "file_name", None):
                return str(job.file_name).strip()[:80]
        pm = self.playlist_managers.get(cid)
        if pm and hasattr(pm, "track_meta"):
            meta = pm.track_meta.get(int(msg_id)) if str(msg_id).lstrip("-").isdigit() else None
            if meta and meta.get("file_name"):
                return str(meta["file_name"]).strip()[:80]
        return ""

    def _emit_track_switch_alert(
        self,
        cid: int,
        title: str,
        key_prefix: str,
        prev: dict,
        target_id=None,
        start_at: float = 0.0,
    ) -> None:
        cur = self._player_snap(cid)
        msg_id = target_id if target_id is not None else cur.get("id")
        total = cur.get("total", 0)
        pos = cur.get("pos", 0)
        client_idx = self.last_client.get(cid)
        playing_file = self._known_file_name(cid, msg_id)

        details = [
            ("Channel", cid),
            ("Msg ID", msg_id if msg_id is not None else "—"),
        ]
        if playing_file:
            details.append(("Playing File", playing_file))
        if start_at and start_at > 0:
            details.append(("Start At", format_seek_ts(start_at)))
        details.extend([
            ("Track", f"{pos}/{total}" if total else "—"),
            (
                "Previous",
                f"#{prev['pos']} (Msg {prev['id']})" if prev.get("id") is not None else "—",
            ),
            ("Next Up", cur.get("next_id") if cur.get("next_id") is not None else "—"),
            ("Worker", f"#{client_idx}" if client_idx is not None else "—"),
        ])
        if prev.get("file_name"):
            details.append(("Previous File", str(prev["file_name"])[:80]))

        schedule_log_alert(
            title,
            details,
            level="INFO",
            key=f"{key_prefix}:{cid}",
            cooldown=0.0 if key_prefix in ("next", "prev") else 10.0,
        )

    def skip(self, cid: int):
        self._trigger_skip(cid)
        LOGGER.info(f"[{format_channel_label(cid)}] ⏭ {LOG_MESSAGES['skip_requested']}")

        cur = self._player_snap(cid)
        msg_id = cur.get("id")
        playing_file = self._known_file_name(cid, msg_id)
        client_idx = self.last_client.get(cid)
        details = [
            ("Channel", cid),
            ("Msg ID", msg_id if msg_id is not None else "—"),
        ]
        if playing_file:
            details.append(("Playing File", playing_file))
        details.append(("Worker", f"#{client_idx}" if client_idx is not None else "—"))
        schedule_log_alert(
            ALERT_TITLES["stream_skipped"],
            details,
            level="INFO",
            key=f"skip:{cid}",
            cooldown=2.0,
        )

    def next_video(self, cid: int):
        prev = self._player_snap(cid)
        self.pending_seek.pop(cid, None)
        self.playlist_players[cid].next()
        self._persist_playback_position(cid, elapsed_sec=0.0)
        self.manual_jump[cid] = True
        self._trigger_skip(cid)
        cur = self._player_snap(cid)
        LOGGER.info(f"[{format_channel_label(cid)}] ⏭ {LOG_MESSAGES['next_track']} → {cur['pos']}/{cur['total']} (Msg {cur['id']})")
        self._emit_track_switch_alert(cid, ALERT_TITLES["next_track"], "next", prev)

    def previous_video(self, cid: int):
        prev = self._player_snap(cid)
        self.pending_seek.pop(cid, None)
        self.playlist_players[cid].previous()
        self._persist_playback_position(cid, elapsed_sec=0.0)
        self.manual_jump[cid] = True
        self._trigger_skip(cid)
        cur = self._player_snap(cid)
        LOGGER.info(f"[{format_channel_label(cid)}] ⏮ {LOG_MESSAGES['previous_track']} → {cur['pos']}/{cur['total']} (Msg {cur['id']})")
        self._emit_track_switch_alert(cid, ALERT_TITLES["previous_track"], "prev", prev)

    def push(self, cid: int, msg_id: int):
        return self.playlist_players[cid].set_current_by_id(msg_id)

    def play_now(self, cid: int, msg_id: int, start_at: float = 0.0):
        prev = self._player_snap(cid)
        if self.push(cid, msg_id):
            offset = max(0.0, float(start_at or 0.0))
            if offset > 0.05:
                self.pending_seek[cid] = round(offset, 1)
            else:
                self.pending_seek.pop(cid, None)
            self._persist_playback_position(cid, elapsed_sec=round(offset, 1))
            self.manual_jump[cid] = True
            self._trigger_skip(cid)
            LOGGER.info(
                f"[{format_channel_label(cid)}] Jumped to {msg_id}"
                + (f" at {format_seek_ts(offset)}" if offset > 0.05 else "")
            )
            self._emit_track_switch_alert(
                cid,
                ALERT_TITLES["manual_track_jump"],
                "jump",
                prev,
                target_id=msg_id,
                start_at=offset,
            )
            return True

        LOGGER.warning(f"[{format_channel_label(cid)}] msg_id {msg_id} not found")
        return False

    def seek(
        self,
        cid: int,
        seconds: Optional[float] = None,
        delta: Optional[float] = None,
    ) -> float:
        """Seek the active track for `cid` to an absolute timestamp or relative offset."""
        if cid not in self.playlist_players:
            raise KeyError(f"Channel {cid} not found")

        st = self.status(cid)
        pb = st.get("playback") or {}
        cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
        duration_sec = float(pb.get("duration_sec") or 0.0)

        if delta is not None:
            raw_target = cur_elapsed + float(delta)
        elif seconds is not None:
            raw_target = float(seconds)
        else:
            raise ValueError("Seek requires seconds or delta")

        target = clamp_seek_seconds(raw_target, duration_sec)
        msg_id = self.playlist_players[cid].get_current()

        self.manual_jump[cid] = True
        self.pending_seek[cid] = target
        self._persist_playback_position(cid, elapsed_sec=target)
        self._trigger_skip(cid)

        playing_file = self._known_file_name(cid, msg_id)
        client_idx = self.last_client.get(cid)
        LOGGER.info(
            f"[{format_channel_label(cid)}] ⏩ Seek requested on msg_id={msg_id}: "
            f"{format_seek_ts(cur_elapsed)} → {format_seek_ts(target)}"
        )

        details = [
            ("Channel", cid),
            ("Msg ID", msg_id if msg_id is not None else "—"),
        ]
        if playing_file:
            details.append(("Playing File", playing_file))
        seek_label = format_seek_ts(target)
        if duration_sec > 0:
            seek_label += f" / {format_seek_ts(duration_sec)}"
        details.extend([
            ("Seek To", seek_label),
            ("From", format_seek_ts(cur_elapsed)),
            ("Worker", f"#{client_idx}" if client_idx is not None else "—"),
        ])
        schedule_log_alert(
            ALERT_TITLES["stream_seeked"],
            details,
            level="INFO",
            key=f"seek:{cid}",
            cooldown=2.0,
        )
        return target

    def queue_next(self, cid: int, msg_id: int) -> bool:
        pm = self.playlist_managers.get(cid)
        if not pm or not hasattr(pm, "queue_next"):
            return False
        ok = pm.queue_next(msg_id)
        if ok:
            LOGGER.info(f"[{format_channel_label(cid)}] ⏭ Queued Msg {msg_id} to play next")
            schedule_log_alert(
                ALERT_TITLES["track_queued_next"],
                [("Channel", cid), ("Msg ID", msg_id)],
                level="INFO",
                key=f"qnext:{cid}:{msg_id}",
                cooldown=5.0,
            )
        return ok

    def unqueue_next(self, cid: int, msg_id: int) -> bool:
        pm = self.playlist_managers.get(cid)
        if not pm or not hasattr(pm, "unqueue_next"):
            return False
        removed = pm.unqueue_next(msg_id)
        if removed:
            LOGGER.info(f"[{format_channel_label(cid)}] ↩ Removed Msg {msg_id} from Play Next Queue")
        return removed

    def clear_play_next_queue(self, cid: int) -> int:
        pm = self.playlist_managers.get(cid)
        if not pm or not hasattr(pm, "clear_play_next_queue"):
            return 0
        cnt = pm.clear_play_next_queue()
        if cnt:
            LOGGER.info(f"[{format_channel_label(cid)}] 🧹 Cleared {cnt} track(s) from Play Next Queue")
            schedule_log_alert(
                ALERT_TITLES["track_queue_cleared"],
                [("Channel", cid), ("Cleared", cnt)],
                level="INFO",
                key=f"qclear:{cid}",
                cooldown=5.0,
            )
        return cnt

    async def apply_schedule_update(self, cid: int) -> None:
        """Sync channel state immediately when a schedule is saved (pause in off-hours, or start/resume in active hours)."""
        pm = self.playlist_managers.get(cid)
        if not pm:
            return
        from datetime import datetime
        from tgstream import timezone as tz
        now_hm = datetime.now(tz).strftime("%H:%M")
        in_pause = self._is_in_scheduled_pause(getattr(pm, "schedule", None), now_hm)
        ctrl = self.states.get(cid) or {}
        if in_pause:
            self._scheduled_overrides.discard(cid)
            self._pause_scheduled_scanner(cid)
            if ctrl.get("running") and not ctrl.get("paused"):
                self.pause(cid)
                self._scheduled_paused.add(cid)
            elif not ctrl.get("running"):
                self._scheduled_skipped.add(cid)
            return
        if not ctrl.get("running") and cid in self._scheduled_skipped:
            self._scheduled_skipped.discard(cid)
            await self.start(cid)
        elif ctrl.get("running") and ctrl.get("paused") and cid in self._scheduled_paused:
            self._scheduled_paused.discard(cid)
            self.resume(cid)
        self._resume_scheduled_scanner(cid)

    def set_video_quality(self, cid: int, quality: str) -> str:
        pm = self.playlist_managers.get(cid)
        if not pm or not hasattr(pm, "set_video_quality"):
            return "auto"
        q = pm.set_video_quality(quality)
        LOGGER.info(f"[{format_channel_label(cid)}] Video quality preset set to {q}")
        schedule_log_alert(
            ALERT_TITLES["video_quality_changed"],
            [("Channel", cid), ("Quality", q)],
            level="INFO",
            key=f"qual_chg:{cid}",
            cooldown=5.0,
        )
        return q

    def set_schedule(self, cid: int, enabled: bool, start_at: str = "", pause_at: str = "", slots: Optional[list] = None) -> dict:
        pm = self.playlist_managers.get(cid)
        if not pm or not hasattr(pm, "set_schedule"):
            return {"enabled": False, "start_at": "", "pause_at": "", "slots": []}
        sched = pm.set_schedule(enabled, start_at, pause_at, slots=slots)
        self._ensure_scheduler_running()
        LOGGER.info(f"[{format_channel_label(cid)}] Schedule updated: {sched}")
        schedule_log_alert(
            ALERT_TITLES["schedule_updated"],
            [("Channel", cid), ("Enabled", str(sched["enabled"])), ("Start", sched["start_at"] or "—"), ("Pause", sched["pause_at"] or "—")],
            level="INFO",
            key=f"sched_upd:{cid}",
            cooldown=5.0,
        )
        return sched

    def set_playback_mode(self, cid: int, mode: str) -> str:
        player = self.playlist_players.get(cid)
        if not player:
            return "loop-all"
        new_mode = player.set_mode(mode)
        LOGGER.info(f"[{format_channel_label(cid)}] Playback mode set to {new_mode}")
        schedule_log_alert(
            ALERT_TITLES["playback_mode_changed"],
            [("Channel", cid), ("Mode", new_mode)],
            level="INFO",
            key=f"mode_chg:{cid}",
            cooldown=5.0,
        )
        return new_mode

    def set_audio_lang(self, cid: int, lang: str) -> str:
        pm = self.playlist_managers.get(cid)
        if not pm:
            return ""
        new_lang = pm.set_audio_lang(lang)
        LOGGER.info(f"[{format_channel_label(cid)}] Preferred audio set to {new_lang or 'multi-audio'}")
        schedule_log_alert(
            ALERT_TITLES["audio_preference_changed"],
            [("Channel", cid), ("Audio", new_lang or "multi-audio")],
            level="INFO",
            key=f"audio_chg:{cid}",
            cooldown=5.0,
        )
        return new_lang

    def status(self, cid: int):
        ctrl = self.states.get(cid)
        player = self.playlist_players[cid]
        current_msg_id = player.get_current()
        active = self.active_jobs.get(cid)
        prebuffer = self.prebuffer_jobs.get(cid)
        current_job = next(
            (
                job
                for job in (active, prebuffer)
                if job
                and current_msg_id is not None
                and str(job.msg_id) == str(current_msg_id)
            ),
            None,
        )
        streamer = (
            current_job.streamer
            if current_job
            else self.byte_streamers.get(cid)
        )
        stream = streamer.get_status() if streamer else {}
        pm = self.playlist_managers[cid]
        if not stream and ctrl and ctrl.get("paused_idle") and current_msg_id is not None:
            meta = (
                pm.track_meta.get(int(current_msg_id))
                if hasattr(pm, "track_meta") and str(current_msg_id).lstrip("-").isdigit()
                else None
            ) or {}
            fname = self._known_file_name(cid, current_msg_id) or meta.get("file_name") or "Sleeping…"
            stream = {
                "running": False,
                "msg_id": current_msg_id,
                "file_name": fname,
                "duration": float(meta.get("duration_sec") or 0.0),
                "file_size": int(meta.get("file_size") or 0),
                "bytes_sent": 0,
                "speed": 0,
                "progress": 0.0,
            }
        hls = self.hls_sessions.get(cid)

        start_offset = float(getattr(current_job, "start_offset_sec", 0.0) or 0.0)
        if current_job is None and cid in self.pending_seek:
            start_offset = float(self.pending_seek.get(cid) or 0.0)
        duration_sec = float(stream.get("duration") or 0.0)
        if duration_sec <= 0 and current_job is not None:
            from tgstream.helpers.seek_preview import _METADATA_CACHE
            cache_key = getattr(getattr(current_job, "file_id", None), "unique_id", None)
            cached = _METADATA_CACHE.get(cache_key) if cache_key else None
            if cached and float(cached.get("duration") or 0.0) > 0:
                duration_sec = float(cached["duration"])
                stream = dict(stream)
                stream["duration"] = duration_sec
        current_job_is_active = current_job is not None and current_job is active
        published_sec = (
            float(hls.current_job_published_sec)
            if hls and hls.running and current_job_is_active
            else 0.0
        )
        elapsed_sec = start_offset + published_sec
        if duration_sec > 0:
            elapsed_sec = min(elapsed_sec, duration_sec)
            remaining_sec: Optional[float] = max(0.0, duration_sec - elapsed_sec)
            if start_offset > 0:
                stream = dict(stream)
                stream["progress"] = round(min((elapsed_sec / duration_sec) * 100.0, 100.0), 2)
        else:
            remaining_sec = None

        is_running = bool(ctrl and ctrl.get("running"))
        is_paused = bool(ctrl and (ctrl.get("paused") or ctrl.get("paused_idle")))
        ends_at_ts = (
            int(time() + remaining_sec)
            if (is_running and not is_paused and remaining_sec is not None)
            else None
        )

        upcoming_ids = player.peek_upcoming(4) if hasattr(player, "peek_upcoming") else []
        upcoming = []
        running_eta = ends_at_ts
        for uid in upcoming_ids:
            fname = self._known_file_name(cid, uid)
            u_dur = 0.0
            if prebuffer and str(prebuffer.msg_id) == str(uid):
                u_dur = float(getattr(prebuffer, "duration", 0.0) or 0.0)
            elif hasattr(pm, "track_meta"):
                u_meta = pm.track_meta.get(int(uid)) or {}
                u_dur = float(u_meta.get("duration_sec") or 0.0)
            upcoming.append({
                "msg_id": uid,
                "file_name": fname or f"Msg {uid}",
                "duration_sec": round(u_dur, 1) if u_dur > 0 else None,
                "est_start_ts": running_eta,
            })
            if running_eta is not None and u_dur > 0:
                running_eta = int(running_eta + u_dur)
            else:
                running_eta = None

        return {
            "controller": ctrl,
            "stream": stream,
            "playback": {
                "duration_sec": round(duration_sec, 1),
                "elapsed_sec": round(elapsed_sec, 1),
                "start_offset_sec": round(start_offset, 1),
                "remaining_sec": round(remaining_sec, 1) if remaining_sec is not None else None,
                "ends_at_ts": ends_at_ts,
            },
            "playlist": pm.status(),
            "player": player.status(),
            "playback_mode": player.mode if hasattr(player, "mode") else "loop-all",
            "audio_lang": getattr(pm, "audio_lang", "") or "",
            "video_quality": getattr(pm, "video_quality", "auto") or "auto",
            "play_next_queue": list(getattr(pm, "play_next_queue", []) or []),
            "schedule": dict(getattr(pm, "schedule", {}) or {"enabled": False, "start_at": "", "pause_at": ""}),
            "failed_count": len(getattr(pm, "failed_tracks", {}) or {}),
            "upcoming": upcoming,
            "media_streams": {
                "video": dict(getattr(current_job, "video_info", {}) or {}),
                "audio": list(getattr(current_job, "audio_streams", []) or []),
            } if current_job else {"video": {}, "audio": []},
        }

    async def start_hls(self, cid: int):
        await self.init_hls(cid)
        await self.hls_sessions[cid].start()

    async def stop_hls(self, cid: int):
        hls = self.hls_sessions.get(cid)
        if hls:
            await hls.stop()

    async def restart_hls(self, cid: int):
        hls = self.hls_sessions.get(cid)
        if hls:
            await hls.stop()
            await asyncio.sleep(1)
            await hls.start()

    async def refresh_hls(self, cid: int):
        await self.restart_hls(cid)

    def hls_status(self, cid: int):
        hls = self.hls_sessions.get(cid)
        if not hls:
            return {}
        return {
            "running": hls.running,
            "playlist": hls.playlist_path,
            "output_dir": hls.output_dir,
        }

    async def _cleanup_jobs(self, cid: int):
        self.byte_streamers.pop(cid, None)

        active = self.active_jobs.pop(cid, None)
        if active:
            try:
                await active.stop()
            except Exception as e:
                LOGGER.warning(f"[{format_channel_label(cid)}] Active job stop error: {e}")

        pre = self.prebuffer_jobs.pop(cid, None)
        if pre:
            try:
                await pre.stop()
            except Exception as e:
                LOGGER.warning(f"[{format_channel_label(cid)}] Prebuffer job stop error: {e}")

    async def _prepare_job(self, cid: int, msg_id: int, seek_sec: float = 0.0) -> VideoSegmentJob:
        previous_worker = self.last_client.get(cid)
        client_index, client = self._get_next_client(cid)
        # Worker Switched alert intentionally disabled.
        pm = self.playlist_managers.get(cid)
        audio_lang = getattr(pm, "audio_lang", "") if pm else ""
        video_quality = getattr(pm, "video_quality", "auto") if pm else "auto"
        job = VideoSegmentJob(
            cid=cid,
            msg_id=msg_id,
            client=client,
            client_index=client_index,
            start_offset_sec=max(0.0, float(seek_sec or 0.0)),
            audio_lang=audio_lang,
            video_quality=video_quality,
        )
        try:
            await job.prepare()
            if pm and hasattr(pm, "cache_track_meta"):
                pm.cache_track_meta(msg_id, job.file_name, job.duration)
            return job
        except Exception as e:
            await job.stop()
            if previous_worker is not None:
                schedule_log_alert(
                    ALERT_TITLES["worker_lost"],
                    [
                        ("Channel", cid),
                        ("Msg ID", msg_id),
                        ("Worker", f"#{client_index}"),
                        ("Reason", str(e)[:140]),
                    ],
                    level="ERROR",
                    key=f"worker_lost:{cid}:{client_index}",
                    cooldown=120.0,
                )
            raise

    async def _runner(self, cid: int):
        await asyncio.sleep(1.0)
        player = self.playlist_players[cid]
        hls = self.hls_sessions[cid]
        await hls.start()

        prebuffer_task: Optional[asyncio.Task] = None
        first_video_of_session = True
        consecutive_failures = 0

        def _record_failure(failed_msg_id: int, reason: str = "Playback error") -> None:
            nonlocal consecutive_failures
            consecutive_failures += 1
            pm = self.playlist_managers.get(cid)
            if pm and hasattr(pm, "record_failed_track") and failed_msg_id in pm.playlist:
                pm.record_failed_track(
                    failed_msg_id,
                    reason=reason,
                    file_name=self._known_file_name(cid, failed_msg_id),
                )
                try:
                    pm.save()
                except Exception:
                    pass
            if consecutive_failures >= 3:
                schedule_log_alert(
                    ALERT_TITLES["consecutive_failures"],
                    [
                        ("Channel", cid),
                        ("Streak", f"{consecutive_failures} failed tracks in a row"),
                        ("Last Msg ID", failed_msg_id),
                    ],
                    level="CRITICAL",
                    key=f"consec_fail:{cid}",
                    cooldown=300.0,
                )

        async def _cancel_prebuffer_task():
            nonlocal prebuffer_task
            if prebuffer_task:
                if not prebuffer_task.done():
                    prebuffer_task.cancel()
                try:
                    await prebuffer_task
                except BaseException:
                    pass
                prebuffer_task = None

        async def _start_prebuffer(next_msg_id: int):
            try:
                job = await self._prepare_job(cid, next_msg_id)
                self.prebuffer_jobs[cid] = job
                LOGGER.debug(f"[{format_channel_label(cid)}] Pre-buffering next msg_id={next_msg_id}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOGGER.warning(f"[{format_channel_label(cid)}] {LOG_MESSAGES['prebuffer_failed']} for msg_id={next_msg_id}: {e}")
                schedule_log_alert(
                    ALERT_TITLES["prebuffer_failed"],
                    [("Channel", cid), ("Msg ID", next_msg_id), ("Error", str(e)[:140])],
                    level="WARNING",
                    key=f"prebuffer_fail:{cid}:{next_msg_id}",
                    cooldown=120.0,
                )

        try:
            while self.states[cid]["running"]:
                if self.states[cid]["paused"]:
                    await asyncio.sleep(0.3)
                    continue

                msg_id = player.get_current()
                if not msg_id:
                    await asyncio.sleep(2)
                    continue

                self.skip_flags[cid] = False
                self._interrupt_events[cid].clear()

                # Wait for any in-flight pre-buffer task to finish preparing metadata
                if prebuffer_task:
                    try:
                        await prebuffer_task
                    except BaseException:
                        pass
                    prebuffer_task = None

                seek_sec = float(self.pending_seek.pop(cid, 0.0) or 0.0)
                current_job = self.prebuffer_jobs.pop(cid, None)
                if current_job and (
                    current_job.msg_id != msg_id
                    or current_job.stopped
                    or abs(float(getattr(current_job, "start_offset_sec", 0.0) or 0.0) - seek_sec) > 0.5
                ):
                    await current_job.stop()
                    current_job = None                    
                    
                if current_job is None:
                    try:
                        current_job = await self._prepare_job(cid, msg_id, seek_sec=seek_sec)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        LOGGER.warning(f"[{format_channel_label(cid)}] Invalid/unreadable message {msg_id}: {e}")
                        schedule_log_alert(
                            ALERT_TITLES["unreadable_video_skipped"],
                            [
                                ("Channel", cid),
                                ("Msg ID", msg_id),
                                ("Error", str(e)[:120]),
                            ],
                            level="WARNING",
                            key=f"prepare:{cid}",
                            cooldown=120.0,
                        )
                        removed = False
                        if isinstance(e, MessageIdInvalid) or "MESSAGE_ID_INVALID" in str(e):
                            removed = self.playlist_managers[cid].remove_id(msg_id)
                            if removed:
                                schedule_log_alert(
                                    ALERT_TITLES["deleted_video_removed"],
                                    [
                                        ("Channel", cid),
                                        ("Msg ID", msg_id),
                                        ("Source", "Playback hit unreadable message"),
                                    ],
                                    level="WARNING",
                                    key=f"pl_dead_play:{cid}",
                                    cooldown=30.0,
                                )
                        if not removed:
                            player.next()
                        _record_failure(msg_id, reason=str(e))
                        await asyncio.sleep(1.0)
                        continue
                else:
                    current_job.reset_stats_clock()

                self.active_jobs[cid] = current_job
                self.byte_streamers[cid] = current_job.streamer
                self.last_client[cid] = current_job.client_index

                # Immediately begin pre-buffering the next video in background
                next_msg_id = player.peek_next()
                if next_msg_id:
                    prebuffer_task = asyncio.create_task(_start_prebuffer(next_msg_id))

                LOGGER.info_debug(
                    f"[{format_channel_label(cid)}] Streaming msg_id={msg_id}: {current_job.file_name} via client {current_job.client_index}"
                )

                is_first_segment_of_video = True
                skipped = False
                idle_aborted = False
                had_error = False
                last_saved_at = time()

                try:
                    while self.states[cid]["running"]:
                        if self.skip_flags[cid] or self._interrupt_events[cid].is_set():
                            skipped = True
                            break

                        if self._is_idle(cid, hls):
                            idle_aborted = True
                            start_off = float(getattr(current_job, "start_offset_sec", 0.0) or 0.0)
                            pub_sec = float(getattr(hls, "current_job_published_sec", 0.0) or 0.0)
                            resume_sec = round(start_off + pub_sec, 1)
                            dur_sec = float(getattr(current_job, "duration", 0.0) or 0.0)
                            if dur_sec > 0:
                                resume_sec = min(resume_sec, dur_sec)
                            self.pending_seek[cid] = resume_sec
                            self._persist_playback_position(cid, elapsed_sec=resume_sec)
                            break

                        seg_task = asyncio.create_task(current_job.next_segment())
                        intr_task = asyncio.create_task(self._interrupt_events[cid].wait())

                        done = set()
                        pending = set()
                        stalled = False
                        while self.states[cid]["running"]:
                            done, pending = await asyncio.wait(
                                [seg_task, intr_task],
                                timeout=60.0,
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if done:
                                break
                            if self.states[cid]["paused"]:
                                continue
                            LOGGER.warning(
                                f"[{format_channel_label(cid)}] {LOG_MESSAGES['segment_stall']} on msg_id={msg_id} "
                                f"(bytes_fed={current_job._bytes_fed}, stderr={current_job.last_stderr() or 'none'}); advancing"
                            )
                            self._buffering_channels.add(cid)
                            schedule_log_alert(
                                ALERT_TITLES["stream_buffering"],
                                [
                                    ("Channel", cid),
                                    ("Msg ID", msg_id),
                                    ("Client", f"#{current_job.client_index}"),
                                    ("Wait", "60s"),
                                    ("Status", "Waiting for FFmpeg segments"),
                                ],
                                level="WARNING",
                                key=f"buffer:{cid}",
                                cooldown=120.0,
                            )
                            schedule_log_alert(
                                ALERT_TITLES["stream_timeout"],
                                [
                                    ("Channel", cid),
                                    ("Msg ID", msg_id),
                                    ("Client", f"#{current_job.client_index}"),
                                    ("Bytes Fed", current_job._bytes_fed),
                                    ("FFmpeg", (current_job.last_stderr() or "none")[:120]),
                                ],
                                level="ERROR",
                                key=f"stall:{cid}",
                                cooldown=120.0,
                            )
                            stalled = True
                            break

                        for p in (pending if done else (seg_task, intr_task)):
                            if not p.done():
                                p.cancel()
                            try:
                                await p
                            except BaseException:
                                pass

                        if stalled:
                            had_error = True
                            break

                        if (
                            self._interrupt_events[cid].is_set()
                            or self.skip_flags[cid]
                            or not self.states[cid]["running"]
                        ):
                            skipped = True
                            break

                        seg = seg_task.result()
                        if seg is None:
                            # End of current video -> seamless transition to pre-buffered next video
                            break

                        discontinuity = is_first_segment_of_video and not first_video_of_session
                        published = await hls.publish_segment(
                            src_path=seg.path,
                            duration=seg.duration,
                            discontinuity=discontinuity,
                            job_id=seg.job_id,
                        )
                        if not published:
                            skipped = True
                            break
                        if cid in self._buffering_channels:
                            self._buffering_channels.discard(cid)
                            schedule_log_alert(
                                ALERT_TITLES["stream_recovered"],
                                [
                                    ("Channel", cid),
                                    ("Msg ID", msg_id),
                                    ("Client", f"#{current_job.client_index}"),
                                    ("Status", "Streaming resumed"),
                                ],
                                level="INFO",
                                key=f"buffer_recovered:{cid}",
                                cooldown=30.0,
                            )

                        is_first_segment_of_video = False
                        first_video_of_session = False
                        consecutive_failures = 0
                        now_ts = time()
                        if now_ts - last_saved_at >= 10.0:
                            last_saved_at = now_ts
                            pm = self.playlist_managers.get(cid)
                            if pm and hasattr(pm, "set_elapsed_sec"):
                                elapsed_val = float((self.status(cid).get("playback") or {}).get("elapsed_sec") or 0.0)
                                pm.set_elapsed_sec(elapsed_val, save_now=False)
                                if hasattr(pm, "save_async"):
                                    await pm.save_async()
                                else:
                                    pm.save()

                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    had_error = True
                    LOGGER.error(f"[{format_channel_label(cid)}] ❌ {LOG_MESSAGES['stream_error']} on msg_id={msg_id}: {e}")
                    schedule_log_alert(
                        ALERT_TITLES["stream_error"],
                        [
                            ("Channel", cid),
                            ("Msg ID", msg_id),
                            ("Client", f"#{current_job.client_index}"),
                            ("Error", str(e)[:140]),
                        ],
                        level="ERROR",
                        key=f"stream_err:{cid}",
                        cooldown=120.0,
                    )
                finally:
                    self.active_jobs.pop(cid, None)
                    if self.byte_streamers.get(cid) is current_job.streamer:
                        self.byte_streamers.pop(cid, None)
                    await current_job.stop()

                if had_error:
                    _record_failure(msg_id, reason="Stream error during playback")
                elif not skipped and not idle_aborted:
                    pm = self.playlist_managers.get(cid)
                    if pm and hasattr(pm, "clear_failed_track"):
                        pm.clear_failed_track(msg_id, save_now=False)

                if idle_aborted:
                    await _cancel_prebuffer_task()
                    pre_job = self.prebuffer_jobs.pop(cid, None)
                    if pre_job:
                        await pre_job.stop()
                    hls.prepare_after_skip()
                    woke = await self._wait_if_idle(cid)
                    self._warmed_up_at[cid] = None
                    if not woke:
                        break
                    if self.skip_flags[cid] and not self.manual_jump[cid]:
                        player.next()
                        self.pending_seek.pop(cid, None)
                        self._persist_playback_position(cid, elapsed_sec=0.0)
                    self.manual_jump[cid] = False
                    continue

                if skipped:
                    LOGGER.info(f"[{format_channel_label(cid)}] ⏭ {LOG_MESSAGES['video_interrupted']}")
                    self.skip_flags[cid] = False
                    self._interrupt_events[cid].clear()
                    hls.prepare_after_skip()

                if not self.states[cid]["running"]:
                    break

                if self.manual_jump[cid]:
                    self.manual_jump[cid] = False
                elif getattr(player, "mode", "loop-all") == "stop-after-current" and not skipped:
                    player.set_mode("loop-all")
                    player.next()
                    self.states[cid]["running"] = False
                    self.states[cid]["paused"] = False
                    self._persist_playback_position(cid, elapsed_sec=0.0)
                    LOGGER.info(f"[{format_channel_label(cid)}] ⏹ {LOG_MESSAGES['stopped_after_current']}")
                    schedule_log_alert(
                        ALERT_TITLES["stream_stopped_after_current"],
                        [("Channel", cid), ("Msg ID", msg_id)],
                        level="INFO",
                        key=f"stop_after:{cid}",
                        cooldown=10.0,
                    )
                    break
                else:
                    player.next()
                    self._persist_playback_position(cid, elapsed_sec=0.0)

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.error(f"[{format_channel_label(cid)}] {LOG_MESSAGES['runner_crashed']}: {exc}")
            schedule_log_alert(
                ALERT_TITLES["runner_crashed"],
                [("Channel", cid), ("Error", str(exc)[:140])],
                level="CRITICAL",
                key=f"runner_crash:{cid}",
                cooldown=60.0,
            )
        finally:
            self.runners.pop(cid, None)
            await _cancel_prebuffer_task()
            await self._cleanup_jobs(cid)
            await hls.stop()
