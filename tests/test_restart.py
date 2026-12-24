import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from pyrogram.errors import FloodWait

from tgstream.config import Telegram
from tgstream.handlers.restart import restart_callback, restart_cmd
from tgstream.helpers import restart as restart_helper
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.utils.filter_code import CustomFilters


class TestRestartCommandAndLifecycle(unittest.TestCase):
    def setUp(self):
        restart_helper.reset_restart_state()

    def tearDown(self):
        restart_helper.reset_restart_state()

    def test_owner_authorization_checks_owner_id_only(self):
        with (
            patch.object(Telegram, "OWNER_ID", 111),
            patch.object(Telegram, "AUTHORIZED_USERS", [444]),
        ):
            self.assertTrue(CustomFilters.is_owner(111))
            self.assertFalse(CustomFilters.is_owner(444))
            self.assertFalse(CustomFilters.is_owner(999))
            self.assertFalse(CustomFilters.is_owner(None))

            async def _check_filters():
                owner_upd = SimpleNamespace(from_user=SimpleNamespace(id=111), sender_chat=None)
                auth_upd = SimpleNamespace(from_user=SimpleNamespace(id=444), sender_chat=None)
                self.assertTrue(await CustomFilters.owner(None, owner_upd))
                self.assertFalse(await CustomFilters.owner(None, auth_upd))

            asyncio.run(_check_filters())

    def test_non_admin_cannot_initiate_or_confirm_restart(self):
        async def _run():
            with (
                patch.object(Telegram, "OWNER_ID", 111),
                patch.object(Telegram, "AUTHORIZED_USERS", [444]),
                patch("tgstream.handlers.restart.reply_rich", new=AsyncMock()) as mock_reply,
            ):
                msg = SimpleNamespace(from_user=SimpleNamespace(id=444), sender_chat=None)
                await restart_cmd(MagicMock(), msg)
                mock_reply.assert_not_awaited()

                cq = SimpleNamespace(
                    from_user=SimpleNamespace(id=444),
                    data="restart|confirm",
                    message=SimpleNamespace(chat=SimpleNamespace(id=10), id=20, delete=AsyncMock()),
                    answer=AsyncMock(),
                )
                await restart_callback(MagicMock(), cq)
                cq.answer.assert_awaited_once()
                self.assertTrue(cq.answer.call_args.kwargs.get("show_alert"))
                self.assertFalse(restart_helper.is_restart_requested())
                self.assertFalse(restart_helper.is_restart_in_progress())

        asyncio.run(_run())

    def test_admin_confirmation_and_cancel_flow(self):
        async def _run():
            with (
                patch.object(Telegram, "OWNER_ID", 111),
                patch("tgstream.handlers.restart.reply_rich", new=AsyncMock()) as mock_reply,
                patch("tgstream.handlers.restart.edit_rich", new=AsyncMock()) as mock_edit,
            ):
                msg = SimpleNamespace(from_user=SimpleNamespace(id=111), sender_chat=None)
                await restart_cmd(MagicMock(), msg)
                mock_reply.assert_awaited_once()
                kb = mock_reply.call_args.kwargs["reply_markup"]
                callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
                self.assertEqual(callbacks, ["restart|confirm", "restart|cancel"])

                cq = SimpleNamespace(
                    from_user=SimpleNamespace(id=111),
                    data="restart|cancel",
                    message=SimpleNamespace(chat=SimpleNamespace(id=10), id=20),
                    answer=AsyncMock(),
                )
                await restart_callback(MagicMock(), cq)
                mock_edit.assert_awaited_once()
                self.assertIsNone(mock_edit.call_args.kwargs["reply_markup"])
                self.assertFalse(restart_helper.is_restart_requested())
                self.assertFalse(restart_helper.is_restart_in_progress())

        asyncio.run(_run())

    def test_confirm_restart_saves_file_prevents_duplicates_and_triggers_shutdown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            restart_file = os.path.join(tmpdir, ".restartmessage")
            status_msg = SimpleNamespace(chat=SimpleNamespace(id=-100555), id=777)

            async def _run():
                client = MagicMock()
                with (
                    patch.object(Telegram, "OWNER_ID", 111),
                    patch.object(restart_helper, "RESTART_MESSAGE_FILE", restart_file),
                    patch("tgstream.handlers.restart.save_restart_message", side_effect=lambda **kw: restart_helper.save_restart_message(path=restart_file, **kw)),
                    patch("tgstream.handlers.restart.send_rich", new=AsyncMock(return_value=status_msg)) as mock_send,
                    patch("tgstream.handlers.restart.reply_rich", new=AsyncMock()) as mock_reply,
                ):
                    confirm_msg = SimpleNamespace(
                        chat=SimpleNamespace(id=-100555),
                        id=50,
                        delete=AsyncMock(),
                    )
                    cq = SimpleNamespace(
                        from_user=SimpleNamespace(id=111),
                        data="restart|confirm",
                        message=confirm_msg,
                        answer=AsyncMock(),
                    )
                    await restart_callback(client, cq)

                    confirm_msg.delete.assert_awaited_once()
                    mock_send.assert_awaited_once()
                    self.assertTrue(restart_helper.is_restart_in_progress())
                    self.assertTrue(restart_helper.is_restart_requested())
                    self.assertTrue(restart_helper.get_shutdown_event().is_set())

                    data = restart_helper.load_restart_message(restart_file)
                    self.assertIsNotNone(data)
                    self.assertEqual(data["chat_id"], -100555)
                    self.assertEqual(data["message_id"], 777)
                    self.assertEqual(data["bot"], "main")

                    # Duplicate click and duplicate /restart must be rejected
                    cq_dup = SimpleNamespace(
                        from_user=SimpleNamespace(id=111),
                        data="restart|confirm",
                        message=confirm_msg,
                        answer=AsyncMock(),
                    )
                    await restart_callback(client, cq_dup)
                    self.assertTrue(cq_dup.answer.call_args.kwargs.get("show_alert"))
                    self.assertEqual(mock_send.await_count, 1)

                    await restart_cmd(client, SimpleNamespace(from_user=SimpleNamespace(id=111), sender_chat=None))
                    mock_reply.assert_awaited_once()

            asyncio.run(_run())

    def test_complete_pending_restart_verifies_components_retries_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            restart_file = os.path.join(tmpdir, ".restartmessage")
            restart_helper.save_restart_message(
                chat_id=-100123,
                message_id=456,
                bot_role="main",
                initiated_by=111,
                path=restart_file,
            )

            bot = SimpleNamespace(
                is_connected=True,
                edit_message_text=AsyncMock(side_effect=[FloodWait(0), None]),
            )
            helper = SimpleNamespace(is_connected=True)

            async def _run():
                with (
                    patch.object(ClientManager, "bot", bot),
                    patch.object(ClientManager, "helper", helper),
                    patch.object(ClientManager, "user", None),
                    patch.object(ClientManager, "multi_clients", {1: MagicMock(), 2: MagicMock()}),
                    patch.object(ClientManager, "failed_workers", {}),
                    patch("tgstream.helpers.restart.web_server.is_web_server_running", return_value=True),
                ):
                    ok = await restart_helper.complete_pending_restart(
                        path=restart_file,
                        max_attempts=3,
                        retry_delay=0.01,
                    )
                    self.assertTrue(ok)
                    self.assertEqual(bot.edit_message_text.await_count, 2)
                    self.assertFalse(os.path.exists(restart_file))

            asyncio.run(_run())

    def test_complete_pending_restart_preserves_file_when_all_retries_fail(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            restart_file = os.path.join(tmpdir, ".restartmessage")
            restart_helper.save_restart_message(
                chat_id=-100123,
                message_id=456,
                bot_role="main",
                path=restart_file,
            )

            bot = SimpleNamespace(
                is_connected=True,
                edit_message_text=AsyncMock(side_effect=RuntimeError("Temporary network error")),
            )
            helper = SimpleNamespace(is_connected=True)

            async def _run():
                with (
                    patch.object(ClientManager, "bot", bot),
                    patch.object(ClientManager, "helper", helper),
                    patch.object(ClientManager, "multi_clients", {1: MagicMock()}),
                    patch("tgstream.helpers.restart.web_server.is_web_server_running", return_value=True),
                ):
                    ok = await restart_helper.complete_pending_restart(
                        path=restart_file,
                        max_attempts=2,
                        retry_delay=0.01,
                    )
                    self.assertFalse(ok)
                    self.assertEqual(bot.edit_message_text.await_count, 2)
                    self.assertTrue(os.path.exists(restart_file))

            asyncio.run(_run())

    def test_normal_startup_without_restartmessage_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_file = os.path.join(tmpdir, ".restartmessage")
            ok = asyncio.run(restart_helper.complete_pending_restart(path=missing_file))
            self.assertFalse(ok)

    def test_relaunch_process_uses_platform_replacement(self):
        with (
            patch.object(restart_helper.sys, "orig_argv", ["python", "-m", "tgstream"]),
            patch.object(restart_helper.os, "name", "posix"),
            patch.object(restart_helper.os, "execv") as mock_execv,
        ):
            restart_helper.relaunch_process()
            mock_execv.assert_called_once()
            args = mock_execv.call_args[0]
            self.assertEqual(args[1][1:], ["-m", "tgstream"])

        mock_proc = MagicMock()
        mock_proc.wait.side_effect = [KeyboardInterrupt(), 0]
        with (
            patch.object(restart_helper.sys, "orig_argv", ["python", "-m", "tgstream"]),
            patch.object(restart_helper.os, "name", "nt"),
            patch.object(restart_helper.subprocess, "Popen", return_value=mock_proc) as mock_popen,
            patch.object(restart_helper.sys, "exit", side_effect=SystemExit(0)) as mock_exit,
        ):
            with self.assertRaises(SystemExit):
                restart_helper.relaunch_process()
            mock_popen.assert_called_once()
            self.assertEqual(mock_proc.wait.call_count, 2)
            mock_exit.assert_called_once_with(0)

    def test_web_restart_two_step_code_order_and_verification(self):
        cid, first_code, second_code, first_bot = restart_helper.create_web_restart_challenge(ttl_seconds=60)
        self.assertEqual(len(first_code), 4)
        self.assertEqual(len(second_code), 4)
        self.assertTrue(first_code.isdigit())
        self.assertTrue(second_code.isdigit())
        self.assertIn(first_bot, ("main", "helper"))

        # Reversed order must be rejected
        if first_code != second_code:
            ok, _ = restart_helper.verify_web_restart_challenge(cid, f"{second_code}{first_code}")
            self.assertFalse(ok)

        # Correct order (Part 1 first, Part 2 second) succeeds and is single-use
        ok, reason = restart_helper.verify_web_restart_challenge(cid, f"{first_code} {second_code}")
        self.assertTrue(ok)
        self.assertEqual(reason, "OK")

        ok_reuse, _ = restart_helper.verify_web_restart_challenge(cid, f"{first_code}{second_code}")
        self.assertFalse(ok_reuse)

    def test_web_restart_endpoints_send_both_bot_codes_and_trigger_restart(self):
        from fastapi import HTTPException
        from tgstream.helpers import admin_web

        bot = SimpleNamespace(is_connected=True)
        helper = SimpleNamespace(is_connected=True)
        sent_calls = []

        async def _fake_send(client, chat_id, content, reply_markup=None):
            sent_calls.append((client, chat_id, content))
            return SimpleNamespace(chat=SimpleNamespace(id=chat_id), id=9001)

        async def _run():
            with (
                patch.object(Telegram, "OWNER_ID", 111),
                patch.object(ClientManager, "bot", bot),
                patch.object(ClientManager, "helper", helper),
                patch("tgstream.helpers.restart.send_rich", side_effect=_fake_send),
                patch("tgstream.helpers.restart.save_restart_message") as mock_save,
            ):
                req_data = await admin_web.admin_restart_request(_="admin")
                self.assertTrue(req_data["ok"])
                self.assertIn("challenge_id", req_data)
                self.assertNotIn("code", req_data)

                # Part 1 and Part 2 sent to OWNER_ID across both bots in randomized order
                self.assertEqual(len(sent_calls), 2)
                first_bot = restart_helper._web_challenges[req_data["challenge_id"]]["first_bot"]
                expected_first = helper if first_bot == "helper" else bot
                expected_second = bot if first_bot == "helper" else helper
                self.assertIs(sent_calls[0][0], expected_first)
                self.assertEqual(sent_calls[0][1], 111)
                self.assertIs(sent_calls[1][0], expected_second)
                self.assertEqual(sent_calls[1][1], 111)

                challenge_id = req_data["challenge_id"]
                expected_code = restart_helper._web_challenges[challenge_id]["code"]

                # Wrong code rejected with 403
                bad_code = "00000000" if expected_code != "00000000" else "99999999"
                with self.assertRaises(HTTPException) as ctx:
                    await admin_web.admin_restart_confirm(
                        admin_web.RestartConfirmPayload(challenge_id=challenge_id, code=bad_code),
                        _="admin",
                    )
                self.assertEqual(ctx.exception.status_code, 403)
                self.assertFalse(restart_helper.is_restart_in_progress())

                # Correct 8-digit code confirms and initiates restart
                ok_data = await admin_web.admin_restart_confirm(
                    admin_web.RestartConfirmPayload(challenge_id=challenge_id, code=expected_code),
                    _="admin",
                )
                self.assertTrue(ok_data["ok"])
                self.assertTrue(ok_data["restarting"])
                self.assertTrue(restart_helper.is_restart_in_progress())
                mock_save.assert_called_once()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
