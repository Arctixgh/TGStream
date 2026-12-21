import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import tgstream
from tgstream.handlers import status as status_mod
from tgstream.utils.pro import SetInterval


class _FakeTask:
    def __init__(self):
        self.cancelled = False

    def done(self):
        return self.cancelled

    def cancel(self):
        self.cancelled = True


class TestAutoRefreshLifecycle(unittest.TestCase):
    def setUp(self):
        self.created_tasks = []

        def create_task(coro):
            coro.close()
            task = _FakeTask()
            self.created_tasks.append(task)
            return task

        self.loop_patch = patch.object(tgstream.loop, "create_task", side_effect=create_task)
        self.loop_patch.start()
        self.addCleanup(self.loop_patch.stop)

    def tearDown(self):
        for key in ((9001, 7001), (9001, 7002), (9002, 7001)):
            status_mod._cleanup_message(*key)

    def test_keyed_timer_is_idempotent_and_isolated_by_chat_and_message(self):
        first_key = (9001, 7001)
        second_key = (9002, 7001)
        action = AsyncMock()

        first = SetInterval.start_unique(first_key, 3, action)
        duplicate = SetInterval.start_unique(first_key, 3, action)
        second = SetInterval.start_unique(second_key, 3, action)

        self.assertIs(first, duplicate)
        self.assertIsNot(first, second)
        self.assertEqual(len(self.created_tasks), 2)

        first.cancel()
        self.assertIsNone(SetInterval.get(first_key))
        self.assertIs(SetInterval.get(second_key), second)

    def test_repeated_enable_reuses_timer_and_replacing_panel_cancels_old_timer(self):
        key = (9001, 7001)
        client = object()

        self.assertTrue(
            status_mod._set_message_auto_refresh(
                status_mod.dashboard_intervals,
                key,
                True,
                status_mod.auto_refresh_dashboard,
                client,
                *key,
            )
        )
        dashboard_timer = status_mod.dashboard_intervals[key]

        status_mod._set_message_auto_refresh(
            status_mod.dashboard_intervals,
            key,
            True,
            status_mod.auto_refresh_dashboard,
            client,
            *key,
        )
        self.assertIs(status_mod.dashboard_intervals[key], dashboard_timer)
        self.assertEqual(len(self.created_tasks), 1)

        status_mod._set_message_auto_refresh(
            status_mod.remote_intervals,
            key,
            True,
            status_mod.auto_update_remote,
            client,
            *key,
            -100777,
        )
        self.assertTrue(dashboard_timer.task.done())
        self.assertNotIn(key, status_mod.dashboard_intervals)
        self.assertIs(SetInterval.get(key), status_mod.remote_intervals[key])
        self.assertEqual(len(self.created_tasks), 2)

        old_remote_timer = status_mod.remote_intervals[key]
        status_mod._set_message_auto_refresh(
            status_mod.remote_intervals,
            key,
            True,
            status_mod.auto_update_remote,
            client,
            *key,
            -100888,
        )
        self.assertTrue(old_remote_timer.task.done())
        self.assertIsNot(status_mod.remote_intervals[key], old_remote_timer)
        self.assertEqual(len(self.created_tasks), 3)

    def test_deleted_message_cleans_its_timer_without_affecting_other_messages(self):
        deleted_key = (9001, 7001)
        active_key = (9001, 7002)
        client = SimpleNamespace(
            get_messages=AsyncMock(return_value=SimpleNamespace(empty=True))
        )
        status_mod._set_message_auto_refresh(
            status_mod.dashboard_intervals,
            deleted_key,
            True,
            status_mod.auto_refresh_dashboard,
            client,
            *deleted_key,
        )
        status_mod._set_message_auto_refresh(
            status_mod.dashboard_intervals,
            active_key,
            True,
            status_mod.auto_refresh_dashboard,
            client,
            *active_key,
        )

        asyncio.run(status_mod.auto_refresh_dashboard(client, *deleted_key))

        self.assertIsNone(SetInterval.get(deleted_key))
        self.assertIsNotNone(SetInterval.get(active_key))
        self.assertNotIn(deleted_key, status_mod.dashboard_intervals)

    def test_refresh_failure_cancels_timer_and_renders_auto_off(self):
        key = (9001, 7001)
        message = SimpleNamespace(empty=False)
        client = SimpleNamespace(get_messages=AsyncMock(return_value=message))
        auto_markup = object()
        off_markup = object()
        status_mod._set_message_auto_refresh(
            status_mod.dashboard_intervals,
            key,
            True,
            status_mod.auto_refresh_dashboard,
            client,
            *key,
        )

        async def run():
            with (
                patch.object(
                    status_mod,
                    "_dashboard_for_key",
                    side_effect=[("auto", auto_markup), ("off", off_markup)],
                ) as build_dashboard,
                patch.object(
                    status_mod,
                    "safe_edit",
                    new=AsyncMock(side_effect=[RuntimeError("edit failed"), None]),
                ) as safe_edit,
            ):
                await status_mod.auto_refresh_dashboard(client, *key)
                return build_dashboard, safe_edit

        build_dashboard, safe_edit = asyncio.run(run())

        self.assertIsNone(SetInterval.get(key))
        self.assertNotIn(key, status_mod.dashboard_intervals)
        self.assertEqual(
            [call.kwargs["auto"] for call in build_dashboard.call_args_list],
            [True, False],
        )
        self.assertIs(safe_edit.await_args.kwargs["reply_markup"], off_markup)

    def test_shutdown_cancels_keyed_timers_without_persisting_them(self):
        key = (9001, 7001)
        client = object()
        status_mod._set_message_auto_refresh(
            status_mod.dashboard_intervals,
            key,
            True,
            status_mod.auto_refresh_dashboard,
            client,
            *key,
        )
        interval = status_mod.dashboard_intervals[key]

        SetInterval.cancel_all()

        self.assertTrue(interval.task.done())
        self.assertIsNone(SetInterval.get(key))
        self.assertFalse(
            status_mod._set_message_auto_refresh(
                status_mod.dashboard_intervals,
                key,
                False,
                status_mod.auto_refresh_dashboard,
                client,
                *key,
            )
        )
        self.assertEqual(len(self.created_tasks), 1)

    def test_timer_can_cancel_itself_from_its_refresh_action(self):
        key = (9001, 7001)
        self.loop_patch.stop()
        holder = {}

        async def stop_timer():
            holder["timer"].cancel()

        timer = SetInterval.start_unique(key, 0.001, stop_timer)
        holder["timer"] = timer
        tgstream.loop.run_until_complete(timer.task)

        self.assertTrue(timer.task.done())
        self.assertIsNone(SetInterval.get(key))
