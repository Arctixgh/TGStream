import pytz
import logging
from datetime import datetime
from logging import (
    ERROR,
    INFO,
    FileHandler,
    Formatter,
    Logger,
    StreamHandler,
    basicConfig,
    getLogger,
)
from tgstream.config import Telegram


_IST = pytz.timezone("Asia/Kolkata")

# _FMT = "[%(asctime)s] [%(levelname)s] - %(message)s"
_FMT = "[%(asctime)s] [%(levelname)s] %(filename)s:%(lineno)d - %(message)s"
# _FMT = "[%(asctime)s] [%(levelname)s] %(name)s:%(lineno)d - %(message)s"
# _FMT = "[%(asctime)s] [%(levelname)s] %(name)s:%(lineno)d - %(message)s"
# _FMT = "[%(asctime)s] %(levelname)s | %(name)-18s | %(filename)s:%(lineno)d (%(funcName)s) → %(message)s"

_DATEFMT = "%d-%b-%y %I:%M:%S %p"


class ISTFormatter(Formatter):
    """Formats log timestamps in Indian Standard Time (IST / UTC+5:30)."""

    def formatTime(self, record, datefmt=None) -> str:
        dt = datetime.fromtimestamp(record.created, _IST)
        return dt.strftime(datefmt or _DATEFMT)


class TgLogger(Logger):
    def info_debug(self, msg: str, *args, **kwargs):
        log_kwargs = {}
        if "exc_info" in kwargs:
            log_kwargs["exc_info"] = kwargs.pop("exc_info")

        if self.isEnabledFor(logging.DEBUG):
            if kwargs:
                details = " ".join(f"{k}={v}" for k, v in kwargs.items())
                self.debug(f"{msg} | {details}", *args, stacklevel=2, **log_kwargs)
            else:
                self.debug(msg, *args, stacklevel=2, **log_kwargs)
        else:
            self.info(msg, *args, stacklevel=2, **log_kwargs)



logging.setLoggerClass(TgLogger)


_formatter = ISTFormatter(_FMT, _DATEFMT)

_file_handler = FileHandler("log.txt", mode="w", encoding="utf-8")
_file_handler.setFormatter(_formatter)

_stream_handler = StreamHandler()
_stream_handler.setFormatter(_formatter)

basicConfig(
    handlers=[_file_handler, _stream_handler],
    level=Telegram.LOG_LEVEL,
)

getLogger("pyrogram").setLevel(ERROR)
getLogger("pymongo").setLevel(ERROR)
getLogger("pymongo.command").setLevel(ERROR)
getLogger("pymongo.connection").setLevel(ERROR)
getLogger("motor").setLevel(ERROR)
getLogger("asyncio").setLevel(ERROR)
getLogger("uvicorn").setLevel(ERROR)
getLogger("uvicorn.error").setLevel(ERROR)
getLogger("uvicorn.access").setLevel(ERROR)


def get_logger(name: str) -> Logger:
    logger = getLogger(name)
    logger.setLevel(Telegram.LOG_LEVEL)
    return logger


LOGGER = get_logger("tgStream")