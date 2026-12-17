import os
import re
from datetime import datetime
from pyrogram.enums import ButtonStyle
from pyrogram.types import Message, CallbackQuery

from tgstream import controller, handler_dict, timezone
from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import new_task, SetInterval, event_handler
from tgstream.utils.rich_styles import (
    B,
    BlockAlignment,
    CELL,
    CODE,
    CONCAT,
    DETAILS,
    DIVIDER,
    FOOTER,
    H,
    I,
    KV_ROW,
    MESSAGE,
    P,
    PRE,
    QUOTE,
    RICH_BUTTON,
    RICH_BUTTONS,
    RichButtonStyle,
    ROW,
    TABLE,
    TEXT_MENTION,
    URL,
    edit_rich,
    reply_rich,
)


# ──────────────────────────────────────────
#  Interval & lock registries (keyed by (chat_id, msg_id))
# ──────────────────────────────────────────

status_intervals: dict = {}   # (chat_id, msg_id) → SetInterval  (global status panel)
remote_intervals: dict = {}   # (chat_id, msg_id) → SetInterval  (per-channel panel)
log_intervals: dict    = {}   # (chat_id, msg_id) → SetInterval  (live log viewer)
log_states: dict       = {}   # (chat_id, msg_id) → (mode, page)
confirm_locks: set     = set()   # (chat_id, msg_id) blocked during confirm dialogs


# ──────────────────────────────────────────
#  Formatting helpers
# ──────────────────────────────────────────

def fmt_size(size: float) -> str:
    if not size:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def fmt_speed(bps: float) -> str:
    return f"{fmt_size(bps)}/s"


def fmt_duration(seconds) -> str:
    try:
        s = int(float(seconds or 0))
    except Exception:
        return "00:00"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02}:{m:02}:{sec:02}" if h else f"{m:02}:{sec:02}"


def fmt_playback_end(ctrl: dict | None, playback: dict | None) -> tuple[str, str, str]:
    """Return (position_str, ends_detail_str, compact_ends) for a running stream."""
    pb = playback or {}
    dur = float(pb.get("duration_sec") or 0.0)
    elapsed = float(pb.get("elapsed_sec") or 0.0)
    rem = pb.get("remaining_sec")
    ends_ts = pb.get("ends_at_ts")

    pos_str = f"{fmt_duration(elapsed)} / {fmt_duration(dur)}" if dur > 0 else f"{fmt_duration(elapsed)} played"
    if not ctrl or not ctrl.get("running"):
        return "—", "—", "—"
    if ctrl.get("paused"):
        rem_txt = fmt_duration(rem) if rem is not None else "—"
        return pos_str, f"⏸ Paused ({rem_txt} left)", "Paused"
    if rem is not None and ends_ts:
        clock = datetime.fromtimestamp(ends_ts, timezone).strftime("%I:%M:%S %p")
        short_clock = datetime.fromtimestamp(ends_ts, timezone).strftime("%I:%M %p")
        rem_txt = fmt_duration(rem)
        return pos_str, f"{rem_txt} left ({clock})", f"{rem_txt} ({short_clock})"
    return pos_str, "Calculating…", "…"


def fmt_name(text: str, limit: int = 50) -> str:
    if not text:
        return "Unknown"
    return text if len(text) <= limit else text[:limit - 1] + "…"


def progress_bar(pct: float, width: int = 12) -> str:
    filled = round(width * pct / 100)
    return "█" * filled + "░" * (width - filled)


def state_icon(ctrl: dict, stream: dict) -> tuple[str, str]:
    """Return (icon, label) for the current stream state."""
    if not ctrl["running"]:
        return "⛔", "Idle"
    if ctrl["paused"]:
        return "⏸", "Paused"
    if stream.get("running"):
        return "▶️", "Live"
    return "⏳", "Buffering"


# ──────────────────────────────────────────
#  Safe message edit
# ──────────────────────────────────────────

async def safe_edit(message, content, reply_markup=object):
    await edit_rich(message, content, reply_markup=reply_markup)


# ──────────────────────────────────────────
#  Status panel builders
# ──────────────────────────────────────────

def build_status_text():
    channels = list(controller.playlist_managers)

    if not channels:
        return MESSAGE(
            H("📡 Stream Monitor", size=2),
            P(I("📭 No channels registered.")),
        )

    blocks = [H("📡 Stream Monitor", size=2)]

    for cid in channels:
        data   = controller.status(cid)
        ctrl   = data["controller"]
        stream = data["stream"]
        player = data["player"]
        plist  = data["playlist"]

        icon, label  = state_icon(ctrl, stream)
        client_idx   = controller.last_client.get(cid, "—")
        track_pos    = player.get("current_index", 0) + 1
        total_tracks = player.get("playlist_size", 0)
        track_str    = f"{track_pos}/{total_tracks}" if total_tracks else "—/—"
        ch_name      = fmt_name(plist.get("channel_name") or str(cid), 28)

        blocks.append(DIVIDER())

        if total_tracks == 0:
            rows = [
                KV_ROW("Channel ID", CODE(cid)),
                KV_ROW("Status", CONCAT(icon, " ", B(label))),
                KV_ROW("Client", CODE(f"#{client_idx}")),
                KV_ROW("Playlist", I("📭 Playlist empty")),
            ]
        elif not stream.get("running"):
            rows = [
                KV_ROW("Channel ID", CODE(cid)),
                KV_ROW("Status", CONCAT(icon, " ", B(label))),
                KV_ROW("Client", CODE(f"#{client_idx}")),
                KV_ROW("Track", CODE(track_str)),
            ]
        else:
            pct       = stream.get("progress", 0)
            bar       = progress_bar(pct)
            done      = fmt_size(stream.get("bytes_sent", 0))
            total_sz  = fmt_size(stream.get("file_size", 0))
            speed     = fmt_speed(stream.get("speed", 0))
            duration  = fmt_duration(stream.get("duration", 0))
            msg_id    = stream.get("msg_id", "?")
            file_name = fmt_name(stream.get("file_name", "?"), 32)
            cur_chunk = stream.get("current_part", 0)
            tot_chunk = stream.get("total_parts", 0)
            pos_str, ends_str, _ = fmt_playback_end(ctrl, data.get("playback"))

            rows = [
                KV_ROW("Status", CONCAT(icon, " ", B(label), "  ·  🤖 ", CODE(f"#{client_idx}"))),
                KV_ROW("Track", CONCAT(CODE(track_str), "  ·  🆔 ", CODE(msg_id))),
                KV_ROW("File", CODE(file_name)),
                KV_ROW("Playback", CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
                KV_ROW("Progress", CONCAT(bar, " ", B(f"{pct:.1f}%"))),
                KV_ROW("Size", CONCAT(CODE(done), " / ", CODE(total_sz))),
                KV_ROW("Speed", CONCAT("⚡ ", CODE(speed), "  ·  🕒 ", CODE(duration))),
                KV_ROW("Parts", CODE(f"{cur_chunk}/{tot_chunk}")),
            ]

        blocks.append(TABLE(f"📺 {ch_name}", rows, bordered=True, striped=True, compact=True))

    blocks.append(FOOTER(f"TG Stream • {len(channels)} channel(s) monitored"))
    return MESSAGE(*blocks)


def build_status_buttons(auto: bool = False) -> object:
    btn = ButtonBuilder()
    btn.data_button("🔄 Refresh", "status_refresh", "header", style=ButtonStyle.PRIMARY)
    btn.data_button(
        "⏱ Auto ✅" if auto else "⏱ Auto",
        "status_auto",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )
    btn.data_button("🎛 Control Panel", "remote_dashboard", style=ButtonStyle.PRIMARY)
    btn.data_button("✖ Close", "status_close", "footer", style=ButtonStyle.DANGER)
    return btn.build_menu(1)


# ──────────────────────────────────────────
#  Dashboard (channel list)
# ──────────────────────────────────────────

def build_dashboard() -> tuple[object, object]:
    channels = list(controller.playlist_managers)
    btn = ButtonBuilder()

    if not channels:
        rich = MESSAGE(
            H("🎛 Stream Control Panel", size=2),
            P(I("No channels available.")),
        )
    else:
        rows = [ROW(
            CELL(B("Channel"), header=True),
            CELL(B("State"), header=True),
            CELL(B("Track"), header=True),
            CELL(B("Ends"), header=True),
        )]

        for cid in channels:
            data   = controller.status(cid)
            ctrl   = data["controller"]
            stream = data["stream"]
            player = data["player"]
            plist  = data["playlist"]

            icon, label = state_icon(ctrl, stream)
            track       = player.get("current_index", 0) + 1
            total       = player.get("playlist_size", 0)
            ch_name     = fmt_name(plist.get("channel_name") or str(cid), 22)
            _, _, compact_ends = fmt_playback_end(ctrl, data.get("playback"))

            rows.append(ROW(
                CELL(ch_name),
                CELL(CONCAT(icon, " ", label)),
                CELL(CODE(f"{track}/{total}")),
                CELL(CODE(compact_ends)),
            ))

            btn.data_button(
                f"{icon} {ch_name}  [{track}/{total}]",
                f"remote_open:{cid}",
            )

        rich = MESSAGE(
            H("🎛 Stream Control Panel", size=2),
            P("Choose a channel below to manage playback:"),
            TABLE("Channels Overview", rows, bordered=True, striped=True, compact=True),
        )

    btn.data_button("📡 Status", "remote_status", "footer")
    btn.data_button("✖ Close",  "remote_close",  "footer")

    return rich, btn.build_menu(1)


# ──────────────────────────────────────────
#  Per-channel panel
# ──────────────────────────────────────────

def build_channel_text(cid: int):
    data   = controller.status(cid)
    ctrl   = data["controller"]
    stream = data["stream"]
    player = data["player"]
    plist  = data["playlist"]

    icon, label = state_icon(ctrl, stream)
    client_idx  = controller.last_client.get(cid, "—")
    track       = player.get("current_index", 0) + 1
    total       = player.get("playlist_size", 0)
    ch_name     = plist.get("channel_name") or str(cid)
    next_id     = player.get("next_id", "—")
    scan_in     = plist.get("next_scan_in")
    scan_str    = f"{scan_in}s" if scan_in is not None else "—"

    pct      = stream.get("progress", 0)
    bar      = progress_bar(pct, 10)
    speed    = fmt_speed(stream.get("speed", 0))
    duration = fmt_duration(stream.get("duration", 0))
    done     = fmt_size(stream.get("bytes_sent", 0))
    total_sz = fmt_size(stream.get("file_size", 0))
    msg_id   = stream.get("msg_id", "—")
    fname    = fmt_name(stream.get("file_name", "—"), 36)
    pos_str, ends_str, _ = fmt_playback_end(ctrl, data.get("playback"))

    local_base, network_base = web_server.get_base_urls()
    rows = [
        KV_ROW("Channel ID", CODE(cid)),
        KV_ROW("Status", CONCAT(icon, " ", B(label), "  ·  🤖 ", CODE(f"#{client_idx}"))),
        KV_ROW("Track", CONCAT(CODE(f"{track}/{total}"), "  ·  🔜 Next ", CODE(next_id))),
        KV_ROW("Msg ID", CODE(msg_id)),
        KV_ROW("File", CODE(fname)),
        KV_ROW("Ends", CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
        KV_ROW("Metrics", CONCAT("🕒 ", CODE(duration), "  ·  ⚡ ", CODE(speed))),
        KV_ROW("Progress", CONCAT(bar, " ", B(f"{pct:.1f}%"))),
        KV_ROW("Size", CONCAT(CODE(done), " / ", CODE(total_sz))),
        KV_ROW("Next Scan", CODE(scan_str)),
        KV_ROW("Local URL", CODE(f"{local_base}/hls/{cid}/index.m3u8")),
    ]
    if network_base:
        rows.append(KV_ROW("Network URL", CODE(f"{network_base}/hls/{cid}/index.m3u8")))

    return MESSAGE(
        H(f"📺 {fmt_name(ch_name, 32)}", size=2),
        TABLE("Live Stream Remote", rows, bordered=True, striped=True, compact=True),
        FOOTER(f"Channel {cid} • TG Stream Remote"),
    )


def build_channel_buttons(cid: int, auto: bool = False) -> object:
    btn = ButtonBuilder()

    btn.data_button("🔄 Refresh", f"remote_refresh:{cid}", "header", style=ButtonStyle.PRIMARY)
    btn.data_button(
        "⏱ Auto ✅" if auto else "⏱ Auto",
        f"remote_auto:{cid}",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )

    btn.data_button("▶️ Resume", f"remote_resume:{cid}", style=ButtonStyle.SUCCESS)
    btn.data_button("⏸ Pause", f"remote_pause:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button("⏮ Prev", f"remote_prev:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button("⏭ Next", f"remote_next:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button("🎯 Jump To", f"remote_jump:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button("🔁 Restart", f"remote_confirm:restart:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button("💥 Hard Reset", f"remote_confirm:reset:{cid}", style=ButtonStyle.DANGER)

    btn.data_button("🏠 Dashboard", "remote_dashboard", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button("✖ Close", "remote_close", "footer", style=ButtonStyle.DANGER)

    return btn.build_menu(2)


def build_channel_page(cid: int, auto: bool = False) -> tuple[object, object]:
    return build_channel_text(cid), build_channel_buttons(cid, auto)


# ──────────────────────────────────────────
#  Auto-refresh callbacks
# ──────────────────────────────────────────

async def auto_refresh_status(client, chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    if key in confirm_locks:
        return
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cancel_interval(status_intervals, key)
            return
        auto = key in status_intervals
        await safe_edit(msg, build_status_text(), reply_markup=build_status_buttons(auto))
    except Exception:
        _cancel_interval(status_intervals, key)


async def auto_update_remote(client, chat_id: int, msg_id: int, cid: int):
    key = (chat_id, msg_id)
    if key in confirm_locks:
        return
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cancel_interval(remote_intervals, key)
            return
        auto = key in remote_intervals
        text, markup = build_channel_page(cid, auto)
        await safe_edit(msg, text, reply_markup=markup)
    except Exception:
        _cancel_interval(remote_intervals, key)


async def auto_refresh_log(client, chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    if key in confirm_locks or key not in log_intervals:
        return
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cleanup_message(chat_id, msg_id)
            return
        mode, page = log_states.get(key, ("all", 0))
        await safe_edit(msg, _build_log_rich(mode=mode, page=page, auto=True), reply_markup=None)
    except Exception:
        _cleanup_message(chat_id, msg_id)


# ──────────────────────────────────────────
#  Interval helpers
# ──────────────────────────────────────────

def _cancel_interval(registry: dict, key):
    iv = registry.pop(key, None)
    if iv:
        iv.cancel()


def _toggle_status_auto(client, chat_id: int, msg_id: int) -> bool:
    key = (chat_id, msg_id)
    if key in status_intervals:
        _cancel_interval(status_intervals, key)
        return False
    status_intervals[key] = SetInterval(
        3, auto_refresh_status, client, chat_id, msg_id
    )
    return True


def _toggle_remote_auto(client, chat_id: int, msg_id: int, cid: int) -> bool:
    key = (chat_id, msg_id)
    if key in remote_intervals:
        _cancel_interval(remote_intervals, key)
        return False
    remote_intervals[key] = SetInterval(
        3, auto_update_remote, client, chat_id, msg_id, cid
    )
    return True


def _toggle_log_auto(client, chat_id: int, msg_id: int) -> bool:
    key = (chat_id, msg_id)
    if key in log_intervals:
        _cancel_interval(log_intervals, key)
        return False
    log_intervals[key] = SetInterval(
        3, auto_refresh_log, client, chat_id, msg_id
    )
    return True


def _cleanup_message(chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    _cancel_interval(status_intervals, key)
    _cancel_interval(remote_intervals, key)
    _cancel_interval(log_intervals, key)
    log_states.pop(key, None)
    confirm_locks.discard(key)


# ──────────────────────────────────────────
#  Confirm dialog
# ──────────────────────────────────────────

def _build_confirm_rich(action: str, cid: int, remaining: int):
    return MESSAGE(
        H(f"⚠️ Confirm: {action.upper()}", size=2),
        TABLE(
            "Action Details",
            [
                KV_ROW("Action", B(action.upper())),
                KV_ROW("Channel", CODE(cid)),
            ],
            bordered=True,
            compact=True,
        ),
        QUOTE("This action cannot be undone."),
        FOOTER(f"⏳ Expires in {remaining}s"),
    )


async def confirm_action(client, query: CallbackQuery, action: str, cid: int) -> bool:
    result  = {"confirmed": False}
    chat_id = query.message.chat.id
    msg_id  = query.message.id
    key     = (chat_id, msg_id)

    confirm_locks.add(key)

    btn = ButtonBuilder()
    btn.data_button("✅ Yes, proceed", f"confirm_yes:{action}:{cid}")
    btn.data_button("❌ Cancel",       f"confirm_cancel:{cid}")
    markup = btn.build_menu(2)

    await safe_edit(
        query.message,
        _build_confirm_rich(action, cid, 15),
        reply_markup=markup,
    )

    async def on_confirm(_, cb: CallbackQuery):
        if cb.data == f"confirm_yes:{action}:{cid}":
            result["confirmed"] = True
        handler_dict[cb.message.chat.id] = False

    async def on_timer(remaining: int):
        await safe_edit(
            query.message,
            _build_confirm_rich(action, cid, remaining),
            reply_markup=markup,
        )

    async def on_timeout():
        confirm_locks.discard(key)
        auto = key in remote_intervals
        text, ch_markup = build_channel_page(cid, auto)
        try:
            await safe_edit(query.message, text, reply_markup=ch_markup)
        except Exception:
            pass

    await event_handler(
        client=client,
        query=query,
        pfunc=on_confirm,
        rfunc=on_timeout,
        text=False,
        allow_callback=True,
        timeout=15,
        timer_callback=on_timer,
    )

    confirm_locks.discard(key)
    return result["confirmed"]


# ──────────────────────────────────────────
#  Jump-to dialog
# ──────────────────────────────────────────

def _build_jump_rich(remaining: int):
    return MESSAGE(
        H("🎯 Jump To Message", size=2),
        P(CONCAT("Send the ", B("Telegram Message ID"), " to jump to.")),
        FOOTER(f"⏳ Timeout: {remaining}s"),
    )


async def handle_jump(client, query: CallbackQuery, cid: int):
    chat_id  = query.message.chat.id
    msg_id   = query.message.id
    key      = (chat_id, msg_id)
    was_auto = key in remote_intervals

    if was_auto:
        _cancel_interval(remote_intervals, key)

    await safe_edit(query.message, _build_jump_rich(30), reply_markup=None)

    async def on_input(_, msg: Message):
        try:
            target = int(msg.text.strip())
        except (ValueError, AttributeError):
            await reply_rich(
                msg,
                MESSAGE(
                    H("❌ Invalid ID", size=3),
                    P("Please send a numeric message ID."),
                ),
            )
            handler_dict[msg.chat.id] = False
            return

        ok = controller.play_now(cid, target)
        reply = (
            _build_playback_action_rich(
                "Jumped to Track",
                "🎯",
                cid,
                f"Switched playback to msg_id {target}",
                target_msg_id=target,
            )
            if ok
            else MESSAGE(
                H("❌ Track Not Found", size=2),
                QUOTE(CONCAT("Message ", CODE(target), " was not found in the playlist for ", CODE(cid), ".")),
                FOOTER(f"Channel {cid} • TG Stream Control"),
            )
        )
        await reply_rich(msg, reply)
        handler_dict[msg.chat.id] = False

    async def on_timer(remaining: int):
        await safe_edit(query.message, _build_jump_rich(remaining), reply_markup=None)

    async def on_timeout():
        try:
            auto = was_auto
            text, markup = build_channel_page(cid, auto)
            await safe_edit(query.message, text, reply_markup=markup)
        except Exception:
            pass

    await event_handler(
        client=client,
        query=query,
        pfunc=on_input,
        rfunc=on_timeout,
        text=True,
        allow_callback=False,
        timeout=30,
        timer_callback=on_timer,
    )

    if was_auto:
        remote_intervals[key] = SetInterval(
            3, auto_update_remote,
            client, chat_id, msg_id, cid,
        )

    auto = key in remote_intervals
    text, markup = build_channel_page(cid, auto)
    await safe_edit(query.message, text, reply_markup=markup)


# ──────────────────────────────────────────
#  Command helpers & quick playback commands
# ──────────────────────────────────────────

async def _resolve_target_channel(message: Message, raw_arg: str | None, cmd_usage: str):
    channels = list(controller.playlist_managers.keys())
    if not channels:
        await reply_rich(message, MESSAGE(H("📭 No Channels", size=3), P("No channels configured.")))
        return None

    if raw_arg is not None:
        try:
            cid = int(raw_arg)
        except ValueError:
            await reply_rich(
                message,
                MESSAGE(H("❌ Invalid Channel ID", size=3), PRE(cmd_usage, language="text")),
            )
            return None
        if cid not in controller.playlist_managers:
            await reply_rich(
                message,
                MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(cid)))),
            )
            return None
        return cid

    if len(channels) == 1:
        return channels[0]

    rows = [ROW(CELL(B("Channel"), header=True), CELL(B("Channel ID"), header=True))]
    for cid in channels:
        ch_name = controller.playlist_managers[cid].channel_name or str(cid)
        rows.append(ROW(CELL(ch_name), CELL(CODE(cid))))
    await reply_rich(
        message,
        MESSAGE(
            H("📺 Specify Channel ID", size=3),
            P("Multiple channels are configured. Pass the channel ID:"),
            PRE(cmd_usage, language="text"),
            TABLE("Configured Channels", rows, bordered=True, striped=True, compact=True),
        ),
    )
    return None


@new_task
async def status_cmd(client, message: Message):
    await reply_rich(
        message,
        build_status_text(),
        reply_markup=build_status_buttons(False),
    )


@new_task
async def control_cmd(client, message: Message):
    text, markup = build_dashboard()
    await reply_rich(message, text, reply_markup=markup)


@new_task
async def streams_cmd(_, message: Message):
    channels = list(controller.playlist_managers)
    if not channels:
        return await reply_rich(
            message,
            MESSAGE(H("📡 Live HLS Streams", size=2), P(I("No channels configured."))),
        )

    local_base, network_base = web_server.get_base_urls()
    rows = [ROW(
        CELL(B("Channel"), header=True),
        CELL(B("State"), header=True),
        CELL(B("Track"), header=True),
        CELL(B("HLS URLs"), header=True),
    )]
    for cid in channels:
        st = controller.status(cid)
        icon, label = state_icon(st["controller"], st["stream"])
        player = st["player"]
        ch_name = fmt_name(st["playlist"].get("channel_name") or str(cid), 24)
        track = f"{player.get('current_index', 0) + 1}/{player.get('playlist_size', 0)}"
        local_url = f"{local_base}/hls/{cid}/index.m3u8"
        if network_base:
            net_url = f"{network_base}/hls/{cid}/index.m3u8"
            url_cell = CELL(CONCAT("🌐 ", CODE(net_url), "\n🏠 ", CODE(local_url)))
        else:
            url_cell = CELL(CODE(local_url))
        rows.append(ROW(
            CELL(ch_name),
            CELL(CONCAT(icon, " ", label)),
            CELL(CODE(track)),
            url_cell,
        ))

    dash_rows = [KV_ROW("🏠 Local Web UI", CODE(f"{local_base}/hls"))]
    if network_base:
        dash_rows.append(KV_ROW("🌐 Network (LAN)", URL(f"{network_base}/hls", f"{network_base}/hls")))
        dash_rows.append(KV_ROW("🔐 Admin Console", URL(f"{network_base}/admin", f"{network_base}/admin")))
    else:
        dash_rows.append(KV_ROW("🔐 Admin Console", CODE(f"{local_base}/admin")))
    if Telegram.OWNER_ID:
        dash_rows.append(KV_ROW("👤 Admin", TEXT_MENTION(str(Telegram.OWNER_ID), Telegram.OWNER_ID)))

    btn = ButtonBuilder()
    if network_base:
        btn.url_button("📡 Open Live UI", f"{network_base}/hls")
        btn.url_button("🔐 Admin Panel", f"{network_base}/admin")
    if Telegram.OWNER_ID:
        btn.user_button("👤 Admin", Telegram.OWNER_ID)
    markup = btn.build_menu(2) if (network_base or Telegram.OWNER_ID) else None

    await reply_rich(
        message,
        MESSAGE(
            H("📡 Live HLS Streams", size=2),
            TABLE("Web Dashboards", dash_rows, bordered=True, compact=True),
            TABLE("Active Feeds", rows, bordered=True, striped=True, compact=True),
            FOOTER(f"Same-network users can open {network_base or local_base}/hls"),
        ),
        reply_markup=markup,
    )


def _build_playback_action_rich(
    title: str,
    icon: str,
    cid: int,
    detail: str,
    target_msg_id: int | None = None,
):
    data = controller.status(cid)
    ctrl = data["controller"]
    stream = data["stream"]
    player = data["player"]
    plist = data["playlist"]

    state_ic, state_lbl = state_icon(ctrl, stream)
    client_idx = controller.last_client.get(cid, "—")
    ch_name = fmt_name(plist.get("channel_name") or str(cid), 30)
    total = player.get("playlist_size", 0)
    track = (player.get("current_index", 0) + 1) if total else 0
    cur_msg_id = (
        target_msg_id
        if target_msg_id is not None
        else (player.get("current_id") or stream.get("msg_id") or "—")
    )
    next_id = player.get("next_id") or "—"
    pos_str, ends_str, _ = fmt_playback_end(ctrl, data.get("playback"))

    pct = stream.get("progress", 0)
    bar = progress_bar(pct, 10)
    speed = fmt_speed(stream.get("speed", 0))
    duration = fmt_duration(stream.get("duration", 0))
    done = fmt_size(stream.get("bytes_sent", 0))
    total_sz = fmt_size(stream.get("file_size", 0))
    fname = fmt_name(stream.get("file_name", "—"), 38)
    scan_in = plist.get("next_scan_in")
    scan_str = f"{plist.get('state', 'stopped')} ({scan_in}s)" if scan_in is not None else str(plist.get("state", "stopped"))

    local_base, network_base = web_server.get_base_urls()
    hls_url = f"{network_base or local_base}/hls/{cid}/index.m3u8"
    hls_cell = URL(hls_url, hls_url) if network_base else CODE(hls_url)

    summary_rows = [
        KV_ROW("Channel", CONCAT(B(ch_name), "  (", CODE(cid), ")")),
        KV_ROW("Action", B(detail)),
        KV_ROW("Track", CONCAT(CODE(f"{track}/{total}"), "  ·  Msg ", CODE(cur_msg_id))),
        KV_ROW("Ends", CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
    ]

    detail_rows = [
        KV_ROW("State", CONCAT(state_ic, " ", B(state_lbl), "  ·  🤖 ", CODE(f"#{client_idx}"))),
        KV_ROW("File", CODE(fname)),
        KV_ROW("Next Up", CODE(next_id)),
        KV_ROW("Progress", CONCAT(bar, " ", B(f"{pct:.1f}%"), "  (", CODE(f"{done} / {total_sz}"), ")")),
        KV_ROW("Metrics", CONCAT("⚡ ", CODE(speed), "  ·  🕒 ", CODE(duration))),
        KV_ROW("Playlist", CODE(scan_str)),
        KV_ROW("HLS URL", hls_cell),
    ]

    return MESSAGE(
        H(f"{icon} {title}", size=2),
        TABLE("Playback Control", summary_rows, bordered=True, striped=True, compact=True),
        DETAILS(
            "📂 Show More Details",
            [TABLE("Stream & Channel Info", detail_rows, bordered=True, striped=True, compact=True)],
            is_open=False,
        ),
        FOOTER(f"Channel {cid} • TG Stream Control"),
    )


@new_task
async def pause_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(message, args[1] if len(args) > 1 else None, "/pause <channel_id>")
    if cid is None:
        return
    controller.pause(cid)
    await reply_rich(
        message,
        _build_playback_action_rich("Stream Paused", "⏸", cid, "Live playback paused"),
    )


@new_task
async def resume_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(message, args[1] if len(args) > 1 else None, "/resume <channel_id>")
    if cid is None:
        return
    controller.resume(cid)
    await reply_rich(
        message,
        _build_playback_action_rich("Stream Resumed", "▶️", cid, "Live playback resumed"),
    )


@new_task
async def next_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(message, args[1] if len(args) > 1 else None, "/next <channel_id>")
    if cid is None:
        return
    controller.next_video(cid)
    nxt = controller.playlist_players[cid].get_current()
    await reply_rich(
        message,
        _build_playback_action_rich(
            "Skipped to Next",
            "⏭",
            cid,
            f"Advanced to msg_id {nxt}",
            target_msg_id=nxt,
        ),
    )


@new_task
async def prev_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(message, args[1] if len(args) > 1 else None, "/prev <channel_id>")
    if cid is None:
        return
    controller.previous_video(cid)
    prv = controller.playlist_players[cid].get_current()
    await reply_rich(
        message,
        _build_playback_action_rich(
            "Jumped to Previous",
            "⏮",
            cid,
            f"Rewound to msg_id {prv}",
            target_msg_id=prv,
        ),
    )


@new_task
async def skip_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(message, args[1] if len(args) > 1 else None, "/skip <channel_id>")
    if cid is None:
        return
    controller.skip(cid)
    await reply_rich(
        message,
        _build_playback_action_rich("Skip Requested", "⏭", cid, "Skipping current video"),
    )


@new_task
async def jump_cmd(_, message: Message):
    args = (message.text or "").split()
    if len(args) == 2:
        cid = await _resolve_target_channel(message, None, "/jump <channel_id> <msg_id>")
        raw_mid = args[1]
    elif len(args) == 3:
        cid = await _resolve_target_channel(message, args[1], "/jump <channel_id> <msg_id>")
        raw_mid = args[2]
    else:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Usage", size=2),
                PRE("/jump <msg_id>  or  /jump <channel_id> <msg_id>", language="text"),
                FOOTER("TG Stream Control"),
            ),
        )

    if cid is None:
        return

    try:
        target = int(raw_mid)
    except ValueError:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Message ID", size=2),
                QUOTE("Message ID must be a number."),
                FOOTER("TG Stream Control"),
            ),
        )

    ok = controller.play_now(cid, target)
    if ok:
        await reply_rich(
            message,
            _build_playback_action_rich(
                "Jumping Track",
                "🎯",
                cid,
                f"Switched playback to msg_id {target}",
                target_msg_id=target,
            ),
        )
    else:
        await reply_rich(
            message,
            MESSAGE(
                H("❌ Track Not Found", size=2),
                QUOTE(CONCAT("Message ", CODE(target), " was not found in the playlist for ", CODE(cid), ".")),
                FOOTER(f"Channel {cid} • TG Stream Control"),
            ),
        )


_LOG_LINE_RE = re.compile(
    r"^\[[^\s\]]+\s+(\d{1,2}:\d{2}:\d{2})\s*[AP]?M?\]\s+\[(\w+)\]\s*(.*)$"
)
_LEVEL_TAG = {
    "INFO": "INF",
    "WARNING": "WRN",
    "ERROR": "ERR",
    "CRITICAL": "CRT",
    "DEBUG": "DBG",
}


def _format_log_line(line: str) -> str:
    m = _LOG_LINE_RE.match(line)
    if not m:
        return line
    ts, level, rest = m.groups()
    tag = _LEVEL_TAG.get(level.upper(), level[:3].upper())
    return f"[{ts}] [{tag}] {rest}"


def _build_log_rich(mode: str = "all", page: int = 0, auto: bool = False):
    log_path = "log.txt"
    now_str = datetime.now().strftime("%H:%M:%S")
    auto_cell = CONCAT("🟢 ", B("LIVE (3s)")) if auto else CONCAT("⚪ ", I("OFF"))
    auto_btn = RICH_BUTTON(
        "⏱ Auto ✅" if auto else "⏱ Auto",
        style=RichButtonStyle.SUCCESS if auto else RichButtonStyle.DEFAULT,
        callback_data=f"log_cb:auto:{mode}:{page}",
    )

    if not os.path.isfile(log_path) or os.path.getsize(log_path) == 0:
        return MESSAGE(
            H("📄 Runtime Log Viewer", size=2),
            TABLE(
                "Log Summary",
                [
                    KV_ROW("File", CODE("log.txt")),
                    KV_ROW("Live Auto", auto_cell),
                ],
                bordered=True,
                compact=True,
            ),
            QUOTE("No log.txt found or log file is empty."),
            RICH_BUTTONS(
                RICH_BUTTON("🔄 Refresh", style=RichButtonStyle.PRIMARY, callback_data="log_cb:view:all:0"),
                auto_btn,
                RICH_BUTTON("✖ Close", style=RichButtonStyle.DANGER, callback_data="log_cb:close"),
                align=BlockAlignment.CENTER,
            ),
            FOOTER(f"TG Stream • Updated {now_str}"),
        )

    size_bytes = os.path.getsize(log_path)
    tail_bytes = 512 * 1024
    offset = max(0, size_bytes - tail_bytes)
    with open(log_path, "rb") as f:
        if offset > 0:
            f.seek(offset)
        raw_bytes = f.read()
    if offset > 0:
        _, _, raw_bytes = raw_bytes.partition(b"\n")
    raw_text = raw_bytes.replace(b"\x00", b"").decode("utf-8", errors="replace")

    all_lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    err_count = sum(1 for ln in all_lines if "[ERROR]" in ln or "[CRITICAL]" in ln)
    warn_count = sum(1 for ln in all_lines if "[WARNING]" in ln)

    if mode == "err":
        filtered = [ln for ln in all_lines if "[ERROR]" in ln or "[CRITICAL]" in ln or "[WARNING]" in ln]
    else:
        filtered = all_lines

    per_page = 16
    total_filtered = len(filtered)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))

    end_idx = total_filtered - (page * per_page)
    start_idx = max(0, end_idx - per_page)
    page_lines = [_format_log_line(ln) for ln in filtered[start_idx:end_idx]]

    snippet = "\n".join(page_lines)
    if len(snippet) > 2600:
        snippet = "…\n" + snippet[-2600:]

    toggle_mode = "all" if mode == "err" else "err"
    toggle_label = "📋 Show All" if mode == "err" else f"⚠️ Issues ({err_count + warn_count})"
    toggle_style = (
        RichButtonStyle.SUCCESS
        if mode == "err"
        else (RichButtonStyle.DANGER if err_count else RichButtonStyle.DEFAULT)
    )

    if err_count == 0 and warn_count == 0:
        health_cell = CONCAT("🟢 ", CODE("0 err · 0 warn"))
    else:
        health_cell = CONCAT("🔴 ", CODE(f"{err_count} err"), " · 🟡 ", CODE(f"{warn_count} warn"))

    nav_buttons = []
    if page + 1 < total_pages:
        nav_buttons.append(
            RICH_BUTTON("⬅️ Older", style=RichButtonStyle.DEFAULT, callback_data=f"log_cb:view:{mode}:{page + 1}")
        )
    if page > 0:
        nav_buttons.append(
            RICH_BUTTON("➡️ Newer", style=RichButtonStyle.DEFAULT, callback_data=f"log_cb:view:{mode}:{page - 1}")
        )
    nav_buttons.append(
        RICH_BUTTON("📥 Send File", style=RichButtonStyle.SUCCESS, callback_data="log_cb:file")
    )
    nav_buttons.append(
        RICH_BUTTON("✖ Close", style=RichButtonStyle.DANGER, callback_data="log_cb:close")
    )

    blocks = [
        H("📄 Runtime Log Viewer", size=2),
        TABLE(
            "Log Summary",
            [
                KV_ROW(
                    "View",
                    CONCAT(
                        B("⚠️ Errors & Warnings" if mode == "err" else "📋 All Logs"),
                        " · Page ",
                        CODE(f"{page + 1}/{total_pages}"),
                    ),
                ),
                KV_ROW("Log Size", CONCAT(CODE(fmt_size(size_bytes)), " · ", CODE(f"{len(all_lines)} lines"))),
                KV_ROW("Health", health_cell),
                KV_ROW("Live Auto", auto_cell),
            ],
            bordered=True,
            striped=True,
            compact=True,
        ),
        PRE(snippet, language="text") if page_lines else QUOTE("🎉 No errors or warnings logged."),
        RICH_BUTTONS(
            RICH_BUTTON("🔄 Refresh", style=RichButtonStyle.PRIMARY, callback_data=f"log_cb:view:{mode}:{page}"),
            auto_btn,
            RICH_BUTTON(toggle_label, style=toggle_style, callback_data=f"log_cb:view:{toggle_mode}:0"),
            align=BlockAlignment.CENTER,
        ),
        RICH_BUTTONS(*nav_buttons, align=BlockAlignment.CENTER),
        FOOTER(f"TG Stream • Updated {now_str}"),
    ]
    return MESSAGE(*blocks)


@new_task
async def log_cmd(_, message: Message):
    await reply_rich(message, _build_log_rich(mode="all", page=0, auto=False))


@new_task
async def log_callback(client, query: CallbackQuery):
    data = query.data
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)

    if data == "log_cb:close":
        _cleanup_message(chat_id, msg_id)
        await query.answer("Closed.")
        return await query.message.delete()

    if data == "log_cb:file":
        log_path = "log.txt"
        if not os.path.isfile(log_path) or os.path.getsize(log_path) == 0:
            return await query.answer("📭 log.txt is empty or missing.", show_alert=True)
        await query.answer("📤 Sending log.txt…")
        return await query.message.reply_document(log_path, caption="📄 TG Stream runtime log")

    parts = data.split(":")
    if len(parts) == 4 and parts[1] in ("view", "auto"):
        mode = parts[2] if parts[2] in ("all", "err") else "all"
        try:
            page = max(0, int(parts[3]))
        except ValueError:
            page = 0

        log_states[key] = (mode, page)
        if parts[1] == "auto":
            auto = _toggle_log_auto(client, chat_id, msg_id)
            await query.answer("⏱ Live log refresh ON (3s)" if auto else "⏱ Live log refresh OFF")
        else:
            auto = key in log_intervals
            await query.answer()

        await safe_edit(query.message, _build_log_rich(mode=mode, page=page, auto=auto), reply_markup=None)
        return

    await query.answer()


# ──────────────────────────────────────────
#  Status-panel callback
# ──────────────────────────────────────────

@new_task
async def status_callback(client, query: CallbackQuery):
    data    = query.data
    chat_id = query.message.chat.id
    msg_id  = query.message.id
    key     = (chat_id, msg_id)

    await query.answer()

    if data == "status_close":
        _cleanup_message(chat_id, msg_id)
        return await query.message.delete()

    if data == "status_refresh":
        auto = key in status_intervals
        return await safe_edit(
            query.message,
            build_status_text(),
            reply_markup=build_status_buttons(auto),
        )

    if data == "status_auto":
        auto = _toggle_status_auto(client, chat_id, msg_id)
        return await safe_edit(
            query.message,
            build_status_text(),
            reply_markup=build_status_buttons(auto),
        )


# ──────────────────────────────────────────
#  Control-panel callback
# ──────────────────────────────────────────

@new_task
async def control_callback(client, query: CallbackQuery):
    data    = query.data
    chat_id = query.message.chat.id
    msg_id  = query.message.id
    key     = (chat_id, msg_id)

    await query.answer()

    # ── close ──────────────────────────────
    if data == "remote_close":
        _cleanup_message(chat_id, msg_id)
        return await query.message.delete()

    # ── dashboard ──────────────────────────
    if data == "remote_dashboard":
        _cancel_interval(remote_intervals, key)
        _cancel_interval(status_intervals, key)
        text, markup = build_dashboard()
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── switch to status panel ──────────────
    if data == "remote_status":
        _cancel_interval(remote_intervals, key)
        auto = key in status_intervals
        return await safe_edit(
            query.message,
            build_status_text(),
            reply_markup=build_status_buttons(auto),
        )

    # ── open channel page ───────────────────
    if data.startswith("remote_open:"):
        _cancel_interval(status_intervals, key)
        cid  = int(data.split(":")[1])
        auto = key in remote_intervals
        text, markup = build_channel_page(cid, auto)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── manual refresh ──────────────────────
    if data.startswith("remote_refresh:"):
        cid  = int(data.split(":")[1])
        auto = key in remote_intervals
        text, markup = build_channel_page(cid, auto)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── toggle auto-refresh ─────────────────
    if data.startswith("remote_auto:"):
        cid  = int(data.split(":")[1])
        auto = _toggle_remote_auto(client, chat_id, msg_id, cid)
        text, markup = build_channel_page(cid, auto)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── confirm-cancel (back to channel) ────
    if data.startswith("confirm_cancel:"):
        cid = int(data.split(":")[1])
        confirm_locks.discard(key)
        auto = key in remote_intervals
        text, markup = build_channel_page(cid, auto)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── playback controls ───────────────────
    if data.startswith("remote_pause:"):
        cid = int(data.split(":")[1])
        controller.pause(cid)

    elif data.startswith("remote_resume:"):
        cid = int(data.split(":")[1])
        controller.resume(cid)

    elif data.startswith("remote_next:"):
        cid = int(data.split(":")[1])
        controller.next_video(cid)

    elif data.startswith("remote_prev:"):
        cid = int(data.split(":")[1])
        controller.previous_video(cid)

    # ── destructive actions (confirm first) ─
    elif data.startswith("remote_confirm:"):
        parts = data.split(":")
        if len(parts) != 3:
            return
        _, action, raw_cid = parts
        cid = int(raw_cid)

        confirmed = await confirm_action(client, query, action, cid)

        if not confirmed:
            auto = key in remote_intervals
            text, markup = build_channel_page(cid, auto)
            return await safe_edit(query.message, text, reply_markup=markup)

        await safe_edit(
            query.message,
            MESSAGE(
                H(f"⚡ {action.upper()} in progress…", size=2),
                P(CONCAT("Channel: ", CODE(cid))),
            ),
            reply_markup=None,
        )

        if action == "restart":
            await controller.restart(cid)
        elif action == "reset":
            await controller.reset(cid)

    # ── jump-to dialog ──────────────────────
    elif data.startswith("remote_jump:"):
        cid = int(data.split(":")[1])
        return await handle_jump(client, query, cid)

    else:
        return

    # ── default: refresh channel page ───────
    auto = key in remote_intervals
    text, markup = build_channel_page(cid, auto)
    await safe_edit(query.message, text, reply_markup=markup)


# ──────────────────────────────────────────
#  Channel bot & worker membership check (/check)
# ──────────────────────────────────────────

def _build_check_rich(target_cids: list[int] | None = None):
    channels = (
        list(dict.fromkeys(target_cids))
        if target_cids is not None
        else list(controller.playlist_managers.keys())
    )
    if not channels:
        return MESSAGE(
            H("🔎 Channel Access Inspector", size=2),
            QUOTE("No channels registered. Pass a channel ID like /check -1001234567890."),
        )

    blocks = [H("🔎 Channel Access Inspector", size=2)]
    all_ok = True

    for cid in channels:
        info = ClientManager.channel_membership.get(cid)
        pm = controller.playlist_managers.get(cid)
        title = fmt_name((info and info.get("title")) or (pm and pm.channel_name) or str(cid), 28)

        if not info:
            blocks.append(QUOTE(f"Channel {cid}: membership not checked yet. Tap Re-check."))
            continue

        main_r = info["main"]
        helper_r = info["helper"]
        workers_map = info.get("workers", {})
        ready_cnt = len(info.get("ready_workers", []))
        tot_cnt = info.get("total_workers", len(workers_map))
        if info.get("missing"):
            all_ok = False

        def _fmt_entry(r):
            icon = "✅" if r["present"] else "❌"
            uname = f"@{r['username']}" if r.get("username") else "—"
            return CONCAT(icon, " ", CODE(r["status"])), CODE(uname)

        m_stat, m_user = _fmt_entry(main_r)
        h_stat, h_user = _fmt_entry(helper_r)

        rows = [
            ROW(CELL(B("Client"), header=True), CELL(B("Bot"), header=True), CELL(B("Access"), header=True)),
            ROW(CELL("Main Bot"), CELL(m_user), CELL(m_stat)),
            ROW(CELL("Helper Bot"), CELL(h_user), CELL(h_stat)),
        ]
        for wid in sorted(workers_map.keys()):
            w_stat, w_user = _fmt_entry(workers_map[wid])
            rows.append(ROW(CELL(f"Worker #{wid}"), CELL(w_user), CELL(w_stat)))

        blocks.append(DIVIDER())
        blocks.append(
            TABLE(
                f"📺 {title} ({ready_cnt}/{tot_cnt} workers)",
                rows,
                bordered=True,
                striped=True,
                compact=True,
            )
        )

    refresh_cb = "check_cb:refresh"
    if target_cids is not None:
        cand = f"check_cb:refresh:{','.join(str(c) for c in channels)}"
        if len(cand.encode("utf-8")) <= 64:
            refresh_cb = cand

    blocks.append(
        RICH_BUTTONS(
            RICH_BUTTON("🔄 Re-check", style=RichButtonStyle.PRIMARY, callback_data=refresh_cb),
            RICH_BUTTON("✖ Close", style=RichButtonStyle.DANGER, callback_data="check_cb:close"),
            align=BlockAlignment.CENTER,
        )
    )
    blocks.append(
        FOOTER(
            "✅ All bots & workers are inside every checked channel."
            if all_ok
            else "⚠️ Some bots/workers are missing — add them to the channel & Re-check."
        )
    )
    return MESSAGE(*blocks)


@new_task
async def addchannel_cmd(_, message: Message):
    args = (message.text or "").split()
    if len(args) < 2:
        return await reply_rich(
            message,
            MESSAGE(H("❌ Invalid Usage", size=3), PRE("/addchannel <channel_id>", language="text")),
        )
    try:
        cid = int(args[1])
    except ValueError:
        return await reply_rich(message, MESSAGE(H("❌ Invalid Channel ID", size=3), P("Channel ID must be numeric.")))

    if cid in controller.playlist_managers:
        return await reply_rich(message, MESSAGE(H("ℹ️ Already Added", size=3), P(CONCAT("Channel ", CODE(cid), " is already active."))))

    await reply_rich(
        message,
        MESSAGE(
            H("⏳ Adding Channel", size=2),
            QUOTE(CONCAT("Initializing & checking access for ", CODE(cid), "…")),
            FOOTER("TG Stream Control"),
        ),
    )
    await controller.add_channel(cid, start_now=True)
    info = ClientManager.channel_membership.get(cid)
    ready_str = f"{len(info['ready_workers'])}/{info['total_workers']} workers ready" if info else "initialized"
    missing = info.get("missing", []) if info else []
    rows = [
        KV_ROW("Channel ID", CODE(cid)),
        KV_ROW("Workers", CODE(ready_str)),
        KV_ROW("Status", CONCAT("🟢 ", B("Started & Saved"))),
    ]
    if missing:
        rows.append(KV_ROW("⚠️ Missing", CODE(", ".join(missing))))

    blocks = [
        H("✅ Channel Added", size=2),
        TABLE("Channel Setup", rows, bordered=True, striped=True, compact=True),
    ]
    if info:
        def _acc_row(label, entry):
            ic = "✅" if entry["present"] else "❌"
            uname = f"@{entry['username']}" if entry.get("username") else "—"
            return ROW(CELL(label), CELL(CODE(uname)), CELL(CONCAT(ic, " ", CODE(entry["status"]))))

        m_rows = [
            ROW(CELL(B("Client"), header=True), CELL(B("Bot"), header=True), CELL(B("Access"), header=True)),
            _acc_row("Main Bot", info["main"]),
            _acc_row("Helper Bot", info["helper"]),
        ]
        for wid in sorted(info.get("workers", {}).keys()):
            m_rows.append(_acc_row(f"Worker #{wid}", info["workers"][wid]))
        blocks.append(
            DETAILS(
                "🔎 Show Worker Access",
                [TABLE("Bot & Worker Access", m_rows, bordered=True, striped=True, compact=True)],
                is_open=False,
            )
        )
    blocks.append(FOOTER(f"Channel {cid} • TG Stream Control"))
    await reply_rich(message, MESSAGE(*blocks))


@new_task
async def removechannel_cmd(_, message: Message):
    args = (message.text or "").split()
    if len(args) < 2:
        return await reply_rich(
            message,
            MESSAGE(H("❌ Invalid Usage", size=3), PRE("/removechannel <channel_id>", language="text")),
        )
    try:
        cid = int(args[1])
    except ValueError:
        return await reply_rich(message, MESSAGE(H("❌ Invalid Channel ID", size=3), P("Channel ID must be numeric.")))

    if not await controller.remove_channel(cid):
        return await reply_rich(message, MESSAGE(H("❌ Not Found", size=3), P(CONCAT("Channel ", CODE(cid), " is not registered."))))

    await reply_rich(
        message,
        MESSAGE(
            H("🗑 Channel Removed", size=2),
            TABLE(
                "Channel Removed",
                [
                    KV_ROW("Channel ID", CODE(cid)),
                    KV_ROW("Status", CONCAT("🛑 ", B("Stopped & Removed"))),
                ],
                bordered=True,
                compact=True,
            ),
            FOOTER(f"Channel {cid} • TG Stream Control"),
        ),
    )


@new_task
async def check_cmd(_, message: Message):
    args = (message.text or "").split()[1:]
    target_cids: list[int] | None = None
    if args:
        try:
            target_cids = list(dict.fromkeys(int(a) for a in args))
        except ValueError:
            return await reply_rich(
                message,
                MESSAGE(
                    H("❌ Invalid Channel ID", size=3),
                    P("Pass a numeric channel ID, or run /check alone for all active channels:"),
                    PRE("/check\n/check -1001234567890", language="text"),
                ),
            )
        await ClientManager.check_channels_membership(target_cids)
    else:
        channels = list(controller.playlist_managers.keys())
        if channels:
            await ClientManager.check_channels_membership(channels)

    await reply_rich(message, _build_check_rich(target_cids))


@new_task
async def check_callback(_, query: CallbackQuery):
    if query.data == "check_cb:close":
        await query.answer("Closed.")
        return await query.message.delete()
    if query.data == "check_cb:refresh" or query.data.startswith("check_cb:refresh:"):
        await query.answer("🔄 Checking channel membership…")
        target_cids: list[int] | None = None
        if query.data.startswith("check_cb:refresh:"):
            raw = query.data.split(":", 2)[2]
            try:
                target_cids = [int(x) for x in raw.split(",") if x.strip()]
            except ValueError:
                target_cids = None

        channels = target_cids if target_cids is not None else list(controller.playlist_managers.keys())
        if channels:
            await ClientManager.check_channels_membership(channels)
        await safe_edit(query.message, _build_check_rich(target_cids), reply_markup=None)
        return
    await query.answer()
