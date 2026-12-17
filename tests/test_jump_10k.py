import asyncio
import http.cookiejar
import json
import os
import sys
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.request
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import uvicorn

from tgstream import controller
from tgstream.config import Telegram
from tgstream.handlers import status as status_mod
from tgstream.helpers import web_server
from tgstream.helpers.playlist_player import PlaylistPlayer


def _make_10k_ctrl(cid: int = -100999999, total: int = 10000, current_idx: int = 4531):
    # Realistic Telegram message IDs starting at 101
    playlist = [101 + i for i in range(total)]
    pm = SimpleNamespace(
        playlist=playlist,
        channel_name="10K Video Archive",
        current_index=current_idx,
        save=lambda: None,
    )
    player = PlaylistPlayer(pm)

    class _FakeCtrl:
        def __init__(self):
            self.playlist_managers = {cid: pm}
            self.playlist_players = {cid: player}
            self.last_client = {cid: 1}
            self.played = []

        def play_now(self, target_cid, msg_id):
            if target_cid == cid and player.set_current_by_id(msg_id):
                self.played.append((target_cid, msg_id))
                return True
            return False

        def status(self, _cid):
            return {
                "controller": {"running": True, "paused": False, "client_index": 1},
                "stream": {"running": True, "msg_id": player.get_current()},
                "playback": {"duration_sec": 600.0, "elapsed_sec": 10.0, "remaining_sec": 590.0},
                "playlist": {"channel_name": "10K Video Archive", "state": "idle", "next_scan_in": 600},
                "player": player.status(),
            }

    return _FakeCtrl(), playlist


def _format_keyboard(markup) -> str:
    lines = []
    for row in markup.inline_keyboard:
        lines.append("  " + " | ".join(f"[{b.text}] -> {b.callback_data}" for b in row))
    return "\n".join(lines)


class TestJump10kPractical(unittest.TestCase):
    def setUp(self):
        status_mod.jump_sessions.clear()
        status_mod.remote_intervals.clear()

    def tearDown(self):
        for k in list(status_mod.jump_sessions.keys()):
            status_mod._cleanup_jump_session(k)
        status_mod.remote_intervals.clear()

    def test_10000_ids_telegram_ranges_and_browser_ranges(self):
        cid = -100999999
        fake_ctrl, playlist = _make_10k_ctrl(cid=cid, total=10000, current_idx=0)

        with patch.object(status_mod, "controller", fake_ctrl):
            # Step 1: Picker Page 1 of 834
            p1_rich, p1_markup = status_mod._build_jump_picker(cid, page=0, remaining=120)
            p1_btns = [b for r in p1_markup.inline_keyboard for b in r]
            mid_btn = next(b for b in p1_btns if "1/834" in b.text)
            self.assertEqual(mid_btn.callback_data, f"remote_jump_ranges:{cid}:0:10000")

            # Step 2: Click "1/834" -> Level 1 ranges (10 buttons of 1,000 tracks)
            l1_rich, l1_markup = status_mod._build_jump_ranges(cid, 0, 10000, remaining=120, page=0)
            l1_btns = [b for r in l1_markup.inline_keyboard for b in r if b.callback_data.startswith("remote_jump_ranges:")]
            self.assertEqual(len(l1_btns), 10)
            self.assertIn("#4001–5000", l1_btns[4].text)
            self.assertEqual(l1_btns[4].callback_data, f"remote_jump_ranges:{cid}:4000:5000")

            # Step 3: Click "#4001-5000" -> Level 2 sub-ranges (10 buttons of 100 tracks)
            l2_rich, l2_markup = status_mod._build_jump_ranges(cid, 4000, 5000, remaining=120, page=0)
            l2_page_btns = [b for r in l2_markup.inline_keyboard for b in r if b.callback_data.startswith("remote_jump_page:") and not b.text.startswith("⬅️")]
            self.assertEqual(len(l2_page_btns), 10)
            self.assertIn("#4501–4600", l2_page_btns[5].text)
            self.assertEqual(l2_page_btns[5].callback_data, f"remote_jump_page:{cid}:{4500 // 12}")

            # Step 4: Click "#4501-4600" -> Lands on Page 376/834 (tracks #4501..4512)
            p376_rich, p376_markup = status_mod._build_jump_picker(cid, page=4500 // 12, remaining=120)
            p376_btns = [b for r in p376_markup.inline_keyboard for b in r]
            self.assertTrue(any("376/834" in b.text for b in p376_btns))
            self.assertIn(f"remote_jump_sel:{cid}:{playlist[4500]}:375", [b.callback_data for b in p376_btns])

        # Step 5: Live Browser API test with 10,000 tracks
        orig_pms = controller.playlist_managers
        orig_pls = controller.playlist_players
        controller.playlist_managers = fake_ctrl.playlist_managers
        controller.playlist_players = fake_ctrl.playlist_players

        cfg = uvicorn.Config(web_server.app, host="127.0.0.1", port=8896, log_level="warning")
        srv = web_server._NoSignalServer(cfg)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)

        base = "http://127.0.0.1:8896"
        try:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            login_req = urllib.request.Request(
                base + "/api/admin/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
            )
            with opener.open(login_req):
                pass

            with opener.open(f"{base}/api/admin/channel/{cid}/playlist/items?offset=0&limit=48") as r:
                d_browser = json.loads(r.read().decode("utf-8"))
                self.assertEqual(d_browser["total"], 10000)
                self.assertEqual(len(d_browser["items"]), 48)
                self.assertEqual(len(d_browser["ranges"]), 15)
        finally:
            srv.should_exit = True
            t.join(timeout=5)
            controller.playlist_managers = orig_pms
            controller.playlist_players = orig_pls


def run_visual_demo():
    cid = -100999999
    fake_ctrl, playlist = _make_10k_ctrl(cid=cid, total=10000, current_idx=4531)

    with patch.object(status_mod, "controller", fake_ctrl):
        print("=" * 72)
        print("1) TELEGRAM BOT - PICKER PAGE 1 (of 834 pages, 12 IDs per page)")
        print("=" * 72)
        _, m1 = status_mod._build_jump_picker(cid, page=0, remaining=120)
        print(_format_keyboard(m1))

        print("\n" + "=" * 72)
        print("2) TAP MIDDLE BUTTON [📄 1/834] -> LEVEL 1 RANGES (1,000 IDs each)")
        print("=" * 72)
        _, r1 = status_mod._build_jump_ranges(cid, 0, 10000, remaining=120, page=0)
        print(_format_keyboard(r1))

        print("\n" + "=" * 72)
        print("3) TAP [#4001-5000] -> LEVEL 2 SUB-RANGES (100 IDs each)")
        print("=" * 72)
        _, r2 = status_mod._build_jump_ranges(cid, 4000, 5000, remaining=120, page=0)
        print(_format_keyboard(r2))

        print("\n" + "=" * 72)
        print("4) TAP [#4501-4600] -> LANDS STRAIGHT ON PAGE 376/834")
        print("=" * 72)
        _, m376 = status_mod._build_jump_picker(cid, page=4500 // 12, remaining=120)
        print(_format_keyboard(m376))

    # Browser Admin live API output
    orig_pms = controller.playlist_managers
    orig_pls = controller.playlist_players
    controller.playlist_managers = fake_ctrl.playlist_managers
    controller.playlist_players = fake_ctrl.playlist_players

    cfg = uvicorn.Config(web_server.app, host="127.0.0.1", port=8895, log_level="warning")
    srv = web_server._NoSignalServer(cfg)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)

    base = "http://127.0.0.1:8895"
    try:
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        login_req = urllib.request.Request(
            base + "/api/admin/login",
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"username": Telegram.ADMIN_USERNAME, "password": Telegram.ADMIN_PASSWORD}).encode(),
        )
        with opener.open(login_req):
            pass

        with opener.open(f"{base}/api/admin/channel/{cid}/playlist/items?offset=0&limit=48") as r:
            d = json.loads(r.read().decode("utf-8"))
        total_pages = (d["total"] + 47) // 48
        print("\n" + "=" * 72)
        print(f"5) BROWSER ADMIN - CLICK [📄 1/{total_pages}] -> {len(d['ranges'])} RANGE CARDS (48 IDs/page)")
        print("=" * 72)
        for idx, rg in enumerate(d["ranges"], 1):
            p_start = rg["offset"] // 48 + 1
            p_end = (rg["end"] + 47) // 48
            print(f"  Card {idx:2d}: Pg {p_start:3d}–{p_end:3d} | {rg['label']} (jumps to offset={rg['offset']})")

        with opener.open(f"{base}/api/admin/channel/{cid}/playlist/items?offset=0&limit=48&q=%234532") as r:
            d_search = json.loads(r.read().decode("utf-8"))
        print("\n6) BROWSER SEARCH '#4532':", d_search["items"])
    finally:
        srv.should_exit = True
        t.join(timeout=5)
        controller.playlist_managers = orig_pms
        controller.playlist_players = orig_pls


if __name__ == "__main__":
    run_visual_demo()
    print("\n" + "=" * 72)
    print("RUNNING ASSERTIONS...")
    print("=" * 72)
    unittest.main()
