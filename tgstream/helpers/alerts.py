import asyncio
import os
from datetime import datetime
import re
from time import monotonic
from typing import Dict, Optional, Sequence, Tuple

from tgstream import __title__, __version__, timezone
from tgstream.config import Telegram
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.content import (
    UI_LABELS,
    UI_MESSAGES,
    UI_TITLES,
    ALERT_TITLES,
    FOOTER_REMOTE_ALERT_TEMPLATE,
)
from tgstream.utils.rich_styles import (
    B,
    CODE,
    CONCAT,
    DETAILS,
    FOOTER,
    H,
    KV_ROW,
    MESSAGE,
    PHOTO,
    TABLE,
    TEXT_MENTION,
    URL,
    send_rich,
)

LOGGER = get_logger("tgstream.alerts")

_ALERT_ICONS = {
    "INFO": "ℹ️",
    "WARNING": "⚠️",
    "ERROR": "🚨",
    "CRITICAL": "🔥",
}

_last_sent: Dict[str, float] = {}
_pending_alerts: set[str] = set()
_background_tasks: set[asyncio.Task] = set()


def _target_chat_id() -> int:
    return Telegram.LOG_CHANNEL or Telegram.OWNER_ID or 0


def _pick_clients():
    candidates = (
        ("helper", ClientManager.helper),
        ("main bot", ClientManager.bot),
    )
    selected = []
    for label, client in candidates:
        if client is not None and all(client is not existing for _, existing in selected):
            selected.append((label, client))
    return selected


def _is_rate_limited(key: Optional[str], cooldown: float) -> bool:
    if not key or cooldown <= 0:
        return False
    if key in _pending_alerts:
        return True
    now = monotonic()
    prev = _last_sent.get(key)
    return prev is not None and (now - prev) < cooldown


def _record_alert_sent(key: Optional[str]) -> None:
    if not key:
        return
    now = monotonic()
    _last_sent[key] = now
    if len(_last_sent) > 256:
        cutoff = now - 3600.0
        for stale_key in [k for k, timestamp in _last_sent.items() if timestamp < cutoff]:
            _last_sent.pop(stale_key, None)


def _resolve_channel_name(cid: int) -> str:
    try:
        from tgstream import controller

        pm = controller.playlist_managers.get(cid)
        name = getattr(pm, "channel_name", None)
        if name and str(name).strip() and str(name).strip() != str(cid):
            return str(name).strip()
    except Exception:
        pass

    meta = ClientManager.channel_membership.get(cid) or {}
    title = meta.get("title")
    if title and str(title).strip() and str(title).strip() != str(cid):
        return str(title).strip()
    return ""


def _resolve_channel_msg_id(cid: int) -> int:
    try:
        from tgstream import controller

        player = controller.playlist_players.get(cid)
        if player and hasattr(player, "get_current"):
            cur = player.get_current()
            if cur and int(cur) > 0:
                return int(cur)

        pm = controller.playlist_managers.get(cid)
        if pm:
            latest = getattr(pm, "latest_id", 0)
            if latest and int(latest) > 0:
                return int(latest)
            pl = getattr(pm, "playlist", None) or []
            if pl:
                last_id = int(pl[-1])
                if last_id > 0:
                    return last_id
    except Exception:
        pass
    return 1


def _channel_url(cid: int, msg_id: Optional[int] = None) -> Optional[str]:
    s = str(cid)
    if s.startswith("-100") and len(s) > 4 and s[4:].isdigit():
        bare = s[4:]
        target_mid = int(msg_id) if (msg_id and int(msg_id) > 0) else _resolve_channel_msg_id(cid)
        return f"tg://privatepost?channel={bare}&post={target_mid}"
    return None


def _build_alert_footer():
    base = FOOTER_REMOTE_ALERT_TEMPLATE.format(title=__title__, version=__version__)
    if not Telegram.OWNER_ID:
        return base
    return CONCAT(base, " • ", TEXT_MENTION("Arctix", Telegram.OWNER_ID))


def _enrich_alert_detail(
    label: str,
    val: object,
    hint_msg_id: Optional[int] = None,
) -> Tuple[str, object]:
    if not hasattr(val, "write") and str(label).strip().lower() in ("channel", "channel id"):
        raw = str(val).strip()
        cid: Optional[int] = None
        name = ""
        if raw and raw.lstrip("-").isdigit():
            cid = int(raw)
            name = _resolve_channel_name(cid)
        else:
            m = re.match(r"^(.*?)\s*\((-100\d+)\)\s*$", raw)
            if m:
                name = m.group(1).strip()
                cid = int(m.group(2))
            else:
                m2 = re.search(r"(-100\d+)", raw)
                if m2:
                    cid = int(m2.group(1))
                    name = _resolve_channel_name(cid) or raw.replace(m2.group(1), "").strip(" ()")
        if cid is not None:
            link = _channel_url(cid, msg_id=hint_msg_id)
            if name and name != str(cid):
                if link:
                    return ("Channel", CONCAT(URL(name, link), " ", CODE(f"({cid})")))
                return ("Channel", f"{name} ({cid})")
            if link:
                bare = str(cid)[4:]
                return ("Channel", CONCAT(URL(f"Channel {bare}", link), " ", CODE(f"({cid})")))
            return ("Channel", cid)
    return (label, val)


def build_alert_rich(
    title: str,
    details: Sequence[Tuple[str, object]],
    level: str = "WARNING",
    preview_path: Optional[str] = None,
):
    lvl = level.upper()
    icon = _ALERT_ICONS.get(lvl, "📢")
    ts = datetime.now(timezone).strftime("%d-%b %I:%M:%S %p %Z")
    hint_msg_id: Optional[int] = None
    for k, v in details:
        if str(k).strip().lower() in ("msg id", "last msg id", "latest id"):
            raw_v = str(v).strip()
            if raw_v.isdigit() and int(raw_v) > 0:
                hint_msg_id = int(raw_v)
                break

    rows = [
        KV_ROW(UI_LABELS["severity"], CONCAT(icon, " ", B(lvl))),
        KV_ROW(UI_LABELS["time"], CODE(ts)),
    ]
    for label, val in details:
        disp_label, disp_val = _enrich_alert_detail(label, val, hint_msg_id=hint_msg_id)
        rows.append(KV_ROW(disp_label, CODE(disp_val) if not hasattr(disp_val, "write") else disp_val))

    blocks = [
        H(f"{icon} {title}", size=2),
        TABLE(f"{__title__} Alert", rows, bordered=True, striped=True, compact=True),
    ]
    if preview_path:
        preview_path = str(preview_path)
        if os.path.isfile(preview_path):
            blocks.append(
                DETAILS(
                    UI_TITLES["seek_preview"],
                    [PHOTO(preview_path, caption=UI_MESSAGES["seek_preview_snapshot"])],
                    is_open=False,
                )
            )
    blocks.append(FOOTER(_build_alert_footer()))
    return MESSAGE(*blocks)


async def _resolve_message_filename(cid: int, msg_id: int) -> str:
    try:
        from tgstream import controller
        from tgstream.utils.pro import is_media
    except Exception:
        return ""

    try:
        for pool_name in ("prebuffer_jobs", "active_jobs"):
            job = (getattr(controller, pool_name, None) or {}).get(cid)
            if job and getattr(job, "msg_id", None) == msg_id and getattr(job, "file_name", None):
                return str(job.file_name).strip()[:80]
    except Exception:
        pass

    candidates = []
    for c in (
        ClientManager.bot,
        ClientManager.helper,
        *ClientManager.multi_clients.values(),
    ):
        if c is not None and hasattr(c, "get_messages") and c not in candidates:
            candidates.append(c)

    for c in candidates:
        try:
            fetched = await asyncio.wait_for(c.get_messages(int(cid), int(msg_id)), timeout=2.5)
            if fetched and not getattr(fetched, "empty", False):
                media = is_media(fetched)
                fname = getattr(media, "file_name", None) if media else None
                if fname:
                    return str(fname).strip()[:80]
                return f"video_{cid}_{msg_id}.mp4" if media else ""
        except Exception:
            continue
    return ""


async def _enrich_track_switch_details(
    title: str,
    details: Sequence[Tuple[str, object]],
) -> Sequence[Tuple[str, object]]:
    if title not in (
        ALERT_TITLES["next_track"],
        ALERT_TITLES["previous_track"],
        ALERT_TITLES["manual_track_jump"],
        ALERT_TITLES["stream_seeked"],
    ):
        return details
    if any(str(k).strip().lower() == "playing file" for k, _ in details):
        return details

    cid = 0
    msg_id = 0
    for k, v in details:
        kl = str(k).strip().lower()
        raw = str(v).strip()
        if kl in ("channel", "channel id") and raw.lstrip("-").isdigit():
            cid = int(raw)
        elif kl == "msg id" and raw.lstrip("-").isdigit():
            msg_id = int(raw)

    if not cid or msg_id <= 0:
        return details

    fname = await _resolve_message_filename(cid, msg_id)
    if not fname:
        return details

    out = []
    inserted = False
    for k, v in details:
        out.append((k, v))
        if not inserted and str(k).strip().lower() == "msg id":
            out.append(("Playing File", fname))
            inserted = True
    if not inserted:
        out.append(("Playing File", fname))
    return out


async def send_log_alert(
    title: str,
    details: Sequence[Tuple[str, object]],
    level: str = "WARNING",
    key: Optional[str] = None,
    cooldown: float = 120.0,
    chat_id: Optional[int] = None,
    preview_path: Optional[str] = None,
) -> bool:
    """Send a rich alert card to LOG_CHANNEL (falling back to OWNER_ID) with cooldown."""
    target = chat_id if chat_id is not None else _target_chat_id()
    clients = _pick_clients()
    if not target:
        LOGGER.warning("Alert %r was not sent: no LOG_CHANNEL or OWNER_ID is configured", title)
        return False
    if not clients:
        LOGGER.warning("Alert %r was not sent: no Telegram clients are available", title)
        return False
    if _is_rate_limited(key, cooldown):
        return False
    if key:
        _pending_alerts.add(key)

    try:
        try:
            resolved_details = await _enrich_track_switch_details(title, details)
            rich_msg = build_alert_rich(
                title,
                resolved_details,
                level=level,
                preview_path=preview_path,
            )
        except Exception as exc:
            LOGGER.warning("Could not build alert %r: %s", title, exc)
            return False

        failures = []
        for label, client in clients:
            try:
                await send_rich(client, target, rich_msg)
            except Exception as exc:
                failures.append(f"{label}: {exc}")
                continue
            _record_alert_sent(key)
            if failures:
                LOGGER.info("Alert %r sent using fallback %s", title, label)
            return True

        LOGGER.warning(
            "Failed sending alert %r to chat %s (%s)",
            title,
            target,
            "; ".join(failures),
        )
        return False
    finally:
        if key:
            _pending_alerts.discard(key)


def schedule_log_alert(
    title: str,
    details: Sequence[Tuple[str, object]],
    level: str = "WARNING",
    key: Optional[str] = None,
    cooldown: float = 120.0,
    preview_path: Optional[str] = None,
) -> None:
    """Schedule send_log_alert in the background without blocking callers."""
    if not _target_chat_id():
        LOGGER.warning(
            "Alert %r was not scheduled: no LOG_CHANNEL or OWNER_ID is configured",
            title,
        )
        return
    if not _pick_clients():
        LOGGER.warning(
            "Alert %r was not scheduled: no Telegram clients are available",
            title,
        )
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(
        send_log_alert(
            title,
            details,
            level=level,
            key=key,
            cooldown=cooldown,
            preview_path=preview_path,
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
