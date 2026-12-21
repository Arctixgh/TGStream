import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tgstream.config import Telegram
from tgstream.helpers import command_handlers
from tgstream.helpers.tgstream_client import ClientManager

from tgstream.helpers.command_handlers import (
    REACTIONS,
    global_command_reactor,
)
from tgstream.utils.filter_code import CustomFilters


class CommandReactionTests(unittest.TestCase):
    def test_reaction_handler_calls_message_react(self):
        async def run():
            message = SimpleNamespace(
                id=123,
                react=AsyncMock(return_value=True),
            )

            with patch(
                "tgstream.helpers.command_handlers.random.choice",
                return_value="👍",
            ):
                await global_command_reactor(None, message)

            message.react.assert_awaited_once_with(emoji="👍", big=True)

        asyncio.run(run())

    def test_reaction_lists_are_not_empty(self):
        self.assertTrue(REACTIONS)

    def test_reactions_default_to_enabled(self):
        self.assertTrue(Telegram.COMMAND_REACTIONS_ENABLED)

    def test_disabled_reactions_do_not_react(self):
        async def run():
            original = Telegram.COMMAND_REACTIONS_ENABLED
            try:
                Telegram.COMMAND_REACTIONS_ENABLED = False
                message = SimpleNamespace(
                    id=123,
                    react=AsyncMock(return_value=True),
                )

                await global_command_reactor(None, message)
                message.react.assert_not_awaited()
            finally:
                Telegram.COMMAND_REACTIONS_ENABLED = original

        asyncio.run(run())

    def test_reaction_filters_follow_bot_commands_and_permissions(self):
        main = SimpleNamespace(me=SimpleNamespace(username="mainbot"))
        helper = SimpleNamespace(me=SimpleNamespace(username="helperbot"))
        handler_map = {
            "main_control": (
                main,
                None,
                ["control", "c"],
                CustomFilters.authorized,
            ),
            "helper_load": (
                helper,
                None,
                "load",
                CustomFilters.owner,
            ),
        }
        main_filter = command_handlers._build_command_reaction_filter(handler_map, main)
        helper_filter = command_handlers._build_command_reaction_filter(handler_map, helper)

        async def matches(filter_, client, command, user_id):
            message = SimpleNamespace(
                text=command,
                caption=None,
                from_user=SimpleNamespace(id=user_id),
                sender_chat=None,
            )
            return await filter_(client, message)

        async def run():
            original_owner = Telegram.OWNER_ID
            original_authorized = list(Telegram.AUTHORIZED_USERS)
            try:
                Telegram.OWNER_ID = 10001
                Telegram.AUTHORIZED_USERS = [10002]
                self.assertFalse(await matches(main_filter, main, "/load", 10001))
                self.assertFalse(await matches(helper_filter, helper, "/control", 10001))
                self.assertTrue(await matches(helper_filter, helper, "/load", 10001))
                self.assertFalse(await matches(helper_filter, helper, "/load", 10002))
                self.assertTrue(await matches(main_filter, main, "/c", 10002))
            finally:
                Telegram.OWNER_ID = original_owner
                Telegram.AUTHORIZED_USERS = original_authorized

        asyncio.run(run())

    def test_register_bot_commands_sets_public_and_owner_scopes(self):
        async def run():
            main = SimpleNamespace(set_bot_commands=AsyncMock())
            helper = SimpleNamespace(set_bot_commands=AsyncMock())
            original_main = ClientManager.bot
            original_helper = ClientManager.helper
            original_owner = Telegram.OWNER_ID
            original_authorized = list(Telegram.AUTHORIZED_USERS)
            try:
                ClientManager.bot = main
                ClientManager.helper = helper
                Telegram.OWNER_ID = 10001
                Telegram.AUTHORIZED_USERS = [10002]
                await command_handlers.register_bot_commands()

                public_calls = [
                    call
                    for call in main.set_bot_commands.await_args_list
                    if isinstance(
                        getattr(call.kwargs.get("scope"), "chat_id", None),
                        type(None),
                    )
                ]
                self.assertGreaterEqual(len(public_calls), 1)
                self.assertEqual(main.set_bot_commands.await_count, 3)
                self.assertEqual(helper.set_bot_commands.await_count, 3)
            finally:
                ClientManager.bot = original_main
                ClientManager.helper = original_helper
                Telegram.OWNER_ID = original_owner
                Telegram.AUTHORIZED_USERS = original_authorized

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
