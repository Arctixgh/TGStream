import asyncio
import os
import tempfile
from pyrogram import Client
from pyrogram.enums import ButtonStyle
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)
from tgstream.handlers.channel_check import (
    _build_remove_confirm_keyboard,
    _build_remove_confirm_rich,
    _build_remove_list_keyboard,
    _build_remove_list_rich,
    _build_removed_rich,
    _cleanup_add_channel_session,
    _cleanup_remove_confirm_session,
    _schedule_remove_confirm_timeout,
    handle_add_channel_prompt,
)
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.content import (
    FOOTER_CHANNEL_PLAYLIST,
    UI_LABELS,
    UI_MESSAGES,
    UI_TITLES,
    UI_BUTTONS,
    UI_TOASTS,
    UI_STATE_SCHEDULED_OFF,
)
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.filter_code import CustomFilters
from tgstream.utils.pro import SetInterval, delete_message, new_task

LOGGER = get_logger("tgstream.handlers.playlist")
from tgstream.utils.rich_styles import (
    B,
    CELL,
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
    ROW,
    TABLE,
    edit_rich,
    reply_rich,
)


panel_logo_cache: dict[int, str] = {}   # cid → uploaded file_id | temp jpg | "__NONE__"
panel_view_state: dict[tuple[int, int], dict] = {}
panel_logo_tasks: dict[tuple[int, int], asyncio.Task] = {}
panel_auto_intervals: dict[tuple[int, int], SetInterval] = {}
CHANNEL_LIST_PAGE_SIZE = 10


def _cancel_panel_auto(key: tuple[int, int]) -> None:
    iv = panel_auto_intervals.pop(key, None)
    if iv:
        iv.cancel()


def _unlink_logo_quiet(path: str | None) -> None:
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def _resolve_cached_panel_logo(cid: int) -> str | None:
    cached = panel_logo_cache.get(int(cid))
    if not cached or cached == "__NONE__":
        return None
    if os.sep in cached or cached.endswith(".jpg"):
        if os.path.isfile(cached):
            return cached
        panel_logo_cache.pop(int(cid), None)
        return None
    return cached


def _extract_panel_logo_file_id(edited_msg) -> str | None:
    rt = getattr(edited_msg, "rich_text", None)
    for blk in (getattr(rt, "blocks", None) or []):
        photo = getattr(blk, "photo", None)
        fid = getattr(photo, "file_id", None) if photo is not None else None
        if fid:
            return fid
    return None


def _invalidate_panel_view(key: tuple[int, int]) -> None:
    st = panel_view_state.get(key)
    if st:
        st["cid"] = None
        st["gen"] = st.get("gen", 0) + 1
    task = panel_logo_tasks.pop(key, None)
    if task and not task.done():
        cur = None
        try:
            cur = asyncio.current_task()
        except RuntimeError:
            pass
        if task is not cur:
            task.cancel()


def _pm(channel_id: int):
    from tgstream import controller
    return controller.playlist_managers.get(channel_id)


def _state_icon(state: str) -> str:
    return {
        "scanning": "🔄",
        "idle": "🟢",
        "paused": "🟡",
        "stopped": "🔴",
        UI_STATE_SCHEDULED_OFF: "⏰",
    }.get(state, "⚪")


def _display_state(channel_id: int, state: str) -> str:
    if _is_scheduled_off(channel_id):
        return UI_STATE_SCHEDULED_OFF
    return state


def _is_scheduled_off(channel_id: int) -> bool:
    from tgstream import controller

    is_scheduled_off = getattr(controller, "is_scheduled_off", None)
    return bool(is_scheduled_off and is_scheduled_off(channel_id))


async def _safe_edit(msg, content, reply_markup=object):
    return await edit_rich(msg, content, reply_markup=reply_markup)


def _panel_text(channel_id: int, pm, logo_ref: str | None = None):
    s = pm.status()
    state = _display_state(channel_id, s["state"])
    icon = _state_icon(state)
    ch_name = s["channel_name"] or "Unknown"
    if logo_ref is None:
        logo_ref = _resolve_cached_panel_logo(channel_id)

    rows = [
        KV_ROW(UI_LABELS["channel_id"], CODE(channel_id)),
        KV_ROW(UI_LABELS["name"], CODE(ch_name)),
        KV_ROW(UI_LABELS["state"], CONCAT(icon, " ", B(state))),
        KV_ROW(UI_LABELS["videos"], CODE(s["playlist_size"])),
        KV_ROW(UI_LABELS["latest_id"], CODE(s["latest_id"])),
        KV_ROW(UI_LABELS["interval"], CODE(f"{s['check_interval']}s")),
    ]
    if s.get("next_scan_in") is not None:
        rows.append(KV_ROW(UI_LABELS["next_scan"], CODE(f"{s['next_scan_in']}s")))
    rows.append(KV_ROW(UI_LABELS["batch_size"], CODE(s["batch_size"])))

    blocks = []
    if logo_ref:
        blocks.append(PHOTO(logo_ref, caption=ch_name[:64]))
    blocks.extend([
        H(f"{icon} {UI_TITLES['playlist_control_panel']}", size=2),
        TABLE(UI_TITLES["playlist_details"], rows, bordered=True, striped=True, compact=True),
        FOOTER(FOOTER_CHANNEL_PLAYLIST.format(cid=channel_id)),
    ])
    return MESSAGE(*blocks)


def _channel_page(page: int = 0):
    from tgstream import controller

    channels = list(controller.playlist_managers.items())
    page_count = max(1, (len(channels) + CHANNEL_LIST_PAGE_SIZE - 1) // CHANNEL_LIST_PAGE_SIZE)
    page = max(0, min(page, page_count - 1))
    start = page * CHANNEL_LIST_PAGE_SIZE
    return channels[start : start + CHANNEL_LIST_PAGE_SIZE], page, page_count


def _list_text(page: int = 0):
    channels, page, page_count = _channel_page(page)
    if not channels:
        return MESSAGE(
            H(f"❌ {UI_TITLES['no_channels_configured']}", size=2),
            P(CONCAT("Add entries to ", CODE("CHANNELSLIST"), " in ", CODE(".env"), " first.")),
        )

    rows = [ROW(CELL(B(UI_LABELS["channel"]), header=True), CELL(B(UI_LABELS["state"]), header=True), CELL(B(UI_LABELS["videos"]), header=True))]
    for cid, pm in channels:
        s = pm.status()
        state = _display_state(cid, s["state"])
        icon = _state_icon(state)
        ch_name = s.get("channel_name") or str(cid)
        rows.append(ROW(
            CELL(ch_name),
            CELL(CONCAT(icon, " ", state)),
            CELL(CODE(s["playlist_size"])),
        ))

    blocks = [
        H(f"📡 {UI_TITLES['playlist_manager']}", size=2),
        P(UI_MESSAGES["select_channel_playlist"]),
    ]
    if page_count > 1:
        blocks.append(
            P(UI_BUTTONS["page_indicator"].format(page=page + 1, pages=page_count))
        )
    blocks.append(TABLE(UI_TITLES["configured_channels"], rows, bordered=True, striped=True, compact=True))
    return MESSAGE(*blocks)


def _channel_list_keyboard(page: int = 0) -> InlineKeyboardMarkup:
    channels, page, page_count = _channel_page(page)
    btn = ButtonBuilder()
    for cid, pm in channels:
        s = pm.status()
        state = _display_state(cid, s["state"])
        icon = _state_icon(state)
        ch_name = s.get("channel_name") or str(cid)
        label = f"{icon}  {ch_name}  ({state} · {s['playlist_size']} vids)"
        style = (
            ButtonStyle.SUCCESS
            if state in ("idle", "scanning")
            else (ButtonStyle.PRIMARY if state in ("paused", UI_STATE_SCHEDULED_OFF) else None)
        )
        btn.data_button(label, f"ppl|open|{cid}", style=style)
    if page > 0:
        btn.data_button(
            f"⬅️ {UI_BUTTONS['previous']} ({page + 1}/{page_count})",
            f"ppl|list_page|{page - 1}",
            style=ButtonStyle.PRIMARY,
        )
    if page + 1 < page_count:
        btn.data_button(
            f"{UI_BUTTONS['next']} ({page + 1}/{page_count}) ➡️",
            f"ppl|list_page|{page + 1}",
            style=ButtonStyle.PRIMARY,
        )
    btn.data_button(f"➕ {UI_BUTTONS['add_channel']}", f"ppl|add|{page}", "footer", style=ButtonStyle.SUCCESS)
    btn.data_button(f"🗑 {UI_BUTTONS['remove_channel']}", f"ppl|remove_list|{page}", "footer", style=ButtonStyle.DANGER)
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", f"ppl|list_refresh|{page}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "ppl|close|0", "footer", style=ButtonStyle.DANGER)
    return btn.build_menu(1, f_cols=2)


def _panel_keyboard(channel_id: int, pm, auto: bool = False) -> InlineKeyboardMarkup:
    cid = str(channel_id)
    running = bool(pm.running)
    paused = bool(pm._paused)
    scheduled_off = _is_scheduled_off(channel_id)

    btn = ButtonBuilder()
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", f"ppl|refresh|{cid}", "header", style=ButtonStyle.PRIMARY)
    btn.data_button(
        f"⏱ {UI_BUTTONS['auto']} ✅" if auto else f"⏱ {UI_BUTTONS['auto']}",
        f"ppl|auto|{cid}",
        "header",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )
    btn.copy_button(
        f"📋 {UI_BUTTONS['copy_channel_id']}",
        cid,
        style=ButtonStyle.PRIMARY,
    )
    btn.new_row()

    def scanner_button(label: str, action: str, style: ButtonStyle) -> None:
        if scheduled_off:
            btn.disabled_button(label, style=style)
        else:
            btn.data_button(label, f"ppl|{action}|{cid}", style=style)

    if not running:
        scanner_button(f"▶️ {UI_BUTTONS['start_scanner']}", "start", ButtonStyle.SUCCESS)
        scanner_button(f"🔍 {UI_BUTTONS['scan']}", "scan", ButtonStyle.PRIMARY)
        scanner_button(f"🔁 {UI_BUTTONS['restart']}", "restart", ButtonStyle.PRIMARY)
        btn.data_button(f"🧹 {UI_BUTTONS['clear_playlist']}", f"ppl|clear_ask|{cid}", style=ButtonStyle.DANGER)
        btn.data_button(f"🗑 {UI_BUTTONS['remove']}", f"ppl|remove_ask|{cid}", style=ButtonStyle.DANGER)
    elif paused:
        scanner_button(f"▶️ {UI_BUTTONS['resume']}", "resume", ButtonStyle.SUCCESS)
        btn.data_button(f"🛑 {UI_BUTTONS['stop']}", f"ppl|stop|{cid}", style=ButtonStyle.DANGER)
        scanner_button(f"🔍 {UI_BUTTONS['scan']}", "scan", ButtonStyle.PRIMARY)
        scanner_button(f"🔁 {UI_BUTTONS['restart']}", "restart", ButtonStyle.PRIMARY)
        btn.new_row()
        btn.data_button(f"🧹 {UI_BUTTONS['clear_playlist']}", f"ppl|clear_ask|{cid}", style=ButtonStyle.DANGER)
        btn.data_button(f"🗑 {UI_BUTTONS['remove']}", f"ppl|remove_ask|{cid}", style=ButtonStyle.DANGER)
    else:
        btn.data_button(f"⏸ {UI_BUTTONS['pause']}", f"ppl|pause|{cid}", style=ButtonStyle.PRIMARY)
        btn.data_button(f"🛑 {UI_BUTTONS['stop']}", f"ppl|stop|{cid}", style=ButtonStyle.DANGER)
        scanner_button(f"🔍 {UI_BUTTONS['scan']}", "scan", ButtonStyle.PRIMARY)
        scanner_button(f"🔁 {UI_BUTTONS['restart']}", "restart", ButtonStyle.PRIMARY)
        btn.new_row()
        btn.data_button(f"🧹 {UI_BUTTONS['clear_playlist']}", f"ppl|clear_ask|{cid}", style=ButtonStyle.DANGER)
        btn.data_button(f"🗑 {UI_BUTTONS['remove']}", f"ppl|remove_ask|{cid}", style=ButtonStyle.DANGER)

    btn.data_button(f"⬅️ {UI_BUTTONS['channels']}", f"ppl|back|{cid}", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", f"ppl|close|{cid}", "footer", style=ButtonStyle.DANGER)
    return btn.build_menu(2)


def _confirm_keyboard(action: str, channel_id: int) -> InlineKeyboardMarkup:
    cid = str(channel_id)
    btn = ButtonBuilder()
    btn.data_button("✅ Yes, confirm", f"ppl|{action}_yes|{cid}", style=ButtonStyle.SUCCESS)
    btn.data_button("❌ Cancel", f"ppl|open|{cid}", style=ButtonStyle.DANGER)
    return btn.build_menu(2)


async def _bg_attach_panel_logo(
    client: Client,
    message: Message,
    key: tuple[int, int],
    channel_id: int,
    gen: int,
) -> None:
    tmp_path = None
    try:
        logo_bytes = await ClientManager.get_channel_logo_bytes(channel_id, client=client)
        cur_st = panel_view_state.get(key)
        if not cur_st or cur_st.get("cid") != int(channel_id) or cur_st.get("gen") != gen:
            return
        if not logo_bytes:
            panel_logo_cache[int(channel_id)] = "__NONE__"
            return
        pm = _pm(channel_id)
        if pm is None:
            return

        with tempfile.NamedTemporaryFile(prefix="tg_panel_logo_", suffix=".jpg", delete=False) as tf:
            tmp_path = tf.name
            tf.write(logo_bytes)

        try:
            auto_now = key in panel_auto_intervals
            edited_msg = await _safe_edit(
                message,
                _panel_text(channel_id, pm, logo_ref=tmp_path),
                reply_markup=_panel_keyboard(channel_id, pm, auto=auto_now),
            )
        except Exception:
            panel_logo_cache[int(channel_id)] = "__NONE__"
            _unlink_logo_quiet(tmp_path)
            return

        uploaded_fid = _extract_panel_logo_file_id(edited_msg)
        if uploaded_fid:
            panel_logo_cache[int(channel_id)] = uploaded_fid
            _unlink_logo_quiet(tmp_path)
        else:
            panel_logo_cache[int(channel_id)] = tmp_path
    except asyncio.CancelledError:
        _unlink_logo_quiet(tmp_path)
        return
    except Exception as exc:
        LOGGER.debug("Channel panel logo task failed for %s: %s", channel_id, exc)
        _unlink_logo_quiet(tmp_path)
        return
    finally:
        cur_task = None
        try:
            cur_task = asyncio.current_task()
        except RuntimeError:
            pass
        if cur_task is not None and panel_logo_tasks.get(key) is cur_task:
            panel_logo_tasks.pop(key, None)


async def _edit_channel_panel(client: Client, message: Message, channel_id: int, pm) -> None:
    key = (message.chat.id, message.id)
    prev = panel_view_state.get(key)
    existing_task = panel_logo_tasks.get(key)
    same_running = (
        existing_task is not None
        and not existing_task.done()
        and prev is not None
        and prev.get("cid") == int(channel_id)
    )
    if same_running:
        gen = prev["gen"]
    else:
        gen = (prev.get("gen", 0) if prev else 0) + 1
        if existing_task and not existing_task.done():
            existing_task.cancel()
        panel_logo_tasks.pop(key, None)
    panel_view_state[key] = {
        "cid": int(channel_id),
        "gen": gen,
        "list_page": (prev or {}).get("list_page", 0),
    }

    cache_val = panel_logo_cache.get(int(channel_id))
    cached_ref = _resolve_cached_panel_logo(channel_id)
    can_fetch = client is not None and (hasattr(client, "get_chat") or ClientManager.bot is not None or ClientManager.helper is not None)
    need_bg = cached_ref is None and cache_val != "__NONE__" and can_fetch

    auto_now = key in panel_auto_intervals
    try:
        edited_msg = await _safe_edit(
            message,
            _panel_text(channel_id, pm, logo_ref=cached_ref or ""),
            reply_markup=_panel_keyboard(channel_id, pm, auto=auto_now),
        )
    except Exception:
        if cached_ref:
            if os.path.isfile(str(cached_ref)):
                _unlink_logo_quiet(str(cached_ref))
            panel_logo_cache[int(channel_id)] = "__NONE__"
            edited_msg = await _safe_edit(
                message,
                _panel_text(channel_id, pm, logo_ref=""),
                reply_markup=_panel_keyboard(channel_id, pm, auto=auto_now),
            )
            cached_ref = None
            need_bg = False
        else:
            raise

    if cached_ref:
        uploaded_fid = _extract_panel_logo_file_id(edited_msg)
        if uploaded_fid:
            if os.path.isfile(str(cached_ref)):
                _unlink_logo_quiet(str(cached_ref))
            panel_logo_cache[int(channel_id)] = uploaded_fid
    elif need_bg and not same_running:
        panel_logo_tasks[key] = asyncio.create_task(
            _bg_attach_panel_logo(client, message, key, int(channel_id), gen)
        )


async def _auto_refresh_panel(client: Client, chat_id: int, msg_id: int, channel_id: int) -> None:
    key = (chat_id, msg_id)
    if key not in panel_auto_intervals:
        return
    pm = _pm(channel_id)
    if pm is None:
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        return
    try:
        msg = await client.get_messages(chat_id, msg_id)
        if not msg or getattr(msg, "empty", False):
            _cancel_panel_auto(key)
            _invalidate_panel_view(key)
            return
        await _edit_channel_panel(client, msg, channel_id, pm)
    except Exception:
        _cancel_panel_auto(key)


@new_task
async def cmd_playlist_panel(_client: Client, message: Message):
    await reply_rich(message, _list_text(), reply_markup=_channel_list_keyboard())


@new_task
async def playlist_panel_callback(client: Client, cq: CallbackQuery):
    parts = cq.data.split("|", 2)
    if len(parts) != 3:
        await cq.answer("⚠️ Malformed callback.", show_alert=True)
        return

    _, action, raw_cid = parts

    try:
        channel_id = int(raw_cid)
    except ValueError:
        await cq.answer("⚠️ Bad channel ID.", show_alert=True)
        return

    key = (cq.message.chat.id, cq.message.id)

    def current_list_page() -> int:
        return panel_view_state.get(key, {}).get("list_page", 0)

    if action in ("add", "add_cancel", "remove_list", "remove_list_ask", "remove_ask", "remove_yes"):
        uid = cq.from_user.id if cq.from_user else None
        if not CustomFilters.is_owner(uid):
            await cq.answer(UI_TOASTS["owner_only"], show_alert=True)
            return

    if action == "list_page":
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        _, page, _ = _channel_page(channel_id)
        panel_view_state.setdefault(key, {})["list_page"] = page
        await cq.answer()
        await _safe_edit(
            cq.message,
            _list_text(page),
            reply_markup=_channel_list_keyboard(page),
        )
        return

    if action not in ("back", "list_refresh", "close", "add", "add_cancel", "remove_list", "remove_list_ask") and _pm(channel_id) is None:
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        await cq.answer(UI_MESSAGES["channel_unavailable"], show_alert=True)
        page = current_list_page()
        await _safe_edit(
            cq.message,
            _list_text(page),
            reply_markup=_channel_list_keyboard(page),
        )
        return

    async def refresh_panel(toast: str = "", answered: bool = False) -> None:
        pm = _pm(channel_id)
        if pm is None:
            _cancel_panel_auto(key)
            _invalidate_panel_view(key)
            if not answered:
                await cq.answer("❌ Manager disappeared.", show_alert=True)
            page = current_list_page()
            await _safe_edit(
                cq.message,
                MESSAGE(
                    H("❌ Manager Not Found", size=3),
                    P(UI_MESSAGES["manager_disappeared"]),
                ),
                reply_markup=_channel_list_keyboard(page),
            )
            return

        if not answered:
            await cq.answer(toast) if toast else await cq.answer()
        await _edit_channel_panel(client, cq.message, channel_id, pm)

    def require_pm():
        return _pm(channel_id)

    if action == "open":
        _cleanup_remove_confirm_session(key)
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        await cq.answer()
        await _edit_channel_panel(client, cq.message, channel_id, pm)

    elif action in ("back", "list_refresh", "add_cancel"):
        page = (
            channel_id
            if action in ("list_refresh", "add_cancel")
            else current_list_page()
        )
        _, page, _ = _channel_page(page)
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        panel_view_state.setdefault(key, {})["list_page"] = page
        _cleanup_add_channel_session(key)
        _cleanup_remove_confirm_session(key)
        await cq.answer("🔄 Refreshed." if action == "list_refresh" else "")
        await _safe_edit(
            cq.message,
            _list_text(page),
            reply_markup=_channel_list_keyboard(page),
        )

    elif action == "add":
        _, page, _ = _channel_page(channel_id)
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        panel_view_state.setdefault(key, {})["list_page"] = page
        _cleanup_remove_confirm_session(key)
        await cq.answer()

        async def _restore_list():
            await _safe_edit(
                cq.message,
                _list_text(page),
                reply_markup=_channel_list_keyboard(page),
            )

        await handle_add_channel_prompt(
            client,
            cq,
            back_cb=f"ppl|add_cancel|{page}",
            add_again_cb=f"ppl|add|{page}",
            close_cb="ppl|close|0",
            restore_fn=_restore_list,
        )

    elif action == "remove_list":
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        _cleanup_add_channel_session(key)
        _cleanup_remove_confirm_session(key)
        await cq.answer()
        from tgstream import controller
        btn = ButtonBuilder()
        for cid, pm_item in controller.playlist_managers.items():
            ch_name = getattr(pm_item, "channel_name", None) or str(cid)
            btn.data_button(f"🗑 {ch_name[:20]} ({cid})", f"ppl|remove_list_ask|{cid}", style=ButtonStyle.DANGER)
        btn.data_button(f"⬅️ {UI_BUTTONS['back']}", "ppl|back|0", "footer", style=ButtonStyle.PRIMARY)
        btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", "ppl|remove_list|0", "footer", style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ {UI_BUTTONS['close']}", "ppl|close|0", "footer", style=ButtonStyle.DANGER)
        await _safe_edit(
            cq.message,
            _build_remove_list_rich(),
            reply_markup=btn.build_menu(1, f_cols=3),
        )

    elif action in ("remove_ask", "remove_list_ask"):
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        _cleanup_add_channel_session(key)
        from_list = action == "remove_list_ask"
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            if from_list:
                page = current_list_page()
                await _safe_edit(
                    cq.message,
                    _list_text(page),
                    reply_markup=_channel_list_keyboard(page),
                )
            return
        await cq.answer()
        btn = ButtonBuilder()
        btn.data_button(f"✅ {UI_BUTTONS['yes_remove']}", f"ppl|remove_yes|{channel_id}", style=ButtonStyle.DANGER)
        cancel_cb = "ppl|remove_list|0" if from_list else f"ppl|open|{channel_id}"
        btn.data_button(f"❌ {UI_BUTTONS['cancel']}", cancel_cb, style=ButtonStyle.PRIMARY)

        async def _on_ppl_remove_timeout():
            if from_list:
                from tgstream import controller
                t_btn = ButtonBuilder()
                for c_id, pm_item in controller.playlist_managers.items():
                    c_name = getattr(pm_item, "channel_name", None) or str(c_id)
                    t_btn.data_button(f"🗑 {c_name[:20]} ({c_id})", f"ppl|remove_list_ask|{c_id}", style=ButtonStyle.DANGER)
                t_btn.data_button(f"⬅️ {UI_BUTTONS['back']}", "ppl|back|0", "footer", style=ButtonStyle.PRIMARY)
                t_btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", "ppl|remove_list|0", "footer", style=ButtonStyle.PRIMARY)
                t_btn.data_button(f"✖ {UI_BUTTONS['close']}", "ppl|close|0", "footer", style=ButtonStyle.DANGER)
                await _safe_edit(
                    cq.message,
                    _build_remove_list_rich(),
                    reply_markup=t_btn.build_menu(1, f_cols=3),
                )
                return
            cur_pm = require_pm()
            if cur_pm is not None:
                await _edit_channel_panel(client, cq.message, channel_id, cur_pm)
            else:
                page = current_list_page()
                await _safe_edit(
                    cq.message,
                    _list_text(page),
                    reply_markup=_channel_list_keyboard(page),
                )

        confirm_markup = btn.build_menu(2)
        _schedule_remove_confirm_timeout(
            key,
            _on_ppl_remove_timeout,
            message=cq.message,
            cid=channel_id,
            markup=confirm_markup,
        )
        await _safe_edit(
            cq.message,
            _build_remove_confirm_rich(channel_id),
            reply_markup=confirm_markup,
        )

    elif action == "remove_yes":
        from tgstream import controller
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        _cleanup_remove_confirm_session(key)
        await controller.remove_channel(channel_id)
        await cq.answer(f"🗑 Removed {channel_id}")
        btn = ButtonBuilder()
        btn.data_button(f"⬅️ {UI_BUTTONS['channels']}", "ppl|back|0", style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ {UI_BUTTONS['close']}", "ppl|close|0", style=ButtonStyle.DANGER)
        await _safe_edit(
            cq.message,
            _build_removed_rich(channel_id),
            reply_markup=btn.build_menu(2),
        )

    elif action == "close":
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        _cleanup_add_channel_session(key)
        _cleanup_remove_confirm_session(key)
        await cq.answer(UI_TOASTS["panel_closed"])
        await delete_message(cq.message)

    elif action == "start":
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if _is_scheduled_off(channel_id):
            await cq.answer(UI_MESSAGES["playlist_scheduled_off"], show_alert=True)
            return
        if pm._paused:
            await cq.answer("⏸ Manager is paused. Use Resume.", show_alert=True)
            return
        if pm.running:
            await cq.answer(f"⚠️ {UI_TOASTS['already_running']}", show_alert=False)
            return
        await cq.answer("⏳ Starting…")
        await pm.start()
        await refresh_panel(answered=True)

    elif action == "stop":
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if not pm.running:
            await cq.answer(f"⚠️ {UI_TOASTS['already_stopped']}", show_alert=False)
            return
        await cq.answer(f"🛑 {UI_TOASTS['stopping']}")
        await pm.stop()
        await refresh_panel(answered=True)

    elif action == "restart":
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if _is_scheduled_off(channel_id):
            await cq.answer(UI_MESSAGES["playlist_scheduled_off"], show_alert=True)
            return
        await cq.answer(f"🔄 {UI_TOASTS['restarting']}")
        await pm.restart()
        await refresh_panel(answered=True)

    elif action == "pause":
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if not pm.running:
            await cq.answer(f"⚠️ {UI_TOASTS['not_running']}", show_alert=False)
            return
        if pm._paused:
            await cq.answer(f"⚠️ {UI_TOASTS['already_paused']}", show_alert=False)
            return
        pm.pause()
        await refresh_panel("⏸ Paused.")

    elif action == "resume":
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if _is_scheduled_off(channel_id):
            await cq.answer(UI_MESSAGES["playlist_scheduled_off"], show_alert=True)
            return
        if not pm._paused:
            await cq.answer(f"⚠️ {UI_TOASTS['not_paused']}", show_alert=False)
            return
        pm.resume()
        await refresh_panel("▶ Resumed.")

    elif action == "scan":
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if _is_scheduled_off(channel_id):
            await cq.answer(UI_MESSAGES["playlist_scheduled_off"], show_alert=True)
            return
        if not pm.running:
            await cq.answer("⚠️ Manager is stopped. Start it first.", show_alert=True)
            return
        if pm._paused:
            await cq.answer("⏸ Manager is paused. Resume first.", show_alert=True)
            return
        pm.force_update()
        await refresh_panel(f"🔍 {UI_TOASTS['scan_triggered']}")

    elif action == "refresh":
        await refresh_panel("🔄 Refreshed.")

    elif action == "auto":
        pm = require_pm()
        if pm is None:
            _cancel_panel_auto(key)
            _invalidate_panel_view(key)
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        if key in panel_auto_intervals:
            _cancel_panel_auto(key)
            toast = "⏱ Auto-refresh OFF"
        else:
            panel_auto_intervals[key] = SetInterval(
                3, _auto_refresh_panel, client, cq.message.chat.id, cq.message.id, channel_id
            )
            toast = "⏱ Auto-refresh ON (3s)"
        await refresh_panel(toast)

    elif action == "clear_ask":
        _cancel_panel_auto(key)
        _invalidate_panel_view(key)
        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        count = len(pm.playlist)
        await cq.answer()
        await _safe_edit(
            cq.message,
            MESSAGE(
                H("⚠️ Clear Playlist?", size=2),
                QUOTE(CONCAT("Remove ", B(count), " video(s) from ", CODE(channel_id), "?")),
            ),
            reply_markup=_confirm_keyboard("clear", channel_id),
        )

    elif action == "clear_yes":
        from tgstream import controller

        pm = require_pm()
        if pm is None:
            await cq.answer(f"❌ {UI_TOASTS['manager_not_found']}", show_alert=True)
            return
        pm.clear()
        controller.skip(channel_id)
        await refresh_panel(f"🧹 {UI_TOASTS['cleared']}")

    else:
        await cq.answer("❓ Unknown action.", show_alert=True)
