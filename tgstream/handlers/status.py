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
from tgstream.helpers.stream_controller import StreamController
from tgstream.utils.filter_code import CustomFilters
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
    PRISMPLAY_TEXT,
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
    parse_channel_id_token,
    parse_seek_spec,
    parse_telegram_post_link,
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
schedule_sessions: dict = {} # (chat_id, msg_id) → interactive schedule slot prompt state
remote_cover_cache: dict = {} # (cid, msg_id) → uploaded file_id | temp jpg path | "__NONE__"
remote_panel_state: dict = {} # (chat_id, msg_id) → {"cid": int|None, "gen": int, "track_mid": int}
remote_cover_tasks: dict = {} # (chat_id, msg_id) → asyncio.Task
control_dashboard_pages: dict[tuple[int, int], int] = {}

JUMP_TIMEOUT = 120
JUMP_PER_PAGE = 12
SEEK_TIMEOUT = 60
STATUS_CHANNELS_PER_PAGE = 4
CONTROL_CHANNELS_PER_PAGE = 4


from tgstream.handlers.status_formatters import (
    fmt_duration,
    fmt_name,
    fmt_playback_end,
    fmt_schedule,
    fmt_schedule_countdown,
    fmt_size,
    fmt_speed,
    progress_bar,
    state_icon,
)
from tgstream.handlers.log_viewer import (
    _LEVEL_TAG,
    _LOG_LINE_RE,
    _build_log_rich,
    _format_log_line,
    log_callback,
    log_cmd,
)
from tgstream.handlers.channel_check import (
    REMOVE_CHANNEL_TIMEOUT,
    _build_check_rich,
    _build_remove_confirm_keyboard,
    _build_remove_confirm_rich,
    _build_remove_list_keyboard,
    _build_remove_list_rich,
    _build_removed_rich,
    _check_channel_title,
    _cleanup_add_channel_session,
    _cleanup_remove_confirm_session,
    _schedule_remove_confirm_timeout,
    addchannel_cmd,
    check_callback,
    check_cmd,
    handle_add_channel_prompt,
    removechannel_callback,
    removechannel_cmd,
)
from tgstream.handlers.seek_handlers import (
    _build_seek_preview_card,
    _build_seek_preview_error,
    _build_seek_preview_loading,
    _build_seek_preview_prompt,
    _build_seek_prompt,
    _cleanup_seek_session,
    _execute_seek_preview,
    _extract_preview_with_alerts,
    _format_seek_arg,
    _pick_preview_client,
    _seek_remaining,
    _seek_watcher,
    handle_seek_preview_prompt,
    handle_seek_prompt,
    seek_cmd,
    seekpreview_cmd,
)
from tgstream.handlers.jump_picker import (
    _BOLD_DIGITS,
    _build_jump_picker,
    _build_jump_preview,
    _build_jump_ranges,
    _cleanup_jump_session,
    _execute_jump_play,
    _extract_uploaded_photo_file_id,
    _fetch_video_preview,
    _fmt_pct_btn,
    _jump_remaining,
    _jump_watcher,
    _show_jump_preview,
    _unlink_quiet,
    handle_jump,
    handle_jump_cancel,
    handle_jump_page,
    handle_jump_play,
    handle_jump_ranges,
    handle_jump_select,
)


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


def _is_channel_scheduled_off(cid: int, sched: dict | None = None, now_hm: str | None = None) -> bool:
    if cid in (getattr(controller, "_scheduled_overrides", None) or ()):
        return False
    if sched is None:
        pms = getattr(controller, "playlist_managers", None)
        pm = pms.get(cid) if isinstance(pms, dict) else None
        sched = getattr(pm, "schedule", None) if pm else None
    if now_hm is None:
        now_hm = datetime.now(timezone).strftime("%H:%M")
    return bool(
        StreamController._is_in_scheduled_pause(sched, now_hm)
        or cid in (getattr(controller, "_scheduled_skipped", None) or ())
        or cid in (getattr(controller, "_scheduled_paused", None) or ())
    )


def _is_scheduled_playback_active(sched: dict | None, now_hm: str | None = None) -> bool:
    if now_hm is None:
        now_hm = datetime.now(timezone).strftime("%H:%M")
    return StreamController._is_in_scheduled_window(sched, now_hm)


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
        playback_mode = data.get("playback_mode") or "loop-all"
        mode_labels = {
            "loop-all": UI_BUTTONS["mode_loop_all"],
            "shuffle": UI_BUTTONS["mode_shuffle"],
            "loop-one": UI_BUTTONS["mode_loop_one"],
            "stop-after-current": UI_BUTTONS["mode_stop_after"],
        }
        mode_label = mode_labels.get(playback_mode, playback_mode)

        sched = data.get("schedule")
        now_hm = datetime.now(timezone).strftime("%H:%M")
        in_sched_pause = _is_channel_scheduled_off(cid, sched, now_hm)
        schedule_paused = bool(
            ctrl.get("running")
            and (
                in_sched_pause
                or cid in (getattr(controller, "_scheduled_paused", None) or ())
            )
        )
        icon, label  = state_icon(
            ctrl, stream, in_sched_pause=in_sched_pause,
            schedule_active=_is_scheduled_playback_active(sched, now_hm),
            schedule_paused=schedule_paused,
        )
        client_idx   = controller.last_client.get(cid, "—")
        track_pos    = player.get("current_index", 0) + 1
        total_tracks = player.get("playlist_size", 0)
        track_str    = f"{track_pos}/{total_tracks}" if total_tracks else "—/—"
        ch_name      = fmt_name(plist.get("channel_name") or str(cid), 28)
        cur_mid_int  = _status_channel_msg_id(stream, player)
        stream_mid   = stream.get("msg_id")
        is_sleeping  = bool(ctrl and ctrl.get("paused_idle"))
        switching    = bool(
            not is_sleeping
            and cur_mid_int > 0
            and (stream_mid is None or str(stream_mid) != str(cur_mid_int))
        )

        blocks.append(DIVIDER())

        if total_tracks == 0:
            rows = [
                KV_ROW(UI_CHANNEL_ID, CODE(cid)),
                KV_ROW(UI_STATUS, CONCAT(icon, " ", B(label))),
                KV_ROW(UI_CLIENT, CODE(f"#{client_idx}")),
                KV_ROW(UI_PLAYLIST, I(f"📭 {UI_PLAYLIST_EMPTY}")),
                KV_ROW("Playback Mode", CODE(mode_label)),
            ]
            if sched and sched.get("enabled"):
                rows.append(KV_ROW(UI_LABELS["schedule"], CODE(fmt_schedule(sched, in_sched_pause, now_hm))))
        elif not stream.get("running") and not is_sleeping:
            rows = [
                KV_ROW(UI_CHANNEL_ID, CODE(cid)),
                KV_ROW(UI_STATUS, CONCAT(icon, " ", B(label))),
                KV_ROW(UI_CLIENT, CODE(f"#{client_idx}")),
                KV_ROW(UI_TRACK, CONCAT(CODE(track_str), "  ·  🆔 ", CODE(cur_mid_int or "—"))),
                KV_ROW("Playback Mode", CODE(mode_label)),
            ]
            if sched and sched.get("enabled"):
                rows.append(KV_ROW(UI_LABELS["schedule"], CODE(fmt_schedule(sched, in_sched_pause, now_hm))))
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
                KV_ROW("Playback Mode", CODE(mode_label)),
                KV_ROW(UI_LABELS["file"], CODE(file_name)),
                KV_ROW(UI_LABELS["playback"], CONCAT("⏱ ", CODE(pos_str), "  ·  🏁 ", CODE(ends_str))),
                KV_ROW(UI_LABELS["progress"], CONCAT(bar, " ", B(f"{pct:.1f}%"))),
                KV_ROW(UI_LABELS["size"], CONCAT(CODE(done), " / ", CODE(total_sz))),
                KV_ROW(UI_LABELS["speed"], CONCAT("⚡ ", CODE(speed), "  ·  🕒 ", CODE(duration))),
                KV_ROW(UI_LABELS["parts"], CODE(f"{cur_chunk}/{tot_chunk}")),
            ]
            _qnext_st = data.get("play_next_queue") or []
            if _qnext_st:
                _qnext_str = ", ".join(f"#{x}" for x in _qnext_st[:5]) + (f" (+{len(_qnext_st) - 5})" if len(_qnext_st) > 5 else "")
                rows.append(KV_ROW(UI_LABELS["play_next_queue"], CODE(_qnext_str)))

        blocks.append(TABLE(f"📺 {ch_name}", rows, bordered=True, striped=True, compact=True))

        if cur_mid_int > 0:
            if cover_map is not None and cid in cover_map:
                cover_ref = cover_map[cid] or None
            else:
                cover_ref = _resolve_cached_cover(cid, cur_mid_int)

            raw_fname = f"Switching to #{cur_mid_int}…" if switching else (stream.get("file_name") or f"Msg #{cur_mid_int}")
            cover_caption = fmt_name(f"#{cur_mid_int} • {raw_fname}", 64)
            if cover_ref:
                blocks.append(DETAILS(f"🎬 {UI_TITLES['now_playing_cover']}", [PHOTO(cover_ref, caption=cover_caption)], is_open=None))
            elif loading_cids and cid in loading_cids:
                blocks.append(
                    DETAILS(
                        f"⏳ {UI_TITLES['loading_video_cover']}",
                        [P(I(f"⏳ {UI_MESSAGES['fetching_cover']}"))],
                        is_open=None,
                    )
                )
            else:
                blocks.append(
                    DETAILS(
                        f"🎬 {UI_TITLES['now_playing_cover']}",
                        [P(I(f"🎞 {UI_MESSAGES['no_cover_thumbnail']}"))],
                        is_open=None,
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
    now_hm = datetime.now(timezone).strftime("%H:%M")
    targets = {
        "start": [],
        "pause": [],
        "resume": [],
        "restart": [],
        "stop": [],
    }

    for cid in channels:
        ctrl = controller.states.get(cid)
        if ctrl is None:
            continue
        pm = controller.playlist_managers.get(cid)
        sched = getattr(pm, "schedule", None) if pm else None
        in_sched_pause = _is_channel_scheduled_off(cid, sched, now_hm)
        running = bool(ctrl.get("running"))
        manual_paused = bool(ctrl.get("paused"))
        paused_idle = bool(ctrl.get("paused_idle"))
        paused = bool(manual_paused or paused_idle)
        if not running and not in_sched_pause:
            targets["start"].append(cid)
        if running and not paused:
            targets["pause"].append(cid)
        if running and paused and not in_sched_pause:
            targets["resume"].append(cid)
        if running and not manual_paused and not (paused_idle and in_sched_pause):
            targets["restart"].append(cid)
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

            sched = data.get("schedule")
            in_sched_pause = _is_channel_scheduled_off(cid, sched)
            schedule_paused = bool(
                ctrl.get("running")
                and (
                    in_sched_pause
                    or cid in (getattr(controller, "_scheduled_paused", None) or ())
                )
            )
            icon, label = state_icon(
                ctrl, stream, in_sched_pause=in_sched_pause,
                schedule_active=_is_scheduled_playback_active(sched),
                schedule_paused=schedule_paused,
            )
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
                    if (ctrl and ctrl.get("running") and not ctrl.get("paused") and not ctrl.get("paused_idle"))
                    else (ButtonStyle.PRIMARY if (ctrl and (ctrl.get("paused") or ctrl.get("paused_idle"))) else None)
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
    btn.data_button(f"➕ {UI_BUTTONS['add_channel']}", "remote_add_channel", "footer", style=ButtonStyle.SUCCESS)
    btn.data_button(f"🗑 {UI_BUTTONS['remove_channel']}", "remote_remove_list", "footer", style=ButtonStyle.DANGER)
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

    sched = data.get("schedule")
    now_hm = datetime.now(timezone).strftime("%H:%M")
    in_sched_pause = _is_channel_scheduled_off(cid, sched, now_hm)
    schedule_paused = bool(
        ctrl.get("running")
        and (
            in_sched_pause
            or cid in (getattr(controller, "_scheduled_paused", None) or ())
        )
    )
    icon, label = state_icon(
        ctrl, stream, in_sched_pause=in_sched_pause,
        schedule_active=_is_scheduled_playback_active(sched, now_hm),
        schedule_paused=schedule_paused,
    )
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
    is_sleeping = bool(ctrl and ctrl.get("paused_idle"))
    is_manually_paused = bool(ctrl and ctrl.get("paused"))
    switching = bool(
        not is_sleeping
        and not is_manually_paused
        and not in_sched_pause
        and cur_mid_int > 0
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
        KV_ROW(UI_LABELS["schedule"], CODE(fmt_schedule(sched, in_sched_pause, now_hm))),
    ]
    _qnext_ctrl = data.get("play_next_queue") or []
    if _qnext_ctrl:
        _qnext_ctrl_str = ", ".join(f"#{x}" for x in _qnext_ctrl[:5]) + (f" (+{len(_qnext_ctrl) - 5})" if len(_qnext_ctrl) > 5 else "")
        rows.append(KV_ROW(UI_LABELS["play_next_queue"], CODE(_qnext_ctrl_str)))
    rows.append(KV_ROW(UI_LABELS["local_url"], CODE(f"{local_base}/hls/{cid}/index.m3u8")))
    if network_base:
        rows.append(KV_ROW(UI_LABELS["network_url"], CODE(f"{network_base}/hls/{cid}/index.m3u8")))

    cover_caption = fmt_name(f"#{cur_mid_int} • {fname}", 64) if cur_mid_int > 0 else fmt_name(fname, 64)
    if cover_ref:
        details_block = DETAILS("🎬 Now Playing Cover", [PHOTO(cover_ref, caption=cover_caption)], is_open=None)
    elif loading_cover:
        details_block = DETAILS(
            "⏳ Loading Video Cover…",
            [P(I("⏳ Fetching cover thumbnail in background…"))],
            is_open=None,
        )
    else:
        details_block = DETAILS(
            "🎬 Now Playing Cover",
            [P(I("🎞 No cover thumbnail available for this track."))],
            is_open=None,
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
    is_sleeping = bool((ctrl or {}).get("paused_idle") and not is_paused)
    is_running = (
        bool(ctrl["running"])
        if (isinstance(ctrl, dict) and "running" in ctrl)
        else bool(is_paused or is_sleeping)
    )
    pms = getattr(controller, "playlist_managers", None)
    _pm_sched = pms.get(cid) if isinstance(pms, dict) else None
    _sched_obj = getattr(_pm_sched, "schedule", None) if _pm_sched else None
    in_sched_off = _is_channel_scheduled_off(cid, _sched_obj)

    btn = ButtonBuilder()
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", f"remote_refresh:{cid}", "header", style=ButtonStyle.PRIMARY)
    btn.data_button(
        f"⏱ {UI_BUTTONS['auto_on']}" if auto else f"⏱ {UI_BUTTONS['auto']}",
        f"remote_auto_off:{cid}" if auto else f"remote_auto_on:{cid}",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )

    btn.data_button(f"⏮ {UI_BUTTONS['previous']}", f"remote_prev:{cid}", style=ButtonStyle.PRIMARY)
    if not is_running:
        start_lbl = UI_BUTTONS["start_now"] if in_sched_off else UI_BUTTONS["start"]
        btn.data_button(f"▶️ {start_lbl}", f"remote_start:{cid}", style=ButtonStyle.SUCCESS)
    elif is_sleeping:
        btn.data_button(f"▶️ {UI_BUTTONS['wake_up']}", f"remote_resume:{cid}", style=ButtonStyle.SUCCESS)
    elif is_paused:
        resume_lbl = UI_BUTTONS["resume_now"] if in_sched_off else UI_BUTTONS["resume"]
        btn.data_button(f"▶️ {resume_lbl}", f"remote_resume:{cid}", style=ButtonStyle.SUCCESS)
    else:
        btn.data_button(f"⏸ {UI_BUTTONS['pause']}", f"remote_pause:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏭ {UI_BUTTONS['next']}", f"remote_next:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏹ {UI_BUTTONS['skip']}", f"remote_skip:{cid}", style=ButtonStyle.PRIMARY)

    btn.new_row()
    btn.data_button(f"⏪ {UI_BUTTONS['seek_back_30']}", f"remote_seek:{cid}:-30", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏱ {UI_BUTTONS['seek']}", f"remote_seek_prompt:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"⏩ {UI_BUTTONS['seek_forward_30']}", f"remote_seek:{cid}:30", style=ButtonStyle.PRIMARY)

    btn.new_row()
    btn.data_button(f"🎯 {UI_BUTTONS['jump_to']}", f"remote_jump:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"📥 {UI_BUTTONS['queue_next']}", f"remote_qnext_pick:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"🖼 {UI_BUTTONS['seek_preview']}", f"remote_seek_preview:{cid}", style=ButtonStyle.PRIMARY)
    _mode_labels = {
        "loop-all": f"🔁 {UI_BUTTONS['mode_loop_all']}",
        "shuffle": f"🔀 {UI_BUTTONS['mode_shuffle']}",
        "loop-one": f"🔂 {UI_BUTTONS['mode_loop_one']}",
        "stop-after-current": f"⏹ {UI_BUTTONS['mode_stop_after']}",
    }
    channel_status = controller.status(cid) or {}
    _cur_mode = (ctrl or {}).get("playback_mode") or channel_status.get("playback_mode") or "loop-all"
    btn.data_button(_mode_labels.get(_cur_mode, f"🔁 {UI_BUTTONS['mode_loop_all']}"), f"remote_mode:{cid}", style=ButtonStyle.PRIMARY)

    _qnext = (ctrl or {}).get("play_next_queue") or channel_status.get("play_next_queue") or []
    if _qnext:
        btn.new_row()
        btn.data_button(f"🧹 {UI_BUTTONS['clear_queue'].format(count=len(_qnext))}", f"remote_clear_qnext:{cid}", style=ButtonStyle.DANGER)

    btn.new_row()
    _sched_btn_lbl = f"⏰ {UI_BUTTONS['schedule']}"
    _cd_ic, _cd_txt, _ = fmt_schedule_countdown(_sched_obj)
    if _cd_txt:
        _sched_btn_lbl = f"⏰ {UI_BUTTONS['schedule']} ({_cd_ic} {_cd_txt})"
    btn.data_button(_sched_btn_lbl, f"remote_sched:{cid}", style=ButtonStyle.PRIMARY)
    btn.new_row()
    if is_running:
        btn.data_button(f"🛑 {UI_BUTTONS['stop']}", f"remote_confirm:stop:{cid}", style=ButtonStyle.DANGER)
    btn.data_button(f"🔁 {UI_BUTTONS['restart']}", f"remote_confirm:restart:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"💥 {UI_BUTTONS['hard_reset']}", f"remote_confirm:reset:{cid}", style=ButtonStyle.DANGER)
    btn.data_button(f"🗑 {UI_BUTTONS['remove']}", f"remote_confirm:remove:{cid}", style=ButtonStyle.DANGER)

    btn.new_row()
    btn.copy_button(
        f"📋 {UI_BUTTONS['copy_channel_id']}",
        cid,
        style=ButtonStyle.PRIMARY,
    )
    current_msg_id = (
        (channel_status.get("player") or {}).get("current_id")
        or (channel_status.get("stream") or {}).get("msg_id")
    )
    if current_msg_id not in (None, "", "—", 0, "0"):
        btn.copy_button(
            f"📋 {UI_BUTTONS['copy_message_id']}",
            current_msg_id,
            style=ButtonStyle.PRIMARY,
        )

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
    if key in confirm_locks or key in schedule_sessions:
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
    _cleanup_all_sessions(key)


def _cleanup_all_sessions(key: tuple[int, int]) -> None:
    _cleanup_jump_session(key)
    _cleanup_seek_session(key)
    _cleanup_schedule_session(key)
    _cleanup_add_channel_session(key)
    _cleanup_remove_confirm_session(key)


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
        "remote_add_channel",
        "remote_add_cancel",
        "remote_remove_list",
        "remote_remove",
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
    _cleanup_schedule_session(key)
    _cleanup_add_channel_session(key)
    _cleanup_remove_confirm_session(key)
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


async def confirm_action(
    client, query: CallbackQuery, action: str, cid: int, timeout: int = 15
) -> bool:
    result  = {"confirmed": False}
    chat_id = query.message.chat.id
    msg_id  = query.message.id
    key     = (chat_id, msg_id)

    confirm_locks.add(key)
    _cleanup_all_sessions(key)
    _invalidate_remote_panel(key)

    btn = ButtonBuilder()
    btn.data_button("✅ Yes, proceed", f"confirm_yes:{action}:{cid}")
    btn.data_button("❌ Cancel",       f"confirm_cancel:{cid}")
    markup = btn.build_menu(2)

    await safe_edit(
        query.message,
        _build_confirm_rich(action, cid, timeout),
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
            if cid in controller.playlist_managers:
                await _edit_channel_page(client, query.message, cid, auto)
            else:
                await _recover_stale_control_panel(key, query.message)
        except Exception:
            pass

    await event_handler(
        client=client,
        query=query,
        pfunc=on_confirm,
        rfunc=on_timeout,
        text=False,
        allow_callback=True,
        timeout=timeout,
        timer_callback=on_timer,
    )

    confirm_locks.discard(key)
    return result["confirmed"]


# ──────────────────────────────────────────
#  Interactive Jump-to Picker & Preview
# ──────────────────────────────────────────

# ──────────────────────────────────────────
#  Command helpers & quick playback commands
# ──────────────────────────────────────────

def _build_channel_picker(
    title: str,
    prompt: str,
    cb_prefix: str,
    cmd_usage: str | None = None,
    origin_tag: str | None = None,
) -> tuple[object, object | None]:
    channels = list(controller.playlist_managers.keys())
    if not channels:
        return MESSAGE(H("📭 No Channels", size=3), P("No channels configured.")), None

    rows = [ROW(CELL(B("Channel"), header=True), CELL(B("Channel ID"), header=True))]
    btn = ButtonBuilder()
    for cid in channels:
        pm = controller.playlist_managers[cid]
        ch_name = getattr(pm, "channel_name", None) or str(cid)
        rows.append(ROW(CELL(ch_name), CELL(CODE(cid))))
        cb_data = f"{cb_prefix}:{cid}:{origin_tag}" if origin_tag else f"{cb_prefix}:{cid}"
        btn.data_button(f"📺 {fmt_name(ch_name, 22)} ({cid})", cb_data, style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", "footer", style=ButtonStyle.DANGER)

    blocks = [H(title, size=3), P(prompt)]
    if cmd_usage:
        blocks.append(PRE(cmd_usage, language="text"))
    blocks.append(TABLE("Configured Channels", rows, bordered=True, striped=True, compact=True))
    return MESSAGE(*blocks), btn.build_menu(1, f_cols=1)


def _restore_picker_origin(return_to: str | None) -> tuple[object, object | None] | None:
    if return_to == "jump_picker":
        return _build_channel_picker(
            "🎯 Jump To",
            "Choose a channel below to jump to a track:",
            "remote_jump",
            cmd_usage="/jump <msg_id>  or  /jump <channel_id> <msg_id>  or  /jump https://t.me/c/1234567890/456",
            origin_tag="picker",
        )
    if return_to == "qnext_picker":
        return _build_channel_picker(
            f"📥 {UI_BUTTONS['queue_next']}",
            UI_MESSAGES["pick_channel_qnext"],
            "remote_qnext_pick",
            cmd_usage="/queuenext <msg_id>  or  /queuenext <channel_id> <msg_id>  or  /queuenext https://t.me/c/1234567890/456",
            origin_tag="picker",
        )
    if return_to == "seek_picker":
        return _build_channel_picker(
            "⏱ Seek Playback",
            "Choose a channel below to seek:",
            "remote_seek_prompt",
            cmd_usage=f"/seek {SEEK_FORMAT_USAGE}  or  /seek <channel_id> <pos>",
            origin_tag="picker",
        )
    if return_to == "seek_preview_picker":
        return _build_channel_picker(
            "🖼 Seek Preview",
            "Choose a channel below to preview a seek frame:",
            "remote_seek_preview",
            cmd_usage=f"/seekpreview {SEEK_FORMAT_USAGE}  or  /seekpreview <channel_id> <pos>",
            origin_tag="picker",
        )
    return None


async def _resolve_target_channel(
    message: Message,
    raw_arg: str | None,
    cmd_usage: str,
    cb_prefix: str | None = None,
):
    channels = list(controller.playlist_managers.keys())
    if not channels:
        await reply_rich(message, MESSAGE(H("📭 No Channels", size=3), P("No channels configured.")))
        return None

    if raw_arg is not None:
        try:
            cid = parse_channel_id_token(raw_arg)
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

    if cb_prefix:
        rich, markup = _build_channel_picker(
            f"📺 {UI_TITLES['select_channel']}",
            UI_MESSAGES["select_channel_multiple"],
            cb_prefix,
            cmd_usage=cmd_usage,
        )
        await reply_rich(message, rich, reply_markup=markup)
        return None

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
    prismplay_streams: list[tuple[str, int]] = []
    now_hm = datetime.now(timezone).strftime("%H:%M")
    for cid in channels:
        st = controller.status(cid)
        in_sched_pause = _is_channel_scheduled_off(cid, st.get("schedule"), now_hm)
        schedule_paused = bool(
            st["controller"].get("running")
            and (
                in_sched_pause
                or cid in (getattr(controller, "_scheduled_paused", None) or ())
            )
        )
        icon, label = state_icon(
            st["controller"], st["stream"], in_sched_pause=in_sched_pause,
            schedule_active=_is_scheduled_playback_active(st.get("schedule"), now_hm),
            schedule_paused=schedule_paused,
        )
        player = st["player"]
        ch_name = fmt_name(st["playlist"].get("channel_name") or str(cid), 24)
        track = f"{player.get('current_index', 0) + 1}/{player.get('playlist_size', 0)}"
        local_url = f"{local_base}/hls/{cid}/index.m3u8"
        if network_base:
            net_url = f"{network_base}/hls/{cid}/index.m3u8"
            url_cell = CELL(CONCAT("🌐 ", CODE(net_url), "\n🏠 ", CODE(local_url)))
            prismplay_streams.append((ch_name, cid))
        else:
            url_cell = CELL(CODE(local_url))
        rows.append(ROW(
            CELL(ch_name),
            CELL(CONCAT(icon, " ", label)),
            CELL(CODE(track)),
            url_cell,
        ))

    sender = getattr(message, "from_user", None) or getattr(message, "sender_chat", None)
    is_owner = CustomFilters.is_owner(sender.id if sender else None)

    dash_rows = [
        KV_ROW("🏠 Local Web UI", CODE(f"{local_base}/")),
        KV_ROW("📺 Local M3U", CODE(f"{local_base}/playlist.m3u")),
    ]
    if network_base:
        dash_rows.append(KV_ROW("🌐 Network (LAN)", URL(f"{network_base}/", f"{network_base}/")))
        dash_rows.append(KV_ROW("📺 IPTV M3U", URL(f"{network_base}/playlist.m3u", f"{network_base}/playlist.m3u")))
        if is_owner:
            dash_rows.append(KV_ROW("🔐 Admin Console", URL(f"{network_base}/admin", f"{network_base}/admin")))
    elif is_owner:
        dash_rows.append(KV_ROW("🔐 Admin Console", CODE(f"{local_base}/admin")))
    if Telegram.OWNER_ID:
        dash_rows.append(KV_ROW("👤 Admin", TEXT_MENTION(str(Telegram.OWNER_ID), Telegram.OWNER_ID)))

    btn = ButtonBuilder()
    if network_base:
        btn.url_button("📡 Open Live UI", f"{network_base}/")
        btn.copy_button(
            f"📋 {UI_BUTTONS['copy_iptv_m3u']}",
            f"{network_base}/playlist.m3u",
        )
        btn.url_button(PRISMPLAY_TEXT["telegram_playlist_button"], f"{network_base}/open/prismplay/playlist")
        for channel_name, cid in prismplay_streams:
            btn.url_button(
                PRISMPLAY_TEXT["telegram_stream_button"].format(channel=fmt_name(channel_name, 18)),
                f"{network_base}/open/prismplay/stream/{cid}",
            )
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

    in_sched_pause = _is_channel_scheduled_off(cid, data.get("schedule"))
    schedule_paused = bool(
        ctrl.get("running")
        and (
            in_sched_pause
            or cid in (getattr(controller, "_scheduled_paused", None) or ())
        )
    )
    state_ic, state_lbl = state_icon(
        ctrl, stream, in_sched_pause=in_sched_pause,
        schedule_active=_is_scheduled_playback_active(data.get("schedule")),
        schedule_paused=schedule_paused,
    )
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
    cid = await _resolve_target_channel(
        message,
        args[1] if len(args) > 1 else None,
        "/pause <channel_id>",
        cb_prefix="remote_pause",
    )
    if cid is None:
        return
    ctrl = controller.status(cid).get("controller") or {}
    if not ctrl.get("running"):
        action_message = UI_MESSAGES["no_active_stream_to_pause"]
        title, icon = "No Change", "ℹ️"
    elif ctrl.get("paused") or ctrl.get("paused_idle"):
        action_message = UI_MESSAGES["channel_already_paused"]
        title, icon = "Already Paused", "⏸"
    else:
        controller.pause(cid)
        action_message = UI_MESSAGES["playback_paused_schedule_unchanged"]
        title, icon = "Stream Paused", "⏸"
    await reply_rich(
        message,
        _build_playback_action_rich(title, icon, cid, action_message),
    )


@new_task
async def resume_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(
        message,
        args[1] if len(args) > 1 else None,
        "/resume <channel_id>",
        cb_prefix="remote_resume",
    )
    if cid is None:
        return
    ctrl = controller.status(cid).get("controller") or {}
    if not ctrl.get("running"):
        action_message = UI_MESSAGES["not_running_use_start"]
        title, icon = "No Change", "ℹ️"
    elif not ctrl.get("paused") and not ctrl.get("paused_idle"):
        action_message = UI_MESSAGES["stream_already_active"]
        title, icon = "Already Active", "▶️"
    else:
        was_sched = _is_channel_scheduled_off(cid)
        controller.resume(cid)
        action_message = (
            UI_MESSAGES["resumed_schedule_override"]
            if was_sched
            else "Live playback resumed"
        )
        title, icon = "Stream Resumed", "▶️"
    await reply_rich(
        message,
        _build_playback_action_rich(title, icon, cid, action_message),
    )


@new_task
async def next_cmd(_, message: Message):
    args = (message.text or "").split()
    cid = await _resolve_target_channel(
        message,
        args[1] if len(args) > 1 else None,
        "/next <channel_id>",
        cb_prefix="remote_next",
    )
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
    cid = await _resolve_target_channel(
        message,
        args[1] if len(args) > 1 else None,
        "/prev <channel_id>",
        cb_prefix="remote_prev",
    )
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
    cid = await _resolve_target_channel(
        message,
        args[1] if len(args) > 1 else None,
        "/skip <channel_id>",
        cb_prefix="remote_skip",
    )
    if cid is None:
        return
    controller.skip(cid)
    await reply_rich(
        message,
        _build_playback_action_rich("Skip Requested", "⏭", cid, "Skipping current video"),
    )


@new_task
async def queuenext_cmd(client, message: Message):
    args = (message.text or "").split()
    if len(args) == 1:
        rich, markup = _restore_picker_origin("qnext_picker")
        return await reply_rich(message, rich, reply_markup=markup)
    if len(args) == 2:
        parsed_link = parse_telegram_post_link(args[1])
        if parsed_link is not None:
            raw_chat, target = parsed_link
            if isinstance(raw_chat, str):
                if client is None or not hasattr(client, "get_chat"):
                    return await reply_rich(
                        message,
                        MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(raw_chat)))),
                    )
                try:
                    chat = await client.get_chat(raw_chat)
                    cid = int(chat.id)
                except Exception:
                    return await reply_rich(
                        message,
                        MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(raw_chat)))),
                    )
            else:
                cid = raw_chat
            if cid not in controller.playlist_managers:
                return await reply_rich(
                    message,
                    MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(cid)))),
                )
        else:
            try:
                maybe_cid = int(args[1])
            except ValueError:
                maybe_cid = None
            if maybe_cid is not None and maybe_cid in controller.playlist_managers:
                btn = ButtonBuilder()
                btn.data_button(f"📥 {UI_BUTTONS['queue_next']}", f"remote_qnext_pick:{maybe_cid}", style=ButtonStyle.PRIMARY)
                return await reply_rich(
                    message,
                    MESSAGE(
                        H(f"ℹ️ {UI_TITLES['missing_msg_id']}", size=3),
                        P(CONCAT("Usage: ", CODE(f"/queuenext {maybe_cid} <msg_id>"), " or pick a track below:")),
                    ),
                    reply_markup=btn.build_menu(1),
                )
            cid = await _resolve_target_channel(message, None, "/queuenext <channel_id> <msg_id>")
            if cid is None:
                return
            try:
                target = int(args[1])
            except ValueError:
                return await reply_rich(
                    message,
                    MESSAGE(H(f"❌ {UI_TITLES['invalid_msg_id']}", size=3), P(CONCAT("Expected an integer, got: ", CODE(args[1])))),
                )
    else:
        cid = await _resolve_target_channel(message, args[1], "/queuenext <channel_id> <msg_id>")
        if cid is None:
            return
        try:
            target = int(args[2])
        except ValueError:
            return await reply_rich(
                message,
                MESSAGE(H(f"❌ {UI_TITLES['invalid_msg_id']}", size=3), P(CONCAT("Expected an integer, got: ", CODE(args[2])))),
            )

    ok = controller.queue_next(cid, target)
    if not ok:
        return await reply_rich(
            message,
            MESSAGE(
                H(f"❌ {UI_TITLES['queue_next_failed']}", size=3),
                P(CONCAT("Message ", CODE(target), " not found in playlist for ", CODE(cid), ".")),
            ),
        )
    return await reply_rich(
        message,
        MESSAGE(
            H(f"✅ {UI_TITLES['queued_next']}", size=3),
            P(CONCAT("Added ", CODE(f"Msg {target}"), " to Play Next Queue for ", CODE(cid), ".")),
        ),
    )


@new_task
async def jump_cmd(client, message: Message):
    args = (message.text or "").split()
    if len(args) == 1:
        rich, markup = _restore_picker_origin("jump_picker")
        return await reply_rich(message, rich, reply_markup=markup)
    if len(args) == 2:
        parsed_link = parse_telegram_post_link(args[1])
        if parsed_link is not None:
            raw_chat, target = parsed_link
            if isinstance(raw_chat, str):
                if client is None or not hasattr(client, "get_chat"):
                    return await reply_rich(
                        message,
                        MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(raw_chat)))),
                    )
                try:
                    chat = await client.get_chat(raw_chat)
                    cid = int(chat.id)
                except Exception:
                    return await reply_rich(
                        message,
                        MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(raw_chat)))),
                    )
            else:
                cid = raw_chat
            if cid not in controller.playlist_managers:
                return await reply_rich(
                    message,
                    MESSAGE(H("❌ Channel Not Found", size=3), P(CONCAT("Unknown channel: ", CODE(cid)))),
                )
        else:
            try:
                maybe_cid = int(args[1])
            except ValueError:
                maybe_cid = None
            if maybe_cid is not None and maybe_cid in controller.playlist_managers:
                btn = ButtonBuilder()
                btn.data_button(f"🎯 {UI_BUTTONS['jump_to']}", f"remote_jump:{maybe_cid}", style=ButtonStyle.PRIMARY)
                return await reply_rich(
                    message,
                    MESSAGE(
                        H(f"ℹ️ {UI_TITLES['missing_msg_id']}", size=3),
                        P(CONCAT("Usage: ", CODE(f"/jump {maybe_cid} <msg_id>"), " or pick a track below:")),
                    ),
                    reply_markup=btn.build_menu(1),
                )
            cid = await _resolve_target_channel(message, None, "/jump <channel_id> <msg_id>")
            if cid is None:
                return
            try:
                target = int(args[1])
            except ValueError:
                return await reply_rich(
                    message,
                    MESSAGE(
                        H("❌ Invalid Message ID", size=2),
                        QUOTE("Message ID must be a number."),
                        FOOTER(FOOTER_TG_STREAM_CONTROL),
                    ),
                )
    elif len(args) == 3:
        cid = await _resolve_target_channel(message, args[1], "/jump <channel_id> <msg_id>")
        if cid is None:
            return
        parsed_link = parse_telegram_post_link(args[2])
        if parsed_link is not None:
            link_chat, target = parsed_link
            if isinstance(link_chat, str) and client is not None and hasattr(client, "get_chat"):
                try:
                    chat = await client.get_chat(link_chat)
                    link_chat = int(chat.id)
                except Exception:
                    pass
            if link_chat != cid:
                return await reply_rich(
                    message,
                    MESSAGE(
                        H("❌ Channel Mismatch", size=2),
                        QUOTE(CONCAT("That link belongs to ", CODE(link_chat), ", not ", CODE(cid), ".")),
                        FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
                    ),
                )
        else:
            try:
                target = int(args[2])
            except ValueError:
                return await reply_rich(
                    message,
                    MESSAGE(
                        H("❌ Invalid Message ID", size=2),
                        QUOTE("Message ID must be a number."),
                        FOOTER(FOOTER_TG_STREAM_CONTROL),
                    ),
                )
    else:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Usage", size=2),
                PRE("/jump <msg_id>  or  /jump <channel_id> <msg_id>  or  /jump https://t.me/c/1234567890/456", language="text"),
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

    if data in ("remote_restart_all", "remote_stop_all"):
        action = "restart" if data == "remote_restart_all" else "stop"
        targets = _dashboard_bulk_targets()[action]
        if not targets:
            message_key = "no_channels_to_stop" if action == "stop" else "no_channels_available"
            await query.answer(UI_MESSAGES[message_key], show_alert=True)
            text, markup = _dashboard_for_key(key)
            return await safe_edit(query.message, text, reply_markup=markup)
        label = UI_BUTTONS["restart_all"] if action == "restart" else UI_BUTTONS["stop_all"]
        btn = ButtonBuilder()
        btn.data_button("✅ Confirm", f"remote_bulk_confirm:{action}", style=ButtonStyle.DANGER)
        btn.data_button(f"❌ {UI_BUTTONS['cancel']}", "remote_bulk_cancel", style=ButtonStyle.PRIMARY)
        rich = MESSAGE(
            H(f"⚠️ Confirm {label}", size=2),
            P(f"This action affects {len(targets)} running channel(s)."),
        )
        await query.answer()
        return await safe_edit(query.message, rich, reply_markup=btn.build_menu(2))

    if data == "remote_bulk_cancel":
        await query.answer("Cancelled.")
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data in ("remote_bulk_confirm:restart", "remote_bulk_confirm:stop"):
        action = data.rsplit(":", 1)[1]
        targets = _dashboard_bulk_targets()[action]
        if not targets:
            await query.answer(UI_MESSAGES["no_channels_available"], show_alert=True)
            text, markup = _dashboard_for_key(key)
            return await safe_edit(query.message, text, reply_markup=markup)
        if action == "restart":
            for target_cid in targets:
                await controller.restart(target_cid)
        else:
            await controller.stop()
        await query.answer(f"✅ {UI_BUTTONS['restart_all'] if action == 'restart' else UI_BUTTONS['stop_all']} completed.")
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if (
        data in ("remote_add_channel", "remote_add_cancel", "remote_remove_list")
        or data.startswith("remote_remove:")
        or data.startswith("remote_confirm:remove:")
    ):
        uid = query.from_user.id if query.from_user else None
        if not CustomFilters.is_owner(uid):
            await query.answer(UI_TOASTS["owner_only"], show_alert=True)
            return

    bulk_action = {
        "remote_start_all": ("start", "no_channels_to_start"),
        "remote_pause_all": ("pause", "no_channels_to_pause"),
        "remote_resume_all": ("resume", "no_channels_to_resume"),
    }.get(data)
    if bulk_action:
        target_type, no_target_message = bulk_action
        if not _dashboard_bulk_targets()[target_type]:
            now_hm = datetime.now(timezone).strftime("%H:%M")
            has_sched_off = any(
                _is_channel_scheduled_off(ch_id, getattr(pm, "schedule", None), now_hm)
                for ch_id, pm in controller.playlist_managers.items()
            )
            if not controller.playlist_managers:
                message = UI_MESSAGES["no_channels_available"]
            elif target_type in ("start", "resume", "restart") and has_sched_off:
                message = UI_MESSAGES["blocked_by_schedule"]
            elif no_target_message is None:
                message = UI_MESSAGES["no_channels_available"]
            else:
                message = UI_MESSAGES[no_target_message]
            await query.answer(message, show_alert=True)
            text, markup = _dashboard_for_key(key)
            return await safe_edit(query.message, text, reply_markup=markup)

    if data.startswith("remote_start:"):
        cid = int(data.split(":")[1])
        ctrl = (getattr(controller, "states", None) or {}).get(cid) or {}
        if ctrl.get("running"):
            message = UI_MESSAGES["stream_already_active"]
            show_alert = False
        else:
            was_sched = _is_channel_scheduled_off(cid)
            await controller.start(cid)
            message = (
                UI_MESSAGES["started_schedule_override"]
                if was_sched
                else "▶️ Stream started."
            )
            show_alert = False
        await query.answer(message, show_alert=show_alert)
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    if data.startswith("remote_pause:"):
        cid = int(data.split(":")[1])
        ctrl = controller.states.get(cid) or {}
        if not ctrl.get("running"):
            message = UI_MESSAGES["no_active_stream_to_pause"]
            show_alert = True
        elif ctrl.get("paused") or ctrl.get("paused_idle"):
            message = UI_MESSAGES["channel_already_paused"]
            show_alert = True
        else:
            controller.pause(cid)
            message = UI_MESSAGES["playback_paused_schedule_unchanged"]
            show_alert = False
        await query.answer(message, show_alert=show_alert)
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    if data.startswith("remote_resume:"):
        cid = int(data.split(":")[1])
        ctrl = (getattr(controller, "states", None) or {}).get(cid) or {}
        if ctrl and not ctrl.get("running"):
            message = UI_MESSAGES["not_running_use_start"]
            show_alert = True
        elif ctrl and not ctrl.get("paused") and not ctrl.get("paused_idle"):
            message = UI_MESSAGES["stream_already_active"]
            show_alert = False
        else:
            was_sched = _is_channel_scheduled_off(cid)
            controller.resume(cid)
            message = (
                UI_MESSAGES["resumed_schedule_override"]
                if was_sched
                else "▶️ Playback resumed."
            )
            show_alert = False
        await query.answer(message, show_alert=show_alert)
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    await query.answer()

    # ── close ──────────────────────────────
    if data == "remote_close":
        _cleanup_message(chat_id, msg_id)
        await delete_message(query.message)
        return

    # ── dashboard ──────────────────────────
    if data == "remote_dashboard":
        _cancel_message_auto_refresh(key)
        _cleanup_all_sessions(key)
        _invalidate_remote_panel(key)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_add_channel":
        _cancel_message_auto_refresh(key)
        _cleanup_all_sessions(key)
        _invalidate_remote_panel(key)

        async def _restore_dashboard():
            text, markup = _dashboard_for_key(key)
            await safe_edit(query.message, text, reply_markup=markup)

        return await handle_add_channel_prompt(
            client,
            query,
            back_cb="remote_add_cancel",
            add_again_cb="remote_add_channel",
            close_cb="remote_close",
            restore_fn=_restore_dashboard,
        )

    if data == "remote_add_cancel":
        _cleanup_add_channel_session(key)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    if data == "remote_remove_list" or data == "remote_remove:refresh":
        _cancel_message_auto_refresh(key)
        _cleanup_all_sessions(key)
        _invalidate_remote_panel(key)
        markup = _build_remove_list_keyboard(prefix="remote_remove", back_cb="remote_dashboard")
        return await safe_edit(query.message, _build_remove_list_rich(), reply_markup=markup)

    if data == "remote_remove:close":
        _cleanup_message(chat_id, msg_id)
        await delete_message(query.message)
        return

    if data.startswith("remote_remove:ask:"):
        try:
            target_cid = int(data.split(":", 2)[2])
        except ValueError:
            return
        if target_cid not in controller.playlist_managers:
            markup = _build_remove_list_keyboard(prefix="remote_remove", back_cb="remote_dashboard")
            return await safe_edit(query.message, _build_remove_list_rich(), reply_markup=markup)

        async def _on_remove_timeout():
            markup = _build_remove_list_keyboard(prefix="remote_remove", back_cb="remote_dashboard")
            await safe_edit(query.message, _build_remove_list_rich(), reply_markup=markup)

        confirm_markup = _build_remove_confirm_keyboard(target_cid, prefix="remote_remove")
        _schedule_remove_confirm_timeout(
            key,
            _on_remove_timeout,
            message=query.message,
            cid=target_cid,
            markup=confirm_markup,
        )
        return await safe_edit(
            query.message,
            _build_remove_confirm_rich(target_cid),
            reply_markup=confirm_markup,
        )

    if data.startswith("remote_remove:yes:"):
        _cleanup_remove_confirm_session(key)
        try:
            target_cid = int(data.split(":", 2)[2])
        except ValueError:
            return
        await controller.remove_channel(target_cid)
        btn = ButtonBuilder()
        if controller.playlist_managers:
            btn.data_button(f"⬅️ {UI_BUTTONS['channels']}", "remote_remove:refresh", style=ButtonStyle.PRIMARY)
        btn.data_button(f"🏠 {UI_BUTTONS['dashboard']}", "remote_dashboard", style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", "footer", style=ButtonStyle.DANGER)
        return await safe_edit(
            query.message,
            _build_removed_rich(target_cid),
            reply_markup=btn.build_menu(2, f_cols=1),
        )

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
        _cleanup_all_sessions(key)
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
        for cid in _dashboard_bulk_targets()["restart"]:
            await controller.restart(cid)
        text, markup = _dashboard_for_key(key)
        return await safe_edit(query.message, text, reply_markup=markup)

    # ── open channel page ───────────────────
    if data.startswith("remote_open:"):
        _cancel_message_auto_refresh(key)
        _cleanup_all_sessions(key)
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
    if data.startswith("remote_stop:"):
        cid = int(data.split(":")[1])
        await controller.stop(cid)

    elif data.startswith("remote_next:"):
        cid = int(data.split(":")[1])
        controller.next_video(cid)

    elif data.startswith("remote_prev:"):
        cid = int(data.split(":")[1])
        controller.previous_video(cid)

    elif data.startswith("remote_skip:"):
        cid = int(data.split(":")[1])
        controller.skip(cid)

    elif data.startswith("remote_mode:"):
        cid = int(data.split(":")[1])
        order = ("loop-all", "shuffle", "loop-one", "stop-after-current")
        cur_m = (controller.status(cid) or {}).get("playback_mode") or "loop-all"
        nxt_m = order[(order.index(cur_m) + 1) % len(order)] if cur_m in order else "shuffle"
        controller.set_playback_mode(cid, nxt_m)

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
        parts = data.split(":")
        cid = int(parts[1])
        return_to = "seek_picker" if len(parts) > 2 and parts[2] == "picker" else None
        return await handle_seek_prompt(client, query, cid, return_to=return_to)

    elif data.startswith("remote_seek_cancel:"):
        cid = int(data.split(":")[1])
        sess = _cleanup_seek_session(key)
        restored = _restore_picker_origin(sess.get("return_to") if sess else None)
        if restored is not None:
            return await safe_edit(query.message, restored[0], reply_markup=restored[1])
        if sess and sess.get("was_auto") and cid in controller.playlist_managers:
            _start_message_auto_refresh(
                remote_intervals, key, auto_update_remote, client, chat_id, msg_id, cid
            )
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    elif data.startswith("remote_seek_preview:"):
        parts = data.split(":")
        cid = int(parts[1])
        return_to = "seek_preview_picker" if len(parts) > 2 and parts[2] == "picker" else None
        return await handle_seek_preview_prompt(client, query, cid, return_to=return_to)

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
        restored = _restore_picker_origin(sess.get("return_to") if sess else None)
        if restored is not None:
            return await safe_edit(query.message, restored[0], reply_markup=restored[1])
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

        confirmed = await confirm_action(
            client,
            query,
            action,
            cid,
            timeout=REMOVE_CHANNEL_TIMEOUT if action == "remove" else 15,
        )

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

        if action == "stop":
            await controller.stop(cid)
        elif action == "restart":
            await controller.restart(cid)
        elif action == "reset":
            await controller.reset(cid)
        elif action == "remove":
            await controller.remove_channel(cid)
            text, markup = _dashboard_for_key(key)
            return await safe_edit(query.message, text, reply_markup=markup)

    elif data.startswith("remote_qnext_pick:"):
        cid = int(data.split(":")[1])
        return await handle_jump(client, query, cid, return_to="qnext_picker")

    # ── jump-to picker & preview ────────────
    elif data.startswith("remote_jump:"):
        parts = data.split(":")
        cid = int(parts[1])
        return_to = "jump_picker" if len(parts) > 2 and parts[2] == "picker" else None
        return await handle_jump(client, query, cid, return_to=return_to)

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

    elif data.startswith("remote_jump_qnext:"):
        if key in confirm_locks:
            return
        parts = data.split(":")
        cid = int(parts[1])
        target_id = int(parts[2])
        ok = controller.queue_next(cid, target_id)
        try:
            await query.answer(
                f"📥 Queued Msg {target_id} next" if ok else f"❌ Msg {target_id} not in playlist",
                show_alert=False,
            )
        except Exception:
            pass
        return await handle_jump_cancel(client, query, cid)

    elif data.startswith("remote_jump_cancel:"):
        cid = int(data.split(":")[1])
        return await handle_jump_cancel(client, query, cid)

    elif data.startswith("remote_jump_noop:"):
        return

    elif data.startswith("remote_clear_qnext:"):
        if key in confirm_locks:
            return
        cid = int(data.split(":")[1])
        if await confirm_action(client, query, "clear_queue", cid):
            cleared = controller.clear_play_next_queue(cid)
            try:
                await query.answer(f"🧹 Cleared {cleared} queued track(s)" if cleared else "Queue already empty", show_alert=False)
            except Exception:
                pass
        auto = _interval_enabled(remote_intervals, key)
        return await _edit_channel_page(client, query.message, cid, auto)

    elif data.startswith("remote_sched:"):
        cid = int(data.split(":")[1])
        _cancel_message_auto_refresh(key)
        _cleanup_schedule_session(key)
        rich, markup = _build_schedule_panel(cid)
        return await safe_edit(query.message, rich, reply_markup=markup)

    elif data.startswith("remote_sched_master:"):
        cid = int(data.split(":")[1])
        pm = controller.playlist_managers.get(cid)
        if not pm:
            return await query.answer(UI_TOASTS["channel_not_found"], show_alert=True)
        sched = dict(getattr(pm, "schedule", None) or {})
        slots = StreamController._schedule_slots(sched)
        new_en = not bool(sched.get("enabled"))
        controller.set_schedule(cid, new_en, sched.get("start_at", ""), sched.get("pause_at", ""), slots=slots)
        await controller.apply_schedule_update(cid)
        rich, markup = _build_schedule_panel(cid)
        return await safe_edit(query.message, rich, reply_markup=markup)

    elif data.startswith("remote_sched_clear:"):
        cid = int(data.split(":")[1])
        controller.set_schedule(cid, False, "", "", slots=[])
        await controller.apply_schedule_update(cid)
        rich, markup = _build_schedule_panel(cid)
        return await safe_edit(query.message, rich, reply_markup=markup)

    elif data.startswith("remote_sched_slot_toggle:"):
        _, raw_cid, raw_idx = data.split(":")
        cid, idx = int(raw_cid), int(raw_idx)
        pm = controller.playlist_managers.get(cid)
        if not pm:
            return await query.answer(UI_TOASTS["channel_not_found"], show_alert=True)
        sched = dict(getattr(pm, "schedule", None) or {})
        slots = [dict(s) for s in StreamController._schedule_slots(sched)]
        if 0 <= idx < len(slots):
            slots[idx]["enabled"] = (slots[idx].get("enabled") is False)
            controller.set_schedule(cid, bool(sched.get("enabled")), slots=slots)
            await controller.apply_schedule_update(cid)
        rich, markup = _build_schedule_panel(cid)
        return await safe_edit(query.message, rich, reply_markup=markup)

    elif data.startswith("remote_sched_slot_del:"):
        _, raw_cid, raw_idx = data.split(":")
        cid, idx = int(raw_cid), int(raw_idx)
        pm = controller.playlist_managers.get(cid)
        if not pm:
            return await query.answer(UI_TOASTS["channel_not_found"], show_alert=True)
        sched = dict(getattr(pm, "schedule", None) or {})
        slots = [dict(s) for s in StreamController._schedule_slots(sched)]
        if 0 <= idx < len(slots):
            slots.pop(idx)
            new_en = bool(sched.get("enabled")) and bool(slots)
            controller.set_schedule(cid, new_en, slots=slots)
            await controller.apply_schedule_update(cid)
        rich, markup = _build_schedule_panel(cid)
        return await safe_edit(query.message, rich, reply_markup=markup)

    elif data.startswith("remote_sched_add:"):
        cid = int(data.split(":")[1])
        return await handle_schedule_add_prompt(client, query, cid)

    else:
        return

    # ── default: refresh channel page ───────
    auto = _interval_enabled(remote_intervals, key)
    await _edit_channel_page(client, query.message, cid, auto)



def _parse_schedule_slot_spec(raw: str) -> tuple[str, str] | None:
    """Parse 'HH:MM-HH:MM' or 'HH:MM HH:MM' into ('HH:MM', 'HH:MM')."""
    txt = str(raw or "").strip()
    m = re.match(r"^(\d{1,2}:\d{2})\s*(?:-|–|to|\s+)\s*(\d{1,2}:\d{2})$", txt, re.IGNORECASE)
    if not m:
        return None
    out = []
    for part in (m.group(1), m.group(2)):
        hh, mm = part.split(":")
        h_i, m_i = int(hh), int(mm)
        if not (0 <= h_i <= 23 and 0 <= m_i <= 59):
            return None
        out.append(f"{h_i:02d}:{m_i:02d}")
    return out[0], out[1]


def _cleanup_schedule_session(key: tuple[int, int]) -> dict | None:
    sess = schedule_sessions.pop(key, None)
    if not sess:
        return None
    task = sess.get("timeout_task")
    if task and not task.done():
        task.cancel()
    client = sess.get("client")
    handler = sess.get("handler")
    group = sess.get("group")
    if client is not None and handler is not None and group is not None:
        try:
            client.remove_handler(handler, group=group)
        except Exception:
            pass
    return sess


def _build_schedule_panel(cid: int) -> tuple[object, object]:
    pm = controller.playlist_managers.get(cid)
    ch_name = getattr(pm, "channel_name", None) or str(cid)
    sched = dict(getattr(pm, "schedule", None) or {"enabled": False, "start_at": "", "pause_at": "", "slots": []})
    now_dt = datetime.now(timezone)
    now_hm = now_dt.strftime("%H:%M")
    in_pause = StreamController._is_in_scheduled_pause(sched, now_hm)
    slots = StreamController._schedule_slots(sched)
    _, _, next_cd = fmt_schedule_countdown(sched, now_dt)

    rows = [
        KV_ROW(UI_LABELS["channel_id"], CODE(cid)),
        KV_ROW(UI_LABELS["schedule"], CODE(fmt_schedule(sched, in_pause, now_hm))),
    ]
    if next_cd:
        rows.append(KV_ROW("Next Timer", CODE(f"⏳ {next_cd}")))
    if slots:
        for idx, s in enumerate(slots[:8], start=1):
            st_ic = "⏸" if s.get("enabled") is False else "✅"
            rows.append(KV_ROW(f"Slot #{idx}", CODE(f"{st_ic} {s.get('start_at') or '—'} – {s.get('pause_at') or '—'}")))
    else:
        rows.append(KV_ROW("Slots", I("No schedule slots configured.")))

    btn = ButtonBuilder()
    master_on = bool(sched.get("enabled"))
    btn.data_button(
        "✅ Master: ON" if master_on else "⭕ Master: OFF",
        f"remote_sched_master:{cid}",
        style=ButtonStyle.SUCCESS if master_on else ButtonStyle.PRIMARY,
    )
    btn.data_button("➕ Add Slot", f"remote_sched_add:{cid}", style=ButtonStyle.PRIMARY)
    if slots:
        btn.data_button("🧹 Clear All", f"remote_sched_clear:{cid}", style=ButtonStyle.DANGER)

    for idx, s in enumerate(slots[:6]):
        btn.new_row()
        st_ic = "⏸" if s.get("enabled") is False else "✅"
        label = f"{st_ic} #{idx + 1} {s.get('start_at') or '—'}–{s.get('pause_at') or '—'}"
        btn.data_button(label, f"remote_sched_slot_toggle:{cid}:{idx}", style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ #{idx + 1}", f"remote_sched_slot_del:{cid}:{idx}", style=ButtonStyle.DANGER)

    btn.data_button(f"◀️ {UI_BUTTONS['back']}", f"remote_open:{cid}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", "footer", style=ButtonStyle.DANGER)

    rich = MESSAGE(
        H(f"⏰ {ch_name} — Schedule", size=2),
        TABLE("Daily Schedule", rows, bordered=True, striped=True, compact=True),
        FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
    )
    return rich, btn.build_menu(3)


async def handle_schedule_add_prompt(client, query: CallbackQuery, cid: int):
    key = (query.message.chat.id, query.message.id)
    _cleanup_schedule_session(key)
    user_id = query.from_user.id if query.from_user else None

    def _prompt_msg(remaining: int):
        return MESSAGE(
            H("⏰ Add Schedule Slot", size=2),
            P(CONCAT("Send ", CODE("Start-Pause"), " in 24h format (IST), e.g. ", CODE("09:00-23:00"), " or ", CODE("18:00 22:30"), ".")),
            FOOTER(FOOTER_CHANNEL_TIMEOUT_REMOTE.format(cid=cid, remaining=remaining)),
        )

    btn = ButtonBuilder()
    btn.data_button(f"✖ {UI_BUTTONS['cancel']}", f"remote_sched:{cid}", style=ButtonStyle.DANGER)
    markup = btn.build_menu(1)
    await safe_edit(query.message, _prompt_msg(60), reply_markup=markup)

    async def _on_reply(_c, msg: Message):
        parsed = _parse_schedule_slot_spec(msg.text or "")
        try:
            await msg.delete()
        except Exception:
            pass
        if not parsed:
            return
        _cleanup_schedule_session(key)
        pm = controller.playlist_managers.get(cid)
        if pm:
            sched = dict(getattr(pm, "schedule", None) or {})
            slots = [dict(s) for s in StreamController._schedule_slots(sched)]
            slots.append({"enabled": True, "start_at": parsed[0], "pause_at": parsed[1]})
            controller.set_schedule(cid, True, slots=slots)
            await controller.apply_schedule_update(cid)
        rich, panel_markup = _build_schedule_panel(cid)
        await safe_edit(query.message, rich, reply_markup=panel_markup)

    grp = abs(hash((key, "sched"))) % 10000 + 200
    flt = filters.chat(query.message.chat.id) & filters.text
    if user_id:
        flt &= filters.user(user_id)
    handler = MessageHandler(_on_reply, flt)
    client.add_handler(handler, group=grp)

    async def _expire():
        try:
            for rem in range(55, 0, -5):
                await asyncio.sleep(5)
                if key not in schedule_sessions:
                    return
                await safe_edit(query.message, _prompt_msg(rem), reply_markup=markup)
            await asyncio.sleep(5)
            if _cleanup_schedule_session(key):
                rich, panel_markup = _build_schedule_panel(cid)
                await safe_edit(query.message, rich, reply_markup=panel_markup)
        except asyncio.CancelledError:
            pass

    schedule_sessions[key] = {
        "cid": cid,
        "client": client,
        "handler": handler,
        "group": grp,
        "timeout_task": asyncio.create_task(_expire()),
    }


@new_task
async def schedule_cmd(_, message: Message):
    parts = (message.text or "").split(maxsplit=2)
    channels = list(controller.playlist_managers.keys())
    if not channels:
        return await reply_rich(message, MESSAGE(H("⏰ Schedule", size=2), P(I(UI_MESSAGES["no_channels_available"]))))

    cid = None
    arg = ""
    if len(parts) == 1:
        if len(channels) == 1:
            cid = channels[0]
        else:
            rich, markup = _build_channel_picker(
                "⏰ Channel Schedule",
                "Choose a channel to manage its schedule:",
                "remote_sched",
                cmd_usage="/schedule <channel_id> [on|off|clear|HH:MM-HH:MM]",
            )
            return await reply_rich(message, rich, reply_markup=markup)
    elif len(parts) >= 2:
        p1 = parts[1].strip()
        if p1.lstrip("-").isdigit() and int(p1) in controller.playlist_managers:
            cid = int(p1)
            arg = parts[2].strip() if len(parts) > 2 else ""
        else:
            cid = await _resolve_target_channel(message, None, "/schedule <channel_id> [on|off|clear|HH:MM-HH:MM]")
            if cid is None:
                return
            arg = " ".join(parts[1:]).strip()

    if cid not in controller.playlist_managers:
        return await reply_rich(message, MESSAGE(H("⏰ Schedule", size=2), P(I(UI_TOASTS["channel_not_found"]))))

    pm = controller.playlist_managers[cid]
    sched = dict(getattr(pm, "schedule", None) or {})
    slots = [dict(s) for s in StreamController._schedule_slots(sched)]

    low = arg.lower()
    if low in ("on", "enable", "enabled"):
        controller.set_schedule(cid, True, slots=slots)
        await controller.apply_schedule_update(cid)
    elif low in ("off", "disable", "disabled"):
        controller.set_schedule(cid, False, slots=slots)
        await controller.apply_schedule_update(cid)
    elif low == "clear":
        controller.set_schedule(cid, False, "", "", slots=[])
        await controller.apply_schedule_update(cid)
    elif arg:
        parsed = _parse_schedule_slot_spec(arg)
        if not parsed:
            return await reply_rich(
                message,
                MESSAGE(H("⏰ Invalid Schedule", size=2), P(CONCAT("Use ", CODE("/schedule [cid] HH:MM-HH:MM"), " or ", CODE("on|off|clear"), "."))),
            )
        slots.append({"enabled": True, "start_at": parsed[0], "pause_at": parsed[1]})
        controller.set_schedule(cid, True, slots=slots)
        await controller.apply_schedule_update(cid)

    rich, markup = _build_schedule_panel(cid)
    await reply_rich(message, rich, reply_markup=markup)
