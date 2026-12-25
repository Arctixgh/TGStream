import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import tgstream.helpers.bot_profile as bot_profile
from tgstream.helpers.bot_profile import BotProfileConfigurator
from tgstream.helpers.tgstream_client import ClientManager


class TestBotProfileConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_scheduler_runs_worker_webhook_cleanup_in_background(self):
        started = asyncio.Event()
        never_finish = asyncio.Event()

        async def cleanup():
            started.set()
            await never_finish.wait()

        with patch.object(bot_profile, "_run_worker_webhook_cleanup", side_effect=cleanup):
            task = bot_profile.schedule_worker_webhook_cleanup()
            try:
                self.assertIs(task, bot_profile.schedule_worker_webhook_cleanup())
                await asyncio.wait_for(started.wait(), timeout=1)
                self.assertFalse(task.done())
            finally:
                await bot_profile.cancel_worker_webhook_cleanup()
                bot_profile._webhook_cleanup_task = None

        self.assertTrue(task.cancelled())

    async def test_worker_webhook_cleanup_only_deletes_configured_webhooks(self):
        with patch.object(
            bot_profile,
            "_call_worker_bot_api",
            side_effect=[
                {"ok": True, "result": {"url": "https://example.test/webhook"}},
                {"ok": True, "result": True},
                {"ok": True, "result": {"url": ""}},
            ],
        ) as api_call:
            removed = bot_profile._remove_worker_webhook("worker-token")

        self.assertTrue(removed)
        self.assertEqual(
            [call.args[1] for call in api_call.call_args_list],
            ["getWebhookInfo", "deleteWebhook", "getWebhookInfo"],
        )

        with patch.object(
            bot_profile,
            "_call_worker_bot_api",
            return_value={"ok": True, "result": {"url": ""}},
        ) as api_call:
            removed = bot_profile._remove_worker_webhook("worker-token")

        self.assertFalse(removed)
        api_call.assert_called_once_with("worker-token", "getWebhookInfo")

    async def test_scheduler_runs_profile_sync_in_background_and_deduplicates(self):
        started = asyncio.Event()
        never_finish = asyncio.Event()

        async def configure():
            started.set()
            await never_finish.wait()
            return {"success": True}

        with patch.object(bot_profile, "configure_bot_profiles", side_effect=configure):
            task = bot_profile.schedule_bot_profile_configuration()
            try:
                self.assertIs(task, bot_profile.schedule_bot_profile_configuration())
                await asyncio.wait_for(started.wait(), timeout=1)
                self.assertFalse(task.done())
            finally:
                await bot_profile.cancel_bot_profile_configuration()
                bot_profile._configuration_task = None

        self.assertTrue(task.cancelled())

    async def test_unchanged_name_is_logged_at_debug_not_info(self):
        client = SimpleNamespace(me=SimpleNamespace(username="profile_bot"))
        configurator = BotProfileConfigurator()

        with (
            patch.object(bot_profile.LOGGER, "info") as info_log,
            patch.object(bot_profile.LOGGER, "debug") as debug_log,
        ):
            updated = await configurator._update_bot_name(
                client,
                "Existing name",
                "Existing name",
            )

        self.assertFalse(updated)
        info_log.assert_not_called()
        debug_log.assert_called_once()

    async def test_background_sync_schedules_an_alert_for_bot_failures(self):
        result = {
            "success": True,
            "main": {"error": "Failed to update bio"},
            "helper": {},
            "workers": [],
        }

        with (
            patch.object(bot_profile, "configure_bot_profiles", new=AsyncMock(return_value=result)),
            patch.object(bot_profile, "schedule_log_alert") as schedule_alert,
        ):
            await bot_profile._run_profile_configuration()

        schedule_alert.assert_called_once()
        self.assertEqual(schedule_alert.call_args.kwargs["level"], "ERROR")
        self.assertIn("Failed to update bio", str(schedule_alert.call_args.args[1]))

    async def test_background_failure_alert_counts_omitted_bot_failures(self):
        result = {
            "success": True,
            "main": {},
            "helper": {},
            "workers": [
                {"worker_id": worker_id, "error": f"worker {worker_id} failed"}
                for worker_id in range(1, 8)
            ],
        }

        with (
            patch.object(bot_profile, "configure_bot_profiles", new=AsyncMock(return_value=result)),
            patch.object(bot_profile, "schedule_log_alert") as schedule_alert,
        ):
            await bot_profile._run_profile_configuration()

        details = schedule_alert.call_args.args[1]
        self.assertIn(("Failed bot count", 7), details)
        self.assertIn(("Additional failures omitted", 2), details)
        self.assertEqual(sum(label.startswith("Bot ") for label, _ in details), 5)

    async def test_current_profile_uses_default_bot_name_and_description(self):
        client = SimpleNamespace(
            me=SimpleNamespace(username="profile_bot"),
            get_bot_name=AsyncMock(return_value="Current name"),
            get_bot_info_short_description=AsyncMock(return_value="Current bio"),
            get_bot_info_description=AsyncMock(return_value="Current description"),
            get_chat_photos=AsyncMock(return_value=[]),
        )

        profile = await BotProfileConfigurator()._get_current_profile(client)

        self.assertEqual(profile, ("Current name", "Current bio", "Current description", False))
        client.get_bot_name.assert_awaited_once_with(language_code="")
        client.get_bot_info_short_description.assert_awaited_once_with(language_code="")
        client.get_bot_info_description.assert_awaited_once_with(language_code="")

    async def test_worker_profile_updates_name_bio_and_description_with_bot_methods(self):
        client = SimpleNamespace(
            me=SimpleNamespace(username="worker_bot"),
            set_bot_name=AsyncMock(return_value=True),
            set_bot_info_short_description=AsyncMock(return_value=True),
            set_bot_info_description=AsyncMock(return_value=True),
        )
        configurator = BotProfileConfigurator()
        configurator._get_current_profile = AsyncMock(
            return_value=(
                "Old worker name",
                "Old worker bio",
                "Old worker description",
                True,
            )
        )

        with patch.object(ClientManager, "multi_clients", {4: client}):
            results = await configurator._configure_worker_bots()

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["name_updated"])
        self.assertTrue(results[0]["bio_updated"])
        self.assertTrue(results[0]["description_updated"])
        client.set_bot_name.assert_awaited_once_with(
            "TGStream Worker 4",
            language_code="",
        )
        client.set_bot_info_short_description.assert_awaited_once_with(
            "TGStream worker bot for reliable media delivery.",
            language_code="",
        )
        client.set_bot_info_description.assert_awaited_once_with(
            "TGStream worker bot for reliable media delivery.",
            language_code="",
        )
