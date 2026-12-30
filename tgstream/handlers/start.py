from typing import Optional
from pyrogram import Client
from pyrogram.types import CallbackQuery, Message

from tgstream import __version__, __title__, now
from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.content import (
    SEEK_FORMAT_USAGE,
    UI_MAIN_BOT_COMMANDS,
    UI_HELPER_BOT_COMMANDS,
    FOOTER_OWNER_COMMANDS,
    FOOTER_HELPER_MAIN_BOT,
    FOOTER_USE_HELP,
    FOOTER_OWNER_PANEL_HELP,
    FOOTER_AUTHORIZED_PANEL_HELP,
    FOOTER_PUBLIC_HELP,
    FOOTER_GUEST_ACCESS,
    FOOTER_OWNER_ACCESS,
    FOOTER_AUTHORIZED_ACCESS,
    FOOTER_OWNER_DIAGNOSTICS,
    FOOTER_AUTHORIZED_UTILITIES,
    FOOTER_WORKER_OWNER,
    FOOTER_WORKER_AUTHORIZED,
    FOOTER_WORKER_GUEST,
    WORKER_START,
    MAIN_COMMANDS,
    HELPER_COMMANDS,
    ADMIN_CONSOLE_TEXT,
    UI_BUTTONS,
    UI_LABELS,
    PRISMPLAY_TEXT,
)
from tgstream.utils.pro import new_task
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.filter_code import CustomFilters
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
    QUOTE,
    TABLE,
    TEXT_MENTION,
    URL,
    edit_rich,
    reply_rich,
)


def get_user_role(user_id: Optional[int]) -> str:
    """Classify a Telegram user ID as 'owner', 'authorized', or 'guest'."""
    if CustomFilters.is_owner(user_id):
        return "owner"
    if user_id and user_id in Telegram.AUTHORIZED_USERS:
        return "authorized"
    return "guest"


def _web_admin_rows():
    local_base, network_base = web_server.get_base_urls()
    rows = []
    if Telegram.OWNER_ID:
        rows.append(KV_ROW("Admin", TEXT_MENTION(f"👤 {Telegram.OWNER_ID}", Telegram.OWNER_ID)))
    if network_base:
        rows.append(KV_ROW("Live Streams", URL(f"📡 {network_base}/", f"{network_base}/")))
        rows.append(KV_ROW("IPTV M3U", URL(f"📺 {network_base}/playlist.m3u", f"{network_base}/playlist.m3u")))
        rows.append(KV_ROW("Admin Web UI", URL(f"🔐 {network_base}/admin", f"{network_base}/admin")))
    else:
        rows.append(KV_ROW("Live Streams", CODE(f"{local_base}/")))
        rows.append(KV_ROW("IPTV M3U", CODE(f"{local_base}/playlist.m3u")))
        rows.append(KV_ROW("Admin Web UI", CODE(f"{local_base}/admin")))
    return rows


def _web_player_rows():
    local_base, network_base = web_server.get_base_urls()
    if network_base:
        return [
            KV_ROW("Live Streams", URL(f"📡 {network_base}/", f"{network_base}/")),
            KV_ROW("IPTV M3U", URL(f"📺 {network_base}/playlist.m3u", f"{network_base}/playlist.m3u")),
        ]
    return [
        KV_ROW("Live Streams", CODE(f"{local_base}/")),
        KV_ROW("IPTV M3U", CODE(f"{local_base}/playlist.m3u")),
    ]


def _build_start_helper_rich(first: str, role: str = "guest"):
    if role == "owner":
        return MESSAGE(
            H(f"👑 Hey, {first}!", size=2),
            P(CONCAT(
                "You're signed in as ", B("Owner"), " on the ", B(__title__), " ", CODE(__version__), " Helper Bot."
            )),
            TABLE(
                "System & Admin Info",
                [
                    KV_ROW("Role", CONCAT("👑 ", B("Owner"))),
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
            FOOTER(FOOTER_OWNER_COMMANDS),
        )

    if role == "authorized":
        return MESSAGE(
            H(f"⚡ Hey, {first}!", size=2),
            P(CONCAT(
                "I'm the ", B("Helper Bot"), " for ", B(__title__), " ", CODE(__version__),
                ". You have ", B("Authorized User"), " access."
            )),
            TABLE(
                "Bot Info",
                [
                    KV_ROW("Role", CONCAT("🟢 ", B("Authorized User"))),
                    KV_ROW("Helper Bot", MENTION(ClientManager.HNAME, ClientManager.HNAME)),
                    KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
                    KV_ROW("Online Since", DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")),
                    *_web_player_rows(),
                ],
                bordered=True,
                striped=True,
                compact=True,
            ),
            FOOTER(FOOTER_HELPER_MAIN_BOT),
        )

    blocks = [
        H(f"⚡ Hey, {first}!", size=2),
        P(CONCAT(
            "I'm the ", B("Helper Bot"), " for ", B(__title__), " ", CODE(__version__),
            ". System diagnostics are restricted to the Owner."
        )),
        TABLE(
            "Bot Info",
            [
                KV_ROW("Role", CONCAT("🔒 ", B("Guest"))),
                KV_ROW("Helper Bot", MENTION(ClientManager.HNAME, ClientManager.HNAME)),
                KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
            ],
            bordered=True,
            striped=True,
            compact=True,
        ),
    ]
    if Telegram.OWNER_ID:
        blocks.append(QUOTE(CONCAT("Need access? Contact ", TEXT_MENTION("Admin", Telegram.OWNER_ID), ".")))
    blocks.append(FOOTER(FOOTER_USE_HELP))
    return MESSAGE(*blocks)


def _build_start_helper_buttons(role: str = "guest"):
    _, network_base = web_server.get_base_urls()
    builder = ButtonBuilder()
    builder.url_button("🚀 Main Bot", f"https://t.me/{ClientManager.BNAME}")
    if role == "owner" and network_base:
        builder.url_button("🔐 Admin Panel", f"{network_base}/admin")
        builder.url_button("📡 Live Streams", f"{network_base}/")
    elif role == "authorized" and network_base:
        builder.url_button("📡 Live Streams", f"{network_base}/")
    if role in ("owner", "authorized") and network_base:
        builder.copy_button(
            f"📋 {UI_BUTTONS['copy_iptv_m3u']}",
            f"{network_base}/playlist.m3u",
        )
    if role != "owner" and Telegram.OWNER_ID:
        builder.user_button("👤 Contact Admin" if role == "guest" else "👤 Admin", Telegram.OWNER_ID)
    builder.url_button("📦 Source", "https://github.com/Arctixgh/TGStream")
    builder.data_button("❓ Help", "help")
    return builder.build_menu(b_cols=2)


def _build_start_main_rich(first: str, role: str = "guest"):
    from tgstream import controller

    ch_count = len(controller.playlist_managers) or len(Telegram.CHANNELS)
    if role == "owner":
        return MESSAGE(
            H(f"👑 Hey, {first}!", size=2),
            P(CONCAT(
                "Welcome back to ", B(__title__), " ", CODE(__version__),
                " — full Owner control & Web Admin access enabled."
            )),
            TABLE(
                "Owner Overview",
                [
                    KV_ROW("Role", CONCAT("👑 ", B("Owner"))),
                    KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
                    KV_ROW("Helper Bot", MENTION(ClientManager.HNAME, ClientManager.HNAME)),
                    KV_ROW(UI_LABELS["channels"], CODE(ch_count)),
                    KV_ROW("Active Workers", CODE(len(ClientManager.multi_clients))),
                    KV_ROW("Online Since", DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")),
                    *_web_admin_rows(),
                ],
                bordered=True,
                striped=True,
                compact=True,
            ),
            FOOTER(FOOTER_OWNER_PANEL_HELP),
        )

    if role == "authorized":
        return MESSAGE(
            H(f"🎮 Hey, {first}!", size=2),
            P(CONCAT(
                "Welcome to ", B(__title__), " ", CODE(__version__),
                " — you have ", B("Authorized User"), " playback & playlist control."
            )),
            TABLE(
                "Control Overview",
                [
                    KV_ROW("Role", CONCAT("🟢 ", B("Authorized User"))),
                    KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
                    KV_ROW("Helper Bot", MENTION(ClientManager.HNAME, ClientManager.HNAME)),
                    KV_ROW(UI_LABELS["channels"], CODE(ch_count)),
                    KV_ROW("Online Since", DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")),
                    *_web_player_rows(),
                ],
                bordered=True,
                striped=True,
                compact=True,
            ),
            FOOTER(FOOTER_AUTHORIZED_PANEL_HELP),
        )

    rows = [
        KV_ROW("Role", CONCAT("🔒 ", B("Guest"))),
        KV_ROW("Main Bot", MENTION(ClientManager.BNAME, ClientManager.BNAME)),
    ]
    _, network_base = web_server.get_base_urls()
    if network_base:
        rows.append(KV_ROW("Live Player", URL(f"📡 {network_base}/", f"{network_base}/")))
        rows.append(KV_ROW("IPTV M3U", URL(f"📺 {network_base}/playlist.m3u", f"{network_base}/playlist.m3u")))
    blocks = [
        H(f"👋 Hey, {first}!", size=2),
        P(CONCAT(
            "Welcome to ", B(__title__), " ", CODE(__version__),
            " — a gapless Telegram live HLS stream bot."
        )),
        TABLE("Bot Info", rows, bordered=True, striped=True, compact=True),
    ]
    if Telegram.OWNER_ID:
        blocks.append(QUOTE(CONCAT("Stream controls require authorization. Contact ", TEXT_MENTION("Admin", Telegram.OWNER_ID), " for access.")))
    else:
        blocks.append(QUOTE("Stream controls require authorization from the bot Owner."))
    blocks.append(FOOTER(FOOTER_PUBLIC_HELP))
    return MESSAGE(*blocks)


def _build_start_main_buttons(role: str = "guest"):
    _, network_base = web_server.get_base_urls()
    builder = ButtonBuilder()
    if role == "owner":
        builder.url_button("📡 Helper Bot", f"https://t.me/{ClientManager.HNAME}")
        if network_base:
            builder.url_button("🔐 Admin Panel", f"{network_base}/admin")
            builder.url_button("📡 Live Streams", f"{network_base}/")
            builder.url_button("📺 IPTV M3U", f"{network_base}/playlist.m3u")
            builder.copy_button(
                f"📋 {UI_BUTTONS['copy_iptv_m3u']}",
                f"{network_base}/playlist.m3u",
            )
            builder.url_button(PRISMPLAY_TEXT["telegram_playlist_button"], f"{network_base}/open/prismplay/playlist")
    elif role == "authorized":
        if network_base:
            builder.url_button("📡 Live Streams", f"{network_base}/")
            builder.url_button("📺 IPTV M3U", f"{network_base}/playlist.m3u")
            builder.copy_button(
                f"📋 {UI_BUTTONS['copy_iptv_m3u']}",
                f"{network_base}/playlist.m3u",
            )
            builder.url_button(PRISMPLAY_TEXT["telegram_playlist_button"], f"{network_base}/open/prismplay/playlist")
        builder.url_button("📡 Helper Bot", f"https://t.me/{ClientManager.HNAME}")
        if Telegram.OWNER_ID:
            builder.user_button("👤 Admin", Telegram.OWNER_ID)
    else:
        if network_base:
            builder.url_button("📡 Live Player", f"{network_base}/")
            builder.url_button("📺 IPTV M3U", f"{network_base}/playlist.m3u")
            builder.copy_button(
                f"📋 {UI_BUTTONS['copy_iptv_m3u']}",
                f"{network_base}/playlist.m3u",
            )
            builder.url_button(PRISMPLAY_TEXT["telegram_playlist_button"], f"{network_base}/open/prismplay/playlist")
        if Telegram.OWNER_ID:
            builder.user_button("👤 Contact Admin", Telegram.OWNER_ID)
    builder.url_button("📦 Source", "https://github.com/Arctixgh/TGStream")
    builder.data_button("❓ Help", "help")
    return builder.build_menu(b_cols=2)


def _build_help_main_rich(role: str = "guest"):
    if role == "guest":
        blocks = [
            H("❓ Available Commands", size=2),
            TABLE(
                "Public Commands",
                [
                    KV_ROW("/start", "Show welcome info"),
                    KV_ROW("/help", "Show this help message"),
                ],
                bordered=True,
                striped=True,
                compact=True,
            ),
        ]
        if Telegram.OWNER_ID:
            blocks.append(QUOTE(CONCAT("Control & playback commands are restricted. Contact ", TEXT_MENTION("Admin", Telegram.OWNER_ID), " for access.")))
        blocks.append(FOOTER(FOOTER_GUEST_ACCESS))
        return MESSAGE(*blocks)

    rows = [
        KV_ROW("/panel", "Playlist manager (/p) — Start, Stop, Scan, Clear"),
        KV_ROW("/status", "Live stream monitor (/s) with auto-refresh"),
        KV_ROW("/control", "Remote stream control & Jump To (/c)"),
        KV_ROW("/streams", "Show live HLS .m3u8 URLs (/hls)"),
        KV_ROW("/pause", "Pause playback [channel_id]"),
        KV_ROW("/resume", "Resume playback [channel_id]"),
        KV_ROW("/next", "Skip to next video [channel_id]"),
        KV_ROW("/prev", "Jump to previous video [channel_id]"),
        KV_ROW("/skip", "Skip current stream [channel_id]"),
        KV_ROW("/jump", "Jump to msg_id (/jump [cid] <msg_id>)"),
        KV_ROW("/seek", f"Seek active stream (/seek [cid] {SEEK_FORMAT_USAGE})"),
        KV_ROW("/seekpreview", "Preview frame at seek time (/seekpreview [cid] <pos>)"),
        KV_ROW("/schedule", "Manage channel schedule (/schedule [cid] <on|off|HH:MM-HH:MM>)"),
        KV_ROW("/check", "Check if bots & workers are in channels (/access)"),
    ]
    if role == "owner":
        rows.extend([
            KV_ROW("/addchannel", "Add, check & start a channel (Owner)"),
            KV_ROW("/removechannel", "Stop & remove a channel (Owner)"),
            KV_ROW("/restart", "Restart the complete application (Admin)"),
        ])
    footer = FOOTER_OWNER_ACCESS if role == "owner" else FOOTER_AUTHORIZED_ACCESS
    return MESSAGE(
        H(f"❓ {UI_MAIN_BOT_COMMANDS}", size=2),
        TABLE("Playlist & Playback", rows, bordered=True, striped=True, compact=True),
        FOOTER(footer),
    )


def _build_help_helper_rich(role: str = "guest"):
    if role == "guest":
        blocks = [
            H(f"❓ {UI_HELPER_BOT_COMMANDS}", size=2),
            TABLE(
                "Public Commands",
                [
                    KV_ROW("/start", "Helper bot overview"),
                    KV_ROW("/help", "Show available commands"),
                ],
                bordered=True,
                striped=True,
                compact=True,
            ),
            QUOTE("Worker diagnostics and tools are restricted to Authorized Users & Owner."),
            FOOTER(FOOTER_GUEST_ACCESS),
        ]
        return MESSAGE(*blocks)

    rows = []
    if role == "owner":
        rows.extend([
            KV_ROW("/load", "Worker client load & DC dashboard (Owner)"),
            KV_ROW("/speed", "Benchmark workers: /speed <cid> <mid> (Owner)"),
            KV_ROW("/log", "Inspect & export runtime log.txt (Owner)"),
            KV_ROW("/check", "Verify bots & workers in channels (Owner)"),
            KV_ROW("/restart", "Restart the complete application (Admin)"),
            KV_ROW("/cmd", HELPER_COMMANDS["cmd"]),
            KV_ROW("/eval", ADMIN_CONSOLE_TEXT["eval_help_row"]),
            KV_ROW("/aexec", ADMIN_CONSOLE_TEXT["aexec_help_row"]),
            KV_ROW("/clear", HELPER_COMMANDS["clear"]),
        ])
    rows.extend([
        KV_ROW("/ask", "Name prompt utility"),
        KV_ROW("/upload", "Document/media upload utility"),
        KV_ROW("/confirm", "Confirmation prompt utility"),
    ])
    footer = FOOTER_OWNER_DIAGNOSTICS if role == "owner" else FOOTER_AUTHORIZED_UTILITIES
    return MESSAGE(
        H(f"❓ {UI_HELPER_BOT_COMMANDS}", size=2),
        TABLE("Worker & System Utilities", rows, bordered=True, striped=True, compact=True),
        FOOTER(footer),
    )


def _build_help_buttons():
    builder = ButtonBuilder()
    builder.data_button("⬅️ Back", "help_back")
    return builder.build_menu()


def _resolve_worker_info(client: Client) -> tuple[Optional[int], Optional[int], int, Optional[str]]:
    """Return (worker_id, dc_id, load, username) for a worker client."""
    worker_id = next(
        (cid for cid, worker in ClientManager.multi_clients.items() if worker is client),
        None,
    )
    dc_id = ClientManager.client_dc_map.get(worker_id) if worker_id is not None else None
    load = ClientManager.work_loads.get(worker_id, 0) if worker_id is not None else 0
    username = getattr(getattr(client, "me", None), "username", None)
    return worker_id, dc_id, load, username


def _build_start_worker_rich(first: str, client: Client, role: str = "guest"):
    worker_id, dc_id, load, username = _resolve_worker_info(client)
    worker_label = (
        WORKER_START["worker_label"].format(worker_id=worker_id)
        if worker_id is not None
        else WORKER_START["worker_label_fallback"]
    )
    worker_id_value = f"#{worker_id}" if worker_id is not None else WORKER_START["unknown"]

    if role == "owner":
        rows = [
            KV_ROW(UI_LABELS["role"], CONCAT("👑 ", B(WORKER_START["role_owner"]))),
            KV_ROW(UI_LABELS["worker_id"], CODE(worker_id_value)),
        ]
        if username:
            rows.append(KV_ROW(UI_LABELS["worker_bot"], MENTION(username, username)))
        rows.extend([
            KV_ROW(
                UI_LABELS["datacenter"],
                CODE(WORKER_START["dc_template"].format(dc_id=dc_id) if dc_id is not None else WORKER_START["unknown"]),
            ),
            KV_ROW(UI_LABELS["active_load"], CODE(load)),
            KV_ROW(UI_LABELS["total_workers"], CODE(len(ClientManager.multi_clients))),
        ])
        if ClientManager.BNAME:
            rows.append(KV_ROW(UI_LABELS["main_bot"], MENTION(ClientManager.BNAME, ClientManager.BNAME)))
        if ClientManager.HNAME:
            rows.append(KV_ROW(UI_LABELS["helper_bot"], MENTION(ClientManager.HNAME, ClientManager.HNAME)))
        rows.append(KV_ROW(UI_LABELS["online_since"], DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")))

        return MESSAGE(
            H(WORKER_START["greeting_owner"].format(first=first), size=2),
            P(CONCAT(
                WORKER_START["im_prefix"], B(worker_label), WORKER_START["for_joiner"],
                B(__title__), " ", CODE(__version__), WORKER_START["owner_intro"],
            )),
            TABLE(WORKER_START["owner_table_title"], rows, bordered=True, striped=True, compact=True),
            FOOTER(FOOTER_WORKER_OWNER),
        )

    if role == "authorized":
        rows = [
            KV_ROW(UI_LABELS["role"], CONCAT("🟢 ", B(WORKER_START["role_authorized"]))),
            KV_ROW(UI_LABELS["worker_id"], CODE(worker_id_value)),
        ]
        if username:
            rows.append(KV_ROW(UI_LABELS["worker_bot"], MENTION(username, username)))
        if ClientManager.BNAME:
            rows.append(KV_ROW(UI_LABELS["main_bot"], MENTION(ClientManager.BNAME, ClientManager.BNAME)))
        if ClientManager.HNAME:
            rows.append(KV_ROW(UI_LABELS["helper_bot"], MENTION(ClientManager.HNAME, ClientManager.HNAME)))
        rows.append(KV_ROW(UI_LABELS["online_since"], DATETIME(now.strftime("%Y-%m-%d %H:%M %Z"), now, "dT")))

        return MESSAGE(
            H(WORKER_START["greeting_other"].format(first=first), size=2),
            P(CONCAT(
                WORKER_START["im_prefix"], B(worker_label), WORKER_START["for_joiner"],
                B(__title__), " ", CODE(__version__),
                WORKER_START["authorized_intro_prefix"],
                B(WORKER_START["role_authorized"]),
                WORKER_START["authorized_intro_suffix"],
            )),
            TABLE(WORKER_START["authorized_table_title"], rows, bordered=True, striped=True, compact=True),
            FOOTER(FOOTER_WORKER_AUTHORIZED),
        )

    rows = [KV_ROW(UI_LABELS["role"], CONCAT("🔒 ", B(WORKER_START["role_guest"])))]
    if username:
        rows.append(KV_ROW(UI_LABELS["worker_bot"], MENTION(username, username)))
    if ClientManager.BNAME:
        rows.append(KV_ROW(UI_LABELS["main_bot"], MENTION(ClientManager.BNAME, ClientManager.BNAME)))

    blocks = [
        H(WORKER_START["greeting_other"].format(first=first), size=2),
        P(CONCAT(
            WORKER_START["guest_intro_prefix"], B(__title__), " ", CODE(__version__),
            WORKER_START["guest_intro_suffix"],
        )),
        TABLE(WORKER_START["guest_table_title"], rows, bordered=True, striped=True, compact=True),
    ]
    if Telegram.OWNER_ID:
        blocks.append(QUOTE(CONCAT(
            WORKER_START["need_access_prefix"],
            TEXT_MENTION(WORKER_START["admin_label"], Telegram.OWNER_ID),
            ".",
        )))
    blocks.append(FOOTER(FOOTER_WORKER_GUEST))
    return MESSAGE(*blocks)


def _build_start_worker_buttons(role: str = "guest"):
    builder = ButtonBuilder()
    if ClientManager.BNAME:
        builder.url_button(WORKER_START["btn_main_bot"], f"https://t.me/{ClientManager.BNAME}")
    if role != "guest" and ClientManager.HNAME:
        builder.url_button(WORKER_START["btn_helper_bot"], f"https://t.me/{ClientManager.HNAME}")
    if role != "owner" and Telegram.OWNER_ID:
        builder.user_button(
            WORKER_START["btn_contact_admin"] if role == "guest" else WORKER_START["btn_admin"],
            Telegram.OWNER_ID,
        )
    builder.url_button(WORKER_START["btn_source"], WORKER_START["source_url"])
    return builder.build_menu(b_cols=2)


@new_task
async def start_handler_helper(_: Client, message: Message) -> None:
    user = message.from_user
    first = (user.first_name if user else None) or "User"
    role = get_user_role(user.id if user else None)
    await reply_rich(
        message,
        _build_start_helper_rich(first, role=role),
        reply_markup=_build_start_helper_buttons(role=role),
    )


@new_task
async def start_handler_main(_: Client, message: Message) -> None:
    user = message.from_user
    first = (user.first_name if user else None) or "User"
    role = get_user_role(user.id if user else None)
    await reply_rich(
        message,
        _build_start_main_rich(first, role=role),
        reply_markup=_build_start_main_buttons(role=role),
    )


@new_task
async def start_handler_worker(client: Client, message: Message) -> None:
    user = message.from_user
    first = (user.first_name if user else None) or "User"
    role = get_user_role(user.id if user else None)
    await reply_rich(
        message,
        _build_start_worker_rich(first, client, role=role),
        reply_markup=_build_start_worker_buttons(role=role),
    )


@new_task
async def help_handler_main(_: Client, message: Message) -> None:
    user = message.from_user
    role = get_user_role(user.id if user else None)
    await reply_rich(message, _build_help_main_rich(role=role))


@new_task
async def help_handler_helper(_: Client, message: Message) -> None:
    user = message.from_user
    role = get_user_role(user.id if user else None)
    await reply_rich(message, _build_help_helper_rich(role=role))


@new_task
async def help_callback(client: Client, query: CallbackQuery) -> None:
    await query.answer()
    is_main = client is ClientManager.bot
    user = query.from_user
    first = (user.first_name if user else None) or "User"
    role = get_user_role(user.id if user else None)

    if query.data == "help":
        rich = _build_help_main_rich(role=role) if is_main else _build_help_helper_rich(role=role)
        await edit_rich(query.message, rich, reply_markup=_build_help_buttons())
    elif query.data == "help_back":
        if is_main:
            await edit_rich(
                query.message,
                _build_start_main_rich(first, role=role),
                reply_markup=_build_start_main_buttons(role=role),
            )
        else:
            await edit_rich(
                query.message,
                _build_start_helper_rich(first, role=role),
                reply_markup=_build_start_helper_buttons(role=role),
            )
