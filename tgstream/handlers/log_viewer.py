"""Runtime log viewer command and callback handlers."""

import os
import re
from datetime import datetime

from pyrogram.types import CallbackQuery, Message

from tgstream.content import FOOTER_LOG_UPDATED, UI_LABELS
from tgstream.handlers.status_formatters import fmt_size
from tgstream.logger import enrich_log_channel_ids
from tgstream.utils.pro import new_task
from tgstream.utils.rich_styles import (
    B,
    BlockAlignment,
    CODE,
    CONCAT,
    FOOTER,
    H,
    I,
    KV_ROW,
    MESSAGE,
    PRE,
    QUOTE,
    RICH_BUTTON,
    RICH_BUTTONS,
    RichButtonStyle,
    TABLE,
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


def _st():
    from tgstream.handlers import status
    return status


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
    st = _st()
    await st.reply_rich(message, _build_log_rich(mode="all", page=0, auto=False))


@new_task
async def log_callback(client, query: CallbackQuery):
    st = _st()
    data = query.data
    chat_id = query.message.chat.id
    msg_id = query.message.id
    key = (chat_id, msg_id)

    if data == "log_cb:close":
        st._cleanup_message(chat_id, msg_id)
        await query.answer("Closed.")
        await st.delete_message(query.message)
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

        st.log_states[key] = (mode, page)
        if parts[1] in ("auto", "auto_on", "auto_off"):
            if parts[1] == "auto":
                auto = st._toggle_log_auto(client, chat_id, msg_id)
            else:
                auto = st._set_message_auto_refresh(
                    st.log_intervals,
                    key,
                    parts[1] == "auto_on",
                    st.auto_refresh_log,
                    client,
                    chat_id,
                    msg_id,
                )
            await query.answer("⏱ Live log refresh ON (3s)" if auto else "⏱ Live log refresh OFF")
        else:
            auto = st._interval_enabled(st.log_intervals, key)
            await query.answer()

        await st.safe_edit(query.message, _build_log_rich(mode=mode, page=page, auto=auto), reply_markup=None)
        return

    await query.answer()
