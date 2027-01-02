import asyncio
from collections import deque
import hmac
import html as html_lib
import json
import os
from pathlib import Path
from time import monotonic, time
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import APIKeyCookie
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from tgstream import StartTime, __author__, __title__, __version__
from tgstream.config import Telegram
from tgstream.handlers.status_formatters import fmt_next_schedule_start
from tgstream.helpers import channel_setup
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.seek_preview import (
    VIDEO_COVER_SEEK_SECONDS,
    extract_seek_preview,
    probe_video_metadata,
)
from tgstream.helpers.restart import (
    WEB_RESTART_TTL_SEC,
    create_web_restart_challenge,
    initiate_web_restart,
    invalidate_web_restart_challenge,
    is_restart_in_progress,
    send_web_restart_codes,
    verify_web_restart_challenge,
)
from tgstream.helpers.tgstream_client import ClientManager, FloodController
from tgstream.logger import format_channel_label, get_logger
from tgstream.content import ALERT_TITLES, ERROR_MESSAGES, UI_MESSAGES
from tgstream.utils.pro import (
    format_seek_ts,
    get_thumb_download_target,
    is_media,
    is_video_document,
    parse_seek_spec,
)
from tgstream.web import get_asset_version, load_template

LOGGER = get_logger("tgstream.admin_web")

admin_router = APIRouter(prefix="/admin", tags=["Admin API"])

_METRICS_HISTORY: deque[dict] = deque(maxlen=40)
_LAST_METRICS_SAMPLE_AT: float = 0.0


def _sample_metrics(channels: list[dict]) -> list[dict]:
    global _LAST_METRICS_SAMPLE_AT
    now = monotonic()
    if now - _LAST_METRICS_SAMPLE_AT >= 2.5 or not _METRICS_HISTORY:
        from tgstream.helpers.hls_cleaner import VideoSegmentJob

        _LAST_METRICS_SAMPLE_AT = now
        total_speed = sum(float((ch.get("stream") or {}).get("speed") or 0) for ch in channels)
        active_streams = sum(1 for ch in channels if ch.get("stream_state") == "live")
        _METRICS_HISTORY.append({
            "ts": int(time()),
            "speed_bps": round(total_speed, 1),
            "total_load": sum(ClientManager.work_loads.values()),
            "active_streams": active_streams,
            "flood_waits": FloodController.total_flood_waits,
            "ffmpeg_restarts": VideoSegmentJob.total_ffmpeg_restarts,
        })
    return list(_METRICS_HISTORY)
admin_ui_router = APIRouter()

_LOGIN_MAX_ATTEMPTS = 5
_LOGIN_WINDOW_SEC = 300.0
_LOGIN_LOCK_SEC = 300.0
_MAX_LOG_READ_BYTES = 1024 * 1024
_PRESETS_PATH = Path("playlist") / "presets.json"


_DEFAULT_PRESETS = {
    "Auto (24/7)": {
        "video_quality": "auto",
        "schedule": {"enabled": False, "start_at": "", "pause_at": "", "slots": []},
    },
    "Copy (Zero CPU)": {
        "video_quality": "copy",
        "schedule": {"enabled": False, "start_at": "", "pause_at": "", "slots": []},
    },
    "720p Daytime (07:00-23:00)": {
        "video_quality": "720p",
        "schedule": {
            "enabled": True,
            "start_at": "07:00",
            "pause_at": "23:00",
            "slots": [{"enabled": True, "start_at": "07:00", "pause_at": "23:00"}],
        },
    },
}


def _load_presets() -> dict:
    try:
        if _PRESETS_PATH.is_file():
            data = json.loads(_PRESETS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return data
    except Exception:
        pass
    _save_presets(_DEFAULT_PRESETS)
    return dict(_DEFAULT_PRESETS)


def _save_presets(presets: dict) -> None:
    _PRESETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PRESETS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(presets, indent=2), encoding="utf-8")
    tmp.replace(_PRESETS_PATH)

_login_failures: Dict[str, List[float]] = {}
_login_locked_until: Dict[str, float] = {}
_admin_session_cookie = APIKeyCookie(name="tgstream_admin", auto_error=False)


class RestartConfirmPayload(BaseModel):
    challenge_id: str
    code: str


class LoginPayload(BaseModel):
    username: str
    password: str


class JumpPayload(BaseModel):
    msg_id: int
    start_at: Optional[float] = None
    position: Optional[str] = None
    duration_sec: Optional[float] = None


class SeekPayload(BaseModel):
    seconds: Optional[float] = None
    delta: Optional[float] = None
    position: Optional[str] = None


class AddChannelPayload(BaseModel):
    cid: int
    start_now: bool = True


class UserSessionConnectPayload(BaseModel):
    session_string: str = ""
    use_env: bool = False


class QrPasswordPayload(BaseModel):
    qr_id: str
    password: str


class CreateChannelPayload(BaseModel):
    title: str
    description: str = ""
    channel_type: str = "channel"
    visibility: str = "private"
    username: str = ""


class AddWorkersPayload(BaseModel):
    chat_id: int
    selected_bots: List[str] = Field(default_factory=list)
    custom_tokens: List[str] = Field(default_factory=list)
    privileges: Dict[str, bool] = Field(default_factory=dict)
    register_in_stream: bool = False
    notify_user: bool = True


class ResolveBotsPayload(BaseModel):
    tokens: List[str] = Field(default_factory=list)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _prune_rate_limits(now: float) -> None:
    expired_locks = [ip for ip, until in _login_locked_until.items() if until <= now]
    for ip in expired_locks:
        _login_locked_until.pop(ip, None)

    cutoff = now - _LOGIN_WINDOW_SEC
    for ip in list(_login_failures.keys()):
        recent = [ts for ts in _login_failures[ip] if ts > cutoff]
        if recent:
            _login_failures[ip] = recent
        else:
            _login_failures.pop(ip, None)


def _check_login_rate_limit(ip: str) -> int:
    now = monotonic()
    _prune_rate_limits(now)
    until = _login_locked_until.get(ip)
    if until and until > now:
        return max(1, int(until - now))
    return 0


def _record_login_failure(ip: str) -> None:
    now = monotonic()
    _prune_rate_limits(now)
    attempts = _login_failures.setdefault(ip, [])
    attempts.append(now)
    if len(attempts) >= _LOGIN_MAX_ATTEMPTS:
        _login_locked_until[ip] = now + _LOGIN_LOCK_SEC
        _login_failures.pop(ip, None)
        schedule_log_alert(
            ALERT_TITLES["admin_login_rate_limited"],
            [("Source IP", ip), ("Lockout", f"{int(_LOGIN_LOCK_SEC)}s")],
            level="WARNING",
            key=f"admin_lock:{ip}",
            cooldown=300.0,
        )


def _clear_login_failures(ip: str) -> None:
    _login_failures.pop(ip, None)
    _login_locked_until.pop(ip, None)


def is_admin_authenticated(request: Request) -> bool:
    session = getattr(request, "session", None)
    if not session or session.get("admin_auth") is not True:
        return False
    sess_user = str(session.get("admin_user", ""))
    return hmac.compare_digest(sess_user, Telegram.ADMIN_USERNAME)


def require_admin(
    request: Request,
    _session_cookie: Optional[str] = Depends(_admin_session_cookie),
) -> str:
    if not is_admin_authenticated(request):
        raise HTTPException(status_code=401, detail=ERROR_MESSAGES["authentication_required"])
    return Telegram.ADMIN_USERNAME


def _schedule_admin_action_failed(action: str, error: object, cid: Optional[int] = None) -> None:
    details = [
        ("Action", action),
        ("Error", str(error)[:180]),
    ]
    if cid is not None:
        details.insert(1, ("Channel", cid))
    schedule_log_alert(
        ALERT_TITLES["admin_action_failed"],
        details,
        level="ERROR",
        key=f"admin_action_failed:{action}:{cid or 'global'}",
        cooldown=60.0,
    )


def _ctrl():
    from tgstream import controller

    return controller


def _get_pm(cid: int):
    pm = _ctrl().playlist_managers.get(cid)
    if not pm:
        raise HTTPException(status_code=404, detail=f"Channel {cid} not found")
    return pm


def _build_overview() -> dict:
    from tgstream.helpers import web_server
    from tgstream.helpers.stream_controller import StreamController

    controller = _ctrl()
    local_base, network_base = web_server.get_base_urls()
    channels = []
    for cid, pm in controller.playlist_managers.items():
        st = controller.status(cid)
        ctrl = st.get("controller") or {}
        stream = st.get("stream") or {}
        playback = st.get("playback") or {}
        player = st.get("player") or {}
        plist = st.get("playlist") or {}
        hls = controller.hls_sessions.get(cid)
        hls_ready = bool(
            hls and hls.running and (hls.latest_playlist or os.path.isfile(hls.playlist_path))
        )

        from datetime import datetime
        from tgstream import timezone as tz
        now_hm = datetime.now(tz).strftime("%H:%M")
        sched = st.get("schedule") or {"enabled": False, "start_at": "", "pause_at": ""}
        in_scheduled_pause = web_server._is_channel_scheduled_off(controller, cid, sched, now_hm)
        schedule_active = bool(
            ctrl.get("running")
            and StreamController._is_in_scheduled_window(sched, now_hm)
        )
        schedule_paused = bool(
            sched.get("enabled")
            and StreamController._schedule_windows(sched)
            and ctrl.get("running")
            and (
                in_scheduled_pause
                or cid in (getattr(controller, "_scheduled_paused", None) or ())
            )
        )
        next_start = fmt_next_schedule_start(sched, now_hm)

        stream_state = web_server._classify_stream_state(ctrl, stream, in_scheduled_pause)
        hls_ready = hls_ready and not schedule_paused and web_server._is_playback_allowed(
            ctrl,
            stream_state,
            bool(ctrl.get("paused_idle")),
            schedule_paused,
        )

        cur_msg_id = player.get("current_id") or stream.get("msg_id")
        try:
            cur_msg_id_int = int(cur_msg_id) if cur_msg_id is not None else 0
        except (TypeError, ValueError):
            cur_msg_id_int = 0
        stream_mid = stream.get("msg_id")
        switching = bool(
            not ctrl.get("paused_idle")
            and not ctrl.get("paused")
            and not in_scheduled_pause
            and cur_msg_id_int > 0
            and stream_mid is not None
            and str(stream_mid) != str(cur_msg_id_int)
        )
        default_file_name = (
            f"Scheduled off-hours (starts {next_start})"
            if stream_state == "scheduled" and next_start
            else ("Scheduled off-hours" if stream_state == "scheduled" else ("Sleeping..." if ctrl.get("paused_idle") else "Preparing..."))
        )

        channels.append({
            "cid": cid,
            "channel_name": plist.get("channel_name") or str(cid),
            "stream_state": stream_state,
            "schedule_active": schedule_active,
            "schedule_paused": schedule_paused,
            "controller": {
                "running": bool(ctrl.get("running")),
                "paused": bool(ctrl.get("paused")),
                "paused_idle": bool(ctrl.get("paused_idle")),
                "in_scheduled_pause": in_scheduled_pause,
                "next_start_at": next_start,
                "client_index": controller.last_client.get(cid),
            },
            "stream": {
                "running": bool(stream.get("running")),
                "msg_id": cur_msg_id,
                "thumb_url": f"/api/v1/admin/channel/{cid}/message/{cur_msg_id_int}/thumb" if cur_msg_id_int > 0 else "",
                "file_name": default_file_name if stream_state == "scheduled" else (
                    f"Switching to Msg #{cur_msg_id_int}..." if switching else (stream.get("file_name") or default_file_name)
                ),
                "progress": 0 if switching else stream.get("progress", 0),
                "bytes_sent": 0 if switching else stream.get("bytes_sent", 0),
                "file_size": 0 if switching else stream.get("file_size", 0),
                "speed": 0 if switching else stream.get("speed", 0),
                "duration": 0 if switching else stream.get("duration", 0),
                "current_part": 0 if switching else stream.get("current_part", 0),
                "total_parts": 0 if switching else stream.get("total_parts", 0),
            },
            "playback": {
                "duration_sec": playback.get("duration_sec", 0),
                "elapsed_sec": playback.get("elapsed_sec", 0),
                "remaining_sec": playback.get("remaining_sec"),
                "ends_at_ts": playback.get("ends_at_ts"),
            },
            "player": {
                "current_index": (player.get("current_index", 0) + 1) if player.get("playlist_size") else 0,
                "playlist_size": player.get("playlist_size", 0),
                "current_id": player.get("current_id"),
                "next_id": player.get("next_id"),
                "mode": player.get("mode", "loop-always"),
            },
            "playlist": {
                "state": plist.get("state", "stopped"),
                "running": bool(pm.running),
                "paused": bool(pm._paused),
                "scheduled_off": in_scheduled_pause,
                "playlist_size": plist.get("playlist_size", 0),
                "latest_id": plist.get("latest_id", 0),
                "check_interval": plist.get("check_interval", 3600),
                "next_scan_in": plist.get("next_scan_in"),
                "batch_size": plist.get("batch_size", 200),
            },
            "hls_ready": hls_ready,
            "hls_path": f"/hls/{cid}/index.m3u8",
            "logo_url": f"/api/channel/{cid}/logo",
            "local_hls_url": f"{local_base}/hls/{cid}/index.m3u8",
            "network_hls_url": f"{network_base}/hls/{cid}/index.m3u8" if network_base else None,
            "membership": ClientManager.channel_membership.get(cid),
            "playback_mode": st.get("playback_mode", "loop-all"),
            "audio_lang": st.get("audio_lang", ""),
            "video_quality": st.get("video_quality", "auto"),
            "category": getattr(pm, "category", ""),
            "sort_order": int(getattr(pm, "sort_order", 0) or 0),
            "play_next_queue": st.get("play_next_queue", []),
            "schedule": st.get("schedule") or {"enabled": False, "start_at": "", "pause_at": ""},
            "failed_count": st.get("failed_count", 0),
            "failed_tracks": pm.get_failed_tracks() if hasattr(pm, "get_failed_tracks") else [],
            "media_streams": st.get("media_streams") or {"video": {}, "audio": []},
            "upcoming": st.get("upcoming") or [],
            "viewers": controller.get_viewer_stats(cid)["active_viewers"] if hasattr(controller, "get_viewer_stats") else 0,
            "peak_viewers": controller.get_viewer_stats(cid)["peak_viewers"] if hasattr(controller, "get_viewer_stats") else 0,
            "egress_bytes": controller.get_viewer_stats(cid)["egress_bytes"] if hasattr(controller, "get_viewer_stats") else 0,
        })

    channels.sort(key=lambda item: int(item.get("sort_order", 0) or 0))

    workers = []
    for cid in sorted(ClientManager.multi_clients.keys()):
        client = ClientManager.multi_clients[cid]
        me = getattr(client, "me", None)
        load = ClientManager.work_loads.get(cid, 0)
        cooldown_rem = (
            round(controller.get_worker_cooldown_remaining(cid), 1)
            if hasattr(controller, "get_worker_cooldown_remaining")
            else 0.0
        )
        workers.append({
            "id": cid,
            "username": getattr(me, "username", None) or "NoUsername",
            "dc_id": ClientManager.client_dc_map.get(cid, "?"),
            "load": load,
            "cooldown_sec": cooldown_rem,
            "status": "cooldown" if cooldown_rem > 0 else ("busy" if load > 0 else "idle"),
        })

    from tgstream.helpers.hls_cleaner import VideoSegmentJob
    metrics_history = _sample_metrics(channels)

    return {
        "system": {
            "title": __title__,
            "version": __version__,
            "author": __author__,
            "uptime_sec": int(max(0, time() - StartTime)),
            "main_bot": ClientManager.BNAME or "offline",
            "helper_bot": ClientManager.HNAME or "offline",
            "worker_count": len(ClientManager.multi_clients),
            "total_load": sum(ClientManager.work_loads.values()),
            "flood_waits": FloodController.total_flood_waits,
            "ffmpeg_restarts": VideoSegmentJob.total_ffmpeg_restarts,
            "worker_failovers": getattr(controller, "worker_failovers", 0),
            "active_viewers": controller.get_viewer_stats()["active_viewers"] if hasattr(controller, "get_viewer_stats") else 0,
            "peak_viewers": controller.get_viewer_stats()["peak_viewers"] if hasattr(controller, "get_viewer_stats") else 0,
            "total_egress_bytes": controller.get_viewer_stats()["egress_bytes"] if hasattr(controller, "get_viewer_stats") else 0,
            "local_base": local_base,
            "network_base": network_base,
            "owner_id": Telegram.OWNER_ID,
        },
        "channels": channels,
        "presets": _load_presets(),
        "configured_channels": list(dict.fromkeys(int(cid) for cid in Telegram.CHANNELSLIST)),
        "channels_dict": Telegram.CHANNELS_DICT,
        "workers": workers,
        "metrics_history": metrics_history,
    }


@admin_router.post("/login")
async def admin_login(payload: LoginPayload, request: Request):
    ip = _client_ip(request)
    retry_after = _check_login_rate_limit(ip)
    if retry_after > 0:
        LOGGER.warning(f"Blocked rate-limited admin login from {ip} ({retry_after}s remaining)")
        return JSONResponse(
            {"detail": f"Too many failed attempts. Try again in {retry_after}s."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    user_ok = hmac.compare_digest(payload.username.strip(), Telegram.ADMIN_USERNAME)
    pass_ok = hmac.compare_digest(payload.password, Telegram.ADMIN_PASSWORD)
    if not (user_ok and pass_ok):
        _record_login_failure(ip)
        LOGGER.warning(f"Failed admin login attempt for user={payload.username!r} from {ip}")
        schedule_log_alert(
            ALERT_TITLES["admin_web_login_failed"],
            [("Attempted User", payload.username.strip() or "<empty>"), ("Source IP", ip)],
            level="WARNING",
            key=f"admin_fail:{ip}",
            cooldown=60.0,
        )
        raise HTTPException(status_code=401, detail=ERROR_MESSAGES["invalid_username_password"])

    _clear_login_failures(ip)
    request.session["admin_auth"] = True
    request.session["admin_user"] = Telegram.ADMIN_USERNAME
    LOGGER.info(f"Admin logged in from {ip}")
    schedule_log_alert(
        ALERT_TITLES["admin_web_login"],
        [("User", Telegram.ADMIN_USERNAME), ("Source IP", ip)],
        level="INFO",
        key=f"admin_login:{ip}",
        cooldown=300.0,
    )
    return JSONResponse({"ok": True, "username": Telegram.ADMIN_USERNAME})


@admin_router.post("/logout")
async def admin_logout(request: Request):
    request.session.clear()
    return JSONResponse({"ok": True})


@admin_router.get("/overview")
async def admin_overview(_: str = Depends(require_admin)):
    return JSONResponse(_build_overview())


@admin_router.get("/status")
async def admin_status(_: str = Depends(require_admin)):
    from tgstream.helpers.web_server import _collect_status_payload

    return JSONResponse(_collect_status_payload())


@admin_router.post("/streams/{action}")
async def admin_all_streams(action: str, _: str = Depends(require_admin)):
    from datetime import datetime
    from tgstream import timezone as tz
    from tgstream.helpers import web_server

    controller = _ctrl()
    skipped_scheduled = 0
    now_hm = datetime.now(tz).strftime("%H:%M")
    if action == "start_all":
        for cid, pm in list(controller.playlist_managers.items()):
            ctrl = controller.states.get(cid) or {}
            if not ctrl.get("running") and web_server._is_channel_scheduled_off(
                controller, cid, getattr(pm, "schedule", None), now_hm
            ):
                skipped_scheduled += 1
        await controller.start()
    elif action == "stop_all":
        await controller.stop()
    elif action == "pause_all":
        for cid in list(controller.playlist_managers):
            ctrl = controller.states.get(cid) or {}
            if ctrl.get("running") and not ctrl.get("paused") and not ctrl.get("paused_idle"):
                controller.pause(cid)
    elif action == "resume_all":
        for cid, pm in list(controller.playlist_managers.items()):
            ctrl = controller.states.get(cid) or {}
            sched = getattr(pm, "schedule", None)
            if ctrl.get("running") and (ctrl.get("paused") or ctrl.get("paused_idle")):
                if web_server._is_channel_scheduled_off(controller, cid, sched, now_hm):
                    skipped_scheduled += 1
                    continue
                controller.resume(cid)
    elif action == "restart_all":
        for cid, pm in list(controller.playlist_managers.items()):
            ctrl = controller.states.get(cid) or {}
            sched = getattr(pm, "schedule", None)
            is_sched_off = web_server._is_channel_scheduled_off(controller, cid, sched, now_hm)
            if ctrl.get("running") and not ctrl.get("paused") and not (ctrl.get("paused_idle") and is_sched_off):
                await controller.restart(cid)
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported action: {action}")
    schedule_log_alert(
        ALERT_TITLES["admin_bulk_stream_action"],
        [("Action", action), ("Channels", len(controller.playlist_managers))],
        level="INFO",
        key=f"admin_all:{action}",
        cooldown=15.0,
    )
    return JSONResponse({
        "ok": True,
        "action": action,
        "skipped_scheduled": skipped_scheduled,
        "overview": _build_overview(),
    })


@admin_router.post("/channel_access/refresh")
async def admin_refresh_channel_access(_: str = Depends(require_admin)):
    channels = list(_ctrl().playlist_managers.keys())
    await ClientManager.check_channels_membership(channels)
    return JSONResponse({"ok": True, "overview": _build_overview()})


@admin_router.post("/channels/add")
async def admin_add_channel(payload: AddChannelPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    cid = payload.cid
    if cid in controller.playlist_managers:
        raise HTTPException(status_code=409, detail=f"Channel {cid} already registered")
    try:
        await controller.add_channel(cid, start_now=payload.start_now)
    except ValueError as e:
        _schedule_admin_action_failed("add-channel", e, cid)
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        _schedule_admin_action_failed("add-channel", e, cid)
        raise HTTPException(status_code=500, detail=f"Failed adding channel: {e}")
    return JSONResponse({"ok": True, "cid": cid, "overview": _build_overview()})


@admin_router.delete("/channel/{cid}")
async def admin_remove_channel(cid: int, _: str = Depends(require_admin)):
    controller = _ctrl()
    if not await controller.remove_channel(cid):
        _schedule_admin_action_failed("remove-channel", "Channel not found", cid)
        raise HTTPException(status_code=404, detail=f"Channel {cid} not found")
    return JSONResponse({"ok": True, "cid": cid, "overview": _build_overview()})


@admin_router.post("/channel/{cid}/stream/{action}")
async def admin_channel_stream(cid: int, action: str, _: str = Depends(require_admin)):
    controller = _ctrl()
    pm = _get_pm(cid)
    action_message = None
    try:
        def _in_sched_off() -> bool:
            from datetime import datetime
            from tgstream import timezone as tz
            from tgstream.helpers import web_server
            now_hm = datetime.now(tz).strftime("%H:%M")
            return web_server._is_channel_scheduled_off(
                controller, cid, getattr(pm, "schedule", None), now_hm
            )

        if action == "start":
            ctrl = (getattr(controller, "states", None) or {}).get(cid) or {}
            if ctrl.get("running"):
                action_message = UI_MESSAGES["stream_already_active"]
            else:
                was_sched = _in_sched_off()
                await controller.start(cid)
                if was_sched:
                    action_message = UI_MESSAGES["started_schedule_override"]
        elif action == "stop":
            await controller.stop(cid)
        elif action == "pause":
            ctrl = controller.states.get(cid) or {}
            if not ctrl.get("running"):
                action_message = UI_MESSAGES["no_active_stream_to_pause"]
            elif ctrl.get("paused") or ctrl.get("paused_idle"):
                action_message = UI_MESSAGES["channel_already_paused"]
            else:
                controller.pause(cid)
                action_message = UI_MESSAGES["playback_paused_schedule_unchanged"]
        elif action == "resume":
            ctrl = (getattr(controller, "states", None) or {}).get(cid) or {}
            if ctrl and not ctrl.get("running"):
                action_message = UI_MESSAGES["not_running_use_start"]
            elif ctrl and not ctrl.get("paused") and not ctrl.get("paused_idle"):
                action_message = UI_MESSAGES["stream_already_active"]
            else:
                was_sched = _in_sched_off()
                controller.resume(cid)
                if was_sched:
                    action_message = UI_MESSAGES["resumed_schedule_override"]
        elif action == "next":
            controller.next_video(cid)
        elif action == "prev":
            controller.previous_video(cid)
        elif action == "skip":
            controller.skip(cid)
        elif action == "restart":
            await controller.restart(cid)
        elif action == "reset":
            await controller.reset(cid)
        else:
            error = f"Unsupported stream action: {action}"
            _schedule_admin_action_failed("stream-action", error, cid)
            raise HTTPException(status_code=400, detail=error)
    except HTTPException:
        raise
    except Exception as e:
        _schedule_admin_action_failed(f"stream-{action}", e, cid)
        raise HTTPException(status_code=500, detail=f"Stream action failed: {e}")
    result = {"ok": True, "cid": cid, "action": action, "overview": _build_overview()}
    if action_message:
        result["message"] = action_message
    return JSONResponse(result)


@admin_router.post("/channel/{cid}/jump")
async def admin_channel_jump(cid: int, payload: JumpPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    start_sec = 0.0
    pos_text = (payload.position or "").strip()
    if pos_text:
        dur = float(payload.duration_sec or 0.0)
        if dur <= 0:
            st = controller.status(cid)
            if (st.get("stream") or {}).get("msg_id") == payload.msg_id:
                dur = float((st.get("playback") or {}).get("duration_sec") or 0.0)
        try:
            start_sec = parse_seek_spec(pos_text, current_sec=0.0, duration_sec=dur)
        except ValueError as e:
            _schedule_admin_action_failed("jump", e, cid)
            raise HTTPException(status_code=400, detail=str(e))
    elif payload.start_at is not None:
        start_sec = max(0.0, float(payload.start_at))

    ok = (
        controller.play_now(cid, payload.msg_id, start_at=start_sec)
        if start_sec > 0
        else controller.play_now(cid, payload.msg_id)
    )
    if not ok:
        _schedule_admin_action_failed("jump", f"Message ID {payload.msg_id} not found", cid)
        raise HTTPException(status_code=404, detail=f"Message ID {payload.msg_id} not found in playlist")
    return JSONResponse({
        "ok": True,
        "cid": cid,
        "msg_id": payload.msg_id,
        "start_at": round(start_sec, 1),
        "overview": _build_overview(),
    })


@admin_router.post("/channel/{cid}/seek")
async def admin_channel_seek(cid: int, payload: SeekPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    st = controller.status(cid)
    pb = st.get("playback") or {}
    cur_elapsed = float(pb.get("elapsed_sec") or 0.0)
    duration_sec = float(pb.get("duration_sec") or 0.0)

    pos_text = (payload.position or "").strip()
    if pos_text and "%" in pos_text and duration_sec <= 0:
        active_msg_id = int((st.get("stream") or {}).get("msg_id") or (st.get("player") or {}).get("current_id") or 0)
        if active_msg_id > 0:
            msg, dl_client = await _fetch_admin_channel_message(cid, active_msg_id)
            if msg is not None and dl_client is not None and is_video_document(msg):
                try:
                    probed = await probe_video_metadata(
                        dl_client,
                        cid,
                        active_msg_id,
                        client_index=_client_worker_index(dl_client),
                    )
                    duration_sec = float(probed.get("duration") or 0.0)
                except Exception:
                    pass
    try:
        if pos_text:
            target_sec = parse_seek_spec(pos_text, current_sec=cur_elapsed, duration_sec=duration_sec)
            target_sec = controller.seek(cid, seconds=target_sec)
        elif payload.delta is not None:
            target_sec = controller.seek(cid, delta=payload.delta)
        elif payload.seconds is not None:
            target_sec = controller.seek(cid, seconds=payload.seconds)
        else:
            raise HTTPException(status_code=400, detail=ERROR_MESSAGES["provide_position_delta"])
    except ValueError as e:
        _schedule_admin_action_failed("seek", e, cid)
        raise HTTPException(status_code=400, detail=str(e))

    return JSONResponse({
        "ok": True,
        "cid": cid,
        "seek_sec": target_sec,
        "seek_label": format_seek_ts(target_sec),
        "overview": _build_overview(),
    })


@admin_router.get("/channel/{cid}/seek-preview")
async def admin_channel_seek_preview(
    cid: int,
    seconds: Optional[float] = None,
    msg_id: Optional[int] = None,
    position: Optional[str] = None,
    _: str = Depends(require_admin),
):
    if seconds is not None and position is not None:
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["provide_position_delta"])
    if seconds is None and position is None:
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["provide_position_delta"])

    controller = _ctrl()
    _get_pm(cid)
    st = controller.status(cid)
    active_msg_id = int(msg_id or ((st.get("playback") or {}).get("msg_id") or 0))
    if active_msg_id <= 0:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["no_active_video"])

    msg, dl_client = await _fetch_admin_channel_message(cid, active_msg_id)
    if msg is None or dl_client is None:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["video_message_not_found"])

    media = is_media(msg)
    if position is not None:
        duration_sec = float(getattr(media, "duration", 0) or 0)
        if duration_sec <= 0:
            duration_sec = float((st.get("playback") or {}).get("duration_sec") or 0.0)
        if duration_sec <= 0 and "%" in position and is_video_document(msg):
            try:
                probed = await probe_video_metadata(
                    dl_client,
                    cid,
                    active_msg_id,
                    client_index=_client_worker_index(dl_client),
                )
                duration_sec = float(probed.get("duration") or 0.0)
            except Exception:
                pass
        try:
            seconds = parse_seek_spec(position, current_sec=0.0, duration_sec=duration_sec)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if seconds is None or seconds < 0:
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["seek_timestamp_nonnegative"])

    try:
        if ClientManager.multi_clients:
            worker_index, worker_client = ClientManager.get_least_loaded()
            preview_client = worker_client
        else:
            worker_index = -1
            preview_client = dl_client

        preview_path = await extract_seek_preview(
            client=preview_client,
            cid=cid,
            msg_id=active_msg_id,
            seek_seconds=seconds,
            client_index=worker_index,
        )
        file_name = (
            getattr(media, "file_name", None)
            or f"video_{cid}_{active_msg_id}.mp4"
        )
        schedule_log_alert(
            ALERT_TITLES["seek_preview_created"],
            [
                ("Channel", cid),
                ("Msg ID", active_msg_id),
                ("File", file_name),
                ("Timestamp", format_seek_ts(seconds)),
                ("Worker", f"#{worker_index}" if worker_index >= 0 else "Main/Helper"),
            ],
            level="INFO",
            key=f"seek_preview_created:{cid}:{active_msg_id}:{int(round(seconds))}",
            cooldown=30.0,
            preview_path=str(preview_path),
        )
    except asyncio.TimeoutError:
        schedule_log_alert(
            ALERT_TITLES["seek_preview_timeout"],
            [
                ("Channel", cid),
                ("Msg ID", active_msg_id),
                ("Timestamp", format_seek_ts(seconds)),
            ],
            level="WARNING",
            key=f"seek_preview_timeout:{cid}:{active_msg_id}",
            cooldown=60.0,
        )
        raise HTTPException(status_code=504, detail=ERROR_MESSAGES["seek_preview_timed_out"])
    except Exception as e:
        LOGGER.warning(f"[{format_channel_label(cid)}] Seek preview failed at {seconds:.3f}s: {e}")
        schedule_log_alert(
            ALERT_TITLES["seek_preview_failed"],
            [
                ("Channel", cid),
                ("Msg ID", active_msg_id),
                ("Timestamp", format_seek_ts(seconds)),
                ("Error", str(e)[:140]),
            ],
            level="ERROR",
            key=f"seek_preview_failed:{cid}:{active_msg_id}",
            cooldown=60.0,
        )
        raise HTTPException(status_code=503, detail=f"Seek preview unavailable: {e}")

    return FileResponse(
        preview_path,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, no-store",
            "X-Seek-Preview-Timestamp": f"{seconds:.3f}",
        },
    )


@admin_router.post("/channel/{cid}/playlist/{action}")
async def admin_channel_playlist(cid: int, action: str, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
    try:
        if action in {"start", "restart", "resume", "scan"} and _ctrl().is_scheduled_off(cid):
            raise HTTPException(status_code=409, detail=UI_MESSAGES["playlist_scheduled_off"])
        if action == "start":
            await pm.start()
        elif action == "stop":
            await pm.stop()
        elif action == "restart":
            await pm.restart()
        elif action == "pause":
            pm.pause()
        elif action == "resume":
            pm.resume()
        elif action == "scan":
            pm.force_update()
        elif action == "clear":
            pm.clear()
        else:
            error = f"Unsupported playlist action: {action}"
            _schedule_admin_action_failed("playlist-action", error, cid)
            raise HTTPException(status_code=400, detail=error)
    except HTTPException:
        raise
    except Exception as e:
        _schedule_admin_action_failed(f"playlist-{action}", e, cid)
        raise HTTPException(status_code=500, detail=f"Playlist action failed: {e}")
    schedule_log_alert(
        ALERT_TITLES["admin_playlist_action"],
        [("Channel", cid), ("Action", action)],
        level="WARNING" if action in ("clear", "stop") else "INFO",
        key=f"pl_act:{cid}:{action}",
        cooldown=15.0,
    )
    return JSONResponse({"ok": True, "cid": cid, "action": action, "overview": _build_overview()})


@admin_router.get("/channel/{cid}/playlist/items")
async def admin_playlist_items(
    cid: int,
    offset: int = 0,
    limit: int = 60,
    q: str = "",
    _: str = Depends(require_admin),
):
    pm = _get_pm(cid)
    controller = _ctrl()
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    current_id = controller.playlist_players[cid].get_current() if cid in controller.playlist_players else None
    next_id = controller.playlist_players[cid].peek_next() if cid in controller.playlist_players else None

    raw_q = q.strip()
    low_q = raw_q.lower()
    pl = list(pm.playlist)
    full_total = len(pl)
    track_meta = getattr(pm, "track_meta", {}) or {}
    queued_set = set(getattr(pm, "play_next_queue", []) or [])

    def _build_item(idx: int, mid: int) -> dict:
        meta = track_meta.get(mid) or {}
        return {
            "index": idx + 1,
            "msg_id": mid,
            "is_current": mid == current_id,
            "is_next": mid == next_id,
            "is_queued": mid in queued_set,
            "file_name": str(meta.get("file_name") or ""),
            "duration_sec": float(meta.get("duration_sec") or 0.0),
        }

    if raw_q.startswith("#"):
        num_q = raw_q[1:].strip()
        items = [
            _build_item(idx, mid)
            for idx, mid in enumerate(pl)
            if not num_q or str(idx + 1).startswith(num_q)
        ]
    else:
        items = [
            _build_item(idx, mid)
            for idx, mid in enumerate(pl)
            if not raw_q
            or raw_q in str(mid)
            or low_q in str((track_meta.get(mid) or {}).get("file_name") or "").lower()
        ]

    ranges = []
    if full_total > limit:
        total_pages = (full_total + limit - 1) // limit
        chunk_pages = max(1, (total_pages + 15) // 16)
        step = chunk_pages * limit
        for s in range(0, full_total, step):
            e = min(full_total, s + step)
            ranges.append({
                "label": f"#{s + 1}–{e} (ID {pl[s]}–{pl[e - 1]})",
                "offset": s,
                "end": e,
            })

    total = len(items)
    cur_idx = int(getattr(pm, "current_index", 0) or 0)
    return JSONResponse({
        "cid": cid,
        "channel_name": getattr(pm, "channel_name", None) or str(cid),
        "current_index": cur_idx,
        "total": total,
        "full_total": full_total,
        "offset": offset,
        "ranges": ranges,
        "items": items[offset : offset + limit],
    })


async def _fetch_admin_channel_message(cid: int, msg_id: int):
    candidates = []
    for c in (ClientManager.bot, ClientManager.helper, *ClientManager.multi_clients.values()):
        if c is not None and c not in candidates:
            candidates.append(c)

    for c in candidates:
        try:
            fetched = await c.get_messages(int(cid), int(msg_id))
            if fetched and not getattr(fetched, "empty", False):
                return fetched, c
        except Exception:
            continue
    return None, None


def _client_worker_index(client) -> int:
    return next(
        (index for index, worker in ClientManager.multi_clients.items() if worker is client),
        -1,
    )


@admin_router.get("/channel/{cid}/message/{msg_id}/preview")
async def admin_channel_message_preview(
    cid: int,
    msg_id: int,
    _: str = Depends(require_admin),
):
    pm = _get_pm(cid)
    playlist = list(getattr(pm, "playlist", []) or [])
    pos = (playlist.index(msg_id) + 1) if msg_id in playlist else 0
    total = len(playlist)

    msg, dl_client = await _fetch_admin_channel_message(cid, msg_id)
    out = {
        "ok": True,
        "cid": cid,
        "msg_id": msg_id,
        "channel_name": getattr(pm, "channel_name", None) or str(cid),
        "index": pos,
        "total": total,
        "in_playlist": msg_id in playlist,
        "found": msg is not None,
        "file_name": f"Message #{msg_id}",
        "file_size": 0,
        "duration": 0,
        "width": 0,
        "height": 0,
        "mime_type": "",
        "caption": "",
        "has_thumb": False,
        "thumb_url": "",
    }
    if msg is None:
        return JSONResponse(out)

    media = getattr(msg, "video", None) or is_media(msg)
    if media:
        out["file_name"] = getattr(media, "file_name", None) or f"video_{cid}_{msg_id}.mp4"
        out["file_size"] = int(getattr(media, "file_size", 0) or 0)
        out["duration"] = int(getattr(media, "duration", 0) or 0)
        out["width"] = int(getattr(media, "width", 0) or 0)
        out["height"] = int(getattr(media, "height", 0) or 0)
        out["mime_type"] = getattr(media, "mime_type", None) or "video/*"
        document = getattr(msg, "document", None)
        document_mime_type = str(
            getattr(document, "mime_type", None) or getattr(media, "mime_type", "") or ""
        ).lower()
        document_video = (
            document is not None
            and not getattr(msg, "video", None)
            and document_mime_type.startswith("video/")
        )
        if document_video and (not out["duration"] or not out["width"] or not out["height"]):
            out["metadata_pending"] = True
        target_obj = get_thumb_download_target(msg) or getattr(msg, "photo", None)
        if target_obj is not None or document_video:
            out["has_thumb"] = True
            out["thumb_url"] = f"/api/v1/admin/channel/{cid}/message/{msg_id}/thumb"

    cap = getattr(msg, "caption", None) or ""
    if cap:
        cap = " ".join(str(cap).split())
        out["caption"] = cap if len(cap) <= 300 else cap[:297] + "…"

    if hasattr(pm, "cache_track_meta") and (out.get("file_name") or out.get("duration")):
        pm.cache_track_meta(msg_id, out.get("file_name", ""), float(out.get("duration") or 0.0))

    return JSONResponse(out)


@admin_router.get("/channel/{cid}/message/{msg_id}/metadata")
async def admin_channel_message_metadata(
    cid: int,
    msg_id: int,
    _: str = Depends(require_admin),
):
    _get_pm(cid)
    msg, dl_client = await _fetch_admin_channel_message(cid, msg_id)
    if msg is None or dl_client is None:
        raise HTTPException(status_code=404, detail="Message not found")

    media = getattr(msg, "document", None)
    mime_type = str(getattr(media, "mime_type", "") or "").lower()
    if media is None or getattr(msg, "video", None) or not mime_type.startswith("video/"):
        raise HTTPException(status_code=400, detail="Message is not a document video")

    details = {
        "duration": int(getattr(media, "duration", 0) or 0),
        "width": int(getattr(media, "width", 0) or 0),
        "height": int(getattr(media, "height", 0) or 0),
    }
    probe_error = None
    if not all(details.values()):
        try:
            probed = await probe_video_metadata(
                dl_client,
                cid,
                msg_id,
                client_index=_client_worker_index(dl_client),
            )
        except Exception as exc:
            probe_error = exc
            LOGGER.warning(
                "Could not probe document video metadata for channel %s message %s: %s",
                cid,
                msg_id,
                exc,
            )
        else:
            for key in ("duration", "width", "height"):
                details[key] = int(probed.get(key) or details[key])

    metadata_complete = bool(details["duration"] and details["width"] and details["height"])
    if probe_error:
        outcome = "Unavailable"
        alert_level = "WARNING"
    elif metadata_complete:
        outcome = "Complete"
        alert_level = "INFO"
    else:
        outcome = "Partial"
        alert_level = "WARNING"

    alert_details = [
        ("Channel", cid),
        ("Msg ID", msg_id),
        ("File", getattr(media, "file_name", None) or f"video_{cid}_{msg_id}"),
        ("Outcome", outcome),
        ("Duration", format_seek_ts(details["duration"]) if details["duration"] else "Unavailable"),
        (
            "Resolution",
            f"{details['width']}×{details['height']}"
            if details["width"] and details["height"]
            else "Unavailable",
        ),
    ]
    if probe_error:
        alert_details.append(("Reason", str(probe_error)[:140]))
    schedule_log_alert(
        ALERT_TITLES["document_video_preview"],
        alert_details,
        level=alert_level,
        key=f"document_video_preview:{cid}:{msg_id}",
        cooldown=600.0,
    )

    if probe_error:
        raise HTTPException(
            status_code=503,
            detail="Could not detect document video duration or resolution",
        )
    return JSONResponse({
        **details,
        "metadata_warning": "" if metadata_complete else "Some video details are unavailable.",
    })


@admin_router.get("/channel/{cid}/message/{msg_id}/thumb")
async def admin_channel_message_thumb(
    cid: int,
    msg_id: int,
    _: str = Depends(require_admin),
):
    _get_pm(cid)
    msg, dl_client = await _fetch_admin_channel_message(cid, msg_id)
    if msg is None or dl_client is None:
        raise HTTPException(status_code=404, detail="Message not found")

    target_obj = get_thumb_download_target(msg) or getattr(msg, "photo", None)
    thumb_id = getattr(target_obj, "file_id", None) if target_obj is not None else None
    if not thumb_id and isinstance(target_obj, str):
        thumb_id = target_obj
    if not thumb_id:
        if not is_video_document(msg):
            raise HTTPException(status_code=404, detail="Cover thumbnail unavailable")
        try:
            preview_path = await extract_seek_preview(
                client=dl_client,
                cid=cid,
                msg_id=msg_id,
                seek_seconds=VIDEO_COVER_SEEK_SECONDS,
                client_index=_client_worker_index(dl_client),
                exact_seek=True,
            )
        except Exception as exc:
            LOGGER.warning(
                "Could not extract document video cover for channel %s message %s: %s",
                cid,
                msg_id,
                exc,
            )
            raise HTTPException(status_code=503, detail="Could not generate video cover") from exc
        return FileResponse(
            preview_path,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=300"},
        )

    if not hasattr(dl_client, "download_media"):
        raise HTTPException(status_code=404, detail="Cover thumbnail unavailable")

    try:
        buf = await dl_client.download_media(thumb_id, in_memory=True)
        if buf is None:
            raise HTTPException(status_code=404, detail="Thumbnail empty")
        raw_bytes = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"Thumbnail fetch failed: {e}")

    if not raw_bytes:
        raise HTTPException(status_code=404, detail="Thumbnail empty")

    return Response(
        content=raw_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )


class PlaybackModePayload(BaseModel):
    mode: str = Field(..., min_length=1, max_length=32)


class AudioLangPayload(BaseModel):
    audio_lang: str = Field("", max_length=32)


class QueueNextPayload(BaseModel):
    msg_id: int


class VideoQualityPayload(BaseModel):
    quality: str = Field("auto", min_length=1, max_length=16)


class ScheduleSlotPayload(BaseModel):
    enabled: bool = True
    start_at: str = Field("", max_length=8)
    pause_at: str = Field("", max_length=8)


class SchedulePayload(BaseModel):
    enabled: bool = False
    start_at: str = Field("", max_length=8)
    pause_at: str = Field("", max_length=8)
    slots: Optional[List[ScheduleSlotPayload]] = None


@admin_router.post("/channel/{cid}/mode")
async def admin_channel_mode(cid: int, payload: PlaybackModePayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    mode = controller.set_playback_mode(cid, payload.mode)
    return JSONResponse({"ok": True, "cid": cid, "playback_mode": mode, "overview": _build_overview()})


@admin_router.post("/channel/{cid}/audio")
async def admin_channel_audio(cid: int, payload: AudioLangPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    audio_lang = controller.set_audio_lang(cid, payload.audio_lang)
    return JSONResponse({"ok": True, "cid": cid, "audio_lang": audio_lang, "overview": _build_overview()})


@admin_router.post("/channel/{cid}/queue-next")
async def admin_channel_queue_next(cid: int, payload: QueueNextPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    ok = controller.queue_next(cid, payload.msg_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Message ID {payload.msg_id} not found in playlist")
    return JSONResponse({"ok": True, "cid": cid, "msg_id": payload.msg_id, "overview": _build_overview()})


@admin_router.delete("/channel/{cid}/queue-next/{msg_id}")
async def admin_channel_unqueue_next(cid: int, msg_id: int, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    removed = controller.unqueue_next(cid, msg_id)
    return JSONResponse({
        "ok": True,
        "cid": cid,
        "msg_id": msg_id,
        "removed": removed,
        "overview": _build_overview(),
    })


@admin_router.delete("/channel/{cid}/queue-next")
async def admin_channel_clear_queue(cid: int, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    controller.clear_play_next_queue(cid)
    return JSONResponse({"ok": True, "cid": cid, "overview": _build_overview()})


@admin_router.post("/channel/{cid}/quality")
async def admin_channel_quality(cid: int, payload: VideoQualityPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    quality = controller.set_video_quality(cid, payload.quality)
    return JSONResponse({"ok": True, "cid": cid, "video_quality": quality, "overview": _build_overview()})


@admin_router.post("/channel/{cid}/schedule")
async def admin_channel_schedule(cid: int, payload: SchedulePayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    raw_slots = [{"enabled": s.enabled, "start_at": s.start_at, "pause_at": s.pause_at} for s in payload.slots] if payload.slots is not None else None
    sched = controller.set_schedule(cid, payload.enabled, payload.start_at, payload.pause_at, slots=raw_slots)
    await controller.apply_schedule_update(cid)
    return JSONResponse({"ok": True, "cid": cid, "schedule": sched, "overview": _build_overview()})


class ChannelMetaPayload(BaseModel):
    category: str = ""
    sort_order: int = 0


class PresetPayload(BaseModel):
    name: str
    video_quality: str = "auto"
    schedule: Optional[SchedulePayload] = None


class ApplyPresetPayload(BaseModel):
    name: str
    cids: Optional[list[int]] = None


@admin_router.post("/channel/{cid}/meta")
async def admin_channel_meta(cid: int, payload: ChannelMetaPayload, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
    cat = pm.set_category(payload.category) if hasattr(pm, "set_category") else ""
    order = pm.set_sort_order(payload.sort_order) if hasattr(pm, "set_sort_order") else 0
    return JSONResponse({"ok": True, "cid": cid, "category": cat, "sort_order": order, "overview": _build_overview()})


@admin_router.post("/presets")
async def admin_save_preset(payload: PresetPayload, _: str = Depends(require_admin)):
    name = " ".join(str(payload.name or "").split())[:40]
    if not name:
        raise HTTPException(status_code=400, detail="Preset name is required")
    presets = _load_presets()
    sched = payload.schedule
    raw_slots = (
        [{"enabled": s.enabled, "start_at": s.start_at, "pause_at": s.pause_at} for s in sched.slots]
        if sched and sched.slots is not None
        else []
    )
    presets[name] = {
        "video_quality": str(payload.video_quality or "auto").strip().lower(),
        "schedule": {
            "enabled": bool(sched.enabled) if sched else False,
            "start_at": str(sched.start_at or "") if sched else "",
            "pause_at": str(sched.pause_at or "") if sched else "",
            "slots": raw_slots,
        },
    }
    _save_presets(presets)
    return JSONResponse({"ok": True, "name": name, "presets": presets, "overview": _build_overview()})


@admin_router.delete("/presets/{name}")
async def admin_delete_preset(name: str, _: str = Depends(require_admin)):
    presets = _load_presets()
    presets.pop(name, None)
    _save_presets(presets)
    return JSONResponse({"ok": True, "presets": presets, "overview": _build_overview()})


@admin_router.post("/presets/apply")
async def admin_apply_preset(payload: ApplyPresetPayload, _: str = Depends(require_admin)):
    presets = _load_presets()
    preset = presets.get(payload.name)
    if not isinstance(preset, dict):
        raise HTTPException(status_code=404, detail="Preset not found")
    controller = _ctrl()
    targets = [int(c) for c in payload.cids] if payload.cids else list(controller.playlist_managers.keys())
    qual = str(preset.get("video_quality") or "auto")
    sched = preset.get("schedule") or {}
    applied = 0
    for target_cid in targets:
        if target_cid not in controller.playlist_managers:
            continue
        controller.set_video_quality(target_cid, qual)
        controller.set_schedule(
            target_cid,
            bool(sched.get("enabled")),
            str(sched.get("start_at") or ""),
            str(sched.get("pause_at") or ""),
            slots=sched.get("slots") if isinstance(sched.get("slots"), list) else None,
        )
        await controller.apply_schedule_update(target_cid)
        applied += 1
    return JSONResponse({"ok": True, "applied": applied, "overview": _build_overview()})


@admin_router.post("/analytics/digest")
async def admin_send_digest(_: str = Depends(require_admin)):
    controller = _ctrl()
    if not hasattr(controller, "send_analytics_digest"):
        raise HTTPException(status_code=501, detail="Digest not available")
    res = await controller.send_analytics_digest(manual=True)
    return JSONResponse({"ok": True, **res})


@admin_router.get("/channel/{cid}/failed")
async def admin_channel_failed(cid: int, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
    items = pm.get_failed_tracks() if hasattr(pm, "get_failed_tracks") else []
    return JSONResponse({"ok": True, "cid": cid, "failed_tracks": items})


@admin_router.delete("/channel/{cid}/failed/{msg_id}")
async def admin_dismiss_failed_track(
    cid: int,
    msg_id: int,
    remove_playlist: bool = False,
    _: str = Depends(require_admin),
):
    pm = _get_pm(cid)
    if remove_playlist:
        if pm.remove_id(msg_id):
            schedule_log_alert(
                ALERT_TITLES["playlist_track_removed"],
                [("Channel", cid), ("Msg ID", msg_id), ("Source", "Quarantine List")],
                level="WARNING",
                key=f"pl_del:{cid}",
                cooldown=10.0,
            )
    elif hasattr(pm, "clear_failed_track"):
        pm.clear_failed_track(msg_id)
    return JSONResponse({"ok": True, "cid": cid, "msg_id": msg_id, "overview": _build_overview()})


@admin_router.delete("/channel/{cid}/failed")
async def admin_clear_failed_tracks(cid: int, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
    if hasattr(pm, "clear_all_failed_tracks"):
        cleared = pm.clear_all_failed_tracks()
        if cleared:
            schedule_log_alert(
                ALERT_TITLES["quarantine_cleared"],
                [("Channel", cid), ("Cleared", f"{cleared} track(s)")],
                level="INFO",
                key=f"quar_clr:{cid}",
                cooldown=10.0,
            )
    return JSONResponse({"ok": True, "cid": cid, "overview": _build_overview()})


@admin_router.delete("/channel/{cid}/playlist/{msg_id}")
async def admin_delete_playlist_item(cid: int, msg_id: int, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
    if not pm.remove_id(msg_id):
        raise HTTPException(status_code=404, detail=f"Message ID {msg_id} not in playlist")
    schedule_log_alert(
        ALERT_TITLES["playlist_track_removed"],
        [("Channel", cid), ("Msg ID", msg_id)],
        level="WARNING",
        key=f"pl_del:{cid}",
        cooldown=10.0,
    )
    return JSONResponse({"ok": True, "cid": cid, "msg_id": msg_id, "overview": _build_overview()})


def _read_log_page(
    log_path: str,
    mode: str = "all",
    page: int = 0,
    per_page: int = 40,
) -> dict:
    if not os.path.isfile(log_path) or os.path.getsize(log_path) == 0:
        return {
            "size_bytes": 0,
            "total_lines": 0,
            "errors": 0,
            "warnings": 0,
            "page": 0,
            "total_pages": 1,
            "truncated": False,
            "lines": [],
        }

    size_bytes = os.path.getsize(log_path)
    offset = max(0, size_bytes - _MAX_LOG_READ_BYTES)
    with open(log_path, "rb") as f:
        if offset > 0:
            f.seek(offset)
        raw_bytes = f.read()

    if offset > 0:
        _, _, raw_bytes = raw_bytes.partition(b"\n")

    raw_text = raw_bytes.replace(b"\x00", b"").decode("utf-8", errors="replace")
    all_lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    err_count = sum(1 for ln in all_lines if "[ERROR]" in ln or "[CRITICAL]" in ln)
    warn_count = sum(1 for ln in all_lines if "[WARNING]" in ln)

    if mode == "err":
        filtered = [ln for ln in all_lines if "[ERROR]" in ln or "[CRITICAL]" in ln or "[WARNING]" in ln]
    else:
        filtered = all_lines

    per_page = max(10, min(per_page, 150))
    total_filtered = len(filtered)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    end_idx = total_filtered - (page * per_page)
    start_idx = max(0, end_idx - per_page)

    return {
        "size_bytes": size_bytes,
        "total_lines": len(all_lines),
        "errors": err_count,
        "warnings": warn_count,
        "page": page,
        "total_pages": total_pages,
        "truncated": offset > 0,
        "lines": filtered[start_idx:end_idx],
    }


@admin_router.get("/logs")
async def admin_logs(
    mode: str = "all",
    page: int = 0,
    per_page: int = 40,
    _: str = Depends(require_admin),
):
    return JSONResponse(_read_log_page("log.txt", mode=mode, page=page, per_page=per_page))


def _require_connected_user():
    sess = channel_setup.get_user_session()
    if not sess:
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["user_session_not_connected"])
    return sess


@admin_router.get("/channel_setup/state")
async def admin_channel_setup_state(_: str = Depends(require_admin)):
    sess = channel_setup.get_user_session()
    return JSONResponse({
        "connected": sess is not None,
        "user": sess.user_info if sess else None,
        "has_env_session": bool(Telegram.USER_SESSION),
        "channels": sess.channels_cache if sess else [],
        **channel_setup.channel_scan_status(sess),
        "configured_bots": channel_setup.get_configured_bots_catalog(),
        "privilege_defs": channel_setup.PRIVILEGE_DEFS,
    })


@admin_router.post("/user_session/connect")
async def admin_user_session_connect(
    payload: UserSessionConnectPayload,
    _: str = Depends(require_admin),
):
    session_str = Telegram.USER_SESSION if payload.use_env else payload.session_string
    if not session_str or not session_str.strip():
        raise HTTPException(status_code=400, detail="Provide a user session string or configure USER_SESSION in .env")

    try:
        sess = await channel_setup.connect_user_session(session_str)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to connect user session: {e}")

    return JSONResponse({
        "ok": True,
        "connected": True,
        "user": sess.user_info,
        "channels": sess.channels_cache,
        **channel_setup.channel_scan_status(sess),
    })


@admin_router.post("/user_session/disconnect")
async def admin_user_session_disconnect(_: str = Depends(require_admin)):
    await channel_setup.disconnect_user_session()
    return JSONResponse({"ok": True, "connected": False})


@admin_router.post("/user_session/qr/start")
async def admin_user_session_qr_start(_: str = Depends(require_admin)):
    try:
        res = await channel_setup.start_qr_login()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed starting QR login: {e}")
    return JSONResponse(res)


@admin_router.get("/user_session/qr/poll")
async def admin_user_session_qr_poll(qr_id: str, _: str = Depends(require_admin)):
    try:
        res = await channel_setup.poll_qr_login(qr_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"QR poll failed: {e}")
    return JSONResponse(res)


@admin_router.post("/user_session/qr/password")
async def admin_user_session_qr_password(
    payload: QrPasswordPayload,
    _: str = Depends(require_admin),
):
    try:
        res = await channel_setup.submit_qr_password(payload.qr_id, payload.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"2FA password verification failed: {e}")
    return JSONResponse(res)


@admin_router.post("/user_session/qr/cancel")
async def admin_user_session_qr_cancel(_: str = Depends(require_admin)):
    await channel_setup.cancel_qr_login()
    return JSONResponse({"ok": True})


@admin_router.get("/user_session/channels")
async def admin_user_session_channels(_: str = Depends(require_admin)):
    sess = _require_connected_user()
    try:
        scan = await channel_setup.scan_more_admin_channels(sess)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed scanning more admin channels: {e}")
    return JSONResponse({"ok": True, **scan})


@admin_router.post("/user_session/create_channel")
async def admin_user_session_create_channel(
    payload: CreateChannelPayload,
    _: str = Depends(require_admin),
):
    sess = _require_connected_user()
    try:
        created = await channel_setup.create_user_channel(
            sess,
            title=payload.title,
            description=payload.description,
            channel_type=payload.channel_type,
            visibility=payload.visibility,
            username=payload.username,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Channel creation failed: {e}")
    schedule_log_alert(
        ALERT_TITLES["channel_created_setup"],
        [
            ("Title", created.get("title") or payload.title),
            ("Channel ID", created.get("id") or "—"),
            ("Type", payload.channel_type),
        ],
        level="INFO",
        key=f"setup_ch:{created.get('id')}",
        cooldown=10.0,
    )
    return JSONResponse({
        "ok": True,
        "channel": created,
        "channels": sess.channels_cache,
        **channel_setup.channel_scan_status(sess),
    })


@admin_router.post("/user_session/resolve_bots")
async def admin_user_session_resolve_bots(
    payload: ResolveBotsPayload,
    _: str = Depends(require_admin),
):
    tokens = [t.strip() for t in payload.tokens if t and t.strip()]
    if not tokens:
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["paste_bot_token"])

    existing_map = channel_setup._configured_token_map()
    resolved = []
    errors = []
    seen = set()
    for tok in tokens:
        if tok in seen:
            continue
        seen.add(tok)
        try:
            info = await channel_setup.resolve_bot_token_info(tok)
            existing = existing_map.get(tok)
            resolved.append({
                "token": tok,
                "bot_id": info["id"],
                "username": info["username"],
                "first_name": info["first_name"],
                "already_configured_as": existing[1] if existing else "",
            })
        except Exception as e:
            errors.append({"token_preview": tok.split(":", 1)[0] + ":...", "error": str(e)})

    if not resolved and errors:
        raise HTTPException(status_code=400, detail=errors[0]["error"])

    return JSONResponse({"ok": True, "resolved": resolved, "errors": errors})


@admin_router.post("/user_session/add_workers")
async def admin_user_session_add_workers(
    payload: AddWorkersPayload,
    _: str = Depends(require_admin),
):
    sess = _require_connected_user()
    try:
        outcome = await channel_setup.add_workers_to_channel(
            sess=sess,
            chat_id=payload.chat_id,
            selected_keys=payload.selected_bots,
            custom_tokens=payload.custom_tokens,
            privilege_flags=payload.privileges,
            register_in_stream=payload.register_in_stream,
            notify_user=payload.notify_user,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        _schedule_admin_action_failed("add-workers", e, payload.chat_id)
        raise HTTPException(status_code=400, detail=f"Failed adding workers: {e}")

    results = outcome.get("results", []) or []
    added_cnt = len(outcome.get("added", []) or []) if "added" in outcome else sum(
        1 for result in results if result.get("ok")
    )
    failed_cnt = len(outcome.get("failed", []) or []) if "failed" in outcome else sum(
        1 for result in results if not result.get("ok")
    )
    channel_name = str(outcome.get("chat_title") or "").strip()
    channel_display = (
        f"{channel_name} ({payload.chat_id})"
        if channel_name and channel_name != str(payload.chat_id)
        else payload.chat_id
    )
    schedule_log_alert(
        ALERT_TITLES["workers_promoted_setup"],
        [
            ("Channel", channel_display),
            ("Added", added_cnt),
            ("Failed", failed_cnt),
        ],
        level="WARNING" if failed_cnt else "INFO",
        key=f"setup_wrk:{payload.chat_id}",
        cooldown=10.0,
    )

    return JSONResponse({
        "ok": True,
        **outcome,
        "overview": _build_overview(),
    })


@admin_router.post("/restart/request")
async def admin_restart_request(_: str = Depends(require_admin)):
    if is_restart_in_progress():
        raise HTTPException(status_code=409, detail="Application restart is already in progress.")
    challenge_id, first_code, second_code, first_bot = create_web_restart_challenge()
    try:
        await send_web_restart_codes(first_code, second_code, first_bot=first_bot)
    except Exception as exc:
        invalidate_web_restart_challenge(challenge_id)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "ok": True,
        "challenge_id": challenge_id,
        "expires_in": WEB_RESTART_TTL_SEC,
    }


@admin_router.post("/restart/confirm")
async def admin_restart_confirm(
    payload: RestartConfirmPayload,
    _: str = Depends(require_admin),
):
    if is_restart_in_progress():
        raise HTTPException(status_code=409, detail="Application restart is already in progress.")
    ok, reason = verify_web_restart_challenge(payload.challenge_id, payload.code)
    if not ok:
        raise HTTPException(status_code=403, detail=reason)
    try:
        await initiate_web_restart()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "restarting": True}


@admin_router.get("/logs/download")
async def admin_logs_download(_: str = Depends(require_admin)):
    log_path = "log.txt"
    if not os.path.isfile(log_path):
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["log_file_not_found"])
    return FileResponse(log_path, filename="log.txt", media_type="text/plain")


def _render_html(template_name: str) -> str:
    owner_id = Telegram.OWNER_ID
    if owner_id:
        admin_lbl, admin_url = ClientManager.get_admin_link()
        safe_url = html_lib.escape(admin_url)
        safe_lbl = html_lib.escape(admin_lbl)
        owner_login_link = (
            f' &nbsp;•&nbsp; <a href="{safe_url}">'
            f'<i class="fa-solid fa-user" aria-hidden="true"></i> {safe_lbl}</a>'
        )
        owner_console_btn = (
            f'<a class="btn owner-console-btn" href="{safe_url}" '
            f'aria-label="Open owner profile: {safe_lbl}" title="Owner profile">'
            f'<i class="fa-solid fa-user" aria-hidden="true"></i>'
            f'<span class="owner-console-label">{safe_lbl}</span></a>'
        )
    else:
        owner_login_link = ""
        owner_console_btn = ""
    return (
        load_template(template_name)
        .replace("__APP_TITLE__", html_lib.escape(__title__))
        .replace("__APP_VERSION__", html_lib.escape(__version__))
        .replace("__ASSET_VER__", html_lib.escape(get_asset_version()))
        .replace("__ADMIN_USER__", html_lib.escape(Telegram.ADMIN_USERNAME))
        .replace("__OWNER_LOGIN_LINK__", owner_login_link)
        .replace("__OWNER_CONSOLE_BTN__", owner_console_btn)
    )


@admin_ui_router.get("/admin")
async def admin_page(request: Request):
    headers = {"Cache-Control": "no-store"}
    if not is_admin_authenticated(request):
        return HTMLResponse(_render_html("admin_login.html"), headers=headers)
    return HTMLResponse(_render_html("admin_console.html"), headers=headers)
