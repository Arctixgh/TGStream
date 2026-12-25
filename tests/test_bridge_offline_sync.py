import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tgstream.helpers import storage
from tgstream.helpers.bridge_queue import BridgeWriteQueue


class _FakeHTTPResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw


class _FakeBridgeServer:
    """Thread-safe in-memory mock of the Cloudflare Worker + MongoDB bridge."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.online = True
        self.fail_mode = "timeout"  # 'timeout' | '500' | '401' | '400'
        self.playlists = {}
        self.channels = None
        self.requests = []
        self.on_put_hook = None

    def make_conn(self):
        server = self

        class _Conn:
            def __init__(self):
                self._last = None
                self.closed = False

            def request(self, method, target, body=None, headers=None):
                self._last = (method, target, body, dict(headers or {}))

            def getresponse(self):
                method, target, body, headers = self._last
                with server.lock:
                    server.requests.append((method, target, body, headers))
                    online = server.online
                    fail_mode = server.fail_mode

                if not online:
                    if fail_mode == "timeout":
                        raise TimeoutError("simulated network timeout")
                    if fail_mode == "500":
                        return _FakeHTTPResponse(500, {"ok": False, "error": "MongoDB down"})
                    if fail_mode == "401":
                        return _FakeHTTPResponse(401, {"ok": False, "error": "Unauthorized"})
                    if fail_mode == "400":
                        return _FakeHTTPResponse(400, {"ok": False, "error": "Bad payload"})

                path = target.split("?", 1)[0]
                if path == "/health":
                    return _FakeHTTPResponse(200, {"ok": True, "ping": {"ok": 1}})

                if path.startswith("/playlists/"):
                    cid = int(path.split("/")[-1])
                    if method == "GET":
                        with server.lock:
                            doc = server.playlists.get(cid)
                        return _FakeHTTPResponse(200, {"ok": True, "data": doc})
                    if method == "PUT":
                        if server.on_put_hook:
                            server.on_put_hook(cid, body, headers)
                        data = json.loads(body.decode("utf-8"))
                        with server.lock:
                            server.playlists[cid] = data
                        return _FakeHTTPResponse(200, {"ok": True})
                    if method == "DELETE":
                        with server.lock:
                            server.playlists.pop(cid, None)
                        return _FakeHTTPResponse(200, {"ok": True})

                if path == "/state/channels":
                    if method == "GET":
                        with server.lock:
                            ch = server.channels
                        return _FakeHTTPResponse(200, {"ok": True, "data": ch})
                    if method == "PUT":
                        data = json.loads(body.decode("utf-8"))
                        with server.lock:
                            server.channels = data
                        return _FakeHTTPResponse(200, {"ok": True})

                return _FakeHTTPResponse(404, {"ok": False, "error": "Not found"})

            def close(self):
                self.closed = True

        return _Conn()


def _attach_fake_server(backend: storage.BridgeStorage, server: _FakeBridgeServer):
    def _get_conn():
        conn = getattr(backend._local, "conn", None)
        if conn is not None:
            return conn
        conn = server.make_conn()
        backend._local.conn = conn
        with backend._conns_lock:
            backend._conns.append(conn)
        return conn

    backend._get_connection = _get_conn


class TestBridgeOfflineSync(unittest.TestCase):
    def test_network_timeout_queues_writes_and_serves_local_state_without_blocking(self):
        server = _FakeBridgeServer()
        server.online = False
        server.fail_mode = "timeout"

        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "queue.db")
            backend = storage.BridgeStorage(
                "https://bridge.example.workers.dev",
                token="tok",
                max_retries=1,
                queue_db_path=qpath,
                enable_background_sync=False,
            )
            _attach_fake_server(backend, server)

            try:
                pl = {
                    "chat_id": -1001,
                    "channel_name": "Test",
                    "latest_id": 50,
                    "playlist": [10, 20, 50],
                    "player": {"current_index": 1, "current_id": 20, "elapsed_sec": 12.5},
                }
                with patch("tgstream.helpers.storage.time.sleep"):
                    ok_pl = backend.save_playlist(-1001, pl)

                self.assertFalse(ok_pl)
                self.assertTrue(backend._offline)
                req_count_after_first = len(server.requests)

                # Subsequent writes while offline fast-fail into SQLite without network calls
                ok_ch = backend.save_channels({"channels": [-1001], "removed_env": []})
                self.assertFalse(ok_ch)
                self.assertEqual(len(server.requests), req_count_after_first)

                # Reads while offline return the latest queued local data
                self.assertEqual(backend.load_playlist(-1001), pl)
                self.assertEqual(backend.load_channels(), {"channels": [-1001], "removed_env": []})

                stats = backend.get_queue_stats()
                self.assertEqual(stats["pending"], 2)
                self.assertEqual(stats["synced"], 0)

                # Connection comes back online; manual sync_pending flushes both
                server.online = True
                with patch("tgstream.helpers.storage.schedule_log_alert") as mock_alert:
                    res = backend.sync_pending()

                self.assertEqual(res["synced"], 2)
                self.assertEqual(res["deferred"], 0)
                self.assertFalse(backend._offline)
                self.assertEqual(server.playlists[-1001], pl)
                self.assertEqual(server.channels, {"channels": [-1001], "removed_env": []})
                self.assertEqual(backend.get_queue_stats()["pending"], 0)
                self.assertEqual(backend.get_queue_stats()["synced"], 2)
                self.assertTrue(
                    any(c.kwargs.get("key") == "bridge_recovered" for c in mock_alert.call_args_list)
                )
            finally:
                backend.close()

    def test_startup_recovery_resumes_sync_after_restart(self):
        server = _FakeBridgeServer()
        server.online = False
        server.fail_mode = "500"

        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "queue.db")

            # Process 1: writes while offline, then exits
            b1 = storage.BridgeStorage(
                "https://bridge.example.workers.dev",
                token="tok",
                max_retries=0,
                queue_db_path=qpath,
                enable_background_sync=False,
            )
            _attach_fake_server(b1, server)
            b1.save_playlist(-1002, {"chat_id": -1002, "playlist": [1, 2, 3]})
            b1.save_channels({"channels": [-1002], "removed_env": [-1009]})
            b1.close()

            # Process 2: restarts while STILL offline -> load_* still returns persisted queue data
            b2_offline = storage.BridgeStorage(
                "https://bridge.example.workers.dev",
                token="tok",
                max_retries=0,
                queue_db_path=qpath,
                enable_background_sync=False,
            )
            b2_offline._offline = True
            _attach_fake_server(b2_offline, server)
            self.assertEqual(
                b2_offline.load_playlist(-1002),
                {"chat_id": -1002, "playlist": [1, 2, 3]},
            )
            self.assertEqual(
                b2_offline.load_channels(),
                {"channels": [-1002], "removed_env": [-1009]},
            )
            b2_offline.close()

            # Process 3: restarts with bridge back online -> background thread auto-syncs
            server.online = True
            b3 = storage.BridgeStorage(
                "https://bridge.example.workers.dev",
                token="tok",
                max_retries=0,
                queue_db_path=qpath,
                sync_interval_sec=0.05,
                enable_background_sync=False,
            )
            _attach_fake_server(b3, server)
            # Start background sync thread after attaching fake server
            b3._sync_wake_event.set()
            b3._sync_thread = threading.Thread(target=b3._sync_loop, daemon=True)
            b3._sync_thread.start()

            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if b3.get_queue_stats()["pending"] == 0:
                        break
                    time.sleep(0.02)

                self.assertEqual(b3.get_queue_stats()["pending"], 0)
                self.assertEqual(b3.get_queue_stats()["synced"], 2)
                self.assertEqual(server.playlists[-1002], {"chat_id": -1002, "playlist": [1, 2, 3]})
                self.assertEqual(server.channels, {"channels": [-1002], "removed_env": [-1009]})
            finally:
                b3.close()

    def test_coalescing_duplicates_and_delete_supersedes_save(self):
        server = _FakeBridgeServer()
        server.online = False

        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "queue.db")
            backend = storage.BridgeStorage(
                "https://bridge.example.workers.dev",
                token="tok",
                max_retries=0,
                queue_db_path=qpath,
                enable_background_sync=False,
            )
            _attach_fake_server(backend, server)

            try:
                # Rapidly queue 5 updates for the same playlist
                for i in range(5):
                    backend.save_playlist(
                        -1003,
                        {
                            "chat_id": -1003,
                            "playlist": [1, 2],
                            "player": {"current_index": 0, "current_id": 1, "elapsed_sec": float(i * 10)},
                        },
                    )

                stats = backend.get_queue_stats()
                self.assertEqual(stats["pending"], 1)
                self.assertEqual(backend.load_playlist(-1003)["player"]["elapsed_sec"], 40.0)

                # Delete supersedes the pending save
                backend.delete_playlist(-1003)
                self.assertEqual(backend.get_queue_stats()["pending"], 1)
                self.assertIsNone(backend.load_playlist(-1003))

                # Syncing sends only the final DELETE with X-Sync-Version header
                server.online = True
                server.playlists[-1003] = {"chat_id": -1003, "playlist": [999]}
                res = backend.sync_pending()
                self.assertEqual(res["synced"], 1)
                self.assertNotIn(-1003, server.playlists)
                delete_reqs = [r for r in server.requests if r[0] == "DELETE"]
                self.assertEqual(len(delete_reqs), 1)
                self.assertIn("X-Sync-Version", delete_reqs[0][3])
            finally:
                backend.close()

    def test_optimistic_version_guard_prevents_marking_newer_write_synced(self):
        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "queue.db")
            q = BridgeWriteQueue(qpath)
            try:
                op1 = q.enqueue("playlist:-1004", "save_playlist", chat_id=-1004, payload={"v": 1})
                # Newer write arrives while op1 is in-flight
                op2 = q.enqueue("playlist:-1004", "save_playlist", chat_id=-1004, payload={"v": 2})
                self.assertGreater(op2.version, op1.version)

                # Completing op1 with stale version must NOT mark op2 as synced
                self.assertFalse(q.mark_synced(op1.id, op1.version))
                still_pending = q.get_pending_for_doc("playlist:-1004")
                self.assertIsNotNone(still_pending)
                self.assertEqual(still_pending.payload, {"v": 2})

                # Completing op2 with current version succeeds
                self.assertTrue(q.mark_synced(op2.id, op2.version))
                self.assertIsNone(q.get_pending_for_doc("playlist:-1004"))
            finally:
                q.close()

    def test_permanent_failure_tracking_and_manual_retry(self):
        server = _FakeBridgeServer()
        server.online = False
        server.fail_mode = "401"

        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "queue.db")
            backend = storage.BridgeStorage(
                "https://bridge.example.workers.dev",
                token="bad-token",
                max_retries=0,
                queue_db_path=qpath,
                enable_background_sync=False,
            )
            _attach_fake_server(backend, server)

            try:
                with patch("tgstream.helpers.storage.schedule_log_alert"):
                    ok = backend.save_playlist(-1005, {"chat_id": -1005, "playlist": [7]})
                self.assertFalse(ok)
                self.assertEqual(backend.get_queue_stats()["failed"], 1)
                self.assertEqual(backend.get_queue_stats()["pending"], 0)

                # Fix token & bring online, then retry failed operations
                server.online = True
                requeued = backend.retry_failed_operations()
                self.assertEqual(requeued, 1)
                res = backend.sync_pending()
                self.assertEqual(res["synced"], 1)
                self.assertEqual(server.playlists[-1005], {"chat_id": -1005, "playlist": [7]})
                self.assertEqual(backend.get_queue_stats()["failed"], 0)
                self.assertEqual(backend.get_queue_stats()["synced"], 1)
            finally:
                backend.close()


if __name__ == "__main__":
    unittest.main()
