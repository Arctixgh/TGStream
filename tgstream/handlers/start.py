from pyrogram import Client
from pyrogram.types import CallbackQuery, Message

from tgstream import __version__, __title__, now
from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.utils.pro import new_task
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.rich_styles import (
    B,
    CODE,
    CONCAT,
    DATETIME,
    FOOTER,
    H,
    KV_ROW,
    MENTION,
    MESSAGE,
    P,
    TABLE,
    TEXT_MENTION,
    URL,
    edit_rich,
    reply_rich,
)


def _web_admin_rows():
    local_base, network_base = web_server.get_base_urls()
    rows = []
    if Telegram.OWNER_ID:
        rows.append(KV_ROW("Admin", TEXT_MENTION(f"👤 {Telegram.OWNER_ID}", Telegram.OWNER_ID)))
    if network_base:
        rows.append(KV_ROW("Admin Web UI", URL(f"🔐 {network_base}/admin", f"{network_base}/admin")))
    else:
        rows.append(KV_ROW("Admin Web UI", CODE(f"{local_base}/admin")))
    return rows


def _build_start_helper_rich(first: str):
    return MESSAGE(
        H(f"⚡ Hey, {first}!", size=2),
        P(CONCAT(
            "I'm the ", B("Helper Bot"), " for ", B(__title__), " ", CODE(__version__),
            ". I handle ", B("worker diagnostics, speed tests & system logs"), "."
        )),
        TABLE(
            "System Info",
            [
                KV_ROW("Helper Bot", MENTION(ClientManager.HNAME, ClientManager.HNAME)),
                KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
                KV_ROW("Active Workers", CODE(len(ClientManager.multi_clients))),
                KV_ROW("Online Since", DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")),
                *_web_admin_rows(),
            ],
            bordered=True,
            striped=True,
            compact=True,
        ),
        FOOTER("Head over to the Main Bot for playlists, /status & /control, or use /help here."),
    )


def _build_start_helper_buttons():
    _, network_base = web_server.get_base_urls()
    builder = ButtonBuilder()
    builder.url_button("🚀 Main Bot", f"https://t.me/{ClientManager.BNAME}")
    if Telegram.OWNER_ID:
        builder.user_button("👤 Admin", Telegram.OWNER_ID)
    if network_base:
        builder.url_button("🔐 Admin Panel", f"{network_base}/admin")
    builder.url_button("📦 Source", "https://github.com/Arctixgh/TGStream")
    builder.data_button("❓ Help", "help")
    return builder.build_menu(b_cols=2)


def _build_start_main_rich(first: str):
    return MESSAGE(
        H(f"👋 Hey, {first}!", size=2),
        P(CONCAT(
            "Welcome to ", B(__title__), " ", CODE(__version__),
            " — a gapless Telegram live HLS stream bot."
        )),
        TABLE(
            "Bot Overview",
            [
                KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
                KV_ROW("Helper Bot", MENTION(ClientManager.HNAME, ClientManager.HNAME)),
                KV_ROW("Active Workers", CODE(len(ClientManager.multi_clients))),
                KV_ROW("Online Since", DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")),
                *_web_admin_rows(),
            ],
            bordered=True,
            striped=True,
            compact=True,
        ),
        FOOTER("Use /panel, /status, /control, /streams, or /help."),
    )


def _build_start_main_buttons():
    _, network_base = web_server.get_base_urls()
    builder = ButtonBuilder()
    builder.url_button("📡 Helper Bot", f"https://t.me/{ClientManager.HNAME}")
    if Telegram.OWNER_ID:
        builder.user_button("👤 Admin", Telegram.OWNER_ID)
    if network_base:
        builder.url_button("🔐 Admin Panel", f"{network_base}/admin")
    builder.url_button("📦 Source", "https://github.com/Arctixgh/TGStream")
    builder.data_button("❓ Help", "help")
    return builder.build_menu(b_cols=2)


def _build_help_main_rich():
    return MESSAGE(
        H("❓ Main Bot Commands", size=2),
        TABLE(
            "Playlist & Playback",
            [
                KV_ROW("/panel", "Playlist manager (/p) — Start, Stop, Scan, Clear"),
                KV_ROW("/status", "Live stream monitor (/s) with auto-refresh"),
                KV_ROW("/control", "Remote stream control (/c)"),
                KV_ROW("/streams", "Show live HLS .m3u8 URLs (/hls)"),
                KV_ROW("/pause", "Pause playback [channel_id]"),
                KV_ROW("/resume", "Resume playback [channel_id]"),
                KV_ROW("/next", "Skip to next video [channel_id]"),
                KV_ROW("/prev", "Jump to previous video [channel_id]"),
                KV_ROW("/skip", "Skip current stream [channel_id]"),
                KV_ROW("/jump", "Jump to msg_id (/jump [cid] <msg_id>)"),
                KV_ROW("/addchannel", "Add & persist channel (Owner)"),
                KV_ROW("/removechannel", "Stop & remove channel (Owner)"),
                KV_ROW("/check", "Check if bots & workers are in channels"),
            ],
            bordered=True,
            striped=True,
            compact=True,
        ),
        FOOTER("Authorized users & owner only for control commands."),
    )


def _build_help_helper_rich():
    return MESSAGE(
        H("❓ Helper Bot Commands", size=2),
        TABLE(
            "Worker & System Diagnostics",
            [
                KV_ROW("/load", "Worker client load & DC dashboard (Owner)"),
                KV_ROW("/speed", "Benchmark workers: /speed <cid> <mid> (Owner)"),
                KV_ROW("/log", "Download runtime log.txt (Owner)"),
                KV_ROW("/check", "Verify bots & workers in channels (Owner)"),
                KV_ROW("/ask", "Name prompt utility (Authorized)"),
                KV_ROW("/upload", "Document upload utility (Authorized)"),
                KV_ROW("/confirm", "Confirmation prompt utility (Authorized)"),
            ],
            bordered=True,
            striped=True,
            compact=True,
        ),
        FOOTER("Use the Main Bot for /panel, /status, /control, and playback."),
    )


def _build_help_buttons():
    builder = ButtonBuilder()
    builder.data_button("⬅️ Back", "help_back")
    return builder.build_menu()


@new_task
async def start_handler_helper(_: Client, message: Message) -> None:
    user = message.from_user
    first = (user.first_name if user else None) or "User"
    await reply_rich(
        message,
        _build_start_helper_rich(first),
        reply_markup=_build_start_helper_buttons(),
    )


@new_task
async def start_handler_main(_: Client, message: Message) -> None:
    user = message.from_user
    first = (user.first_name if user else None) or "User"
    await reply_rich(
        message,
        _build_start_main_rich(first),
        reply_markup=_build_start_main_buttons(),
    )


@new_task
async def help_handler_main(_: Client, message: Message) -> None:
    await reply_rich(message, _build_help_main_rich())


@new_task
async def help_handler_helper(_: Client, message: Message) -> None:
    await reply_rich(message, _build_help_helper_rich())


@new_task
async def help_callback(client: Client, query: CallbackQuery) -> None:
    await query.answer()
    is_main = client is ClientManager.bot
    first = (query.from_user.first_name if query.from_user else None) or "User"

    if query.data == "help":
        rich = _build_help_main_rich() if is_main else _build_help_helper_rich()
        await edit_rich(query.message, rich, reply_markup=_build_help_buttons())
    elif query.data == "help_back":
        if is_main:
            await edit_rich(
                query.message,
                _build_start_main_rich(first),
                reply_markup=_build_start_main_buttons(),
            )
        else:
            await edit_rich(
                query.message,
                _build_start_helper_rich(first),
                reply_markup=_build_start_helper_buttons(),
            )
