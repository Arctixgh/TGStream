from pyrogram.enums import ButtonStyle

from tgstream import handler_dict
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import new_task, event_handler, is_media
from tgstream.utils.rich_styles import CODE, CONCAT, H, MESSAGE, P, reply_rich


@new_task
async def name_handler(client, message):
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else None

    qm = await reply_rich(
        message,
        MESSAGE(
            H("👤 Name Prompt", size=3),
            P("Send me your name:"),
        ),
    )

    async def process(client, msg):
        await reply_rich(
            message,
            MESSAGE(
                H("✅ Received", size=3),
                P(CONCAT("Your name is: ", CODE(msg.text))),
            ),
        )
        handler_dict[chat_id] = False

        try:
            await qm.delete()
        except Exception:
            pass

        try:
            await msg.delete()
        except Exception:
            pass

    async def on_timeout():
        await reply_rich(
            message,
            MESSAGE(
                H("⏰ Timeout", size=3),
                P("No response received. Try again."),
            ),
        )
        try:
            await qm.delete()
        except Exception:
            pass

    await event_handler(
        client,
        qm,
        process,
        on_timeout,
        text=True,
        allow_callback=False,
        timeout=30,
        user_id=uid,
    )


@new_task
async def upload_handler(client, message):
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else None

    qm = await reply_rich(
        message,
        MESSAGE(
            H("📄 Upload Media / File", size=3),
            P("Send any document, video, photo, or audio:"),
        ),
    )

    async def process(client, msg):
        media_obj = is_media(msg)
        if media_obj:
            label = getattr(media_obj, "file_name", None) or getattr(media_obj, "file_unique_id", "media")
            await reply_rich(
                msg,
                MESSAGE(
                    H("✅ File Received", size=3),
                    P(CODE(label)),
                ),
            )
        handler_dict[chat_id] = False
        try:
            await msg.delete()
        except Exception:
            pass

    async def on_timeout():
        await reply_rich(
            message,
            MESSAGE(
                H("⏰ Upload Timed Out", size=3),
                P("No file was sent in time."),
            ),
        )

    await event_handler(
        client,
        qm,
        process,
        on_timeout,
        text=False,
        document=True,
        photo=True,
        video=True,
        media=True,
        allow_callback=False,
        user_id=uid,
    )


@new_task
async def confirm_handler(client, message):
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else None

    btn = ButtonBuilder()
    btn.data_button("✅ Yes", "yes", style=ButtonStyle.SUCCESS)
    btn.data_button("❌ No", "no", style=ButtonStyle.DANGER)
    kb = btn.build_menu(b_cols=2)

    qm = await reply_rich(
        message,
        MESSAGE(
            H("⚠️ Confirm", size=3),
            P("Are you sure?"),
        ),
        reply_markup=kb,
    )

    async def process(client, cb):
        if cb.data == "yes":
            await reply_rich(cb.message, MESSAGE(P("✅ Confirmed")))
        else:
            await reply_rich(cb.message, MESSAGE(P("❌ Cancelled")))

        handler_dict[chat_id] = False

    async def on_timeout():
        await reply_rich(message, MESSAGE(P("⏰ No response")))

    await event_handler(
        client,
        qm,
        process,
        on_timeout,
        text=False,
        allow_callback=True,
        user_id=uid,
    )
