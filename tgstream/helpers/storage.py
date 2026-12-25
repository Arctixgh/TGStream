"""Unified storage backend supporting local JSON, direct MongoDB, and Cloudflare Worker HTTP bridge."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import ssl
import sqlite3
import threading
import time
import urllib.parse
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

from tgstream.config import Telegram
from tgstream.content import ALERT_TITLES
from tgstream.helpers.alerts import schedule_log_alert, send_log_alert
from tgstream.helpers.bridge_queue import BridgeWriteQueue, QueuedOperation
from tgstream.logger import get_logger

LOGGER = get_logger("tgstream.storage")

VALID_DB_MODES = ("json", "sqlite", "mongodb", "bridge")
_storage_instance: Optional["StorageBackend"] = None


def _emit_storage_alert(
    title: str,
    details: List[Tuple[str, Any]],
    *,
    level: str = "ERROR",
    key: str = "storage",
    cooldown: float = 300.0,
) -> None:
    """Schedule a cooldown-deduplicated LOG_CHANNEL alert for storage events."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            from tgstream import loop as main_loop

            if main_loop and main_loop.is_running():
                asyncio.run_coroutine_threadsafe(
                    send_log_alert(title, details, level=level, key=key, cooldown=cooldown),
                    main_loop,
                )
                return
        except Exception:
            pass

    try:
        schedule_log_alert(title, details, level=level, key=key, cooldown=cooldown)
    except Exception:
        pass


class BridgeError(RuntimeError):
    """Base error for Cloudflare Worker bridge failures."""


class BridgeAuthError(BridgeError):
    """Raised when the bridge rejects authentication (HTTP 401/403)."""


class BridgeValidationError(BridgeError):
    """Raised when the bridge rejects a request payload (HTTP 400/413)."""


class StorageBackend(ABC):
    """Abstract persistence backend for channel playlists and controller state."""

    mode: str = "json"

    @abstractmethod
    def load_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Load saved playlist data for a channel, or None if not found."""

    @abstractmethod
    def save_playlist(
        self, chat_id: int, data: Dict[str, Any], save_path: Optional[str] = None
    ) -> bool:
        """Persist playlist data for a channel."""

    @abstractmethod
    def delete_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> bool:
        """Delete saved playlist data for a channel."""

    @abstractmethod
    def load_channels(
        self, channels_file: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Load persisted channel list and removed_env state."""

    @abstractmethod
    def save_channels(
        self, data: Dict[str, Any], channels_file: Optional[str] = None
    ) -> bool:
        """Persist channel list and removed_env state."""

    async def async_load_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        return await asyncio.to_thread(self.load_playlist, chat_id, save_path)

    async def async_save_playlist(
        self, chat_id: int, data: Dict[str, Any], save_path: Optional[str] = None
    ) -> bool:
        return await asyncio.to_thread(self.save_playlist, chat_id, data, save_path)

    async def async_delete_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> bool:
        return await asyncio.to_thread(self.delete_playlist, chat_id, save_path)

    async def async_load_channels(
        self, channels_file: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        return await asyncio.to_thread(self.load_channels, channels_file)

    async def async_save_channels(
        self, data: Dict[str, Any], channels_file: Optional[str] = None
    ) -> bool:
        return await asyncio.to_thread(self.save_channels, data, channels_file)

    def close(self) -> None:
        """Release any held connections."""


class JsonStorage(StorageBackend):
    """Local JSON file storage backend."""

    mode = "json"

    @staticmethod
    def _resolve_playlist_path(chat_id: int, save_path: Optional[str]) -> str:
        return save_path or os.path.join("playlist", f"{chat_id}.json")

    @staticmethod
    def _resolve_channels_path(channels_file: Optional[str]) -> str:
        return channels_file or os.path.join("playlist", "channels.json")

    @staticmethod
    def _read_json(path: str) -> Optional[Dict[str, Any]]:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None

    @staticmethod
    def _write_json(path: str, data: Dict[str, Any], indent: Optional[int] = None) -> None:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent)
        os.replace(tmp_path, path)

    def load_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        path = self._resolve_playlist_path(chat_id, save_path)
        try:
            return self._read_json(path)
        except Exception as e:
            LOGGER.error(f"Failed to load playlist JSON {path}: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "json"), ("Operation", "load_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="json_err:load_playlist",
            )
            return None

    def save_playlist(
        self, chat_id: int, data: Dict[str, Any], save_path: Optional[str] = None
    ) -> bool:
        path = self._resolve_playlist_path(chat_id, save_path)
        try:
            self._write_json(path, data)
            return True
        except OSError as e:
            LOGGER.error(f"Failed to save playlist JSON {path}: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "json"), ("Operation", "save_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="json_err:save_playlist",
            )
            return False

    def delete_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> bool:
        path = self._resolve_playlist_path(chat_id, save_path)
        try:
            if os.path.exists(path):
                os.remove(path)
            return True
        except OSError as e:
            LOGGER.warning(f"Failed to delete playlist JSON {path}: {e}")
            return False

    def load_channels(
        self, channels_file: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        path = self._resolve_channels_path(channels_file)
        try:
            return self._read_json(path)
        except Exception as e:
            LOGGER.warning(f"Failed loading {path}: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "json"), ("Operation", "load_channels"), ("Error", str(e)[:300])],
                key="json_err:load_channels",
            )
            return None

    def save_channels(
        self, data: Dict[str, Any], channels_file: Optional[str] = None
    ) -> bool:
        path = self._resolve_channels_path(channels_file)
        try:
            self._write_json(path, data, indent=2)
            return True
        except OSError as e:
            LOGGER.error(f"Failed saving {path}: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "json"), ("Operation", "save_channels"), ("Error", str(e)[:300])],
                key="json_err:save_channels",
            )
            return False


class SqliteStorage(StorageBackend):
    """Local ACID SQLite storage backend (WAL mode, zero external dependencies)."""

    mode = "sqlite"

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or os.path.join("playlist", "tgstream.db")
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=30.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS playlists (
                    chat_id INTEGER PRIMARY KEY,
                    data_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    data_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def load_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        try:
            with self._lock:
                if self._conn is None:
                    return None
                row = self._conn.execute(
                    "SELECT data_json FROM playlists WHERE chat_id = ?",
                    (int(chat_id),),
                ).fetchone()
            if row is None:
                return None
            data = json.loads(row["data_json"])
            return data if isinstance(data, dict) else None
        except Exception as e:
            LOGGER.error(f"SQLite load_playlist({chat_id}) failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "sqlite"), ("Operation", "load_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="sqlite_err:load_playlist",
            )
            return None

    def save_playlist(
        self, chat_id: int, data: Dict[str, Any], save_path: Optional[str] = None
    ) -> bool:
        try:
            raw = json.dumps(data)
            now = time.time()
            with self._lock:
                if self._conn is None:
                    return False
                self._conn.execute(
                    """
                    INSERT INTO playlists (chat_id, data_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        data_json = excluded.data_json,
                        updated_at = excluded.updated_at
                    """,
                    (int(chat_id), raw, now),
                )
                self._conn.commit()
            return True
        except Exception as e:
            LOGGER.error(f"SQLite save_playlist({chat_id}) failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "sqlite"), ("Operation", "save_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="sqlite_err:save_playlist",
            )
            return False

    def delete_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> bool:
        try:
            with self._lock:
                if self._conn is None:
                    return False
                self._conn.execute(
                    "DELETE FROM playlists WHERE chat_id = ?",
                    (int(chat_id),),
                )
                self._conn.commit()
            return True
        except Exception as e:
            LOGGER.warning(f"SQLite delete_playlist({chat_id}) failed: {e}")
            return False

    def load_channels(
        self, channels_file: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        try:
            with self._lock:
                if self._conn is None:
                    return None
                row = self._conn.execute(
                    "SELECT data_json FROM app_state WHERE key = 'channels'"
                ).fetchone()
            if row is None:
                return None
            data = json.loads(row["data_json"])
            return data if isinstance(data, dict) else None
        except Exception as e:
            LOGGER.warning(f"SQLite load_channels failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "sqlite"), ("Operation", "load_channels"), ("Error", str(e)[:300])],
                key="sqlite_err:load_channels",
            )
            return None

    def save_channels(
        self, data: Dict[str, Any], channels_file: Optional[str] = None
    ) -> bool:
        try:
            raw = json.dumps(data)
            now = time.time()
            with self._lock:
                if self._conn is None:
                    return False
                self._conn.execute(
                    """
                    INSERT INTO app_state (key, data_json, updated_at)
                    VALUES ('channels', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        data_json = excluded.data_json,
                        updated_at = excluded.updated_at
                    """,
                    (raw, now),
                )
                self._conn.commit()
            return True
        except Exception as e:
            LOGGER.error(f"SQLite save_channels failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", "sqlite"), ("Operation", "save_channels"), ("Error", str(e)[:300])],
                key="sqlite_err:save_channels",
            )
            return False


class MongoStorage(StorageBackend):
    """Direct MongoDB storage backend using pymongo."""

    mode = "mongodb"

    def __init__(self, uri: str, db_name: str = "tgstream") -> None:
        if not uri:
            raise ValueError("DB_URI is required when DB_MODE=mongodb")
        try:
            from pymongo import MongoClient
        except ImportError as exc:
            raise RuntimeError(
                "pymongo is required for DB_MODE=mongodb. "
                "Install it with `pip install pymongo` or use DB_MODE=bridge on Termux."
            ) from exc

        self._client = MongoClient(uri, serverSelectionTimeoutMS=8000)
        self._db = self._client[db_name or "tgstream"]
        self._playlists = self._db["playlists"]
        self._state = self._db["app_state"]

    def load_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        try:
            doc = self._playlists.find_one({"_id": int(chat_id)}, {"_id": 0})
            return doc if isinstance(doc, dict) else None
        except Exception as e:
            LOGGER.error(f"MongoDB load_playlist({chat_id}) failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_mongo_error"],
                [("Operation", "load_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="mongo_err:load_playlist",
            )
            return None

    def save_playlist(
        self, chat_id: int, data: Dict[str, Any], save_path: Optional[str] = None
    ) -> bool:
        try:
            payload = {"_id": int(chat_id), **data}
            self._playlists.replace_one({"_id": int(chat_id)}, payload, upsert=True)
            return True
        except Exception as e:
            LOGGER.error(f"MongoDB save_playlist({chat_id}) failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_mongo_error"],
                [("Operation", "save_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="mongo_err:save_playlist",
            )
            return False

    def delete_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> bool:
        try:
            self._playlists.delete_one({"_id": int(chat_id)})
            return True
        except Exception as e:
            LOGGER.warning(f"MongoDB delete_playlist({chat_id}) failed: {e}")
            return False

    def load_channels(
        self, channels_file: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        try:
            doc = self._state.find_one({"_id": "channels"}, {"_id": 0})
            return doc if isinstance(doc, dict) else None
        except Exception as e:
            LOGGER.warning(f"MongoDB load_channels failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_mongo_error"],
                [("Operation", "load_channels"), ("Error", str(e)[:300])],
                key="mongo_err:load_channels",
            )
            return None

    def save_channels(
        self, data: Dict[str, Any], channels_file: Optional[str] = None
    ) -> bool:
        try:
            payload = {"_id": "channels", **data}
            self._state.replace_one({"_id": "channels"}, payload, upsert=True)
            return True
        except Exception as e:
            LOGGER.error(f"MongoDB save_channels failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_mongo_error"],
                [("Operation", "save_channels"), ("Error", str(e)[:300])],
                key="mongo_err:save_channels",
            )
            return False

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass


class BridgeStorage(StorageBackend):
    """Persistent HTTPS JSON bridge storage backend (Cloudflare Worker -> MongoDB) with SQLite offline queue."""

    mode = "bridge"

    def __init__(
        self,
        base_url: str,
        token: str = "",
        db_name: str = "tgstream",
        timeout: int = 12,
        max_retries: int = 2,
        progress_throttle_sec: float = 60.0,
        queue_db_path: Optional[str] = None,
        sync_interval_sec: float = 5.0,
        enable_background_sync: bool = True,
    ) -> None:
        cleaned = (base_url or "").strip().rstrip("/")
        if not cleaned:
            raise ValueError("DB_BRIDGE_URL is required when DB_MODE=bridge")
        parsed = urllib.parse.urlparse(cleaned)
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise ValueError("DB_BRIDGE_URL must be a valid http(s) URL")

        self.base_url = cleaned
        self._scheme = parsed.scheme
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self.token = (token or "").strip()
        self.db_name = (db_name or "tgstream").strip() or "tgstream"
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.progress_throttle_sec = max(0.0, float(progress_throttle_sec))

        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._conns: List[http.client.HTTPConnection] = []
        self._ssl_ctx = ssl.create_default_context()

        # Dirty-check & progress-save throttling caches
        self._state_lock = threading.Lock()
        self._last_saved_playlists: Dict[int, Dict[str, Any]] = {}
        self._last_playlist_write_at: Dict[int, float] = {}
        self._last_saved_channels: Optional[Dict[str, Any]] = None

        # Persistent offline queue & background sync state
        self._queue = BridgeWriteQueue(queue_db_path)
        self._offline = False
        self._doc_locks_guard = threading.Lock()
        self._doc_locks: Dict[str, threading.Lock] = {}
        self._sync_interval_sec = max(0.05, float(sync_interval_sec))
        self._sync_stop_event = threading.Event()
        self._sync_wake_event = threading.Event()
        self._sync_thread: Optional[threading.Thread] = None

        if enable_background_sync:
            if self._queue.list_pending(limit=1):
                LOGGER.info(
                    "Found pending bridge write(s) in offline queue on startup — resuming background sync."
                )
                self._sync_wake_event.set()
            self._sync_thread = threading.Thread(
                target=self._sync_loop,
                name="tgstream-bridge-sync",
                daemon=True,
            )
            self._sync_thread.start()

    def _get_doc_lock(self, doc_key: str) -> threading.Lock:
        with self._doc_locks_guard:
            lock = self._doc_locks.get(doc_key)
            if lock is None:
                lock = threading.Lock()
                self._doc_locks[doc_key] = lock
            return lock

    def _get_connection(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=self.timeout,
                context=self._ssl_ctx,
            )
        else:
            conn = http.client.HTTPConnection(
                self._host,
                self._port,
                timeout=self.timeout,
            )
        self._local.conn = conn
        with self._conns_lock:
            self._conns.append(conn)
        return conn

    def _reset_connection(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None
            with self._conns_lock:
                if conn in self._conns:
                    self._conns.remove(conn)

    def close(self) -> None:
        self._sync_stop_event.set()
        self._sync_wake_event.set()
        if (
            self._sync_thread is not None
            and self._sync_thread.is_alive()
            and self._sync_thread is not threading.current_thread()
        ):
            self._sync_thread.join(timeout=2.0)
        self._queue.close()
        self._local.conn = None
        with self._conns_lock:
            for conn in self._conns:
                try:
                    conn.close()
                except Exception:
                    pass
            self._conns.clear()

    def _send_once(
        self,
        method: str,
        target: str,
        raw_body: Optional[bytes],
        headers: Dict[str, str],
    ) -> Tuple[int, bytes]:
        conn = self._get_connection()
        try:
            conn.request(method, target, body=raw_body, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, body
        except Exception:
            self._reset_connection()
            raise

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        extra_query: Optional[Dict[str, str]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        params = {"db": self.db_name}
        if extra_query:
            params.update(extra_query)
        query = urllib.parse.urlencode(params)
        target = f"{self._base_path}{path}?{query}"

        headers = {
            "Accept": "application/json",
            "User-Agent": "TGStream-Bridge/1.0",
            "Connection": "keep-alive",
        }
        if extra_headers:
            headers.update(extra_headers)
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                status, raw = self._send_once(method, target, raw_body, headers)
                if status in (401, 403):
                    raise BridgeAuthError(
                        f"Bridge authentication failed on {method} {path} (HTTP {status})"
                    )
                if status in (400, 413):
                    raise BridgeValidationError(
                        f"Bridge rejected payload on {method} {path} (HTTP {status})"
                    )
                if status >= 500:
                    raise BridgeError(f"Bridge {method} {path} failed with HTTP {status}")
                if status < 200 or status >= 300:
                    raise BridgeError(f"Bridge {method} {path} returned HTTP {status}")

                payload = json.loads(raw.decode("utf-8") or "{}")
                if not isinstance(payload, dict) or payload.get("ok") is not True:
                    raise BridgeError(
                        f"Bridge {method} {path} returned an unsuccessful response"
                    )
                return payload
            except (BridgeAuthError, BridgeValidationError):
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(0.3 * (2 ** attempt))

        raise BridgeError(str(last_exc) if last_exc else f"Bridge {method} {path} failed")

    def health_check(self, deep: bool = True) -> Dict[str, Any]:
        """Check bridge reachability and (when deep=True) live MongoDB ping."""
        try:
            extra = {"deep": "1"} if deep else None
            return self._request("GET", "/health", extra_query=extra)
        except Exception as e:
            LOGGER.warning(f"Bridge health_check failed: {e}")
            return {"ok": False, "error": str(e)}

    async def async_health_check(self, deep: bool = True) -> Dict[str, Any]:
        return await asyncio.to_thread(self.health_check, deep)

    def list_playlists(self) -> Optional[List[Dict[str, Any]]]:
        """Fetch all playlist documents in a single request."""
        try:
            res = self._request("GET", "/playlists")
            data = res.get("data")
            return data if isinstance(data, list) else None
        except Exception as e:
            LOGGER.error(f"Bridge list_playlists failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_bridge_error"],
                [("Operation", "list_playlists"), ("Error", str(e)[:300])],
                key="bridge_err:list_playlists",
            )
            return None

    def batch_upsert(
        self,
        playlists: Optional[List[Dict[str, Any]]] = None,
        state: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """Upsert multiple playlists and/or state documents in a single Worker request."""
        payload: Dict[str, Any] = {}
        if playlists:
            payload["playlists"] = playlists
        if state:
            payload["state"] = state
        if not payload:
            return True
        try:
            self._request("POST", "/batch", payload)
            return True
        except Exception as e:
            LOGGER.error(f"Bridge batch_upsert failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_bridge_error"],
                [("Operation", "batch_upsert"), ("Error", str(e)[:300])],
                key="bridge_err:batch_upsert",
            )
            return False

    def _send_op(self, op_type: str, chat_id: Optional[int], payload: Optional[Dict[str, Any]], version: int) -> None:
        headers = {"X-Sync-Version": str(version)}
        if op_type == "save_playlist":
            self._request("PUT", f"/playlists/{int(chat_id)}", payload, extra_headers=headers)
        elif op_type == "delete_playlist":
            self._request("DELETE", f"/playlists/{int(chat_id)}", extra_headers=headers)
        elif op_type == "save_channels":
            self._request("PUT", "/state/channels", payload, extra_headers=headers)
        else:
            raise BridgeValidationError(f"Unknown queued operation type: {op_type!r}")

    def _update_cache_after_write(
        self,
        op_type: str,
        chat_id: Optional[int],
        payload: Optional[Dict[str, Any]],
    ) -> None:
        with self._state_lock:
            if op_type == "save_playlist" and chat_id is not None and payload is not None:
                cid = int(chat_id)
                self._last_saved_playlists[cid] = json.loads(json.dumps(payload))
                self._last_playlist_write_at[cid] = time.monotonic()
            elif op_type == "delete_playlist" and chat_id is not None:
                cid = int(chat_id)
                self._last_saved_playlists.pop(cid, None)
                self._last_playlist_write_at.pop(cid, None)
            elif op_type == "save_channels" and payload is not None:
                self._last_saved_channels = json.loads(json.dumps(payload))

    def _execute_write_with_queue(
        self,
        doc_key: str,
        op_type: str,
        *,
        chat_id: Optional[int] = None,
        payload: Optional[Dict[str, Any]] = None,
        alert_op: str,
        alert_key: str,
        extra_alert_details: Optional[List[Tuple[str, Any]]] = None,
    ) -> bool:
        with self._get_doc_lock(doc_key):
            version = self._queue.next_version(doc_key)

            if self._offline:
                self._queue.enqueue(
                    doc_key,
                    op_type,
                    chat_id=chat_id,
                    payload=payload,
                    version=version,
                    last_error="Bridge offline (queued)",
                )
                self._sync_wake_event.set()
                return False

            try:
                self._send_op(op_type, chat_id, payload, version)
                self._queue.mark_pending_synced_if_older(doc_key, version)
                self._update_cache_after_write(op_type, chat_id, payload)
                return True
            except (BridgeAuthError, BridgeValidationError) as e:
                op = self._queue.enqueue(
                    doc_key,
                    op_type,
                    chat_id=chat_id,
                    payload=payload,
                    version=version,
                    last_error=str(e),
                )
                self._queue.mark_attempt_failed(op.id, op.version, str(e), permanent=True)
                LOGGER.error(f"Bridge {alert_op} permanently rejected: {e}")
                details: List[Tuple[str, Any]] = [("Operation", alert_op)]
                if extra_alert_details:
                    details.extend(extra_alert_details)
                details.append(("Error", str(e)[:300]))
                _emit_storage_alert(
                    ALERT_TITLES["storage_bridge_error"],
                    details,
                    key=alert_key,
                )
                return False
            except Exception as e:
                self._offline = True
                self._queue.enqueue(
                    doc_key,
                    op_type,
                    chat_id=chat_id,
                    payload=payload,
                    version=version,
                    last_error=str(e),
                )
                self._sync_wake_event.set()
                LOGGER.error(f"Bridge {alert_op} failed (queued offline): {e}")
                details = [("Operation", alert_op), ("Queued", "yes")]
                if extra_alert_details:
                    details.extend(extra_alert_details)
                details.append(("Error", str(e)[:300]))
                _emit_storage_alert(
                    ALERT_TITLES["storage_bridge_error"],
                    details,
                    key=alert_key,
                )
                return False

    def sync_pending(self, limit: int = 50, doc_key: Optional[str] = None) -> Dict[str, int]:
        """Synchronize pending offline queue operations to the bridge."""
        if doc_key is not None:
            single = self._queue.get_pending_for_doc(doc_key)
            pending = [single] if single is not None else []
        else:
            pending = self._queue.list_pending(limit=limit)

        summary = {"synced": 0, "failed": 0, "deferred": 0}
        if not pending:
            return summary

        was_offline = self._offline
        for op in pending:
            with self._get_doc_lock(op.doc_key):
                current = self._queue.get_pending_for_doc(op.doc_key)
                if current is None:
                    continue
                try:
                    self._send_op(current.op_type, current.chat_id, current.payload, current.version)
                    if self._queue.mark_synced(current.id, current.version):
                        self._update_cache_after_write(current.op_type, current.chat_id, current.payload)
                    summary["synced"] += 1
                except (BridgeAuthError, BridgeValidationError) as e:
                    self._queue.mark_attempt_failed(current.id, current.version, str(e), permanent=True)
                    summary["failed"] += 1
                    LOGGER.error(f"Bridge sync permanently failed for {current.doc_key}: {e}")
                    _emit_storage_alert(
                        ALERT_TITLES["storage_bridge_error"],
                        [
                            ("Operation", f"sync:{current.op_type}"),
                            ("Document", current.doc_key),
                            ("Status", "permanently_failed"),
                            ("Error", str(e)[:300]),
                        ],
                        key=f"bridge_sync_perm:{current.doc_key}",
                    )
                except Exception as e:
                    self._offline = True
                    self._queue.mark_attempt_failed(current.id, current.version, str(e), permanent=False)
                    summary["deferred"] += 1
                    LOGGER.warning(f"Bridge sync deferred for {current.doc_key}: {e}")
                    _emit_storage_alert(
                        ALERT_TITLES["storage_bridge_error"],
                        [
                            ("Operation", f"sync:{current.op_type}"),
                            ("Document", current.doc_key),
                            ("Attempts", current.attempts + 1),
                            ("Error", str(e)[:300]),
                        ],
                        key="bridge_sync_err",
                    )
                    break

        if summary["synced"] > 0 and summary["deferred"] == 0:
            self._offline = False
            if was_offline:
                LOGGER.info(
                    f"Bridge connection restored — synced {summary['synced']} pending operation(s)."
                )
                _emit_storage_alert(
                    ALERT_TITLES["storage_bridge_recovered"],
                    [("Synced", summary["synced"]), ("Failed", summary["failed"])],
                    level="INFO",
                    key="bridge_recovered",
                    cooldown=60.0,
                )
            self._queue.prune_synced(keep_last=200)

        return summary

    def _sync_loop(self) -> None:
        consecutive_failures = 0
        while not self._sync_stop_event.is_set():
            try:
                res = self.sync_pending(limit=50)
                if res["deferred"] > 0:
                    consecutive_failures += 1
                    wait_sec = min(60.0, self._sync_interval_sec * (2 ** min(consecutive_failures - 1, 4)))
                else:
                    consecutive_failures = 0
                    has_more = bool(self._queue.list_pending(limit=1))
                    wait_sec = 0.2 if has_more else self._sync_interval_sec
            except Exception as e:
                consecutive_failures += 1
                LOGGER.warning(f"Bridge background sync loop error: {e}")
                wait_sec = min(60.0, self._sync_interval_sec * (2 ** min(consecutive_failures - 1, 4)))

            self._sync_wake_event.wait(timeout=wait_sec)
            self._sync_wake_event.clear()

    def get_queue_stats(self) -> Dict[str, int]:
        """Return counts of pending, synced, and permanently failed operations."""
        return self._queue.get_stats()

    def list_queue_operations(
        self, status: Optional[str] = None, limit: int = 50
    ) -> List[QueuedOperation]:
        """List queued bridge operations, optionally filtered by status."""
        return self._queue.list_operations(status=status, limit=limit)

    def retry_failed_operations(self, doc_key: Optional[str] = None) -> int:
        """Re-queue permanently failed operations and wake the background sync worker."""
        count = self._queue.retry_failed(doc_key=doc_key)
        if count > 0:
            self._offline = False
            self._sync_wake_event.set()
        return count

    def load_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        cid = int(chat_id)
        doc_key = f"playlist:{cid}"
        pending = self._queue.get_pending_for_doc(doc_key)
        if pending is not None and not self._offline:
            self.sync_pending(doc_key=doc_key)
            pending = self._queue.get_pending_for_doc(doc_key)

        if pending is not None:
            if pending.op_type == "delete_playlist":
                return None
            if pending.op_type == "save_playlist" and isinstance(pending.payload, dict):
                return json.loads(json.dumps(pending.payload))

        try:
            res = self._request("GET", f"/playlists/{cid}")
            data = res.get("data")
            if isinstance(data, dict):
                with self._state_lock:
                    self._last_saved_playlists[cid] = json.loads(json.dumps(data))
                return data
            return None
        except Exception as e:
            LOGGER.error(f"Bridge load_playlist({chat_id}) failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_bridge_error"],
                [("Operation", "load_playlist"), ("Channel", chat_id), ("Error", str(e)[:300])],
                key="bridge_err:load_playlist",
            )
            return None

    @staticmethod
    def _is_progress_only_change(prev: Dict[str, Any], curr: Dict[str, Any]) -> bool:
        if (
            prev.get("chat_id") != curr.get("chat_id")
            or prev.get("channel_name") != curr.get("channel_name")
            or prev.get("latest_id") != curr.get("latest_id")
            or prev.get("playlist") != curr.get("playlist")
        ):
            return False
        prev_player = prev.get("player") or {}
        curr_player = curr.get("player") or {}
        return (
            prev_player.get("current_index") == curr_player.get("current_index")
            and prev_player.get("current_id") == curr_player.get("current_id")
        )

    def save_playlist(
        self, chat_id: int, data: Dict[str, Any], save_path: Optional[str] = None
    ) -> bool:
        cid = int(chat_id)
        now_ts = time.monotonic()
        with self._state_lock:
            prev = self._last_saved_playlists.get(cid)
            if prev is not None:
                if prev == data:
                    return True
                if (
                    self.progress_throttle_sec > 0
                    and self._is_progress_only_change(prev, data)
                    and (now_ts - self._last_playlist_write_at.get(cid, 0.0)) < self.progress_throttle_sec
                ):
                    return True

        return self._execute_write_with_queue(
            f"playlist:{cid}",
            "save_playlist",
            chat_id=cid,
            payload=data,
            alert_op="save_playlist",
            alert_key="bridge_err:save_playlist",
            extra_alert_details=[("Channel", cid)],
        )

    def delete_playlist(
        self, chat_id: int, save_path: Optional[str] = None
    ) -> bool:
        cid = int(chat_id)
        return self._execute_write_with_queue(
            f"playlist:{cid}",
            "delete_playlist",
            chat_id=cid,
            payload=None,
            alert_op="delete_playlist",
            alert_key="bridge_err:delete_playlist",
            extra_alert_details=[("Channel", cid)],
        )

    def load_channels(
        self, channels_file: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        doc_key = "state:channels"
        pending = self._queue.get_pending_for_doc(doc_key)
        if pending is not None and not self._offline:
            self.sync_pending(doc_key=doc_key)
            pending = self._queue.get_pending_for_doc(doc_key)

        if pending is not None and pending.op_type == "save_channels" and isinstance(pending.payload, dict):
            return json.loads(json.dumps(pending.payload))

        try:
            res = self._request("GET", "/state/channels")
            data = res.get("data")
            if isinstance(data, dict):
                with self._state_lock:
                    self._last_saved_channels = json.loads(json.dumps(data))
                return data
            return None
        except Exception as e:
            LOGGER.warning(f"Bridge load_channels failed: {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_bridge_error"],
                [("Operation", "load_channels"), ("Error", str(e)[:300])],
                key="bridge_err:load_channels",
            )
            return None

    def save_channels(
        self, data: Dict[str, Any], channels_file: Optional[str] = None
    ) -> bool:
        with self._state_lock:
            if self._last_saved_channels == data:
                return True
        return self._execute_write_with_queue(
            "state:channels",
            "save_channels",
            payload=data,
            alert_op="save_channels",
            alert_key="bridge_err:save_channels",
        )


def create_storage_backend() -> StorageBackend:
    """Instantiate the configured storage backend from Telegram config."""
    mode = (getattr(Telegram, "DB_MODE", "json") or "json").strip().lower()
    if mode == "json":
        return JsonStorage()
    if mode == "sqlite":
        return SqliteStorage(getattr(Telegram, "DB_SQLITE_PATH", "") or None)
    if mode == "mongodb":
        return MongoStorage(Telegram.DB_URI, Telegram.DB_NAME)
    if mode == "bridge":
        return BridgeStorage(
            Telegram.DB_BRIDGE_URL,
            Telegram.DB_BRIDGE_TOKEN,
            Telegram.DB_NAME,
        )
    raise ValueError(
        f"Unsupported DB_MODE={mode!r}; expected one of {', '.join(VALID_DB_MODES)}"
    )


def get_storage() -> StorageBackend:
    """Return the cached StorageBackend instance."""
    global _storage_instance
    if _storage_instance is None:
        mode = (getattr(Telegram, "DB_MODE", "json") or "json").strip().lower()
        try:
            backend = create_storage_backend()
        except Exception as e:
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", mode), ("Operation", "start"), ("Error", str(e)[:300])],
                key="storage_err:start",
            )
            raise
        _storage_instance = backend
        if backend.mode == "json":
            db_target = "local"
        elif backend.mode == "sqlite":
            db_target = getattr(backend, "db_path", "playlist/tgstream.db")
        else:
            db_target = getattr(Telegram, "DB_NAME", "tgstream")
        _emit_storage_alert(
            ALERT_TITLES["storage_started"],
            [("Backend", backend.mode), ("Database", db_target)],
            level="INFO",
            key=f"storage_start:{backend.mode}",
            cooldown=0.0,
        )
    return _storage_instance


def reset_storage_cache(*, notify: bool = False) -> None:
    """Clear the cached StorageBackend (and optionally emit a stop alert)."""
    global _storage_instance
    backend = _storage_instance
    _storage_instance = None
    if backend is not None:
        try:
            backend.close()
        except Exception as e:
            LOGGER.warning(f"Error closing storage backend ({backend.mode}): {e}")
            _emit_storage_alert(
                ALERT_TITLES["storage_error"],
                [("Backend", backend.mode), ("Operation", "stop"), ("Error", str(e)[:300])],
                key="storage_err:stop",
            )
        else:
            if notify:
                _emit_storage_alert(
                    ALERT_TITLES["storage_stopped"],
                    [("Backend", backend.mode)],
                    level="INFO",
                    key=f"storage_stop:{backend.mode}",
                    cooldown=0.0,
                )


def migrate_json_to_storage(
    playlist_dir: str = "playlist",
    channels_file: str = "playlist/channels.json",
) -> Dict[str, Any]:
    """Sync local JSON playlist/channel files to the active remote backend when different."""
    backend = get_storage()
    summary = {"mode": backend.mode, "migrated": 0, "unchanged": 0, "errors": 0}
    if backend.mode == "json":
        return summary

    json_backend = JsonStorage()

    local_channels = (
        json_backend.load_channels(channels_file=channels_file)
        if os.path.isfile(channels_file)
        else None
    )
    local_playlists: List[Tuple[int, Dict[str, Any], str]] = []
    if os.path.isdir(playlist_dir):
        for entry in sorted(os.listdir(playlist_dir)):
            if not entry.endswith(".json") or entry == os.path.basename(channels_file):
                continue
            try:
                chat_id = int(entry[:-5])
            except ValueError:
                continue
            local_path = os.path.join(playlist_dir, entry)
            local_pl = json_backend.load_playlist(chat_id, save_path=local_path)
            if local_pl is not None:
                local_playlists.append((chat_id, local_pl, local_path))

    # Fast batch path for BridgeStorage (2 GETs + 1 POST /batch instead of 2N requests)
    if hasattr(backend, "list_playlists") and hasattr(backend, "batch_upsert"):
        batch_playlists: List[Dict[str, Any]] = []
        batch_state: List[Dict[str, Any]] = []

        if local_channels is not None:
            remote_channels = backend.load_channels(channels_file=channels_file)
            if remote_channels is None:
                batch_state.append({"key": "channels", "data": local_channels})
            else:
                summary["unchanged"] += 1

        remote_list = backend.list_playlists()
        remote_map: Dict[int, Dict[str, Any]] = {}
        if isinstance(remote_list, list):
            for doc in remote_list:
                if isinstance(doc, dict) and doc.get("chat_id") is not None:
                    remote_map[int(doc["chat_id"])] = doc

        for chat_id, local_pl, _ in local_playlists:
            if chat_id not in remote_map:
                batch_playlists.append({"chat_id": chat_id, "data": local_pl})
            else:
                summary["unchanged"] += 1

        total_pending = len(batch_playlists) + len(batch_state)
        if total_pending > 0:
            if backend.batch_upsert(playlists=batch_playlists, state=batch_state):
                summary["migrated"] += total_pending
            else:
                summary["errors"] += total_pending
    else:
        if local_channels is not None:
            remote_channels = backend.load_channels(channels_file=channels_file)
            if remote_channels is None:
                if backend.save_channels(local_channels, channels_file=channels_file):
                    summary["migrated"] += 1
                else:
                    summary["errors"] += 1
            else:
                summary["unchanged"] += 1

        for chat_id, local_pl, local_path in local_playlists:
            remote_pl = backend.load_playlist(chat_id, save_path=local_path)
            if remote_pl is None:
                if backend.save_playlist(chat_id, local_pl, save_path=local_path):
                    summary["migrated"] += 1
                else:
                    summary["errors"] += 1
            else:
                summary["unchanged"] += 1

    if summary["migrated"] or summary["errors"]:
        LOGGER.info(
            f"Storage migration ({backend.mode}): "
            f"{summary['migrated']} updated, {summary['unchanged']} unchanged, {summary['errors']} errors"
        )
        _emit_storage_alert(
            ALERT_TITLES["storage_migration"],
            [
                ("Backend", backend.mode),
                ("Migrated", summary["migrated"]),
                ("Unchanged", summary["unchanged"]),
                ("Errors", summary["errors"]),
            ],
            level="WARNING" if summary["errors"] else "INFO",
            key="storage_migration",
            cooldown=60.0,
        )
    else:
        LOGGER.debug(
            f"Storage migration ({backend.mode}): all {summary['unchanged']} item(s) up to date"
        )
    return summary
