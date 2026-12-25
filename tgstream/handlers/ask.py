from pyrogram.enums import ButtonStyle

from tgstream import handler_dict
from tgstream.utils.button_build import ButtonBuilder
from tgstream.utils.pro import delete_message, new_task, event_handler, is_media
from tgstream.utils.rich_styles import CODE, CONCAT, FOOTER, H, MESSAGE, P, edit_rich, reply_rich
from tgstream.content import FOOTER_EXPIRES_IN, UI_MESSAGES, UI_TITLES, UI_BUTTONS


@new_task
async def name_handler(client, message):
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else None

    def _prompt_rich(remaining: int):
        return MESSAGE(
            H(f"👤 {UI_TITLES['name_prompt']}", size=3),
            P(UI_MESSAGES["send_name"]),
            FOOTER(FOOTER_EXPIRES_IN.format(remaining=remaining)),
        )

    qm = await reply_rich(message, _prompt_rich(30))
    if qm is None:
        return

    async def on_timer(remaining: int):
        await edit_rich(qm, _prompt_rich(remaining))

    async def process(client, msg):
        await reply_rich(
            message,
            MESSAGE(
                H(f"✅ {UI_TITLES['received']}", size=3),
                P(CONCAT("Your name is: ", CODE(msg.text))),
            ),
        )
        handler_dict[chat_id] = False

        await delete_message(qm, msg)

    async def on_timeout():
        await reply_rich(
            message,
            MESSAGE(
                H(f"⏰ {UI_TITLES['timeout']}", size=3),
                P(UI_MESSAGES["name_timeout"]),
            ),
        )
        await delete_message(qm)

    await event_handler(
        client,
        qm,
        process,
        on_timeout,
        text=True,
        allow_callback=False,
        timeout=30,
        timer_callback=on_timer,
        user_id=uid,
    )


@new_task
async def upload_handler(client, message):
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else None

    def _prompt_rich(remaining: int):
        return MESSAGE(
            H(f"📄 {UI_TITLES['upload_media']}", size=3),
            P(UI_MESSAGES["send_upload"]),
            FOOTER(FOOTER_EXPIRES_IN.format(remaining=remaining)),
        )

    qm = await reply_rich(message, _prompt_rich(60))
    if qm is None:
        return

    async def on_timer(remaining: int):
        await edit_rich(qm, _prompt_rich(remaining))

    async def process(client, msg):
        media_obj = is_media(msg)
        if media_obj:
            label = getattr(media_obj, "file_name", None) or getattr(media_obj, "file_unique_id", "media")
            await reply_rich(
                msg,
                MESSAGE(
                    H(f"✅ {UI_TITLES['file_received']}", size=3),
                    P(CODE(label)),
                ),
            )
        handler_dict[chat_id] = False
        await delete_message(msg)

    async def on_timeout():
        await reply_rich(
            message,
            MESSAGE(
                H(f"⏰ {UI_TITLES['upload_timed_out']}", size=3),
                P(UI_MESSAGES["upload_timeout"]),
            ),
        )
        await delete_message(qm)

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
        timeout=60,
        timer_callback=on_timer,
        user_id=uid,
    )


@new_task
async def confirm_handler(client, message):
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else None

    btn = ButtonBuilder()
    btn.data_button(f"✅ {UI_BUTTONS['yes']}", "yes", style=ButtonStyle.SUCCESS)
    btn.data_button(f"❌ {UI_BUTTONS['no']}", "no", style=ButtonStyle.DANGER)
    kb = btn.build_menu(b_cols=2)

    def _prompt_rich(remaining: int):
        return MESSAGE(
            H(f"⚠️ {UI_TITLES['confirm']}", size=3),
            P(UI_MESSAGES["confirm"]),
            FOOTER(FOOTER_EXPIRES_IN.format(remaining=remaining)),
        )

    qm = await reply_rich(message, _prompt_rich(60), reply_markup=kb)
    if qm is None:
        return

    async def on_timer(remaining: int):
        await edit_rich(qm, _prompt_rich(remaining), reply_markup=kb)

    async def process(client, cb):
        if cb.data == "yes":
            await reply_rich(cb.message, MESSAGE(P("✅ Confirmed")))
        else:
            await reply_rich(cb.message, MESSAGE(P("❌ Cancelled")))

        handler_dict[chat_id] = False

    async def on_timeout():
        await edit_rich(qm, MESSAGE(P("⏰ No response")), reply_markup=None)

    await event_handler(
        client,
        qm,
        process,
        on_timeout,
        text=False,
        allow_callback=True,
        timeout=60,
        timer_callback=on_timer,
        user_id=uid,
    )
