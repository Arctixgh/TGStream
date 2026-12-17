from pyrogram.types import InlineKeyboardMarkup
from tgstream.utils.button import Button


class ButtonBuilder:
    def __init__(self):
        self._button = []
        self._header_button = []
        self._footer_button = []

    def _add(self, btn, position=None):
        if not position:
            self._button.append(btn)
        elif position == "header":
            self._header_button.append(btn)
        elif position == "footer":
            self._footer_button.append(btn)

    def url_button(self, key, link, position=None, style=None):
        self._add(Button(text=key, url=link, style=style), position)

    def user_button(self, key, user_id, position=None, style=None):
        self._add(Button(text=key, user_id=int(user_id), style=style), position)

    def data_button(self, key, data, position=None, style=None):
        self._add(Button(text=key, callback_data=data, style=style), position)

    def build_menu(self, b_cols=1, h_cols=8, f_cols=8):
        menu = [
            self._button[i : i + b_cols] for i in range(0, len(self._button), b_cols)
        ]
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
        self._header_button = []
        self._footer_button = []
