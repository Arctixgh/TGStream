import asyncio
import base64
import hashlib
import html as html_lib
import json
import re
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from time import monotonic, time
from typing import Dict, List, Optional, Tuple

from pyrogram import Client, raw, types, utils
from pyrogram.errors import FloodWait, PasswordHashInvalid, SessionPasswordNeeded

from tgstream.config import Telegram
from tgstream.helpers.tgstream_client import ClientManager, TokenParser, USER_FLOOD_LOCKS
from tgstream.logger import format_channel_label, get_logger
from tgstream.content import FOOTER_NEVER_SHARE_SESSION
from tgstream.utils.qr_svg import render_qr_svg
from tgstream.content import ERROR_MESSAGES
from tgstream.utils.rich_styles import (
    B,
    CODE,
    DETAILS,
    FOOTER,
    H,
    KV_ROW,
    MESSAGE,
    P,
    PRE,
    TABLE,
    send_user_rich,
    send_user_text,
)

LOGGER = get_logger("tgstream.channel_setup")

_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")
_PUBLIC_UNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{4,31}$")
_SESSION_TTL_SEC = 3600.0
_ADMIN_CHANNEL_SCAN_BATCH_PAGES = 10
_ADMIN_CHANNEL_SCAN_MAX_PAGES = 50

PRIVILEGE_DEFS: List[Dict] = [
    {"key": "can_manage_chat", "label": "Manage Channel", "default": True},
    {"key": "can_post_messages", "label": "Post Messages", "default": True},
    {"key": "can_edit_messages", "label": "Edit Messages", "default": False},
    {"key": "can_delete_messages", "label": "Delete Messages", "default": False},
    {"key": "can_invite_users", "label": "Invite Users", "default": False},
    {"key": "can_change_info", "label": "Change Channel Info", "default": False},
    {"key": "can_promote_members", "label": "Add New Admins", "default": False},
    {"key": "can_restrict_members", "label": "Ban / Restrict Users", "default": False},
    {"key": "can_manage_video_chats", "label": "Manage Video Chats / Live", "default": False},
    {"key": "can_pin_messages", "label": "Pin Messages", "default": False},
    {"key": "can_post_stories", "label": "Post Stories", "default": False},
    {"key": "can_edit_stories", "label": "Edit Stories", "default": False},
    {"key": "can_delete_stories", "label": "Delete Stories", "default": False},
    {"key": "is_anonymous", "label": "Remain Anonymous", "default": False},
]

_PRIVILEGE_KEYS = {p["key"] for p in PRIVILEGE_DEFS}


def build_privileges(flags: Optional[Dict[str, bool]] = None) -> types.ChatPrivileges:
    """Build Pyrogram ChatPrivileges from user-selected flags (guaranteeing >= 1 right)."""
    raw = flags or {}
    kwargs = {key: bool(raw.get(key, False)) for key in _PRIVILEGE_KEYS}
    if not any(v for k, v in kwargs.items() if k != "is_anonymous"):
        kwargs["can_manage_chat"] = True
    return types.ChatPrivileges(**kwargs)


def _fetch_bot_get_me_sync(token: str) -> dict:
    url = f"https://api.telegram.org/bot{token}/getMe"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ValueError(f"Telegram rejected bot token (HTTP {e.code})") from e
    except Exception as e:
        raise ValueError(f"Failed contacting Telegram Bot API: {e}") from e

    if not payload.get("ok") or not payload.get("result"):
        raise ValueError(payload.get("description") or "Invalid bot token")
    res = payload["result"]
    if not res.get("is_bot"):
        raise ValueError("Token does not belong to a bot account")
    return {
        "id": int(res["id"]),
        "username": res.get("username") or "",
        "first_name": res.get("first_name") or "Bot",
    }


async def resolve_bot_token_info(token: str) -> dict:
    """Validate and resolve a bot token's id and username via Telegram Bot API."""
    clean = token.strip()
    if not _TOKEN_RE.match(clean):
        raise ValueError("Malformed bot token format")
    return await asyncio.to_thread(_fetch_bot_get_me_sync, clean)


def get_configured_bots_catalog() -> List[Dict]:
    """Return all Main/Helper/Worker bots configured in .env without exposing secrets."""
    items: List[Dict] = []

    if Telegram.BOT_TOKEN:
        me = getattr(ClientManager.bot, "me", None)
        items.append({
            "key": "main",
            "label": "Main Bot",
            "role": "main",
            "env_var": "BOT_TOKEN",
            "bot_id": getattr(me, "id", None),
            "username": getattr(me, "username", None) or ClientManager.BNAME or "",
            "connected": bool(ClientManager.bot and me),
        })

    if Telegram.HELPER_BOT_TOKEN:
        me = getattr(ClientManager.helper, "me", None)
        items.append({
            "key": "helper",
            "label": "Helper Bot",
            "role": "helper",
            "env_var": "HELPER_BOT_TOKEN",
            "bot_id": getattr(me, "id", None),
            "username": getattr(me, "username", None) or ClientManager.HNAME or "",
            "connected": bool(ClientManager.helper and me),
        })

    tokens = TokenParser.parse_from_config()
    for idx, _tok in tokens.items():
        client = ClientManager.multi_clients.get(idx)
        me = getattr(client, "me", None) if client else None
        items.append({
            "key": f"worker:{idx}",
            "label": f"Worker #{idx}",
            "role": "worker",
            "env_var": f"MULTI_TOKEN{idx}",
            "bot_id": getattr(me, "id", None),
            "username": getattr(me, "username", None) or "",
            "connected": bool(client and me),
        })

    return items


def _next_multi_token_vars(count: int) -> List[str]:
    """Suggest the next free MULTI_TOKEN<N> variable names for new custom tokens."""
    existing = set(TokenParser.parse_from_config().keys())
    out: List[str] = []
    n = 1
    while len(out) < count:
        if n not in existing:
            out.append(f"MULTI_TOKEN{n}")
            existing.add(n)
        n += 1
    return out


def _configured_token_map() -> Dict[str, Tuple[str, str]]:
    """Map token -> (key, env_var) for already-configured bots."""
    mapping: Dict[str, Tuple[str, str]] = {}
    if Telegram.BOT_TOKEN:
        mapping[Telegram.BOT_TOKEN] = ("main", "BOT_TOKEN")
    if Telegram.HELPER_BOT_TOKEN:
        mapping[Telegram.HELPER_BOT_TOKEN] = ("helper", "HELPER_BOT_TOKEN")
    for idx, tok in TokenParser.parse_from_config().items():
        mapping[tok] = (f"worker:{idx}", f"MULTI_TOKEN{idx}")
    return mapping


def _mask_phone(phone: Optional[str]) -> str:
    if not phone:
        return ""
    s = str(phone)
    if len(s) <= 4:
        return "*" * len(s)
    return s[:2] + ("*" * (len(s) - 4)) + s[-2:]


@dataclass
class _AdminChannelScan:
    offset_date: int = 0
    offset_id: int = 0
    offset_peer: raw.base.InputPeer = field(default_factory=raw.types.InputPeerEmpty)
    pages_scanned: int = 0
    complete: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass
class _ConnectedUserSession:
    sid: str
    session_hash: str
    client: Client
    user_info: Dict
    created_at: float = field(default_factory=monotonic)
    last_used: float = field(default_factory=monotonic)
    channels_cache: List[Dict] = field(default_factory=list)
    channel_scan: _AdminChannelScan = field(default_factory=_AdminChannelScan)


_active_session: Optional[_ConnectedUserSession] = None
_session_lock: asyncio.Lock = asyncio.Lock()
_connecting_clients: set[Client] = set()


@dataclass
class _QrLoginAttempt:
    qr_id: str
    client: Client
    token: bytes = b""
    qr_url: str = ""
    qr_svg: str = ""
    expires: int = 0
    status: str = "pending"
    hint: str = ""
    error: str = ""
    saved_notified: bool = False
    saved_mode: str = ""
    created_at: float = field(default_factory=monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_qr_attempt: Optional[_QrLoginAttempt] = None
_qr_global_lock: asyncio.Lock = asyncio.Lock()
_QR_TTL_SEC = 300.0


def _input_peer_from_raw(peer, chats: dict, users: dict):
    if isinstance(peer, raw.types.PeerChannel):
        ch = chats.get(peer.channel_id)
        if ch and getattr(ch, "access_hash", None) is not None:
            return raw.types.InputPeerChannel(channel_id=ch.id, access_hash=ch.access_hash)
    elif isinstance(peer, raw.types.PeerChat):
        return raw.types.InputPeerChat(chat_id=peer.chat_id)
    elif isinstance(peer, raw.types.PeerUser):
        u = users.get(peer.user_id)
        if u and getattr(u, "access_hash", None) is not None:
            return raw.types.InputPeerUser(user_id=u.id, access_hash=u.access_hash)
    return raw.types.InputPeerEmpty()


async def _prune_expired_sessions() -> None:
    global _active_session
    if _active_session and (monotonic() - _active_session.last_used) > _SESSION_TTL_SEC:
        await disconnect_user_session()


async def list_admin_channels(
    client: Client,
    max_pages: int = _ADMIN_CHANNEL_SCAN_BATCH_PAGES,
    scan_state: Optional[_AdminChannelScan] = None,
) -> List[Dict]:
    """Fetch one batch of admin channels, resuming from scan_state when supplied."""
    from tgstream import controller

    state = scan_state or _AdminChannelScan()
    seen_ids: set[int] = set()
    items: List[Dict] = []
    async with state.lock:
        pages_remaining = max(0, _ADMIN_CHANNEL_SCAN_MAX_PAGES - state.pages_scanned)
        for _ in range(min(max_pages, pages_remaining)):
            if state.complete:
                break

            r = await client.invoke(
                raw.functions.messages.GetDialogs(
                    offset_date=state.offset_date,
                    offset_id=state.offset_id,
                    offset_peer=state.offset_peer,
                    limit=100,
                    hash=0,
                )
            )
            state.pages_scanned += 1
            chats_list = getattr(r, "chats", None) or []
            users_list = getattr(r, "users", None) or []
            dialogs_list = [d for d in (getattr(r, "dialogs", None) or []) if isinstance(d, raw.types.Dialog)]
            msg_map = {
                utils.get_peer_id(m.peer_id): m
                for m in (getattr(r, "messages", None) or [])
                if not isinstance(m, raw.types.MessageEmpty) and getattr(m, "peer_id", None)
            }
            chats_map = {c.id: c for c in chats_list}
            users_map = {u.id: u for u in users_list}

            for ch in chats_list:
                if not isinstance(ch, raw.types.Channel):
                    continue
                if getattr(ch, "left", False) or getattr(ch, "deactivated", False):
                    continue
                is_creator = bool(getattr(ch, "creator", False))
                is_admin = bool(getattr(ch, "admin_rights", None))
                if not (is_creator or is_admin):
                    continue

                cid = int(f"-100{ch.id}")
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                uname = getattr(ch, "username", None) or ""
                if not uname and getattr(ch, "usernames", None):
                    uname = getattr(ch.usernames[0], "username", "") or ""

                items.append({
                    "id": cid,
                    "title": getattr(ch, "title", None) or str(cid),
                    "username": uname,
                    "type": "supergroup" if getattr(ch, "megagroup", False) else "channel",
                    "is_creator": is_creator,
                    "is_admin": is_admin,
                    "members_count": getattr(ch, "participants_count", None),
                    "already_registered": cid in controller.playlist_managers,
                })

            if not dialogs_list or isinstance(r, raw.types.messages.Dialogs) or len(dialogs_list) < 100:
                state.complete = True
                break

            last_dlg = dialogs_list[-1]
            last_peer_id = utils.get_peer_id(last_dlg.peer)
            top_msg = msg_map.get(last_peer_id)
            state.offset_id = getattr(top_msg, "id", 0) if top_msg else getattr(last_dlg, "top_message", 0)
            state.offset_date = getattr(top_msg, "date", 0) if top_msg else 0
            next_peer = _input_peer_from_raw(last_dlg.peer, chats_map, users_map)
            if isinstance(next_peer, raw.types.InputPeerEmpty) and state.offset_date == 0:
                state.complete = True
                break
            state.offset_peer = next_peer

            if state.pages_scanned >= _ADMIN_CHANNEL_SCAN_MAX_PAGES:
                state.complete = True

    items.sort(key=lambda c: (not c["is_creator"], c["title"].lower()))
    return items


def merge_admin_channel_cache(cache: List[Dict], additions: List[Dict]) -> List[Dict]:
    known_ids = {int(channel["id"]) for channel in cache}
    for channel in additions:
        cid = int(channel["id"])
        if cid not in known_ids:
            cache.append(channel)
            known_ids.add(cid)
    cache.sort(key=lambda c: (not c["is_creator"], c["title"].lower()))
    return cache


def channel_scan_status(sess: Optional[_ConnectedUserSession]) -> Dict:
    state = sess.channel_scan if sess else None
    return {
        "has_more_channels": bool(state and not state.complete),
        "channel_scan_pages": state.pages_scanned if state else 0,
        "channel_scan_max_pages": _ADMIN_CHANNEL_SCAN_MAX_PAGES,
    }


async def scan_more_admin_channels(sess: _ConnectedUserSession) -> Dict:
    additions = await list_admin_channels(sess.client, scan_state=sess.channel_scan)
    before_count = len(sess.channels_cache)
    sess.channels_cache = merge_admin_channel_cache(sess.channels_cache, additions)
    return {
        "channels": sess.channels_cache,
        "added_count": len(sess.channels_cache) - before_count,
        **channel_scan_status(sess),
    }


async def connect_user_session(session_string: str) -> _ConnectedUserSession:
    """Connect (or reuse) the single shared in-memory Pyrogram user client."""
    global _active_session
    clean = session_string.strip()
    if not clean:
        raise ValueError(ERROR_MESSAGES["qr_session_required"])

    sess_hash = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]

    async with _session_lock:
        if _active_session is not None:
            if (monotonic() - _active_session.last_used) <= _SESSION_TTL_SEC:
                if _active_session.session_hash == sess_hash:
                    _active_session.last_used = monotonic()
                    return _active_session
            # Replace existing active session with the newly requested one
            old = _active_session
            _active_session = None
            try:
                await asyncio.wait_for(old.client.stop(), timeout=4)
            except Exception:
                pass

        sid = secrets.token_urlsafe(12)
        client = Client(
            name=f"tgStream-AdminUser-{sid[:8]}",
            api_id=Telegram.API_ID,
            api_hash=Telegram.API_HASH,
            session_string=clean,
            in_memory=True,
            no_updates=True,
        )
        _connecting_clients.add(client)
        try:
            await asyncio.wait_for(client.start(), timeout=20)
            me = await asyncio.wait_for(client.get_me(), timeout=10)
            channel_scan = _AdminChannelScan()
            channels = await asyncio.wait_for(
                list_admin_channels(
                    client,
                    max_pages=_ADMIN_CHANNEL_SCAN_BATCH_PAGES,
                    scan_state=channel_scan,
                ),
                timeout=90,
            )
            user_info = {
                "id": int(me.id),
                "first_name": getattr(me, "first_name", "") or "",
                "last_name": getattr(me, "last_name", "") or "",
                "username": getattr(me, "username", None) or "",
                "phone": _mask_phone(getattr(me, "phone_number", None)),
            }
            sess = _ConnectedUserSession(
                sid=sid,
                session_hash=sess_hash,
                client=client,
                user_info=user_info,
                channels_cache=channels,
                channel_scan=channel_scan,
            )
            _active_session = sess
            LOGGER.info(f"Connected shared user session for user_id={me.id} ({len(channels)} admin chats)")
            return sess
        except Exception:
            try:
                await asyncio.wait_for(client.stop(), timeout=3)
            except Exception:
                pass
            raise
        finally:
            _connecting_clients.discard(client)


def get_user_session(_sid: Optional[str] = None) -> Optional[_ConnectedUserSession]:
    global _active_session
    if not _active_session:
        return None
    if (monotonic() - _active_session.last_used) > _SESSION_TTL_SEC:
        return None
    _active_session.last_used = monotonic()
    return _active_session


async def disconnect_user_session(_sid: Optional[str] = None) -> None:
    global _active_session
    sess = _active_session
    _active_session = None
    if sess:
        try:
            await asyncio.wait_for(sess.client.stop(), timeout=4)
        except Exception:
            pass


async def close_all_user_sessions() -> None:
    await cancel_qr_login()
    for client in list(_connecting_clients):
        try:
            await asyncio.wait_for(client.stop(), timeout=2)
        except Exception:
            pass
    _connecting_clients.clear()
    await disconnect_user_session()


def _qr_url_from_token(token_bytes: bytes) -> str:
    b64 = base64.urlsafe_b64encode(token_bytes).decode("ascii").rstrip("=")
    return f"tg://login?token={b64}"


def _build_qr_session_saved_messages(user_info: Dict, session_str: str) -> Tuple[types.InputRichMessage, str]:
    """Build both InputRichMessage and HTML fallback containing the new USER_SESSION."""
    uid = user_info.get("id", "")
    uname = user_info.get("username") or ""
    first_name = user_info.get("first_name") or ""
    display = first_name or (f"@{uname}" if uname else f"User {uid}")

    rich_msg = MESSAGE(
        H("TG Stream QR Login Connected", size=2),
        P(["Signed in as ", B(display), " and connected to TG Stream Admin Setup."]),
        TABLE(
            "Session Details",
            [
                KV_ROW("Account", display),
                KV_ROW("User ID", CODE(str(uid))),
                KV_ROW("Username", f"@{uname}" if uname else "—"),
            ],
            bordered=True,
            compact=True,
        ),
        P(B("Add this to your .env file (keep it secret):")),
        PRE(f"USER_SESSION={session_str}", language="dotenv"),
        DETAILS("Raw Session String", [PRE(session_str, language="text")], is_open=False),
        FOOTER(FOOTER_NEVER_SHARE_SESSION),
    )

    fallback_html = (
        f"<b>✅ TG Stream QR Login Connected</b>\n"
        f"<b>Account:</b> {html_lib.escape(display)} (<code>{html_lib.escape(str(uid))}</code>)\n\n"
        f"<b>🔑 Add this to your <code>.env</code> file:</b>\n"
        f"<pre>USER_SESSION={html_lib.escape(session_str)}</pre>\n"
        f"<i>Keep this session private. TG Stream Admin Setup is now connected.</i>"
    )
    return rich_msg, fallback_html


async def _switch_client_dc(client: Client, dc_id: int) -> None:
    dc_option = await client.get_dc_option(dc_id, ipv6=client.ipv6)
    await client.session.stop()
    client.session = await client.get_session(
        dc_id=dc_id,
        server_address=dc_option.ip_address,
        port=dc_option.port,
        export_authorization=False,
        temporary=True,
        adopt_as_main=True,
    )
    await client.storage.dc_id(dc_id)
    await client.storage.server_address(dc_option.ip_address)
    await client.storage.port(dc_option.port)
    await client.storage.auth_key(client.session.auth_key)


async def _stop_qr_attempt(attempt: Optional[_QrLoginAttempt]) -> None:
    if attempt is None:
        return
    try:
        await asyncio.wait_for(attempt.client.stop(), timeout=3)
    except Exception:
        pass


async def _finalize_qr_client(attempt: _QrLoginAttempt, user_obj=None) -> _ConnectedUserSession:
    if user_obj is not None:
        await attempt.client.storage.user_id(int(user_obj.id))
        await attempt.client.storage.is_bot(False)
    if await attempt.client.storage.api_id() is None:
        await attempt.client.storage.api_id(Telegram.API_ID)
    if await attempt.client.storage.auth_key() is None and getattr(attempt.client, "session", None):
        await attempt.client.storage.auth_key(attempt.client.session.auth_key)

    session_str = await attempt.client.export_session_string()
    await _stop_qr_attempt(attempt)

    sess = await connect_user_session(session_str)

    rich_msg, fallback_html = _build_qr_session_saved_messages(sess.user_info, session_str)
    try:
        mode = await send_user_rich(sess.client, "me", rich_msg, fallback_html)
        attempt.saved_notified = True
        attempt.saved_mode = mode
    except Exception as e:
        attempt.saved_notified = False
        LOGGER.warning(f"Failed sending QR session to Saved Messages: {e}")

    attempt.status = "authorized"
    return sess


async def _handle_qr_rpc_result(attempt: _QrLoginAttempt, res) -> Optional[_ConnectedUserSession]:
    if isinstance(res, raw.types.auth.LoginToken):
        attempt.status = "pending"
        attempt.expires = int(res.expires)
        if res.token != attempt.token:
            attempt.token = res.token
            attempt.qr_url = _qr_url_from_token(res.token)
            attempt.qr_svg = render_qr_svg(attempt.qr_url)
        return None

    if isinstance(res, raw.types.auth.LoginTokenMigrateTo):
        await _switch_client_dc(attempt.client, res.dc_id)
        migrated = await attempt.client.invoke(raw.functions.auth.ImportLoginToken(token=res.token))
        if isinstance(migrated, raw.types.auth.LoginTokenSuccess):
            return await _finalize_qr_client(attempt, migrated.authorization.user)
        raise RuntimeError(f"Unexpected ImportLoginToken response: {type(migrated).__name__}")

    if isinstance(res, raw.types.auth.LoginTokenSuccess):
        return await _finalize_qr_client(attempt, res.authorization.user)

    raise RuntimeError(f"Unexpected ExportLoginToken response: {type(res).__name__}")


def _qr_payload(attempt: _QrLoginAttempt, sess: Optional[_ConnectedUserSession] = None) -> Dict:
    now_ts = int(time())
    expires_in = max(0, int(attempt.expires - now_ts)) if attempt.expires else 0
    data: Dict = {
        "ok": True,
        "qr_id": attempt.qr_id,
        "status": attempt.status,
        "qr_url": attempt.qr_url if attempt.status == "pending" else "",
        "qr_svg": attempt.qr_svg if attempt.status == "pending" else "",
        "expires_in": expires_in,
        "hint": attempt.hint,
        "error": attempt.error,
        "saved_notified": attempt.saved_notified,
        "saved_mode": attempt.saved_mode,
    }
    if attempt.status == "authorized" and sess is not None:
        data["connected"] = True
        data["user"] = sess.user_info
        data["channels"] = sess.channels_cache
        data.update(channel_scan_status(sess))
    return data


async def start_qr_login() -> Dict:
    """Start a fresh Telegram QR code login session and return QR SVG + poll token."""
    global _qr_attempt
    async with _qr_global_lock:
        old = _qr_attempt
        _qr_attempt = None
        if old:
            await _stop_qr_attempt(old)

        qr_id = secrets.token_urlsafe(12)
        client = Client(
            name=f"tgStream-QR-{qr_id[:8]}",
            api_id=Telegram.API_ID,
            api_hash=Telegram.API_HASH,
            in_memory=True,
            no_updates=True,
        )
        attempt = _QrLoginAttempt(qr_id=qr_id, client=client)
        _connecting_clients.add(client)
        try:
            await asyncio.wait_for(client.connect(), timeout=15)
            res = await asyncio.wait_for(
                client.invoke(
                    raw.functions.auth.ExportLoginToken(
                        api_id=Telegram.API_ID,
                        api_hash=Telegram.API_HASH,
                        except_ids=[],
                    )
                ),
                timeout=15,
            )
            sess = await _handle_qr_rpc_result(attempt, res)
            _qr_attempt = attempt
            return _qr_payload(attempt, sess)
        except SessionPasswordNeeded:
            pwd_info = await client.invoke(raw.functions.account.GetPassword())
            attempt.status = "password_required"
            attempt.hint = getattr(pwd_info, "hint", "") or ""
            _qr_attempt = attempt
            return _qr_payload(attempt)
        except Exception:
            await _stop_qr_attempt(attempt)
            raise
        finally:
            _connecting_clients.discard(client)


async def poll_qr_login(qr_id: str) -> Dict:
    """Poll the active QR login token; auto-connects & saves session once scanned."""
    global _qr_attempt
    attempt = _qr_attempt
    if not attempt or attempt.qr_id != qr_id:
        raise ValueError(f"{ERROR_MESSAGES['qr_session_expired']} Generate a new QR code.")
    if (monotonic() - attempt.created_at) > _QR_TTL_SEC and attempt.status == "pending":
        await cancel_qr_login()
        raise ValueError(f"{ERROR_MESSAGES['qr_session_timed_out']} Generate a new QR code.")

    async with attempt.lock:
        if attempt.status == "authorized":
            return _qr_payload(attempt, get_user_session())
        if attempt.status == "password_required":
            return _qr_payload(attempt)
        if attempt.status == "error":
            raise ValueError(attempt.error or "QR login failed")

        try:
            res = await asyncio.wait_for(
                attempt.client.invoke(
                    raw.functions.auth.ExportLoginToken(
                        api_id=Telegram.API_ID,
                        api_hash=Telegram.API_HASH,
                        except_ids=[],
                    )
                ),
                timeout=15,
            )
            sess = await _handle_qr_rpc_result(attempt, res)
            return _qr_payload(attempt, sess)
        except SessionPasswordNeeded:
            pwd_info = await attempt.client.invoke(raw.functions.account.GetPassword())
            attempt.status = "password_required"
            attempt.hint = getattr(pwd_info, "hint", "") or ""
            return _qr_payload(attempt)
        except Exception as e:
            attempt.status = "error"
            attempt.error = str(e)
            raise ValueError(f"QR login error: {e}") from e


async def submit_qr_password(qr_id: str, password: str) -> Dict:
    """Complete QR login when the account has Telegram 2FA cloud password enabled."""
    attempt = _qr_attempt
    if not attempt or attempt.qr_id != qr_id:
        raise ValueError("QR login session expired or cancelled.")
    if not password:
        raise ValueError(ERROR_MESSAGES["two_factor_required"])

    async with attempt.lock:
        if attempt.status == "authorized":
            return _qr_payload(attempt, get_user_session())
        try:
            user = await asyncio.wait_for(attempt.client.check_password(password), timeout=15)
            sess = await _finalize_qr_client(attempt, user)
            return _qr_payload(attempt, sess)
        except PasswordHashInvalid as e:
            raise ValueError(ERROR_MESSAGES["two_factor_incorrect"]) from e
        except Exception as e:
            raise ValueError(f"2FA verification failed: {e}") from e


async def cancel_qr_login() -> None:
    global _qr_attempt
    attempt = _qr_attempt
    _qr_attempt = None
    if attempt is not None:
        await _stop_qr_attempt(attempt)


async def create_user_channel(
    sess: _ConnectedUserSession,
    title: str,
    description: str = "",
    channel_type: str = "channel",
    visibility: str = "private",
    username: str = "",
) -> Dict:
    """Create a new Telegram channel or supergroup (private or public) via the connected user session."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError(ERROR_MESSAGES["channel_title_empty"])

    ctype = (channel_type or "channel").strip().lower()
    if ctype not in {"channel", "supergroup"}:
        raise ValueError(ERROR_MESSAGES["channel_type_invalid"])

    vis = (visibility or "private").strip().lower()
    if vis not in {"private", "public"}:
        raise ValueError(ERROR_MESSAGES["channel_visibility_invalid"])

    clean_uname = (username or "").strip().lstrip("@")
    if vis == "public":
        if not clean_uname or not _PUBLIC_UNAME_RE.match(clean_uname):
            raise ValueError(
                "Public username must be 5-32 characters, start with a letter, "
                "and contain only letters, numbers, or underscores."
            )

    clean_desc = description.strip()
    if ctype == "supergroup":
        chat = await sess.client.create_supergroup(clean_title, clean_desc)
    else:
        chat = await sess.client.create_channel(clean_title, clean_desc)

    final_uname = getattr(chat, "username", None) or ""
    if vis == "public":
        try:
            await sess.client.set_chat_username(chat.id, clean_uname)
            final_uname = clean_uname
        except Exception as e:
            # Avoid leaving behind an empty private chat if claiming the public username fails
            try:
                if ctype == "supergroup":
                    await sess.client.delete_supergroup(chat.id)
                else:
                    await sess.client.delete_channel(chat.id)
            except Exception:
                pass
            raise ValueError(f"Could not set public username @{clean_uname}: {e}") from e

    created_channel = {
        "id": int(chat.id),
        "title": chat.title or clean_title,
        "username": final_uname,
        "type": ctype,
        "visibility": vis,
        "members_count": getattr(chat, "members_count", None),
        "is_creator": True,
        "is_admin": True,
        "already_registered": False,
    }
    sess.channels_cache = merge_admin_channel_cache(sess.channels_cache, [created_channel])
    return created_channel


def _build_saved_messages_notice(
    chat_title: str,
    chat_id: int,
    promoted_labels: List[str],
    new_env_pairs: List[Tuple[str, str]],
) -> Tuple[str, str]:
    """Return (html_message_for_saved_messages, plain_env_snippet)."""
    env_lines = [f"{var}={tok}" for var, tok in new_env_pairs]
    channels_hint = f"# Add {chat_id} to CHANNELSLIST if not already present"
    plain_snippet = "\n".join(env_lines)

    parts = [
        f"<b>✅ TG Stream Channel Setup Complete</b>",
        f"<b>Channel:</b> {html_lib.escape(chat_title)} (<code>{chat_id}</code>)",
        f"<b>Bots Added ({len(promoted_labels)}):</b> {html_lib.escape(', '.join(promoted_labels))}",
    ]
    if env_lines:
        parts.append("\n<b>🔑 Add these new worker token(s) to your <code>.env</code> file:</b>")
        parts.append(f"<pre>{html_lib.escape(plain_snippet)}</pre>")
    parts.append(f"\n<b>📺 Channel ID for <code>.env</code> <code>CHANNELSLIST</code>:</b>\n<code>{chat_id}</code>  <i>({html_lib.escape(channels_hint)})</i>")
    return "\n".join(parts), plain_snippet


async def add_workers_to_channel(
    sess: _ConnectedUserSession,
    chat_id: int,
    selected_keys: List[str],
    custom_tokens: List[str],
    privilege_flags: Optional[Dict[str, bool]] = None,
    register_in_stream: bool = False,
    notify_user: bool = True,
) -> Dict:
    """Add/promote selected configured bots and custom bot tokens to a channel."""
    from tgstream import controller

    privs = build_privileges(privilege_flags)
    token_lookup = _configured_token_map()
    targets: List[Dict] = []
    seen_tokens: set[str] = set()

    # 1) Configured bots chosen by key
    for key in selected_keys:
        if key == "main":
            tok = Telegram.BOT_TOKEN
            me = getattr(ClientManager.bot, "me", None)
            label = "Main Bot"
            env_var = "BOT_TOKEN"
        elif key == "helper":
            tok = Telegram.HELPER_BOT_TOKEN
            me = getattr(ClientManager.helper, "me", None)
            label = "Helper Bot"
            env_var = "HELPER_BOT_TOKEN"
        elif key.startswith("worker:"):
            try:
                wid = int(key.split(":", 1)[1])
            except ValueError:
                continue
            tok = TokenParser.parse_from_config().get(wid, "")
            c = ClientManager.multi_clients.get(wid)
            me = getattr(c, "me", None) if c else None
            label = f"Worker #{wid}"
            env_var = f"MULTI_TOKEN{wid}"
        else:
            continue

        if not tok or tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        targets.append({
            "key": key,
            "label": label,
            "token": tok,
            "env_var": env_var,
            "is_new_token": False,
            "bot_id": getattr(me, "id", None),
            "username": getattr(me, "username", None) or "",
        })

    # 2) Custom bot tokens pasted by user
    for idx, raw_tok in enumerate(custom_tokens, start=1):
        tok = raw_tok.strip()
        if not tok or tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        existing = token_lookup.get(tok)
        targets.append({
            "key": existing[0] if existing else f"custom:{idx}",
            "label": existing[1] if existing else f"Custom Bot #{idx}",
            "token": tok,
            "env_var": existing[1] if existing else None,
            "is_new_token": existing is None,
            "bot_id": None,
            "username": "",
        })

    if not targets:
        raise ValueError(ERROR_MESSAGES["select_bot_or_token"])

    chat_obj = await sess.client.get_chat(chat_id)
    chat_title = getattr(chat_obj, "title", None) or str(chat_id)
    if chat_title and chat_title != str(chat_id):
        membership = ClientManager.channel_membership.get(chat_id)
        if membership:
            membership["title"] = chat_title
        else:
            ClientManager.channel_membership[chat_id] = {"cid": chat_id, "title": chat_title}

    results: List[Dict] = []
    promoted_labels: List[str] = []
    new_token_objs: List[Dict] = []

    for item in targets:
        entry_res = {
            "key": item["key"],
            "label": item["label"],
            "username": item["username"],
            "bot_id": item["bot_id"],
            "is_new_token": item["is_new_token"],
            "ok": False,
            "error": None,
        }
        try:
            flood_key = f"channel-action:{item['key']}"
            await USER_FLOOD_LOCKS[flood_key].wait_if_locked()

            # Resolve missing username / id via Bot API getMe
            if not item["username"] or not item["bot_id"]:
                info = await resolve_bot_token_info(item["token"])
                item["bot_id"] = info["id"]
                item["username"] = info["username"]
                entry_res["bot_id"] = info["id"]
                entry_res["username"] = info["username"]

            peer_ref = f"@{item['username']}" if item["username"] else int(item["bot_id"])
            try:
                user_peer = await sess.client.get_users(peer_ref)
                target_user_id = user_peer.id
            except Exception:
                target_user_id = item["bot_id"] or peer_ref

            for attempt in range(2):
                try:
                    await sess.client.promote_chat_member(
                        chat_id,
                        target_user_id,
                        privileges=privs,
                    )
                    break
                except FloodWait as fw:
                    USER_FLOOD_LOCKS[flood_key].set_lock(fw.value + 1)
                    if fw.value <= 15 and attempt == 0:
                        await USER_FLOOD_LOCKS[flood_key].wait_if_locked()
                        continue
                    raise

            entry_res["ok"] = True
            tag = f"@{item['username']}" if item["username"] else item["label"]
            promoted_labels.append(f"{item['label']} ({tag})")
            if item["is_new_token"]:
                new_token_objs.append(item)
        except Exception as e:
            entry_res["error"] = str(e)
            LOGGER.warning(f"[{format_channel_label(chat_id, chat_title)}] Failed adding {item['label']}: {e}")

        results.append(entry_res)

    new_vars = _next_multi_token_vars(len(new_token_objs))
    new_env_pairs = [(var, obj["token"]) for var, obj in zip(new_vars, new_token_objs)]
    notice_html, env_snippet = _build_saved_messages_notice(
        chat_title=chat_title,
        chat_id=chat_id,
        promoted_labels=promoted_labels or ["None"],
        new_env_pairs=new_env_pairs,
    )

    notified = False
    if notify_user and promoted_labels:
        try:
            await send_user_text(sess.client, "me", notice_html)
            notified = True
        except Exception as e:
            LOGGER.warning(f"[{format_channel_label(chat_id, chat_title)}] Failed sending Saved Messages reminder: {e}")

    registered_now = False
    if register_in_stream and promoted_labels:
        if chat_id not in controller.playlist_managers:
            try:
                await controller.add_channel(chat_id, start_now=True)
                registered_now = True
            except Exception as e:
                LOGGER.warning(f"[{format_channel_label(chat_id, chat_title)}] Auto-register after worker add failed: {e}")
        else:
            await ClientManager.check_channels_membership([chat_id])
    elif chat_id in controller.playlist_managers and promoted_labels:
        await ClientManager.check_channels_membership([chat_id])

    for channel in sess.channels_cache:
        if int(channel["id"]) == chat_id:
            channel["already_registered"] = chat_id in controller.playlist_managers
            break

    return {
        "chat_id": chat_id,
        "chat_title": chat_title,
        "results": results,
        "added": [result for result in results if result["ok"]],
        "failed": [result for result in results if not result["ok"]],
        "promoted_count": len(promoted_labels),
        "new_env_vars": [v for v, _ in new_env_pairs],
        "env_snippet": env_snippet,
        "notified_saved_messages": notified,
        "registered_now": registered_now,
        "channels": sess.channels_cache,
    }
