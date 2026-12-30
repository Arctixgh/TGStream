"""Seek commands, interactive seek prompt, and seek-preview handlers."""

import asyncio
from time import monotonic

from pyrogram import filters
from pyrogram.enums import ButtonStyle
from pyrogram.handlers import MessageHandler
from pyrogram.types import CallbackQuery, Message

from tgstream.content import (
    ALERT_TITLES,
    FOOTER_CHANNEL_CONTROL,
    FOOTER_CHANNEL_MSG_REMOTE,
    FOOTER_CHANNEL_TIMEOUT_REMOTE,
    FOOTER_TG_STREAM_CONTROL,
    SEEK_FORMAT_HINT,
    SEEK_FORMAT_USAGE,
    UI_BUTTONS,
    UI_LABELS,
    UI_MESSAGES,
    UI_TITLES,
)
from tgstream.handlers.status_formatters import fmt_name
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import clamp_seek_seconds, format_seek_ts, new_task, parse_seek_spec
from tgstream.utils.rich_styles import (
    B,
    CODE,
    CONCAT,
    FOOTER,
    H,
    KV_ROW,
    MESSAGE,
    PHOTO,
    PRE,
    QUOTE,
    TABLE,
)

SEEK_TIMEOUT = 60


def _st():
    from tgstream.handlers import status
    return status


@new_task
async def seek_cmd(_, message: Message):
    st_mod = _st()
    controller = st_mod.controller

    args = (message.text or "").split()
    if len(args) == 1:
        rich, markup = st_mod._restore_picker_origin("seek_picker")
        return await st_mod.reply_rich(message, rich, reply_markup=markup)
    if len(args) == 2:
        try:
            maybe_cid = int(args[1])
        except ValueError:
            maybe_cid = None
        if maybe_cid is not None and maybe_cid in controller.playlist_managers:
            btn = ButtonBuilder()
            btn.data_button(f"⏱ {UI_BUTTONS['seek']}", f"remote_seek_prompt:{maybe_cid}", style=ButtonStyle.PRIMARY)
            return await st_mod.reply_rich(
                message,
                MESSAGE(
                    H(f"ℹ️ {UI_TITLES['missing_seek_pos']}", size=3),
                    P(CONCAT("Usage: ", CODE(f"/seek {maybe_cid} {SEEK_FORMAT_USAGE}"), " or use the button below:")),
                ),
                reply_markup=btn.build_menu(1),
            )
        cid = await st_mod._resolve_target_channel(message, None, f"/seek <channel_id> {SEEK_FORMAT_USAGE}")
        raw_pos = args[1]
    elif len(args) == 3:
        cid = await st_mod._resolve_target_channel(message, args[1], f"/seek <channel_id> {SEEK_FORMAT_USAGE}")
        raw_pos = args[2]
    else:
        return await st_mod.reply_rich(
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
        active_msg_id = st_mod._status_channel_msg_id(stream, player)
        probe_client, probe_worker = _pick_preview_client()
        if active_msg_id > 0 and probe_client is not None:
            try:
                probed = await st_mod.probe_video_metadata(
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
        return await st_mod.reply_rich(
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
    await st_mod.reply_rich(
        message,
        st_mod._build_playback_action_rich(
            ALERT_TITLES["stream_seeked"],
            "⏩",
            cid,
            f"{UI_MESSAGES['seeking_playback']} to {label}",
        ),
    )


def _pick_preview_client(fallback_client=None):
    ClientManager = _st().ClientManager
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
    pm = _st().controller.playlist_managers.get(cid)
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
    pm = _st().controller.playlist_managers.get(cid)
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
    st_mod = _st()
    try:
        preview_path = await st_mod.extract_seek_preview(
            client=preview_client,
            cid=cid,
            msg_id=active_msg_id,
            seek_seconds=target_sec,
            client_index=worker_index,
        )
        st_mod.schedule_log_alert(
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
        st_mod.schedule_log_alert(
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
        st_mod.schedule_log_alert(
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
    pm = _st().controller.playlist_managers.get(cid)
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
    btn.new_row()
    btn.copy_button(f"📋 {UI_BUTTONS['copy_channel_id']}", cid, style=ButtonStyle.PRIMARY)
    btn.copy_button(f"📋 {UI_BUTTONS['copy_message_id']}", msg_id, style=ButtonStyle.PRIMARY)
    return rich, btn.build_menu(b_cols=2, f_cols=1)


@new_task
async def seekpreview_cmd(client, message: Message):
    st_mod = _st()
    controller = st_mod.controller

    args = (message.text or "").split()
    usage = f"/seekpreview <channel_id> {SEEK_FORMAT_USAGE}"
    if len(args) == 1:
        rich, markup = st_mod._restore_picker_origin("seek_preview_picker")
        return await st_mod.reply_rich(message, rich, reply_markup=markup)
    if len(args) == 2:
        try:
            maybe_cid = int(args[1])
        except ValueError:
            maybe_cid = None
        if maybe_cid is not None and maybe_cid in controller.playlist_managers:
            btn = ButtonBuilder()
            btn.data_button(f"🖼 {UI_BUTTONS['seek_preview']}", f"remote_seek_preview:{maybe_cid}", style=ButtonStyle.PRIMARY)
            return await st_mod.reply_rich(
                message,
                MESSAGE(
                    H(f"ℹ️ {UI_TITLES['missing_seek_pos']}", size=3),
                    P(CONCAT("Usage: ", CODE(f"/seekpreview {maybe_cid} {SEEK_FORMAT_USAGE}"), " or use the button below:")),
                ),
                reply_markup=btn.build_menu(1),
            )
        cid = await st_mod._resolve_target_channel(message, None, usage)
        raw_pos = args[1]
    elif len(args) == 3:
        cid = await st_mod._resolve_target_channel(message, args[1], usage)
        raw_pos = args[2]
    else:
        return await st_mod.reply_rich(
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
    active_msg_id = st_mod._status_channel_msg_id(stream, player)
    if active_msg_id <= 0:
        return await st_mod.reply_rich(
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
                probed = await st_mod.probe_video_metadata(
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
        return await st_mod.reply_rich(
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
    status_msg = await st_mod.reply_rich(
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
        return await st_mod.safe_edit(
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
        return await st_mod.safe_edit(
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
    await st_mod.safe_edit(status_msg, rich, reply_markup=markup)


def _cleanup_seek_session(key: tuple[int, int]) -> dict | None:
    sess = _st().seek_sessions.pop(key, None)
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
    st_mod = _st()
    controller = st_mod.controller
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
            btn.data_button(st_mod._fmt_pct_btn(pct, sec), f"remote_seek_abs:{cid}:{sec}", style=ButtonStyle.PRIMARY)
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
    st_mod = _st()
    controller = st_mod.controller
    st = controller.status(cid)
    pb = st.get("playback") or {}
    stream = st.get("stream") or {}
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)

    if target_msg_id is not None:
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
            btn.data_button(st_mod._fmt_pct_btn(pct, sec), f"remote_seek_preview_at:{cid}:{sec}", style=ButtonStyle.PRIMARY)
    if jump_page is not None and target_msg_id is not None:
        btn.data_button("⬅️ Back", f"remote_jump_sel:{cid}:{target_msg_id}:{jump_page}", "footer", style=ButtonStyle.DANGER)
    else:
        btn.data_button("⬅️ Control", f"remote_seek_preview_cancel:{cid}", "footer", style=ButtonStyle.DANGER)
    return rich, btn.build_menu(b_cols=2, f_cols=1)


async def _seek_watcher(key: tuple[int, int]) -> None:
    st_mod = _st()
    controller = st_mod.controller
    try:
        while True:
            await asyncio.sleep(1.0)
            sess = st_mod.seek_sessions.get(key)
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
                if st_mod.seek_sessions.get(key) is not sess or sess.get("version", 0) != snap_ver or sess.get("loading"):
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
                    await st_mod.safe_edit(sess["message"], rich, reply_markup=markup)
                except Exception:
                    pass
                sess["last_tick"] = monotonic()

        expired = _cleanup_seek_session(key)
        if not expired:
            return
        cid = expired["cid"]
        chat_id, msg_id = key
        async with expired["edit_lock"]:
            restored = st_mod._restore_picker_origin(expired.get("return_to"))
            if restored is not None:
                await st_mod.safe_edit(expired["message"], restored[0], reply_markup=restored[1])
            elif cid in controller.playlist_managers:
                if expired.get("was_auto"):
                    st_mod._start_message_auto_refresh(
                        st_mod.remote_intervals,
                        key,
                        st_mod.auto_update_remote,
                        expired["client"],
                        chat_id,
                        msg_id,
                        cid,
                    )
                await st_mod._edit_channel_page(
                    expired["client"],
                    expired["message"],
                    cid,
                    st_mod._interval_enabled(st_mod.remote_intervals, key),
                )
            else:
                await st_mod._recover_stale_control_panel(key, expired["message"])
    except asyncio.CancelledError:
        return
    except Exception:
        _cleanup_seek_session(key)


async def handle_seek_prompt(client, query: CallbackQuery, cid: int, return_to: str | None = None):
    st_mod = _st()
    controller = st_mod.controller
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    st_mod._invalidate_remote_panel(key)
    st_mod._cleanup_jump_session(key)
    prev = _cleanup_seek_session(key)
    was_auto = prev["was_auto"] if prev else st_mod._interval_enabled(st_mod.remote_intervals, key)
    if st_mod._interval_enabled(st_mod.remote_intervals, key):
        st_mod._cancel_interval(st_mod.remote_intervals, key)

    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_seek(c, msg: Message):
        active = st_mod.seek_sessions.get(key)
        if not active:
            return
        if cid not in controller.playlist_managers:
            await st_mod._recover_stale_control_panel(key, active["message"])
            await st_mod.delete_message(msg)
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
            err_msg = await st_mod.reply_rich(
                msg,
                MESSAGE(
                    H("❌ Invalid Seek Timestamp", size=3),
                    QUOTE(str(exc)),
                ),
            )
            if err_msg is not None:
                asyncio.create_task(st_mod.auto_delete_message(err_msg, stime=5))
            await st_mod.delete_message(msg)
            msg.stop_propagation()
            return

        _cleanup_seek_session(key)
        controller.seek(cid, seconds=target_sec)
        await st_mod.delete_message(msg)
        async with active["edit_lock"]:
            if active.get("was_auto") and cid in controller.playlist_managers:
                st_mod._start_message_auto_refresh(
                    st_mod.remote_intervals, key, st_mod.auto_update_remote, c, chat_id, msg_id, cid
                )
            auto = st_mod._interval_enabled(st_mod.remote_intervals, key)
            await st_mod._edit_channel_page(c, active["message"], cid, auto)
        msg.stop_propagation()

    async def seek_filter(_, __, event):
        if not st_mod.seek_sessions.get(key):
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
        "return_to": return_to,
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "edit_lock": asyncio.Lock(),
        "expires_at": monotonic() + SEEK_TIMEOUT,
        "last_tick": monotonic(),
        "timeout_task": None,
    }
    st_mod.seek_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_seek_prompt(cid, SEEK_TIMEOUT)
        await st_mod.safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()

    sess["timeout_task"] = asyncio.create_task(_seek_watcher(key))


async def _execute_seek_preview(client, message: Message, key: tuple[int, int], cid: int, target_sec: float):
    st_mod = _st()
    controller = st_mod.controller
    if cid not in controller.playlist_managers:
        await st_mod._recover_stale_control_panel(key, message)
        return

    st = controller.status(cid)
    pb = st.get("playback") or {}
    stream = st.get("stream") or {}
    player = st.get("player") or {}
    sess = st_mod.seek_sessions.get(key)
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
        active_msg_id = st_mod._status_channel_msg_id(stream, player)
        file_name = stream.get("file_name") or f"video_{cid}_{active_msg_id}.mp4"

    if active_msg_id <= 0:
        async with lock:
            btn = ButtonBuilder()
            btn.data_button("⬅️ Control", f"remote_seek_preview_cancel:{cid}", style=ButtonStyle.DANGER)
            await st_mod.safe_edit(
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
        if sess and (st_mod.seek_sessions.get(key) is not sess or sess.get("version") != my_ver):
            return
        await st_mod.safe_edit(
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
        if sess and (st_mod.seek_sessions.get(key) is not sess or sess.get("version") != my_ver):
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
            await st_mod.safe_edit(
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
        edited_msg = await st_mod.safe_edit(message, rich, reply_markup=markup)
        if sess:
            uploaded_fid = st_mod._extract_uploaded_photo_file_id(edited_msg)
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
    return_to: str | None = None,
):
    st_mod = _st()
    controller = st_mod.controller
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    st_mod._invalidate_remote_panel(key)

    duration_override = 0.0
    file_name_override = None
    prev_jump = st_mod.jump_sessions.get(key)
    if target_msg_id is not None and prev_jump:
        p_meta = prev_jump.get("preview_meta") or {}
        duration_override = float(p_meta.get("duration_sec") or 0.0)
        file_name_override = p_meta.get("file_name")

    cleaned_jump = st_mod._cleanup_jump_session(key)
    prev = _cleanup_seek_session(key)
    was_auto = (
        prev["was_auto"]
        if prev
        else (
            cleaned_jump["was_auto"]
            if cleaned_jump
            else st_mod._interval_enabled(st_mod.remote_intervals, key)
        )
    )
    if st_mod._interval_enabled(st_mod.remote_intervals, key):
        st_mod._cancel_interval(st_mod.remote_intervals, key)

    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_preview(c, msg: Message):
        active = st_mod.seek_sessions.get(key)
        if not active:
            return
        if cid not in controller.playlist_managers:
            await st_mod._recover_stale_control_panel(key, active["message"])
            await st_mod.delete_message(msg)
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
            err_msg = await st_mod.reply_rich(
                msg,
                MESSAGE(
                    H("❌ Invalid Seek Timestamp", size=3),
                    QUOTE(str(exc)),
                ),
            )
            if err_msg is not None:
                asyncio.create_task(st_mod.auto_delete_message(err_msg, stime=5))
            await st_mod.delete_message(msg)
            msg.stop_propagation()
            return

        await st_mod.delete_message(msg)
        try:
            await _execute_seek_preview(c, active["message"], key, cid, target_sec)
        finally:
            msg.stop_propagation()

    async def preview_filter(_, __, event):
        if not st_mod.seek_sessions.get(key):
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
        "return_to": return_to,
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "edit_lock": asyncio.Lock(),
        "expires_at": monotonic() + SEEK_TIMEOUT,
        "last_tick": monotonic(),
        "timeout_task": None,
    }
    st_mod.seek_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_seek_preview_prompt(
            cid,
            SEEK_TIMEOUT,
            target_msg_id=target_msg_id,
            duration_override=duration_override,
            file_name_override=file_name_override,
            jump_page=jump_page,
        )
        await st_mod.safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()

    sess["timeout_task"] = asyncio.create_task(_seek_watcher(key))
