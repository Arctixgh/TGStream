import asyncio
import contextlib
import gzip
import hashlib
import html as html_lib
import os
import re
import socket
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Literal, Optional
from xml.sax.saxutils import escape as xml_escape

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from starlette.middleware.sessions import SessionMiddleware

from tgstream import __title__, __version__
from tgstream.config import Telegram
from tgstream.handlers.status_formatters import fmt_next_schedule_start
from tgstream.helpers.admin_web import (
    admin_router,
    admin_ui_router,
    require_admin,
)
from tgstream.helpers.alerts import schedule_log_alert
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.content import ERROR_MESSAGES, LOG_MESSAGES, ALERT_TITLES, PRISMPLAY_TEXT
from tgstream.utils.prismplay import prismplay_link
from tgstream.web import ASSETS_DIR, WEB_DIR, WEB_IMAGE_ASSETS, get_asset_version, load_template

LOGGER = get_logger("tgstream.web")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
HLS_PATH = os.path.join(BASE_DIR, "hls")

_server: uvicorn.Server | None = None
_server_task: asyncio.Task | None = None
ACTIVE_PORT: int = Telegram.PORT
web_server_ready = asyncio.Event()
_media_sources: Dict[str, Any] = {}


def is_web_server_running() -> bool:
    return bool(_server is not None and getattr(_server, "started", False))

_RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_ASSET_MIME = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
}


def register_media_source(job_id: str, source: Any) -> None:
    _media_sources[job_id] = source


def unregister_media_source(job_id: str) -> None:
    _media_sources.pop(job_id, None)


def get_lan_ip() -> str | None:
    """Return the primary non-loopback IPv4 address for same-network access."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass
    return None


def get_base_urls() -> tuple[str, str | None]:
    """Return (local_base_url, network_base_url) without trailing slash."""
    local_base = f"http://127.0.0.1:{ACTIVE_PORT}"
    if Telegram.BASE_URL:
        return local_base, Telegram.BASE_URL
    lan_ip = get_lan_ip()
    network_base = f"http://{lan_ip}:{ACTIVE_PORT}" if lan_ip else None
    return local_base, network_base


@asynccontextmanager
async def lifespan(_app: FastAPI):
    web_server_ready.set()
    try:
        yield
    finally:
        web_server_ready.clear()


app = FastAPI(
    title=f"{__title__} Web Server",
    description="TG Stream's versioned streaming and authenticated administration API.",
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=Telegram.ADMIN_SESSION_SECRET,
    session_cookie="tgstream_admin",
    max_age=8 * 60 * 60,
    same_site="lax",
    https_only=Telegram.ADMIN_COOKIE_SECURE,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "HEAD", "OPTIONS"],
    allow_headers=["Range", "Accept", "Content-Type"],
)
app.include_router(admin_router, prefix="/api", include_in_schema=False)
app.include_router(admin_router, prefix="/api/v1")
app.include_router(admin_ui_router)

public_api_router = APIRouter(tags=["Public API"])


@app.get("/api/v1", tags=["API"], summary="Discover version 1 API resources")
async def api_v1_index():
    return {
        "version": "v1",
        "application": __title__,
        "application_version": __version__,
        "openapi": app.openapi_url,
        "docs": app.docs_url,
        "resources": {
            "health": "/api/v1/health",
            "streams": "/api/v1/streams",
            "admin_overview": "/api/v1/admin/overview",
            "admin_status": "/api/v1/admin/status",
        },
    }


os.makedirs(HLS_PATH, exist_ok=True)


@app.get("/assets/{file_path:path}")
async def web_asset(file_path: str):
    parts = [p for p in file_path.split("/") if p]
    if (
        not parts
        or file_path.startswith("/")
        or "\\" in file_path
        or any(p in (".", "..") or not _SAFE_SEGMENT_RE.match(p) for p in parts)
    ):
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["invalid_asset_name"])
    ext = Path(parts[-1]).suffix.lower()
    media_type = _ASSET_MIME.get(ext)
    if not media_type:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["asset_not_found"])
    is_root_image = len(parts) == 1 and parts[0] in WEB_IMAGE_ASSETS
    is_worker_image = len(parts) == 2 and parts[0] == "workers" and ext == ".jpg"
    asset_root = (ASSETS_DIR if (is_root_image or is_worker_image) else WEB_DIR).resolve()
    asset_path = (asset_root / Path(*parts)).resolve()
    try:
        asset_path.relative_to(asset_root)
    except ValueError:
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["invalid_asset_name"])
    if not asset_path.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    data = await asyncio.to_thread(asset_path.read_bytes)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest.json", include_in_schema=False)
async def web_manifest():
    path = WEB_DIR / "manifest.json"
    if not path.is_file():
        raise HTTPException(status_code=404)
    data = await asyncio.to_thread(path.read_bytes)
    return Response(content=data, media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
async def web_sw():
    path = WEB_DIR / "sw.js"
    if not path.is_file():
        raise HTTPException(status_code=404)
    data = await asyncio.to_thread(path.read_bytes)
    return Response(content=data, media_type="application/javascript")


@app.get("/_internal/media/{job_id}")
@app.head("/_internal/media/{job_id}")
async def internal_media_stream(job_id: str, request: Request):
    source = _media_sources.get(job_id)
    if not source:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["media_source_not_found"])

    file_size: int = source.file_size
    if file_size <= 0:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["empty_media"])

    range_header = request.headers.get("range")
    start = 0
    end = file_size - 1
    status_code = 200

    if range_header:
        match = _RANGE_RE.match(range_header.strip())
        if not match:
            raise HTTPException(status_code=416, detail=ERROR_MESSAGES["invalid_range"])
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else file_size - 1
        end = min(end, file_size - 1)
        if start >= file_size or start > end:
            raise HTTPException(
                status_code=416,
                detail=ERROR_MESSAGES["range_not_satisfiable"],
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        status_code = 206

    content_length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Content-Type": source.mime_type or "application/octet-stream",
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    if request.method == "HEAD":
        return Response(status_code=status_code, headers=headers)

    async def body_stream():
        raw_gen = await source.streamer.stream_range(
            file_id=source.file_id,
            start=start,
            end=end,
        )
        req_sent = 0
        try:
            async for chunk in raw_gen:
                if source.stopped:
                    return
                if not getattr(source, "_probing", False):
                    await source.wait_buffer_slot()
                if source.stopped:
                    return
                n = len(chunk)
                req_sent += n
                source.on_bytes_fed(
                    n,
                    byte_pos=start + req_sent,
                    req_start=start,
                    req_sent=req_sent,
                )
                yield chunk
        except asyncio.CancelledError:
            if _server is None or _server.should_exit or source.stopped:
                return
            raise
        finally:
            try:
                await raw_gen.aclose()
            except Exception:
                pass

    return StreamingResponse(
        body_stream(),
        status_code=status_code,
        headers=headers,
        media_type=source.mime_type or "application/octet-stream",
    )


def _is_channel_scheduled_off(controller, cid: int, sched: dict | None, now_hm: str) -> bool:
    if cid in (getattr(controller, "_scheduled_overrides", None) or ()):
        return False
    checker = getattr(controller, "_is_in_scheduled_pause", None)
    in_window = bool(checker(sched, now_hm)) if callable(checker) else False
    return bool(
        in_window
        or cid in (getattr(controller, "_scheduled_skipped", None) or ())
        or cid in (getattr(controller, "_scheduled_paused", None) or ())
    )


def _classify_stream_state(ctrl: dict, stream: dict, is_sched_off: bool) -> str:
    if is_sched_off:
        return "scheduled"
    if ctrl.get("running") and not ctrl.get("paused") and not ctrl.get("paused_idle"):
        return "live" if stream.get("running") else "buffering"
    if not ctrl.get("running"):
        return "idle"
    if ctrl.get("paused"):
        return "paused"
    return "sleeping"


def _is_playback_allowed(
    ctrl: dict,
    state: str,
    paused_idle: bool,
    schedule_paused: bool = False,
) -> bool:
    if schedule_paused:
        return False
    if state in ("idle", "paused"):
        return False
    if state == "scheduled" and not paused_idle:
        return False
    return True


def _collect_streams_payload() -> dict:
    from tgstream import controller, timezone as tz
    from tgstream.helpers.stream_controller import StreamController

    channels = []
    now_hm = datetime.now(tz).strftime("%H:%M")
    for cid, pm in controller.playlist_managers.items():
        st = controller.status(cid)
        ctrl = st.get("controller") or {}
        stream = st.get("stream") or {}
        playback = st.get("playback") or {}
        player = st.get("player") or {}
        plist = st.get("playlist") or {}
        hls = controller.hls_sessions.get(cid)
        hls_ready = bool(
            hls and hls.running and (hls.latest_playlist or (Path(HLS_PATH) / str(cid) / "index.m3u8").is_file())
        )

        sched = st.get("schedule") or {}
        is_sched_off = _is_channel_scheduled_off(controller, cid, sched, now_hm)
        schedule_active = bool(
            ctrl.get("running")
            and StreamController._is_in_scheduled_window(sched, now_hm)
        )
        schedule_paused = bool(
            sched.get("enabled")
            and StreamController._schedule_windows(sched)
            and ctrl.get("running")
            and (
                is_sched_off
                or cid in (getattr(controller, "_scheduled_paused", None) or ())
            )
        )
        state = _classify_stream_state(ctrl, stream, is_sched_off)
        hls_ready = hls_ready and not schedule_paused and _is_playback_allowed(
            ctrl,
            state,
            bool(ctrl.get("paused_idle")),
            schedule_paused,
        )
        next_start = fmt_next_schedule_start(sched, now_hm)

        default_name = (
            f"Scheduled off-hours (starts {next_start})"
            if state == "scheduled" and next_start
            else ("Scheduled off-hours" if state == "scheduled" else ("Sleeping..." if ctrl.get("paused_idle") else "Preparing..."))
        )

        channels.append({
            "cid": cid,
            "channel_name": plist.get("channel_name") or str(cid),
            "state": state,
            "paused_idle": bool(ctrl.get("paused_idle")),
            "schedule": sched,
            "schedule_active": schedule_active,
            "schedule_paused": schedule_paused,
            "hls_ready": hls_ready,
            "hls_url": f"/hls/{cid}/index.m3u8",
            "logo_url": f"/api/v1/channel/{cid}/logo",
            "track_index": (player.get("current_index", 0) + 1) if player.get("playlist_size") else 0,
            "playlist_size": player.get("playlist_size", 0),
            "msg_id": stream.get("msg_id") or player.get("current_id"),
            "next_id": player.get("next_id"),
            "file_name": default_name if state == "scheduled" else (stream.get("file_name") or default_name),
            "progress": stream.get("progress", 0),
            "speed_bps": stream.get("speed", 0),
            "bytes_sent": stream.get("bytes_sent", 0),
            "file_size": stream.get("file_size", 0),
            "duration_sec": playback.get("duration_sec", 0),
            "elapsed_sec": playback.get("elapsed_sec", 0),
            "remaining_sec": playback.get("remaining_sec"),
            "ends_at_ts": playback.get("ends_at_ts"),
            "client_index": controller.last_client.get(cid),
            "playback_mode": st.get("playback_mode", "loop-all"),
            "audio_lang": st.get("audio_lang", ""),
            "category": getattr(pm, "category", "") if pm else "",
            "sort_order": int(getattr(pm, "sort_order", 0) or 0) if pm else 0,
            "upcoming": st.get("upcoming", []),
        })

    channels.sort(key=lambda item: int(item.get("sort_order", 0) or 0))

    # Include any external HLS folders on disk not registered in controller
    base = Path(HLS_PATH)
    known = {str(c["cid"]) for c in channels}
    if base.exists():
        for folder in sorted(base.iterdir()):
            if folder.is_dir() and folder.name not in known and (folder / "index.m3u8").is_file():
                channels.append({
                    "cid": folder.name,
                    "channel_name": folder.name,
                    "state": "live",
                    "hls_ready": True,
                    "hls_url": f"/hls/{folder.name}/index.m3u8",
                    "track_index": 0,
                    "playlist_size": 0,
                    "msg_id": None,
                    "next_id": None,
                    "file_name": "External HLS Stream",
                    "progress": 0,
                    "speed_bps": 0,
                    "bytes_sent": 0,
                    "file_size": 0,
                    "client_index": None,
                })

    local_base, network_base = get_base_urls()
    return {
        "title": __title__,
        "version": __version__,
        "local_base": local_base,
        "network_base": network_base,
        "workers": len(ClientManager.multi_clients),
        "total_load": sum(ClientManager.work_loads.values()),
        "channels": channels,
    }


@public_api_router.get("/streams")
async def api_streams():
    return JSONResponse(_collect_streams_payload())


@app.get("/playlist.m3u")
@public_api_router.get("/playlist.m3u")
async def m3u_playlist(request: Request):
    payload = _collect_streams_payload()
    base = str(request.base_url).rstrip("/")
    epg_url = f"{base}/epg.xml"
    lines = [f'#EXTM3U url-tvg="{epg_url}" x-tvg-url="{epg_url}"']
    chno = 0
    for ch in payload.get("channels") or []:
        state = ch.get("state")
        is_scheduled_sleeping = state == "scheduled" and bool(ch.get("paused_idle"))
        if (
            bool(ch.get("schedule_paused"))
            or state in ("idle", "paused")
            or (state == "scheduled" and not is_scheduled_sleeping)
        ):
            continue
        chno += 1
        cid = ch.get("cid")
        raw_name = str(ch.get("channel_name") or cid or "Channel").replace("\r", " ").replace("\n", " ").strip()
        safe_attr_name = raw_name.replace('"', "'")
        logo = f"{base}{ch['logo_url']}" if ch.get("logo_url") else ""
        hls_path = ch.get("hls_url") or f"/hls/{cid}/index.m3u8"
        stream_url = f"{base}{hls_path}"
        logo_attr = f' tvg-logo="{logo}"' if logo else ""
        group_name = str(ch.get("category") or "TGStream").replace('"', "'").strip() or "TGStream"
        lines.append(
            f'#EXTINF:-1 tvg-id="{cid}" tvg-chno="{chno}" tvg-name="{safe_attr_name}"{logo_attr} group-title="{group_name}",{raw_name}'
        )
        lines.append(stream_url)
    body = "\n".join(lines) + "\n"
    return Response(
        content=body,
        media_type="audio/x-mpegurl; charset=utf-8",
        headers={
            "Content-Disposition": 'inline; filename="tgstream.m3u"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


def _prismplay_handoff_page(
    action: Literal["stream", "playlist"],
    media_url: str,
    media_label: str,
) -> HTMLResponse:
    deep_link = html_lib.escape(prismplay_link(action, media_url), quote=True)
    title = html_lib.escape(PRISMPLAY_TEXT["handoff_title"])
    opening = html_lib.escape(PRISMPLAY_TEXT["handoff_opening"].format(media_label=media_label))
    button_label = html_lib.escape(PRISMPLAY_TEXT["handoff_button"])
    apk_button = html_lib.escape(PRISMPLAY_TEXT["apk_button"])
    apk_url = html_lib.escape(PRISMPLAY_TEXT["apk_url"], quote=True)
    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#10141b">
  <title>{title}</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fortawesome/fontawesome-free@6.7.2/css/all.min.css">
  <style>
    body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px; box-sizing: border-box; background: #10141b; color: #f3f4f6; font: 16px system-ui, sans-serif; }}
    main {{ width: min(100%, 420px); padding: 28px; border: 1px solid #29313d; border-radius: 18px; background: #171d26; text-align: center; }}
    a {{ display: inline-block; margin: 8px; color: #fff; }}
    .open {{ padding: 12px 20px; border-radius: 10px; background: #087f8c; font-weight: 700; text-decoration: none; }}
  </style>
</head>
<body>
  <main>
    <h1>{title}</h1>
    <p>{opening}</p>
    <a class="open" id="prismplay-link" href="{deep_link}"><i class="fa-solid fa-play" aria-hidden="true"></i> {button_label}</a>
    <p><a href="{apk_url}">{apk_button}</a></p>
  </main>
  <script>
    window.setTimeout(() => window.location.assign(document.getElementById("prismplay-link").href), 150);
  </script>
</body>
</html>"""
    return HTMLResponse(
        page,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/open/prismplay/playlist", include_in_schema=False)
async def open_prismplay_playlist(request: Request):
    base = str(request.base_url).rstrip("/")
    return _prismplay_handoff_page(
        "playlist",
        f"{base}/playlist.m3u",
        PRISMPLAY_TEXT["playlist_label"],
    )


@app.get("/open/prismplay/stream/{cid}", include_in_schema=False)
async def open_prismplay_stream(cid: int, request: Request):
    base = str(request.base_url).rstrip("/")
    return _prismplay_handoff_page(
        "stream",
        f"{base}/hls/{cid}/index.m3u8",
        PRISMPLAY_TEXT["stream_label"],
    )


_EPG_EXT_RE = re.compile(r"\.(mp4|mkv|avi|mov|webm|ts|m4v)$", re.IGNORECASE)
_EPG_DEFAULT_DURATION_SEC = 1800.0


def _clean_epg_title(raw_name: str) -> str:
    cleaned = _EPG_EXT_RE.sub("", (raw_name or "").strip())
    cleaned = re.sub(r"[_]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "Live Stream"


def _format_xmltv_time(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def _build_xmltv_epg(base_url: str, now_ts: Optional[float] = None) -> str:
    payload = _collect_streams_payload()
    base = (base_url or "").rstrip("/")
    now = float(now_ts if now_ts is not None else time.time())
    active_channels = [
        ch for ch in (payload.get("channels") or [])
        if ch.get("state") not in ("idle", "paused", "scheduled")
    ]

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<tv generator-info-name="{xml_escape(__title__)}" generator-info-url="{xml_escape(base)}">',
    ]

    for ch in active_channels:
        cid = str(ch.get("cid"))
        raw_name = str(ch.get("channel_name") or cid).replace("\r", " ").replace("\n", " ").strip()
        lines.append(f'  <channel id="{xml_escape(cid)}">')
        lines.append(f"    <display-name>{xml_escape(raw_name)}</display-name>")
        if ch.get("logo_url"):
            logo_url = f"{base}{ch['logo_url']}"
            lines.append(f'    <icon src="{xml_escape(logo_url)}" />')
        lines.append("  </channel>")

    for ch in active_channels:
        cid = str(ch.get("cid"))
        raw_file = str(ch.get("file_name") or "Live Stream").strip()
        title = _clean_epg_title(raw_file)
        elapsed = max(0.0, float(ch.get("elapsed_sec") or 0.0))
        duration = float(ch.get("duration_sec") or 0.0)
        ends_at = ch.get("ends_at_ts")

        start_ts = now - elapsed if elapsed > 0 else now
        if ends_at and float(ends_at) > start_ts:
            stop_ts = float(ends_at)
        elif duration > 0:
            stop_ts = start_ts + max(duration, elapsed + 60.0)
        else:
            stop_ts = start_ts + _EPG_DEFAULT_DURATION_SEC

        desc_parts = [raw_file]
        if ch.get("track_index") and ch.get("playlist_size"):
            desc_parts.append(f"Track {ch['track_index']}/{ch['playlist_size']}")
        if ch.get("msg_id") is not None:
            desc_parts.append(f"Msg {ch['msg_id']}")
        size_bytes = int(ch.get("file_size") or 0)
        if size_bytes > 0:
            desc_parts.append(f"{size_bytes / (1024 * 1024):.1f} MB")
        desc = " • ".join(desc_parts)

        lines.append(
            f'  <programme start="{_format_xmltv_time(start_ts)}" stop="{_format_xmltv_time(stop_ts)}" channel="{xml_escape(cid)}">'
        )
        lines.append(f'    <title lang="en">{xml_escape(title)}</title>')
        lines.append(f'    <desc lang="en">{xml_escape(desc)}</desc>')
        lines.append("  </programme>")

        cursor_ts = stop_ts
        for up in ch.get("upcoming") or []:
            u_raw = str(up.get("file_name") or f"Msg {up.get('msg_id', '')}").strip()
            u_title = _clean_epg_title(u_raw)
            est_start = up.get("est_start_ts")
            u_start = max(cursor_ts, float(est_start)) if est_start is not None else cursor_ts
            u_dur = float(up.get("duration_sec") or 0.0) or _EPG_DEFAULT_DURATION_SEC
            u_stop = u_start + u_dur
            u_desc = f"Up Next • {u_raw}" + (f" • Msg {up['msg_id']}" if up.get("msg_id") is not None else "")
            lines.append(
                f'  <programme start="{_format_xmltv_time(u_start)}" stop="{_format_xmltv_time(u_stop)}" channel="{xml_escape(cid)}">'
            )
            lines.append(f'    <title lang="en">{xml_escape(u_title)}</title>')
            lines.append(f'    <desc lang="en">{xml_escape(u_desc)}</desc>')
            lines.append("  </programme>")
            cursor_ts = u_stop

    lines.append("</tv>")
    return "\n".join(lines) + "\n"


async def _ensure_epg_upcoming_meta() -> None:
    try:
        from tgstream import controller

        players = getattr(controller, "playlist_players", None) or {}
        managers = getattr(controller, "playlist_managers", None) or {}
        tasks = []
        for cid, pm in list(managers.items()):
            player = players.get(cid)
            if not player or not hasattr(pm, "ensure_track_meta"):
                continue
            ids = []
            cur_id = player.get_current() if hasattr(player, "get_current") else getattr(player, "current_id", None)
            if cur_id is not None:
                ids.append(cur_id)
            if hasattr(player, "peek_upcoming"):
                ids.extend(player.peek_upcoming(5))
            if ids:
                tasks.append(pm.ensure_track_meta(ids))
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=3.0)
    except Exception:
        pass


@app.get("/epg.xml")
@public_api_router.get("/epg.xml")
async def xmltv_epg(request: Request):
    await _ensure_epg_upcoming_meta()
    base = str(request.base_url).rstrip("/")
    body = _build_xmltv_epg(base)
    return Response(
        content=body,
        media_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": 'inline; filename="tgstream-epg.xml"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@app.get("/epg.xml.gz")
@public_api_router.get("/epg.xml.gz")
async def xmltv_epg_gz(request: Request):
    await _ensure_epg_upcoming_meta()
    base = str(request.base_url).rstrip("/")
    xml_bytes = _build_xmltv_epg(base).encode("utf-8")
    return Response(
        content=gzip.compress(xml_bytes),
        media_type="application/gzip",
        headers={
            "Content-Disposition": 'inline; filename="tgstream-epg.xml.gz"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@app.get("/")
@app.get("/hls")
async def hls_root():
    if Telegram.OWNER_ID:
        admin_lbl, admin_url = ClientManager.get_admin_link()
        admin_tg_link = (
            f'<a class="btn btn-sm" href="{html_lib.escape(admin_url)}">'
            f'<i class="fa-solid fa-user" aria-hidden="true"></i> {html_lib.escape(admin_lbl)}</a>'
        )
    else:
        admin_tg_link = ""

    page = (
        load_template("hls.html")
        .replace("__APP_TITLE__", html_lib.escape(__title__))
        .replace("__APP_VERSION__", html_lib.escape(__version__))
        .replace("__ASSET_VER__", html_lib.escape(get_asset_version()))
        .replace("__ADMIN_TG_LINK__", admin_tg_link)
        .replace("__PRISMPLAY_WEB_PLAYLIST_BUTTON__", html_lib.escape(PRISMPLAY_TEXT["web_playlist_button"]))
        .replace("__PRISMPLAY_WEB_STREAM_BUTTON__", html_lib.escape(PRISMPLAY_TEXT["web_stream_button"]))
    )
    return HTMLResponse(page)


@app.get("/hls/{cid}/{file_name}")
async def hls_files(cid: str, file_name: str, request: Request):
    if not _SAFE_SEGMENT_RE.match(cid) or not _SAFE_SEGMENT_RE.match(file_name):
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES["invalid_path"])

    from tgstream import controller
    try:
        cid_int: int | None = int(cid)
    except ValueError:
        cid_int = None
    if cid_int is not None:
        status_reader = getattr(controller, "status", None)
        if callable(status_reader):
            st = status_reader(cid_int)
            ctrl = st.get("controller") or {}
            stream = st.get("stream") or {}
            pm = getattr(controller, "playlist_managers", {}).get(cid_int)
            sched = getattr(pm, "schedule", None) if pm else (st.get("schedule") or {})
            from tgstream import timezone as tz
            now_hm = datetime.now(tz).strftime("%H:%M")
            is_sched_off = _is_channel_scheduled_off(controller, cid_int, sched, now_hm)
            state = _classify_stream_state(ctrl, stream, is_sched_off)
            paused_idle = bool(ctrl.get("paused_idle"))
            schedule_paused = bool(
                cid_int in (getattr(controller, "_scheduled_paused", None) or ())
                or (is_sched_off and state == "scheduled")
            )
            if not _is_playback_allowed(ctrl, state, paused_idle, schedule_paused):
                raise HTTPException(status_code=409, detail="Channel is currently paused")
        host = request.client.host if request.client else "unknown"
        ua = request.headers.get("user-agent", "")
        viewer_key = hashlib.sha256(f"{host}|{ua}".encode("utf-8")).hexdigest()[:12]
        controller.touch_viewer(cid_int, viewer_key=viewer_key)
    else:
        viewer_key = ""

    if file_name == "index.m3u8":
        session = controller.hls_sessions.get(cid_int) if cid_int is not None else None

        if session and session.latest_playlist:
            return Response(
                content=session.latest_playlist,
                media_type="application/vnd.apple.mpegurl",
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )

    path = Path(HLS_PATH) / cid / file_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["not_found"])

    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["segment_unavailable"])

    if cid_int is not None and data:
        controller.touch_viewer(cid_int, viewer_key=viewer_key, bytes_sent=len(data))

    if file_name.endswith(".m3u8"):
        return Response(
            content=data,
            media_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
    if file_name.endswith(".ts"):
        return Response(
            content=data,
            media_type="video/mp2t",
            headers={"Cache-Control": "public, max-age=60"},
        )
    return Response(content=data, media_type="application/octet-stream")


@public_api_router.get("/channel/{cid}/logo")
async def channel_logo(cid: int):
    from tgstream import controller

    if cid not in controller.playlist_managers:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["channel_not_found"])

    logo_bytes = await ClientManager.get_channel_logo_bytes(cid)
    if not logo_bytes:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES["channel_logo_unavailable"])

    return Response(
        content=logo_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=600"},
    )


@public_api_router.get("/health", summary="Check service liveness")
@app.get("/health", include_in_schema=False)
async def health():
    from tgstream import controller

    return {
        "status": "ok",
        "clients": len(ClientManager.multi_clients),
        "workloads": ClientManager.work_loads,
        "playlists": len(controller.playlist_managers),
    }


def _collect_status_payload() -> dict:
    from tgstream import controller, StartTime
    from time import time

    return {
        "clients": len(ClientManager.multi_clients),
        "dc_map": ClientManager.client_dc_map,
        "playlist_managers": list(controller.playlist_managers.keys()),
        "uptime_sec": int(max(0, time() - StartTime)),
    }


@app.get("/status", include_in_schema=False)
async def status(_: str = Depends(require_admin)):
    return JSONResponse(_collect_status_payload())


app.include_router(public_api_router, prefix="/api", include_in_schema=False)
app.include_router(public_api_router, prefix="/api/v1")


class _NoSignalServer(uvicorn.Server):
    """Uvicorn server that delegates SIGINT/SIGTERM handling to the main runner."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def _can_bind_port(port: int, host: str = "0.0.0.0"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True, None
        except OSError as exc:
            return False, exc


def _validate_admin_credentials() -> None:
    if (
        not Telegram.ADMIN_USERNAME.strip()
        or Telegram.ADMIN_USING_DEFAULT_CREDS
        or len(Telegram.ADMIN_PASSWORD) < 12
    ):
        raise RuntimeError(
            "Admin web credentials are unsafe. Set a non-empty username, avoid the "
            "default admin/admin pair, and use a password of at least 12 characters "
            "before starting the web server."
        )


async def start_web_server():
    global _server, _server_task, ACTIVE_PORT
    try:
        _validate_admin_credentials()
    except RuntimeError as exc:
        LOGGER.error(f"Web server startup skipped: {exc}")
        return
    _server_task = asyncio.current_task()

    candidates = []
    for p in (Telegram.PORT, 8000, 8081, 8082, 8888):
        if p not in candidates:
            candidates.append(p)

    for port in candidates:
        bindable, bind_err = _can_bind_port(port)
        if not bindable:
            LOGGER.warning(f"Port {port} unavailable ({bind_err}); trying next port...")
            continue
        try:
            ACTIVE_PORT = port
            local_base, network_base = get_base_urls()
            if network_base:
                LOGGER.info(
                    f"Starting web server on port {port} | Local: {local_base}/ | Network: {network_base}/"
                )
            else:
                LOGGER.info(f"Starting web server on port {port} | Local: {local_base}/")
            config = uvicorn.Config(
                app,
                host="0.0.0.0",
                port=port,
                log_config=None,
                timeout_graceful_shutdown=2,
            )
            _server = _NoSignalServer(config)
            await _server.serve()
            return
        except asyncio.CancelledError:
            LOGGER.info(LOG_MESSAGES["web_server_shutdown"])
            return
        except (OSError, SystemExit) as e:
            LOGGER.warning(f"Port {port} unavailable ({e}); trying next port...")
            _server = None

    LOGGER.error("Failed to bind web server on any candidate port.")
    schedule_log_alert(
        ALERT_TITLES["web_server_bind_failed"],
        [("Candidates", ", ".join(str(p) for p in candidates))],
        level="ERROR",
        key="web_bind_failed",
        cooldown=60.0,
    )


async def stop_web_server():
    global _server, _server_task
    import logging

    srv = _server
    task = _server_task
    if srv:
        LOGGER.info(LOG_MESSAGES["web_server_stopping"])
        uvicorn_err_logger = logging.getLogger("uvicorn.error")
        prev_level = uvicorn_err_logger.level
        uvicorn_err_logger.setLevel(logging.CRITICAL)
        srv.should_exit = True
        try:
            if task and not task.done():
                try:
                    await asyncio.wait_for(task, timeout=3)
                except asyncio.TimeoutError:
                    srv.force_exit = True
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, timeout=1)
                    except BaseException:
                        pass
                    LOGGER.warning(LOG_MESSAGES["web_server_shutdown_timeout"])
            elif srv.started:
                try:
                    await asyncio.wait_for(srv.shutdown(), timeout=2)
                except asyncio.TimeoutError:
                    LOGGER.warning("Web server shutdown timed out.")
        finally:
            uvicorn_err_logger.setLevel(prev_level)
    _server = None
    _server_task = None
