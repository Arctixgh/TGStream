import asyncio

from pyrogram import Client
from pyrogram.enums import ButtonStyle
from pyrogram.errors import MessageDeleteForbidden, MessageIdInvalid
from pyrogram.types import CallbackQuery, Message

from tgstream.content import ALERT_TITLES
from tgstream.helpers.alerts import send_log_alert

from tgstream.helpers.restart import (
    get_restart_lock,
    is_restart_in_progress,
    mark_restart_in_progress,
    request_app_restart,
    save_restart_message,
)
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.filter_code import CustomFilters
from tgstream.utils.rich_styles import (
    FOOTER,
    H,
    LIST,
    LIST_ITEM,
    MESSAGE,
    P,
    edit_rich,
    reply_rich,
    send_rich,
)

LOGGER = get_logger("tgstream.handlers.restart")


def _build_confirm_restart_message():
    return MESSAGE(
        H("⚠️ Confirm Application Restart", size=2),
        P("You are about to restart the entire application."),
        P(
            "All active downloads, uploads, queues, background workers, "
            "and connected clients will be stopped and initialized again."
        ),
        FOOTER("Are you sure you want to continue?"),
    )


def _build_confirm_restart_keyboard():
    builder = ButtonBuilder()
    builder.data_button("🔄 Confirm Restart", "restart|confirm", style=ButtonStyle.PRIMARY)
    builder.data_button("✖️ Cancel", "restart|cancel", style=ButtonStyle.DANGER)
    return builder.build_menu(b_cols=2)


def _build_restarting_message():
    return MESSAGE(
        H("🔄 Application Restarting", size=2),
        P("The restart process has been initiated."),
        LIST([
            LIST_ITEM("Stopping active services..."),
            LIST_ITEM("Cleaning up background tasks..."),
            LIST_ITEM("Restarting application..."),
        ]),
    )


def _build_cancelled_message():
    return MESSAGE(
        H("✖️ Application Restart Cancelled", size=2),
        P("The restart operation was cancelled."),
        FOOTER("All running services remain active."),
    )


async def restart_cmd(client: Client, message: Message):
    user = message.from_user or message.sender_chat
    if not user or not CustomFilters.is_owner(user.id):
        return

    if is_restart_in_progress():
        await reply_rich(
            message,
            MESSAGE(
                H("🔄 Restart Already In Progress", size=2),
                P("The application is currently shutting down and restarting."),
            ),
        )
        return

    await reply_rich(
        message,
        _build_confirm_restart_message(),
        reply_markup=_build_confirm_restart_keyboard(),
    )


async def restart_callback(client: Client, cq: CallbackQuery):
    user = cq.from_user
    if not user or not CustomFilters.is_owner(user.id):
        await cq.answer("❌ You are not authorized to restart the application.", show_alert=True)
        return

    if not cq.message:
        await cq.answer("❌ Original message is unavailable.", show_alert=True)
        return

    data = cq.data or ""
    if data == "restart|cancel":
        if is_restart_in_progress():
            await cq.answer("🔄 Restart is already in progress.", show_alert=True)
            return
        await edit_rich(
            cq.message,
            _build_cancelled_message(),
            reply_markup=None,
        )
        await cq.answer("Restart cancelled.")
        return

    if data != "restart|confirm":
        await cq.answer()
        return

    lock = get_restart_lock()
    async with lock:
        if is_restart_in_progress():
            await cq.answer("🔄 Restart is already in progress.", show_alert=True)
            return
        mark_restart_in_progress(True)

    await cq.answer("🔄 Initiating full application restart...")

    chat_id = cq.message.chat.id
    try:
        await cq.message.delete()
    except (MessageDeleteForbidden, MessageIdInvalid):
        pass
    except Exception as exc:
        LOGGER.warning(f"Failed deleting restart confirmation message: {exc}")

    try:
        status_msg = await send_rich(
            client,
            chat_id,
            _build_restarting_message(),
        )
        bot_role = "helper" if client is ClientManager.helper else "main"
        save_restart_message(
            chat_id=status_msg.chat.id,
            message_id=status_msg.id,
            bot_role=bot_role,
            initiated_by=user.id,
        )
    except Exception as exc:
        mark_restart_in_progress(False)
        LOGGER.error(f"Failed sending/saving restart status message: {exc}")
        try:
            await send_rich(
                client,
                chat_id,
                MESSAGE(
                    H("❌ Restart Failed", size=2),
                    P(f"Could not initiate restart safely: {exc}"),
                ),
            )
        except Exception:
            pass
        return

    LOGGER.info(f"Full application restart requested by admin {user.id}")
    try:
        await asyncio.wait_for(
            send_log_alert(
                ALERT_TITLES["app_restart_initiated"],
                [
                    ("Source", f"Telegram ({'Helper Bot' if client is ClientManager.helper else 'Main Bot'})"),
                    ("Admin", user.id),
                ],
                level="WARNING",
                key="app_restart",
            ),
            timeout=2.0,
        )
    except Exception:
        pass
    request_app_restart()
