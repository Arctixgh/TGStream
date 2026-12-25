import asyncio
import json
import os
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch

from tgstream.config import Telegram
from tgstream.helpers import storage
from tgstream.helpers.bridge_queue import BridgeWriteQueue
from tgstream.helpers.playlist_manager import PlaylistManager
from tgstream.helpers.stream_controller import StreamController


class _FakeHTTPResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw


class _FakeHTTPSConnection:
    def __init__(self, handler):
        self._handler = handler
        self.requests = []
        self.closed = False

    def request(self, method, target, body=None, headers=None):
        self._last = (method, target, body, dict(headers or {}))
        self.requests.append(self._last)

    def getresponse(self):
        return self._handler(*self._last)

    def close(self):
        self.closed = True


class TestStorageBackends(unittest.TestCase):
    def setUp(self):
        self._orig_mode = Telegram.DB_MODE
        self._orig_uri = Telegram.DB_URI
        self._orig_name = Telegram.DB_NAME
        self._orig_url = Telegram.DB_BRIDGE_URL
        self._orig_token = Telegram.DB_BRIDGE_TOKEN
        self._orig_sqlite_path = getattr(Telegram, "DB_SQLITE_PATH", "")
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)
        _created_queues = []
        _orig_queue_cls = BridgeWriteQueue

        def _make_queue(p=None):
            q = _orig_queue_cls(p or os.path.join(self._tmp_dir.name, "bridge_queue.db"))
            _created_queues.append(q)
            return q

        _q_patch = patch("tgstream.helpers.storage.BridgeWriteQueue", side_effect=_make_queue)
        _q_patch.start()
        self.addCleanup(_q_patch.stop)
        self.addCleanup(lambda: [q.close() for q in _created_queues])
        storage.reset_storage_cache()

    def tearDown(self):
        Telegram.DB_MODE = self._orig_mode
        Telegram.DB_URI = self._orig_uri
        Telegram.DB_NAME = self._orig_name
        Telegram.DB_BRIDGE_URL = self._orig_url
        Telegram.DB_BRIDGE_TOKEN = self._orig_token
        Telegram.DB_SQLITE_PATH = self._orig_sqlite_path
        storage.reset_storage_cache()

    def test_json_storage_playlist_and_channels_roundtrip(self):
        backend = storage.JsonStorage()
        with tempfile.TemporaryDirectory() as tmp:
            pl_path = f"{tmp}/-100123.json"
            ch_path = f"{tmp}/channels.json"

            self.assertIsNone(backend.load_playlist(-100123, save_path=pl_path))
            self.assertTrue(
                backend.save_playlist(-100123, {"chat_id": -100123, "playlist": [1, 2]}, save_path=pl_path)
            )
            self.assertEqual(
                backend.load_playlist(-100123, save_path=pl_path),
                {"chat_id": -100123, "playlist": [1, 2]},
            )
            self.assertTrue(backend.delete_playlist(-100123, save_path=pl_path))
            self.assertIsNone(backend.load_playlist(-100123, save_path=pl_path))

            self.assertIsNone(backend.load_channels(channels_file=ch_path))
            self.assertTrue(
                backend.save_channels({"channels": [-100123], "removed_env": []}, channels_file=ch_path)
            )
            self.assertEqual(
                backend.load_channels(channels_file=ch_path),
                {"channels": [-100123], "removed_env": []},
            )

    def test_sqlite_storage_playlist_and_channels_roundtrip_and_reopen(self):
        db_path = os.path.join(self._tmp_dir.name, "tgstream.db")
        backend = storage.SqliteStorage(db_path=db_path)
        try:
            self.assertIsNone(backend.load_playlist(-100123))
            self.assertTrue(
                backend.save_playlist(-100123, {"chat_id": -100123, "playlist": [1, 2]})
            )
            # Upsert updates existing row
            self.assertTrue(
                backend.save_playlist(-100123, {"chat_id": -100123, "playlist": [1, 2, 3]})
            )
            self.assertEqual(
                backend.load_playlist(-100123),
                {"chat_id": -100123, "playlist": [1, 2, 3]},
            )
            self.assertTrue(
                backend.save_channels({"channels": [-100123], "removed_env": [-100999]})
            )
        finally:
            backend.close()

        # Reopen from disk to verify persistence across restarts
        backend2 = storage.SqliteStorage(db_path=db_path)
        try:
            self.assertEqual(
                backend2.load_playlist(-100123),
                {"chat_id": -100123, "playlist": [1, 2, 3]},
            )
            self.assertEqual(
                backend2.load_channels(),
                {"channels": [-100123], "removed_env": [-100999]},
            )
            self.assertTrue(backend2.delete_playlist(-100123))
            self.assertIsNone(backend2.load_playlist(-100123))
        finally:
            backend2.close()

    def test_migrate_json_to_storage_sqlite(self):
        db_path = os.path.join(self._tmp_dir.name, "migrate.db")
        backend = storage.SqliteStorage(db_path=db_path)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ch_file = f"{tmp}/channels.json"
                with open(ch_file, "w", encoding="utf-8") as f:
                    json.dump({"channels": [-1001], "removed_env": []}, f)
                with open(f"{tmp}/-1001.json", "w", encoding="utf-8") as f:
                    json.dump({"chat_id": -1001, "playlist": [1, 2]}, f)

                with patch("tgstream.helpers.storage.get_storage", return_value=backend):
                    res1 = storage.migrate_json_to_storage(playlist_dir=tmp, channels_file=ch_file)
                    res2 = storage.migrate_json_to_storage(playlist_dir=tmp, channels_file=ch_file)

            self.assertEqual(res1["migrated"], 2)
            self.assertEqual(res1["errors"], 0)
            self.assertEqual(res2["migrated"], 0)
            self.assertEqual(res2["unchanged"], 2)
        finally:
            backend.close()

    def test_mongo_storage_roundtrip_with_mocked_pymongo(self):
        playlists_col = MagicMock()
        state_col = MagicMock()
        playlists_col.find_one.return_value = {"chat_id": -100555, "playlist": [10, 20]}
        state_col.find_one.return_value = {"channels": [-100555], "removed_env": []}

        fake_db = {"playlists": playlists_col, "app_state": state_col}
        fake_client = MagicMock()
        fake_client.__getitem__.return_value = fake_db
        fake_pymongo = ModuleType("pymongo")
        fake_pymongo.MongoClient = MagicMock(return_value=fake_client)

        with patch.dict(sys.modules, {"pymongo": fake_pymongo}):
            backend = storage.MongoStorage("mongodb://localhost:27017", "tgstream_test")

        fake_pymongo.MongoClient.assert_called_once_with(
            "mongodb://localhost:27017", serverSelectionTimeoutMS=8000
        )
        self.assertTrue(backend.save_playlist(-100555, {"chat_id": -100555, "playlist": [10, 20]}))
        playlists_col.replace_one.assert_called_once_with(
            {"_id": -100555},
            {"_id": -100555, "chat_id": -100555, "playlist": [10, 20]},
            upsert=True,
        )
        self.assertEqual(backend.load_playlist(-100555), {"chat_id": -100555, "playlist": [10, 20]})
        self.assertTrue(backend.delete_playlist(-100555))
        playlists_col.delete_one.assert_called_once_with({"_id": -100555})

        self.assertTrue(backend.save_channels({"channels": [-100555], "removed_env": []}))
        state_col.replace_one.assert_called_once_with(
            {"_id": "channels"},
            {"_id": "channels", "channels": [-100555], "removed_env": []},
            upsert=True,
        )
        self.assertEqual(backend.load_channels(), {"channels": [-100555], "removed_env": []})

    def test_bridge_storage_keepalive_auth_and_health_check(self):
        def handler(method, target, body, headers):
            if target.startswith("/health"):
                return _FakeHTTPResponse(200, {"ok": True, "ping": {"ok": 1}})
            if method == "GET" and target.startswith("/playlists/-100777"):
                return _FakeHTTPResponse(200, {"ok": True, "data": {"chat_id": -100777, "playlist": [5]}})
            if method == "GET" and target.startswith("/state/channels"):
                return _FakeHTTPResponse(200, {"ok": True, "data": {"channels": [-100777], "removed_env": []}})
            return _FakeHTTPResponse(200, {"ok": True})

        fake_conn = _FakeHTTPSConnection(handler)
        backend = storage.BridgeStorage(
            "https://bridge.example.workers.dev/",
            token="secret-token",
            db_name="tgstream_db",
            progress_throttle_sec=60.0,
        )
        backend._local.conn = fake_conn
        backend._conns.append(fake_conn)

        health = backend.health_check(deep=True)
        self.assertTrue(health["ok"])
        self.assertTrue(backend.save_playlist(-100777, {"chat_id": -100777, "playlist": [5]}))
        self.assertEqual(backend.load_playlist(-100777), {"chat_id": -100777, "playlist": [5]})
        self.assertTrue(backend.delete_playlist(-100777))
        self.assertTrue(backend.save_channels({"channels": [-100777], "removed_env": []}))
        self.assertEqual(backend.load_channels(), {"channels": [-100777], "removed_env": []})

        self.assertEqual(len(fake_conn.requests), 6)
        self.assertEqual(fake_conn.requests[0][1], "/health?db=tgstream_db&deep=1")
        self.assertEqual(fake_conn.requests[1][0], "PUT")
        self.assertEqual(fake_conn.requests[1][1], "/playlists/-100777?db=tgstream_db")
        self.assertEqual(fake_conn.requests[1][3].get("Authorization"), "Bearer secret-token")
        self.assertEqual(fake_conn.requests[1][3].get("Connection"), "keep-alive")
        backend.close()
        self.assertTrue(fake_conn.closed)

    def test_bridge_storage_retries_500_but_not_401(self):
        attempts = {"count": 0}

        def handler_500(method, target, body, headers):
            attempts["count"] += 1
            if attempts["count"] < 2:
                return _FakeHTTPResponse(500, {"ok": False, "error": "transient"})
            return _FakeHTTPResponse(200, {"ok": True, "data": {"chat_id": -1001, "playlist": [1]}})

        backend = storage.BridgeStorage("https://bridge.example.workers.dev", token="t", max_retries=2)
        backend._local.conn = _FakeHTTPSConnection(handler_500)
        with patch("tgstream.helpers.storage.time.sleep"):
            doc = backend.load_playlist(-1001)
        self.assertEqual(doc, {"chat_id": -1001, "playlist": [1]})
        self.assertEqual(attempts["count"], 2)

        auth_attempts = {"count": 0}

        def handler_401(method, target, body, headers):
            auth_attempts["count"] += 1
            return _FakeHTTPResponse(401, {"ok": False, "error": "Unauthorized"})

        backend._local.conn = _FakeHTTPSConnection(handler_401)
        with self.assertRaises(storage.BridgeAuthError):
            backend._request("GET", "/playlists/-1001")
        self.assertEqual(auth_attempts["count"], 1)

    def test_bridge_storage_dirty_check_and_progress_throttling(self):
        writes = []

        def handler(method, target, body, headers):
            if method == "PUT":
                writes.append(json.loads(body.decode("utf-8")))
            return _FakeHTTPResponse(200, {"ok": True})

        backend = storage.BridgeStorage(
            "https://bridge.example.workers.dev",
            token="t",
            progress_throttle_sec=60.0,
        )
        backend._local.conn = _FakeHTTPSConnection(handler)

        base = {
            "chat_id": -1001,
            "channel_name": "Ch",
            "latest_id": 10,
            "playlist": [1, 2],
            "player": {"current_index": 0, "current_id": 1, "elapsed_sec": 0.0},
        }
        # Initial write goes through
        self.assertTrue(backend.save_playlist(-1001, base))
        self.assertEqual(len(writes), 1)

        # Identical payload is skipped (dirty check)
        self.assertTrue(backend.save_playlist(-1001, dict(base)))
        self.assertEqual(len(writes), 1)

        # Progress-only change within 60s is throttled
        prog = {**base, "player": {"current_index": 0, "current_id": 1, "elapsed_sec": 10.0}}
        self.assertTrue(backend.save_playlist(-1001, prog))
        self.assertEqual(len(writes), 1)

        # Track change (current_id) writes immediately
        track_change = {**base, "player": {"current_index": 1, "current_id": 2, "elapsed_sec": 0.0}}
        self.assertTrue(backend.save_playlist(-1001, track_change))
        self.assertEqual(len(writes), 2)

    def test_factory_selects_configured_mode(self):
        Telegram.DB_MODE = "json"
        self.assertIsInstance(storage.get_storage(), storage.JsonStorage)

        storage.reset_storage_cache()
        Telegram.DB_MODE = "sqlite"
        Telegram.DB_SQLITE_PATH = os.path.join(self._tmp_dir.name, "factory.db")
        self.assertIsInstance(storage.get_storage(), storage.SqliteStorage)

        storage.reset_storage_cache()
        Telegram.DB_MODE = "bridge"
        Telegram.DB_BRIDGE_URL = "https://worker.example.dev"
        Telegram.DB_BRIDGE_TOKEN = "abc"
        self.assertIsInstance(storage.get_storage(), storage.BridgeStorage)

        storage.reset_storage_cache()
        Telegram.DB_MODE = "invalid"
        with self.assertRaises(ValueError):
            storage.get_storage()

    def test_playlist_manager_and_controller_use_active_storage_backend(self):
        store = {"playlists": {}, "channels": None}

        class FakeBackend(storage.StorageBackend):
            mode = "fake"

            def load_playlist(self, chat_id, save_path=None):
                return store["playlists"].get(chat_id)

            def save_playlist(self, chat_id, data, save_path=None):
                store["playlists"][chat_id] = data
                return True

            def delete_playlist(self, chat_id, save_path=None):
                store["playlists"].pop(chat_id, None)
                return True

            def load_channels(self, channels_file=None):
                return store["channels"]

            def save_channels(self, data, channels_file=None):
                store["channels"] = data
                return True

        fake = FakeBackend()
        with (
            patch("tgstream.helpers.playlist_manager.get_storage", return_value=fake),
            patch("tgstream.helpers.stream_controller.get_storage", return_value=fake),
        ):
            pm = PlaylistManager(chat_id=-100999, channel_name="BridgeCh")
            pm.playlist = [11, 22]
            pm.latest_id = 22
            pm.current_index = 1
            pm.save()

            pm2 = PlaylistManager(chat_id=-100999, channel_name="BridgeCh")
            self.assertTrue(pm2.load())
            self.assertEqual(pm2.playlist, [11, 22])
            self.assertEqual(pm2.current_index, 1)

            loop = asyncio.new_event_loop()
            try:
                ctrl = StreamController(loop)
                ctrl.playlist_managers = {-100999: pm2}
                ctrl._removed_env = {-100111}
                ctrl._save_channels()
                merged = ctrl.load_channels([-100111, -100222])
                self.assertEqual(merged, [-100222, -100999])
            finally:
                loop.close()

    def test_migrate_json_to_storage_uses_batch_for_bridge_and_skips_unchanged(self):
        remote = {
            "channels": {"channels": [-1001], "removed_env": []},
            "playlists": [{"chat_id": -1001, "playlist": [1, 2, 3]}],
        }
        batch_calls = []

        def handler(method, target, body, headers):
            if method == "GET" and target.startswith("/state/channels"):
                return _FakeHTTPResponse(200, {"ok": True, "data": remote["channels"]})
            if method == "GET" and target.startswith("/playlists"):
                return _FakeHTTPResponse(200, {"ok": True, "data": remote["playlists"]})
            if method == "POST" and target.startswith("/batch"):
                payload = json.loads(body.decode("utf-8"))
                batch_calls.append(payload)
                for item in payload.get("playlists", []):
                    remote["playlists"].append(item["data"])
                return _FakeHTTPResponse(200, {"ok": True, "upsertedPlaylists": 1, "upsertedState": 0})
            return _FakeHTTPResponse(404, {"ok": False})

        backend = storage.BridgeStorage("https://bridge.example.workers.dev", token="t")
        backend._local.conn = _FakeHTTPSConnection(handler)

        with tempfile.TemporaryDirectory() as tmp:
            ch_file = f"{tmp}/channels.json"
            with open(ch_file, "w", encoding="utf-8") as f:
                json.dump({"channels": [-1001], "removed_env": []}, f)
            with open(f"{tmp}/-1001.json", "w", encoding="utf-8") as f:
                json.dump({"chat_id": -1001, "playlist": [1, 2]}, f)
            with open(f"{tmp}/-1002.json", "w", encoding="utf-8") as f:
                json.dump({"chat_id": -1002, "playlist": [9]}, f)

            with patch("tgstream.helpers.storage.get_storage", return_value=backend):
                res1 = storage.migrate_json_to_storage(playlist_dir=tmp, channels_file=ch_file)
                res2 = storage.migrate_json_to_storage(playlist_dir=tmp, channels_file=ch_file)

        self.assertEqual(res1["migrated"], 1)
        self.assertEqual(res1["unchanged"], 2)
        self.assertEqual(len(batch_calls), 1)
        self.assertEqual(batch_calls[0]["playlists"][0]["chat_id"], -1002)
        self.assertEqual(res2["migrated"], 0)
        self.assertEqual(res2["unchanged"], 3)

    def test_bridge_failure_schedules_log_alert(self):
        def handler_401(method, target, body, headers):
            return _FakeHTTPResponse(401, {"ok": False, "error": "Unauthorized"})

        backend = storage.BridgeStorage("https://bridge.example.workers.dev", token="bad")
        backend._local.conn = _FakeHTTPSConnection(handler_401)
        with patch("tgstream.helpers.storage.schedule_log_alert") as mock_alert:
            ok = backend.save_channels({"channels": [], "removed_env": []})

        self.assertFalse(ok)
        mock_alert.assert_called_once()
        self.assertEqual(mock_alert.call_args.kwargs.get("key"), "bridge_err:save_channels")

    def test_storage_start_stop_and_init_error_alerts(self):
        with (
            patch.object(storage.Telegram, "DB_MODE", "json"),
            patch("tgstream.helpers.storage.schedule_log_alert") as mock_alert,
        ):
            backend = storage.get_storage()
            self.assertEqual(backend.mode, "json")
            storage.reset_storage_cache(notify=True)

        keys = [c.kwargs.get("key") for c in mock_alert.call_args_list]
        self.assertEqual(keys, ["storage_start:json", "storage_stop:json"])

        with (
            patch.object(storage.Telegram, "DB_MODE", "invalid_mode"),
            patch("tgstream.helpers.storage.schedule_log_alert") as mock_err_alert,
        ):
            with self.assertRaises(ValueError):
                storage.get_storage()

        self.assertEqual(mock_err_alert.call_args.kwargs.get("key"), "storage_err:start")


if __name__ == "__main__":
    unittest.main()
