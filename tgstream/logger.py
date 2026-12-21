import logging
import os
import re
import shutil
import sys
from datetime import datetime
from logging import (
    ERROR,
    Filter,
    Formatter,
    Logger,
    StreamHandler,
    basicConfig,
    getLogger,
)
from logging.handlers import RotatingFileHandler

import pytz
from tgstream.content import LOG_CHANNEL_LABEL_TEMPLATE

from tgstream.config import Telegram

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_IST = pytz.timezone("Asia/Kolkata")

_FMT = "[%(asctime)s] [%(levelname)s] %(filename)s:%(lineno)d - %(message)s"
_DATEFMT = "%d-%b-%y %I:%M:%S %p"
_COMPACT_DATEFMT = "%H:%M:%S"
_NARROW_COLUMNS = 70

_COMPACT_TAGS = {
    logging.DEBUG: "DBG",
    logging.INFO: "INF",
    logging.WARNING: "WRN",
    logging.ERROR: "ERR",
    logging.CRITICAL: "CRT",
}


def get_terminal_columns(fallback: int = 80) -> int:
    try:
        return shutil.get_terminal_size((fallback, 24)).columns
    except Exception:
        return fallback


def banner_bar(max_width: int = 52, columns: int | None = None) -> str:
    """Return a startup divider bar sized for the current terminal width."""
    cols = get_terminal_columns() if columns is None else columns
    if cols < _NARROW_COLUMNS:
        return "=" * max(16, min(32, cols - 15))
    return "=" * max_width


def format_channel_label(cid: int, name: str | None = None, max_name: int = 32) -> str:
    """Format a channel for logs as `Name (CID)` and fall back to the CID."""
    cid_text = str(cid)
    if name is None:
        try:
            from tgstream import controller

            pm = controller.playlist_managers.get(int(cid))
            name = getattr(pm, "channel_name", None)
        except Exception:
            name = None

        if not name:
            try:
                from tgstream.helpers.tgstream_client import ClientManager

                membership = ClientManager.channel_membership.get(int(cid)) or {}
                name = membership.get("title")
            except Exception:
                name = None

    clean_name = str(name).strip() if name is not None else ""
    if not clean_name or clean_name == cid_text:
        return cid_text

    if len(clean_name) > max_name:
        clean_name = f"{clean_name[: max(1, max_name - 1)].rstrip()}…"
    return LOG_CHANNEL_LABEL_TEMPLATE.format(name=clean_name, cid=cid_text)


_CHANNEL_BRACKET_RE = re.compile(r"\[-100\d+\]")


def enrich_log_channel_ids(text: str) -> str:
    """Replace CID-only log brackets with the shared channel-name/CID label."""
    if not text:
        return text

    def replace(match: re.Match[str]) -> str:
        cid_text = match.group(0)[1:-1]
        try:
            cid = int(cid_text)
        except (TypeError, ValueError):
            return match.group(0)
        return f"[{format_channel_label(cid)}]"

    return _CHANNEL_BRACKET_RE.sub(replace, text)


class ISTFormatter(Formatter):
    """Formats log timestamps in Indian Standard Time (IST / UTC+5:30)."""

    def formatTime(self, record, datefmt=None) -> str:
        dt = datetime.fromtimestamp(record.created, _IST)
        return dt.strftime(datefmt or _DATEFMT)

    def format(self, record: logging.LogRecord) -> str:
        record.message = enrich_log_channel_ids(record.getMessage())
        record.asctime = self.formatTime(record, self.datefmt)
        return self.formatMessage(record)


class ConsoleAdaptiveFormatter(ISTFormatter):
    """
    Uses compact 24h logs on narrow mobile terminals (e.g. Termux < 70 cols)
    and full detailed logs on wide desktop terminals, with no ANSI colors.
    """

    def __init__(self, columns: int | None = None):
        super().__init__(_FMT, _DATEFMT)
        self._fixed_columns = columns

    def format(self, record: logging.LogRecord) -> str:
        cols = (
            self._fixed_columns
            if self._fixed_columns is not None
            else get_terminal_columns()
        )
        if cols >= _NARROW_COLUMNS:
            return super().format(record)

        ts = self.formatTime(record, _COMPACT_DATEFMT)
        tag = _COMPACT_TAGS.get(record.levelno, record.levelname[:3].upper())
        line = f"{ts} [{tag}] {enrich_log_channel_ids(record.getMessage())}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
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


_formatter = ISTFormatter(_FMT, _DATEFMT)
_console_formatter = ConsoleAdaptiveFormatter()


class _WarningVisibilityFilter(Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return Telegram.LOG_LEVEL != "INFO" or record.levelno != logging.WARNING


_file_handler = RotatingFileHandler(
    "log.txt",
    mode="a",
    maxBytes=5 * 1024 * 1024,
    backupCount=1,
    encoding="utf-8",
)
_file_handler.setFormatter(_formatter)
_file_handler.addFilter(_WarningVisibilityFilter())

_stream_handler = StreamHandler()
_stream_handler.setFormatter(_console_formatter)
_stream_handler.addFilter(_WarningVisibilityFilter())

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


def reset_log_file(handler: RotatingFileHandler | None = None) -> None:
    """Truncate the log file and remove stale backups for a fresh run."""
    target = handler or _file_handler
    target.acquire()
    try:
        if target.stream is not None:
            target.stream.close()
            target.stream = None
        with open(target.baseFilename, "w", encoding=target.encoding or "utf-8"):
            pass
        for i in range(1, max(1, target.backupCount) + 1):
            backup = f"{target.baseFilename}.{i}"
            if os.path.exists(backup):
                try:
                    os.remove(backup)
                except OSError:
                    pass
        target.stream = target._open()
    finally:
        target.release()


def get_logger(name: str) -> Logger:
    logger = getLogger(name)
    logger.setLevel(Telegram.LOG_LEVEL)
    return logger


LOGGER = get_logger("tgStream")
