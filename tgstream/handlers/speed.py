import time
from pyrogram.types import Message

from tgstream.utils.pro import new_task, parse_telegram_post_link
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.client_speed import run_speed_test
from tgstream.logger import get_logger
from tgstream.content import ALERT_TITLES, UI_BUTTONS

LOGGER = get_logger("tgstream.handlers.speed")
from tgstream.content import UI_TITLES, UI_MESSAGES, UI_LABELS
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.rich_styles import (
    B,
    CELL,
    CODE,
    CONCAT,
    FOOTER,
    H,
    MESSAGE,
    P,
    PRE,
    QUOTE,
    ROW,
    TABLE,
    edit_rich,
    reply_rich,
)


parse_speed_post_link = parse_telegram_post_link


@new_task
async def speed_test_cmd(client, message: Message):
    args = (message.text or "").split()

    if len(args) == 2:
        parsed = parse_speed_post_link(args[1])
        if parsed is None:
            return await reply_rich(
                message,
                MESSAGE(
                    H(f"❌ {UI_TITLES['invalid_usage']}", size=3),
                    P(UI_MESSAGES["provide_speed_ids"]),
                    PRE("/speed -1001234567890 456\n/speed https://t.me/c/1234567890/456", language="text"),
                ),
            )
        chat_id, message_id = parsed
        if isinstance(chat_id, str) and client is not None and hasattr(client, "get_chat"):
            try:
                chat = await client.get_chat(chat_id)
                chat_id = int(chat.id)
            except Exception as exc:
                return await reply_rich(
                    message,
                    MESSAGE(
                        H(f"❌ {UI_TITLES['invalid_usage']}", size=3),
                        QUOTE(f"Could not resolve @{chat_id}: {exc}"),
                    ),
                )
    elif len(args) == 3:
        try:
            chat_id = int(args[1])
            message_id = int(args[2])
        except ValueError:
            return await reply_rich(
                message,
                MESSAGE(
                    H(f"❌ {UI_TITLES['invalid_numbers']}", size=3),
                    P(UI_MESSAGES["speed_ids_must_be_integers"]),
                ),
            )
    else:
        return await reply_rich(
            message,
            MESSAGE(
                H(f"❌ {UI_TITLES['invalid_usage']}", size=3),
                P(UI_MESSAGES["provide_speed_ids"]),
                PRE("/speed -1001234567890 456\n/speed https://t.me/c/1234567890/456", language="text"),
            ),
        )

    msg = await reply_rich(
        message,
        MESSAGE(
            H(f"🚀 {UI_TITLES['live_speed_test']}", size=2),
            P(CONCAT("Testing all active workers on ", CODE(chat_id), " / ", CODE(message_id), "…")),
        ),
    )

    progress_map = {}
    last_edit = 0.0
    finished = False

    async def progress_callback(data):
        nonlocal last_edit
        if finished:
            return

        progress_map[data["client_index"]] = data

        if time.time() - last_edit < 1:
            return

        last_edit = time.time()

        rows = [
            ROW(
                CELL(B(UI_LABELS["client"]), header=True),
                CELL(B(UI_LABELS["dc"]), header=True),
                CELL(B(UI_LABELS["speed"]), header=True),
                CELL(B("Time"), header=True),
            )
        ]
        for r in progress_map.values():
            if r.get("error"):
                spd_txt = "—"
                tm_txt = r["error"]
            else:
                spd_txt = f"{r.get('speed_mbps') or 0} MB/s"
                tm_txt = f"{r.get('time_taken_sec') or 0} s"
            rows.append(ROW(
                CELL(CODE(f"#{r['client_index']}")),
                CELL(CODE(r["dc_id"])),
                CELL(CODE(spd_txt)),
                CELL(CODE(tm_txt)),
            ))

        try:
            if finished:
                return
            await edit_rich(
                msg,
                MESSAGE(
                    H(f"🚀 {UI_TITLES['live_speed_test']}", size=2),
                    TABLE(UI_TITLES["live_worker_throughput"], rows, bordered=True, striped=True, compact=True),
                ),
            )
        except Exception as exc:
            LOGGER.debug("Speed test progress edit skipped: %s", exc)

    results = await run_speed_test(
        chat_id=chat_id,
        message_id=message_id,
        progress_callback=progress_callback
    )
    finished = True

    rows = [
        ROW(
            CELL(B("#"), header=True),
            CELL(B(UI_LABELS["client"]), header=True),
            CELL(B(UI_LABELS["dc"]), header=True),
            CELL(B(UI_LABELS["speed"]), header=True),
            CELL(B(UI_LABELS["time_status"]), header=True),
        )
    ]

    for i, r in enumerate(results, start=1):
        if r.get("error"):
            rows.append(ROW(
                CELL(CODE(i)),
                CELL(CODE(f"#{r.get('client_index', '?')}")),
                CELL(CODE(r.get("dc_id", "?"))),
                CELL(CODE("—")),
                CELL(CODE(r["error"])),
            ))
        else:
            rows.append(ROW(
                CELL(CODE(i)),
                CELL(CODE(f"#{r['client_index']}")),
                CELL(CODE(r["dc_id"])),
                CELL(CODE(f"{r['speed_mbps']} MB/s")),
                CELL(CODE(f"{r['time_taken_sec']} s")),
            ))

    valid = [r for r in results if not r.get("error") and r.get("speed_mbps") is not None]
    if valid:
        best = valid[0]
        summary_block = QUOTE(
            CONCAT("🏆 Best: Client ", B(f"#{best['client_index']}"), " → ", CODE(f"{best['speed_mbps']} MB/s"))
        )
        schedule_log_alert(
            ALERT_TITLES["worker_speed_test"],
            [
                ("Channel", chat_id),
                ("Msg ID", message_id),
                ("Workers", f"{len(valid)}/{len(results)} OK"),
                ("Best", f"#{best['client_index']} ({best['speed_mbps']} MB/s)"),
            ],
            level="INFO",
            key=f"speed:{chat_id}",
            cooldown=30.0,
        )
    else:
        summary_block = QUOTE(f"❌ {UI_MESSAGES['no_speed_results']}")
        schedule_log_alert(
            ALERT_TITLES["worker_speed_test_failed"],
            [("Channel", chat_id), ("Msg ID", message_id), ("Workers", f"0/{len(results)} OK")],
            level="WARNING",
            key=f"speed:{chat_id}",
            cooldown=30.0,
        )

    btn = ButtonBuilder()
    btn.copy_button(f"📋 {UI_BUTTONS['copy_channel_id']}", chat_id)
    btn.copy_button(f"📋 {UI_BUTTONS['copy_message_id']}", message_id)
    await edit_rich(
        msg,
        MESSAGE(
            H(f"✅ {UI_TITLES['speed_test_results']}", size=2),
            TABLE(UI_TITLES["final_benchmark"], rows, bordered=True, striped=True, compact=True),
            summary_block,
            FOOTER(f"Channel {chat_id} • Message {message_id}"),
        ),
        reply_markup=btn.build_menu(2),
    )
