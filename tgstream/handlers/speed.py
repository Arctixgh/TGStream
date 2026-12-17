import time
from pyrogram.types import Message

from tgstream.utils.pro import new_task
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.client_speed import run_speed_test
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


@new_task
async def speed_test_cmd(_, message: Message):
    args = (message.text or "").split()

    if len(args) != 3:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Usage", size=3),
                P("Provide a channel ID and message ID to benchmark:"),
                PRE("/speed -1001234567890 456", language="text"),
            ),
        )

    try:
        chat_id = int(args[1])
        message_id = int(args[2])
    except ValueError:
        return await reply_rich(
            message,
            MESSAGE(
                H("❌ Invalid Numbers", size=3),
                P("Channel ID and Message ID must be integers."),
            ),
        )

    msg = await reply_rich(
        message,
        MESSAGE(
            H("🚀 Live Speed Test", size=2),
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
                CELL(B("Client"), header=True),
                CELL(B("DC"), header=True),
                CELL(B("Speed"), header=True),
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
                    H("🚀 Live Speed Test", size=2),
                    TABLE("Live Worker Throughput", rows, bordered=True, striped=True, compact=True),
                ),
            )
        except Exception:
            pass

    results = await run_speed_test(
        chat_id=chat_id,
        message_id=message_id,
        progress_callback=progress_callback
    )
    finished = True

    rows = [
        ROW(
            CELL(B("#"), header=True),
            CELL(B("Client"), header=True),
            CELL(B("DC"), header=True),
            CELL(B("Speed"), header=True),
            CELL(B("Time / Status"), header=True),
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
            "Worker Speed Test",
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
        summary_block = QUOTE("❌ No successful speed test results.")
        schedule_log_alert(
            "Worker Speed Test Failed",
            [("Channel", chat_id), ("Msg ID", message_id), ("Workers", f"0/{len(results)} OK")],
            level="WARNING",
            key=f"speed:{chat_id}",
            cooldown=30.0,
        )

    await edit_rich(
        msg,
        MESSAGE(
            H("✅ Speed Test Results", size=2),
            TABLE("Final Benchmark", rows, bordered=True, striped=True, compact=True),
            summary_block,
            FOOTER(f"Channel {chat_id} • Message {message_id}"),
        ),
    )
