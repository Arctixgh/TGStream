import random

from pyrogram import Client, filters, types
from pyrogram.handlers import EditedMessageHandler, MessageHandler, CallbackQueryHandler
from pyrogram.types import Message

from tgstream.handlers.start import (
    help_callback,
    help_handler_helper,
    help_handler_main,
    start_handler_helper,
    start_handler_main,
    start_handler_worker,
)

from tgstream.content import HELPER_COMMANDS, MAIN_COMMANDS, WORKER_COMMANDS
from tgstream.handlers.ask import confirm_handler, name_handler, upload_handler
from tgstream.handlers.load import (
    close_load_handler,
    load_handler,
    refresh_handler,
    toggle_auto_update,
)
from tgstream.handlers.playlist import cmd_playlist_panel, playlist_panel_callback
from tgstream.handlers.restart import restart_callback, restart_cmd
from tgstream.handlers.speed import speed_test_cmd
from tgstream.handlers.status import (
    addchannel_cmd,
    check_cmd,
    check_callback,
    control_callback,
    control_cmd,
    jump_cmd,
    log_callback,
    log_cmd,
    next_cmd,
    pause_cmd,
    prev_cmd,
    queuenext_cmd,
    removechannel_callback,
    removechannel_cmd,
    resume_cmd,
    schedule_cmd,
    seek_cmd,
    seekpreview_cmd,
    skip_cmd,
    status_callback,
    status_cmd,
    streams_cmd,
)
from tgstream.handlers.admin_console import (
    aexec_cmd,
    clear_eval_cmd,
    eval_cmd,
    shell_cmd,
)
from tgstream.config import Telegram
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.utils.filter_code import CustomFilters

LOGGER = get_logger("tgstream.commands")

EDITABLE_COMMANDS = frozenset({"eval_helper", "aexec_helper"})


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


def _with_custom_filter(command_filter, custom_filter):
    return command_filter & custom_filter if custom_filter else command_filter


def _command_filter(command_name, custom_filter):
    command_filter = filters.command(command_name, case_sensitive=False)
    return _with_custom_filter(command_filter, custom_filter)


def _build_command_reaction_filter(command_handlers, target_client):
    reaction_filter = None
    for client, _, command_name, custom_filter in command_handlers.values():
        if client is not target_client:
            continue

        command_filter = _command_filter(command_name, custom_filter)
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
    ShellCommand = ["shell", "cmd"]
    EvalCommand = "eval"
    AsyncEvalCommand = "aexec"
    ClearEvalCommand = "clear"


def _build_command_handlers(main, helper, workers):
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
        "shell_helper": (helper, shell_cmd, BotCommands.ShellCommand, CustomFilters.owner),
        "eval_helper": (helper, eval_cmd, BotCommands.EvalCommand, CustomFilters.owner),
        "aexec_helper": (helper, aexec_cmd, BotCommands.AsyncEvalCommand, CustomFilters.owner),
        "clear_eval_helper": (helper, clear_eval_cmd, BotCommands.ClearEvalCommand, CustomFilters.owner),
        "check_helper": (helper, check_cmd, BotCommands.CheckCommand, CustomFilters.owner),
        "ask": (helper, name_handler, BotCommands.AskCommand, CustomFilters.authorized),
        "upload": (helper, upload_handler, BotCommands.UploadCommand, CustomFilters.authorized),
        "confirm": (helper, confirm_handler, BotCommands.ConfirmCommand, CustomFilters.authorized),
        "restart_helper": (helper, restart_cmd, BotCommands.RestartCommand, CustomFilters.owner),
    }

    for cid, worker in workers:
        command_handlers[f"start_worker_{cid}"] = (
            worker,
            start_handler_worker,
            BotCommands.StartCommand,
            filters.private,
        )

    return command_handlers


def _build_callback_handlers(main, helper):
    return {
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


def _register_reaction_handlers(command_handlers, clients):
    for client in clients:
        reaction_filter = _build_command_reaction_filter(command_handlers, client)
        if reaction_filter is not None:
            client.add_handler(
                MessageHandler(global_command_reactor, filters=reaction_filter),
                group=-1,
            )


def _register_command_handlers(command_handlers):
    for key, (client, handler_func, command_name, custom_filter) in command_handlers.items():
        command_filter = _command_filter(command_name, custom_filter)
        client.add_handler(
            MessageHandler(
                handler_func,
                filters=command_filter,
            )
        )
        if key in EDITABLE_COMMANDS:
            client.add_handler(
                EditedMessageHandler(
                    handler_func,
                    filters=command_filter,
                )
            )


def _register_callback_handlers(callback_handlers):
    for client, pattern, handler_func, custom_filter in callback_handlers.values():
        callback_filter = _with_custom_filter(
            filters.regex(pattern),
            custom_filter,
        )
        client.add_handler(
            CallbackQueryHandler(
                handler_func,
                filters=callback_filter,
            )
        )


def add_handlers():
    main = ClientManager.bot
    helper = ClientManager.helper
    if not main or not helper:
        raise RuntimeError("Clients not initialized yet")

    workers = list(ClientManager.multi_clients.items())
    command_handlers = _build_command_handlers(main, helper, workers)
    callback_handlers = _build_callback_handlers(main, helper)
    clients = (main, helper, *(worker for _, worker in workers))

    _register_reaction_handlers(command_handlers, clients)
    _register_command_handlers(command_handlers)
    _register_callback_handlers(callback_handlers)


def _build_bot_command_menus():
    public_main = [
        types.BotCommand("start", MAIN_COMMANDS["start"]),
        types.BotCommand("help", MAIN_COMMANDS["help"]),
    ]
    authorized_main = public_main + [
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
    owner_main = authorized_main + [
        types.BotCommand("addchannel", MAIN_COMMANDS["addchannel"]),
        types.BotCommand("removechannel", MAIN_COMMANDS["removechannel"]),
        types.BotCommand("restart", MAIN_COMMANDS["restart"]),
    ]

    public_helper = [
        types.BotCommand("start", HELPER_COMMANDS["start"]),
        types.BotCommand("help", HELPER_COMMANDS["help"]),
    ]
    authorized_helper = public_helper + [
        types.BotCommand("check", HELPER_COMMANDS["check"]),
        types.BotCommand("ask", HELPER_COMMANDS["ask"]),
        types.BotCommand("upload", HELPER_COMMANDS["upload"]),
        types.BotCommand("confirm", HELPER_COMMANDS["confirm"]),
    ]
    owner_helper = authorized_helper + [
        types.BotCommand("load", HELPER_COMMANDS["load"]),
        types.BotCommand("speed", HELPER_COMMANDS["speed"]),
        types.BotCommand("log", HELPER_COMMANDS["log"]),
        types.BotCommand("restart", HELPER_COMMANDS["restart"]),
        types.BotCommand("cmd", HELPER_COMMANDS["cmd"]),
        types.BotCommand("eval", HELPER_COMMANDS["eval"]),
        types.BotCommand("aexec", HELPER_COMMANDS["aexec"]),
        types.BotCommand("clear", HELPER_COMMANDS["clear"]),
    ]

    return {
        "public_main": public_main,
        "authorized_main": authorized_main,
        "owner_main": owner_main,
        "public_helper": public_helper,
        "authorized_helper": authorized_helper,
        "owner_helper": owner_helper,
    }


async def _register_default_bot_menus(main, helper, menus):
    if main:
        await main.set_bot_commands(
            menus["public_main"],
            scope=types.BotCommandScopeDefault(),
        )
    if helper:
        await helper.set_bot_commands(
            menus["public_helper"],
            scope=types.BotCommandScopeDefault(),
        )

    worker_menu = [types.BotCommand("start", WORKER_COMMANDS["start"])]
    for cid, worker in ClientManager.multi_clients.items():
        try:
            await worker.set_bot_commands(
                worker_menu,
                scope=types.BotCommandScopeDefault(),
            )
        except Exception as exc:
            LOGGER.warning(f"⚠️ Could not set commands for worker {cid}: {exc}")


async def _register_scoped_bot_menus(main, helper, menus):
    chat_ids = set(Telegram.AUTHORIZED_USERS)
    if Telegram.OWNER_ID:
        chat_ids.add(Telegram.OWNER_ID)

    for chat_id in chat_ids:
        is_owner = CustomFilters.is_owner(chat_id)
        try:
            if main:
                await main.set_bot_commands(
                    menus["owner_main"] if is_owner else menus["authorized_main"],
                    scope=types.BotCommandScopeChat(chat_id=chat_id),
                )
            if helper:
                await helper.set_bot_commands(
                    menus["owner_helper"] if is_owner else menus["authorized_helper"],
                    scope=types.BotCommandScopeChat(chat_id=chat_id),
                )
        except Exception as exc:
            LOGGER.warning(
                f"⚠️ Could not set commands for chat {chat_id}: {exc}"
            )


async def register_bot_commands() -> None:
    """Publish Telegram '/' command menus on both Main and Helper bots."""
    main = ClientManager.bot
    helper = ClientManager.helper
    menus = _build_bot_command_menus()

    try:
        LOGGER.info("📝 Updating Bot Commands...")
        await _register_default_bot_menus(main, helper, menus)
        await _register_scoped_bot_menus(main, helper, menus)

        LOGGER.info("✅ Commands Updated: Public vs Authorized/Owner scopes set!")
    except Exception as exc:
        LOGGER.warning(f"Failed to register bot command menus: {exc}")
