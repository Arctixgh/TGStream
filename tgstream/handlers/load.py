from pyrogram import Client
from pyrogram.enums import ButtonStyle
from pyrogram.types import (
    Message,
    CallbackQuery
)
from pyrogram.errors import MessageNotModified

from time import time
from tgstream import StartTime
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.content import UI_MESSAGES, UI_TITLES, UI_BUTTONS, UI_TOASTS, UI_LABELS
from tgstream.content import FOOTER_WORKER_LOAD_MONITOR
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import delete_message, new_task, SetInterval, fmt_uptime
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
    ROW,
    TABLE,
    edit_rich,
    reply_rich,
)


dashboard_intervals = {}


async def safe_edit_markup(message, reply_markup=None):
    try:
        await message.edit_reply_markup(reply_markup=reply_markup)
    except MessageNotModified:
        pass


def build_dashboard_text():
    if not ClientManager.multi_clients:
        return MESSAGE(
            H(f"⚖️ {UI_TITLES['client_load_dashboard']}", size=2),
            P(I(f"❌ {UI_MESSAGES['no_active_clients']}")),
        )

    total_load = sum(ClientManager.work_loads.values())

    summary_rows = [
        KV_ROW("Total Clients", CODE(len(ClientManager.multi_clients))),
        KV_ROW("Total Load", CODE(total_load)),
        KV_ROW("Uptime", CODE(fmt_uptime(time() - StartTime))),
    ]

    worker_rows = [
        ROW(
            CELL(B(UI_LABELS["client"]), header=True),
            CELL(B("User"), header=True),
            CELL(B(UI_LABELS["dc"]), header=True),
            CELL(B("Load"), header=True),
            CELL(B(UI_LABELS["status"]), header=True),
        )
    ]

    for cid, client in sorted(
        ClientManager.multi_clients.items(),
        key=lambda x: ClientManager.work_loads.get(x[0], 0),
        reverse=True
    ):
        load = ClientManager.work_loads.get(cid, 0)
        dc = ClientManager.client_dc_map.get(cid, "?")

        me = client.me
        username = f"@{me.username}" if me and me.username else (me.first_name if me and me.first_name else "Unknown")

        if load == 0:
            status = "🟢 Idle"
        elif load < 3:
            status = "🟡 Moderate"
        else:
            status = "🔴 Busy"

        worker_rows.append(ROW(
            CELL(CODE(f"#{cid}")),
            CELL(CODE(username)),
            CELL(CODE(dc)),
            CELL(CODE(load)),
            CELL(status),
        ))

    return MESSAGE(
        H(f"⚖️ {UI_TITLES['client_load_dashboard']}", size=2),
        TABLE("Summary", summary_rows, bordered=True, compact=True),
        TABLE("Workers", worker_rows, bordered=True, striped=True, compact=True),
        FOOTER(FOOTER_WORKER_LOAD_MONITOR),
    )


def get_keyboard(auto=False):
    btn = ButtonBuilder()
    btn.data_button(f"🔄 {UI_BUTTONS['refresh']}", "refresh_load", style=ButtonStyle.PRIMARY)
    btn.data_button(
        f"🟢 {UI_BUTTONS['auto_on']}" if auto else f"⚪ {UI_BUTTONS['auto_off']}",
        "toggle_auto_update",
        style=ButtonStyle.SUCCESS if auto else ButtonStyle.PRIMARY,
    )
    btn.data_button(f"✖ {UI_BUTTONS['close']}", "close_load", position="footer", style=ButtonStyle.DANGER)
    return btn.build_menu(b_cols=2)


async def auto_update(message: Message):
    key = (message.chat.id, message.id)
    try:
        await edit_rich(
            message,
            build_dashboard_text(),
            reply_markup=get_keyboard(auto=True)
        )
    except Exception:
        interval = dashboard_intervals.pop(key, None)
        if interval:
            interval.cancel()


@new_task
async def load_handler(_: Client, message: Message):
    return await reply_rich(
        message,
        build_dashboard_text(),
        reply_markup=get_keyboard()
    )


@new_task
async def refresh_handler(_: Client, query: CallbackQuery):
    key = (query.message.chat.id, query.message.id)
    is_auto = key in dashboard_intervals
    edited = await edit_rich(
        query.message,
        build_dashboard_text(),
        reply_markup=get_keyboard(auto=is_auto),
    )
    if edited is None:
        await query.answer(UI_TOASTS["already_updated"])
        return

    await query.answer(UI_TOASTS["refreshed"])


@new_task
async def toggle_auto_update(_: Client, query: CallbackQuery):
    msg = query.message
    key = (msg.chat.id, msg.id)

    if key in dashboard_intervals:
        interval = dashboard_intervals.pop(key)
        interval.cancel()
        await safe_edit_markup(msg, reply_markup=get_keyboard(auto=False))
        await query.answer(UI_TOASTS["auto_disabled"])
        return

    dashboard_intervals[key] = SetInterval(15, auto_update, msg)
    await safe_edit_markup(msg, reply_markup=get_keyboard(auto=True))
    await query.answer(UI_TOASTS["auto_enabled"])


@new_task
async def close_load_handler(_: Client, query: CallbackQuery):
    key = (query.message.chat.id, query.message.id)
    interval = dashboard_intervals.pop(key, None)
    if interval:
        interval.cancel()
    await query.answer("Closed.")
    await delete_message(query.message)
