from traceback import format_exc

from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.tgstream_client import ClientManager
from tgstream import now, __version__, __title__, __author__, __license__, __copyright__
from tgstream.logger import get_logger
from tgstream.content import (
    FOOTER_ALL_SERVICES_READY,
    UI_LABELS,
    UI_MESSAGES,
    UI_TITLES,
)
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
    send_rich,
)

LOGGER = get_logger("tgstream.bootup")


def _format_db_system() -> str:
    mode = (getattr(Telegram, "DB_MODE", "json") or "json").strip().lower()
    db_name = getattr(Telegram, "DB_NAME", "tgstream") or "tgstream"
    if mode == "sqlite":
        return "SQLite (Local)"
    if mode == "mongodb":
        return f"MongoDB ({db_name})"
    if mode == "bridge":
        return f"Bridge / CF Worker ({db_name})"
    return "JSON (Local)"


def build_bootup_message():
    from tgstream import controller

    local_base, network_base = web_server.get_base_urls()
    rows = [
        KV_ROW(UI_LABELS["version"], CODE(__version__)),
        KV_ROW(UI_LABELS["main_bot"], MENTION(ClientManager.BNAME or "Main", ClientManager.BNAME or "")),
        KV_ROW(UI_LABELS["helper_bot"], MENTION(ClientManager.HNAME or "Helper", ClientManager.HNAME or "")),
        KV_ROW(UI_LABELS["workers"], CODE(len(ClientManager.multi_clients))),
        KV_ROW(UI_LABELS["channels"], CODE(len(controller.playlist_managers) or len(Telegram.CHANNELS))),
        KV_ROW(UI_LABELS["db_system"], CODE(_format_db_system())),
        KV_ROW(UI_LABELS["local_web_ui"], CODE(f"{local_base}/")),
    ]
    if network_base:
        rows.append(KV_ROW(UI_LABELS["network_web_ui"], URL(f"{network_base}/", f"{network_base}/")))
        rows.append(KV_ROW("IPTV M3U", URL(f"{network_base}/playlist.m3u", f"{network_base}/playlist.m3u")))
        rows.append(KV_ROW(UI_LABELS["admin_console"], URL(f"{network_base}/admin", f"{network_base}/admin")))
    else:
        rows.append(KV_ROW("IPTV M3U", CODE(f"{local_base}/playlist.m3u")))
        rows.append(KV_ROW(UI_LABELS["admin_console"], CODE(f"{local_base}/admin")))
    if Telegram.OWNER_ID:
        rows.append(KV_ROW(UI_LABELS["admin"], TEXT_MENTION(f"👤 {Telegram.OWNER_ID}", Telegram.OWNER_ID)))
    if ClientManager.channel_membership:
        ok_ch = sum(1 for v in ClientManager.channel_membership.values() if not v.get("missing"))
        tot_ch = len(ClientManager.channel_membership)
        if ok_ch == tot_ch:
            access_str = f"✅ {ok_ch}/{tot_ch} channels ready ({len(ClientManager.multi_clients)} workers)"
        else:
            miss_cnt = sum(len(v.get("missing", [])) for v in ClientManager.channel_membership.values())
            access_str = f"⚠️ {ok_ch}/{tot_ch} OK · {miss_cnt} missing (run /check)"
        rows.append(KV_ROW(UI_LABELS["channel_access"], CODE(access_str)))
    if ClientManager.failed_workers:
        failed_txt = ", ".join(f"#{k}({v})" for k, v in sorted(ClientManager.failed_workers.items()))
        rows.append(KV_ROW(UI_LABELS["failed_workers"], CODE(failed_txt)))
    rows.extend([
        KV_ROW(UI_LABELS["booted_at"], DATETIME(now.strftime("%Y-%m-%d %H:%M:%S %Z"), now, "dT")),
        KV_ROW(UI_LABELS["author"], CONCAT(B(__author__), " (", __license__, ")")),
    ])
    return MESSAGE(
        H(f"🚀 {__title__} — Online", size=2),
        P(CONCAT(f"{UI_MESSAGES['gapless_active']} ", CODE(__copyright__))),
        TABLE(UI_TITLES["startup_summary"], rows, bordered=True, striped=True, compact=True),
        FOOTER(FOOTER_ALL_SERVICES_READY),
    )


def build_bootup_buttons():
    _, network_base = web_server.get_base_urls()
    builder = ButtonBuilder()
    if network_base:
        builder.url_button("🔐 Admin Panel", f"{network_base}/admin")
        builder.url_button("📡 Live Streams", f"{network_base}/")
        builder.url_button("📺 IPTV M3U", f"{network_base}/playlist.m3u")
    if Telegram.OWNER_ID:
        builder.user_button("👤 Admin", Telegram.OWNER_ID)
    return builder.build_menu(b_cols=2) if (network_base or Telegram.OWNER_ID) else None


async def send_bootup_notification() -> None:
    """Send a bootup message to LOG_CHANNEL via the helper bot."""
    if not ClientManager.helper or not Telegram.LOG_CHANNEL:
        return

    msg = build_bootup_message()
    kb = build_bootup_buttons()
    try:
        await send_rich(
            ClientManager.helper,
            Telegram.LOG_CHANNEL,
            msg,
            reply_markup=kb,
        )
        LOGGER.info(f"Bootup notification sent to {Telegram.LOG_CHANNEL}")
    except Exception:
        LOGGER.warning(f"Failed to send bootup notification to {Telegram.LOG_CHANNEL}:\n{format_exc()}")
