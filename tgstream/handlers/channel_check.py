"""Channel management & membership inspector (/addchannel, /removechannel, /check)."""

from pyrogram.types import CallbackQuery, Message

from tgstream.content import (
    ALERT_TITLES,
    FOOTER_ALL_ACCESS_ISSUES,
    FOOTER_ALL_ACCESS_OK,
    FOOTER_CHANNEL_CONTROL,
    FOOTER_TG_STREAM_CONTROL,
    UI_LABELS,
    UI_STARTED_AND_SAVED,
    UI_STOPPED_AND_REMOVED,
    UI_TITLES,
)
from tgstream.handlers.status_formatters import fmt_name
from tgstream.utils.pro import new_task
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
    st = _st()
    controller = st.controller
    ClientManager = st.ClientManager

    args = (message.text or "").split()
    if len(args) < 2:
        return await st.reply_rich(
            message,
            MESSAGE(H("❌ Invalid Usage", size=3), PRE("/addchannel <channel_id>", language="text")),
        )
    try:
        cid = int(args[1])
    except ValueError:
        return await st.reply_rich(message, MESSAGE(H("❌ Invalid Channel ID", size=3), P("Channel ID must be numeric.")))

    if cid in controller.playlist_managers:
        return await st.reply_rich(message, MESSAGE(H("ℹ️ Already Added", size=3), P(CONCAT("Channel ", CODE(cid), " is already active."))))

    status_msg = await st.reply_rich(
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
            await st.safe_edit(status_msg, err_rich)
        else:
            await st.reply_rich(message, err_rich)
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
        await st.safe_edit(status_msg, final_rich)
    else:
        await st.reply_rich(message, final_rich)


@new_task
async def removechannel_cmd(_, message: Message):
    st = _st()
    controller = st.controller

    args = (message.text or "").split()
    if len(args) < 2:
        return await st.reply_rich(
            message,
            MESSAGE(H("❌ Invalid Usage", size=3), PRE("/removechannel <channel_id>", language="text")),
        )
    try:
        cid = int(args[1])
    except ValueError:
        return await st.reply_rich(message, MESSAGE(H("❌ Invalid Channel ID", size=3), P("Channel ID must be numeric.")))

    if not await controller.remove_channel(cid):
        return await st.reply_rich(message, MESSAGE(H("❌ Not Found", size=3), P(CONCAT("Channel ", CODE(cid), " is not registered."))))

    await st.reply_rich(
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
    st = _st()
    controller = st.controller
    ClientManager = st.ClientManager

    args = (message.text or "").split()[1:]
    target_cids: list[int] | None = None
    if args:
        try:
            target_cids = list(dict.fromkeys(int(a) for a in args))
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
