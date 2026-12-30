import re
from pyrogram.types import InlineKeyboardButton as PyroButton
from pyrogram.enums import ButtonStyle

_DANGER_KEYWORDS  = frozenset(["close", "cancel", "delete", "ban", "back", "del", "remove", "stop", "reset", "clear"])
_SUCCESS_KEYWORDS = frozenset(["done", "download", "success", "add", "start", "resume", "yes", "send", "file"])
_DANGER_EMOJI     = frozenset(["❌", "✖", "⬅", "🛑", "💥", "🧹"])
_SUCCESS_EMOJI    = frozenset(["✅", "📥", "➕", "▶"])

_STRIP_VARIATION  = re.compile(r"[\uFE0F\uFE0E]")


def _infer_style(text: str) -> ButtonStyle:
    """Infer a ButtonStyle from the button label."""
    normalized = _STRIP_VARIATION.sub("", text).lower()

    # Check plain-text words (after stripping emoji)
    words = set(re.findall(r"[a-z]+", normalized))
    if words & _DANGER_KEYWORDS:
        return ButtonStyle.DANGER
    if words & _SUCCESS_KEYWORDS:
        return ButtonStyle.SUCCESS

    # Check emoji (after stripping variation selectors)
    stripped_emoji = set(normalized)  # individual chars
    if stripped_emoji & _DANGER_EMOJI:
        return ButtonStyle.DANGER
    if stripped_emoji & _SUCCESS_EMOJI:
        return ButtonStyle.SUCCESS

    return ButtonStyle.PRIMARY


class Button(PyroButton):
    def __init__(
        self,
        text: str,
        *,
        callback_data=None,
        url=None,
        web_app=None,
        login_url=None,
        user_id=None,
        switch_inline_query=None,
        switch_inline_query_current_chat=None,
        callback_game=None,
        requires_password=None,
        pay=None,
        copy_text=None,
        disabled=None,
        icon_custom_emoji_id=None,
        style: ButtonStyle | None = None,
    ):
        resolved_style = style if style is not None else _infer_style(text)
        super().__init__(
            text,
            callback_data=callback_data,
            url=url,
            web_app=web_app,
            login_url=login_url,
            user_id=user_id,
            switch_inline_query=switch_inline_query,
            switch_inline_query_current_chat=switch_inline_query_current_chat,
            callback_game=callback_game,
            requires_password=requires_password,
            pay=pay,
            copy_text=copy_text,
            disabled=disabled,
            icon_custom_emoji_id=icon_custom_emoji_id,
            style=resolved_style,
        )

    def __repr__(self) -> str:
        return f"Button({self.text!r}, style={self.style!r})"