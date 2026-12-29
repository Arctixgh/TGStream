import asyncio
from typing import Dict, Optional, Tuple, Union
from pyrogram import Client, raw, utils
from pyrogram.errors import AuthBytesInvalid, FileReferenceExpired, FloodWait
from pyrogram.file_id import FileId, FileType, ThumbnailSource
from pyrogram.session import Session, Auth

from tgstream.logger import get_logger
from tgstream.utils.pro import get_file_ids, FIleNotFound, is_media
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.telegram_recovery import (
    RecoveryKind,
    classify_telegram_exception,
)
from tgstream.content import ALERT_TITLES
from tgstream.helpers.tgstream_client import (
    ClientManager,
    USER_FLOOD_LOCKS,
    _is_tg_conn_error,
)

LOGGER = get_logger("tgstream.byte_streamer")


class ByteStreamer:
    CHUNK_SIZE = 1024 * 1024  # 1 MB
    CLEAN_INTERVAL = 30 * 60  # 30 minutes
    _instances: Dict[int, "ByteStreamer"] = {}
    _client_locks: Dict[int, asyncio.Lock] = {}

    def __init__(self, client: Client, client_index: int = -1, prewarm: bool = False):
        self.client = client
        self.client_index = client_index
        self._file_id_cache: Dict[int, FileId] = {}
        self._last_ref: Optional[Tuple[int, int]] = None
        self._session_lock = ByteStreamer._client_locks.setdefault(id(client), asyncio.Lock())

        if client_index >= 0:
            ByteStreamer._instances[client_index] = self

        self._status = {
            "running": False,
            "file_name": "idle",
            "msg_id": 0,
            "current_part": 0,
            "total_parts": 0,
            "bytes_sent": 0,
            "file_size": 0,
            "speed": 0,
            "duration": 0,
        }
        loop = asyncio.get_running_loop()

        self._running = True
        self._clean_task = loop.create_task(self._clean_cache())
        self._prewarm_task: Optional[asyncio.Task] = None
        if prewarm and not getattr(client, "_tgstream_prewarmed", False):
            setattr(client, "_tgstream_prewarmed", True)
            self._prewarm_task = loop.create_task(self._prewarm_sessions())

    def get_status(self):
        file_size = self._status["file_size"]
        bytes_sent = self._status["bytes_sent"]

        progress = (bytes_sent / file_size * 100) if file_size else 0

        return {
            **self._status,
            "progress": round(min(progress, 100.0), 2)
        }

    def _flood_key(self) -> str:
        if self.client_index >= 0:
            return f"worker:{self.client_index}"
        return f"client:{id(self.client)}"

    async def get_media_info(self, cid: int, mid: int) -> Tuple[FileId, dict]:
        """Fetch FileId and metadata in a single get_messages RPC."""
        controller = USER_FLOOD_LOCKS[self._flood_key()]
        await controller.wait_if_locked()
        try:
            msg = await self.client.get_messages(int(cid), int(mid))
        except FloodWait as e:
            controller.set_lock(e.value + 1)
            await controller.wait_if_locked()
            msg = await self.client.get_messages(int(cid), int(mid))
        except Exception as exc:
            decision = classify_telegram_exception(exc)
            if decision.invalidate_session and self.client_index >= 0:
                await ClientManager.mark_worker_failed(
                    self.client_index,
                    f"{decision.kind.value}:{type(exc).__name__}",
                )
            LOGGER.error(
                "Telegram media metadata lookup failed for channel %s message %s: kind=%s exception=%s",
                cid,
                mid,
                decision.kind.value,
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            raise
        if not msg or msg.empty:
            raise FIleNotFound("Message not found or empty")

        media = is_media(msg)
        if not media:
            raise FIleNotFound("No supported media found in message")

        file_id_obj = FileId.decode(media.file_id)
        file_name = getattr(media, "file_name", None) or f"video_{cid}_{mid}.mp4"
        file_size = getattr(media, "file_size", 0) or 0
        mime_type = getattr(media, "mime_type", None) or ""
        duration = getattr(media, "duration", 0) or 0

        setattr(file_id_obj, "file_name", file_name)
        setattr(file_id_obj, "file_size", file_size)
        setattr(file_id_obj, "mime_type", mime_type)
        setattr(file_id_obj, "unique_id", media.file_unique_id)

        self._last_ref = (int(cid), int(mid))
        self._file_id_cache[int(mid)] = file_id_obj

        meta = {
            "file_name": file_name,
            "mime_type": mime_type,
            "duration": duration,
            "file_size": file_size,
        }
        return file_id_obj, meta

    async def switch_media_worker(self) -> bool:
        """Switch this stream to another healthy worker without changing the track."""
        if self.client_index < 0:
            return False
        try:
            old_index = self.client_index
            new_index, new_client = ClientManager.get_healthy_worker(
                exclude_worker_ids=[old_index]
            )
            if new_index == old_index:
                return False
            ClientManager.remove_load(old_index)
            self.client_index = new_index
            self.client = new_client
            ClientManager.add_load(new_index)
            LOGGER.warning(
                "ByteStreamer switched worker #%s -> #%s",
                old_index,
                new_index,
            )
            return True
        except RuntimeError:
            return False

    async def refresh_media_reference(self) -> bool:
        """Fetch the track again and replace the in-memory file/location reference."""
        if not self._last_ref:
            return False
        try:
            new_file_id, _ = await self.get_media_info(*self._last_ref)
            self._file_id_cache[int(self._last_ref[1])] = new_file_id
            return True
        except Exception as exc:
            LOGGER.warning(
                "File reference refresh failed for channel %s message %s: %s",
                self._last_ref[0],
                self._last_ref[1],
                type(exc).__name__,
            )
            return False

    async def get_metadata(self, cid, mid):
        msg = await self.client.get_messages(int(cid), int(mid))
        if not msg or msg.empty:
            return None

        media = (
            msg.video
            or msg.document
            or msg.animation
            or msg.video_note
        )

        if not media:
            return None

        return {
            "file_name": getattr(media, "file_name", None) or f"video_{cid}_{mid}.mp4",
            "mime_type": getattr(media, "mime_type", None),
            "duration": getattr(media, "duration", 0) or 0,
        }

    async def stop(self):
        self._running = False

        for task in (self._clean_task, self._prewarm_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass

        self._file_id_cache.clear()

        if ByteStreamer._instances.get(self.client_index) is self:
            del ByteStreamer._instances[self.client_index]

        self._status.update({
            "running": False,
            "file_name": "idle",
            "msg_id": 0,
            "current_part": 0,
            "total_parts": 0,
            "bytes_sent": 0,
            "file_size": 0,
            "speed": 0,
            "duration": 0,
        })

        LOGGER.info_debug(
            f"ByteStreamer[{self.client_index}] stopped background tasks"
        )

    async def _prewarm_sessions(self):
        common_dcs = [1, 2, 4, 5]
        LOGGER.debug(f"ByteStreamer[{self.client_index}] pre-warming media sessions for common DCs")

        for dc in common_dcs:
            if not self._running:
                break
            try:
                async with self._session_lock:
                    if dc in self.client.media_sessions:
                        continue

                    test_mode = await self.client.storage.test_mode()
                    current_dc = await self.client.storage.dc_id()

                    if dc == current_dc:
                        continue

                    auth_key = await Auth(self.client, dc, test_mode).create()
                    session = Session(self.client, dc, auth_key, test_mode, is_media=True)
                    session.no_updates = True
                    session.timeout = 30
                    session.sleep_threshold = 60

                    await session.start()

                    imported = False
                    for _ in range(6):
                        try:
                            exported = await self.client.invoke(
                                raw.functions.auth.ExportAuthorization(dc_id=dc)
                            )
                            await session.send(
                                raw.functions.auth.ImportAuthorization(
                                    id=exported.id, bytes=exported.bytes
                                )
                            )
                            imported = True
                            break
                        except AuthBytesInvalid:
                            await asyncio.sleep(0.5)
                        except OSError:
                            await asyncio.sleep(1)
                        except Exception as e:
                            LOGGER.debug(
                                f"ByteStreamer[{self.client_index}] error during pre-warm "
                                f"for DC {dc}: {e}"
                            )
                            break

                    if imported:
                        self.client.media_sessions[dc] = session
                        LOGGER.debug(
                            f"ByteStreamer[{self.client_index}] pre-warmed media session "
                            f"for DC {dc}"
                        )
                    else:
                        try:
                            await session.stop()
                        except Exception:
                            pass

            except Exception as e:
                LOGGER.debug(
                    f"ByteStreamer[{self.client_index}] could not pre-warm "
                    f"DC {dc}: {e}"
                )
                continue

    async def _clean_cache(self) -> None:
        while self._running:
            await asyncio.sleep(self.CLEAN_INTERVAL)
            self._file_id_cache.clear()
            LOGGER.debug(f"ByteStreamer[{self.client_index}] cleared file_id cache")

    async def get_file_properties(self, chat_id: int, message_id: int) -> FileId:
        if message_id not in self._file_id_cache:
            file_id = await get_file_ids(self.client, int(chat_id), int(message_id))
            if not file_id:
                LOGGER.warning(
                    f"ByteStreamer[{self.client_index}] message {message_id} not found"
                )
                raise FIleNotFound
            self._file_id_cache[message_id] = file_id
        return self._file_id_cache[message_id]

    @staticmethod
    def _is_session_alive(session: Optional[Session]) -> bool:
        if session is None:
            return False
        if (
            getattr(session, "_closed", False)
            or getattr(session, "_stopping", False)
            or getattr(session, "_teardown_started", False)
        ):
            return False
        is_started = getattr(session, "is_started", None)
        if is_started is not None and not is_started.is_set():
            return False
        if getattr(session, "connection", None) is None:
            return False
        return True

    async def _reset_media_session(self, dc: int, expected: Optional[Session]) -> None:
        async with self._session_lock:
            current = self.client.media_sessions.get(dc)
            if current is None:
                return
            if expected is not None and current is not expected and self._is_session_alive(current):
                return
            self.client.media_sessions.pop(dc, None)
            try:
                await asyncio.wait_for(current.stop(), timeout=2)
            except Exception:
                pass

    async def _get_media_session(self, file_id: FileId) -> Session:
        dc = file_id.dc_id
        media_session = self.client.media_sessions.get(dc)

        if self._is_session_alive(media_session):
            return media_session

        async with self._session_lock:
            media_session = self.client.media_sessions.get(dc)
            if self._is_session_alive(media_session):
                return media_session
            if media_session is not None:
                self.client.media_sessions.pop(dc, None)
                try:
                    await asyncio.wait_for(media_session.stop(), timeout=2)
                except Exception:
                    pass

            test_mode = await self.client.storage.test_mode()
            current_dc = await self.client.storage.dc_id()

            if dc != current_dc:
                auth_key = await asyncio.wait_for(
                    Auth(self.client, dc, test_mode).create(),
                    timeout=20,
                )
            else:
                auth_key = await self.client.storage.auth_key()

            session = Session(self.client, dc, auth_key, test_mode, is_media=True)
            session.no_updates = True
            session.timeout = 30
            session.sleep_threshold = 60

            try:
                await asyncio.wait_for(session.start(), timeout=20)
            except Exception:
                try:
                    await asyncio.wait_for(session.stop(), timeout=2)
                except Exception:
                    pass
                raise

            if dc != current_dc:
                imported = False
                for _ in range(6):
                    try:
                        exported = await asyncio.wait_for(
                            self.client.invoke(raw.functions.auth.ExportAuthorization(dc_id=dc)),
                            timeout=15,
                        )
                        await asyncio.wait_for(
                            session.send(raw.functions.auth.ImportAuthorization(id=exported.id, bytes=exported.bytes)),
                            timeout=15,
                        )
                        imported = True
                        break
                    except AuthBytesInvalid:
                        LOGGER.debug(
                            f"ByteStreamer[{self.client_index}] AuthBytesInvalid during "
                            "media session import; retrying..."
                        )
                        await asyncio.sleep(0.5)
                    except (OSError, asyncio.TimeoutError, TimeoutError):
                        LOGGER.debug(
                            f"ByteStreamer[{self.client_index}] transient error during "
                            "media session import; retrying..."
                        )
                        await asyncio.sleep(1)

                if not imported:
                    try:
                        await asyncio.wait_for(session.stop(), timeout=2)
                    except Exception:
                        pass
                    raise RuntimeError(f"Failed to import authorization for DC {dc}")

            self.client.media_sessions[dc] = session
            LOGGER.debug(
                f"ByteStreamer[{self.client_index}] created media session for DC {dc}"
            )
            return session

    async def stream_range(
        self,
        file_id: FileId,
        start: int,
        end: int,
        chunk_size: int = CHUNK_SIZE,
        parallelism: int = 3,
    ):
        """Stream inclusive byte range [start, end] from Telegram."""
        aligned_offset = (start // chunk_size) * chunk_size
        first_part_cut = start - aligned_offset
        start_part = start // chunk_size
        end_part = end // chunk_size
        part_count = end_part - start_part + 1
        last_part_cut = (end % chunk_size) + 1

        return await self.yield_stream(
            file_id=file_id,
            client_index=self.client_index,
            first_part_cut=first_part_cut,
            last_part_cut=last_part_cut,
            part_count=part_count,
            chunk_size=chunk_size,
            offset=aligned_offset,
            parallelism=parallelism,
        )

    async def yield_stream(
        self,
        file_id: FileId,
        client_index: int,
        first_part_cut: int,
        last_part_cut: int,
        part_count: int,
        chunk_size: int,
        offset: int = 0,
        parallelism: int = 3,
    ):
        track_load = client_index >= 0
        if track_load:
            ClientManager.add_load(client_index)

        try:
            media_session = await self._get_media_session(file_id)
            location = await self._get_location(file_id)
        except Exception:
            if track_load:
                ClientManager.remove_load(self.client_index)
            raise

        part_count = max(part_count, 1)
        queue: asyncio.Queue = asyncio.Queue(maxsize=parallelism * 2)

        nonlocal_file = {"file_id": file_id, "location": location}

        async def fetch(seq_idx: int, off: int):
            tries = 0
            cid, message_id = self._last_ref or (None, None)
            while tries < 8:
                flood_key = f"worker:{self.client_index}" if self.client_index >= 0 else f"client:{id(self.client)}"
                current_session: Optional[Session] = None
                try:
                    await USER_FLOOD_LOCKS[flood_key].wait_if_locked()
                    current_session = await asyncio.wait_for(
                        self._get_media_session(nonlocal_file["file_id"]),
                        timeout=25,
                    )
                    r = await asyncio.wait_for(
                        current_session.send(
                            raw.functions.upload.GetFile(
                                location=nonlocal_file["location"],
                                offset=off,
                                limit=chunk_size,
                            )
                        ),
                        timeout=15,
                    )

                    chunk = getattr(r, "bytes", None)
                    if chunk is None:
                        return seq_idx, b""
                    return seq_idx, chunk

                except FloodWait as e:
                    tries += 1
                    LOGGER.warning(
                        f"ByteStreamer[{self.client_index}] FloodWait ({e.value}s) "
                        f"fetching offset={off}"
                    )
                    USER_FLOOD_LOCKS[flood_key].set_lock(e.value + 1)
                    if e.value >= 10:
                        schedule_log_alert(
                            ALERT_TITLES["worker_floodwait"],
                            [
                                ("Client", f"#{self.client_index}"),
                                ("Channel", cid),
                                ("Msg ID", message_id),
                                ("Wait", f"{e.value}s"),
                            ],
                            level="WARNING",
                            key=f"bs_flood:{self.client_index}",
                            cooldown=120.0,
                        )
                    await USER_FLOOD_LOCKS[flood_key].wait_if_locked()
                except FileReferenceExpired:
                    tries += 1
                    LOGGER.warning(
                        f"ByteStreamer[{self.client_index}] FileReferenceExpired "
                        f"at seq={seq_idx} offset={off}; refreshing file_id"
                    )
                    if self._last_ref:
                        try:
                            if await self.refresh_media_reference():
                                new_fid = self._file_id_cache[int(self._last_ref[1])]
                                nonlocal_file["file_id"] = new_fid
                                nonlocal_file["location"] = await self._get_location(new_fid)
                            else:
                                raise RuntimeError("Could not refresh Telegram file reference")
                        except Exception as ref_err:
                            LOGGER.warning(
                                f"ByteStreamer[{self.client_index}] failed refreshing "
                                f"file reference: {ref_err}"
                            )
                            schedule_log_alert(
                                ALERT_TITLES["file_reference_refresh_failed"],
                                [
                                    ("Client", f"#{self.client_index}"),
                                    ("Channel", cid),
                                    ("Msg ID", message_id),
                                    ("Error", str(ref_err)[:120]),
                                ],
                                level="WARNING",
                                key=f"bs_ref:{self.client_index}:{cid}",
                                cooldown=120.0,
                            )
                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    tries += 1
                    decision = classify_telegram_exception(e)
                    if decision.kind in (
                        RecoveryKind.AUTH_SESSION,
                        RecoveryKind.PERMANENT_ACCESS,
                        RecoveryKind.PERMANENT_INVALID_REQUEST,
                    ):
                        if self.client_index >= 0:
                            if decision.kind == RecoveryKind.AUTH_SESSION:
                                await ClientManager.mark_worker_failed(
                                    self.client_index,
                                    f"{decision.kind.value}:{type(e).__name__}",
                                )
                        LOGGER.error(
                            "Permanent Telegram media failure seq=%d offset=%d: kind=%s exception=%s",
                            seq_idx,
                            off,
                            decision.kind.value,
                            type(e).__name__,
                            exc_info=(type(e), e, e.__traceback__),
                        )
                        return seq_idx, None
                    if decision.switch_worker and self.client_index >= 0:
                        await self.switch_media_worker()
                    if current_session is not None:
                        await self._reset_media_session(nonlocal_file["file_id"].dc_id, current_session)
                    if _is_tg_conn_error(e):
                        LOGGER.warning(
                            f"ByteStreamer[{self.client_index}] Telegram connection error "
                            f"seq={seq_idx} offset={off}: "
                            f"{type(e).__name__}: {e}"
                        )
                    delay = min(0.5 * (2 ** min(tries - 1, 4)), 6.0)
                    if tries >= 3:
                        LOGGER.warning(
                            f"ByteStreamer[{self.client_index}] chunk retry "
                            f"{tries}/8 seq={seq_idx} offset={off}: {type(e).__name__}: {e}"
                        )
                    else:
                        LOGGER.debug(
                            f"ByteStreamer[{self.client_index}] fetch error "
                            f"seq={seq_idx} offset={off} try={tries}: {e}"
                        )
                    await asyncio.sleep(delay)

            return seq_idx, None

        async def producer():
            tasks: Dict[int, asyncio.Task] = {}
            results: Dict[int, bytes] = {}
            next_to_schedule = 0
            next_to_emit = 0
            eof_seq: Optional[int] = None
            stream_err: Optional[Exception] = None

            try:
                for _ in range(min(parallelism, part_count)):
                    off = offset + next_to_schedule * chunk_size
                    tasks[next_to_schedule] = asyncio.create_task(fetch(next_to_schedule, off))
                    next_to_schedule += 1

                while next_to_emit < part_count and tasks:
                    done, _ = await asyncio.wait(
                        tasks.values(),
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    for t in done:
                        seq = next((k for k, v in tasks.items() if v == t), None)
                        if seq is None:
                            continue
                        tasks.pop(seq, None)

                        seq_idx, chunk = await t
                        if chunk is None:
                            stream_err = RuntimeError(
                                f"Failed to fetch chunk seq={seq_idx} offset={offset + seq_idx * chunk_size}"
                            )
                            break

                        results[seq_idx] = chunk
                        if chunk == b"":
                            if eof_seq is None or seq_idx < eof_seq:
                                eof_seq = seq_idx

                        if eof_seq is None and next_to_schedule < part_count:
                            off = offset + next_to_schedule * chunk_size
                            tasks[next_to_schedule] = asyncio.create_task(
                                fetch(next_to_schedule, off)
                            )
                            next_to_schedule += 1

                    if stream_err is not None:
                        break

                    while next_to_emit in results:
                        data = results.pop(next_to_emit)
                        if data == b"":
                            eof_seq = next_to_emit
                            break
                        await queue.put((next_to_emit, data))
                        next_to_emit += 1

                    if eof_seq is not None and next_to_emit >= eof_seq:
                        break

                await queue.put((None, stream_err))

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await queue.put((None, exc))
            finally:
                for t in tasks.values():
                    if not t.done():
                        t.cancel()
                if tasks:
                    await asyncio.gather(*tasks.values(), return_exceptions=True)

        async def stream():
            producer_task = asyncio.create_task(producer())

            try:
                while True:
                    seq, payload = await queue.get()

                    if seq is None:
                        if isinstance(payload, Exception):
                            raise payload
                        break

                    chunk = payload
                    if part_count == 1:
                        data = chunk[first_part_cut:last_part_cut]
                    elif seq == 0:
                        data = chunk[first_part_cut:]
                    elif seq == part_count - 1:
                        data = chunk[:last_part_cut]
                    else:
                        data = chunk

                    if data:
                        yield data

            except asyncio.CancelledError:
                raise

            finally:
                if not producer_task.done():
                    producer_task.cancel()
                    try:
                        await producer_task
                    except BaseException:
                        pass

                if track_load:
                    ClientManager.remove_load(client_index)

        return stream()

    @staticmethod
    async def _get_location(file_id: FileId) -> Union[
        raw.types.InputPhotoFileLocation,
        raw.types.InputDocumentFileLocation,
        raw.types.InputPeerPhotoFileLocation,
    ]:
        ftype = file_id.file_type

        if ftype == FileType.CHAT_PHOTO:
            if file_id.chat_id > 0:
                peer = raw.types.InputPeerUser(user_id=file_id.chat_id, access_hash=file_id.chat_access_hash)
            else:
                if file_id.chat_access_hash == 0:
                    peer = raw.types.InputPeerChat(chat_id=-file_id.chat_id)
                else:
                    peer = raw.types.InputPeerChannel(channel_id=utils.get_channel_id(file_id.chat_id), access_hash=file_id.chat_access_hash)

            return raw.types.InputPeerPhotoFileLocation(
                peer=peer,
                volume_id=file_id.volume_id,
                local_id=file_id.local_id,
                big=file_id.thumbnail_source == ThumbnailSource.CHAT_PHOTO_BIG,
            )

        if ftype == FileType.PHOTO:
            return raw.types.InputPhotoFileLocation(
                id=file_id.media_id,
                access_hash=file_id.access_hash,
                file_reference=file_id.file_reference,
                thumb_size=file_id.thumbnail_size,
            )

        return raw.types.InputDocumentFileLocation(
            id=file_id.media_id,
            access_hash=file_id.access_hash,
            file_reference=file_id.file_reference,
            thumb_size=file_id.thumbnail_size,
        )