import pytz
import asyncio
from time import time
from datetime import datetime
from typing import Dict, Union

timezone = pytz.timezone("Asia/Kolkata")
now = datetime.now(timezone)
StartTime = time()


def get_version() -> str:
    MAJOR = "6"
    MINOR = "8"
    PATCH = "11"
    STATE = ""

    base = f"v{MAJOR}.{MINOR}.{PATCH}"
    return f"{base}-{STATE}" if STATE else base


__version__ = get_version()
__title__ = "TG Stream"
__author__ = "Arctix Inc."
__license__ = "MIT"
__copyright__ = f"Copyright {now.year}, Arctix Inc."

from tgstream.helpers.stream_controller import StreamController

loop = asyncio.get_event_loop()
handler_dict: Dict[int, bool] = {}

controller: StreamController = StreamController(loop)