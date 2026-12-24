import asyncio
import os
import re
import tempfile
from datetime import datetime
from time import monotonic
from pyrogram import filters
from pyrogram.enums import ButtonStyle
from pyrogram.handlers import MessageHandler
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from tgstream import StartTime, controller, handler_dict, timezone
from tgstream.utils.pro import fmt_uptime
from time import time
from tgstream.config import Telegram
from tgstream.helpers import web_server
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.seek_preview import (
    _METADATA_CACHE,
    VIDEO_COVER_SEEK_SECONDS,
    extract_seek_preview,
    probe_video_metadata,
)
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import enrich_log_channel_ids, get_logger
from tgstream.content import (
    SEEK_FORMAT_HINT,
    SEEK_FORMAT_USAGE,
    SEEK_PERCENTAGE_EXAMPLES,
    SEEK_START_FORMAT_HINT,
    UI_CHANNEL_ID,
    UI_STATUS,
    UI_CLIENT,
    UI_PLAYLIST,
    UI_TRACK,
    UI_PLAYLIST_EMPTY,
    UI_NO_CHANNELS,
    UI_SELECT_CHANNEL,
    UI_STREAM_MONITOR,
    UI_INVALID_USAGE,
    UI_INVALID_CHANNEL_ID,
    UI_CHANNEL_NOT_FOUND,
    UI_CHANNEL_REMOVED,
    UI_CHANNEL_ID_MUST_BE_NUMERIC,
    FOOTER_TG_STREAM_CONTROL,
    FOOTER_TG_STREAM_REMOTE,
    ALERT_TITLES,
    UI_MESSAGES,
    FOOTER_CHANNEL_CONTROL,
    FOOTER_CHANNEL_REMOTE,
    FOOTER_CHANNEL_MSG_REMOTE,
    FOOTER_CHANNEL_TIMEOUT_REMOTE,
    FOOTER_EXPIRES_IN,
    FOOTER_TIMEOUT,
    FOOTER_TOTAL_TIMEOUT,
    FOOTER_MONITORED_CHANNELS,
    FOOTER_LOG_UPDATED,
    FOOTER_ALL_ACCESS_OK,
    FOOTER_ALL_ACCESS_ISSUES,
    FOOTER_SAME_NETWORK,
    UI_LABELS,
    UI_TITLES,
    UI_BUTTONS,
    UI_TOASTS,
    UI_STARTED_AND_SAVED,
    UI_STOPPED_AND_REMOVED,
)
from tgstream.utils.button import Button
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import (
    SetInterval,
    auto_delete_message,
    clamp_seek_seconds,
    delete_message,
    event_handler,
    format_seek_ts,
    get_thumb_download_target,
    is_media,
    is_video_document,
    new_task,
    parse_seek_spec,
)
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
    PHOTO,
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

LOGGER = get_logger("tgstream.handlers.status")


# ──────────────────────────────────────────
#  Interval & lock registries (keyed by (chat_id, msg_id))
# ──────────────────────────────────────────

status_intervals: dict = {}   # (chat_id, msg_id) → SetInterval  (global status panel)
remote_intervals: dict = {}   # (chat_id, msg_id) → SetInterval  (per-channel panel)
dashboard_intervals: dict = {}  # (chat_id, msg_id) → SetInterval (control dashboard)
log_intervals: dict    = {}   # (chat_id, msg_id) → SetInterval  (live log viewer)
log_states: dict       = {}   # (chat_id, msg_id) → (mode, page)
_interval_registries = (
    status_intervals,
    remote_intervals,
    dashboard_intervals,
    log_intervals,
)
confirm_locks: set     = set()   # (chat_id, msg_id) blocked during confirm dialogs
jump_sessions: dict    = {}   # (chat_id, msg_id) → interactive jump state
seek_sessions: dict    = {}   # (chat_id, msg_id) → interactive seek prompt state
remote_cover_cache: dict = {} # (cid, msg_id) → uploaded file_id | temp jpg path | "__NONE__"
remote_panel_state: dict = {} # (chat_id, msg_id) → {"cid": int|None, "gen": int, "track_mid": int}
remote_cover_tasks: dict = {} # (chat_id, msg_id) → asyncio.Task
control_dashboard_pages: dict[tuple[int, int], int] = {}

JUMP_TIMEOUT = 120
JUMP_PER_PAGE = 12
SEEK_TIMEOUT = 60
STATUS_CHANNELS_PER_PAGE = 4
CONTROL_CHANNELS_PER_PAGE = 4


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
    return await edit_rich(message, content, reply_markup=reply_markup)


# ──────────────────────────────────────────
#  Status panel builders
# ──────────────────────────────────────────

def _status_channel_msg_id(stream: dict, player: dict) -> int:
    raw_mid = player.get("current_id") or stream.get("msg_id")
    try:
        return int(raw_mid) if raw_mid not in (None, "", "—") else 0
    except (TypeError, ValueError):
        return 0


def _status_page_channels(page: int = 0) -> tuple[list[int], int, int, int]:
    channels = list(controller.playlist_managers)
    total_pages = max(1, (len(channels) + STATUS_CHANNELS_PER_PAGE - 1) // STATUS_CHANNELS_PER_PAGE)
    page = max(0, min(int(page), total_pages - 1))
    start = page * STATUS_CHANNELS_PER_PAGE
    return channels[start : start + STATUS_CHANNELS_PER_PAGE], page, total_pages, len(channels)


def build_status_text(
    cover_map: dict[int, str] | None = None,
    loading_cids: set[int] | None = None,
    page: int = 0,
):
    channels, page, total_pages, total_channels = _status_page_channels(page)

    if not total_channels:
        return MESSAGE(
            H(f"📡 {UI_STREAM_MONITOR}", size=2),
            P(I(f"📭 {UI_NO_CHANNELS}")),
        )

    title = f"📡 {UI_STREAM_MONITOR}"
    if total_pages > 1:
        title += f" • {UI_BUTTONS['page_indicator'].format(page=page + 1, pages=total_pages)}"
    uptime_str = fmt_uptime(time() - StartTime)
    blocks = [
        H(title, size=2),
        P(CONCAT("⏱ Runtime: ", CODE(uptime_str), "  ·  🤖 Workers: ", CODE(len(ClientManager.multi_clients)))),
    ]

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
        cur_mid_int  = _status_channel_msg_id(stream, player)
        stream_mid   = stream.get("msg_id")
        switching    = bool(
            cur_mid_int > 0
            and (stream_mid is None or str(stream_mid) != str(cur_mid_int))
        )

        blocks.append(DIVIDER())

        if total_tracks == 0:
            rows = [
                KV_ROW(UI_CHANNEL_ID, CODE(cid)),
                KV_ROW(UI_STATUS, CONCAT(icon, " ", B(label))),
                KV_ROW(UI_CLIENT, CODE(f"#{client_idx}")),
                KV_ROW(UI_PLAYLIST, I(f"📭 {UI_PLAYLIST_EMPTY}")),
            ]
        elif not stream.get("running"):
            rows = [
                KV_ROW(UI_CHANNEL_ID, CODE(cid)),
                KV_ROW(UI_STATUS, CONCAT(icon, " ", B(label))),
                KV_ROW(UI_CLIENT, CODE(f"#{client_idx}")),
                KV_ROW(UI_TRACK, CONCAT(CODE(track_str), "  ·  🆔 ", CODE(cur_mid_int or "—"))),
            ]
        else:
            pct       = 0 if switching else stream.get("progress", 0)
            bar       = progress_bar(pct)
            done      = fmt_size(0 if switching else stream.get("bytes_sent", 0))
            total_sz  = fmt_size(0 if switching else stream.get("file_size", 0))
            speed     = fmt_speed(0 if switching else stream.get("speed", 0))
            duration  = fmt_duration(0 if switching else stream.get("duration", 0))
            msg_id    = cur_mid_int or "?"
            file_name = fmt_name(f"Switching to #{cur_mid_int}…" if switching else stream.get("file_name", "?"), 32)
            cur_chunk = 0 if switching else stream.get("current_part", 0)
            tot_chunk = 0 if switching else stream.get("total_parts", 0)
            pos_str, ends_str, _ = ("—", UI_MESSAGES["switching_track"], UI_MESSAGES["switching"]) if switching else fmt_playback_end(ctrl, data.get("playback"))

            rows = [
                KV_ROW(UI_LABELS["status"], CONCAT(icon, " ", B(label), "  ·  🤖 ", CODE(f"#{client_idx}"))),
                KV_ROW(UI_LABELS["track"], CONCAT(CODE(track_str), "  ·  🆔 ", CODE(msg_id))),
                KV_ROW(UI_LABELS["file"], CODE(file_name)),
                KV_ROW(UI_LABELS["playback"], CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
                KV_ROW(UI_LABELS["progress"], CONCAT(bar, " ", B(f"{pct:.1f}%"))),
                KV_ROW(UI_LABELS["size"], CONCAT(CODE(done), " / ", CODE(total_sz))),
                KV_ROW(UI_LABELS["speed"], CONCAT("⚡ ", CODE(speed), "  ·  🕒 ", CODE(duration))),
                KV_ROW(UI_LABELS["parts"], CODE(f"{cur_chunk}/{tot_chunk}")),
            ]

        blocks.append(TABLE(f"📺 {ch_name}", rows, bordered=True, striped=True, compact=True))

        if cur_mid_int > 0:
            if cover_map is not None and cid in cover_map:
                cover_ref = cover_map[cid] or None
            else:
                cover_ref = _resolve_cached_cover(cid, cur_mid_int)

            raw_fname = f"Switching to #{cur_mid_int}…" if switching else (stream.get("file_name") or f"Msg #{cur_mid_int}")
            cover_caption = fmt_name(f"#{cur_mid_int} • {raw_fname}", 64)
            if cover_ref:
                blocks.append(DETAILS(f"🎬 {UI_TITLES['now_playing_cover']}", [PHOTO(cover_ref, caption=cover_caption)], is_open=False))
            elif loading_cids and cid in loading_cids:
                blocks.append(
                    DETAILS(
                        f"⏳ {UI_TITLES['loading_video_cover']}",
                        [P(I(f"⏳ {UI_MESSAGES['fetching_cover']}"))],
                        is_open=False,
                    )
                )
            else:
                blocks.append(
                    DETAILS(
                        f"🎬 {UI_TITLES['now_playing_cover']}",
                        [P(I(f"🎞 {UI_MESSAGES['no_cover_thumbnail']}"))],
                        is_open=False,
                    )
                )

    blocks.append(FOOTER(FOOTER_MONITORED_CHANNELS.format(count=total_channels)))
    return MESSAGE(*blocks)


def build_status_buttons(auto: bool = False, page: int = 0) -> object:
    _, page, total_pages, _ = _status_page_channels(page)
    btn = ButtonBuilder()
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", "status_refresh", "header", style=ButtonStyle.PRIMARY)
    btn.data_button(
        f"⏱ {UI_BUTTONS['auto_on']}" if auto else f"⏱ {UI_BUTTONS['auto']}",
        "status_auto_off" if auto else "status_auto_on",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )
    btn.data_button(f"🎛 {UI_BUTTONS['control_panel']}", "remote_dashboard", style=ButtonStyle.PRIMARY)
    if total_pages > 1:
        if page > 0:
            btn.data_button(
                f"⬅️ {UI_BUTTONS['previous']}",
                f"status_page:{page - 1}",
                "footer",
                style=ButtonStyle.PRIMARY,
            )
        btn.data_button(
            UI_BUTTONS["page_indicator"].format(page=page + 1, pages=total_pages),
            "status_page_info",
            "footer",
            style=ButtonStyle.PRIMARY,
        )
        if page + 1 < total_pages:
            btn.data_button(
                f"{UI_BUTTONS['next']} ➡️",
                f"status_page:{page + 1}",
                "footer",
                style=ButtonStyle.PRIMARY,
            )
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "status_close", "footer", style=ButtonStyle.DANGER)
    return btn.build_menu(1, f_cols=4)


# ──────────────────────────────────────────
#  Dashboard (channel list)
# ──────────────────────────────────────────

def _dashboard_page_channels(page: int = 0) -> tuple[list[int], int, int, int]:
    channels = list(controller.playlist_managers)
    total_pages = max(1, (len(channels) + CONTROL_CHANNELS_PER_PAGE - 1) // CONTROL_CHANNELS_PER_PAGE)
    page = max(0, min(int(page), total_pages - 1))
    start = page * CONTROL_CHANNELS_PER_PAGE
    return channels[start : start + CONTROL_CHANNELS_PER_PAGE], page, total_pages, len(channels)


def _dashboard_bulk_targets() -> dict[str, list[int]]:
    channels = list(controller.playlist_managers)
    targets = {
        "start": [],
        "pause": [],
        "resume": [],
        "restart": channels,
        "stop": [],
    }

    for cid in channels:
        ctrl = controller.states.get(cid)
        if ctrl is None:
            continue
        running = bool(ctrl.get("running"))
        paused = bool(ctrl.get("paused"))
        if not running:
            targets["start"].append(cid)
        if running and not paused:
            targets["pause"].append(cid)
        if running and paused:
            targets["resume"].append(cid)
        if running:
            targets["stop"].append(cid)

    return targets


def build_dashboard(page: int = 0, auto: bool = False) -> tuple[object, object]:
    channels, page, total_pages, total_channels = _dashboard_page_channels(page)
    bulk_targets = _dashboard_bulk_targets()
    btn = ButtonBuilder()
    btn.data_button(
        f"🔄 {UI_BUTTONS['refresh']}",
        "remote_dashboard_refresh",
        "header",
        style=ButtonStyle.PRIMARY,
    )
    btn.data_button(
        f"⏱ {UI_BUTTONS['auto_on']}" if auto else f"⏱ {UI_BUTTONS['auto']}",
        "remote_dashboard_auto_off" if auto else "remote_dashboard_auto_on",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )

    if not total_channels:
        rich = MESSAGE(
            H(f"🎛 {UI_TITLES['stream_control_panel']}", size=2),
            P(I(UI_MESSAGES["no_channels_available"])),
        )
    else:
        rows = [ROW(
            CELL(B(UI_LABELS["channel"]), header=True),
            CELL(B(UI_LABELS["state"]), header=True),
            CELL(B(UI_LABELS["track"]), header=True),
            CELL(B(UI_LABELS["ends"]), header=True),
        )]

        for index, cid in enumerate(channels):
            data   = controller.status(cid)
            ctrl   = data["controller"]
            stream = data["stream"]
            player = data["player"]
            plist  = data["playlist"]

            icon, label = state_icon(ctrl, stream)
            track       = player.get("current_index", 0) + 1
            total       = player.get("playlist_size", 0)
            ch_name     = plist.get("channel_name") or str(cid)
            _, _, compact_ends = fmt_playback_end(ctrl, data.get("playback"))

            rows.append(ROW(
                CELL(ch_name),
                CELL(CONCAT(icon, " ", label)),
                CELL(CODE(f"{track}/{total}")),
                CELL(CODE(compact_ends)),
            ))

            btn.data_button(
                UI_BUTTONS["channel_select"].format(
                    icon=icon,
                    name=ch_name,
                    track=track,
                    total=total,
                ),
                f"remote_open:{cid}",
                style=(
                    ButtonStyle.SUCCESS
                    if (ctrl and ctrl.get("running") and not ctrl.get("paused"))
                    else (ButtonStyle.PRIMARY if (ctrl and ctrl.get("paused")) else None)
                ),
            )
            btn.new_row()

        btn.new_row()
        prompt = UI_SELECT_CHANNEL
        if total_pages > 1:
            prompt = f"{prompt} • {UI_BUTTONS['page_indicator'].format(page=page + 1, pages=total_pages)}"
        rich = MESSAGE(
            H(f"🎛 {UI_TITLES['stream_control_panel']}", size=2),
            P(prompt),
            TABLE("Channels Overview", rows, bordered=True, striped=True, compact=True),
        )

    btn.data_button(
        f"▶️ {UI_BUTTONS['bulk_command_count'].format(label=UI_BUTTONS['start_all'], count=len(bulk_targets['start']))}",
        "remote_start_all",
        style=ButtonStyle.SUCCESS,
    )
    btn.data_button(
        f"⏸ {UI_BUTTONS['bulk_command_count'].format(label=UI_BUTTONS['pause_all'], count=len(bulk_targets['pause']))}",
        "remote_pause_all",
        style=ButtonStyle.PRIMARY,
    )
    btn.new_row()
    btn.data_button(
        f"▶️ {UI_BUTTONS['bulk_command_count'].format(label=UI_BUTTONS['resume_all'], count=len(bulk_targets['resume']))}",
        "remote_resume_all",
        style=ButtonStyle.SUCCESS,
    )
    btn.data_button(
        f"🔁 {UI_BUTTONS['bulk_command_count'].format(label=UI_BUTTONS['restart_all'], count=len(bulk_targets['restart']))}",
        "remote_restart_all",
        style=ButtonStyle.PRIMARY,
    )
    btn.new_row()
    btn.data_button(
        f"🛑 {UI_BUTTONS['bulk_command_count'].format(label=UI_BUTTONS['stop_all'], count=len(bulk_targets['stop']))}",
        "remote_stop_all",
        style=ButtonStyle.DANGER,
    )
    btn.new_row()
    if total_pages > 1:
        if page > 0:
            btn.data_button(f"⬅️ {UI_BUTTONS['previous']}", f"remote_dashboard_page:{page - 1}", style=ButtonStyle.PRIMARY)
        if page + 1 < total_pages:
            btn.data_button(f"{UI_BUTTONS['next']} ➡️", f"remote_dashboard_page:{page + 1}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"📡 {UI_STATUS}", "remote_status", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", "footer", style=ButtonStyle.DANGER)

    return rich, btn.build_menu(b_cols=2, h_cols=2, f_cols=2)


def _dashboard_for_key(key: tuple[int, int], auto: bool | None = None) -> tuple[object, object]:
    _, page, _, _ = _dashboard_page_channels(control_dashboard_pages.get(key, 0))
    control_dashboard_pages[key] = page
    return build_dashboard(
        page,
        _interval_enabled(dashboard_intervals, key) if auto is None else auto,
    )


# ──────────────────────────────────────────
#  Per-channel panel
# ──────────────────────────────────────────

def _resolve_cached_cover(cid: int, msg_id: int) -> str | None:
    key = (int(cid), int(msg_id))
    cached = remote_cover_cache.get(key)
    if not cached or cached == "__NONE__":
        return None
    if os.sep in cached or cached.endswith(".jpg"):
        if os.path.isfile(cached):
            return cached
        remote_cover_cache.pop(key, None)
        return None
    return cached


async def _extract_document_video_cover(client, cid: int, msg_id: int) -> str | None:
    client_index = next(
        (index for index, worker in ClientManager.multi_clients.items() if worker is client),
        -1,
    )
    try:
        path = await extract_seek_preview(
            client=client,
            cid=int(cid),
            msg_id=int(msg_id),
            seek_seconds=VIDEO_COVER_SEEK_SECONDS,
            client_index=client_index,
            exact_seek=True,
        )
    except Exception as exc:
        LOGGER.warning(
            "Could not extract document video cover for channel %s message %s: %s",
            cid,
            msg_id,
            exc,
        )
        return None
    return str(path)


async def _ensure_channel_cover(client, cid: int, target_id: int) -> str | None:
    if not target_id or int(target_id) <= 0:
        return None
    cache_key = (int(cid), int(target_id))
    cached = remote_cover_cache.get(cache_key)
    if cached == "__NONE__":
        return None
    resolved = _resolve_cached_cover(cid, target_id)
    if resolved:
        return resolved

    candidates = []
    for c in (client, ClientManager.bot, ClientManager.helper, *ClientManager.multi_clients.values()):
        if c is not None and c not in candidates:
            candidates.append(c)

    msg = None
    dl_client = client
    for c in candidates:
        if not hasattr(c, "get_messages"):
            continue
        try:
            fetched = await c.get_messages(int(cid), int(target_id))
            if fetched and not getattr(fetched, "empty", False):
                msg = fetched
                dl_client = c
                break
        except Exception:
            continue

    if msg is None:
        return None

    target_obj = get_thumb_download_target(msg) or getattr(msg, "photo", None)
    thumb_id = getattr(target_obj, "file_id", None) if target_obj is not None else None
    if not thumb_id and isinstance(target_obj, str):
        thumb_id = target_obj
    if thumb_id and hasattr(dl_client, "download_media"):
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="tg_rem_cover_", suffix=".jpg", delete=False) as tf:
                tmp_path = tf.name
            saved = await dl_client.download_media(thumb_id, file_name=tmp_path)
            if saved and os.path.isfile(saved) and os.path.getsize(saved) > 0:
                while len(remote_cover_cache) >= 64:
                    old_k = next(iter(remote_cover_cache))
                    old_v = remote_cover_cache.pop(old_k, None)
                    if old_v and (os.sep in str(old_v) or str(old_v).endswith(".jpg")):
                        _unlink_quiet(str(old_v))
                remote_cover_cache[cache_key] = saved
                return saved
        except Exception as exc:
            LOGGER.warning(
                "Could not download Telegram cover for channel %s message %s: %s",
                cid,
                target_id,
                exc,
            )
        if tmp_path and os.path.exists(tmp_path):
            _unlink_quiet(tmp_path)

    if is_video_document(msg):
        saved = await _extract_document_video_cover(dl_client, cid, target_id)
        if saved and os.path.isfile(saved) and os.path.getsize(saved) > 0:
            while len(remote_cover_cache) >= 64:
                old_k = next(iter(remote_cover_cache))
                old_v = remote_cover_cache.pop(old_k, None)
                if old_v and (os.sep in str(old_v) or str(old_v).endswith(".jpg")):
                    _unlink_quiet(str(old_v))
            remote_cover_cache[cache_key] = saved
            return saved

    remote_cover_cache[cache_key] = "__NONE__"
    return None


def build_channel_text(cid: int, cover_ref: str | None = None, loading_cover: bool = False):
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

    msg_id   = player.get("current_id") or stream.get("msg_id") or "—"
    try:
        cur_mid_int = int(msg_id) if msg_id not in (None, "", "—") else 0
    except (TypeError, ValueError):
        cur_mid_int = 0
    stream_mid = stream.get("msg_id")
    switching = bool(
        cur_mid_int > 0
        and (stream_mid is None or str(stream_mid) != str(cur_mid_int))
    )

    pct      = 0 if switching else stream.get("progress", 0)
    bar      = progress_bar(pct, 10)
    speed    = fmt_speed(0 if switching else stream.get("speed", 0))
    duration = fmt_duration(0 if switching else stream.get("duration", 0))
    done     = fmt_size(0 if switching else stream.get("bytes_sent", 0))
    total_sz = fmt_size(0 if switching else stream.get("file_size", 0))
    fname    = fmt_name(f"Switching to #{cur_mid_int}…" if switching else stream.get("file_name", "—"), 36)
    pos_str, ends_str, _ = ("—", "Switching track…", "Switching") if switching else fmt_playback_end(ctrl, data.get("playback"))
    if cover_ref is None and cur_mid_int > 0:
        cover_ref = _resolve_cached_cover(cid, cur_mid_int)

    local_base, network_base = web_server.get_base_urls()
    rows = [
        KV_ROW(UI_LABELS["channel_id"], CODE(cid)),
        KV_ROW(UI_LABELS["status"], CONCAT(icon, " ", B(label), "  ·  🤖 ", CODE(f"#{client_idx}"))),
        KV_ROW(UI_LABELS["track"], CONCAT(CODE(f"{track}/{total}"), "  ·  🔜 Next ", CODE(next_id))),
        KV_ROW(UI_LABELS["msg_id"], CODE(msg_id)),
        KV_ROW(UI_LABELS["file"], CODE(fname)),
        KV_ROW(UI_LABELS["ends"], CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
        KV_ROW(UI_LABELS["metrics"], CONCAT("🕒 ", CODE(duration), "  ·  ⚡ ", CODE(speed))),
        KV_ROW(UI_LABELS["progress"], CONCAT(bar, " ", B(f"{pct:.1f}%"))),
        KV_ROW(UI_LABELS["size"], CONCAT(CODE(done), " / ", CODE(total_sz))),
        KV_ROW(UI_LABELS["next_scan"], CODE(scan_str)),
        KV_ROW(UI_LABELS["local_url"], CODE(f"{local_base}/hls/{cid}/index.m3u8")),
    ]
    if network_base:
        rows.append(KV_ROW(UI_LABELS["network_url"], CODE(f"{network_base}/hls/{cid}/index.m3u8")))

    cover_caption = fmt_name(f"#{cur_mid_int} • {fname}", 64) if cur_mid_int > 0 else fmt_name(fname, 64)
    if cover_ref:
        details_block = DETAILS("🎬 Now Playing Cover", [PHOTO(cover_ref, caption=cover_caption)], is_open=False)
    elif loading_cover:
        details_block = DETAILS(
            "⏳ Loading Video Cover…",
            [P(I("⏳ Fetching cover thumbnail in background…"))],
            is_open=False,
        )
    else:
        details_block = DETAILS(
            "🎬 Now Playing Cover",
            [P(I("🎞 No cover thumbnail available for this track."))],
            is_open=False,
        )

    return MESSAGE(
        H(f"📺 {fmt_name(ch_name, 32)}", size=2),
        TABLE("Live Stream Remote", rows, bordered=True, striped=True, compact=True),
        details_block,
        FOOTER(FOOTER_CHANNEL_REMOTE.format(cid=cid)),
    )


def build_channel_buttons(cid: int, auto: bool = False) -> object:
    states = getattr(controller, "states", None)
    ctrl = states.get(cid) if isinstance(states, dict) else None
    if ctrl is None and hasattr(controller, "status"):
        try:
            ctrl = (controller.status(cid) or {}).get("controller")
        except Exception:
            ctrl = None
    is_paused = bool((ctrl or {}).get("paused"))

    btn = ButtonBuilder()
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", f"remote_refresh:{cid}", "header", style=ButtonStyle.PRIMARY)
    btn.data_button(
        f"⏱ {UI_BUTTONS['auto_on']}" if auto else f"⏱ {UI_BUTTONS['auto']}",
        f"remote_auto_off:{cid}" if auto else f"remote_auto_on:{cid}",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )

    btn.data_button(f"⏮ {UI_BUTTONS['previous']}", f"remote_prev:{cid}", style=ButtonStyle.PRIMARY)
    if is_paused:
        btn.data_button(f"▶️ {UI_BUTTONS['resume']}", f"remote_resume:{cid}", style=ButtonStyle.SUCCESS)
    else:
        btn.data_button(f"⏸ {UI_BUTTONS['pause']}", f"remote_pause:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏭ {UI_BUTTONS['next']}", f"remote_next:{cid}", style=ButtonStyle.PRIMARY)

    btn.new_row()
    btn.data_button(f"⏪ {UI_BUTTONS['seek_back_30']}", f"remote_seek:{cid}:-30", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏱ {UI_BUTTONS['seek']}", f"remote_seek_prompt:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏩ {UI_BUTTONS['seek_forward_30']}", f"remote_seek:{cid}:30", style=ButtonStyle.PRIMARY)

    btn.new_row()
    btn.data_button(f"🎯 {UI_BUTTONS['jump_to']}", f"remote_jump:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"🖼 {UI_BUTTONS['seek_preview']}", f"remote_seek_preview:{cid}", style=ButtonStyle.PRIMARY)

    btn.new_row()
    btn.data_button(f"🔁 {UI_BUTTONS['restart']}", f"remote_confirm:restart:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"💥 {UI_BUTTONS['hard_reset']}", f"remote_confirm:reset:{cid}", style=ButtonStyle.DANGER)

    btn.data_button(f"🏠 {UI_BUTTONS['dashboard']}", "remote_dashboard", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", "footer", style=ButtonStyle.DANGER)
    return btn.build_menu(3)


def build_channel_page(
    cid: int,
    auto: bool = False,
    cover_ref: str | None = None,
    loading_cover: bool = False,
) -> tuple[object, object]:
    return (
        build_channel_text(cid, cover_ref=cover_ref, loading_cover=loading_cover),
        build_channel_buttons(cid, auto),
    )


def _invalidate_remote_panel(key: tuple[int, int]) -> None:
    st = remote_panel_state.get(key)
    if st:
        st["cid"] = None
        st["track_mid"] = 0
        st["gen"] = st.get("gen", 0) + 1
    task = remote_cover_tasks.pop(key, None)
    if task and not task.done():
        cur = None
        try:
            cur = asyncio.current_task()
        except RuntimeError:
            pass
        if task is not cur:
            task.cancel()


async def _bg_attach_channel_cover(
    client,
    message,
    key: tuple[int, int],
    cid: int,
    target_mid: int,
    gen: int,
) -> None:
    try:
        cover_ref = await _ensure_channel_cover(client, cid, target_mid)
        cur_st = remote_panel_state.get(key)
        if (
            not cur_st
            or cur_st.get("cid") != cid
            or cur_st.get("gen") != gen
            or key in confirm_locks
            or key in jump_sessions
            or cid not in controller.playlist_managers
        ):
            return

        data = controller.status(cid)
        raw_now = (data.get("player") or {}).get("current_id") or (data.get("stream") or {}).get("msg_id")
        try:
            now_mid = int(raw_now) if raw_now is not None else 0
        except (TypeError, ValueError):
            now_mid = 0
        if now_mid != target_mid:
            return

        auto_now = _interval_enabled(remote_intervals, key)
        text, markup = build_channel_page(cid, auto_now, cover_ref=cover_ref or "", loading_cover=False)
        try:
            edited_msg = await safe_edit(message, text, reply_markup=markup)
        except Exception:
            if cover_ref:
                if os.path.isfile(str(cover_ref)):
                    _unlink_quiet(str(cover_ref))
                remote_cover_cache[(cid, target_mid)] = "__NONE__"
                text_fb, markup_fb = build_channel_page(cid, auto_now, cover_ref="", loading_cover=False)
                await safe_edit(message, text_fb, reply_markup=markup_fb)
            return

        if cover_ref:
            uploaded_fid = _extract_uploaded_photo_file_id(edited_msg)
            if uploaded_fid:
                if os.path.isfile(str(cover_ref)):
                    _unlink_quiet(str(cover_ref))
                remote_cover_cache[(cid, target_mid)] = uploaded_fid
    except asyncio.CancelledError:
        return
    except Exception:
        return
    finally:
        cur_task = None
        try:
            cur_task = asyncio.current_task()
        except RuntimeError:
            pass
        if cur_task is not None and remote_cover_tasks.get(key) is cur_task:
            remote_cover_tasks.pop(key, None)


async def _edit_channel_page(client, message, cid: int, auto: bool = False):
    chat_id = message.chat.id
    msg_id = message.id
    key = (chat_id, msg_id)

    if cid not in controller.playlist_managers:
        await _recover_stale_control_panel(key, message)
        return

    data = controller.status(cid)
    raw_mid = (data.get("player") or {}).get("current_id") or (data.get("stream") or {}).get("msg_id")
    try:
        cur_mid_int = int(raw_mid) if raw_mid is not None else 0
    except (TypeError, ValueError):
        cur_mid_int = 0

    prev = remote_panel_state.get(key)
    existing_task = remote_cover_tasks.get(key)
    same_track_running = (
        existing_task is not None
        and not existing_task.done()
        and prev is not None
        and prev.get("cid") == int(cid)
        and prev.get("track_mid") == cur_mid_int
    )
    if same_track_running:
        gen = prev["gen"]
    else:
        gen = (prev.get("gen", 0) if prev else 0) + 1
        if existing_task and not existing_task.done():
            existing_task.cancel()
        remote_cover_tasks.pop(key, None)
    remote_panel_state[key] = {"mode": "channel", "cid": int(cid), "gen": gen, "track_mid": cur_mid_int}

    cache_val = remote_cover_cache.get((int(cid), cur_mid_int)) if cur_mid_int > 0 else "__NONE__"
    cached_ref = _resolve_cached_cover(cid, cur_mid_int) if cur_mid_int > 0 else None
    can_fetch = client is not None and (hasattr(client, "get_messages") or ClientManager.bot is not None)
    need_bg = cur_mid_int > 0 and cached_ref is None and cache_val != "__NONE__" and can_fetch

    text, markup = build_channel_page(cid, auto, cover_ref=cached_ref or "", loading_cover=need_bg)
    edited_msg = None
    try:
        edited_msg = await safe_edit(message, text, reply_markup=markup)
    except Exception:
        if cached_ref:
            if os.path.isfile(str(cached_ref)):
                _unlink_quiet(str(cached_ref))
            if cur_mid_int > 0:
                remote_cover_cache[(int(cid), cur_mid_int)] = "__NONE__"
            text_no_photo, markup = build_channel_page(cid, auto, cover_ref="", loading_cover=False)
            edited_msg = await safe_edit(message, text_no_photo, reply_markup=markup)
            cached_ref = None
            need_bg = False
        else:
            raise

    if cached_ref and cur_mid_int > 0:
        uploaded_fid = _extract_uploaded_photo_file_id(edited_msg)
        cache_key = (int(cid), cur_mid_int)
        if uploaded_fid:
            if os.path.isfile(str(cached_ref)):
                _unlink_quiet(str(cached_ref))
            remote_cover_cache[cache_key] = uploaded_fid
    elif need_bg and not same_track_running:
        remote_cover_tasks[key] = asyncio.create_task(
            _bg_attach_channel_cover(client, message, key, int(cid), cur_mid_int, gen)
        )
    return edited_msg


# ──────────────────────────────────────────
#  Auto-refresh callbacks
# ──────────────────────────────────────────

def _extract_all_uploaded_photo_file_ids(edited_msg) -> list[str]:
    rt = getattr(edited_msg, "rich_text", None)
    found: list[str] = []

    def _walk(blocks):
        for blk in (blocks or []):
            photo = getattr(blk, "photo", None)
            fid = getattr(photo, "file_id", None) if photo is not None else None
            if fid:
                found.append(fid)
            sub = getattr(blk, "blocks", None)
            if sub:
                _walk(sub)

    _walk(getattr(rt, "blocks", None))
    return found


def _collect_status_cover_state(client, page: int = 0):
    can_fetch = client is not None and (hasattr(client, "get_messages") or ClientManager.bot is not None)
    cover_map: dict[int, str] = {}
    missing_targets: list[tuple[int, int]] = []
    photo_targets: list[tuple[int, int, str]] = []

    channels, _, _, _ = _status_page_channels(page)
    for cid in channels:
        data = controller.status(cid)
        cur_mid_int = _status_channel_msg_id(data.get("stream") or {}, data.get("player") or {})
        if cur_mid_int <= 0:
            continue
        resolved = _resolve_cached_cover(cid, cur_mid_int)
        cache_val = remote_cover_cache.get((int(cid), cur_mid_int))
        if resolved:
            cover_map[cid] = resolved
            photo_targets.append((int(cid), cur_mid_int, resolved))
        elif cache_val != "__NONE__" and can_fetch:
            cover_map[cid] = ""
            missing_targets.append((int(cid), cur_mid_int))
        else:
            cover_map[cid] = ""
    return cover_map, missing_targets, photo_targets


def _cache_uploaded_status_photos(edited_msg, photo_targets: list[tuple[int, int, str]]) -> None:
    if not edited_msg or not photo_targets:
        return
    fids = _extract_all_uploaded_photo_file_ids(edited_msg)
    if len(fids) != len(photo_targets):
        return
    for (cid, mid, cover_ref), fid in zip(photo_targets, fids):
        if fid:
            if os.path.isfile(str(cover_ref)):
                _unlink_quiet(str(cover_ref))
            remote_cover_cache[(int(cid), int(mid))] = fid


async def _bg_attach_status_covers(
    client,
    message,
    key: tuple[int, int],
    targets: tuple[tuple[int, int], ...],
    gen: int,
    page: int,
) -> None:
    try:
        await asyncio.gather(
            *(_ensure_channel_cover(client, cid, mid) for cid, mid in targets),
            return_exceptions=True,
        )
        cur_st = remote_panel_state.get(key)
        if (
            not cur_st
            or cur_st.get("mode") != "status"
            or cur_st.get("gen") != gen
            or key in confirm_locks
            or key in jump_sessions
        ):
            return

        cover_map, _, photo_targets = _collect_status_cover_state(client, page)
        auto_now = _interval_enabled(status_intervals, key)
        rich = build_status_text(cover_map=cover_map, loading_cids=None, page=page)
        markup = build_status_buttons(auto_now, page=page)
        try:
            edited_msg = await safe_edit(message, rich, reply_markup=markup)
        except Exception:
            if photo_targets:
                for cid, mid, cover_ref in photo_targets:
                    if os.path.isfile(str(cover_ref)):
                        _unlink_quiet(str(cover_ref))
                    remote_cover_cache[(int(cid), int(mid))] = "__NONE__"
                fb_map = {c: "" for c in cover_map}
                await safe_edit(
                    message,
                    build_status_text(cover_map=fb_map, loading_cids=None, page=page),
                    reply_markup=markup,
                )
            return

        _cache_uploaded_status_photos(edited_msg, photo_targets)
    except asyncio.CancelledError:
        return
    except Exception:
        return
    finally:
        cur_task = None
        try:
            cur_task = asyncio.current_task()
        except RuntimeError:
            pass
        if cur_task is not None and remote_cover_tasks.get(key) is cur_task:
            remote_cover_tasks.pop(key, None)


async def _send_or_edit_status(
    client,
    target_msg,
    auto: bool = False,
    *,
    is_reply: bool = False,
    page: int | None = None,
):
    key = None if is_reply else (target_msg.chat.id, target_msg.id)
    previous_state = remote_panel_state.get(key, {}) if key else {}
    requested_page = previous_state.get("page", 0) if page is None else page
    _, page, _, _ = _status_page_channels(requested_page)

    cover_map, missing_targets, photo_targets = _collect_status_cover_state(client, page)
    targets_tuple = tuple(missing_targets)
    loading_cids = {c for c, _ in missing_targets}
    rich = build_status_text(cover_map=cover_map, loading_cids=loading_cids, page=page)
    markup = build_status_buttons(auto, page=page)

    same_status_running = False
    if is_reply:
        try:
            status_msg = await reply_rich(target_msg, rich, reply_markup=markup)
        except Exception:
            if photo_targets:
                for cid, mid, cover_ref in photo_targets:
                    if os.path.isfile(str(cover_ref)):
                        _unlink_quiet(str(cover_ref))
                    remote_cover_cache[(int(cid), int(mid))] = "__NONE__"
                photo_targets = []
                fb_map = {c: "" for c in cover_map}
                status_msg = await reply_rich(
                    target_msg,
                    build_status_text(cover_map=fb_map, loading_cids=loading_cids, page=page),
                    reply_markup=markup,
                )
            else:
                raise
        if status_msg is None:
            return None
        key = (status_msg.chat.id, status_msg.id)
        prev = remote_panel_state.get(key)
        gen = (prev.get("gen", 0) if prev else 0) + 1
        remote_panel_state[key] = {
            "mode": "status",
            "cid": None,
            "track_mid": 0,
            "gen": gen,
            "targets": targets_tuple,
            "page": page,
        }
    else:
        prev = previous_state
        existing_task = remote_cover_tasks.get(key)
        same_status_running = (
            existing_task is not None
            and not existing_task.done()
            and prev is not None
            and prev.get("mode") == "status"
            and prev.get("targets") == targets_tuple
            and prev.get("page", 0) == page
        )
        if same_status_running:
            gen = prev["gen"]
        else:
            gen = (prev.get("gen", 0) if prev else 0) + 1
            if existing_task and not existing_task.done():
                existing_task.cancel()
            remote_cover_tasks.pop(key, None)
        remote_panel_state[key] = {
            "mode": "status",
            "cid": None,
            "track_mid": 0,
            "gen": gen,
            "targets": targets_tuple,
            "page": page,
        }
        try:
            status_msg = await safe_edit(target_msg, rich, reply_markup=markup)
        except Exception:
            if photo_targets:
                for cid, mid, cover_ref in photo_targets:
                    if os.path.isfile(str(cover_ref)):
                        _unlink_quiet(str(cover_ref))
                    remote_cover_cache[(int(cid), int(mid))] = "__NONE__"
                photo_targets = []
                fb_map = {c: "" for c in cover_map}
                status_msg = await safe_edit(
                    target_msg,
                    build_status_text(cover_map=fb_map, loading_cids=loading_cids, page=page),
                    reply_markup=markup,
                )
            else:
                raise
        if status_msg is None:
            status_msg = target_msg

    _cache_uploaded_status_photos(status_msg, photo_targets)
    if missing_targets and not same_status_running:
        remote_cover_tasks[key] = asyncio.create_task(
            _bg_attach_status_covers(client, status_msg, key, targets_tuple, gen, page)
        )
    return status_msg


async def auto_refresh_status(client, chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    if key in confirm_locks:
        return
    msg = None
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cleanup_message(chat_id, msg_id)
            return
        if not _interval_enabled(status_intervals, key):
            return
        auto = True
        await _send_or_edit_status(client, msg, auto=auto, is_reply=False)
    except Exception as exc:
        async def refresh_off():
            if msg and not msg.empty:
                await _send_or_edit_status(client, msg, auto=False, is_reply=False)

        await _stop_failed_auto_refresh(
            key, "status", exc, refresh_off if msg else None
        )


async def auto_refresh_dashboard(client, chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    if not _interval_enabled(dashboard_intervals, key) or key in confirm_locks:
        return
    msg = None
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cleanup_message(chat_id, msg_id)
            return
        if not _interval_enabled(dashboard_intervals, key):
            return
        text, markup = _dashboard_for_key(key, auto=True)
        await safe_edit(msg, text, reply_markup=markup)
    except Exception as exc:
        async def refresh_off():
            if msg and not msg.empty:
                text, markup = _dashboard_for_key(key, auto=False)
                await safe_edit(msg, text, reply_markup=markup)

        await _stop_failed_auto_refresh(
            key, "control dashboard", exc,
            refresh_off if msg else None,
        )


async def auto_update_remote(client, chat_id: int, msg_id: int, cid: int):
    key = (chat_id, msg_id)
    if key in confirm_locks:
        return
    msg = None
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cleanup_message(chat_id, msg_id)
            return
        if not _interval_enabled(remote_intervals, key):
            return
        auto = True
        await _edit_channel_page(client, msg, cid, auto)
    except Exception as exc:
        async def refresh_off():
            if msg and not msg.empty:
                await _edit_channel_page(client, msg, cid, auto=False)

        await _stop_failed_auto_refresh(
            key, "channel control", exc,
            refresh_off if msg else None,
        )


async def auto_refresh_log(client, chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    if key in confirm_locks or not _interval_enabled(log_intervals, key):
        return
    msg = None
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or msg.empty:
            _cleanup_message(chat_id, msg_id)
            return
        mode, page = log_states.get(key, ("all", 0))
        await safe_edit(msg, _build_log_rich(mode=mode, page=page, auto=True), reply_markup=None)
    except Exception as exc:
        async def refresh_off():
            if msg and not msg.empty:
                mode, page = log_states.get(key, ("all", 0))
                await safe_edit(msg, _build_log_rich(mode=mode, page=page, auto=False), reply_markup=None)

        await _stop_failed_auto_refresh(
            key, "log viewer", exc,
            refresh_off if msg else None,
        )


# ──────────────────────────────────────────
#  Interval helpers
# ──────────────────────────────────────────

def _cancel_interval(registry: dict, key):
    iv = registry.pop(key, None)
    if iv:
        iv.cancel()


def _interval_enabled(registry: dict, key) -> bool:
    interval = registry.get(key)
    if interval is None:
        return False
    if SetInterval.get(key) is interval:
        return True
    registry.pop(key, None)
    return False


def _cancel_message_auto_refresh(key):
    for registry in _interval_registries:
        _cancel_interval(registry, key)
    SetInterval.cancel_key(key)


def _start_message_auto_refresh(registry: dict, key, action, *args):
    current = SetInterval.get(key)
    if (
        current is not None
        and registry.get(key) is current
        and current.action is action
        and current.args == args
        and not current.kwargs
    ):
        return current

    _cancel_message_auto_refresh(key)
    interval = SetInterval.start_unique(key, 3, action, *args)
    registry[key] = interval
    return interval


def _set_message_auto_refresh(registry: dict, key, enabled: bool, action, *args) -> bool:
    if enabled:
        _start_message_auto_refresh(registry, key, action, *args)
    else:
        _cancel_message_auto_refresh(key)
    return enabled


def _toggle_message_auto_refresh(registry: dict, key, action, *args) -> bool:
    return _set_message_auto_refresh(
        registry, key, not _interval_enabled(registry, key), action, *args
    )


async def _stop_failed_auto_refresh(key, panel: str, error: Exception, refresh_off=None):
    _cancel_message_auto_refresh(key)
    LOGGER.warning(
        f"{panel} auto-refresh stopped for chat={key[0]} message={key[1]} "
        f"after {type(error).__name__}: {error}"
    )
    if refresh_off is not None:
        try:
            await refresh_off()
        except Exception as update_error:
            LOGGER.warning(
                f"Could not update {panel} auto-refresh button for "
                f"chat={key[0]} message={key[1]}: {update_error}"
            )


def _toggle_status_auto(client, chat_id: int, msg_id: int) -> bool:
    key = (chat_id, msg_id)
    return _toggle_message_auto_refresh(
        status_intervals, key, auto_refresh_status, client, chat_id, msg_id
    )


def _toggle_dashboard_auto(client, chat_id: int, msg_id: int) -> bool:
    key = (chat_id, msg_id)
    return _toggle_message_auto_refresh(
        dashboard_intervals, key, auto_refresh_dashboard, client, chat_id, msg_id
    )


def _toggle_remote_auto(client, chat_id: int, msg_id: int, cid: int) -> bool:
    key = (chat_id, msg_id)
    return _toggle_message_auto_refresh(
        remote_intervals, key, auto_update_remote, client, chat_id, msg_id, cid
    )


def _toggle_log_auto(client, chat_id: int, msg_id: int) -> bool:
    key = (chat_id, msg_id)
    return _toggle_message_auto_refresh(
        log_intervals, key, auto_refresh_log, client, chat_id, msg_id
    )


def _cleanup_message(chat_id: int, msg_id: int):
    key = (chat_id, msg_id)
    _cancel_message_auto_refresh(key)
    log_states.pop(key, None)
    confirm_locks.discard(key)
    _invalidate_remote_panel(key)
    remote_panel_state.pop(key, None)
    control_dashboard_pages.pop(key, None)
    _cleanup_jump_session(key)
    _cleanup_seek_session(key)


def _control_callback_channel_id(data: str) -> int | None:
    parts = data.split(":")
    action = parts[0]
    if action.startswith("remote_dashboard") or action in {
        "remote_close",
        "remote_status",
        "remote_start_all",
        "remote_stop_all",
        "remote_pause_all",
        "remote_resume_all",
        "remote_restart_all",
    }:
        return None

    if action == "remote_confirm" or action in {"confirm_yes", "confirm_cancel"}:
        raw_cid = parts[-1]
    elif action.startswith("remote_") and len(parts) > 1:
        raw_cid = parts[1]
    else:
        return None

    try:
        return int(raw_cid)
    except ValueError:
        return None


async def _recover_stale_control_panel(key: tuple[int, int], message) -> None:
    _cancel_message_auto_refresh(key)
    _cleanup_jump_session(key)
    _cleanup_seek_session(key)
    _invalidate_remote_panel(key)
    text, markup = _dashboard_for_key(key)
    await safe_edit(message, text, reply_markup=markup)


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
                KV_ROW(UI_LABELS["channel"], CODE(cid)),
            ],
            bordered=True,
            compact=True,
        ),
        QUOTE("This action cannot be undone."),
        FOOTER(FOOTER_EXPIRES_IN.format(remaining=remaining)),
    )


async def confirm_action(client, query: CallbackQuery, action: str, cid: int) -> bool:
    result  = {"confirmed": False}
    chat_id = query.message.chat.id
    msg_id  = query.message.id
    key     = (chat_id, msg_id)

    confirm_locks.add(key)
    _invalidate_remote_panel(key)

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
        auto = _interval_enabled(remote_intervals, key)
        try:
            await _edit_channel_page(client, query.message, cid, auto)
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
#  Interactive Jump-to Picker & Preview
# ──────────────────────────────────────────

def _unlink_quiet(path: str | None) -> None:
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def _extract_uploaded_photo_file_id(edited_msg) -> str | None:
    rt = getattr(edited_msg, "rich_text", None)

    def _walk(blocks):
        for blk in (blocks or []):
            photo = getattr(blk, "photo", None)
            fid = getattr(photo, "file_id", None) if photo is not None else None
            if fid:
                return fid
            sub = getattr(blk, "blocks", None)
            if sub:
                nested = _walk(sub)
                if nested:
                    return nested
        return None

    return _walk(getattr(rt, "blocks", None))


def _cleanup_jump_session(key: tuple[int, int]) -> dict | None:
    sess = jump_sessions.pop(key, None)
    if not sess:
        return None
    _unlink_quiet(sess.get("thumb_path"))
    handler = sess.get("msg_handler")
    client = sess.get("client")
    if handler and client:
        try:
            client.remove_handler(handler, group=-1)
        except Exception:
            pass
    task = sess.get("watch_task")
    cur_task = None
    try:
        cur_task = asyncio.current_task()
    except RuntimeError:
        pass
    if task and not task.done() and task is not cur_task:
        task.cancel()
    return sess


def _jump_remaining(sess: dict) -> int:
    return max(0, int(sess["expires_at"] - monotonic()))


def _build_jump_picker(cid: int, page: int, remaining: int):
    pm = controller.playlist_managers.get(cid)
    pl_player = controller.playlist_players.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 32)
    cur_id = pl_player.get_current() if pl_player else None
    cur_zero = int(pl_player.status().get("current_index", 0) or 0) if pl_player else int(getattr(pm, "current_index", 0) or 0)
    cur_idx = (cur_zero + 1) if playlist else 0

    total = len(playlist)
    total_pages = max(1, (total + JUMP_PER_PAGE - 1) // JUMP_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    start = page * JUMP_PER_PAGE
    slice_ids = playlist[start:start + JUMP_PER_PAGE]

    rows = [
        KV_ROW(UI_LABELS["channel"], CONCAT(B(ch_name), " ", CODE(cid))),
        KV_ROW("Current", CODE(f"{cur_idx}/{total} (Msg {cur_id})" if cur_id else "None")),
        KV_ROW("Browse", CODE(f"Page {page + 1}/{total_pages} • #{start + 1}–{start + len(slice_ids)} of {total}") if slice_ids else CODE(f"Page {page + 1}/{total_pages}")),
    ]

    if not slice_ids:
        rich = MESSAGE(
            H("🎯 Jump To Track", size=2),
            TABLE("Playlist", rows, bordered=True, compact=True),
            QUOTE("No videos found in this channel's playlist yet."),
            FOOTER(FOOTER_TIMEOUT.format(remaining=remaining)),
        )
        btn = ButtonBuilder()
        btn.data_button("✖ Cancel", f"remote_jump_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
        return rich, btn.build_menu(1)

    rich = MESSAGE(
        H("🎯 Choose Message ID", size=2),
        TABLE("Playlist Overview", rows, bordered=True, striped=True, compact=True),
        P("Tap an ID below, tap 📄 Page to pick a range, or type a Msg ID, #track (e.g. #500), or p <page>:"),
        FOOTER(FOOTER_TOTAL_TIMEOUT.format(remaining=remaining)),
    )

    btn = ButtonBuilder()
    for mid in slice_ids:
        is_cur = cur_id is not None and int(mid) == int(cur_id)
        btn.data_button(
            f"▶ {mid}" if is_cur else f"🎞 {mid}",
            f"remote_jump_sel:{cid}:{mid}:{page}",
            style=ButtonStyle.SUCCESS if is_cur else ButtonStyle.DEFAULT,
        )

    if page > 0:
        btn.data_button("⬅️ Prev", f"remote_jump_page:{cid}:{page - 1}", "footer", style=ButtonStyle.PRIMARY)
    if total_pages > 1:
        btn.data_button(f"📄 {page + 1}/{total_pages}", f"remote_jump_ranges:{cid}:0:{total}", "footer", style=ButtonStyle.PRIMARY)
    if page + 1 < total_pages:
        btn.data_button("➡️ Next", f"remote_jump_page:{cid}:{page + 1}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button("✖ Cancel", f"remote_jump_cancel:{cid}", "footer", style=ButtonStyle.DANGER)

    return rich, btn.build_menu(b_cols=3, f_cols=4)


def _build_jump_ranges(cid: int, lo: int, hi: int | None, remaining: int, page: int = 0):
    pm = controller.playlist_managers.get(cid)
    pl_player = controller.playlist_players.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    total = len(playlist)
    if total == 0:
        return _build_jump_picker(cid, 0, remaining)

    lo = max(0, min(lo, total - 1))
    hi = total if hi is None else max(lo + 1, min(hi, total))
    span = hi - lo
    if span <= JUMP_PER_PAGE:
        return _build_jump_picker(cid, lo // JUMP_PER_PAGE, remaining)

    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 32)
    cur_id = pl_player.get_current() if pl_player else None
    cur_zero = int(pl_player.status().get("current_index", 0) or 0) if pl_player else int(getattr(pm, "current_index", 0) or 0)
    cur_idx = (cur_zero + 1) if playlist else 0

    rows = [
        KV_ROW(UI_LABELS["channel"], CONCAT(B(ch_name), " ", CODE(cid))),
        KV_ROW("Current", CODE(f"{cur_idx}/{total} (Msg {cur_id})" if cur_id else "None")),
        KV_ROW("Range", CODE(f"#{lo + 1}–{hi} ({span} tracks)")),
    ]
    rich = MESSAGE(
        H("📂 Select Range", size=2),
        TABLE("Playlist Ranges", rows, bordered=True, striped=True, compact=True),
        P("Pick a range to jump straight to that page, or type a Msg ID, #track, or p <page>:"),
        FOOTER(FOOTER_TOTAL_TIMEOUT.format(remaining=remaining)),
    )

    chunk_count = min(10, span)
    step = max(1, (span + chunk_count - 1) // chunk_count)
    btn = ButtonBuilder()
    for s in range(lo, hi, step):
        e = min(hi, s + step)
        sub_span = e - s
        has_cur = cur_zero in range(s, e)
        prefix = "▶ " if has_cur else ""
        label = f"{prefix}#{s + 1}–{e} ({playlist[s]}–{playlist[e - 1]})"
        if sub_span > JUMP_PER_PAGE * 12:
            cb = f"remote_jump_ranges:{cid}:{s}:{e}"
        else:
            cb = f"remote_jump_page:{cid}:{s // JUMP_PER_PAGE}"
        btn.data_button(
            label,
            cb,
            style=ButtonStyle.SUCCESS if has_cur else ButtonStyle.DEFAULT,
        )

    if lo > 0 or hi < total:
        btn.data_button("⬆ All Ranges", f"remote_jump_ranges:{cid}:0:{total}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button("⬅️ Pages", f"remote_jump_page:{cid}:{max(0, page)}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button("✖ Cancel", f"remote_jump_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
    return rich, btn.build_menu(b_cols=2, f_cols=3)


async def _fetch_video_preview(client, cid: int, target_id: int) -> dict:
    """Fetch message metadata and cover thumbnail for a target playlist message."""
    pm = controller.playlist_managers.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    pos = (playlist.index(target_id) + 1) if target_id in playlist else 0
    total = len(playlist)

    meta = {
        "msg_id": target_id,
        "pos_str": f"#{pos}/{total}" if pos else f"?/{total}",
        "file_name": f"Message #{target_id}",
        "file_size": "Unknown",
        "duration": "—",
        "duration_sec": 0.0,
        "resolution": "—",
        "mime_type": "—",
        "caption": "",
        "thumb_path": None,
        "found": False,
    }

    candidates = []
    for c in (client, ClientManager.bot, ClientManager.helper, *ClientManager.multi_clients.values()):
        if c is not None and c not in candidates:
            candidates.append(c)

    msg = None
    dl_client = client
    for c in candidates:
        try:
            fetched = await c.get_messages(int(cid), int(target_id))
            if fetched and not getattr(fetched, "empty", False):
                msg = fetched
                dl_client = c
                break
        except Exception:
            continue

    if msg is None:
        return meta

    meta["found"] = True
    media = is_media(msg)
    if media:
        meta["file_name"] = getattr(media, "file_name", None) or f"video_{cid}_{target_id}.mp4"
        size_val = getattr(media, "file_size", 0) or 0
        meta["file_size"] = fmt_size(size_val) if size_val else "Unknown"
        dur_val = getattr(media, "duration", 0) or 0
        w = getattr(media, "width", 0) or 0
        h = getattr(media, "height", 0) or 0
        if is_video_document(msg) and (not dur_val or not w or not h):
            unique_id = getattr(media, "file_unique_id", None)
            cached_meta = _METADATA_CACHE.get(unique_id) if unique_id else None
            if cached_meta:
                dur_val = float(cached_meta.get("duration") or dur_val or 0.0)
                w = int(cached_meta.get("width") or w or 0)
                h = int(cached_meta.get("height") or h or 0)
            if not dur_val or not w or not h:
                client_index = next(
                    (index for index, worker in ClientManager.multi_clients.items() if worker is dl_client),
                    -1,
                )
                try:
                    probed = await probe_video_metadata(
                        dl_client,
                        int(cid),
                        int(target_id),
                        client_index=client_index,
                    )
                    dur_val = float(probed.get("duration") or dur_val or 0.0)
                    w = int(probed.get("width") or w or 0)
                    h = int(probed.get("height") or h or 0)
                except Exception as exc:
                    LOGGER.debug(
                        "Could not probe document video metadata for jump preview %s/%s: %s",
                        cid,
                        target_id,
                        exc,
                    )
        meta["duration"] = fmt_duration(dur_val) if dur_val else "—"
        meta["duration_sec"] = float(dur_val or 0.0)
        if w and h:
            meta["resolution"] = f"{w}×{h}"
        meta["mime_type"] = getattr(media, "mime_type", None) or "video/*"

        target_obj = get_thumb_download_target(msg) or getattr(msg, "photo", None)
        thumb_id = getattr(target_obj, "file_id", None) if target_obj is not None else None
        if not thumb_id and isinstance(target_obj, str):
            thumb_id = target_obj
        if thumb_id and hasattr(dl_client, "download_media"):
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(prefix="tg_cover_", suffix=".jpg", delete=False) as tf:
                    tmp_path = tf.name
                saved = await dl_client.download_media(thumb_id, file_name=tmp_path)
                if saved and os.path.isfile(saved) and os.path.getsize(saved) > 0:
                    meta["thumb_path"] = saved
                elif tmp_path and os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except Exception:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
        if not meta["thumb_path"] and is_video_document(msg):
            meta["thumb_path"] = await _extract_document_video_cover(
                dl_client,
                cid,
                target_id,
            )

    cap = getattr(msg, "caption", None) or ""
    if cap:
        cap = " ".join(str(cap).split())
        meta["caption"] = cap if len(cap) <= 180 else cap[:177] + "…"

    return meta


_BOLD_DIGITS = str.maketrans("0123456789", "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗")


def _fmt_pct_btn(pct: int, sec: float) -> str:
    return f"{str(pct).translate(_BOLD_DIGITS)}% • {format_seek_ts(sec)}"


def _build_jump_preview(cid: int, target_id: int, page: int, meta: dict, remaining: int, include_photo: bool = True):
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)

    blocks = []
    cover_ref = meta.get("cover_photo_ref") or meta.get("thumb_path")
    if include_photo and cover_ref:
        blocks.append(PHOTO(cover_ref, caption=fmt_name(meta["file_name"], 64)))

    rows = [
        KV_ROW(UI_LABELS["channel"], ch_name),
        KV_ROW("Message ID", CODE(f"{target_id} ({meta['pos_str']})")),
        KV_ROW(UI_LABELS["file_name"], CODE(fmt_name(meta["file_name"], 56))),
        KV_ROW(UI_LABELS["file_size"], CODE(meta["file_size"])),
        KV_ROW("Duration", CODE(meta["duration"])),
        KV_ROW("Resolution", CODE(meta["resolution"])),
        KV_ROW("MIME Type", CODE(meta["mime_type"])),
    ]

    blocks.append(H(f"🎬 Video Details • Msg {target_id}", size=2))
    blocks.append(TABLE("Selected Track", rows, bordered=True, striped=True, compact=True))
    if meta.get("caption"):
        blocks.append(QUOTE(meta["caption"], credit=f"Caption • Msg {target_id}"))
    if not meta.get("found"):
        blocks.append(P(I("⚠️ Metadata/cover unavailable from Telegram; you can still attempt to play it.")))
    dur_sec = float(meta.get("duration_sec") or 0.0)
    hint_text = (
        f"{SEEK_START_FORMAT_HINT}, or {SEEK_PERCENTAGE_EXAMPLES})."
        if dur_sec > 0
        else f"{SEEK_START_FORMAT_HINT})."
    )
    blocks.append(QUOTE(hint_text))
    blocks.append(FOOTER(FOOTER_CHANNEL_TIMEOUT_REMOTE.format(cid=cid, remaining=max(0, int(remaining)))))

    btn = ButtonBuilder()
    btn.data_button("▶ Play It", f"remote_jump_play:{cid}:{target_id}", style=ButtonStyle.SUCCESS)
    btn.data_button("🖼 Seek Preview", f"remote_jump_preview:{cid}:{target_id}:{page}", style=ButtonStyle.PRIMARY)
    if dur_sec >= 30:
        btn.new_row()
        for pct in (25, 50, 75):
            start_s = int(round(dur_sec * (pct / 100.0)))
            btn.data_button(
                _fmt_pct_btn(pct, start_s),
                f"remote_jump_play:{cid}:{target_id}:{start_s}",
                style=ButtonStyle.PRIMARY,
            )
    btn.data_button("⬅️ Back to IDs", f"remote_jump_page:{cid}:{page}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button("✖ Cancel", f"remote_jump_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
    return MESSAGE(*blocks), btn.build_menu(b_cols=2 if dur_sec < 30 else 3, f_cols=2)


async def _show_jump_preview(client, message, key: tuple[int, int], cid: int, target_id: int, page: int) -> None:
    sess = jump_sessions.get(key)
    if not sess:
        return
    remaining = _jump_remaining(sess)
    if remaining <= 0:
        return

    sess["version"] += 1
    my_ver = sess["version"]
    sess["loading"] = True
    sess["last_tick"] = monotonic()
    _unlink_quiet(sess.pop("thumb_path", None))
    sess["preview_meta"] = None
    sess["preview_has_photo"] = False
    sess["selected_id"] = target_id
    sess["page"] = page
    sess["view"] = "preview"

    async with sess["edit_lock"]:
        if jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            return
        pm = controller.playlist_managers.get(cid)
        ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)
        load_rows = [
            KV_ROW(UI_LABELS["channel"], ch_name),
            KV_ROW("Message ID", CODE(target_id)),
            KV_ROW(UI_LABELS["status"], CONCAT("⏳ ", B(UI_MESSAGES["fetching_video_details"]))),
        ]
        await safe_edit(
            message,
            MESSAGE(
                H(f"⏳ Loading Msg {target_id}…", size=2),
                TABLE("Selected Track", load_rows, bordered=True, striped=True, compact=True),
                QUOTE("Fetching cover thumbnail and video metadata from Telegram…"),
                FOOTER(FOOTER_CHANNEL_MSG_REMOTE.format(cid=cid, msg_id=target_id)),
            ),
            reply_markup=None,
        )

    meta = await _fetch_video_preview(client, cid, target_id)
    if jump_sessions.get(key) is not sess or sess["version"] != my_ver:
        _unlink_quiet(meta.get("thumb_path"))
        return

    async with sess["edit_lock"]:
        if jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            _unlink_quiet(meta.get("thumb_path"))
            return
        remaining = _jump_remaining(sess)
        if remaining <= 0:
            _unlink_quiet(meta.get("thumb_path"))
            return

        used_photo = bool(meta.get("thumb_path"))
        edited_msg = None
        rich, markup = _build_jump_preview(cid, target_id, page, meta, remaining, include_photo=used_photo)
        try:
            edited_msg = await safe_edit(message, rich, reply_markup=markup)
        except Exception:
            if used_photo:
                used_photo = False
                rich_no_photo, markup = _build_jump_preview(cid, target_id, page, meta, remaining, include_photo=False)
                edited_msg = await safe_edit(message, rich_no_photo, reply_markup=markup)

        uploaded_fid = _extract_uploaded_photo_file_id(edited_msg) if used_photo else None
        if uploaded_fid:
            meta["cover_photo_ref"] = uploaded_fid
            _unlink_quiet(meta.get("thumb_path"))
            meta["thumb_path"] = None
        elif used_photo and meta.get("thumb_path"):
            sess["thumb_path"] = meta["thumb_path"]
        else:
            _unlink_quiet(meta.get("thumb_path"))
            meta["thumb_path"] = None

        sess["preview_meta"] = meta
        sess["preview_has_photo"] = used_photo
        sess["loading"] = False
        sess["last_tick"] = monotonic()


async def _jump_watcher(key: tuple[int, int]) -> None:
    try:
        while True:
            await asyncio.sleep(1.0)
            sess = jump_sessions.get(key)
            if not sess:
                return
            now = monotonic()
            rem = int(sess["expires_at"] - now)
            if rem <= 0:
                break
            if sess.get("loading") or (now - sess.get("last_tick", 0.0)) < 5.0:
                continue

            snap_ver = sess["version"]
            async with sess["edit_lock"]:
                if jump_sessions.get(key) is not sess or sess["version"] != snap_ver or sess.get("loading"):
                    continue
                rem_now = _jump_remaining(sess)
                if rem_now <= 0:
                    break
                try:
                    sel_id = sess.get("selected_id")
                    p_meta = sess.get("preview_meta")
                    if sel_id is not None and p_meta:
                        rich, markup = _build_jump_preview(
                            sess["cid"],
                            sel_id,
                            sess["page"],
                            p_meta,
                            rem_now,
                            include_photo=bool(sess.get("preview_has_photo")),
                        )
                    elif sess.get("view") == "ranges":
                        lo_r, hi_r = sess.get("range_bounds") or (0, None)
                        rich, markup = _build_jump_ranges(sess["cid"], lo_r, hi_r, rem_now, sess["page"])
                    else:
                        rich, markup = _build_jump_picker(sess["cid"], sess["page"], rem_now)
                    await safe_edit(sess["message"], rich, reply_markup=markup)
                except Exception:
                    pass
                sess["last_tick"] = monotonic()

        sess = _cleanup_jump_session(key)
        if not sess:
            return
        sess["version"] += 1
        cid = sess["cid"]
        was_auto = sess["was_auto"]
        chat_id, msg_id = key
        async with sess["edit_lock"]:
            if was_auto and cid in controller.playlist_managers:
                _start_message_auto_refresh(
                    remote_intervals, key, auto_update_remote,
                    sess["client"], chat_id, msg_id, cid,
                )
            if cid in controller.playlist_managers:
                auto = _interval_enabled(remote_intervals, key)
                await _edit_channel_page(sess["client"], sess["message"], cid, auto)
            else:
                text, markup = _dashboard_for_key(key)
                await safe_edit(sess["message"], text, reply_markup=markup)
    except asyncio.CancelledError:
        return
    except Exception:
        _cleanup_jump_session(key)


async def handle_jump(client, query: CallbackQuery, cid: int):
    chat_id  = query.message.chat.id
    msg_id   = query.message.id
    key      = (chat_id, msg_id)
    _invalidate_remote_panel(key)
    prev     = _cleanup_jump_session(key)
    was_auto = prev["was_auto"] if prev else _interval_enabled(remote_intervals, key)

    if _interval_enabled(remote_intervals, key):
        _cancel_interval(remote_intervals, key)

    pl_player = controller.playlist_players.get(cid)
    pm = controller.playlist_managers.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    cur_idx = int(pl_player.status().get("current_index", 0) or 0) if pl_player else int(getattr(pm, "current_index", 0) or 0)
    initial_page = (cur_idx // JUMP_PER_PAGE) if playlist else 0
    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_id(c, msg: Message):
        active = jump_sessions.get(key)
        if not active:
            return
        if cid not in controller.playlist_managers:
            await _recover_stale_control_panel(key, active["message"])
            await delete_message(msg)
            msg.stop_propagation()
            return
        raw_txt = (msg.text or "").strip()

        cur_pm = controller.playlist_managers.get(cid)
        cur_pl = list(getattr(cur_pm, "playlist", []) or [])

        page_match = re.fullmatch(r"(?:p|page)\s*(\d+)", raw_txt, re.IGNORECASE)
        if page_match:
            total_pages = max(1, (len(cur_pl) + JUMP_PER_PAGE - 1) // JUMP_PER_PAGE)
            req_page = max(1, min(int(page_match.group(1)), total_pages)) - 1
            rem = _jump_remaining(active)
            if rem > 0:
                active["version"] += 1
                my_ver = active["version"]
                active["loading"] = False
                _unlink_quiet(active.pop("thumb_path", None))
                active["preview_meta"] = None
                active["preview_has_photo"] = False
                active["selected_id"] = None
                active["view"] = "picker"
                active["page"] = req_page
                async with active["edit_lock"]:
                    if jump_sessions.get(key) is active and active["version"] == my_ver:
                        rem_now = _jump_remaining(active)
                        if rem_now > 0:
                            rich, markup = _build_jump_picker(cid, req_page, rem_now)
                            await safe_edit(active["message"], rich, reply_markup=markup)
                            active["last_tick"] = monotonic()
            await delete_message(msg)
            msg.stop_propagation()
            return

        idx_match = re.fullmatch(r"#\s*(\d+)", raw_txt)
        if idx_match:
            track_num = int(idx_match.group(1))
            if not cur_pl or track_num < 1 or track_num > len(cur_pl):
                await reply_rich(
                    msg,
                    MESSAGE(
                        H("❌ Track Index Out of Range", size=2),
                        QUOTE(CONCAT("Track ", CODE(f"#{track_num}"), " is outside ", CODE(f"1..{len(cur_pl)}"), ".")),
                    ),
                )
                await delete_message(msg)
                msg.stop_propagation()
                return
            target = cur_pl[track_num - 1]
            target_page = (track_num - 1) // JUMP_PER_PAGE
            await _show_jump_preview(c, active["message"], key, cid, target, target_page)
            await delete_message(msg)
            msg.stop_propagation()
            return

        if active.get("view") == "preview" and active.get("selected_id") is not None:
            ts_candidate = raw_txt[3:].strip() if raw_txt.lower().startswith("at ") else raw_txt
            if any(ch in ts_candidate for ch in (":", "%", "s", "S", "m", "M", "h", "H")) or raw_txt.lower().startswith("at "):
                sel_id = int(active["selected_id"])
                p_meta = active.get("preview_meta") or {}
                dur_sec = float(p_meta.get("duration_sec") or 0.0)
                try:
                    start_sec = parse_seek_spec(ts_candidate, current_sec=0.0, duration_sec=dur_sec)
                except ValueError as exc:
                    err_msg = await reply_rich(
                        msg,
                        MESSAGE(
                            H("❌ Invalid Start Timestamp", size=3),
                            QUOTE(str(exc)),
                        ),
                    )
                    if err_msg is not None:
                        asyncio.create_task(auto_delete_message(err_msg, stime=5))
                    await delete_message(msg)
                    msg.stop_propagation()
                    return
                await _execute_jump_play(c, active["message"], key, cid, sel_id, start_at=start_sec)
                await delete_message(msg)
                msg.stop_propagation()
                return

        try:
            target = int(raw_txt)
        except (ValueError, AttributeError):
            err_msg = await reply_rich(
                msg,
                MESSAGE(
                    H("❌ Invalid Input", size=3),
                    P("Send a Msg ID (e.g. 245), a track number (#500), or a page (p 12)."),
                ),
            )
            if err_msg is not None:
                asyncio.create_task(auto_delete_message(err_msg, stime=5))
            await delete_message(msg)
            msg.stop_propagation()
            return

        if target not in cur_pl:
            await reply_rich(
                msg,
                MESSAGE(
                    H("❌ Track Not Found", size=2),
                    QUOTE(CONCAT("Message ", CODE(target), " was not found in the playlist for ", CODE(cid), ".")),
                ),
            )
            await delete_message(msg)
            msg.stop_propagation()
            return

        target_page = cur_pl.index(target) // JUMP_PER_PAGE
        await _show_jump_preview(c, active["message"], key, cid, target, target_page)
        await delete_message(msg)
        msg.stop_propagation()

    async def typed_filter(_, __, event):
        if not jump_sessions.get(key):
            return False
        if not getattr(event, "text", None) or event.chat.id != chat_id:
            return False
        sender = event.from_user or event.sender_chat
        if user_id and (not sender or sender.id != user_id):
            return False
        return True

    msg_handler = None
    if hasattr(client, "add_handler"):
        msg_handler = MessageHandler(on_typed_id, filters=filters.create(typed_filter))
        client.add_handler(msg_handler, group=-1)

    sess = {
        "cid": cid,
        "page": initial_page,
        "view": "picker",
        "range_bounds": (0, len(playlist)),
        "selected_id": None,
        "preview_meta": None,
        "preview_has_photo": False,
        "loading": False,
        "version": 0,
        "last_tick": monotonic(),
        "edit_lock": asyncio.Lock(),
        "expires_at": monotonic() + JUMP_TIMEOUT,
        "was_auto": was_auto,
        "user_id": user_id,
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "watch_task": None,
    }
    jump_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_jump_picker(cid, initial_page, JUMP_TIMEOUT)
        await safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()

    sess["watch_task"] = asyncio.create_task(_jump_watcher(key))


async def handle_jump_page(client, query: CallbackQuery, cid: int, page: int):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    sess = jump_sessions.get(key)
    if not sess:
        return await handle_jump(client, query, cid)

    rem = _jump_remaining(sess)
    if rem <= 0:
        return await handle_jump_cancel(client, query, cid)

    sess["version"] += 1
    my_ver = sess["version"]
    sess["loading"] = False
    _unlink_quiet(sess.pop("thumb_path", None))
    sess["preview_meta"] = None
    sess["preview_has_photo"] = False
    sess["selected_id"] = None
    sess["view"] = "picker"
    sess["page"] = max(0, page)
    sess["last_tick"] = monotonic()

    expired = False
    async with sess["edit_lock"]:
        if jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            return
        rem_now = _jump_remaining(sess)
        if rem_now <= 0:
            expired = True
        else:
            rich, markup = _build_jump_picker(cid, sess["page"], rem_now)
            await safe_edit(query.message, rich, reply_markup=markup)
            sess["last_tick"] = monotonic()

    if expired:
        return await handle_jump_cancel(client, query, cid)


async def handle_jump_ranges(client, query: CallbackQuery, cid: int, lo: int, hi: int):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    sess = jump_sessions.get(key)
    if not sess:
        return await handle_jump(client, query, cid)

    rem = _jump_remaining(sess)
    if rem <= 0:
        return await handle_jump_cancel(client, query, cid)

    sess["version"] += 1
    my_ver = sess["version"]
    sess["loading"] = False
    _unlink_quiet(sess.pop("thumb_path", None))
    sess["preview_meta"] = None
    sess["preview_has_photo"] = False
    sess["selected_id"] = None
    sess["view"] = "ranges"
    sess["range_bounds"] = (max(0, lo), hi)
    sess["last_tick"] = monotonic()

    expired = False
    async with sess["edit_lock"]:
        if jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            return
        rem_now = _jump_remaining(sess)
        if rem_now <= 0:
            expired = True
        else:
            rich, markup = _build_jump_ranges(cid, lo, hi, rem_now, sess["page"])
            await safe_edit(query.message, rich, reply_markup=markup)
            sess["last_tick"] = monotonic()

    if expired:
        return await handle_jump_cancel(client, query, cid)


async def handle_jump_select(client, query: CallbackQuery, cid: int, target_id: int, page: int):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    if key not in jump_sessions:
        await handle_jump(client, query, cid)
    await _show_jump_preview(client, query.message, key, cid, target_id, page)


async def _execute_jump_play(client, message, key: tuple[int, int], cid: int, target_id: int, start_at: float = 0.0):
    if cid not in controller.playlist_managers:
        await _recover_stale_control_panel(key, message)
        return

    chat_id, msg_id = key
    sess = _cleanup_jump_session(key)
    if sess:
        sess["version"] += 1
    was_auto = sess["was_auto"] if sess else _interval_enabled(remote_intervals, key)

    ok = (
        controller.play_now(cid, target_id, start_at=start_at)
        if start_at > 0
        else controller.play_now(cid, target_id)
    )
    lock = sess["edit_lock"] if sess else asyncio.Lock()
    async with lock:
        if not ok:
            await safe_edit(
                message,
                MESSAGE(
                    H("❌ Track Not Found", size=2),
                    QUOTE(CONCAT("Message ", CODE(target_id), " was not found in the playlist for ", CODE(cid), ".")),
                    FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
                ),
                reply_markup=None,
            )
            return

        if was_auto:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote,
                client, chat_id, msg_id, cid,
            )

        auto = _interval_enabled(remote_intervals, key)
        await _edit_channel_page(client, message, cid, auto)


async def handle_jump_play(client, query: CallbackQuery, cid: int, target_id: int, start_at: float = 0.0):
    key = (query.message.chat.id, query.message.id)
    await _execute_jump_play(client, query.message, key, cid, target_id, start_at=start_at)


async def handle_jump_cancel(client, query: CallbackQuery, cid: int):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    sess = _cleanup_jump_session(key)
    if sess:
        sess["version"] += 1
    was_auto = sess["was_auto"] if sess else _interval_enabled(remote_intervals, key)

    lock = sess["edit_lock"] if sess else asyncio.Lock()
    async with lock:
        if was_auto:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote,
                client, chat_id, msg_id, cid,
            )

        auto = _interval_enabled(remote_intervals, key)
        await _edit_channel_page(client, query.message, cid, auto)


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
    await _send_or_edit_status(client, message, auto=False, is_reply=True)


@new_task
async def control_cmd(client, message: Message):
    text, markup = build_dashboard()
    sent_msg = await reply_rich(message, text, reply_markup=markup)
    if sent_msg is not None:
        control_dashboard_pages[(sent_msg.chat.id, sent_msg.id)] = 0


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

    sender = getattr(message, "from_user", None) or getattr(message, "sender_chat", None)
    is_owner = bool(sender and Telegram.OWNER_ID and sender.id == Telegram.OWNER_ID)

    dash_rows = [KV_ROW("🏠 Local Web UI", CODE(f"{local_base}/"))]
    if network_base:
        dash_rows.append(KV_ROW("🌐 Network (LAN)", URL(f"{network_base}/", f"{network_base}/")))
        if is_owner:
            dash_rows.append(KV_ROW("🔐 Admin Console", URL(f"{network_base}/admin", f"{network_base}/admin")))
    elif is_owner:
        dash_rows.append(KV_ROW("🔐 Admin Console", CODE(f"{local_base}/admin")))
    if Telegram.OWNER_ID:
        dash_rows.append(KV_ROW("👤 Admin", TEXT_MENTION(str(Telegram.OWNER_ID), Telegram.OWNER_ID)))

    btn = ButtonBuilder()
    if network_base:
        btn.url_button("📡 Open Live UI", f"{network_base}/")
        if is_owner:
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
            FOOTER(FOOTER_SAME_NETWORK.format(url=network_base or local_base)),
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
        KV_ROW(UI_LABELS["channel"], CONCAT(B(ch_name), "  (", CODE(cid), ")")),
        KV_ROW(UI_LABELS["action"], B(detail)),
        KV_ROW(UI_LABELS["track"], CONCAT(CODE(f"{track}/{total}"), "  ·  Msg ", CODE(cur_msg_id))),
        KV_ROW(UI_LABELS["ends"], CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
    ]

    detail_rows = [
        KV_ROW(UI_LABELS["state"], CONCAT(state_ic, " ", B(state_lbl), "  ·  🤖 ", CODE(f"#{client_idx}"))),
        KV_ROW(UI_LABELS["file"], CODE(fname)),
        KV_ROW(UI_LABELS["next_up"], CODE(next_id)),
        KV_ROW(UI_LABELS["progress"], CONCAT(bar, " ", B(f"{pct:.1f}%"), "  (", CODE(f"{done} / {total_sz}"), ")")),
        KV_ROW(UI_LABELS["metrics"], CONCAT("⚡ ", CODE(speed), "  ·  🕒 ", CODE(duration))),
        KV_ROW(UI_LABELS["playlist"], CODE(scan_str)),
        KV_ROW(UI_LABELS["hls_url"], hls_cell),
    ]

    return MESSAGE(
        H(f"{icon} {title}", size=2),
        TABLE("Playback Control", summary_rows, bordered=True, striped=True, compact=True),
        DETAILS(
            "📂 Show More Details",
            [TABLE("Stream & Channel Info", detail_rows, bordered=True, striped=True, compact=True)],
            is_open=False,
        ),
        FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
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
async def seek_cmd(_, message: Message):
    args = (message.text or "").split()
    if len(args) == 2:
        cid = await _resolve_target_channel(message, None, f"/seek <channel_id> {SEEK_FORMAT_USAGE}")
        raw_pos = args[1]
    elif len(args) == 3:
        cid = await _resolve_target_channel(message, args[1], f"/seek <channel_id> {SEEK_FORMAT_USAGE}")
        raw_pos = args[2]
    else:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Usage", size=2),
                PRE(f"/seek {SEEK_FORMAT_USAGE}  or  /seek <channel_id> <pos>", language="text"),
                FOOTER(FOOTER_TG_STREAM_CONTROL),
            ),
        )

    if cid is None:
        return

    st = controller.status(cid)
    pb = st.get("playback") or {}
    stream = st.get("stream") or {}
    player = st.get("player") or {}
    cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
    duration_sec = float(pb.get("duration_sec") or 0.0)
    if duration_sec <= 0 and "%" in raw_pos:
        active_msg_id = _status_channel_msg_id(stream, player)
        probe_client, probe_worker = _pick_preview_client()
        if active_msg_id > 0 and probe_client is not None:
            try:
                probed = await probe_video_metadata(
                    probe_client,
                    cid,
                    active_msg_id,
                    client_index=probe_worker,
                )
                duration_sec = float(probed.get("duration") or 0.0)
            except Exception:
                pass

    try:
        target_sec = parse_seek_spec(raw_pos, current_sec=cur_elapsed, duration_sec=duration_sec)
        seeked_sec = controller.seek(cid, seconds=target_sec)
    except (ValueError, KeyError) as exc:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Seek Target", size=2),
                QUOTE(str(exc)),
                FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
            ),
        )

    label = format_seek_ts(seeked_sec)
    if duration_sec > 0:
        label += f" / {format_seek_ts(duration_sec)}"
    await reply_rich(
        message,
        _build_playback_action_rich(
            ALERT_TITLES["stream_seeked"],
            "⏩",
            cid,
            f"{UI_MESSAGES['seeking_playback']} to {label}",
        ),
    )


def _pick_preview_client(fallback_client=None):
    if ClientManager.multi_clients:
        worker_index, worker_client = ClientManager.get_least_loaded()
        return worker_client, worker_index
    return (ClientManager.user or ClientManager.bot or fallback_client), -1


def _format_seek_arg(seconds: float) -> str:
    return f"{max(0.0, float(seconds)):.1f}".rstrip("0").rstrip(".") or "0"


def _build_seek_preview_loading(
    cid: int,
    target_sec: float,
    duration_sec: float,
    msg_id: int,
    file_name: str,
    worker_index: int = -1,
):
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)
    seek_label = format_seek_ts(target_sec)
    pos_label = (
        f"{seek_label} / {format_seek_ts(duration_sec)}"
        if duration_sec > 0
        else seek_label
    )
    rows = [
        KV_ROW(UI_LABELS["channel"], ch_name),
        KV_ROW(UI_LABELS["msg_id"], CODE(msg_id)),
        KV_ROW(UI_LABELS["target_pos"], CODE(pos_label)),
        KV_ROW(UI_LABELS["file"], CODE(fmt_name(file_name, 42))),
        KV_ROW(UI_LABELS["worker"], CODE(f"#{worker_index}" if worker_index >= 0 else "Main/Helper")),
        KV_ROW(UI_LABELS["status"], CONCAT("⏳ ", B(UI_TITLES["extracting_frame"]))),
    ]
    return MESSAGE(
        H("🖼 Generating Seek Preview…", size=2),
        TABLE("Seek Preview", rows, bordered=True, striped=True, compact=True),
        QUOTE("Fetching stream range and decoding the nearest keyframe. This usually takes a few seconds."),
        FOOTER(FOOTER_CHANNEL_MSG_REMOTE.format(cid=cid, msg_id=msg_id)),
    )


def _build_seek_preview_error(
    cid: int,
    title: str,
    detail: str,
    target_sec: float | None = None,
    msg_id: int | None = None,
):
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)
    rows = [KV_ROW(UI_LABELS["channel"], ch_name)]
    if msg_id:
        rows.append(KV_ROW(UI_LABELS["msg_id"], CODE(msg_id)))
    if target_sec is not None:
        rows.append(KV_ROW(UI_LABELS["target_pos"], CODE(format_seek_ts(target_sec))))
    footer = (
        f"Channel {cid} | Msg #{msg_id} | TG Stream Remote"
        if msg_id
        else f"Channel {cid} | TG Stream Remote"
    )
    return MESSAGE(
        H(title, size=2),
        TABLE("Seek Preview", rows, bordered=True, striped=True, compact=True),
        QUOTE(detail),
        FOOTER(footer),
    )


async def _extract_preview_with_alerts(
    preview_client,
    worker_index: int,
    cid: int,
    active_msg_id: int,
    target_sec: float,
    file_name: str,
):
    try:
        preview_path = await extract_seek_preview(
            client=preview_client,
            cid=cid,
            msg_id=active_msg_id,
            seek_seconds=target_sec,
            client_index=worker_index,
        )
        schedule_log_alert(
            ALERT_TITLES["seek_preview_created"],
            [
                ("Channel", cid),
                ("Msg ID", active_msg_id),
                ("File", file_name),
                ("Timestamp", format_seek_ts(target_sec)),
                ("Worker", f"#{worker_index}" if worker_index >= 0 else "Main/Helper"),
            ],
            level="INFO",
            key=f"seek_preview_created:{cid}:{active_msg_id}:{int(round(target_sec))}",
            cooldown=30.0,
            preview_path=str(preview_path),
        )
        return preview_path, None, None
    except asyncio.TimeoutError:
        schedule_log_alert(
            ALERT_TITLES["seek_preview_timeout"],
            [
                ("Channel", cid),
                ("Msg ID", active_msg_id),
                ("Timestamp", format_seek_ts(target_sec)),
            ],
            level="WARNING",
            key=f"seek_preview_timeout:{cid}:{active_msg_id}",
            cooldown=60.0,
        )
        return None, "⏱ Seek Preview Timed Out", "Timed out while extracting the preview frame."
    except Exception as exc:
        schedule_log_alert(
            ALERT_TITLES["seek_preview_failed"],
            [
                ("Channel", cid),
                ("Msg ID", active_msg_id),
                ("Timestamp", format_seek_ts(target_sec)),
                ("Error", str(exc)[:140]),
            ],
            level="ERROR",
            key=f"seek_preview_failed:{cid}:{active_msg_id}",
            cooldown=60.0,
        )
        return None, "❌ Seek Preview Failed", str(exc)


def _build_seek_preview_card(
    cid: int,
    target_sec: float,
    duration_sec: float,
    msg_id: int,
    file_name: str,
    preview_path,
    include_back: bool = False,
    remaining: int | None = None,
    jump_page: int | None = None,
):
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)
    seek_label = format_seek_ts(target_sec)
    pos_label = (
        f"{seek_label} / {format_seek_ts(duration_sec)}"
        if duration_sec > 0
        else seek_label
    )
    rows = [
        KV_ROW(UI_LABELS["channel"], ch_name),
        KV_ROW(UI_LABELS["msg_id"], CODE(msg_id)),
        KV_ROW(UI_LABELS["timestamp"], CODE(pos_label)),
        KV_ROW(UI_LABELS["file"], CODE(fmt_name(file_name, 42))),
    ]
    caption = fmt_name(f"{file_name} @ {seek_label}", 64)
    footer_text = (
        f"Channel {cid} | ⏱ {max(0, int(remaining))}s | TG Stream Remote"
        if remaining is not None
        else f"Channel {cid} | Msg #{msg_id} | TG Stream Remote"
    )
    rich = MESSAGE(
        H("🖼 Seek Preview", size=2),
        PHOTO(str(preview_path), caption=caption),
        TABLE("Preview Details", rows, bordered=True, striped=True, compact=True),
        FOOTER(footer_text),
    )

    btn = ButtonBuilder()
    if jump_page is not None:
        btn.data_button(
            f"▶ Play from {seek_label}",
            f"remote_jump_play:{cid}:{msg_id}:{_format_seek_arg(target_sec)}",
            style=ButtonStyle.SUCCESS,
        )
        btn.data_button("🖼 New Preview", f"remote_jump_preview:{cid}:{msg_id}:{jump_page}", style=ButtonStyle.PRIMARY)
        btn.data_button("⬅️ Back", f"remote_jump_sel:{cid}:{msg_id}:{jump_page}", "footer", style=ButtonStyle.DANGER)
    else:
        btn.data_button(
            f"⏩ Seek to {seek_label}",
            f"remote_seek_abs:{cid}:{_format_seek_arg(target_sec)}",
            style=ButtonStyle.SUCCESS,
        )
        if include_back:
            btn.data_button("🖼 New Preview", f"remote_seek_preview:{cid}", style=ButtonStyle.PRIMARY)
            btn.data_button("⬅️ Control", f"remote_seek_preview_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
        else:
            btn.data_button("✖ Dismiss", "remote_close", "footer", style=ButtonStyle.DANGER)
    return rich, btn.build_menu(b_cols=2, f_cols=1)


@new_task
async def seekpreview_cmd(client, message: Message):
    args = (message.text or "").split()
    usage = f"/seekpreview <channel_id> {SEEK_FORMAT_USAGE}"
    if len(args) == 2:
        cid = await _resolve_target_channel(message, None, usage)
        raw_pos = args[1]
    elif len(args) == 3:
        cid = await _resolve_target_channel(message, args[1], usage)
        raw_pos = args[2]
    else:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Usage", size=2),
                PRE(f"/seekpreview {SEEK_FORMAT_USAGE}  or  /seekpreview <channel_id> <pos>", language="text"),
                FOOTER(FOOTER_TG_STREAM_CONTROL),
            ),
        )

    if cid is None:
        return

    st = controller.status(cid)
    pb = st.get("playback") or {}
    stream = st.get("stream") or {}
    player = st.get("player") or {}
    cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
    duration_sec = float(pb.get("duration_sec") or 0.0)
    active_msg_id = _status_channel_msg_id(stream, player)
    if active_msg_id <= 0:
        return await reply_rich(
            message,
            _build_seek_preview_error(
                cid,
                "❌ No Active Video",
                f"No active video is available for channel {cid}.",
            ),
        )

    if duration_sec <= 0 and "%" in raw_pos:
        probe_client, probe_worker = _pick_preview_client(client)
        if probe_client is not None:
            try:
                probed = await probe_video_metadata(
                    probe_client,
                    cid,
                    active_msg_id,
                    client_index=probe_worker,
                )
                duration_sec = float(probed.get("duration") or 0.0)
            except Exception:
                pass

    try:
        target_sec = parse_seek_spec(raw_pos, current_sec=cur_elapsed, duration_sec=duration_sec)
    except (ValueError, KeyError) as exc:
        return await reply_rich(
            message,
            _build_seek_preview_error(
                cid,
                "❌ Invalid Seek Target",
                str(exc),
                msg_id=active_msg_id,
            ),
        )

    file_name = stream.get("file_name") or f"video_{cid}_{active_msg_id}.mp4"
    preview_client, worker_index = _pick_preview_client(client)
    status_msg = await reply_rich(
        message,
        _build_seek_preview_loading(
            cid=cid,
            target_sec=target_sec,
            duration_sec=duration_sec,
            msg_id=active_msg_id,
            file_name=file_name,
            worker_index=worker_index,
        ),
    )

    if preview_client is None:
        return await safe_edit(
            status_msg,
            _build_seek_preview_error(
                cid,
                "❌ Seek Preview Unavailable",
                "No Telegram client is available to extract the preview frame.",
                target_sec=target_sec,
                msg_id=active_msg_id,
            ),
            reply_markup=None,
        )

    preview_path, err_title, err_detail = await _extract_preview_with_alerts(
        preview_client=preview_client,
        worker_index=worker_index,
        cid=cid,
        active_msg_id=active_msg_id,
        target_sec=target_sec,
        file_name=file_name,
    )
    if err_title:
        return await safe_edit(
            status_msg,
            _build_seek_preview_error(
                cid,
                err_title,
                err_detail,
                target_sec=target_sec,
                msg_id=active_msg_id,
            ),
            reply_markup=None,
        )

    rich, markup = _build_seek_preview_card(
        cid=cid,
        target_sec=target_sec,
        duration_sec=duration_sec,
        msg_id=active_msg_id,
        file_name=file_name,
        preview_path=preview_path,
        include_back=False,
    )
    await safe_edit(status_msg, rich, reply_markup=markup)



def _cleanup_seek_session(key: tuple[int, int]) -> dict | None:
    sess = seek_sessions.pop(key, None)
    if not sess:
        return None
    sess["version"] = sess.get("version", 0) + 1

    msg_h = sess.get("msg_handler")
    client = sess.get("client")

    if msg_h is not None and client is not None and hasattr(client, "remove_handler"):
        try:
            client.remove_handler(msg_h, group=-1)
        except Exception:
            pass

    timer = sess.get("timeout_task")
    if timer and not timer.done():
        try:
            current_task = asyncio.current_task()
        except RuntimeError:
            current_task = None

        if timer is not current_task:
            timer.cancel()

    return sess


def _seek_remaining(sess: dict) -> int:
    return max(0, int(sess["expires_at"] - monotonic()))


def _build_seek_prompt(cid: int, remaining: int = SEEK_TIMEOUT):
    st = controller.status(cid)
    pb = st.get("playback") or {}
    cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
    duration_sec = float(pb.get("duration_sec") or 0.0)
    stream = st.get("stream") or {}
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)

    pos_str = (
        f"{format_seek_ts(cur_elapsed)} / {format_seek_ts(duration_sec)}"
        if duration_sec > 0
        else f"{format_seek_ts(cur_elapsed)} played"
    )
    rows = [
        KV_ROW(UI_LABELS["channel"], ch_name),
        KV_ROW(UI_LABELS["current_pos"], CODE(pos_str)),
        KV_ROW(UI_LABELS["file"], CODE(fmt_name(stream.get("file_name", "—"), 42))),
    ]
    rich = MESSAGE(
        H("⏱ Seek Playback Position", size=2),
        TABLE("Active Track", rows, bordered=True, striped=True, compact=True),
        QUOTE(f"{SEEK_FORMAT_HINT} — or tap a preset below."),
        FOOTER(FOOTER_CHANNEL_TIMEOUT_REMOTE.format(cid=cid, remaining=max(0, int(remaining)))),
    )

    btn = ButtonBuilder()
    btn.data_button("🔄 0:00", f"remote_seek_abs:{cid}:0", style=ButtonStyle.PRIMARY)
    btn.data_button("⏪ -30s", f"remote_seek:{cid}:-30", style=ButtonStyle.PRIMARY)
    btn.data_button("⏩ +30s", f"remote_seek:{cid}:30", style=ButtonStyle.PRIMARY)
    btn.data_button("⏭ +2m", f"remote_seek:{cid}:120", style=ButtonStyle.PRIMARY)
    if duration_sec >= 20:
        for pct in (25, 50, 75):
            sec = int(round(duration_sec * (pct / 100.0)))
            btn.data_button(_fmt_pct_btn(pct, sec), f"remote_seek_abs:{cid}:{sec}", style=ButtonStyle.PRIMARY)
    btn.data_button("⬅️ Control", f"remote_seek_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
    return rich, btn.build_menu(b_cols=2, f_cols=1)


def _build_seek_preview_prompt(
    cid: int,
    remaining: int = SEEK_TIMEOUT,
    target_msg_id: int | None = None,
    duration_override: float = 0.0,
    file_name_override: str | None = None,
    jump_page: int | None = None,
):
    st = controller.status(cid)
    pb = st.get("playback") or {}
    stream = st.get("stream") or {}
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)

    if target_msg_id is not None:
        cur_elapsed = 0.0
        duration_sec = float(duration_override or 0.0)
        file_name = file_name_override or f"Msg #{target_msg_id}"
        pos_str = format_seek_ts(duration_sec) if duration_sec > 0 else "Unknown duration"
        table_title = f"Selected Track • Msg {target_msg_id}"
        pos_label = "Duration"
    else:
        cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
        duration_sec = float(pb.get("duration_sec") or 0.0)
        file_name = stream.get("file_name", "—")
        pos_str = (
            f"{format_seek_ts(cur_elapsed)} / {format_seek_ts(duration_sec)}"
            if duration_sec > 0
            else f"{format_seek_ts(cur_elapsed)} played"
        )
        table_title = "Active Track"
        pos_label = "Current Pos"

    rows = [
        KV_ROW(UI_LABELS["channel"], ch_name),
        KV_ROW(pos_label, CODE(pos_str)),
        KV_ROW(UI_LABELS["file"], CODE(fmt_name(file_name, 42))),
    ]
    rich = MESSAGE(
        H("🖼 Seek Preview", size=2),
        TABLE(table_title, rows, bordered=True, striped=True, compact=True),
        QUOTE(f"{SEEK_FORMAT_HINT} — or tap a preset below."),
        FOOTER(FOOTER_CHANNEL_TIMEOUT_REMOTE.format(cid=cid, remaining=max(0, int(remaining)))),
    )

    btn = ButtonBuilder()
    if target_msg_id is not None:
        btn.data_button("📍 0:00", f"remote_seek_preview_at:{cid}:0", style=ButtonStyle.PRIMARY)
        btn.data_button("⏩ +30s", f"remote_seek_preview_at:{cid}:30", style=ButtonStyle.PRIMARY)
        btn.data_button("⏭ +2m", f"remote_seek_preview_at:{cid}:120", style=ButtonStyle.PRIMARY)
        btn.data_button("⏭ +5m", f"remote_seek_preview_at:{cid}:300", style=ButtonStyle.PRIMARY)
    else:
        btn.data_button("📍 Current", f"remote_seek_preview_rel:{cid}:0", style=ButtonStyle.PRIMARY)
        btn.data_button("⏪ -30s", f"remote_seek_preview_rel:{cid}:-30", style=ButtonStyle.PRIMARY)
        btn.data_button("⏩ +30s", f"remote_seek_preview_rel:{cid}:30", style=ButtonStyle.PRIMARY)
        btn.data_button("⏭ +2m", f"remote_seek_preview_rel:{cid}:120", style=ButtonStyle.PRIMARY)
    if duration_sec >= 20:
        for pct in (25, 50, 75):
            sec = int(round(duration_sec * (pct / 100.0)))
            btn.data_button(_fmt_pct_btn(pct, sec), f"remote_seek_preview_at:{cid}:{sec}", style=ButtonStyle.PRIMARY)
    if jump_page is not None and target_msg_id is not None:
        btn.data_button("⬅️ Back", f"remote_jump_sel:{cid}:{target_msg_id}:{jump_page}", "footer", style=ButtonStyle.DANGER)
    else:
        btn.data_button("⬅️ Control", f"remote_seek_preview_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
    return rich, btn.build_menu(b_cols=2, f_cols=1)


async def _seek_watcher(key: tuple[int, int]) -> None:
    try:
        while True:
            await asyncio.sleep(1.0)
            sess = seek_sessions.get(key)
            if not sess:
                return
            now = monotonic()
            if sess.get("loading"):
                continue
            rem = int(sess["expires_at"] - now)
            if rem <= 0:
                break
            if (now - sess.get("last_tick", 0.0)) < 5.0:
                continue

            snap_ver = sess.get("version", 0)
            async with sess["edit_lock"]:
                if seek_sessions.get(key) is not sess or sess.get("version", 0) != snap_ver or sess.get("loading"):
                    continue
                rem_now = _seek_remaining(sess)
                if rem_now <= 0:
                    break
                try:
                    pdata = sess.get("preview_data")
                    if pdata:
                        rich, markup = _build_seek_preview_card(
                            cid=sess["cid"],
                            target_sec=pdata["target_sec"],
                            duration_sec=pdata["duration_sec"],
                            msg_id=pdata["msg_id"],
                            file_name=pdata["file_name"],
                            preview_path=pdata["photo_ref"],
                            include_back=True,
                            remaining=rem_now,
                            jump_page=sess.get("jump_page"),
                        )
                    elif sess.get("mode") == "preview":
                        rich, markup = _build_seek_preview_prompt(
                            sess["cid"],
                            rem_now,
                            target_msg_id=sess.get("target_msg_id"),
                            duration_override=sess.get("duration_override", 0.0),
                            file_name_override=sess.get("file_name_override"),
                            jump_page=sess.get("jump_page"),
                        )
                    else:
                        rich, markup = _build_seek_prompt(sess["cid"], rem_now)
                    await safe_edit(sess["message"], rich, reply_markup=markup)
                except Exception:
                    pass
                sess["last_tick"] = monotonic()

        expired = _cleanup_seek_session(key)
        if not expired:
            return
        cid = expired["cid"]
        chat_id, msg_id = key
        async with expired["edit_lock"]:
            if expired.get("was_auto") and cid in controller.playlist_managers:
                _start_message_auto_refresh(
                    remote_intervals,
                    key,
                    auto_update_remote,
                    expired["client"],
                    chat_id,
                    msg_id,
                    cid,
                )
            if cid in controller.playlist_managers:
                await _edit_channel_page(
                    expired["client"],
                    expired["message"],
                    cid,
                    _interval_enabled(remote_intervals, key),
                )
    except asyncio.CancelledError:
        return
    except Exception:
        _cleanup_seek_session(key)


async def handle_seek_prompt(client, query: CallbackQuery, cid: int):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    _invalidate_remote_panel(key)
    _cleanup_jump_session(key)
    prev = _cleanup_seek_session(key)
    was_auto = prev["was_auto"] if prev else _interval_enabled(remote_intervals, key)
    if _interval_enabled(remote_intervals, key):
        _cancel_interval(remote_intervals, key)

    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_seek(c, msg: Message):
        active = seek_sessions.get(key)
        if not active:
            return
        if cid not in controller.playlist_managers:
            await _recover_stale_control_panel(key, active["message"])
            await delete_message(msg)
            msg.stop_propagation()
            return
        raw_txt = (msg.text or "").strip()

        st = controller.status(cid)
        pb = st.get("playback") or {}
        cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
        duration_sec = float(pb.get("duration_sec") or 0.0)
        try:
            target_sec = parse_seek_spec(raw_txt, current_sec=cur_elapsed, duration_sec=duration_sec)
        except ValueError as exc:
            err_msg = await reply_rich(
                msg,
                MESSAGE(
                    H("❌ Invalid Seek Timestamp", size=3),
                    QUOTE(str(exc)),
                ),
            )
            if err_msg is not None:
                asyncio.create_task(auto_delete_message(err_msg, stime=5))
            await delete_message(msg)
            msg.stop_propagation()
            return

        _cleanup_seek_session(key)
        controller.seek(cid, seconds=target_sec)
        await delete_message(msg)
        async with active["edit_lock"]:
            if active.get("was_auto") and cid in controller.playlist_managers:
                _start_message_auto_refresh(
                    remote_intervals, key, auto_update_remote, c, chat_id, msg_id, cid
                )
            auto = _interval_enabled(remote_intervals, key)
            await _edit_channel_page(c, active["message"], cid, auto)
        msg.stop_propagation()

    async def seek_filter(_, __, event):
        if not seek_sessions.get(key):
            return False
        if not getattr(event, "text", None) or event.chat.id != chat_id:
            return False
        sender = event.from_user or event.sender_chat
        if user_id and (not sender or sender.id != user_id):
            return False
        return True

    msg_handler = None
    if hasattr(client, "add_handler"):
        msg_handler = MessageHandler(on_typed_seek, filters=filters.create(seek_filter))
        client.add_handler(msg_handler, group=-1)

    sess = {
        "cid": cid,
        "version": 0,
        "was_auto": was_auto,
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "edit_lock": asyncio.Lock(),
        "expires_at": monotonic() + SEEK_TIMEOUT,
        "last_tick": monotonic(),
        "timeout_task": None,
    }
    seek_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_seek_prompt(cid, SEEK_TIMEOUT)
        await safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()

    sess["timeout_task"] = asyncio.create_task(_seek_watcher(key))


async def _execute_seek_preview(client, message: Message, key: tuple[int, int], cid: int, target_sec: float):
    if cid not in controller.playlist_managers:
        await _recover_stale_control_panel(key, message)
        return

    st = controller.status(cid)
    pb = st.get("playback") or {}
    stream = st.get("stream") or {}
    player = st.get("player") or {}
    sess = seek_sessions.get(key)
    lock = sess["edit_lock"] if sess else asyncio.Lock()

    if sess and sess.get("loading"):
        return

    target_mid_override = sess.get("target_msg_id") if sess else None
    jump_page = sess.get("jump_page") if sess else None
    if target_mid_override is not None:
        active_msg_id = int(target_mid_override)
        duration_sec = float(sess.get("duration_override") or 0.0)
        file_name = sess.get("file_name_override") or f"video_{cid}_{active_msg_id}.mp4"
    else:
        duration_sec = float(pb.get("duration_sec") or 0.0)
        active_msg_id = _status_channel_msg_id(stream, player)
        file_name = stream.get("file_name") or f"video_{cid}_{active_msg_id}.mp4"

    if active_msg_id <= 0:
        async with lock:
            btn = ButtonBuilder()
            btn.data_button("⬅️ Control", f"remote_seek_preview_cancel:{cid}", style=ButtonStyle.DANGER)
            await safe_edit(
                message,
                _build_seek_preview_error(
                    cid,
                    "❌ No Active Video",
                    f"No active video is available for channel {cid}.",
                ),
                reply_markup=btn.build_menu(1),
            )
        return

    clamped_sec = clamp_seek_seconds(target_sec, duration_sec)
    my_ver = None
    if sess:
        sess["version"] = sess.get("version", 0) + 1
        my_ver = sess["version"]
        sess["loading"] = True
        sess["preview_data"] = None
        sess["expires_at"] = monotonic() + SEEK_TIMEOUT

    preview_client, worker_index = _pick_preview_client(client)
    async with lock:
        if sess and (seek_sessions.get(key) is not sess or sess.get("version") != my_ver):
            return
        await safe_edit(
            message,
            _build_seek_preview_loading(
                cid=cid,
                target_sec=clamped_sec,
                duration_sec=duration_sec,
                msg_id=active_msg_id,
                file_name=file_name,
                worker_index=worker_index,
            ),
            reply_markup=None,
        )

    if preview_client is None:
        error_title = "❌ Seek Preview Unavailable"
        error_quote = "No Telegram client is available to extract the preview frame."
        preview_path = None
    else:
        preview_path, error_title, error_quote = await _extract_preview_with_alerts(
            preview_client=preview_client,
            worker_index=worker_index,
            cid=cid,
            active_msg_id=active_msg_id,
            target_sec=clamped_sec,
            file_name=file_name,
        )

    async with lock:
        if sess and (seek_sessions.get(key) is not sess or sess.get("version") != my_ver):
            return
        if error_title:
            if sess:
                sess["loading"] = False
                sess["expires_at"] = monotonic() + SEEK_TIMEOUT
                sess["last_tick"] = monotonic()
            btn = ButtonBuilder()
            retry_cb = (
                f"remote_jump_preview:{cid}:{active_msg_id}:{jump_page}"
                if jump_page is not None
                else f"remote_seek_preview:{cid}"
            )
            back_cb = (
                f"remote_jump_sel:{cid}:{active_msg_id}:{jump_page}"
                if jump_page is not None
                else f"remote_seek_preview_cancel:{cid}"
            )
            back_lbl = "⬅️ Back" if jump_page is not None else "⬅️ Control"
            btn.data_button("🖼 Try Another", retry_cb, style=ButtonStyle.PRIMARY)
            btn.data_button(back_lbl, back_cb, style=ButtonStyle.DANGER)
            await safe_edit(
                message,
                _build_seek_preview_error(
                    cid,
                    error_title,
                    error_quote,
                    target_sec=clamped_sec,
                    msg_id=active_msg_id,
                ),
                reply_markup=btn.build_menu(2),
            )
            return

        rich, markup = _build_seek_preview_card(
            cid=cid,
            target_sec=clamped_sec,
            duration_sec=duration_sec,
            msg_id=active_msg_id,
            file_name=file_name,
            preview_path=preview_path,
            include_back=True,
            remaining=SEEK_TIMEOUT,
            jump_page=jump_page,
        )
        edited_msg = await safe_edit(message, rich, reply_markup=markup)
        if sess:
            uploaded_fid = _extract_uploaded_photo_file_id(edited_msg)
            sess["preview_data"] = {
                "target_sec": clamped_sec,
                "duration_sec": duration_sec,
                "msg_id": active_msg_id,
                "file_name": file_name,
                "photo_ref": uploaded_fid or str(preview_path),
            }
            sess["loading"] = False
            sess["expires_at"] = monotonic() + SEEK_TIMEOUT
            sess["last_tick"] = monotonic()


async def handle_seek_preview_prompt(
    client,
    query: CallbackQuery,
    cid: int,
    target_msg_id: int | None = None,
    jump_page: int | None = None,
):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    _invalidate_remote_panel(key)

    duration_override = 0.0
    file_name_override = None
    prev_jump = jump_sessions.get(key)
    if target_msg_id is not None and prev_jump:
        p_meta = prev_jump.get("preview_meta") or {}
        duration_override = float(p_meta.get("duration_sec") or 0.0)
        file_name_override = p_meta.get("file_name")

    cleaned_jump = _cleanup_jump_session(key)
    prev = _cleanup_seek_session(key)
    was_auto = (
        prev["was_auto"]
        if prev
        else (
            cleaned_jump["was_auto"]
            if cleaned_jump
            else _interval_enabled(remote_intervals, key)
        )
    )
    if _interval_enabled(remote_intervals, key):
        _cancel_interval(remote_intervals, key)

    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_preview(c, msg: Message):
        active = seek_sessions.get(key)
        if not active:
            return
        if cid not in controller.playlist_managers:
            await _recover_stale_control_panel(key, active["message"])
            await delete_message(msg)
            msg.stop_propagation()
            return
        raw_txt = (msg.text or "").strip()

        if active.get("target_msg_id") is not None:
            cur_elapsed = 0.0
            duration_sec = float(active.get("duration_override") or 0.0)
        else:
            st = controller.status(cid)
            pb = st.get("playback") or {}
            cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
            duration_sec = float(pb.get("duration_sec") or 0.0)
        try:
            target_sec = parse_seek_spec(raw_txt, current_sec=cur_elapsed, duration_sec=duration_sec)
        except ValueError as exc:
            err_msg = await reply_rich(
                msg,
                MESSAGE(
                    H("❌ Invalid Seek Timestamp", size=3),
                    QUOTE(str(exc)),
                ),
            )
            if err_msg is not None:
                asyncio.create_task(auto_delete_message(err_msg, stime=5))
            await delete_message(msg)
            msg.stop_propagation()
            return

        await delete_message(msg)
        try:
            await _execute_seek_preview(c, active["message"], key, cid, target_sec)
        finally:
            msg.stop_propagation()

    async def preview_filter(_, __, event):
        if not seek_sessions.get(key):
            return False
        if not getattr(event, "text", None) or event.chat.id != chat_id:
            return False
        sender = event.from_user or event.sender_chat
        if user_id and (not sender or sender.id != user_id):
            return False
        return True

    msg_handler = None
    if hasattr(client, "add_handler"):
        msg_handler = MessageHandler(on_typed_preview, filters=filters.create(preview_filter))
        client.add_handler(msg_handler, group=-1)

    sess = {
        "mode": "preview",
        "version": 0,
        "loading": False,
        "preview_data": None,
        "target_msg_id": target_msg_id,
        "duration_override": duration_override,
        "file_name_override": file_name_override,
        "jump_page": jump_page,
        "cid": cid,
        "was_auto": was_auto,
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "edit_lock": asyncio.Lock(),
        "expires_at": monotonic() + SEEK_TIMEOUT,
        "last_tick": monotonic(),
        "timeout_task": None,
    }
    seek_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_seek_preview_prompt(
            cid,
            SEEK_TIMEOUT,
            target_msg_id=target_msg_id,
            duration_override=duration_override,
            file_name_override=file_name_override,
            jump_page=jump_page,
        )
        await safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()

    sess["timeout_task"] = asyncio.create_task(_seek_watcher(key))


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
                FOOTER(FOOTER_TG_STREAM_CONTROL),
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
                FOOTER(FOOTER_TG_STREAM_CONTROL),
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
                FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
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
        return enrich_log_channel_ids(line)
    ts, level, rest = m.groups()
    tag = _LEVEL_TAG.get(level.upper(), level[:3].upper())
    return f"[{ts}] [{tag}] {enrich_log_channel_ids(rest)}"


def _build_log_rich(mode: str = "all", page: int = 0, auto: bool = False):
    log_path = "log.txt"
    now_str = datetime.now().strftime("%H:%M:%S")
    auto_cell = CONCAT("🟢 ", B("LIVE (3s)")) if auto else CONCAT("⚪ ", I("OFF"))
    auto_btn = RICH_BUTTON(
        "⏱ Auto ✅" if auto else "⏱ Auto",
        style=RichButtonStyle.SUCCESS if auto else RichButtonStyle.DEFAULT,
        callback_data=f"log_cb:{'auto_off' if auto else 'auto_on'}:{mode}:{page}",
    )

    if not os.path.isfile(log_path) or os.path.getsize(log_path) == 0:
        return MESSAGE(
            H("📄 Runtime Log Viewer", size=2),
            TABLE(
                "Log Summary",
                [
                    KV_ROW(UI_LABELS["file"], CODE("log.txt")),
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
            FOOTER(FOOTER_LOG_UPDATED.format(now=now_str)),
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
        FOOTER(FOOTER_LOG_UPDATED.format(now=now_str)),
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
        await delete_message(query.message)
        return

    if data == "log_cb:file":
        log_path = "log.txt"
        if not os.path.isfile(log_path) or os.path.getsize(log_path) == 0:
            return await query.answer("📭 log.txt is empty or missing.", show_alert=True)
        await query.answer("📤 Sending log.txt…")
        return await query.message.reply_document(log_path, caption="📄 TG Stream runtime log")

    parts = data.split(":")
    if len(parts) == 4 and parts[1] in ("view", "auto", "auto_on", "auto_off"):
        mode = parts[2] if parts[2] in ("all", "err") else "all"
        try:
            page = max(0, int(parts[3]))
        except ValueError:
            page = 0

        log_states[key] = (mode, page)
        if parts[1] in ("auto", "auto_on", "auto_off"):
            if parts[1] == "auto":
                auto = _toggle_log_auto(client, chat_id, msg_id)
            else:
                auto = _set_message_auto_refresh(
                    log_intervals,
                    key,
                    parts[1] == "auto_on",
                    auto_refresh_log,
                    client,
                    chat_id,
                    msg_id,
                )
            await query.answer("⏱ Live log refresh ON (3s)" if auto else "⏱ Live log refresh OFF")
        else:
            auto = _interval_enabled(log_intervals, key)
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
        await delete_message(query.message)
        return

    if data == "status_refresh":
        auto = _interval_enabled(status_intervals, key)
        return await _send_or_edit_status(client, query.message, auto=auto, is_reply=False)

    if data in ("status_auto", "status_auto_on", "status_auto_off"):
        if data == "status_auto":
            auto = _toggle_status_auto(client, chat_id, msg_id)
        else:
            auto = _set_message_auto_refresh(
                status_intervals,
                key,
                data == "status_auto_on",
                auto_refresh_status,
                client,
                chat_id,
                msg_id,
            )
        return await _send_or_edit_status(client, query.message, auto=auto, is_reply=False)

    if data == "status_page_info":
        return

    if data.startswith("status_page:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            return
        auto = _interval_enabled(status_intervals, key)
        return await _send_or_edit_status(
            client,
            query.message,
            auto=auto,
            is_reply=False,
            page=page,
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

    cid = _control_callback_channel_id(data)
    if cid is not None and cid not in controller.playlist_managers:
        await query.answer(UI_MESSAGES["channel_control_stale"], show_alert=True)
        return await _recover_stale_control_panel(key, query.message)

    bulk_action = {
        "remote_start_all": ("start", "no_channels_to_start"),
        "remote_pause_all": ("pause", "no_channels_to_pause"),
        "remote_resume_all": ("resume", "no_channels_to_resume"),
        "remote_restart_all": ("restart", None),
        "remote_stop_all": ("stop", "no_channels_to_stop"),
    }.get(data)
    if bulk_action:
        target_type, no_target_message = bulk_action
        if not _dashboard_bulk_targets()[target_type]:
            if not controller.playlist_managers or no_target_message is None:
                message = UI_MESSAGES["no_channels_available"]
            else:
                message = UI_MESSAGES[no_target_message]
            await query.answer(message, show_alert=True)
            text, markup = _dashboard_for_key(key)
            return await safe_edit(query.message, text, reply_markup=markup)

    await query.answer()

    # ── close ──────────────────────────────
    if data == "remote_close":
        _cleanup_message(chat_id, msg_id)
        await delete_message(query.message)
        return

    # ── dashboard ──────────────────────────
    if data == "remote_dashboard":
        _cancel_message_auto_refresh(key)
        _cleanup_seek_session(key)
        _invalidate_remote_panel(key)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_dashboard_refresh":
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data in (
        "remote_dashboard_auto",
        "remote_dashboard_auto_on",
        "remote_dashboard_auto_off",
    ):
        if data == "remote_dashboard_auto":
            auto = _toggle_dashboard_auto(client, chat_id, msg_id)
        else:
            auto = _set_message_auto_refresh(
                dashboard_intervals,
                key,
                data == "remote_dashboard_auto_on",
                auto_refresh_dashboard,
                client,
                chat_id,
                msg_id,
            )
        text, markup = _dashboard_for_key(key, auto=auto)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data.startswith("remote_dashboard_page:"):
        try:
            control_dashboard_pages[key] = int(data.split(":", 1)[1])
        except ValueError:
            return
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── switch to status panel ──────────────
    if data == "remote_status":
        _cancel_message_auto_refresh(key)
        _cleanup_seek_session(key)
        _invalidate_remote_panel(key)
        auto = _interval_enabled(status_intervals, key)
        return await _send_or_edit_status(client, query.message, auto=auto, is_reply=False, page=0)

    # ── centralized controls ───────────────
    if data == "remote_start_all":
        await controller.start()
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_stop_all":
        await controller.stop()
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_pause_all":
        for cid in _dashboard_bulk_targets()["pause"]:
            controller.pause(cid)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_resume_all":
        for cid in _dashboard_bulk_targets()["resume"]:
            controller.resume(cid)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_restart_all":
        for cid in list(controller.playlist_managers):
            await controller.restart(cid)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── open channel page ───────────────────
    if data.startswith("remote_open:"):
        _cancel_message_auto_refresh(key)
        cid  = int(data.split(":")[1])
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    # ── manual refresh ──────────────────────
    if data.startswith("remote_refresh:"):
        cid  = int(data.split(":")[1])
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    # ── toggle auto-refresh ─────────────────
    if data.startswith(("remote_auto:", "remote_auto_on:", "remote_auto_off:")):
        action, raw_cid = data.split(":", 1)
        cid = int(raw_cid)
        if action == "remote_auto":
            auto = _toggle_remote_auto(client, chat_id, msg_id, cid)
        else:
            auto = _set_message_auto_refresh(
                remote_intervals,
                key,
                action == "remote_auto_on",
                auto_update_remote,
                client,
                chat_id,
                msg_id,
                cid,
            )
        return await _edit_channel_page(client, query.message, cid, auto)

    # ── confirm-cancel (back to channel) ────
    if data.startswith("confirm_cancel:"):
        cid = int(data.split(":")[1])
        confirm_locks.discard(key)
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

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

    elif data.startswith("remote_seek:"):
        _, raw_cid, raw_delta = data.split(":")
        cid = int(raw_cid)
        sess = _cleanup_seek_session(key)
        if sess and sess.get("was_auto") and cid in controller.playlist_managers:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote, client, chat_id, msg_id, cid
            )
        controller.seek(cid, delta=float(raw_delta))

    elif data.startswith("remote_seek_abs:"):
        _, raw_cid, raw_sec = data.split(":")
        cid = int(raw_cid)
        sess = _cleanup_seek_session(key)
        if sess and sess.get("was_auto") and cid in controller.playlist_managers:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote, client, chat_id, msg_id, cid
            )
        controller.seek(cid, seconds=float(raw_sec))

    elif data.startswith("remote_seek_prompt:"):
        cid = int(data.split(":")[1])
        return await handle_seek_prompt(client, query, cid)

    elif data.startswith("remote_seek_cancel:"):
        cid = int(data.split(":")[1])
        sess = _cleanup_seek_session(key)
        if sess and sess.get("was_auto") and cid in controller.playlist_managers:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote, client, chat_id, msg_id, cid
            )
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    elif data.startswith("remote_seek_preview:"):
        cid = int(data.split(":")[1])
        return await handle_seek_preview_prompt(client, query, cid)

    elif data.startswith("remote_seek_preview_at:"):
        _, raw_cid, raw_sec = data.split(":")
        return await _execute_seek_preview(client, query.message, key, int(raw_cid), float(raw_sec))

    elif data.startswith("remote_seek_preview_rel:"):
        _, raw_cid, raw_delta = data.split(":")
        cid = int(raw_cid)
        pb = (controller.status(cid).get("playback") or {})
        cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
        return await _execute_seek_preview(client, query.message, key, cid, cur_elapsed + float(raw_delta))

    elif data.startswith("remote_seek_preview_cancel:"):
        cid = int(data.split(":")[1])
        sess = _cleanup_seek_session(key)
        if sess and sess.get("was_auto") and cid in controller.playlist_managers:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote, client, chat_id, msg_id, cid
            )
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    # ── destructive actions (confirm first) ─
    elif data.startswith("remote_confirm:"):
        parts = data.split(":")
        if len(parts) != 3:
            return
        _, action, raw_cid = parts
        cid = int(raw_cid)

        confirmed = await confirm_action(client, query, action, cid)

        if not confirmed:
            auto = _interval_enabled(remote_intervals, key)
            return await _edit_channel_page(client, query.message, cid, auto)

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

    # ── jump-to picker & preview ────────────
    elif data.startswith("remote_jump:"):
        cid = int(data.split(":")[1])
        return await handle_jump(client, query, cid)

    elif data.startswith("remote_jump_page:"):
        _, raw_cid, raw_page = data.split(":")
        return await handle_jump_page(client, query, int(raw_cid), int(raw_page))

    elif data.startswith("remote_jump_ranges:"):
        _, raw_cid, raw_lo, raw_hi = data.split(":")
        return await handle_jump_ranges(client, query, int(raw_cid), int(raw_lo), int(raw_hi))

    elif data.startswith("remote_jump_sel:"):
        _, raw_cid, raw_mid, raw_page = data.split(":")
        _cleanup_seek_session(key)
        return await handle_jump_select(client, query, int(raw_cid), int(raw_mid), int(raw_page))

    elif data.startswith("remote_jump_preview:"):
        _, raw_cid, raw_mid, raw_page = data.split(":")
        return await handle_seek_preview_prompt(
            client,
            query,
            int(raw_cid),
            target_msg_id=int(raw_mid),
            jump_page=int(raw_page),
        )

    elif data.startswith("remote_jump_play:"):
        parts = data.split(":")
        _cleanup_seek_session(key)
        raw_cid, raw_mid = parts[1], parts[2]
        start_at = float(parts[3]) if len(parts) > 3 else 0.0
        return await handle_jump_play(client, query, int(raw_cid), int(raw_mid), start_at=start_at)

    elif data.startswith("remote_jump_cancel:"):
        cid = int(data.split(":")[1])
        return await handle_jump_cancel(client, query, cid)

    elif data.startswith("remote_jump_noop:"):
        return

    else:
        return

    # ── default: refresh channel page ───────
    auto = _interval_enabled(remote_intervals, key)
    await _edit_channel_page(client, query.message, cid, auto)


# ──────────────────────────────────────────
#  Channel bot & worker membership check (/check)
# ──────────────────────────────────────────

def _check_channel_title(cid: int, title: str):
    display_title = fmt_name(title, 28)
    cid_text = str(cid)
    if cid_text.startswith("-100") and len(cid_text) > 4 and cid_text[4:].isdigit():
        channel_url = f"tg://privatepost?channel={cid_text[4:]}&post=1"
        return CONCAT(URL(display_title, channel_url), " ", CODE(f"({cid})"))
    return CONCAT(B(display_title), " ", CODE(f"({cid})"))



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

    blocks = [
        H("🔎 Channel Access Inspector", size=2),
        QUOTE("Verify bot and worker membership across your channels."),
    ]
    all_ok = True

    for cid in channels:
        info = ClientManager.channel_membership.get(cid)
        pm = controller.playlist_managers.get(cid)

        info_title = str((info or {}).get("title") or "").strip()
        pm_title = str(getattr(pm, "channel_name", "") or "").strip()

        if pm_title and pm_title != str(cid):
            title = fmt_name(pm_title, 28)
        elif info_title and info_title != str(cid):
            title = fmt_name(info_title, 28)
        else:
            title = str(cid)

        channel_title = _check_channel_title(cid, title)

        if not info:
            all_ok = False
            blocks.extend([
                DIVIDER(),
                DETAILS(
                    CONCAT("📺 ", channel_title, " ", CODE("NOT CHECKED")),
                    [
                        QUOTE("Membership information is not available yet."),
                        QUOTE("Use Re-check to inspect channel access."),
                    ],
                    is_open=False,
                ),
            ])
            continue

        main_r = info["main"]
        helper_r = info["helper"]
        workers_map = info.get("workers", {})
        ready_cnt = len(info.get("ready_workers", []))
        tot_cnt = info.get("total_workers", len(workers_map))

        if info.get("missing"):
            all_ok = False

        def _fmt_entry(r):
            icon = "🟢" if r["present"] else "🔴"
            username = f"@{r['username']}" if r.get("username") else "Unknown"
            status = str(r.get("status") or "UNKNOWN").upper()
            return (
                CONCAT(icon, " ", CODE(status)),
                CODE(username),
            )

        m_stat, m_user = _fmt_entry(main_r)
        h_stat, h_user = _fmt_entry(helper_r)

        rows = [
            ROW(
                CELL(B("CLIENT"), header=True),
                CELL(B("BOT ACCOUNT"), header=True),
                CELL(B("ACCESS"), header=True),
            ),
            ROW(CELL("Main Bot"), CELL(m_user), CELL(m_stat)),
            ROW(CELL("Helper Bot"), CELL(h_user), CELL(h_stat)),
        ]

        for wid in sorted(workers_map.keys()):
            w_stat, w_user = _fmt_entry(workers_map[wid])
            rows.append(
                ROW(
                    CELL(f"Worker #{wid}"),
                    CELL(w_user),
                    CELL(w_stat),
                )
            )

        status_icon = "✅" if not info.get("missing") else "⚠️"

        summary_text = CONCAT(
            status_icon,
            " ",
            channel_title,
            " ",
            CODE(f"{ready_cnt}/{tot_cnt} WORKERS"),
        )

        blocks.extend([
            DIVIDER(),
            DETAILS(
                summary_text,
                [
                    QUOTE(
                        CONCAT(
                            "📡 ",
                            B("Channel ID: "),
                            CODE(str(cid)),
                        )
                    ),
                    QUOTE(
                        CONCAT(
                            status_icon,
                            " ",
                            B(
                                "ALL ACCESS GRANTED"
                                if not info.get("missing")
                                else "ACCESS ISSUES"
                            ),
                        )
                    ),
                    TABLE(
                        "👥 Client Access",
                        rows,
                        bordered=True,
                        striped=True,
                        compact=True,
                    ),
                ],
                is_open=False,
            ),
        ])

    refresh_cb = "check_cb:refresh"
    if target_cids is not None:
        cand = f"check_cb:refresh:{','.join(str(c) for c in channels)}"
        if len(cand.encode("utf-8")) <= 64:
            refresh_cb = cand

    blocks.extend([
        DIVIDER(),
        RICH_BUTTONS(
            RICH_BUTTON(
                "🔄 Re-check Access",
                style=RichButtonStyle.PRIMARY,
                callback_data=refresh_cb,
            ),
            RICH_BUTTON(
                "✖ Close",
                style=RichButtonStyle.DANGER,
                callback_data="check_cb:close",
            ),
            align=BlockAlignment.CENTER,
        ),
        FOOTER(
            FOOTER_ALL_ACCESS_OK
            if all_ok
            else FOOTER_ALL_ACCESS_ISSUES
        ),
    ])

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

    status_msg = await reply_rich(
        message,
        MESSAGE(
            H("⏳ Adding Channel", size=2),
            QUOTE(CONCAT("Initializing & checking access for ", CODE(cid), "…")),
            FOOTER(FOOTER_TG_STREAM_CONTROL),
        ),
    )
    try:
        await controller.add_channel(cid, start_now=True)
    except Exception as exc:
        err_rich = MESSAGE(
            H("❌ Failed to Add Channel", size=2),
            QUOTE(CONCAT("Could not add ", CODE(cid), ": ", CODE(str(exc)))),
            FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
        )
        if status_msg is not None:
            await safe_edit(status_msg, err_rich)
        else:
            await reply_rich(message, err_rich)
        return

    info = ClientManager.channel_membership.get(cid)
    ready_str = f"{len(info['ready_workers'])}/{info['total_workers']} workers ready" if info else "initialized"
    missing = info.get("missing", []) if info else []
    rows = [
        KV_ROW(UI_LABELS["channel_id"], CODE(cid)),
        KV_ROW(UI_LABELS["workers"], CODE(ready_str)),
        KV_ROW(UI_LABELS["status"], CONCAT("🟢 ", B(UI_STARTED_AND_SAVED))),
    ]
    if missing:
        rows.append(KV_ROW("⚠️ Missing", CODE(", ".join(missing))))

    blocks = [
        H(f"✅ {UI_TITLES['channel_added']}", size=2),
        TABLE(UI_TITLES["channel_setup"], rows, bordered=True, striped=True, compact=True),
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
    blocks.append(FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)))
    final_rich = MESSAGE(*blocks)
    if status_msg is not None:
        await safe_edit(status_msg, final_rich)
    else:
        await reply_rich(message, final_rich)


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
                ALERT_TITLES["channel_removed"],
                [
                    KV_ROW(UI_LABELS["channel_id"], CODE(cid)),
                    KV_ROW(UI_LABELS["status"], CONCAT("🛑 ", B(UI_STOPPED_AND_REMOVED))),
                ],
                bordered=True,
                compact=True,
            ),
            FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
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
        await delete_message(query.message)
        return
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
