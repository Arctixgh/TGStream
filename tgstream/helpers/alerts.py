import asyncio
from datetime import datetime
from time import monotonic
from typing import Dict, Optional, Sequence, Tuple

from tgstream import __title__, __version__, timezone
from tgstream.config import Telegram
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.utils.rich_styles import B, CODE, CONCAT, FOOTER, H, KV_ROW, MESSAGE, TABLE, send_rich

LOGGER = get_logger("tgstream.alerts")

_ALERT_ICONS = {
    "INFO": "ℹ️",
    "WARNING": "⚠️",
    "ERROR": "🚨",
    "CRITICAL": "🔥",
}

_last_sent: Dict[str, float] = {}
_background_tasks: set[asyncio.Task] = set()


def _target_chat_id() -> int:
    return Telegram.LOG_CHANNEL or Telegram.OWNER_ID or 0


def _pick_client():
    return ClientManager.helper or ClientManager.bot


def _is_rate_limited(key: Optional[str], cooldown: float) -> bool:
    if not key or cooldown <= 0:
        return False
    now = monotonic()
    prev = _last_sent.get(key)
    if prev is not None and (now - prev) < cooldown:
        return True
    _last_sent[key] = now
    if len(_last_sent) > 256:
        cutoff = now - 3600.0
        for k in [k for k, ts in _last_sent.items() if ts < cutoff]:
            _last_sent.pop(k, None)
    return False


def build_alert_rich(
    title: str,
    details: Sequence[Tuple[str, object]],
    level: str = "WARNING",
):
    lvl = level.upper()
    icon = _ALERT_ICONS.get(lvl, "📢")
    ts = datetime.now(timezone).strftime("%d-%b %I:%M:%S %p %Z")
    rows = [
        KV_ROW("Severity", CONCAT(icon, " ", B(lvl))),
        KV_ROW("Time", CODE(ts)),
    ]
    for label, val in details:
        rows.append(KV_ROW(label, CODE(val) if not hasattr(val, "write") else val))

    return MESSAGE(
        H(f"{icon} {title}", size=2),
        TABLE(f"{__title__} Alert", rows, bordered=True, striped=True, compact=True),
        FOOTER(f"{__title__} {__version__} • Remote Alert"),
    )


async def send_log_alert(
    title: str,
    details: Sequence[Tuple[str, object]],
    level: str = "WARNING",
    key: Optional[str] = None,
    cooldown: float = 120.0,
    chat_id: Optional[int] = None,
) -> bool:
    """Send a rich alert card to LOG_CHANNEL (falling back to OWNER_ID) with cooldown."""
    target = chat_id if chat_id is not None else _target_chat_id()
    client = _pick_client()
    if not target or not client:
        return False
    if _is_rate_limited(key, cooldown):
        return False

    try:
        rich_msg = build_alert_rich(title, details, level=level)
        await send_rich(client, target, rich_msg)
        return True
    except Exception as e:
        LOGGER.debug(f"Failed sending remote alert ({title}): {e}")
        return False


def schedule_log_alert(
    title: str,
    details: Sequence[Tuple[str, object]],
    level: str = "WARNING",
    key: Optional[str] = None,
    cooldown: float = 120.0,
) -> None:
    """Schedule send_log_alert in the background without blocking callers."""
    if not _target_chat_id() or not _pick_client():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(
        send_log_alert(title, details, level=level, key=key, cooldown=cooldown)
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
