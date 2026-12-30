from pyrogram.types import CopyTextButton, DisabledButton, InlineKeyboardMarkup
from tgstream.utils.button import Button


class ButtonBuilder:
    def __init__(self):
        self._button = []
        self._row_breaks = set()
        self._header_button = []
        self._footer_button = []

    def _add(self, btn, position=None):
        if not position:
            self._button.append(btn)
        elif position == "header":
            self._header_button.append(btn)
        elif position == "footer":
            self._footer_button.append(btn)

    def new_row(self):
        """Force the next body button onto a new inline keyboard row."""
        if self._button:
            self._row_breaks.add(len(self._button))

    def url_button(self, key, link, position=None, style=None):
        self._add(Button(text=key, url=link, style=style), position)

    def user_button(self, key, user_id, position=None, style=None):
        self._add(Button(text=key, user_id=int(user_id), style=style), position)

    def data_button(self, key, data, position=None, style=None):
        self._add(Button(text=key, callback_data=data, style=style), position)

    def disabled_button(self, key, position=None, style=None):
        self._add(
            Button(text=key, disabled=DisabledButton(), style=style),
            position,
        )

    def copy_button(self, key, text, position=None, style=None):
        self._add(
            Button(
                text=key,
                copy_text=CopyTextButton(text=str(text)),
                style=style,
            ),
            position,
        )

    def build_menu(self, b_cols=1, h_cols=8, f_cols=8):
        if not self._row_breaks:
            menu = [
                self._button[i : i + b_cols] for i in range(0, len(self._button), b_cols)
            ]
        else:
            menu = []
            cur_row = []
            for idx, btn in enumerate(self._button):
                if idx in self._row_breaks and cur_row:
                    menu.append(cur_row)
                    cur_row = []
                cur_row.append(btn)
                if len(cur_row) >= b_cols:
                    menu.append(cur_row)
                    cur_row = []
            if cur_row:
                menu.append(cur_row)
        if self._header_button:
            h_cnt = len(self._header_button)
            if h_cnt > h_cols:
                header_buttons = [
                    self._header_button[i : i + h_cols]
                    for i in range(0, len(self._header_button), h_cols)
                ]
                menu = header_buttons + menu
            else:
                menu.insert(0, self._header_button)
        if self._footer_button:
            if len(self._footer_button) > f_cols:
                [
                    menu.append(self._footer_button[i : i + f_cols])
                    for i in range(0, len(self._footer_button), f_cols)
                ]
            else:
                menu.append(self._footer_button)
        return InlineKeyboardMarkup(menu)

    def reset(self):
        self._button = []
        self._row_breaks.clear()
        self._header_button = []
        self._footer_button = []
