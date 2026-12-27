import asyncio
import gc
import shutil
import signal
from pathlib import Path
import pyrogram.utils
from traceback import format_exc

from pyrogram import idle

from . import (
    __version__,
    __title__,
    __author__,
    __license__,
    __copyright__,
    loop,
    controller,
)

from tgstream.logger import banner_bar, get_logger, reset_log_file
from tgstream.config import Telegram
from tgstream.content import ALERT_SERVICE_SHUTTING_DOWN
from tgstream.content import LOG_MESSAGES
from tgstream.content import ALERT_TITLES, UI_LABELS
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.helpers.web_server import start_web_server, stop_web_server
from tgstream.helpers.command_handlers import add_handlers, register_bot_commands
from tgstream.helpers.alerts import send_log_alert
from tgstream.helpers.bootup import send_bootup_notification
from tgstream.helpers.restart import (
    complete_pending_restart,
    get_shutdown_event,
    is_restart_requested,
    relaunch_process,
)
from tgstream.helpers.channel_setup import close_all_user_sessions
from tgstream.helpers.seek_preview import (
    clear_seek_preview_cache,
    start_seek_preview_cache_cleaner,
    stop_seek_preview_cache_cleaner,
)
from tgstream.helpers.bot_profile import (
    cancel_worker_webhook_cleanup,
    cancel_bot_profile_configuration,
    schedule_worker_webhook_cleanup,
    schedule_bot_profile_configuration,
)
from tgstream.helpers.storage import migrate_json_to_storage, reset_storage_cache
from tgstream.utils.pro import SetInterval


pyrogram.utils.MIN_CHANNEL_ID = -1009147483647
LOGGER = get_logger("tgstream.main")


async def start_services() -> None:
    reset_log_file()
    from tgstream.helpers.web_server import HLS_PATH
    hls_dir = Path(HLS_PATH)
    if hls_dir.exists():
        for entry in hls_dir.iterdir():
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
    bar = banner_bar()
    LOGGER.info(bar)
    LOGGER.info(f"{__title__} {__version__}")
    LOGGER.info(f"Author: {__author__} | License: {__license__}")
    LOGGER.info(f"{__copyright__}")
    LOGGER.info(bar)

    try:
        await asyncio.sleep(1.2)

        # 🔹 Start clients
        await ClientManager.start()
        await ClientManager.start_multi_clients()

        # Check and remove worker webhooks in the background without delaying startup.
        schedule_worker_webhook_cleanup()

        # Sync profiles in the background so it doesn't delay service startup.
        schedule_bot_profile_configuration()

        # 🔹 Web server
        loop.create_task(start_web_server())
        await asyncio.sleep(1.2)

        await start_seek_preview_cache_cleaner()
        
        add_handlers()
        await register_bot_commands()

        LOGGER.info_debug(
            LOG_MESSAGES["all_services_started"],
            workers=len(ClientManager.multi_clients),
            loads=ClientManager.work_loads,
            dc_map=ClientManager.client_dc_map,
        )
        
        
        await asyncio.to_thread(migrate_json_to_storage)
        active_channels = controller.load_channels(Telegram.CHANNELS)
        await controller.init_channels(active_channels)
        await ClientManager.check_channels_membership(active_channels)

        await controller.start()
        await send_bootup_notification()
        await complete_pending_restart()

        idle_task = asyncio.create_task(idle(), name="pyrogram_idle")
        shutdown_task = asyncio.create_task(
            get_shutdown_event().wait(),
            name="app_shutdown_wait",
        )
        _, pending = await asyncio.wait(
            {idle_task, shutdown_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            try:
                await task
            except BaseException:
                pass

    except Exception:
        err_trace = format_exc()
        LOGGER.error(f"{LOG_MESSAGES['startup_failed']}:\n{err_trace}")
        try:
            await asyncio.wait_for(
                send_log_alert(
                    ALERT_TITLES["startup_failed"],
                    [(UI_LABELS["error"], err_trace.strip().splitlines()[-1][:140])],
                    level="CRITICAL",
                ),
                timeout=2,
            )
        except Exception:
            pass


async def stop_services() -> None:
    # Prevent a second Ctrl+C from aborting cleanup mid-teardown
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except Exception:
        pass

    LOGGER.info_debug(
        LOG_MESSAGES["shutting_down"],
        active_tasks=len(asyncio.all_tasks()),
    )

    try:
        if Telegram.LOG_CHANNEL and ClientManager.helper:
            await asyncio.wait_for(
                send_log_alert(
                    ALERT_SERVICE_SHUTTING_DOWN,
                    [(UI_LABELS["status"], LOG_MESSAGES["stopping_services"])],
                    level="INFO",
                    chat_id=Telegram.LOG_CHANNEL,
                ),
                timeout=2,
            )
    except Exception:
        pass

    try:
        await cancel_worker_webhook_cleanup()
        await cancel_bot_profile_configuration()
        SetInterval.cancel_all()

        if controller:
            try:
                await asyncio.wait_for(controller.stop(), timeout=10)
            except asyncio.TimeoutError:
                LOGGER.warning(LOG_MESSAGES["timed_out_controller"])

        reset_storage_cache(notify=True)

        try:
            await asyncio.wait_for(close_all_user_sessions(), timeout=3)
        except Exception:
            pass

        try:
            await asyncio.wait_for(stop_web_server(), timeout=4)
        except asyncio.TimeoutError:
            LOGGER.warning(LOG_MESSAGES["timed_out_web"])

        await stop_seek_preview_cache_cleaner()
        await clear_seek_preview_cache()

        try:
            await asyncio.wait_for(ClientManager.stop(), timeout=10)
        except asyncio.TimeoutError:
            LOGGER.warning(LOG_MESSAGES["timed_out_clients"])

        await asyncio.sleep(0.1)

        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in pending:
            task.cancel()

        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=3,
                )
            except asyncio.TimeoutError:
                LOGGER.warning(LOG_MESSAGES["tasks_cancel_timeout"])

        LOGGER.info_debug(
            LOG_MESSAGES["stopped_cleanly"],
            pending_tasks=len(asyncio.all_tasks()),
        )

    except Exception:
        LOGGER.error(f"{LOG_MESSAGES['shutdown_error']}:\n{format_exc()}")
        
        
if __name__ == "__main__":
    try:
        loop.run_until_complete(start_services())

    except KeyboardInterrupt:
        LOGGER.info(LOG_MESSAGES["keyboard_interrupt"])

    except Exception:
        LOGGER.error(f"Unhandled exception:\n{format_exc()}")

    finally:
        loop.run_until_complete(stop_services())
        try:
            loop.run_until_complete(asyncio.sleep(0))
        except Exception:
            pass
        gc.collect()
        loop.close()
        if is_restart_requested():
            relaunch_process()