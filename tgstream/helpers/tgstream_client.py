from __future__ import annotations

import asyncio
import glob
import os
import sqlite3
from asyncio import gather, sleep
from collections import defaultdict
from threading import Lock
from time import time
from typing import AsyncGenerator, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Union

from pyrogram import Client, enums, types
from pyrogram.errors import (
    AccessTokenExpired,
    AuthKeyUnregistered,
    ChannelInvalid,
    ChannelPrivate,
    ChatAdminRequired,
    FloodWait,
    PeerIdInvalid,
    SessionRevoked,
    UserDeactivated,
    UserDeactivatedBan,
    UserNotParticipant,
)

from tgstream.config import Telegram
from tgstream.logger import format_channel_label, get_logger
from tgstream.content import ALERT_TITLES
from tgstream.helpers.telegram_recovery import (
    RecoveryKind,
    classify_telegram_exception,
)

LOGGER = get_logger("tgstream.client")


class FloodController:
    total_flood_waits: int = 0

    def __init__(self):
        self.locked_until = 0.0

    async def wait_if_locked(self):
        now = time()
        wait_time = self.locked_until - now
        if wait_time > 0:
            LOGGER.warning(f"User/worker rate limit active; pausing for {wait_time:.1f}s")
            await sleep(wait_time)

    def set_lock(self, wait_seconds: float):
        FloodController.total_flood_waits += 1
        unlock_time = time() + max(0.0, float(wait_seconds))
        self.locked_until = max(self.locked_until, unlock_time)


USER_FLOOD_LOCKS = defaultdict(FloodController)


def _is_tg_conn_error(exc: Exception) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in (
        "session is stopped",
        "connection closed",
        "connection reset",
        "desynchronised",
        "desynchronized",
        "request timed out",
        "broken pipe",
        "not connected",
        "client has not been started",
    ))


_BASE_KWARGS: Dict = dict(
    parse_mode=enums.ParseMode.HTML,
    workers=Telegram.WORKERS,
    sleep_threshold=Telegram.SLEEP_THRESHOLD,
    max_concurrent_transmissions=Telegram.MAX_CONCURRENT_TRANSMISSIONS,
)


class LiveTgClient(Client):
    async def iter_messages(
        self,
        chat_id: Union[int, str],
        limit: int,
        offset: int = 0,
        stop_on_empty_batch: bool = False,
    ) -> AsyncGenerator[types.Message, None]:
        current = offset
        saw_any = False
        while current < limit:
            chunk = min(200, limit - current)
            ids = list(range(current, current + chunk))
            messages = await self.get_messages(chat_id, ids, replies=0)

            non_empty = 0
            for msg in messages:
                if msg:
                    if not getattr(msg, "empty", False):
                        non_empty += 1
                        saw_any = True
                    yield msg

            if stop_on_empty_batch and saw_any and non_empty == 0:
                break

            current += chunk


class TokenParser:
    @staticmethod
    def parse_from_config() -> Dict[int, str]:
        tokens: Dict[int, str] = {}

        for key, value in vars(Telegram).items():
            if key.startswith("MULTI_TOKEN") and value:
                try:
                    index = int(key.removeprefix("MULTI_TOKEN"))
                    tokens[index] = value
                except ValueError:
                    LOGGER.info_debug("Skipping invalid token key", key=key)

        return dict(sorted(tokens.items()))


class ClientManager:
    SESSION_DIR: str = "session"
    bot: Optional[Client] = None
    user: Optional[Client] = None
    helper: Optional[LiveTgClient] = None

    multi_clients: Dict[int, LiveTgClient] = {}
    work_loads: Dict[int, int] = {}
    client_dc_map: Dict[int, int] = {}
    channel_membership: Dict[int, Dict] = {}
    channel_logos: Dict[int, tuple[float, Optional[bytes], str]] = {}
    failed_workers: Dict[int, str] = {}
    _least_loaded_cursor = 0
    _work_load_lock = Lock()
    _worker_recovery_task: Optional[asyncio.Task] = None
    _worker_recovery_attempts: Dict[int, int] = {}

    BNAME: Optional[str] = None
    ID: Optional[int] = None
    HNAME: Optional[str] = None
    OWNER_USERNAME: Optional[str] = None
    OWNER_FIRST_NAME: Optional[str] = None

    _lock: asyncio.Lock = asyncio.Lock()
    _bg_start_tasks: set[asyncio.Task] = set()

    @classmethod
    def _ensure_session_dir(cls) -> str:
        os.makedirs(cls.SESSION_DIR, exist_ok=True)
        return cls.SESSION_DIR

    @classmethod
    def _make_live_client(cls, name: str, bot_token: str, **extra) -> LiveTgClient:
        session_dir = cls._ensure_session_dir()
        return LiveTgClient(
            f"{session_dir}/{name}",
            api_id=Telegram.API_ID,
            api_hash=Telegram.API_HASH,
            bot_token=bot_token,
            **_BASE_KWARGS,
            **extra,
        )

    @classmethod
    async def _start_with_recovery(
        cls,
        app: Client,
        session_name: str,
        background_floodwait: bool = True,
        on_started: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> bool:
        """Start a client and recover SQLite, transient connection errors, or FloodWait.

        Returns True if the client started immediately, or False if deferred to a background task.
        """
        async def _do_start() -> bool:
            while True:
                try:
                    await app.start()
                    if on_started is not None:
                        await on_started()
                    return True
                except FloodWait as fw:
                    wait_sec = int(getattr(fw, "value", 0) or 60) + 2
                    LOGGER.warning(
                        f"FloodWait starting {session_name}: Telegram rate limit requires waiting {wait_sec}s. "
                        f"{'Retrying in background task so the bot remains online...' if background_floodwait else 'Retrying...'}"
                    )
                    if background_floodwait:
                        async def _bg_retry() -> None:
                            try:
                                await asyncio.sleep(wait_sec)
                                await app.start()
                                if on_started is not None:
                                    await on_started()
                                LOGGER.info(f"Successfully authorized and started {session_name} after FloodWait recovery.")
                            except asyncio.CancelledError:
                                LOGGER.debug(f"Background start for {session_name} cancelled during shutdown.")
                            except Exception as ex:
                                LOGGER.error(f"Failed background start for {session_name} after FloodWait: {ex}")

                        task = asyncio.create_task(_bg_retry(), name=f"bg_start_{session_name}")
                        cls._bg_start_tasks.add(task)
                        task.add_done_callback(cls._bg_start_tasks.discard)
                        return False
                    else:
                        await asyncio.sleep(wait_sec)
                        continue
                except sqlite3.OperationalError as e:
                    error_text = str(e).lower()
                    corrupt_markers = (
                        "no such table",
                        "database is locked",
                        "database disk image is malformed",
                        "database corruption",
                        "corrupt",
                        "malformed",
                        "unable to open database",
                    )
                    if not any(marker in error_text for marker in corrupt_markers):
                        raise

                    LOGGER.warning(
                        f"Corrupt SQLite session for {session_name}: {e}. "
                        "Clearing stale session files and retrying..."
                    )

                    storage = getattr(app, "storage", None)
                    if storage is not None:
                        close = getattr(storage, "close", None)
                        if close is not None:
                            try:
                                await close() if asyncio.iscoroutinefunction(close) else close()
                            except Exception:
                                pass

                    session_path = os.path.join(cls.SESSION_DIR, session_name)
                    for pattern in (
                        f"{session_path}.session*",
                        f"{session_path}-journal",
                        f"{session_path}-shm",
                        f"{session_path}-wal",
                    ):
                        for sess_file in glob.glob(pattern):
                            try:
                                os.remove(sess_file)
                            except Exception as remove_error:
                                LOGGER.warning(
                                    f"Could not remove stale session file {sess_file}: {remove_error}"
                                )

                    await app.start()
                    if on_started is not None:
                        await on_started()
                    return True

                except Exception as e:
                    if not _is_tg_conn_error(e):
                        raise

                    LOGGER.warning(
                        f"Telegram connection error for {session_name}: {e}. "
                        "Restarting client..."
                    )
                    try:
                        await app.stop()
                    except Exception:
                        pass
                    await sleep(1)
                    await app.start()
                    if on_started is not None:
                        await on_started()
                    return True

        return await _do_start()

    @classmethod
    async def start(cls) -> None:
        async with cls._lock:
            if cls.bot:
                return

            session_dir = cls._ensure_session_dir()
            cls.bot = Client(
                f"{session_dir}/tgStream-Main",
                api_id=Telegram.API_ID,
                api_hash=Telegram.API_HASH,
                bot_token=Telegram.BOT_TOKEN,
                skip_updates=False,
                **_BASE_KWARGS,
            )

            async def _on_main_started() -> None:
                cls.BNAME = cls.bot.me.username if cls.bot and cls.bot.me else None
                cls.ID = int(Telegram.BOT_TOKEN.split(":", 1)[0])
                LOGGER.info_debug(
                    f"tgStream Bot started as @{cls.BNAME}",
                    username=cls.BNAME,
                    bot_id=cls.ID,
                )
                await cls._resolve_owner_profile()

            await cls._start_with_recovery(
                cls.bot,
                "tgStream-Main",
                on_started=_on_main_started,
            )

            cls.helper = cls._make_live_client(
                "tgStream-Helper",
                Telegram.HELPER_BOT_TOKEN,
            )

            async def _on_helper_started() -> None:
                cls.HNAME = cls.helper.me.username if cls.helper and cls.helper.me else "Unknown"
                LOGGER.info_debug(
                    f"tgStream Helper started as @{cls.HNAME}",
                    username=cls.HNAME,
                )

            await cls._start_with_recovery(
                cls.helper,
                "tgStream-Helper",
                on_started=_on_helper_started,
            )

    @classmethod
    async def _resolve_owner_profile(cls) -> None:
        cls.OWNER_USERNAME = None
        cls.OWNER_FIRST_NAME = None
        if not Telegram.OWNER_ID or not cls.bot:
            return

        try:
            owner = await asyncio.wait_for(
                cls.bot.get_users(Telegram.OWNER_ID),
                timeout=3,
            )
        except Exception as exc:
            LOGGER.warning(
                f"Could not resolve Telegram owner username for OWNER_ID={Telegram.OWNER_ID}: {exc}"
            )
            return

        username = getattr(owner, "username", None)
        first_name = getattr(owner, "first_name", None)
        cls.OWNER_FIRST_NAME = first_name or None
        if username:
            cls.OWNER_USERNAME = username
        else:
            LOGGER.warning(
                f"Telegram owner OWNER_ID={Telegram.OWNER_ID} has no public username; "
                "web links will use the ID-based Telegram URL"
            )

    @classmethod
    def get_admin_link(cls) -> tuple[str, str]:
        """Return the owner's first name and a username-based Telegram link when available."""
        if Telegram.OWNER_ID:
            username = cls.OWNER_USERNAME
            label = cls.OWNER_FIRST_NAME or "Owner"
            url = (
                f"https://t.me/{username.lstrip('@')}"
                if username
                else f"tg://openmessage?user_id={Telegram.OWNER_ID}"
            )
            return label, url
        return "Admin", "tg://resolve"

    @classmethod
    async def start_user(cls) -> None:
        async with cls._lock:
            if cls.user or not Telegram.USER_SESSION:
                return

            session_dir = cls._ensure_session_dir()
            cls.user = Client(
                f"{session_dir}/tgStream-User",
                api_id=Telegram.API_ID,
                api_hash=Telegram.API_HASH,
                session_string=Telegram.USER_SESSION,
                **_BASE_KWARGS,
            )

            await cls._start_with_recovery(cls.user, "tgStream-User")

            LOGGER.info_debug(
                "User client started",
                session_active=True,
            )

    @classmethod
    async def start_multi_clients(cls) -> None:
        tokens = TokenParser.parse_from_config()
        if not tokens:
            return

        cls.failed_workers.clear()

        async def _start_one(cid: int, token: str) -> None:
            try:
                await USER_FLOOD_LOCKS[f"worker:{cid}"].wait_if_locked()
                client = cls._make_live_client(
                    f"tgStream-HBot{cid}",
                    token,
                    no_updates=False,
                    skip_updates=True,
                )
                async def _on_worker_started() -> None:
                    me = client.me
                    async with cls._lock:
                        with cls._work_load_lock:
                            cls.multi_clients[cid] = client
                            cls.work_loads[cid] = 0
                        cls.client_dc_map[cid] = await client.storage.dc_id()

                    LOGGER.debug(
                        f"Worker {cid} started | username={(me.username if me else None) or 'NoUsername'} cid={cid} dc={cls.client_dc_map[cid]}"
                    )

                await cls._start_with_recovery(
                    client,
                    f"tgStream-HBot{cid}",
                    on_started=_on_worker_started,
                )

            except (AccessTokenExpired, SessionRevoked, UserDeactivated, UserDeactivatedBan, AuthKeyUnregistered) as e:
                cls.failed_workers[cid] = type(e).__name__
                LOGGER.warning(f"[Worker {cid}] Session/token invalid ({type(e).__name__}) — skipping")

            except FloodWait as e:
                LOGGER.warning(f"[Worker {cid}] FloodWait {e.value}s — retrying once")
                USER_FLOOD_LOCKS[f"worker:{cid}"].set_lock(e.value + 1)
                await USER_FLOOD_LOCKS[f"worker:{cid}"].wait_if_locked()
                await _start_one(cid, token)

            except Exception as e:
                cls.failed_workers[cid] = type(e).__name__
                LOGGER.warning(f"[Worker {cid}] Failed to start: {e}")

        task = []

        for cid, tok in tokens.items():
            task.append(_start_one(cid, tok))
            await sleep(0.5)

        await gather(*task)

        cls._ensure_worker_recovery_running()

        LOGGER.info_debug(
            f"{len(cls.multi_clients)} Worker clients ready",
            workers=sorted(cls.multi_clients.keys()),
            total=len(cls.multi_clients),
        )

    @classmethod
    async def stop(cls) -> None:
        if cls._worker_recovery_task and not cls._worker_recovery_task.done():
            cls._worker_recovery_task.cancel()
            try:
                await cls._worker_recovery_task
            except asyncio.CancelledError:
                pass
        cls._worker_recovery_task = None
        cls._worker_recovery_attempts.clear()
        bg_tasks = list(cls._bg_start_tasks)
        for t in bg_tasks:
            t.cancel()
        if bg_tasks:
            await gather(*bg_tasks, return_exceptions=True)
        cls._bg_start_tasks.clear()

        async with cls._lock:
            stops = []

            if cls.bot:
                stops.append(cls.bot.stop())

            if cls.helper:
                stops.append(cls.helper.stop())

            if cls.user:
                stops.append(cls.user.stop())

            for c in cls.multi_clients.values():
                for dc, session in list(getattr(c, "media_sessions", {}).items()):
                    stops.append(session.stop())
                stops.append(c.stop())

            if stops:
                try:
                    await asyncio.wait_for(
                        gather(*stops, return_exceptions=True),
                        timeout=8,
                    )
                except asyncio.TimeoutError:
                    LOGGER.warning("Timed out waiting for some clients to stop")

            total = len(cls.multi_clients)

            cls.bot = cls.user = cls.helper = None
            with cls._work_load_lock:
                cls.multi_clients.clear()
                cls.work_loads.clear()
            cls.client_dc_map.clear()
            cls.channel_membership.clear()
            cls.failed_workers.clear()
            USER_FLOOD_LOCKS.clear()

            LOGGER.info_debug(
                "All clients stopped",
                total_clients=total,
            )

    @classmethod
    async def reload(cls) -> None:
        async with cls._lock:
            restarts = []

            if cls.bot:
                restarts.append(cls.bot.restart())

            if cls.user:
                restarts.append(cls.user.restart())

            restarts.extend(c.restart() for c in cls.multi_clients.values())

            if restarts:
                await gather(*restarts, return_exceptions=True)

            LOGGER.info_debug(
                "All clients restarted",
                total_clients=len(cls.multi_clients),
            )

    @classmethod
    async def _probe_member(
        cls,
        client: Optional[Client],
        cid: int,
        label: str,
        flood_attempt: int = 0,
    ) -> Dict:
        if client is None:
            return {"label": label, "username": None, "present": False, "status": "offline", "error": "Client offline"}

        username = getattr(getattr(client, "me", None), "username", None)
        try:
            await USER_FLOOD_LOCKS[f"client:{id(client)}"].wait_if_locked()
            cm = await asyncio.wait_for(client.get_chat_member(cid, "me"), timeout=10)
            st_raw = getattr(cm, "status", "member")
            st = str(getattr(st_raw, "name", st_raw)).lower()
            present = st in ("administrator", "owner", "member", "restricted")
            return {
                "label": label,
                "username": username,
                "present": present,
                "status": st,
                "title": getattr(getattr(cm, "chat", None), "title", None),
                "error": None if present else f"status={st}",
            }
        except ChatAdminRequired:
            try:
                chat = await asyncio.wait_for(client.get_chat(cid), timeout=10)
                return {
                    "label": label,
                    "username": username,
                    "present": True,
                    "status": "member",
                    "title": getattr(chat, "title", None),
                    "error": None,
                }
            except Exception as e:
                return {
                    "label": label,
                    "username": username,
                    "present": False,
                    "status": type(e).__name__,
                    "title": None,
                    "error": str(e),
                }
        except FloodWait as e:
            controller = USER_FLOOD_LOCKS[f"client:{id(client)}"]
            controller.set_lock(e.value + 1)
            if e.value <= 8 and flood_attempt < 1:
                await controller.wait_if_locked()
                return await cls._probe_member(client, cid, label, flood_attempt + 1)
            return {
                "label": label,
                "username": username,
                "present": False,
                "status": f"FloodWait({e.value}s)",
                "title": None,
                "error": str(e),
            }
        except (ChannelPrivate, ChannelInvalid, UserNotParticipant, PeerIdInvalid, KeyError, ValueError) as e:
            return {
                "label": label,
                "username": username,
                "present": False,
                "status": type(e).__name__,
                "title": None,
                "error": str(e),
            }
        except Exception as e:
            decision = classify_telegram_exception(e)
            if decision.kind == RecoveryKind.UNKNOWN:
                LOGGER.error(
                    "Unknown Telegram membership error for %s in channel %s: %s",
                    label,
                    cid,
                    type(e).__name__,
                    exc_info=(type(e), e, e.__traceback__),
                )
            return {
                "label": label,
                "username": username,
                "present": False,
                "status": type(e).__name__,
                "title": None,
                "error": str(e),
            }

    @classmethod
    async def check_channels_membership(cls, channels: Iterable[int]) -> Dict[int, Dict]:
        """Check whether Main Bot, Helper Bot, and all active workers are in each channel."""
        target_cids = list(dict.fromkeys(int(c) for c in channels))
        if not target_cids:
            return {}

        worker_ids = sorted(cls.multi_clients.keys())
        results: Dict[int, Dict] = {}

        for cid in target_cids:
            coros = [
                cls._probe_member(cls.bot, cid, "Main Bot"),
                cls._probe_member(cls.helper, cid, "Helper Bot"),
            ]
            for wid in worker_ids:
                coros.append(cls._probe_member(cls.multi_clients[wid], cid, f"Worker #{wid}"))

            probed = await gather(*coros)
            main_res = probed[0]
            helper_res = probed[1]
            worker_map: Dict[int, Dict] = {}
            ready_workers: List[int] = []
            missing: List[str] = []

            title = main_res.pop("title", None) or helper_res.pop("title", None)
            if not title:
                for client in (
                    cls.bot,
                    cls.helper,
                    *(cls.multi_clients.values()),
                ):
                    if client is None:
                        continue
                    try:
                        chat = await asyncio.wait_for(client.get_chat(cid), timeout=10)
                        title = getattr(chat, "title", None) or getattr(chat, "first_name", None)
                        if title:
                            break
                    except Exception:
                        continue
            if not main_res["present"]:
                uname = f" (@{main_res['username']})" if main_res.get("username") else ""
                missing.append(f"Main Bot{uname} [{main_res['status']}]")
            if not helper_res["present"]:
                uname = f" (@{helper_res['username']})" if helper_res.get("username") else ""
                missing.append(f"Helper Bot{uname} [{helper_res['status']}]")

            for idx, wid in enumerate(worker_ids):
                w_res = probed[2 + idx]
                title = title or w_res.pop("title", None)
                w_res.pop("title", None)
                worker_map[wid] = w_res
                if w_res["present"]:
                    ready_workers.append(wid)
                else:
                    uname = f" (@{w_res['username']})" if w_res.get("username") else ""
                    missing.append(f"Worker #{wid}{uname} [{w_res['status']}]")

            summary = {
                "cid": cid,
                "title": title or str(cid),
                "checked_at": int(time()),
                "main": main_res,
                "helper": helper_res,
                "workers": worker_map,
                "ready_workers": ready_workers,
                "total_workers": len(worker_ids),
                "missing": missing,
            }
            cls.channel_membership[cid] = summary
            if title and title != str(cid):
                try:
                    from tgstream import controller

                    pm = controller.playlist_managers.get(cid)
                    if pm is not None:
                        pm.channel_name = str(title)
                except Exception:
                    pass
            if missing:
                from tgstream.helpers.alerts import schedule_log_alert

                schedule_log_alert(
                    ALERT_TITLES["channel_membership_lost"],
                    [
                        ("Channel", f"{title or cid} ({cid})" if title else cid),
                        ("Missing", ", ".join(missing[:8]) or "None"),
                        ("Ready Workers", f"{len(ready_workers)}/{len(worker_ids)}"),
                    ],
                    level="WARNING",
                    key=f"membership_lost:{cid}",
                    cooldown=300.0,
                )
            results[cid] = summary

            if missing:
                LOGGER.warning(
                    f"[{format_channel_label(cid, title)}] Channel access check: Main={'OK' if main_res['present'] else 'MISSING'} | "
                    f"Helper={'OK' if helper_res['present'] else 'MISSING'} | "
                    f"Workers {len(ready_workers)}/{len(worker_ids)} | Missing: {', '.join(missing)}"
                )
                try:
                    from tgstream.helpers.alerts import schedule_log_alert

                    schedule_log_alert(
                        ALERT_TITLES["channel_access_missing"],
                        [
                            ("Channel", f"{title or cid} ({cid})"),
                            ("Workers Ready", f"{len(ready_workers)}/{len(worker_ids)}"),
                            ("Missing", ", ".join(missing)),
                        ],
                        level="WARNING",
                        key=f"access:{cid}",
                        cooldown=600.0,
                    )
                except Exception:
                    pass
            else:
                LOGGER.info(
                    f"[{format_channel_label(cid, title)}] Channel access OK — Main ✅ | Helper ✅ | Workers {len(ready_workers)}/{len(worker_ids)} ✅"
                )

        return results

    @classmethod
    def get_least_loaded(
        cls,
        worker_ids: Optional[Sequence[int]] = None,
    ) -> tuple[int, LiveTgClient]:
        with cls._work_load_lock:
            source = cls.multi_clients if worker_ids is None else worker_ids
            candidates = list(dict.fromkeys(
                worker_id for worker_id in source if worker_id in cls.multi_clients
            ))
            if not candidates:
                raise RuntimeError("No tgStream multi-clients available")

            zero_load = [w for w in candidates if cls.work_loads.get(w, 0) == 0]
            pool = zero_load if zero_load else candidates

            min_load = min(cls.work_loads.get(worker_id, 0) for worker_id in pool)
            least_loaded = [
                worker_id
                for worker_id in pool
                if cls.work_loads.get(worker_id, 0) == min_load
            ]
            index = cls._least_loaded_cursor % len(least_loaded)
            cid = least_loaded[index]
            if len(least_loaded) > 1:
                cls._least_loaded_cursor += 1
            client = cls.multi_clients[cid]
        return cid, client

    @classmethod
    async def mark_worker_failed(cls, worker_id: int, reason: str) -> None:
        """Remove an unhealthy worker from the ready pool without exposing tokens."""
        with cls._work_load_lock:
            normalized_id = int(worker_id)
            client = cls.multi_clients.pop(normalized_id, None)
            cls.failed_workers[normalized_id] = reason[:80]
            cls.work_loads.pop(normalized_id, None)
            cls.client_dc_map.pop(normalized_id, None)
        if client is not None:
            try:
                await asyncio.wait_for(client.stop(), timeout=3)
            except Exception as exc:
                LOGGER.debug(
                    "Failed stopping removed worker %s cleanly: %s",
                    worker_id,
                    type(exc).__name__,
                )
        cls._ensure_worker_recovery_running()

    @classmethod
    async def reactivate_worker(cls, worker_id: int) -> bool:
        """Start one previously failed worker again and restore it to the pool."""
        cid = int(worker_id)
        if cid in cls.multi_clients:
            cls.failed_workers.pop(cid, None)
            cls._worker_recovery_attempts.pop(cid, None)
            return True

        token = TokenParser.parse_from_config().get(cid)
        if not token:
            return False

        client = cls._make_live_client(
            f"tgStream-HBot{cid}",
            token,
            no_updates=False,
            skip_updates=True,
        )

        async def _on_started() -> None:
            async with cls._lock:
                with cls._work_load_lock:
                    cls.multi_clients[cid] = client
                    cls.work_loads[cid] = 0
                cls.client_dc_map[cid] = await client.storage.dc_id()

        try:
            started = await cls._start_with_recovery(
                client,
                f"tgStream-HBot{cid}",
                on_started=_on_started,
            )
            if started is False:
                cls.failed_workers[cid] = "FloodWait"
                try:
                    await asyncio.wait_for(client.stop(), timeout=3)
                except Exception:
                    pass
                return False
            cls.failed_workers.pop(cid, None)
            cls._worker_recovery_attempts.pop(cid, None)
            LOGGER.info("Worker %s reactivated successfully", cid)
            return True
        except Exception as exc:
            cls.failed_workers[cid] = type(exc).__name__
            LOGGER.warning(
                "Worker %s reactivation failed: %s",
                cid,
                type(exc).__name__,
            )
            try:
                await asyncio.wait_for(client.stop(), timeout=3)
            except Exception:
                pass
            return False

    @classmethod
    def _ensure_worker_recovery_running(cls) -> None:
        if cls._worker_recovery_task and not cls._worker_recovery_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            cls._worker_recovery_task = loop.create_task(
                cls._worker_recovery_loop(),
                name="tgstream_worker_recovery",
            )
        except RuntimeError:
            pass

    @classmethod
    async def _worker_recovery_loop(cls) -> None:
        try:
            await asyncio.sleep(30)
            while cls.failed_workers:
                failed_ids = list(cls.failed_workers)
                for cid in failed_ids:
                    reason = cls.failed_workers.get(cid, "")
                    if reason.startswith("permanent_access:") or reason.startswith("permanent_invalid_request:"):
                        continue
                    attempts = cls._worker_recovery_attempts.get(cid, 0)
                    if attempts >= 5:
                        continue
                    cls._worker_recovery_attempts[cid] = attempts + 1
                    await cls.reactivate_worker(cid)
                await asyncio.sleep(60)
        except asyncio.CancelledError:
            raise

    @classmethod
    def get_healthy_worker(
        cls,
        exclude_worker_ids: Optional[Sequence[int]] = None,
    ) -> tuple[int, LiveTgClient]:
        """Select the least-loaded worker while excluding known-bad workers."""
        excluded = {int(worker_id) for worker_id in (exclude_worker_ids or ())}
        candidates = [
            worker_id for worker_id in cls.multi_clients.keys()
            if worker_id not in excluded
        ]
        if not candidates:
            raise RuntimeError("No healthy tgStream multi-clients available")
        return cls.get_least_loaded(candidates)

    @classmethod
    def get_client_for_dc(cls, dc_id: int) -> tuple[int, LiveTgClient]:
        for cid, client_dc in cls.client_dc_map.items():
            if client_dc == dc_id and cid in cls.multi_clients:
                return cid, cls.multi_clients[cid]

        LOGGER.info_debug(
            "No matching DC client found",
            requested_dc=dc_id,
        )

        return cls.get_least_loaded()

    @classmethod
    def add_load(cls, cid: int) -> None:
        with cls._work_load_lock:
            load = cls.work_loads.get(cid, 0) + 1
            cls.work_loads[cid] = load
            total_load = sum(cls.work_loads.values())

        LOGGER.debug(
            f"Load added to client {cid} | "
            f"load={load} total_load={total_load}"
        )

    @classmethod
    def remove_load(cls, cid: int) -> None:
        with cls._work_load_lock:
            load = max(0, cls.work_loads.get(cid, 0) - 1)
            cls.work_loads[cid] = load
            total_load = sum(cls.work_loads.values())

        LOGGER.debug(
            f"Load removed from client {cid} | "
            f"load={load} total_load={total_load}"
        )

    @classmethod
    async def get_channel_logo_bytes(cls, cid: int, client: Optional[Client] = None) -> Optional[bytes]:
        now_ts = time()
        cached = cls.channel_logos.get(int(cid))
        if cached is not None:
            fetched_at, data, _ = cached
            ttl = 600.0 if data else 120.0
            if (now_ts - fetched_at) < ttl:
                return data

        candidates = []
        for c in (client, cls.bot, cls.helper, *cls.multi_clients.values()):
            if c is not None and hasattr(c, "get_chat") and c not in candidates:
                candidates.append(c)

        for c in candidates:
            try:
                chat = await asyncio.wait_for(c.get_chat(int(cid)), timeout=4.0)
            except Exception:
                continue
            if chat is None:
                continue
            photo = getattr(chat, "photo", None)
            if photo is None:
                cls.channel_logos[int(cid)] = (now_ts, None, "")
                return None
            fid = getattr(photo, "big_file_id", None) or getattr(photo, "small_file_id", None)
            uniq = str(getattr(photo, "big_photo_unique_id", None) or getattr(photo, "small_photo_unique_id", None) or "")
            if cached is not None and cached[1] and uniq and cached[2] == uniq:
                cls.channel_logos[int(cid)] = (now_ts, cached[1], uniq)
                return cached[1]
            if not fid or not hasattr(c, "download_media"):
                continue
            try:
                buf = await asyncio.wait_for(c.download_media(fid, in_memory=True), timeout=6.0)
                if buf is None:
                    continue
                raw_bytes = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
                if raw_bytes:
                    while len(cls.channel_logos) >= 64:
                        oldest = next(iter(cls.channel_logos))
                        cls.channel_logos.pop(oldest, None)
                    cls.channel_logos[int(cid)] = (now_ts, raw_bytes, uniq)
                    return raw_bytes
            except Exception:
                continue

        return None