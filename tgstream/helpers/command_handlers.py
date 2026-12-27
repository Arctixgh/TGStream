import random

from pyrogram import Client, filters, types
from pyrogram.types import Message
from pyrogram.handlers import MessageHandler, CallbackQueryHandler

from tgstream.handlers.start import (
    start_handler_main,
    start_handler_helper,
    start_handler_worker,
    help_handler_main,
    help_handler_helper,
    help_callback,
)

from tgstream.handlers.speed import speed_test_cmd
from tgstream.content import HELPER_COMMANDS, MAIN_COMMANDS, WORKER_COMMANDS

from tgstream.handlers.playlist import (
    cmd_playlist_panel,
    playlist_panel_callback,
)

from tgstream.handlers.ask import (
    name_handler,
    upload_handler,
    confirm_handler,
)

from tgstream.handlers.status import (
    status_cmd,
    control_cmd,
    streams_cmd,
    pause_cmd,
    resume_cmd,
    next_cmd,
    prev_cmd,
    skip_cmd,
    jump_cmd,
    queuenext_cmd,
    seek_cmd,
    seekpreview_cmd,
    schedule_cmd,
    log_cmd,
    log_callback,
    addchannel_cmd,
    removechannel_cmd,
    removechannel_callback,
    check_cmd,
    check_callback,
    status_callback,
    control_callback,
)

from tgstream.handlers.load import (
    load_handler,
    refresh_handler,
    toggle_auto_update,
    close_load_handler,
)
from tgstream.handlers.restart import restart_cmd, restart_callback

from tgstream.helpers.tgstream_client import ClientManager
from tgstream.config import Telegram
from tgstream.logger import get_logger
from tgstream.utils.filter_code import CustomFilters

LOGGER = get_logger("tgstream.commands")


REACTIONS = [
    "👍", "👎", "❤", "🔥", "🥰", "👏", "😁", "🤔", "🤯", "😱",
    "🤬", "😢", "🎉", "🤩", "🤮", "💩", "🙏", "👌", "🕊", "🤡",
    "🥱", "🥴", "😍", "🐳", "❤‍🔥", "🌚", "🌭", "💯", "🤣", "⚡",
    "🍌", "🏆", "💔", "🤨", "😐", "🍓", "🍾", "💋", "😈",
    "😴", "😭", "🤓", "👻", "👨‍💻", "👀", "🎃", "🙈", "😇", "😨",
    "🤝", "✍", "🤗", "🫡", "🎅", "🎄", "☃", "💅", "🤪", "🗿",
    "🆒", "💘", "🙉", "🦄", "😘", "💊", "🙊", "😎", "👾", "🤷‍♂️",
    "🤷", "🤷‍♀️", "😡",
]

async def global_command_reactor(client: Client, message: Message):
    if not Telegram.COMMAND_REACTIONS_ENABLED:
        return

    try:
        await message.react(emoji=random.choice(REACTIONS), big=True)
    except Exception as e:
        LOGGER.debug(f"Reaction failed for msg {message.id}: {e}")


def _build_command_reaction_filter(command_handlers, target_client):
    reaction_filter = None
    for client, _, command_name, custom_filter in command_handlers.values():
        if client is not target_client:
            continue

        command_filter = filters.command(command_name, case_sensitive=False)
        if custom_filter:
            command_filter &= custom_filter
        reaction_filter = (
            command_filter
            if reaction_filter is None
            else reaction_filter | command_filter
        )
    return reaction_filter


class BotCommands:
    StartCommand = "start"
    HelpCommand = "help"
    PanelCommand = ["panel", "p"]
    StatusCommand = ["status", "s"]
    ControlCommand = ["control", "c"]
    StreamsCommand = ["streams", "hls"]
    PauseCommand = "pause"
    ResumeCommand = "resume"
    NextCommand = "next"
    PrevCommand = "prev"
    SkipCommand = "skip"
    JumpCommand = "jump"
    QueueNextCommand = ["queuenext", "qnext"]
    SeekCommand = "seek"
    SeekPreviewCommand = "seekpreview"
    ScheduleCommand = "schedule"
    SpeedCommand = "speed"
    LoadCommand = "load"
    LogCommand = "log"
    AddChannelCommand = "addchannel"
    RemoveChannelCommand = "removechannel"
    CheckCommand = ["check", "access"]
    AskCommand = "ask"
    UploadCommand = "upload"
    ConfirmCommand = "confirm"
    RestartCommand = "restart"


def add_handlers():
    main = ClientManager.bot
    helper = ClientManager.helper

    if not main or not helper:
        raise RuntimeError("Clients not initialized yet")

    command_handlers = {
        # ── Main Bot (Playlist & Playback Control) ──
        "start_main": (main, start_handler_main, BotCommands.StartCommand, filters.private),
        "help_main": (main, help_handler_main, BotCommands.HelpCommand, filters.private),
        "playlist_panel": (main, cmd_playlist_panel, BotCommands.PanelCommand, CustomFilters.authorized),
        "status_main": (main, status_cmd, BotCommands.StatusCommand, CustomFilters.authorized),
        "control_main": (main, control_cmd, BotCommands.ControlCommand, CustomFilters.authorized),
        "streams_main": (main, streams_cmd, BotCommands.StreamsCommand, CustomFilters.authorized),
        "pause_main": (main, pause_cmd, BotCommands.PauseCommand, CustomFilters.authorized),
        "resume_main": (main, resume_cmd, BotCommands.ResumeCommand, CustomFilters.authorized),
        "next_main": (main, next_cmd, BotCommands.NextCommand, CustomFilters.authorized),
        "prev_main": (main, prev_cmd, BotCommands.PrevCommand, CustomFilters.authorized),
        "skip_main": (main, skip_cmd, BotCommands.SkipCommand, CustomFilters.authorized),
        "jump_main": (main, jump_cmd, BotCommands.JumpCommand, CustomFilters.authorized),
        "queuenext_main": (main, queuenext_cmd, BotCommands.QueueNextCommand, CustomFilters.authorized),
        "seek_main": (main, seek_cmd, BotCommands.SeekCommand, CustomFilters.authorized),
        "seekpreview_main": (main, seekpreview_cmd, BotCommands.SeekPreviewCommand, CustomFilters.authorized),
        "schedule_main": (main, schedule_cmd, BotCommands.ScheduleCommand, CustomFilters.authorized),
        "addchannel_main": (main, addchannel_cmd, BotCommands.AddChannelCommand, CustomFilters.owner),
        "removechannel_main": (main, removechannel_cmd, BotCommands.RemoveChannelCommand, CustomFilters.owner),
        "check_main": (main, check_cmd, BotCommands.CheckCommand, CustomFilters.authorized),
        "restart_main": (main, restart_cmd, BotCommands.RestartCommand, CustomFilters.owner),

        # ── Helper Bot (Worker & System Diagnostics) ─
        "start_helper": (helper, start_handler_helper, BotCommands.StartCommand, filters.private),
        "help_helper": (helper, help_handler_helper, BotCommands.HelpCommand, filters.private),
        "load": (helper, load_handler, BotCommands.LoadCommand, CustomFilters.owner),
        "speed": (helper, speed_test_cmd, BotCommands.SpeedCommand, CustomFilters.owner),
        "log": (helper, log_cmd, BotCommands.LogCommand, CustomFilters.owner),
        "check_helper": (helper, check_cmd, BotCommands.CheckCommand, CustomFilters.owner),
        "ask": (helper, name_handler, BotCommands.AskCommand, CustomFilters.authorized),
        "upload": (helper, upload_handler, BotCommands.UploadCommand, CustomFilters.authorized),
        "confirm": (helper, confirm_handler, BotCommands.ConfirmCommand, CustomFilters.authorized),
        "restart_helper": (helper, restart_cmd, BotCommands.RestartCommand, CustomFilters.owner),
    }

    workers = list(ClientManager.multi_clients.items())
    for cid, worker in workers:
        command_handlers[f"start_worker_{cid}"] = (
            worker,
            start_handler_worker,
            BotCommands.StartCommand,
            filters.private,
        )

    for client in (main, helper, *(worker for _, worker in workers)):
        reaction_filter = _build_command_reaction_filter(command_handlers, client)
        if reaction_filter is not None:
            client.add_handler(
                MessageHandler(global_command_reactor, filters=reaction_filter),
                group=-1,
            )

    for client, handler_func, command_name, custom_filter in command_handlers.values():
        flt = filters.command(command_name, case_sensitive=False)
        if custom_filter:
            flt &= custom_filter

        client.add_handler(
            MessageHandler(
                handler_func,
                filters=flt,
            )
        )

    callback_handlers = {
        # ── Main Bot Callbacks ───────────────────
        "help_main_cb": (main, r"^(help|help_back)$", help_callback, None),
        "playlist_cb": (main, r"^ppl\|", playlist_panel_callback, CustomFilters.authorized),
        "status_main_cb": (main, r"^status_", status_callback, CustomFilters.authorized),
        "control_main_cb": (main, r"^remote_|^confirm_", control_callback, CustomFilters.authorized),
        "check_main_cb": (main, r"^check_cb:", check_callback, CustomFilters.authorized),
        "removech_main_cb": (main, r"^removech_cb:", removechannel_callback, CustomFilters.owner),
        "restart_main_cb": (main, r"^restart\|", restart_callback, None),

        # ── Helper Bot Callbacks ─────────────────
        "help_helper_cb": (helper, r"^(help|help_back)$", help_callback, None),
        "refresh_cb": (helper, r"^refresh_load$", refresh_handler, CustomFilters.owner),
        "auto_update_cb": (helper, r"^toggle_auto_update$", toggle_auto_update, CustomFilters.owner),
        "close_load_cb": (helper, r"^close_load$", close_load_handler, CustomFilters.owner),
        "log_cb": (helper, r"^log_cb:", log_callback, CustomFilters.owner),
        "check_helper_cb": (helper, r"^check_cb:", check_callback, CustomFilters.owner),
        "restart_helper_cb": (helper, r"^restart\|", restart_callback, None),
    }

    for client, pattern, handler_func, custom_filter in callback_handlers.values():
        flt = filters.regex(pattern)
        if custom_filter:
            flt &= custom_filter

        client.add_handler(
            CallbackQueryHandler(
                handler_func,
                filters=flt,
            )
        )


async def register_bot_commands() -> None:
    """Publish Telegram '/' command menus on both Main and Helper bots."""
    main = ClientManager.bot
    helper = ClientManager.helper

    public_main_menu = [
        types.BotCommand("start", MAIN_COMMANDS["start"]),
        types.BotCommand("help", MAIN_COMMANDS["help"]),
    ]

    authorized_main_menu = public_main_menu + [
        types.BotCommand("panel", MAIN_COMMANDS["panel"]),
        types.BotCommand("status", MAIN_COMMANDS["status"]),
        types.BotCommand("control", MAIN_COMMANDS["control"]),
        types.BotCommand("streams", MAIN_COMMANDS["streams"]),
        types.BotCommand("pause", MAIN_COMMANDS["pause"]),
        types.BotCommand("resume", MAIN_COMMANDS["resume"]),
        types.BotCommand("next", MAIN_COMMANDS["next"]),
        types.BotCommand("prev", MAIN_COMMANDS["prev"]),
        types.BotCommand("skip", MAIN_COMMANDS["skip"]),
        types.BotCommand("jump", MAIN_COMMANDS["jump"]),
        types.BotCommand("queuenext", MAIN_COMMANDS["queuenext"]),
        types.BotCommand("seek", MAIN_COMMANDS["seek"]),
        types.BotCommand("seekpreview", MAIN_COMMANDS["seekpreview"]),
        types.BotCommand("schedule", MAIN_COMMANDS["schedule"]),
        types.BotCommand("check", MAIN_COMMANDS["check"]),
    ]

    owner_main_menu = authorized_main_menu + [
        types.BotCommand("addchannel", MAIN_COMMANDS["addchannel"]),
        types.BotCommand("removechannel", MAIN_COMMANDS["removechannel"]),
        types.BotCommand("restart", MAIN_COMMANDS["restart"]),
    ]

    public_helper_menu = [
        types.BotCommand("start", HELPER_COMMANDS["start"]),
        types.BotCommand("help", HELPER_COMMANDS["help"]),
    ]

    authorized_helper_menu = public_helper_menu + [
        types.BotCommand("check", HELPER_COMMANDS["check"]),
        types.BotCommand("ask", HELPER_COMMANDS["ask"]),
        types.BotCommand("upload", HELPER_COMMANDS["upload"]),
        types.BotCommand("confirm", HELPER_COMMANDS["confirm"]),
    ]

    owner_helper_menu = authorized_helper_menu + [
        types.BotCommand("load", HELPER_COMMANDS["load"]),
        types.BotCommand("speed", HELPER_COMMANDS["speed"]),
        types.BotCommand("log", HELPER_COMMANDS["log"]),
        types.BotCommand("restart", HELPER_COMMANDS["restart"]),
    ]

    try:
        LOGGER.info("📝 Updating Bot Commands...")

        if main:
            await main.set_bot_commands(
                public_main_menu,
                scope=types.BotCommandScopeDefault(),
            )
        if helper:
            await helper.set_bot_commands(
                public_helper_menu,
                scope=types.BotCommandScopeDefault(),
            )

        worker_menu = [types.BotCommand("start", WORKER_COMMANDS["start"])]
        for cid, worker in ClientManager.multi_clients.items():
            try:
                await worker.set_bot_commands(
                    worker_menu,
                    scope=types.BotCommandScopeDefault(),
                )
            except Exception as e:
                LOGGER.warning(f"⚠️ Could not set commands for worker {cid}: {e}")

        chat_ids = set(Telegram.AUTHORIZED_USERS)
        if Telegram.OWNER_ID:
            chat_ids.add(Telegram.OWNER_ID)

        for chat_id in chat_ids:
            is_owner = CustomFilters.is_owner(chat_id)
            try:
                if main:
                    await main.set_bot_commands(
                        owner_main_menu if is_owner else authorized_main_menu,
                        scope=types.BotCommandScopeChat(chat_id=chat_id),
                    )
                if helper:
                    await helper.set_bot_commands(
                        owner_helper_menu if is_owner else authorized_helper_menu,
                        scope=types.BotCommandScopeChat(chat_id=chat_id),
                    )
            except Exception as e:
                LOGGER.warning(
                    f"⚠️ Could not set commands for chat {chat_id}: {e}"
                )

        LOGGER.info("✅ Commands Updated: Public vs Authorized/Owner scopes set!")
    except Exception as e:
        LOGGER.warning(f"Failed to register bot command menus: {e}")
