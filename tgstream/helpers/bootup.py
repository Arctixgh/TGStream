from traceback import format_exc

from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.tgstream_client import ClientManager
from tgstream import now, __version__, __title__, __author__, __license__, __copyright__
from tgstream.logger import get_logger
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


def build_bootup_message():
    from tgstream import controller

    local_base, network_base = web_server.get_base_urls()
    rows = [
        KV_ROW("Version", CODE(__version__)),
        KV_ROW("Main Bot", MENTION(ClientManager.BNAME or "Main", ClientManager.BNAME or "")),
        KV_ROW("Helper Bot", MENTION(ClientManager.HNAME or "Helper", ClientManager.HNAME or "")),
        KV_ROW("Workers", CODE(len(ClientManager.multi_clients))),
        KV_ROW("Channels", CODE(len(controller.playlist_managers) or len(Telegram.CHANNELS))),
        KV_ROW("Local Web UI", CODE(f"{local_base}/hls")),
    ]
    if network_base:
        rows.append(KV_ROW("Network Web UI", URL(f"{network_base}/hls", f"{network_base}/hls")))
        rows.append(KV_ROW("Admin Console", URL(f"{network_base}/admin", f"{network_base}/admin")))
    else:
        rows.append(KV_ROW("Admin Console", CODE(f"{local_base}/admin")))
    if Telegram.OWNER_ID:
        rows.append(KV_ROW("Admin", TEXT_MENTION(f"👤 {Telegram.OWNER_ID}", Telegram.OWNER_ID)))
    if ClientManager.channel_membership:
        ok_ch = sum(1 for v in ClientManager.channel_membership.values() if not v.get("missing"))
        tot_ch = len(ClientManager.channel_membership)
        if ok_ch == tot_ch:
            access_str = f"✅ {ok_ch}/{tot_ch} channels ready ({len(ClientManager.multi_clients)} workers)"
        else:
            miss_cnt = sum(len(v.get("missing", [])) for v in ClientManager.channel_membership.values())
            access_str = f"⚠️ {ok_ch}/{tot_ch} OK · {miss_cnt} missing (run /check)"
        rows.append(KV_ROW("Channel Access", CODE(access_str)))
    if ClientManager.failed_workers:
        failed_txt = ", ".join(f"#{k}({v})" for k, v in sorted(ClientManager.failed_workers.items()))
        rows.append(KV_ROW("⚠️ Failed Workers", CODE(failed_txt)))
    rows.extend([
        KV_ROW("Booted At", DATETIME(now.strftime("%Y-%m-%d %H:%M:%S %Z"), now, "dT")),
        KV_ROW("Author", CONCAT(B(__author__), " (", __license__, ")")),
    ])
    return MESSAGE(
        H(f"🚀 {__title__} — Online", size=2),
        P(CONCAT("Gapless live HLS streaming is active. ", CODE(__copyright__))),
        TABLE("Startup Summary", rows, bordered=True, striped=True, compact=True),
        FOOTER("✅ All services initialized and ready."),
    )


def build_bootup_buttons():
    _, network_base = web_server.get_base_urls()
    builder = ButtonBuilder()
    if network_base:
        builder.url_button("🔐 Admin Panel", f"{network_base}/admin")
        builder.url_button("📡 Live Streams", f"{network_base}/hls")
    if Telegram.OWNER_ID:
        builder.user_button("👤 Admin", Telegram.OWNER_ID)
    return builder.build_menu(b_cols=2) if (network_base or Telegram.OWNER_ID) else None


async def send_bootup_notification() -> None:
    """Send a bootup message to the owner and LOG_CHANNEL via the helper bot."""
    if not ClientManager.helper:
        return
    targets = []
    if Telegram.OWNER_ID:
        targets.append(Telegram.OWNER_ID)
    if Telegram.LOG_CHANNEL and Telegram.LOG_CHANNEL not in targets:
        targets.append(Telegram.LOG_CHANNEL)
    if not targets:
        return

    msg = build_bootup_message()
    kb = build_bootup_buttons()
    for target in targets:
        try:
            await send_rich(
                ClientManager.helper,
                target,
                msg,
                reply_markup=kb,
            )
            LOGGER.info(f"Bootup notification sent to {target}")
        except Exception:
            LOGGER.warning(f"Failed to send bootup notification to {target}:\n{format_exc()}")
