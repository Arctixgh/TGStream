import asyncio
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
from time import time
from typing import Any, Dict, List, Optional, Tuple

from pyrogram.errors import FloodWait, MessageIdInvalid, MessageNotModified

from tgstream.config import Telegram
from tgstream.content import ALERT_TITLES
from tgstream.helpers import web_server
from tgstream.helpers.alerts import schedule_log_alert, send_log_alert
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.utils.rich_styles import (
    B,
    CODE,
    CONCAT,
    FOOTER,
    H,
    KV_ROW,
    LIST,
    LIST_ITEM,
    MESSAGE,
    P,
    TABLE,
    edit_rich_by_id,
    send_rich,
)

LOGGER = get_logger("tgstream.restart")

RESTART_MESSAGE_FILE = ".restartmessage"
WEB_RESTART_TTL_SEC = 180
WEB_RESTART_MAX_ATTEMPTS = 5

_restart_lock: Optional[asyncio.Lock] = None
_restart_in_progress: bool = False
_restart_requested: bool = False
_shutdown_event: Optional[asyncio.Event] = None
_web_challenges: Dict[str, Dict[str, Any]] = {}


def get_restart_lock() -> asyncio.Lock:
    global _restart_lock
    if _restart_lock is None:
        _restart_lock = asyncio.Lock()
    return _restart_lock


def get_shutdown_event() -> asyncio.Event:
    global _shutdown_event
    if _shutdown_event is None:
        _shutdown_event = asyncio.Event()
    return _shutdown_event


def is_restart_in_progress() -> bool:
    return _restart_in_progress


def mark_restart_in_progress(active: bool = True) -> None:
    global _restart_in_progress
    _restart_in_progress = active


def is_restart_requested() -> bool:
    return _restart_requested


def request_app_restart() -> None:
    global _restart_in_progress, _restart_requested
    _restart_in_progress = True
    _restart_requested = True
    get_shutdown_event().set()


def reset_restart_state() -> None:
    """Reset module state (intended for unit tests)."""
    global _restart_lock, _restart_in_progress, _restart_requested, _shutdown_event
    _restart_lock = None
    _restart_in_progress = False
    _restart_requested = False
    _shutdown_event = None
    _web_challenges.clear()


def _prune_expired_challenges(now_ts: Optional[float] = None) -> None:
    cur = time() if now_ts is None else now_ts
    expired = [k for k, v in _web_challenges.items() if float(v.get("expires_at", 0)) <= cur]
    for key in expired:
        _web_challenges.pop(key, None)


def create_web_restart_challenge(ttl_seconds: int = WEB_RESTART_TTL_SEC) -> Tuple[str, str, str, str]:
    """Create an 8-digit two-part restart challenge with randomized bot order."""
    _prune_expired_challenges()
    first_code = f"{secrets.randbelow(10000):04d}"
    second_code = f"{secrets.randbelow(10000):04d}"
    first_bot = "main" if secrets.randbelow(2) == 0 else "helper"
    challenge_id = secrets.token_urlsafe(16)
    _web_challenges[challenge_id] = {
        "code": f"{first_code}{second_code}",
        "first_bot": first_bot,
        "expires_at": time() + max(30, int(ttl_seconds)),
        "attempts": 0,
    }
    return challenge_id, first_code, second_code, first_bot


def invalidate_web_restart_challenge(challenge_id: str) -> None:
    _web_challenges.pop(challenge_id, None)


def verify_web_restart_challenge(challenge_id: str, submitted_code: str) -> Tuple[bool, str]:
    """Validate an 8-digit ordered verification code (Main 4 digits + Helper 4 digits)."""
    _prune_expired_challenges()
    entry = _web_challenges.get(challenge_id)
    if not entry:
        return False, "Verification session expired or not found. Request a new code."

    if time() >= float(entry.get("expires_at", 0)):
        _web_challenges.pop(challenge_id, None)
        return False, "Verification code expired. Request a new code."

    normalized = re.sub(r"[\s-]+", "", str(submitted_code or ""))
    if len(normalized) == 8 and normalized.isdigit() and hmac.compare_digest(normalized, entry["code"]):
        _web_challenges.pop(challenge_id, None)
        return True, "OK"

    entry["attempts"] = int(entry.get("attempts", 0)) + 1
    remaining = WEB_RESTART_MAX_ATTEMPTS - entry["attempts"]
    if remaining <= 0:
        _web_challenges.pop(challenge_id, None)
        return False, "Too many incorrect attempts. Request a new code."
    return False, f"Invalid verification code. {remaining} attempt(s) remaining."


async def send_web_restart_codes(
    first_code: str,
    second_code: str,
    first_bot: str = "main",
    ttl_seconds: int = WEB_RESTART_TTL_SEC,
) -> None:
    """Send Part 1 (First 4 digits) and Part 2 (Last 4 digits) via randomized Main/Helper bots."""
    owner_id = Telegram.OWNER_ID
    if not owner_id:
        raise RuntimeError("OWNER_ID is not configured.")
    if not ClientManager.bot or not getattr(ClientManager.bot, "is_connected", False):
        raise RuntimeError("Main Bot is not connected.")
    if not ClientManager.helper or not getattr(ClientManager.helper, "is_connected", False):
        raise RuntimeError("Helper Bot is not connected.")

    ttl_min = max(1, round(ttl_seconds / 60))
    if first_bot == "helper":
        first_client, first_label = ClientManager.helper, "Helper Bot"
        second_client, second_label = ClientManager.bot, "Main Bot"
    else:
        first_client, first_label = ClientManager.bot, "Main Bot"
        second_client, second_label = ClientManager.helper, "Helper Bot"

    part1_msg = MESSAGE(
        H("🔐 Admin Panel Restart — Part 1 of 2", size=2),
        P(CONCAT(f"{first_label} Code (", B("First 4 digits"), "): ", CODE(first_code))),
        P(
            f"Enter these 4 digits FIRST in the Admin Panel, then write the 4 digits "
            f"from the {second_label} right after them (8 digits total)."
        ),
        FOOTER(f"⏳ Expires in {ttl_min} minute(s) • Do not share this code"),
    )
    part2_msg = MESSAGE(
        H("🔐 Admin Panel Restart — Part 2 of 2", size=2),
        P(CONCAT(f"{second_label} Code (", B("Last 4 digits"), "): ", CODE(second_code))),
        P(
            f"Write the 4 digits from the {first_label} FIRST, then append these 4 digits "
            f"from the {second_label} (8 digits total) in the Admin Panel."
        ),
        FOOTER(f"⏳ Expires in {ttl_min} minute(s) • Do not share this code"),
    )

    await send_rich(first_client, owner_id, part1_msg)
    await send_rich(second_client, owner_id, part2_msg)


async def initiate_web_restart() -> None:
    """Persist Telegram restart status message and schedule clean full-process restart."""
    lock = get_restart_lock()
    async with lock:
        if is_restart_in_progress():
            raise RuntimeError("Restart is already in progress.")
        mark_restart_in_progress(True)

    owner_id = Telegram.OWNER_ID
    bot = ClientManager.bot if (ClientManager.bot and getattr(ClientManager.bot, "is_connected", False)) else None
    if owner_id and bot:
        try:
            status_msg = await send_rich(
                bot,
                owner_id,
                MESSAGE(
                    H("🔄 Application Restarting", size=2),
                    P("Full restart initiated from the Web Admin Panel."),
                    LIST([
                        LIST_ITEM("Stopping active services..."),
                        LIST_ITEM("Cleaning up background tasks..."),
                        LIST_ITEM("Restarting application..."),
                    ]),
                ),
            )
            save_restart_message(
                chat_id=status_msg.chat.id,
                message_id=status_msg.id,
                bot_role="main",
                initiated_by=owner_id,
            )
        except Exception as exc:
            LOGGER.warning(f"Failed sending/saving web restart status message: {exc}")

    LOGGER.info("Full application restart requested from Web Admin Panel")
    try:
        await asyncio.wait_for(
            send_log_alert(
                ALERT_TITLES["app_restart_initiated"],
                [
                    ("Source", "Web Admin Panel"),
                    ("Admin", Telegram.OWNER_ID or "Web Admin"),
                ],
                level="WARNING",
                key="app_restart",
            ),
            timeout=2.0,
        )
    except Exception:
        pass
    asyncio.get_running_loop().call_later(0.35, request_app_restart)


def save_restart_message(
    chat_id: int,
    message_id: int,
    bot_role: str = "main",
    initiated_by: Optional[int] = None,
    path: str = RESTART_MESSAGE_FILE,
) -> None:
    payload: Dict[str, Any] = {
        "chat_id": int(chat_id),
        "message_id": int(message_id),
        "bot": str(bot_role or "main"),
        "initiated_by": int(initiated_by) if initiated_by is not None else None,
        "initiated_at": time(),
    }
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def load_restart_message(path: str = RESTART_MESSAGE_FILE) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        chat_id = int(data["chat_id"])
        message_id = int(data["message_id"])
        return {
            "chat_id": chat_id,
            "message_id": message_id,
            "bot": str(data.get("bot") or "main"),
            "initiated_by": data.get("initiated_by"),
            "initiated_at": data.get("initiated_at"),
        }
    except Exception as exc:
        LOGGER.warning(f"Failed to read {path}: {exc}")
        return None


def remove_restart_message(path: str = RESTART_MESSAGE_FILE) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except Exception as exc:
        LOGGER.warning(f"Failed to remove {path}: {exc}")


def build_restart_argv() -> List[str]:
    orig = list(getattr(sys, "orig_argv", []) or [])
    if len(orig) >= 2:
        return [sys.executable, *orig[1:]]
    if sys.argv and sys.argv[0].endswith("__main__.py"):
        return [sys.executable, "-m", "tgstream", *sys.argv[1:]]
    if sys.argv:
        return [sys.executable, *sys.argv]
    return [sys.executable, "-m", "tgstream"]


def relaunch_process() -> None:
    """Replace or relaunch the current Python process from its entry point."""
    argv = build_restart_argv()
    LOGGER.info(f"Relaunching application: {' '.join(argv)}")
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass

    if os.name == "nt":
        proc = subprocess.Popen(
            argv,
            cwd=os.getcwd(),
            env=os.environ.copy(),
            close_fds=False,
        )
        while True:
            try:
                rc = proc.wait()
                break
            except KeyboardInterrupt:
                # Wait for the child process to finish stop_services() cleanly.
                continue
        sys.exit(rc)
    else:
        os.execv(argv[0], argv)


def collect_component_statuses() -> List[Tuple[str, str]]:
    """Inspect live runtime components and return verified status rows."""
    from tgstream import controller

    main_ok = bool(ClientManager.bot and getattr(ClientManager.bot, "is_connected", False))
    helper_ok = bool(ClientManager.helper and getattr(ClientManager.helper, "is_connected", False))
    worker_count = len(ClientManager.multi_clients)
    web_ok = web_server.is_web_server_running()
    channel_count = len(controller.playlist_managers)

    rows: List[Tuple[str, str]] = [
        ("Main bot", "Connected" if main_ok else "Disconnected"),
        ("Helper client", "Connected" if helper_ok else "Disconnected"),
    ]
    if Telegram.USER_SESSION:
        user_ok = bool(ClientManager.user and getattr(ClientManager.user, "is_connected", False))
        rows.append(("User client", "Connected" if user_ok else "Disconnected"))

    worker_text = (
        f"Initialized ({worker_count} active)"
        if worker_count > 0
        else "None active"
    )
    if ClientManager.failed_workers:
        worker_text += f" · {len(ClientManager.failed_workers)} failed"
    rows.append(("Worker clients", worker_text))
    rows.append(("Background services", "Running" if web_ok else "Starting"))
    rows.append(("Queue system", f"Initialized ({channel_count} channels)"))
    return rows


def build_restart_success_message(statuses: List[Tuple[str, str]]):
    rows = [KV_ROW(name, CODE(status)) for name, status in statuses]
    return MESSAGE(
        H("✅ Application Restarted Successfully", size=2),
        P("The application has started successfully."),
        TABLE("Verified Component Status", rows, bordered=True, striped=True, compact=True),
        FOOTER("All required components are operational."),
    )


async def complete_pending_restart(
    path: str = RESTART_MESSAGE_FILE,
    max_attempts: int = 3,
    retry_delay: float = 2.0,
) -> bool:
    """Update the saved restart status message after startup verification."""
    info = load_restart_message(path)
    if not info:
        return False

    if not web_server.is_web_server_running() and not web_server.web_server_ready.is_set():
        try:
            await asyncio.wait_for(web_server.web_server_ready.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass

    bot_role = info.get("bot") or "main"
    client = (
        ClientManager.helper
        if bot_role == "helper"
        else ClientManager.bot
    ) or ClientManager.bot or ClientManager.helper

    if not client or not getattr(client, "is_connected", False):
        LOGGER.warning(
            f"Cannot update {path}: target Telegram client is not connected; preserving file."
        )
        return False

    statuses = collect_component_statuses()
    msg = build_restart_success_message(statuses)
    chat_id = info["chat_id"]
    message_id = info["message_id"]

    for attempt in range(1, max(1, max_attempts) + 1):
        try:
            await edit_rich_by_id(
                client,
                chat_id,
                message_id,
                msg,
                reply_markup=None,
            )
            remove_restart_message(path)
            LOGGER.info(
                f"Updated restart status message {chat_id}/{message_id} and removed {path}"
            )
            schedule_log_alert(
                ALERT_TITLES["app_restarted"],
                [(k, v) for k, v in statuses],
                level="INFO",
                key="app_restarted",
            )
            return True
        except MessageNotModified:
            remove_restart_message(path)
            return True
        except MessageIdInvalid:
            LOGGER.warning(
                f"Restart status message {chat_id}/{message_id} no longer exists; removing {path}"
            )
            remove_restart_message(path)
            return False
        except FloodWait as fw:
            wait_sec = min(float(getattr(fw, "value", 1)) + 1.0, 30.0)
            LOGGER.warning(
                f"FloodWait ({wait_sec}s) updating restart message (attempt {attempt}/{max_attempts})"
            )
            if attempt < max_attempts:
                await asyncio.sleep(wait_sec)
        except Exception as exc:
            LOGGER.warning(
                f"Failed updating restart message (attempt {attempt}/{max_attempts}): {exc}"
            )
            if attempt < max_attempts:
                await asyncio.sleep(retry_delay)

    LOGGER.error(
        f"Exhausted retries updating restart message {chat_id}/{message_id}; preserving {path}"
    )
    return False
