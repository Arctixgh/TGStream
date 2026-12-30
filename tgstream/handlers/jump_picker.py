"""Interactive Jump To picker, range drill-down, and track preview handlers."""

import asyncio
import os
import re
import tempfile
from time import monotonic

from pyrogram import filters
from pyrogram.enums import ButtonStyle
from pyrogram.handlers import MessageHandler
from pyrogram.types import CallbackQuery, Message

from tgstream.content import (
    FOOTER_CHANNEL_CONTROL,
    FOOTER_CHANNEL_MSG_REMOTE,
    FOOTER_CHANNEL_TIMEOUT_REMOTE,
    FOOTER_TIMEOUT,
    FOOTER_TOTAL_TIMEOUT,
    SEEK_PERCENTAGE_EXAMPLES,
    SEEK_START_FORMAT_HINT,
    UI_BUTTONS,
    UI_LABELS,
    UI_MESSAGES,
)
from tgstream.handlers.status_formatters import fmt_duration, fmt_name, fmt_size
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import (
    format_seek_ts,
    get_thumb_download_target,
    is_media,
    is_video_document,
    parse_seek_spec,
    parse_telegram_post_link,
)
from tgstream.utils.rich_styles import (
    B,
    CODE,
    CONCAT,
    FOOTER,
    H,
    I,
    KV_ROW,
    MESSAGE,
    P,
    PHOTO,
    QUOTE,
    TABLE,
)

JUMP_PER_PAGE = 9
JUMP_TIMEOUT = 120
_BOLD_DIGITS = str.maketrans("0123456789", "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗")


def _st():
    from tgstream.handlers import status
    return status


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
    sess = _st().jump_sessions.pop(key, None)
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
    controller = _st().controller
    pm = controller.playlist_managers.get(cid)
    pl_player = controller.playlist_players.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 32)
    cur_id = pl_player.get_current() if pl_player else None
    cur_zero = int(pl_player.status().get("current_index", 0) or 0) if pl_player else int(getattr(pm, "current_index", 0) or 0)
    cur_idx = (cur_zero + 1) if playlist else 0

    per_page = _st().JUMP_PER_PAGE
    total = len(playlist)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    slice_ids = playlist[start:start + per_page]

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
    controller = _st().controller
    pm = controller.playlist_managers.get(cid)
    pl_player = controller.playlist_players.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    total = len(playlist)
    if total == 0:
        return _build_jump_picker(cid, 0, remaining)

    per_page = _st().JUMP_PER_PAGE
    lo = max(0, min(lo, total - 1))
    hi = total if hi is None else max(lo + 1, min(hi, total))
    span = hi - lo
    if span <= per_page:
        return _build_jump_picker(cid, lo // per_page, remaining)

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
        if sub_span > per_page * 12:
            cb = f"remote_jump_ranges:{cid}:{s}:{e}"
        else:
            cb = f"remote_jump_page:{cid}:{s // per_page}"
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
    st_mod = _st()
    controller = st_mod.controller
    ClientManager = st_mod.ClientManager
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
            cached_meta = st_mod._METADATA_CACHE.get(unique_id) if unique_id else None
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
                    probed = await st_mod.probe_video_metadata(
                        dl_client,
                        int(cid),
                        int(target_id),
                        client_index=client_index,
                    )
                    dur_val = float(probed.get("duration") or dur_val or 0.0)
                    w = int(probed.get("width") or w or 0)
                    h = int(probed.get("height") or h or 0)
                except Exception as exc:
                    st_mod.LOGGER.debug(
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
            meta["thumb_path"] = await st_mod._extract_document_video_cover(
                dl_client,
                cid,
                target_id,
            )

    cap = getattr(msg, "caption", None) or ""
    if cap:
        cap = " ".join(str(cap).split())
        meta["caption"] = cap if len(cap) <= 180 else cap[:177] + "…"

    return meta


def _fmt_pct_btn(pct: int, sec: float) -> str:
    return f"{str(pct).translate(_BOLD_DIGITS)}% • {format_seek_ts(sec)}"


def _build_jump_preview(cid: int, target_id: int, page: int, meta: dict, remaining: int, include_photo: bool = True):
    pm = _st().controller.playlist_managers.get(cid)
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
    btn.data_button(f"📥 {UI_BUTTONS['queue_next']}", f"remote_jump_qnext:{cid}:{target_id}", style=ButtonStyle.PRIMARY)
    btn.data_button("🖼 Seek Preview", f"remote_jump_preview:{cid}:{target_id}:{page}", style=ButtonStyle.PRIMARY)
    btn.new_row()
    btn.copy_button(f"📋 {UI_BUTTONS['copy_channel_id']}", cid, style=ButtonStyle.PRIMARY)
    btn.copy_button(f"📋 {UI_BUTTONS['copy_message_id']}", target_id, style=ButtonStyle.PRIMARY)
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
    st_mod = _st()
    sess = st_mod.jump_sessions.get(key)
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
        if st_mod.jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            return
        pm = st_mod.controller.playlist_managers.get(cid)
        ch_name = fmt_name((getattr(pm, "channel_name", None) if pm else None) or str(cid), 30)
        load_rows = [
            KV_ROW(UI_LABELS["channel"], ch_name),
            KV_ROW("Message ID", CODE(target_id)),
            KV_ROW(UI_LABELS["status"], CONCAT("⏳ ", B(UI_MESSAGES["fetching_video_details"]))),
        ]
        await st_mod.safe_edit(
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
    if st_mod.jump_sessions.get(key) is not sess or sess["version"] != my_ver:
        _unlink_quiet(meta.get("thumb_path"))
        return

    async with sess["edit_lock"]:
        if st_mod.jump_sessions.get(key) is not sess or sess["version"] != my_ver:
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
            edited_msg = await st_mod.safe_edit(message, rich, reply_markup=markup)
        except Exception:
            if used_photo:
                used_photo = False
                rich_no_photo, markup = _build_jump_preview(cid, target_id, page, meta, remaining, include_photo=False)
                edited_msg = await st_mod.safe_edit(message, rich_no_photo, reply_markup=markup)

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
    st_mod = _st()
    controller = st_mod.controller
    try:
        while True:
            await asyncio.sleep(1.0)
            sess = st_mod.jump_sessions.get(key)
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
                if st_mod.jump_sessions.get(key) is not sess or sess["version"] != snap_ver or sess.get("loading"):
                    continue
                rem_now = st_mod._jump_remaining(sess)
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
                    await st_mod.safe_edit(sess["message"], rich, reply_markup=markup)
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
            restored = st_mod._restore_picker_origin(sess.get("return_to"))
            if restored is not None:
                await st_mod.safe_edit(sess["message"], restored[0], reply_markup=restored[1])
            elif cid in controller.playlist_managers:
                if was_auto:
                    st_mod._start_message_auto_refresh(
                        st_mod.remote_intervals, key, st_mod.auto_update_remote,
                        sess["client"], chat_id, msg_id, cid,
                    )
                auto = st_mod._interval_enabled(st_mod.remote_intervals, key)
                await st_mod._edit_channel_page(sess["client"], sess["message"], cid, auto)
            else:
                text, markup = st_mod._dashboard_for_key(key)
                await st_mod.safe_edit(sess["message"], text, reply_markup=markup)
    except asyncio.CancelledError:
        return
    except Exception:
        _cleanup_jump_session(key)


async def handle_jump(client, query: CallbackQuery, cid: int, return_to: str | None = None):
    st_mod = _st()
    controller = st_mod.controller
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    if key in st_mod.confirm_locks:
        return
    st_mod._cleanup_seek_session(key)
    st_mod._cleanup_schedule_session(key)
    st_mod._invalidate_remote_panel(key)
    prev = _cleanup_jump_session(key)
    was_auto = prev["was_auto"] if prev else st_mod._interval_enabled(st_mod.remote_intervals, key)

    if st_mod._interval_enabled(st_mod.remote_intervals, key):
        st_mod._cancel_interval(st_mod.remote_intervals, key)

    pl_player = controller.playlist_players.get(cid)
    pm = controller.playlist_managers.get(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    cur_idx = int(pl_player.status().get("current_index", 0) or 0) if pl_player else int(getattr(pm, "current_index", 0) or 0)
    per_page = st_mod.JUMP_PER_PAGE
    jump_timeout = st_mod.JUMP_TIMEOUT
    initial_page = (cur_idx // per_page) if playlist else 0
    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_id(c, msg: Message):
        active = st_mod.jump_sessions.get(key)
        if not active:
            return
        if cid not in controller.playlist_managers:
            await st_mod._recover_stale_control_panel(key, active["message"])
            await st_mod.delete_message(msg)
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
                    if st_mod.jump_sessions.get(key) is active and active["version"] == my_ver:
                        rem_now = _jump_remaining(active)
                        if rem_now > 0:
                            rich, markup = _build_jump_picker(cid, req_page, rem_now)
                            await st_mod.safe_edit(active["message"], rich, reply_markup=markup)
                            active["last_tick"] = monotonic()
            await st_mod.delete_message(msg)
            msg.stop_propagation()
            return

        idx_match = re.fullmatch(r"#\s*(\d+)", raw_txt)
        if idx_match:
            track_num = int(idx_match.group(1))
            if not cur_pl or track_num < 1 or track_num > len(cur_pl):
                await st_mod.reply_rich(
                    msg,
                    MESSAGE(
                        H("❌ Track Index Out of Range", size=2),
                        QUOTE(CONCAT("Track ", CODE(f"#{track_num}"), " is outside ", CODE(f"1..{len(cur_pl)}"), ".")),
                    ),
                )
                await st_mod.delete_message(msg)
                msg.stop_propagation()
                return
            target = cur_pl[track_num - 1]
            target_page = (track_num - 1) // JUMP_PER_PAGE
            await _show_jump_preview(c, active["message"], key, cid, target, target_page)
            await st_mod.delete_message(msg)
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
                    err_msg = await st_mod.reply_rich(
                        msg,
                        MESSAGE(
                            H("❌ Invalid Start Timestamp", size=3),
                            QUOTE(str(exc)),
                        ),
                    )
                    if err_msg is not None:
                        asyncio.create_task(st_mod.auto_delete_message(err_msg, stime=5))
                    await st_mod.delete_message(msg)
                    msg.stop_propagation()
                    return
                await _execute_jump_play(c, active["message"], key, cid, sel_id, start_at=start_sec)
                await st_mod.delete_message(msg)
                msg.stop_propagation()
                return

        parsed_link = parse_telegram_post_link(raw_txt)
        if parsed_link is not None:
            link_chat, target = parsed_link
            if isinstance(link_chat, str) and c is not None and hasattr(c, "get_chat"):
                try:
                    chat = await c.get_chat(link_chat)
                    link_chat = int(chat.id)
                except Exception:
                    pass
            if link_chat != cid:
                err_msg = await st_mod.reply_rich(
                    msg,
                    MESSAGE(
                        H("❌ Channel Mismatch", size=3),
                        QUOTE(CONCAT("That link belongs to ", CODE(link_chat), ", not ", CODE(cid), ".")),
                    ),
                )
                if err_msg is not None:
                    asyncio.create_task(st_mod.auto_delete_message(err_msg, stime=5))
                await st_mod.delete_message(msg)
                msg.stop_propagation()
                return
        else:
            try:
                target = int(raw_txt)
            except (ValueError, AttributeError):
                err_msg = await st_mod.reply_rich(
                    msg,
                    MESSAGE(
                        H("❌ Invalid Input", size=3),
                        P("Send a Msg ID (e.g. 245), a post link (t.me/c/...), a track number (#500), or a page (p 12)."),
                    ),
                )
                if err_msg is not None:
                    asyncio.create_task(st_mod.auto_delete_message(err_msg, stime=5))
                await st_mod.delete_message(msg)
                msg.stop_propagation()
                return

        if target not in cur_pl:
            await st_mod.reply_rich(
                msg,
                MESSAGE(
                    H("❌ Track Not Found", size=2),
                    QUOTE(CONCAT("Message ", CODE(target), " was not found in the playlist for ", CODE(cid), ".")),
                ),
            )
            await st_mod.delete_message(msg)
            msg.stop_propagation()
            return

        target_page = cur_pl.index(target) // JUMP_PER_PAGE
        await _show_jump_preview(c, active["message"], key, cid, target, target_page)
        await st_mod.delete_message(msg)
        msg.stop_propagation()

    async def typed_filter(_, __, event):
        if not st_mod.jump_sessions.get(key):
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
        "expires_at": monotonic() + jump_timeout,
        "was_auto": was_auto,
        "return_to": return_to,
        "user_id": user_id,
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "watch_task": None,
    }
    st_mod.jump_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_jump_picker(cid, initial_page, jump_timeout)
        await st_mod.safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()

    sess["watch_task"] = asyncio.create_task(_jump_watcher(key))


async def handle_jump_page(client, query: CallbackQuery, cid: int, page: int):
    st_mod = _st()
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    sess = st_mod.jump_sessions.get(key)
    if not sess:
        return await handle_jump(client, query, cid)

    rem = st_mod._jump_remaining(sess)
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
        if st_mod.jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            return
        rem_now = st_mod._jump_remaining(sess)
        if rem_now <= 0:
            expired = True
        else:
            rich, markup = _build_jump_picker(cid, sess["page"], rem_now)
            await st_mod.safe_edit(query.message, rich, reply_markup=markup)
            sess["last_tick"] = monotonic()

    if expired:
        return await st_mod.handle_jump_cancel(client, query, cid)


async def handle_jump_ranges(client, query: CallbackQuery, cid: int, lo: int, hi: int):
    st_mod = _st()
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    sess = st_mod.jump_sessions.get(key)
    if not sess:
        return await handle_jump(client, query, cid)

    rem = st_mod._jump_remaining(sess)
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
        if st_mod.jump_sessions.get(key) is not sess or sess["version"] != my_ver:
            return
        rem_now = st_mod._jump_remaining(sess)
        if rem_now <= 0:
            expired = True
        else:
            rich, markup = _build_jump_ranges(cid, lo, hi, rem_now, sess["page"])
            await st_mod.safe_edit(query.message, rich, reply_markup=markup)
            sess["last_tick"] = monotonic()

    if expired:
        return await st_mod.handle_jump_cancel(client, query, cid)


async def handle_jump_select(client, query: CallbackQuery, cid: int, target_id: int, page: int):
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    if key not in _st().jump_sessions:
        await handle_jump(client, query, cid)
    await _show_jump_preview(client, query.message, key, cid, target_id, page)


async def _execute_jump_play(client, message, key: tuple[int, int], cid: int, target_id: int, start_at: float = 0.0):
    st_mod = _st()
    controller = st_mod.controller
    if cid not in controller.playlist_managers:
        await st_mod._recover_stale_control_panel(key, message)
        return

    chat_id, msg_id = key
    sess = _cleanup_jump_session(key)
    if sess:
        sess["version"] += 1
    was_auto = sess.get("was_auto", False) if sess else st_mod._interval_enabled(st_mod.remote_intervals, key)

    ok = (
        controller.play_now(cid, target_id, start_at=start_at)
        if start_at > 0
        else controller.play_now(cid, target_id)
    )
    lock = sess["edit_lock"] if sess else asyncio.Lock()
    async with lock:
        if not ok:
            await st_mod.safe_edit(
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
            st_mod._start_message_auto_refresh(
                st_mod.remote_intervals, key, st_mod.auto_update_remote,
                client, chat_id, msg_id, cid,
            )

        auto = st_mod._interval_enabled(st_mod.remote_intervals, key)
        await st_mod._edit_channel_page(client, message, cid, auto)


async def handle_jump_play(client, query: CallbackQuery, cid: int, target_id: int, start_at: float = 0.0):
    key = (query.message.chat.id, query.message.id)
    await _execute_jump_play(client, query.message, key, cid, target_id, start_at=start_at)


async def handle_jump_cancel(client, query: CallbackQuery, cid: int):
    st_mod = _st()
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)
    sess = _cleanup_jump_session(key)
    if sess:
        sess["version"] += 1
    was_auto = sess.get("was_auto", False) if sess else st_mod._interval_enabled(st_mod.remote_intervals, key)

    lock = sess["edit_lock"] if sess else asyncio.Lock()
    async with lock:
        restored = st_mod._restore_picker_origin(sess.get("return_to") if sess else None)
        if restored is not None:
            await st_mod.safe_edit(query.message, restored[0], reply_markup=restored[1])
            return
        if was_auto:
            st_mod._start_message_auto_refresh(
                st_mod.remote_intervals, key, st_mod.auto_update_remote,
                client, chat_id, msg_id, cid,
            )

        auto = st_mod._interval_enabled(st_mod.remote_intervals, key)
        await st_mod._edit_channel_page(client, query.message, cid, auto)
