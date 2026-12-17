import logging
import os
import sys
from datetime import datetime
from logging import (
    ERROR,
    Formatter,
    Logger,
    StreamHandler,
    basicConfig,
    getLogger,
)
from logging.handlers import RotatingFileHandler

import pytz

from tgstream.config import Telegram

try:
    import colorama

    colorama.just_fix_windows_console()
except Exception:
    pass

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_IST = pytz.timezone("Asia/Kolkata")

_FILE_FMT = "[%(asctime)s] [%(levelname)s] %(filename)s:%(lineno)d - %(message)s"
_FILE_DATEFMT = "%d-%b-%y %I:%M:%S %p"
_CONSOLE_DATEFMT = "%d-%b %I:%M:%S %p"

_RESET = "\x1b[0m"
_DIM = "\x1b[90m"
_CYAN = "\x1b[36m"

_LEVEL_STYLES = {
    logging.DEBUG: ("DEBUG", "\x1b[36m", _DIM),
    logging.INFO: ("INFO ", "\x1b[92m", ""),
    logging.WARNING: ("WARN ", "\x1b[93m", "\x1b[93m"),
    logging.ERROR: ("ERROR", "\x1b[91m", "\x1b[91m"),
    logging.CRITICAL: ("CRIT ", "\x1b[1;41;97m", "\x1b[91m"),
}


def _supports_color(stream) -> bool:
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("FORCE_COLOR"):
        return True
    try:
        return bool(stream and stream.isatty())
    except Exception:
        return False


class ISTFormatter(Formatter):
    """Formats log timestamps in Indian Standard Time (IST / UTC+5:30)."""

    def formatTime(self, record, datefmt=None) -> str:
        dt = datetime.fromtimestamp(record.created, _IST)
        return dt.strftime(datefmt or _FILE_DATEFMT)


class ConsoleFormatter(ISTFormatter):
    """Aligned, color-coded terminal log formatter for CMD / Windows Terminal."""

    def __init__(self, use_color: bool = True):
        super().__init__(datefmt=_CONSOLE_DATEFMT)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, _CONSOLE_DATEFMT)
        tag, lvl_color, msg_color = _LEVEL_STYLES.get(
            record.levelno,
            (f"{record.levelname[:5]:<5}", "", ""),
        )
        src = f"{record.filename}:{record.lineno}"
        if len(src) > 26:
            src = "…" + src[-25:]
        src_padded = f"{src:<26}"
        msg = record.getMessage()

        if self.use_color:
            sep = f"{_DIM}│{_RESET}"
            msg_out = f"{msg_color}{msg}{_RESET}" if msg_color else msg
            line = f"{_DIM}{ts}{_RESET} {sep} {lvl_color}{tag}{_RESET} {sep} {_CYAN}{src_padded}{_RESET} {sep} {msg_out}"
        else:
            line = f"{ts} | {tag} | {src_padded} | {msg}"

        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            if self.use_color:
                line = f"{line}\n{_DIM}{exc_text}{_RESET}"
            else:
                line = f"{line}\n{exc_text}"
        elif record.stack_info:
            line = f"{line}\n{self.formatStack(record.stack_info)}"
        return line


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


_file_formatter = ISTFormatter(_FILE_FMT, _FILE_DATEFMT)
_console_formatter = ConsoleFormatter(use_color=_supports_color(sys.stderr))

_file_handler = RotatingFileHandler(
    "log.txt",
    mode="w",
    maxBytes=5 * 1024 * 1024,
    backupCount=2,
    encoding="utf-8",
)
_file_handler.setFormatter(_file_formatter)

_stream_handler = StreamHandler()
_stream_handler.setFormatter(_console_formatter)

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
