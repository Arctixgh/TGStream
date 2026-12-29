from datetime import datetime
from pyrogram import raw, types
from pyrogram.enums import BlockAlignment, RichButtonStyle
from pyrogram.errors import MessageIdInvalid, MessageNotModified


# ================= RICH TEXT BASE =================

def RT(text):
    """Create a raw RichText object accepted by Pyrogram 3.1.7 InputRichBlock*."""
    if isinstance(text, raw.core.TLObject):
        return text
    if isinstance(text, (list, tuple)):
        return raw.types.TextConcat(texts=[RT(item) for item in text])
    return raw.types.TextPlain(text=str(text))


def CONCAT(*parts):
    """Concatenate multiple RichText items or strings inline."""
    return raw.types.TextConcat(texts=[RT(part) for part in parts])


def _BLOCK_TEXT(text):
    """Ensure block-level RichText is wrapped in TextConcat, matching Pyrogram _to_rich_text."""
    rt = RT(text)
    if isinstance(rt, raw.types.TextConcat):
        return rt
    return raw.types.TextConcat(texts=[rt])


# ================= TEXT STYLES =================

def B(text):
    """Bold."""
    return raw.types.TextBold(text=RT(text))


def I(text):
    """Italic."""
    return raw.types.TextItalic(text=RT(text))


def U(text):
    """Underline."""
    return raw.types.TextUnderline(text=RT(text))


def S(text):
    """Strikethrough."""
    return raw.types.TextStrike(text=RT(text))


def CODE(text):
    """Inline code."""
    return raw.types.TextFixed(text=RT(text))


def MARK(text):
    """Marked text."""
    return raw.types.TextMarked(text=RT(text))


def SPOILER(text):
    """Spoiler text."""
    return raw.types.TextSpoiler(text=RT(text))


def SUB(text):
    """Subscript."""
    return raw.types.TextSubscript(text=RT(text))


def SUP(text):
    """Superscript."""
    return raw.types.TextSuperscript(text=RT(text))


# ================= LINKS & REFERENCES =================

def URL(text, url, webpage_id=0):
    return raw.types.TextUrl(text=RT(text), url=url, webpage_id=webpage_id)


def EMAIL(text, email):
    return raw.types.TextEmail(text=RT(text), email=email)


def ANCHOR(text, name):
    return raw.types.TextAnchor(text=RT(text), name=name)


def ANCHOR_LINK(text, anchor_name):
    return raw.types.TextUrl(text=RT(text), url=f"#{anchor_name}", webpage_id=0)


def REFERENCE(text, name):
    return raw.types.TextAnchor(text=RT(text), name=name)


def REFERENCE_LINK(text, reference_name):
    return raw.types.TextUrl(text=RT(text), url=f"#{reference_name}", webpage_id=0)


# ================= TELEGRAM ENTITIES =================

def MENTION(text, username=None):
    uname = str(username or text).lstrip("@")
    display = str(text) if str(text).startswith("@") else f"@{uname}"
    return raw.types.TextUrl(text=RT(display), url=f"https://t.me/{uname}", webpage_id=0)


def TEXT_MENTION(text, user):
    user_id = user.id if hasattr(user, "id") else int(user)
    return raw.types.TextMentionName(text=RT(text), user_id=user_id)


def COMMAND(text, command=None):
    return raw.types.TextBotCommand(text=RT(text))


def HASHTAG(text, hashtag=None):
    return raw.types.TextHashtag(text=RT(text))


def CASHTAG(text, cashtag=None):
    return raw.types.TextCashtag(text=RT(text))


# ================= SPECIAL TEXT =================

def DATETIME(text, date, date_time_format=None):
    ts = int(date.timestamp()) if isinstance(date, datetime) else int(date)
    fmt = date_time_format or ""
    return raw.types.TextDate(
        text=RT(text),
        date=ts,
        relative=("r" in fmt) or None,
        day_of_week=("w" in fmt) or None,
        short_date=("d" in fmt) or None,
        long_date=("D" in fmt) or None,
        short_time=("t" in fmt) or None,
        long_time=("T" in fmt) or None,
    )


def PHONE(text, phone_number):
    return raw.types.TextPhone(text=RT(text), phone=phone_number)


def BANK_CARD(text, number=None):
    return raw.types.TextBankCard(text=RT(text))


def TON_ADDRESS(text, address=None):
    return raw.types.TextTonAddress(text=RT(text))


def DIFF(new_text, old_text):
    return raw.types.TextDiff(text=RT(new_text), old_text=RT(old_text))


def MATH(expression):
    return raw.types.TextMath(source=str(expression))


def IMAGE(document_id, width, height):
    return raw.types.TextImage(
        document_id=int(document_id),
        w=int(width),
        h=int(height),
    )


def CUSTOM_EMOJI(custom_emoji_id, alternative_text=""):
    return raw.types.TextCustomEmoji(
        document_id=int(custom_emoji_id),
        alt=str(alternative_text),
    )


# ================= NESTED STYLE HELPER =================

def STYLE(text, *styles):
    """
    Apply multiple styles.
    Example: STYLE("Hello", B, I, U)
    """
    result = RT(text)

    for style in reversed(styles):
        result = style(result)

    return result


# ================= BLOCK HELPERS =================

def P(text):
    return types.InputRichBlockParagraph(text=_BLOCK_TEXT(text))


def H(text, size=2):
    return types.InputRichBlockSectionHeading(text=_BLOCK_TEXT(text), size=size)


def PRE(text, language="text"):
    return types.InputRichBlockPreformatted(text=_BLOCK_TEXT(text), language=language)


def PHOTO(photo, caption=None, has_spoiler=None, url=None):
    if isinstance(photo, int):
        return types.InputRichBlockPhoto(
            photo_id=photo,
            caption=_BLOCK_TEXT(caption) if caption is not None else None,
            has_spoiler=has_spoiler,
            url=url,
        )
    return types.InputRichBlockPhoto(
        photo=photo,
        caption=_BLOCK_TEXT(caption) if caption is not None else None,
        has_spoiler=has_spoiler,
        url=url,
    )


def DIVIDER():
    return types.InputRichBlockDivider()


def QUOTE(text, credit=None):
    return types.InputRichBlockPullQuotation(
        text=_BLOCK_TEXT(text),
        credit=_BLOCK_TEXT(credit) if credit is not None else None,
    )


def BLOCKQUOTE(blocks, credit=None):
    return types.InputRichBlockBlockQuotation(
        blocks=list(blocks),
        credit=_BLOCK_TEXT(credit) if credit is not None else None,
    )


def EXPANDABLE_QUOTE(text, credit=None):
    return types.InputRichBlockExpandableBlockQuotation(
        text=_BLOCK_TEXT(text),
        credit=_BLOCK_TEXT(credit) if credit is not None else None,
    )


def LIST_ITEM(text=None, blocks=None, has_checkbox=None, is_checked=None):
    return types.InputRichBlockListItem(
        blocks=list(blocks) if blocks is not None else None,
        text=_BLOCK_TEXT(text) if text is not None else None,
        has_checkbox=has_checkbox,
        is_checked=is_checked,
    )


def LIST(items, ordered=None):
    return types.InputRichBlockList(items=list(items), ordered=ordered)


def CELL(
    text,
    header=None,
    align_center=None,
    align_right=None,
    valign_middle=None,
    valign_bottom=None,
    colspan=None,
    rowspan=None,
):
    return types.InputRichBlockTableCell(
        text=_BLOCK_TEXT(text),
        header=header,
        align_center=align_center,
        align_right=align_right,
        valign_middle=valign_middle,
        valign_bottom=valign_bottom,
        colspan=colspan,
        rowspan=rowspan,
    )


def ROW(*cells):
    """Build a table row from CELL objects."""
    return list(cells)


def KV_ROW(label, value):
    """Build a two-column key/value row for rich status tables."""
    return [CELL(B(label), header=True), CELL(value)]


def TABLE(title, rows, bordered=None, striped=None, compact=None):
    return types.InputRichBlockTable(
        title=_BLOCK_TEXT(title),
        rows=rows,
        bordered=bordered,
        striped=striped,
        compact=compact,
    )


def DETAILS(summary, blocks, is_open=None):
    return types.InputRichBlockDetails(
        summary=_BLOCK_TEXT(summary),
        blocks=list(blocks),
        is_open=is_open,
    )


def FOOTER(text):
    return types.InputRichBlockFooter(text=_BLOCK_TEXT(text))


def RICH_BUTTON(
    text,
    style=RichButtonStyle.DEFAULT,
    url=None,
    callback_data=None,
    copy_text=None,
    disabled=None,
):
    return types.RichMessageButton(
        text=text,
        style=style,
        url=url,
        callback_data=callback_data,
        copy_text=copy_text,
        disabled=disabled,
    )


def RICH_BUTTONS(*buttons, align=BlockAlignment.CENTER):
    return types.InputRichBlockButtons(buttons=list(buttons), align=align)


# ================= RICH MESSAGE =================

def MESSAGE(*blocks):
    return types.InputRichMessage(blocks=list(blocks))


# ================= SEND / REPLY / EDIT HELPERS =================

async def reply_rich(message, content, reply_markup=None):
    """Reply with an InputRichMessage (or plain HTML string fallback)."""
    if isinstance(content, types.InputRichMessage):
        return await message.reply_rich(content, reply_markup=reply_markup)
    return await message.reply_text(content, reply_markup=reply_markup)


async def edit_rich(message, content, reply_markup=object):
    """Edit a message safely with an InputRichMessage (or plain HTML string)."""
    try:
        if isinstance(content, types.InputRichMessage):
            return await message.edit_text(rich_text=content, reply_markup=reply_markup)
        return await message.edit_text(content, reply_markup=reply_markup)
    except (MessageIdInvalid, MessageNotModified):
        return None


async def edit_rich_by_id(client, chat_id, message_id, content, reply_markup=object):
    """Edit a message by chat_id and message_id with an InputRichMessage (or plain HTML)."""
    try:
        if isinstance(content, types.InputRichMessage):
            return await client.edit_message_text(
                chat_id,
                message_id,
                rich_text=content,
                reply_markup=reply_markup,
            )
        return await client.edit_message_text(
            chat_id,
            message_id,
            content,
            reply_markup=reply_markup,
        )
    except (MessageIdInvalid, MessageNotModified):
        return None


async def send_rich(client, chat_id, content, reply_markup=None):
    """Send an InputRichMessage (or plain HTML string) via client."""
    if isinstance(content, types.InputRichMessage):
        return await client.send_message(chat_id, rich_text=content, reply_markup=reply_markup)
    return await client.send_message(chat_id, content, reply_markup=reply_markup)


async def send_user_text(client, chat_id, text: str):
    """Send a text/HTML message from a user session (e.g. to Saved Messages 'me')."""
    return await client.send_message(chat_id, text, disable_web_page_preview=True)


async def send_user_rich(client, chat_id, rich_content, fallback_html: str) -> str:
    """Send an InputRichMessage from a user session, falling back to HTML if rejected."""
    try:
        await send_rich(client, chat_id, rich_content)
        return "rich"
    except Exception:
        await client.send_message(chat_id, fallback_html, disable_web_page_preview=True)
        return "html"
