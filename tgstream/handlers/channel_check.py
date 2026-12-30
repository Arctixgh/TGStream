"""Channel management & membership inspector (/addchannel, /removechannel, /check)."""

import asyncio
import re
from time import monotonic

from pyrogram import filters
from pyrogram.enums import ButtonStyle
from pyrogram.handlers import MessageHandler
from pyrogram.types import CallbackQuery, CopyTextButton, Message

from tgstream.content import (
    ALERT_TITLES,
    FOOTER_ALL_ACCESS_ISSUES,
    FOOTER_ALL_ACCESS_OK,
    FOOTER_CHANNEL_CONTROL,
    FOOTER_EXPIRES_IN,
    FOOTER_TG_STREAM_CONTROL,
    UI_BUTTONS,
    UI_LABELS,
    UI_MESSAGES,
    UI_STARTED_AND_SAVED,
    UI_STOPPED_AND_REMOVED,
    UI_TITLES,
    UI_TOASTS,
)
from tgstream.handlers.status_formatters import fmt_name
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.filter_code import CustomFilters
from tgstream.utils.pro import new_task, parse_channel_id_token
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
    KV_ROW,
    MESSAGE,
    P,
    PRE,
    QUOTE,
    RICH_BUTTON,
    RICH_BUTTONS,
    ROW,
    RichButtonStyle,
    TABLE,
    URL,
)


def _st():
    from tgstream.handlers import status
    return status


def _check_channel_title(cid: int, title: str):
    display_title = fmt_name(title, 28)
    cid_text = str(cid)
    if cid_text.startswith("-100") and len(cid_text) > 4 and cid_text[4:].isdigit():
        channel_url = f"tg://privatepost?channel={cid_text[4:]}&post=1"
        return CONCAT(URL(display_title, channel_url), " ", CODE(f"({cid})"))
    return CONCAT(B(display_title), " ", CODE(f"({cid})"))


def _build_check_rich(target_cids: list[int] | None = None):
    st = _st()
    controller = st.controller
    ClientManager = st.ClientManager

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

    check_buttons = [
        RICH_BUTTON(
            "🔄 Re-check Access",
            style=RichButtonStyle.PRIMARY,
            callback_data=refresh_cb,
        ),
    ]
    if target_cids is not None and len(channels) == 1:
        check_buttons.append(
            RICH_BUTTON(
                f"📋 {UI_BUTTONS['copy_channel_id']}",
                style=RichButtonStyle.PRIMARY,
                copy_text=CopyTextButton(text=str(channels[0])),
            )
        )
    check_buttons.append(
        RICH_BUTTON(
            "✖ Close",
            style=RichButtonStyle.DANGER,
            callback_data="check_cb:close",
        )
    )

    blocks.extend([
        DIVIDER(),
        RICH_BUTTONS(
            *check_buttons,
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
    st = _st()
    controller = st.controller
    ClientManager = st.ClientManager

    args = (message.text or "").split()
    if len(args) < 2:
        btn = ButtonBuilder()
        btn.data_button(f"🎛 {UI_BUTTONS['control_panel']}", "remote_dashboard", style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", style=ButtonStyle.DANGER)
        return await st.reply_rich(
            message,
            MESSAGE(
                H(f"➕ {UI_BUTTONS['add_channel']}", size=2),
                P(UI_MESSAGES["add_channel_prompt"]),
                PRE("/addchannel -1001234567890\n/addchannel https://t.me/c/1234567890/1", language="text"),
                FOOTER(FOOTER_TG_STREAM_CONTROL),
            ),
            reply_markup=btn.build_menu(2),
        )
    try:
        cid = parse_channel_id_token(args[1])
    except ValueError:
        return await st.reply_rich(
            message,
            MESSAGE(
                H(f"❌ {UI_TITLES['invalid_usage']}", size=3),
                P(UI_MESSAGES["channel_id_or_link"]),
            ),
        )

    if cid in controller.playlist_managers:
        return await st.reply_rich(
            message,
            MESSAGE(
                H(f"ℹ️ {UI_TITLES['already_added']}", size=3),
                P(CONCAT("Channel ", CODE(cid), " is already active.")),
            ),
        )

    status_msg = await st.reply_rich(
        message,
        MESSAGE(
            H(f"⏳ {UI_TITLES['adding_channel']}", size=2),
            QUOTE(CONCAT("Initializing & checking access for ", CODE(cid), "…")),
            FOOTER(FOOTER_TG_STREAM_CONTROL),
        ),
    )
    try:
        await controller.add_channel(cid, start_now=True)
    except Exception as exc:
        err_rich = MESSAGE(
            H(f"❌ {UI_TITLES['add_channel_failed']}", size=2),
            QUOTE(CONCAT("Could not add ", CODE(cid), ": ", CODE(str(exc)))),
            FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)),
        )
        if status_msg is not None:
            await st.safe_edit(status_msg, err_rich)
        else:
            await st.reply_rich(message, err_rich)
        return

    info = ClientManager.channel_membership.get(cid)
    pm = controller.playlist_managers.get(cid)
    ch_name = fmt_name(
        getattr(pm, "channel_name", None) or (info or {}).get("title") or str(cid),
        28,
    )
    ready_str = f"{len(info['ready_workers'])}/{info['total_workers']} workers ready" if info else "initialized"
    missing = info.get("missing", []) if info else []
    rows = [
        KV_ROW(UI_LABELS["channel"], B(ch_name)),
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
            ROW(CELL(B(UI_LABELS["client"]), header=True), CELL(B("Bot"), header=True), CELL(B("Access"), header=True)),
            _acc_row(UI_LABELS["main_bot"], info["main"]),
            _acc_row(UI_LABELS["helper_bot"], info["helper"]),
        ]
        for wid in sorted(info.get("workers", {}).keys()):
            m_rows.append(_acc_row(f"Worker #{wid}", info["workers"][wid]))
        blocks.append(
            DETAILS(
                "🔎 Show Worker Access",
                [TABLE(UI_TITLES["access_matrix"], m_rows, bordered=True, striped=True, compact=True)],
                is_open=False,
            )
        )
    blocks.append(FOOTER(FOOTER_CHANNEL_CONTROL.format(cid=cid)))
    final_rich = MESSAGE(*blocks)
    btn = ButtonBuilder()
    btn.data_button(f"🎛 {UI_BUTTONS['open_remote']}", f"remote_open:{cid}", style=ButtonStyle.PRIMARY)
    btn.data_button(f"🏠 {UI_BUTTONS['dashboard']}", "remote_dashboard", style=ButtonStyle.PRIMARY)
    btn.copy_button(f"📋 {UI_BUTTONS['copy_channel_id']}", cid, style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "remote_close", "footer", style=ButtonStyle.DANGER)
    markup = btn.build_menu(2, f_cols=1)

    if status_msg is not None:
        await st.safe_edit(status_msg, final_rich, reply_markup=markup)
    else:
        await st.reply_rich(message, final_rich, reply_markup=markup)


ADD_CHANNEL_TIMEOUT = 60
REMOVE_CHANNEL_TIMEOUT = 60
add_channel_sessions: dict[tuple[int, int], dict] = {}
remove_confirm_sessions: dict[tuple[int, int], dict] = {}


def _parse_channel_ids(raw_text: str) -> list[int]:
    """Parse comma- or whitespace-separated channel IDs or `t.me/c/...` links."""
    tokens = [tok.strip() for tok in re.split(r"[\s,]+", raw_text.strip()) if tok.strip()]
    if not tokens:
        raise ValueError("Enter channel IDs as comma- or space-separated whole numbers or t.me/c/... links.")
    ids: list[int] = []
    seen: set[int] = set()
    for tok in tokens:
        cid = parse_channel_id_token(tok)
        if cid not in seen:
            seen.add(cid)
            ids.append(cid)
    return ids


def _cleanup_add_channel_session(key: tuple[int, int]) -> dict | None:
    sess = add_channel_sessions.pop(key, None)
    if not sess:
        return None
    timeout_task = sess.get("timeout_task")
    cur_task = None
    try:
        cur_task = asyncio.current_task()
    except RuntimeError:
        pass
    if timeout_task and not timeout_task.done() and timeout_task is not cur_task:
        timeout_task.cancel()
    client = sess.get("client")
    msg_handler = sess.get("msg_handler")
    if client is not None and msg_handler is not None and hasattr(client, "remove_handler"):
        try:
            client.remove_handler(msg_handler, group=-1)
        except Exception:
            pass
    return sess


def _build_add_channel_prompt(cancel_cb: str, remaining: int = ADD_CHANNEL_TIMEOUT):
    btn = ButtonBuilder()
    btn.data_button(f"❌ {UI_BUTTONS['cancel']}", cancel_cb, style=ButtonStyle.DANGER)
    rich = MESSAGE(
        H(f"➕ {UI_BUTTONS['add_channel']}", size=2),
        P(UI_MESSAGES["add_channel_prompt"]),
        PRE("-1001234567890\nhttps://t.me/c/1234567890/1", language="text"),
        FOOTER(FOOTER_EXPIRES_IN.format(remaining=remaining)),
    )
    return rich, btn.build_menu(1)


async def handle_add_channel_prompt(
    client,
    query: CallbackQuery,
    *,
    back_cb: str,
    add_again_cb: str,
    close_cb: str,
    restore_fn,
) -> None:
    st = _st()
    controller = st.controller
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)

    _cleanup_add_channel_session(key)
    _cleanup_remove_confirm_session(key)
    user_id = query.from_user.id if (query.from_user and not query.from_user.is_bot) else None

    async def on_typed_cids(c, msg: Message):
        active = add_channel_sessions.get(key)
        if not active:
            return
        try:
            cids = _parse_channel_ids(msg.text or "")
        except ValueError as exc:
            err_msg = await st.reply_rich(
                msg,
                MESSAGE(H("❌ Invalid Channel ID", size=3), QUOTE(str(exc))),
            )
            if err_msg is not None:
                asyncio.create_task(st.auto_delete_message(err_msg, stime=5))
            await st.delete_message(msg)
            msg.stop_propagation()
            return

        _cleanup_add_channel_session(key)
        await st.delete_message(msg)

        async with active["edit_lock"]:
            await st.safe_edit(
                active["message"],
                MESSAGE(
                    H("⏳ Adding Channel(s)…", size=2),
                    QUOTE(f"Initializing & checking access for {len(cids)} channel(s)…"),
                    FOOTER(FOOTER_TG_STREAM_CONTROL),
                ),
                reply_markup=None,
            )

        added: list[int] = []
        already: list[int] = []
        failed: list[tuple[int, str]] = []
        for cid in cids:
            if cid in controller.playlist_managers:
                already.append(cid)
                continue
            try:
                await controller.add_channel(cid, start_now=True)
                added.append(cid)
            except Exception as exc:
                failed.append((cid, str(exc)))

        rows = []
        if added:
            rows.append(KV_ROW("✅ Added & Started", CODE(", ".join(str(x) for x in added))))
        if already:
            rows.append(KV_ROW("ℹ️ Already Active", CODE(", ".join(str(x) for x in already))))
        if failed:
            rows.append(KV_ROW("❌ Failed", CODE("; ".join(f"{cid}: {err}" for cid, err in failed))))

        btn = ButtonBuilder()
        btn.data_button(f"➕ {UI_BUTTONS['add_another']}", add_again_cb, style=ButtonStyle.SUCCESS)
        btn.data_button(f"⬅️ {UI_BUTTONS['back']}", back_cb, style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ {UI_BUTTONS['close']}", close_cb, "footer", style=ButtonStyle.DANGER)

        title = "✅ Channel(s) Added" if (added and not failed) else ("⚠️ Channel Add Summary" if failed else "ℹ️ Channel Status")
        async with active["edit_lock"]:
            await st.safe_edit(
                active["message"],
                MESSAGE(
                    H(title, size=2),
                    TABLE(UI_TITLES["channel_add_result"], rows, bordered=True, striped=True, compact=True),
                    FOOTER(FOOTER_TG_STREAM_CONTROL),
                ),
                reply_markup=btn.build_menu(2, f_cols=1),
            )
        msg.stop_propagation()

    async def add_filter(_, __, event):
        if not add_channel_sessions.get(key):
            return False
        if not getattr(event, "text", None) or event.chat.id != chat_id:
            return False
        sender = event.from_user or event.sender_chat
        if user_id and (not sender or sender.id != user_id):
            return False
        return True

    msg_handler = None
    if client is not None and hasattr(client, "add_handler"):
        msg_handler = MessageHandler(on_typed_cids, filters=filters.create(add_filter))
        client.add_handler(msg_handler, group=-1)

    async def _timeout_watcher():
        try:
            while True:
                await asyncio.sleep(1.0)
                if add_channel_sessions.get(key) is not sess:
                    return
                now = monotonic()
                rem = int(sess["expires_at"] - now)
                if rem <= 0:
                    break
                if (now - sess.get("last_tick", 0.0)) < 5.0:
                    continue
                async with sess["edit_lock"]:
                    if add_channel_sessions.get(key) is not sess:
                        return
                    rem_now = max(1, int(sess["expires_at"] - monotonic()))
                    try:
                        rich_tick, markup_tick = _build_add_channel_prompt(back_cb, rem_now)
                        await st.safe_edit(query.message, rich_tick, reply_markup=markup_tick)
                    except Exception:
                        pass
                    sess["last_tick"] = monotonic()
        except asyncio.CancelledError:
            return
        if add_channel_sessions.get(key) is sess:
            _cleanup_add_channel_session(key)
            async with sess["edit_lock"]:
                try:
                    await restore_fn()
                except Exception:
                    pass

    sess = {
        "client": client,
        "message": query.message,
        "msg_handler": msg_handler,
        "edit_lock": asyncio.Lock(),
        "expires_at": monotonic() + ADD_CHANNEL_TIMEOUT,
        "last_tick": monotonic(),
        "timeout_task": None,
    }
    add_channel_sessions[key] = sess

    async with sess["edit_lock"]:
        rich, markup = _build_add_channel_prompt(back_cb, ADD_CHANNEL_TIMEOUT)
        await st.safe_edit(query.message, rich, reply_markup=markup)
        sess["last_tick"] = monotonic()
    sess["timeout_task"] = asyncio.create_task(_timeout_watcher())


def _build_remove_list_rich():
    st = _st()
    controller = st.controller
    channels = list(controller.playlist_managers.items())
    if not channels:
        return MESSAGE(
            H("📭 No Channels", size=2),
            P(UI_MESSAGES["no_channels_available"]),
            FOOTER(FOOTER_TG_STREAM_CONTROL),
        )

    rows = [
        ROW(
            CELL(B(UI_LABELS["channel"]), header=True),
            CELL(B(UI_LABELS["channel_id"]), header=True),
            CELL(B(UI_LABELS["videos"]), header=True),
        )
    ]
    for cid, pm in channels:
        ch_name = fmt_name(getattr(pm, "channel_name", None) or str(cid), 24)
        vids = len(getattr(pm, "playlist", []) or [])
        rows.append(ROW(CELL(ch_name), CELL(CODE(cid)), CELL(CODE(vids))))

    return MESSAGE(
        H(f"🗑 {UI_BUTTONS['remove_channel']}", size=2),
        P(UI_MESSAGES["remove_channel_select"]),
        TABLE(UI_TITLES["configured_channels"], rows, bordered=True, striped=True, compact=True),
        FOOTER(FOOTER_TG_STREAM_CONTROL),
    )


def _build_remove_list_keyboard(
    prefix: str = "removech_cb",
    back_cb: str | None = None,
):
    st = _st()
    controller = st.controller
    btn = ButtonBuilder()
    for cid, pm in controller.playlist_managers.items():
        ch_name = fmt_name(getattr(pm, "channel_name", None) or str(cid), 20)
        btn.data_button(
            f"🗑 {ch_name} ({cid})",
            f"{prefix}:ask:{cid}",
            style=ButtonStyle.DANGER,
        )
    if back_cb:
        btn.data_button(f"⬅️ {UI_BUTTONS['back']}", back_cb, "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", f"{prefix}:refresh", "footer", style=ButtonStyle.PRIMARY)
    btn.data_button(f"✖ {UI_BUTTONS['close']}", f"{prefix}:close", "footer", style=ButtonStyle.DANGER)
    return btn.build_menu(1, f_cols=3)


def _cleanup_remove_confirm_session(key: tuple[int, int]) -> None:
    entry = remove_confirm_sessions.pop(key, None)
    if not entry:
        return
    task = entry.get("task") if isinstance(entry, dict) else entry
    cur_task = None
    try:
        cur_task = asyncio.current_task()
    except RuntimeError:
        pass
    if task and not task.done() and task is not cur_task:
        task.cancel()


def _schedule_remove_confirm_timeout(
    key: tuple[int, int],
    on_timeout,
    *,
    message=None,
    cid: int | None = None,
    markup=None,
    timeout: int = REMOVE_CHANNEL_TIMEOUT,
) -> None:
    _cleanup_add_channel_session(key)
    _cleanup_remove_confirm_session(key)
    st = _st()
    expires_at = monotonic() + timeout
    last_tick = monotonic()
    edit_lock = asyncio.Lock()

    async def _watcher():
        nonlocal last_tick
        try:
            while True:
                await asyncio.sleep(1.0)
                if remove_confirm_sessions.get(key) is not entry:
                    return
                now = monotonic()
                rem = int(expires_at - now)
                if rem <= 0:
                    break
                if (now - last_tick) < 5.0:
                    continue
                async with edit_lock:
                    if remove_confirm_sessions.get(key) is not entry:
                        return
                    rem_now = max(1, int(expires_at - monotonic()))
                    if message is not None and cid is not None:
                        try:
                            await st.safe_edit(
                                message,
                                _build_remove_confirm_rich(cid, rem_now),
                                reply_markup=markup,
                            )
                        except Exception:
                            pass
                    last_tick = monotonic()
        except asyncio.CancelledError:
            return
        if remove_confirm_sessions.get(key) is entry:
            remove_confirm_sessions.pop(key, None)
            async with edit_lock:
                try:
                    await on_timeout()
                except Exception:
                    pass

    entry = {"task": None, "edit_lock": edit_lock}
    remove_confirm_sessions[key] = entry
    entry["task"] = asyncio.create_task(_watcher())


def _build_remove_confirm_rich(cid: int, remaining: int = REMOVE_CHANNEL_TIMEOUT):
    st = _st()
    pm = st.controller.playlist_managers.get(cid)
    ch_name = fmt_name(getattr(pm, "channel_name", None) or str(cid), 28)
    return MESSAGE(
        H(f"⚠️ {UI_TITLES['remove_channel_confirm']}", size=2),
        TABLE(
            "Channel Details",
            [
                KV_ROW(UI_LABELS["channel"], B(ch_name)),
                KV_ROW(UI_LABELS["channel_id"], CODE(cid)),
            ],
            bordered=True,
            compact=True,
        ),
        QUOTE(UI_MESSAGES["remove_channel_confirm"]),
        FOOTER(FOOTER_EXPIRES_IN.format(remaining=remaining)),
    )


def _build_remove_confirm_keyboard(cid: int, prefix: str = "removech_cb"):
    btn = ButtonBuilder()
    btn.data_button(f"✅ {UI_BUTTONS['yes_remove']}", f"{prefix}:yes:{cid}", style=ButtonStyle.DANGER)
    btn.data_button(f"❌ {UI_BUTTONS['cancel']}", f"{prefix}:refresh", style=ButtonStyle.PRIMARY)
    btn.copy_button(f"📋 {UI_BUTTONS['copy_channel_id']}", cid, style=ButtonStyle.PRIMARY)
    return btn.build_menu(2)


def _build_removed_rich(cid: int):
    return MESSAGE(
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
    )


@new_task
async def removechannel_cmd(_, message: Message):
    st = _st()
    controller = st.controller

    args = (message.text or "").split()
    if len(args) < 2:
        if not controller.playlist_managers:
            return await st.reply_rich(message, _build_remove_list_rich())
        return await st.reply_rich(
            message,
            _build_remove_list_rich(),
            reply_markup=_build_remove_list_keyboard(),
        )
    try:
        cid = parse_channel_id_token(args[1])
    except ValueError:
        return await st.reply_rich(message, MESSAGE(H("❌ Invalid Channel ID", size=3), P("Channel ID must be numeric or a t.me/c/... link.")))

    if not await controller.remove_channel(cid):
        return await st.reply_rich(message, MESSAGE(H("❌ Not Found", size=3), P(CONCAT("Channel ", CODE(cid), " is not registered."))))

    await st.reply_rich(message, _build_removed_rich(cid))


@new_task
async def removechannel_callback(_, query: CallbackQuery):
    st = _st()
    controller = st.controller
    user_id = query.from_user.id if query.from_user else None
    if not CustomFilters.is_owner(user_id):
        await query.answer(UI_TOASTS["owner_only"], show_alert=True)
        return

    key = (query.message.chat.id, query.message.id)
    data = query.data or ""
    if data == "removech_cb:close":
        _cleanup_remove_confirm_session(key)
        await query.answer("Closed.")
        await st.delete_message(query.message)
        return

    if data == "removech_cb:refresh":
        _cleanup_remove_confirm_session(key)
        await query.answer("🔄 Refreshed.")
        markup = _build_remove_list_keyboard() if controller.playlist_managers else None
        await st.safe_edit(query.message, _build_remove_list_rich(), reply_markup=markup)
        return

    if data.startswith("removech_cb:ask:"):
        try:
            cid = int(data.split(":", 2)[2])
        except ValueError:
            await query.answer("⚠️ Invalid channel ID.", show_alert=True)
            return
        if cid not in controller.playlist_managers:
            await query.answer(UI_MESSAGES["channel_unavailable"], show_alert=True)
            markup = _build_remove_list_keyboard() if controller.playlist_managers else None
            await st.safe_edit(query.message, _build_remove_list_rich(), reply_markup=markup)
            return
        await query.answer()

        async def _on_timeout():
            markup = _build_remove_list_keyboard() if controller.playlist_managers else None
            await st.safe_edit(query.message, _build_remove_list_rich(), reply_markup=markup)

        confirm_markup = _build_remove_confirm_keyboard(cid)
        _schedule_remove_confirm_timeout(
            key,
            _on_timeout,
            message=query.message,
            cid=cid,
            markup=confirm_markup,
        )
        await st.safe_edit(
            query.message,
            _build_remove_confirm_rich(cid),
            reply_markup=confirm_markup,
        )
        return

    if data.startswith("removech_cb:yes:"):
        _cleanup_remove_confirm_session(key)
        try:
            cid = int(data.split(":", 2)[2])
        except ValueError:
            await query.answer("⚠️ Invalid channel ID.", show_alert=True)
            return
        if not await controller.remove_channel(cid):
            await query.answer(UI_MESSAGES["channel_unavailable"], show_alert=True)
        else:
            await query.answer(f"🗑 Removed {cid}")
        btn = ButtonBuilder()
        if controller.playlist_managers:
            btn.data_button(f"⬅️ {UI_BUTTONS['channels']}", "removech_cb:refresh", style=ButtonStyle.PRIMARY)
        btn.data_button(f"✖ {UI_BUTTONS['close']}", "removech_cb:close", style=ButtonStyle.DANGER)
        await st.safe_edit(
            query.message,
            _build_removed_rich(cid),
            reply_markup=btn.build_menu(2),
        )
        return

    await query.answer()


@new_task
async def check_cmd(_, message: Message):
    st = _st()
    controller = st.controller
    ClientManager = st.ClientManager

    args = (message.text or "").split()[1:]
    target_cids: list[int] | None = None
    if args:
        try:
            target_cids = list(dict.fromkeys(parse_channel_id_token(a) for a in args))
        except ValueError:
            return await st.reply_rich(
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

    await st.reply_rich(message, _build_check_rich(target_cids))


@new_task
async def check_callback(_, query: CallbackQuery):
    st = _st()
    controller = st.controller
    ClientManager = st.ClientManager

    if query.data == "check_cb:close":
        await query.answer("Closed.")
        await st.delete_message(query.message)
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
        await st.safe_edit(query.message, _build_check_rich(target_cids), reply_markup=None)
        return
    await query.answer()
