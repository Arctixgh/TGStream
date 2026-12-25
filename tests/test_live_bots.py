"""Optional live integration test against Main & Helper bots using TEST_USER_SESSION."""

import asyncio
import json
import os
import unittest
import urllib.request

from pyrogram import Client

from tgstream.config import Telegram

_SESSION_STR = os.environ.get("TEST_USER_SESSION", "").strip()


def _bot_username(token: str) -> str:
    url = f"https://api.telegram.org/bot{token}/getMe"
    with urllib.request.urlopen(url, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["result"]["username"]


@unittest.skipUnless(_SESSION_STR, "Set TEST_USER_SESSION to run live bot tests")
class TestLiveBots(unittest.TestCase):
    def test_main_and_helper_bot_commands_and_buttons(self):
        async def run():
            main_bot = _bot_username(Telegram.BOT_TOKEN)
            helper_bot = _bot_username(Telegram.HELPER_BOT_TOKEN)

            app = Client(
                "tgstream_live_test",
                api_id=Telegram.API_ID,
                api_hash=Telegram.API_HASH,
                session_string=_SESSION_STR,
                in_memory=True,
                no_updates=True,
            )

            async with app:
                me = await app.get_me()
                self.assertEqual(me.id, Telegram.OWNER_ID)

                async def send_and_wait(target: str, text: str, wait_sec: float = 10.0):
                    sent = await app.send_message(target, text)
                    reply = None
                    try:
                        deadline = asyncio.get_running_loop().time() + max(wait_sec, 10.0)
                        while asyncio.get_running_loop().time() < deadline:
                            await asyncio.sleep(0.5)
                            async for m in app.get_chat_history(target, limit=6):
                                if m.id > sent.id and m.from_user and m.from_user.is_bot:
                                    reply = m
                                    break
                            if reply is not None:
                                break
                    finally:
                        try:
                            await app.delete_messages(target, sent.id)
                        except Exception:
                            pass
                    return reply

                def get_rows(msg):
                    if not msg or not msg.reply_markup:
                        return []
                    return [
                        [(b.text, b.callback_data) for b in row]
                        for row in msg.reply_markup.inline_keyboard
                    ]

                def all_cbs(msg):
                    return [cb for row in get_rows(msg) for _, cb in row if cb]

                async def click(target: str, msg, cb: str, wait_sec: float = 2.0):
                    try:
                        await app.request_callback_answer(target, msg.id, cb, timeout=20)
                    except Exception:
                        await asyncio.sleep(wait_sec)
                    await asyncio.sleep(wait_sec)
                    return await app.get_messages(target, msg.id)

                async def cleanup_msg(target: str, msg):
                    if not msg:
                        return
                    cbs = all_cbs(msg)
                    close_cb = next((c for c in cbs if c.endswith("close") or c == "close_load"), None)
                    if close_cb:
                        try:
                            await app.request_callback_answer(target, msg.id, close_cb)
                            return
                        except Exception:
                            pass
                    try:
                        await app.delete_messages(target, msg.id)
                    except Exception:
                        pass

                # ── Main Bot Checks ──
                for cmd in ("/start", "/help", "/streams"):
                    m = await send_and_wait(main_bot, cmd, wait_sec=2.5)
                    self.assertIsNotNone(m, f"No reply from {main_bot} for {cmd}")
                    await cleanup_msg(main_bot, m)

                ctrl = await send_and_wait(main_bot, "/control", wait_sec=3.0)
                self.assertIsNotNone(ctrl)
                ctrl_cbs = all_cbs(ctrl)
                self.assertIn("remote_add_channel", ctrl_cbs)
                self.assertIn("remote_remove_list", ctrl_cbs)

                # Test Add Channel prompt -> Cancel
                add_prompt = await click(main_bot, ctrl, "remote_add_channel")
                self.assertIn("remote_add_cancel", all_cbs(add_prompt))
                ctrl = await click(main_bot, add_prompt, "remote_add_cancel")

                # Test per-channel remote & confirm remove -> cancel
                open_cb = next((c for c in all_cbs(ctrl) if c.startswith("remote_open:")), None)
                if open_cb:
                    cid = open_cb.split(":", 1)[1]
                    ch_page = await click(main_bot, ctrl, open_cb)
                    self.assertIn(f"remote_confirm:remove:{cid}", all_cbs(ch_page))
                    conf = await click(main_bot, ch_page, f"remote_confirm:remove:{cid}")
                    self.assertIn(f"confirm_cancel:{cid}", all_cbs(conf))
                    ch_page = await click(main_bot, conf, f"confirm_cancel:{cid}")
                    ctrl = await click(main_bot, ch_page, "remote_dashboard")

                # Test Remove Channel list -> ask -> refresh -> close
                rem_list = await click(main_bot, ctrl, "remote_remove_list")
                ask_cb = next((c for c in all_cbs(rem_list) if c.startswith("remote_remove:ask:")), None)
                if ask_cb:
                    ask_msg = await click(main_bot, rem_list, ask_cb)
                    self.assertIn("remote_remove:refresh", all_cbs(ask_msg))
                    rem_list = await click(main_bot, ask_msg, "remote_remove:refresh")
                await cleanup_msg(main_bot, rem_list)

                # Test /panel
                ppl = await send_and_wait(main_bot, "/panel", wait_sec=3.0)
                self.assertIsNotNone(ppl)
                self.assertIn("ppl|add|0", all_cbs(ppl))
                self.assertIn("ppl|remove_list|0", all_cbs(ppl))
                popen = next((c for c in all_cbs(ppl) if c.startswith("ppl|open|")), None)
                if popen:
                    cid = popen.split("|")[2]
                    p_ch = await click(main_bot, ppl, popen)
                    self.assertIn(f"ppl|remove_ask|{cid}", all_cbs(p_ch))
                    p_ask = await click(main_bot, p_ch, f"ppl|remove_ask|{cid}")
                    self.assertIn(f"ppl|remove_yes|{cid}", all_cbs(p_ask))
                    p_ch = await click(main_bot, p_ask, f"ppl|open|{cid}")
                    ppl = await click(main_bot, p_ch, f"ppl|back|{cid}")
                p_rlist = await click(main_bot, ppl, "ppl|remove_list|0")
                p_list_ask_cb = next(
                    (c for c in all_cbs(p_rlist) if c.startswith("ppl|remove_list_ask|")),
                    None,
                )
                if p_list_ask_cb:
                    p_list_ask = await click(main_bot, p_rlist, p_list_ask_cb)
                    self.assertIn("ppl|remove_list|0", all_cbs(p_list_ask))
                    p_rlist = await click(main_bot, p_list_ask, "ppl|remove_list|0")
                    self.assertIn("ppl|back|0", all_cbs(p_rlist))
                await cleanup_msg(main_bot, p_rlist)

                # Test origin-aware /jump picker -> remote_jump:<cid>:picker -> cancel -> back to /jump picker
                jmp = await send_and_wait(main_bot, "/jump", wait_sec=2.5)
                self.assertIsNotNone(jmp)
                jmp_pick_cb = next(
                    (c for c in all_cbs(jmp) if c.startswith("remote_jump:") and c.endswith(":picker")),
                    None,
                )
                if jmp_pick_cb:
                    jmp_cid = jmp_pick_cb.split(":")[1]
                    jmp_menu = await click(main_bot, jmp, jmp_pick_cb)
                    self.assertIn(f"remote_jump_cancel:{jmp_cid}", all_cbs(jmp_menu))
                    jmp = await click(main_bot, jmp_menu, f"remote_jump_cancel:{jmp_cid}")
                    self.assertIn(jmp_pick_cb, all_cbs(jmp))
                await cleanup_msg(main_bot, jmp)

                # Test no-arg channel commands
                for cmd in (
                    "/pause",
                    "/resume",
                    "/next",
                    "/prev",
                    "/skip",
                    "/jump",
                    "/seek",
                    "/seekpreview",
                    "/removechannel",
                ):
                    await asyncio.sleep(1.0)
                    m = await send_and_wait(main_bot, cmd, wait_sec=10.0)
                    self.assertIsNotNone(m, f"No reply from {main_bot} for {cmd}")
                    self.assertTrue(all_cbs(m), f"Expected channel picker buttons for {cmd}")
                    await cleanup_msg(main_bot, m)

                for cmd in ("/status", "/check"):
                    m = await send_and_wait(main_bot, cmd, wait_sec=20.0 if cmd == "/check" else 10.0)
                    self.assertIsNotNone(m, f"No reply from {main_bot} for {cmd}")
                    await cleanup_msg(main_bot, m)

                # ── Helper Bot Checks ──
                for cmd in ("/start", "/help", "/load", "/log", "/check"):
                    m = await send_and_wait(helper_bot, cmd, wait_sec=20.0 if cmd == "/check" else 10.0)
                    self.assertIsNotNone(m, f"No reply from {helper_bot} for {cmd}")
                    await cleanup_msg(helper_bot, m)

                spd = await send_and_wait(
                    helper_bot,
                    "/speed https://t.me/c/5647782801/109",
                    wait_sec=5.0,
                )
                self.assertIsNotNone(spd, f"No reply from {helper_bot} for /speed post link")
                await cleanup_msg(helper_bot, spd)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
