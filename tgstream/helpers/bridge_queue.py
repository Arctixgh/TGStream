"""Persistent SQLite write queue for BridgeStorage offline durability and auto-sync."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class QueuedOperation:
    """Represents a single queued bridge write operation."""

    id: int
    doc_key: str
    op_type: str  # 'save_playlist' | 'delete_playlist' | 'save_channels'
    chat_id: Optional[int]
    payload: Optional[Dict[str, Any]]
    version: int
    status: str  # 'pending' | 'synced' | 'failed'
    attempts: int
    last_error: str
    created_at: float
    updated_at: float
    synced_at: Optional[float]


class BridgeWriteQueue:
    """Thread-safe, crash-safe SQLite write queue with per-document coalescing."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or os.path.join("playlist", "bridge_queue.db")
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
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS bridge_sync_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_key TEXT NOT NULL,
                    op_type TEXT NOT NULL,
                    chat_id INTEGER,
                    payload_json TEXT,
                    version INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    synced_at REAL
                );
                """
            )
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_bridge_queue_pending_doc
                ON bridge_sync_queue(doc_key)
                WHERE status = 'pending';
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_bridge_queue_status_updated
                ON bridge_sync_queue(status, updated_at);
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

    def _next_version_locked(self, doc_key: str) -> int:
        now_ms = int(time.time() * 1000)
        row = self._conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS max_v FROM bridge_sync_queue WHERE doc_key = ?",
            (doc_key,),
        ).fetchone()
        max_v = int(row["max_v"]) if row is not None else 0
        return max(now_ms, max_v + 1)

    def next_version(self, doc_key: str) -> int:
        """Reserve a strictly increasing version number for a document key."""
        with self._lock:
            return self._next_version_locked(doc_key)

    def enqueue(
        self,
        doc_key: str,
        op_type: str,
        *,
        chat_id: Optional[int] = None,
        payload: Optional[Dict[str, Any]] = None,
        version: Optional[int] = None,
        last_error: str = "",
    ) -> QueuedOperation:
        """Insert or coalesce a pending write operation for doc_key."""
        now = time.time()
        payload_json = json.dumps(payload) if payload is not None else None

        with self._lock:
            existing = self._conn.execute(
                "SELECT id, version FROM bridge_sync_queue WHERE doc_key = ? AND status = 'pending'",
                (doc_key,),
            ).fetchone()

            if existing is not None:
                new_version = max(
                    int(version) if version is not None else 0,
                    int(existing["version"]) + 1,
                    int(now * 1000),
                )
                self._conn.execute(
                    """
                    UPDATE bridge_sync_queue
                    SET op_type = ?, chat_id = ?, payload_json = ?, version = ?,
                        attempts = 0, last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (op_type, chat_id, payload_json, new_version, last_error, now, existing["id"]),
                )
                row_id = int(existing["id"])
            else:
                new_version = (
                    max(int(version), self._next_version_locked(doc_key))
                    if version is not None
                    else self._next_version_locked(doc_key)
                )
                cur = self._conn.execute(
                    """
                    INSERT INTO bridge_sync_queue (
                        doc_key, op_type, chat_id, payload_json, version,
                        status, attempts, last_error, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                    """,
                    (doc_key, op_type, chat_id, payload_json, new_version, last_error, now, now),
                )
                row_id = int(cur.lastrowid)

            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM bridge_sync_queue WHERE id = ?",
                (row_id,),
            ).fetchone()
            return self._row_to_op(row)

    def mark_pending_synced_if_older(self, doc_key: str, max_version: int) -> int:
        """Mark any pending row for doc_key with version <= max_version as synced."""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE bridge_sync_queue
                SET status = 'synced', synced_at = ?, updated_at = ?, last_error = ''
                WHERE doc_key = ? AND status = 'pending' AND version <= ?
                """,
                (now, now, doc_key, int(max_version)),
            )
            self._conn.commit()
            return cur.rowcount

    def list_pending(self, limit: int = 50) -> List[QueuedOperation]:
        """Return pending operations ordered oldest-updated first."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM bridge_sync_queue
                WHERE status = 'pending'
                ORDER BY updated_at ASC, id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [self._row_to_op(r) for r in rows]

    def get_pending_for_doc(self, doc_key: str) -> Optional[QueuedOperation]:
        """Return the current pending operation for doc_key, if any."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM bridge_sync_queue WHERE doc_key = ? AND status = 'pending'",
                (doc_key,),
            ).fetchone()
            return self._row_to_op(row) if row is not None else None

    def mark_synced(self, op_id: int, expected_version: int) -> bool:
        """Mark a pending operation synced only if its version has not been superseded."""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE bridge_sync_queue
                SET status = 'synced', synced_at = ?, updated_at = ?, last_error = ''
                WHERE id = ? AND status = 'pending' AND version = ?
                """,
                (now, now, int(op_id), int(expected_version)),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def mark_attempt_failed(
        self,
        op_id: int,
        expected_version: int,
        error: str,
        *,
        permanent: bool = False,
    ) -> bool:
        """Increment attempt count or mark permanently failed if version still matches."""
        now = time.time()
        new_status = "failed" if permanent else "pending"
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE bridge_sync_queue
                SET status = ?, attempts = attempts + 1, last_error = ?, updated_at = ?
                WHERE id = ? AND status = 'pending' AND version = ?
                """,
                (new_status, (error or "")[:500], now, int(op_id), int(expected_version)),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def retry_failed(self, doc_key: Optional[str] = None) -> int:
        """Re-queue permanently failed operations back to pending (if no newer pending exists)."""
        now = time.time()
        with self._lock:
            if doc_key is not None:
                has_pending = self._conn.execute(
                    "SELECT 1 FROM bridge_sync_queue WHERE doc_key = ? AND status = 'pending'",
                    (doc_key,),
                ).fetchone()
                if has_pending:
                    return 0
                cur = self._conn.execute(
                    """
                    UPDATE bridge_sync_queue
                    SET status = 'pending', attempts = 0, updated_at = ?
                    WHERE id = (
                        SELECT id FROM bridge_sync_queue
                        WHERE doc_key = ? AND status = 'failed'
                        ORDER BY version DESC, id DESC LIMIT 1
                    )
                    """,
                    (now, doc_key),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE bridge_sync_queue
                    SET status = 'pending', attempts = 0, updated_at = ?
                    WHERE id IN (
                        SELECT MAX(id) FROM bridge_sync_queue
                        WHERE status = 'failed'
                          AND doc_key NOT IN (
                              SELECT doc_key FROM bridge_sync_queue WHERE status = 'pending'
                          )
                        GROUP BY doc_key
                    )
                    """,
                    (now,),
                )
            self._conn.commit()
            return cur.rowcount

    def prune_synced(self, keep_last: int = 200) -> int:
        """Delete old synced rows beyond the most recent keep_last entries."""
        with self._lock:
            cur = self._conn.execute(
                """
                DELETE FROM bridge_sync_queue
                WHERE status = 'synced'
                  AND id NOT IN (
                      SELECT id FROM bridge_sync_queue
                      WHERE status = 'synced'
                      ORDER BY synced_at DESC, id DESC
                      LIMIT ?
                  )
                """,
                (max(0, int(keep_last)),),
            )
            self._conn.commit()
            return cur.rowcount

    def get_stats(self) -> Dict[str, int]:
        """Return counts of pending, synced, and failed operations."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM bridge_sync_queue GROUP BY status"
            ).fetchall()
            counts = {"pending": 0, "synced": 0, "failed": 0}
            for r in rows:
                status = str(r["status"])
                if status in counts:
                    counts[status] = int(r["cnt"])
            counts["total"] = counts["pending"] + counts["synced"] + counts["failed"]
            return counts

    def list_operations(
        self,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[QueuedOperation]:
        """List queue operations, optionally filtered by status."""
        with self._lock:
            if status:
                rows = self._conn.execute(
                    """
                    SELECT * FROM bridge_sync_queue
                    WHERE status = ?
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM bridge_sync_queue
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [self._row_to_op(r) for r in rows]

    @staticmethod
    def _row_to_op(row: sqlite3.Row) -> QueuedOperation:
        payload = json.loads(row["payload_json"]) if row["payload_json"] else None
        return QueuedOperation(
            id=int(row["id"]),
            doc_key=str(row["doc_key"]),
            op_type=str(row["op_type"]),
            chat_id=int(row["chat_id"]) if row["chat_id"] is not None else None,
            payload=payload,
            version=int(row["version"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            last_error=str(row["last_error"] or ""),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            synced_at=float(row["synced_at"]) if row["synced_at"] is not None else None,
        )
