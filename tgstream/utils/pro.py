import asyncio
import re
from time import time
from asyncio import gather, sleep as asleep
from pyrogram.file_id import FileId
from traceback import format_exc
from tgstream.logger import get_logger
from tgstream.utils.rich_styles import FOOTER, MESSAGE, P, edit_rich
from pyrogram import Client, enums, raw, filters
from pyrogram.handlers import MessageHandler, CallbackQueryHandler
from pyrogram.errors import MessageDeleteForbidden, MessageIdInvalid, MessageNotModified
from pyrogram.types import Message
from tgstream.helpers.tgstream_client import ClientManager
from typing import Optional
from functools import wraps
from tgstream.content import SEEK_FORMAT_HINT, FOOTER_SECONDS_REMAINING


LOGGER = get_logger("tgstream.utils.pro")


async def delete_message(*args):
    tasks = [msg.delete() for msg in args if isinstance(msg, Message)]
    if not tasks:
        return
    results = await gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, MessageDeleteForbidden):
            continue
        if isinstance(result, Exception):
            LOGGER.error(str(result))


async def auto_delete_message(*args, stime=90):
    await asleep(stime)
    await delete_message(*args)

def is_media(message):
    return next((getattr(message, attr) for attr in ["document", "photo", "video", "audio", "voice", "video_note", "sticker", "animation"] if getattr(message, attr)), None)


def get_video_cover(message):
    media = getattr(message, "video", None) or getattr(message, "document", None)
    if not media:
        return None
    return (
        getattr(media, "cover", None)
        or getattr(media, "video_cover", None)
        or getattr(message, "video_cover", None)
    )


def is_video_document(message) -> bool:
    media = getattr(message, "document", None)
    mime_type = str(getattr(media, "mime_type", "") or "").lower()
    return bool(media and mime_type.startswith("video/"))


def message_has_thumb(message) -> bool:
    media = getattr(message, "video", None) or getattr(message, "document", None)
    if not media:
        return False
    if get_video_cover(message):
        return True
    return bool(getattr(media, "thumbs", None))


def fmt_uptime(seconds: float | int) -> str:
    secs = int(max(0, seconds))
    days, secs = divmod(secs, 86400)
    hours, secs = divmod(secs, 3600)
    minutes, secs = divmod(secs, 60)
    parts = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0 or days > 0:
        parts.append(f"{hours}h")
    if minutes > 0 or hours > 0 or days > 0:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)



def get_thumb_download_target(message):
    cover = get_video_cover(message)
    if cover is not None:
        return cover
    media = getattr(message, "video", None) or getattr(message, "document", None)
    thumbs = getattr(media, "thumbs", None) if media else None
    if thumbs:
        return thumbs[-1]
    return None


async def get_file_ids(client: Client, chat_id: int, message_id: int) -> Optional[FileId]:
    try:
        message = await client.get_messages(chat_id, message_id)
        if message.empty:
            raise FIleNotFound("Message not found or empty")
        
        if media := is_media(message):
            file_id_obj = FileId.decode(media.file_id)
            file_unique_id = media.file_unique_id
            
            setattr(file_id_obj, 'file_name', getattr(media, 'file_name', ''))
            setattr(file_id_obj, 'file_size', getattr(media, 'file_size', 0))
            setattr(file_id_obj, 'mime_type', getattr(media, 'mime_type', ''))
            setattr(file_id_obj, 'unique_id', file_unique_id)
            
            return file_id_obj
        else:
            raise FIleNotFound("No supported media found in message")
    except Exception as e:
        LOGGER.error(f"Error getting file IDs: {e}")
        raise
    


    
class InvalidHash(Exception):
    message = 'Invalid hash!'


class FIleNotFound(Exception):
    message = 'File not found!'
    
    
def new_task(func):
    @wraps(func)
    async def wrapper(*args, **kwargs):
        from tgstream import loop
        loop.create_task(func(*args, **kwargs))
    return wrapper



async def event_handler(
    client,
    query,
    pfunc,
    rfunc,
    *,
    text=True,
    photo=False,
    video=False,
    document=False,
    media=False,
    allow_callback=True,
    timeout=60,
    timer_callback=None,
    user_id=None,
):
    if query is None:
        return

    chat_id = query.message.chat.id if hasattr(query, "message") else query.chat.id
    target_msg_id = (
        query.message.id
        if hasattr(query, "message") and query.message is not None
        else getattr(query, "id", None)
    )

    if user_id is None:
        if hasattr(query, "from_user") and query.from_user and not query.from_user.is_bot:
            user_id = query.from_user.id
        elif hasattr(query, "message") and query.message.from_user and not query.message.from_user.is_bot:
            user_id = query.message.from_user.id

    from tgstream import handler_dict
    state_key = (id(client), chat_id)
    handler_dict[state_key] = True
    # Keep chat_id key synced for legacy callbacks that set handler_dict[chat_id] = False
    handler_dict[chat_id] = True
    start_time = update_time = time()
    handlers = []

    async def message_filter(_, __, event):
        user = event.from_user or event.sender_chat

        if not user or event.chat.id != chat_id:
            return False

        if user_id and user.id != user_id:
            return False

        if text and event.text:
            return True
        if media and is_media(event):
            return True
        if photo and event.photo:
            return True
        if video and event.video:
            return True
        if document and event.document:
            return True

        return False

    async def message_wrapper(c, m):
        try:
            await pfunc(c, m)
        finally:
            if not handler_dict.get(chat_id):
                handler_dict[state_key] = False
        m.stop_propagation()

    handlers.append(
        client.add_handler(
            MessageHandler(message_wrapper, filters=filters.create(message_filter)),
            group=-1,
        )
    )

    if allow_callback:
        async def callback_filter(_, __, cb):
            if not cb.message or cb.message.chat.id != chat_id:
                return False
            if target_msg_id is not None and cb.message.id != target_msg_id:
                return False
            if user_id and cb.from_user.id != user_id:
                return False
            return True

        async def callback_wrapper(c, cb):
            try:
                await cb.answer()
            except Exception:
                pass
            try:
                await pfunc(c, cb)
            finally:
                if not handler_dict.get(chat_id):
                    handler_dict[state_key] = False
            cb.stop_propagation()

        handlers.append(
            client.add_handler(
                CallbackQueryHandler(
                    callback_wrapper,
                    filters=filters.create(callback_filter)
                ),
                group=-1,
            )
        )

    while handler_dict.get(state_key) and handler_dict.get(chat_id):
        await asleep(0.5)

        if time() - start_time > timeout:
            handler_dict[state_key] = False
            handler_dict[chat_id] = False
            await rfunc()
            break
        elif time() - update_time > 8 and handler_dict.get(state_key) and handler_dict.get(chat_id):
            update_time = time()
            try:
                remaining = int(timeout - (time() - start_time))
                if remaining < 0:
                    remaining = 0

                if timer_callback is not None:
                    await timer_callback(remaining)
                    continue

                if hasattr(query, "message"):
                    chat_id = query.message.chat.id
                    msg_id = query.message.id
                else:
                    chat_id = query.chat.id
                    msg_id = query.id

                msg = await client.get_messages(chat_id, msg_id)
                if getattr(msg, "rich_message", None):
                    continue

                existing = msg.text or ""
                if "⏳" in existing:
                    base_text = existing.rsplit("⏳", 1)[0].rstrip()
                else:
                    base_text = existing.rstrip()

                new_rich = MESSAGE(
                    P(base_text or "⏳ Waiting…"),
                    FOOTER(FOOTER_SECONDS_REMAINING.format(remaining=remaining)),
                )
                await edit_rich(
                    msg,
                    new_rich,
                    reply_markup=msg.reply_markup,
                )
            except (MessageNotModified, MessageIdInvalid):
                pass
            except Exception as e:
                LOGGER.error(f"Timer update error: {e}")

    for h in handlers:
        try:
            client.remove_handler(*h)
        except Exception:
            pass
    


class SetInterval:
    """
    A class to mimic JavaScript's setInterval functionality, running a
    specified action at regular intervals.
    """

    _instances: set = set()
    _keyed_instances: dict[object, "SetInterval"] = {}

    def __init__(self, interval, action, *args, _registry_key=None, **kwargs):
        """
        Initializes the SetInterval timer.

        Args:
            interval: The time interval in seconds between executions.
            action: The awaitable function to execute.
            *args: Arguments to pass to the action.
            **kwargs: Keyword arguments to pass to the action.
            _registry_key: Optional key that allows only one active timer per resource.
        """
        if _registry_key is not None:
            existing = self.get(_registry_key)
            if existing is not None:
                existing.cancel()

        self.interval = interval
        self.action = action
        self.args = args
        self.kwargs = kwargs.copy()
        self.registry_key = _registry_key
        self._cancel_requested = False
        from tgstream import loop
        self.task = loop.create_task(self._set_interval(*args, **kwargs))
        SetInterval._instances.add(self)
        if self.registry_key is not None:
            SetInterval._keyed_instances[self.registry_key] = self

    async def _set_interval(self, *args, **kwargs):
        """The internal coroutine that runs the action periodically."""
        try:
            while not self._cancel_requested:
                await asleep(self.interval)
                if self._cancel_requested:
                    break
                try:
                    await self.action(*args, **kwargs)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.debug(f"SetInterval action error: {exc}")
        finally:
            self._unregister()

    def _unregister(self):
        SetInterval._instances.discard(self)
        if (
            self.registry_key is not None
            and SetInterval._keyed_instances.get(self.registry_key) is self
        ):
            SetInterval._keyed_instances.pop(self.registry_key, None)

    def cancel(self):
        """Cancels the scheduled execution of the action."""
        self._cancel_requested = True
        self._unregister()
        try:
            current_task = asyncio.current_task()
        except RuntimeError:
            current_task = None
        if self.task and not self.task.done() and self.task is not current_task:
            self.task.cancel()

    @classmethod
    def get(cls, key):
        """Return the active timer registered for key, if any."""
        interval = cls._keyed_instances.get(key)
        if interval is not None and interval.task.done():
            if cls._keyed_instances.get(key) is interval:
                cls._keyed_instances.pop(key, None)
            cls._instances.discard(interval)
            return None
        return interval

    @classmethod
    def start_unique(cls, key, interval, action, *args, **kwargs):
        """Start one timer for key, reusing an existing active timer."""
        existing = cls.get(key)
        if existing is not None:
            return existing
        return cls(interval, action, *args, _registry_key=key, **kwargs)

    @classmethod
    def cancel_key(cls, key):
        """Cancel the active timer registered for key, if any."""
        interval = cls.get(key)
        if interval is not None:
            interval.cancel()

    @classmethod
    def cancel_all(cls):
        """Cancel all active SetInterval timers across the application."""
        for inst in list(cls._instances):
            inst.cancel()
        cls._instances.clear()
        cls._keyed_instances.clear()


def _parse_time_span(token: str) -> float:
    """Parse an unsigned duration token (`90`, `90s`, `2m`, `1.5h`, `mm:ss`, `hh:mm:ss`) into seconds."""
    text = token.strip().lower()
    if not text:
        raise ValueError("Empty time value")

    if ":" in text:
        parts = text.split(":")
        if len(parts) not in (2, 3) or any(not p.strip() for p in parts):
            raise ValueError(f"Invalid timestamp '{token}'. Use mm:ss or hh:mm:ss")
        try:
            nums = [float(p) for p in parts]
        except ValueError as exc:
            raise ValueError(f"Invalid timestamp '{token}'") from exc
        if any(n < 0 for n in nums):
            raise ValueError("Timestamp parts cannot be negative")
        if len(nums) == 2:
            mins, secs = nums
            if secs >= 60:
                raise ValueError("Seconds in mm:ss must be under 60")
            return mins * 60.0 + secs
        hrs, mins, secs = nums
        if mins >= 60 or secs >= 60:
            raise ValueError("Minutes and seconds in hh:mm:ss must be under 60")
        return hrs * 3600.0 + mins * 60.0 + secs

    mult = 1.0
    if text.endswith("s"):
        text = text[:-1].strip()
    elif text.endswith("m"):
        text = text[:-1].strip()
        mult = 60.0
    elif text.endswith("h"):
        text = text[:-1].strip()
        mult = 3600.0

    try:
        val = float(text)
    except ValueError as exc:
        raise ValueError(
            f"Invalid seek format '{token}'. {SEEK_FORMAT_HINT}"
        ) from exc
    if val < 0:
        raise ValueError("Seek value cannot be negative")
    return val * mult


def clamp_seek_seconds(target_sec: float, duration_sec: float = 0.0) -> float:
    """Clamp a seek target within playable track bounds."""
    target = max(0.0, float(target_sec))
    dur = float(duration_sec or 0.0)
    if dur > 2.0:
        target = min(target, dur - 2.0)
    elif dur > 0.5:
        target = min(target, dur - 0.5)
    return round(target, 1)


def parse_seek_spec(
    raw: object,
    current_sec: float = 0.0,
    duration_sec: float = 0.0,
) -> float:
    """Parse absolute (`mm:ss`, `hh:mm:ss`, `90s`), relative (`+30s`, `-30`), or `%` (`50%`) seek target."""
    if raw is None:
        raise ValueError("Seek value cannot be empty")
    text = str(raw).strip()
    if not text:
        raise ValueError("Seek value cannot be empty")

    cur = max(0.0, float(current_sec or 0.0))
    dur = max(0.0, float(duration_sec or 0.0))

    if text.endswith("%"):
        if dur <= 0:
            raise ValueError("Track duration is unknown; percentage seek is unavailable")
        try:
            pct = float(text[:-1].strip())
        except ValueError as exc:
            raise ValueError(f"Invalid percentage '{text}'") from exc
        if pct < 0 or pct > 100:
            raise ValueError("Percentage must be between 0% and 100%")
        return clamp_seek_seconds(dur * (pct / 100.0), dur)

    if text[0] in ("+", "-"):
        sign = 1.0 if text[0] == "+" else -1.0
        span = _parse_time_span(text[1:])
        return clamp_seek_seconds(cur + sign * span, dur)

    return clamp_seek_seconds(_parse_time_span(text), dur)


def format_seek_ts(seconds: float) -> str:
    """Format a seek offset or duration in seconds as `M:SS` or `H:MM:SS`."""
    total = max(0, int(round(float(seconds or 0.0))))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


_PRIVATE_CHANNEL_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/c/(\d+)(?:/\d+)*/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_PRIVATE_POST_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/c/(\d+)(?:/\d+)?/(\d+)(?:[?#].*)?$",
    re.IGNORECASE,
)
_PUBLIC_POST_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/([A-Za-z][A-Za-z0-9_]{3,})(?:/\d+)?/(\d+)(?:[?#].*)?$",
    re.IGNORECASE,
)


def parse_telegram_post_link(link: str) -> tuple[int | str, int] | None:
    """Extract `(chat_id, message_id)` from a Telegram post URL, or `None` if invalid."""
    raw = (link or "").strip()
    m = _PRIVATE_POST_LINK_RE.match(raw)
    if m:
        return int(f"-100{m.group(1)}"), int(m.group(2))
    m = _PUBLIC_POST_LINK_RE.match(raw)
    if m:
        return m.group(1), int(m.group(2))
    return None


def parse_channel_id_token(token: str) -> int:
    """Parse a numeric channel ID or `t.me/c/<id>[/<msg_id>]` link into a non-zero `int`."""
    raw = (token or "").strip()
    if not raw:
        raise ValueError("Channel ID cannot be empty.")
    m = _PRIVATE_CHANNEL_LINK_RE.match(raw)
    if m:
        cid = int(f"-100{m.group(1)}")
        if cid == 0:
            raise ValueError("Channel ID cannot be 0.")
        return cid
    if not re.fullmatch(r"-?\d+", raw):
        raise ValueError("Channel ID must be numeric or a t.me/c/... link.")
    cid = int(raw)
    if cid == 0:
        raise ValueError("Channel ID cannot be 0.")
    return cid