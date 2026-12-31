import asyncio
import inspect
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import tgstream.handlers.admin_console as admin_console
from tgstream.handlers.admin_console import (
    MAX_CODE_FILE_BYTES,
    MAX_OUTPUT_CHARS,
    CodeFileInputError,
    _EVAL_NAMESPACES,
    _code_input,
    _clear_eval_namespace,
    _eval_namespace,
    _eval_session_key,
    _reply_console_output,
    _run_async_eval,
    _run_eval,
    _run_shell,
    aexec_cmd,
    clear_eval_cmd,
    eval_cmd,
    shell_cmd,
)


class AdminConsoleTests(unittest.TestCase):
    def test_console_commands_use_new_task(self):
        self.assertTrue(inspect.iscoroutinefunction(shell_cmd))
        self.assertTrue(inspect.iscoroutinefunction(eval_cmd))
        self.assertTrue(inspect.iscoroutinefunction(aexec_cmd))
        self.assertTrue(inspect.iscoroutinefunction(clear_eval_cmd))
        self.assertTrue(hasattr(shell_cmd, "__wrapped__"))
        self.assertTrue(hasattr(eval_cmd, "__wrapped__"))
        self.assertTrue(hasattr(aexec_cmd, "__wrapped__"))
        self.assertTrue(hasattr(clear_eval_cmd, "__wrapped__"))

    def test_eval_expression(self):
        self.assertEqual(_run_eval("2 + 3"), "5")

    def test_code_file_is_read_in_memory(self):
        async def run():
            content = b"print('from file')"
            message = SimpleNamespace(
                text="/eval",
                caption=None,
                reply_to_message=SimpleNamespace(
                    document=SimpleNamespace(
                        file_name="snippet.py",
                        file_size=len(content),
                    )
                ),
            )
            client = SimpleNamespace(
                download_media=AsyncMock(return_value=io.BytesIO(content))
            )

            result = await _code_input(client, message)
            client.download_media.assert_awaited_once_with(
                message.reply_to_message,
                in_memory=True,
            )
            return result

        self.assertEqual(asyncio.run(run()), "print('from file')")

    def test_code_file_with_command_caption_is_read_in_memory(self):
        async def run():
            content = b"print('caption file')"
            message = SimpleNamespace(
                text=None,
                caption="/aexec",
                document=SimpleNamespace(
                    file_name="caption_snippet.py",
                    file_size=len(content),
                ),
                reply_to_message=None,
            )
            client = SimpleNamespace(
                download_media=AsyncMock(return_value=io.BytesIO(content))
            )

            result = await _code_input(client, message)
            client.download_media.assert_awaited_once_with(message, in_memory=True)
            return result

        self.assertEqual(asyncio.run(run()), "print('caption file')")

    def test_code_file_rejects_oversized_download_content(self):
        async def run():
            message = SimpleNamespace(
                text="/eval",
                caption=None,
                reply_to_message=SimpleNamespace(
                    document=SimpleNamespace(file_name="large.txt", file_size=None)
                ),
            )
            content = b"x" * (MAX_CODE_FILE_BYTES + 1)
            client = SimpleNamespace(
                download_media=AsyncMock(return_value=io.BytesIO(content))
            )

            with self.assertRaises(CodeFileInputError):
                await _code_input(client, message)

        asyncio.run(run())

    def test_code_file_rejects_unsupported_extensions(self):
        async def run():
            message = SimpleNamespace(
                text="/eval",
                caption=None,
                reply_to_message=SimpleNamespace(
                    document=SimpleNamespace(file_name="payload.zip", file_size=10)
                ),
            )
            client = SimpleNamespace(download_media=AsyncMock())

            with self.assertRaises(CodeFileInputError):
                await _code_input(client, message)
            client.download_media.assert_not_awaited()

        asyncio.run(run())

    def test_code_file_rejects_oversized_documents_before_download(self):
        async def run():
            message = SimpleNamespace(
                text="/eval",
                caption=None,
                reply_to_message=SimpleNamespace(
                    document=SimpleNamespace(
                        file_name="large.py",
                        file_size=MAX_CODE_FILE_BYTES + 1,
                    )
                ),
            )
            client = SimpleNamespace(download_media=AsyncMock())

            with self.assertRaises(CodeFileInputError):
                await _code_input(client, message)
            client.download_media.assert_not_awaited()

        asyncio.run(run())

    def test_inline_code_takes_priority_over_replied_file(self):
        async def run():
            message = SimpleNamespace(
                text="/eval print('inline')",
                caption=None,
                reply_to_message=SimpleNamespace(
                    document=SimpleNamespace(file_name="snippet.py", file_size=10)
                ),
            )
            client = SimpleNamespace(download_media=AsyncMock())

            result = await _code_input(client, message)
            client.download_media.assert_not_awaited()
            return result

        self.assertEqual(asyncio.run(run()), "print('inline')")

    def test_eval_namespace_persists_per_chat_with_initial_context(self):
        first_message = SimpleNamespace(
            id=123,
            from_user=SimpleNamespace(id=456),
            sender_chat=None,
            chat=SimpleNamespace(id=789),
        )
        next_message = SimpleNamespace(
            id=124,
            from_user=SimpleNamespace(id=456),
            sender_chat=None,
            chat=SimpleNamespace(id=789),
        )
        other_user_message = SimpleNamespace(
            id=125,
            from_user=SimpleNamespace(id=457),
            sender_chat=None,
            chat=SimpleNamespace(id=789),
        )
        key = _eval_session_key(first_message)

        try:
            namespace = _eval_namespace("client", first_message)
            self.assertEqual(_run_eval("saved_value = 41", namespace=namespace), "")

            refreshed = _eval_namespace("new-client", next_message)
            self.assertIs(refreshed, namespace)
            self.assertEqual(_run_eval("saved_value + 1", namespace=refreshed), "42")
            self.assertEqual(refreshed["message"].id, 124)
            self.assertEqual(refreshed["client"], "new-client")

            shared = _eval_namespace("another-client", other_user_message)
            self.assertIs(shared, namespace)
            self.assertEqual(_run_eval("saved_value", namespace=shared), "41")
            self.assertEqual(shared["user"].id, 457)

            other_chat_message = SimpleNamespace(
                id=126,
                from_user=SimpleNamespace(id=456),
                sender_chat=None,
                chat=SimpleNamespace(id=790),
            )
            isolated = _eval_namespace("isolated-client", other_chat_message)
            self.assertIsNot(isolated, namespace)
            self.assertIn("NameError", _run_eval("saved_value", namespace=isolated))
            _clear_eval_namespace(_eval_session_key(other_chat_message))
            self.assertTrue(_clear_eval_namespace(key))
            self.assertNotIn(key, _EVAL_NAMESPACES)
        finally:
            _clear_eval_namespace(key)

    def test_async_eval_uses_current_message_on_each_persistent_run(self):
        async def run():
            key = 791
            _clear_eval_namespace(key)
            first_message = SimpleNamespace(
                id=1,
                from_user=SimpleNamespace(id=456),
                sender_chat=None,
                chat=SimpleNamespace(id=key),
                reply_text=AsyncMock(),
            )
            second_message = SimpleNamespace(
                id=2,
                from_user=SimpleNamespace(id=456),
                sender_chat=None,
                chat=SimpleNamespace(id=key),
                reply_text=AsyncMock(),
            )
            first_client = SimpleNamespace(name="first")
            second_client = SimpleNamespace(name="second")

            try:
                namespace = _eval_namespace(first_client, first_message)
                await _run_async_eval(
                    "saved_value = 41\nawait message.reply_text('Hello')",
                    namespace,
                )

                refreshed = _eval_namespace(second_client, second_message)
                self.assertIs(refreshed, namespace)
                await _run_async_eval(
                    "saved_value += 1\nawait message.reply_text('Hello')",
                    refreshed,
                )

                first_message.reply_text.assert_awaited_once_with("Hello")
                second_message.reply_text.assert_awaited_once_with("Hello")
                self.assertEqual(refreshed["saved_value"], 42)
                self.assertIs(refreshed["message"], second_message)
                self.assertIs(refreshed["client"], second_client)
                self.assertIs(refreshed["user"], second_message.from_user)
                self.assertIs(refreshed["chat"], second_message.chat)
            finally:
                _clear_eval_namespace(key)

        asyncio.run(run())

    def test_eval_statement(self):
        self.assertIn("hello", _run_eval("print('hello')"))

    def test_async_eval_supports_top_level_await_expression(self):
        result = asyncio.run(
            _run_async_eval(
                "await asyncio.sleep(0, result=42)",
                {"asyncio": asyncio},
            )
        )

        self.assertEqual(result, "42")

    def test_async_eval_supports_await_in_statements(self):
        result = asyncio.run(
            _run_async_eval(
                "import asyncio\nawait asyncio.sleep(0)\nprint('done')"
            )
        )

        self.assertEqual(result, "done\n")

    def test_eval_error_is_reported(self):
        self.assertIn("NameError", _run_eval("missing_name"))

    def test_eval_worker_uses_provided_event_loop(self):
        async def run():
            loop = asyncio.get_running_loop()
            return await asyncio.to_thread(
                _run_eval,
                "import asyncio; print(asyncio.get_event_loop().is_running())",
                loop,
            )

        self.assertEqual(asyncio.run(run()).strip(), "True")

    def test_shell_command_returns_output(self):
        result = _run_shell("python -c \"print('tgstream-ok')\"")
        self.assertIn("tgstream-ok", result)

    def test_long_eval_output_is_sent_as_a_document(self):
        async def run():
            client = SimpleNamespace(send_document=AsyncMock())
            message = SimpleNamespace(chat=SimpleNamespace(id=1), id=2)
            output = "x" * (MAX_OUTPUT_CHARS + 1)

            await _reply_console_output(client, message, "Result", output)

            sent = client.send_document.await_args.kwargs
            self.assertEqual(sent["document"].getvalue(), output.encode("utf-8"))
            self.assertEqual(sent["document"].name, "eval_output.txt")
            self.assertEqual(sent["reply_to_message_id"], message.id)

        asyncio.run(run())

    def test_long_shell_output_is_sent_as_a_document(self):
        async def run():
            client = SimpleNamespace(send_document=AsyncMock())
            message = SimpleNamespace(
                from_user=SimpleNamespace(id=1),
                sender_chat=None,
                text="/cmd long-command",
                caption=None,
                chat=SimpleNamespace(id=2),
                id=3,
            )
            output = "x" * (MAX_OUTPUT_CHARS + 1)
            with (
                patch.object(admin_console.CustomFilters, "is_owner", return_value=True),
                patch.object(admin_console, "_run_shell", return_value=output),
            ):
                await admin_console.shell_cmd.__wrapped__(client, message)

            sent = client.send_document.await_args.kwargs
            self.assertEqual(sent["document"].getvalue(), output.encode("utf-8"))
            self.assertEqual(sent["document"].name, "shell_output.txt")
            self.assertEqual(sent["reply_to_message_id"], message.id)

        asyncio.run(run())

    def test_shell_aliases_include_cmd(self):
        from tgstream.helpers.command_handlers import BotCommands

        self.assertIn("cmd", BotCommands.ShellCommand)
        self.assertIn("shell", BotCommands.ShellCommand)
