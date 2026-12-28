from typing import Literal
from urllib.parse import urlencode


def prismplay_link(action: Literal["stream", "playlist"], media_url: str) -> str:
    return f"prismplay://{action}?{urlencode({'url': media_url})}"
