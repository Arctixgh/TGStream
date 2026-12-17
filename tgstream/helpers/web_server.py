import contextlib
import html as html_lib
import os
import re
import socket
import asyncio
import uvicorn
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    JSONResponse,
    HTMLResponse,
    Response,
    StreamingResponse,
)
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from tgstream.config import Telegram
from tgstream.helpers.admin_web import admin_router
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream import __title__, __version__

LOGGER = get_logger("tgstream.web")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
HLS_PATH = os.path.join(BASE_DIR, "hls")

_server: uvicorn.Server | None = None
_server_task: asyncio.Task | None = None
ACTIVE_PORT: int = Telegram.PORT
web_server_ready = asyncio.Event()
_media_sources: Dict[str, Any] = {}

_RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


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
    env_base = os.getenv("BASE_URL", "").strip().rstrip("/")
    if env_base:
        return local_base, env_base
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
    description="Lightweight web server for tgStream with status APIs and HLS media streaming support.",
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(SessionMiddleware, secret_key=Telegram.ADMIN_SESSION_SECRET)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(admin_router)


os.makedirs(HLS_PATH, exist_ok=True)


@app.get("/_internal/media/{job_id}")
@app.head("/_internal/media/{job_id}")
async def internal_media_stream(job_id: str, request: Request):
    source = _media_sources.get(job_id)
    if not source:
        raise HTTPException(status_code=404, detail="Media source not found")

    file_size: int = source.file_size
    if file_size <= 0:
        raise HTTPException(status_code=404, detail="Empty media")

    range_header = request.headers.get("range")
    start = 0
    end = file_size - 1
    status_code = 200

    if range_header:
        match = _RANGE_RE.match(range_header.strip())
        if not match:
            raise HTTPException(status_code=416, detail="Invalid Range")
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else file_size - 1
        end = min(end, file_size - 1)
        if start >= file_size or start > end:
            raise HTTPException(
                status_code=416,
                detail="Range Not Satisfiable",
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
        try:
            async for chunk in raw_gen:
                if source.stopped:
                    await asyncio.sleep(0.3)
                    return
                await source.wait_buffer_slot()
                if source.stopped:
                    await asyncio.sleep(0.3)
                    return
                source.on_bytes_fed(len(chunk))
                yield chunk
        except asyncio.CancelledError:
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


def _collect_streams_payload() -> dict:
    from tgstream import controller

    channels = []
    for cid, pm in controller.playlist_managers.items():
        st = controller.status(cid)
        ctrl = st.get("controller") or {}
        stream = st.get("stream") or {}
        player = st.get("player") or {}
        plist = st.get("playlist") or {}
        hls = controller.hls_sessions.get(cid)
        hls_ready = bool(hls and hls.running and (hls.latest_playlist or (Path(HLS_PATH) / str(cid) / "index.m3u8").is_file()))

        if not ctrl.get("running"):
            state = "idle"
        elif ctrl.get("paused"):
            state = "paused"
        elif stream.get("running"):
            state = "live"
        else:
            state = "buffering"

        channels.append({
            "cid": cid,
            "channel_name": plist.get("channel_name") or str(cid),
            "state": state,
            "hls_ready": hls_ready,
            "hls_url": f"/hls/{cid}/index.m3u8",
            "track_index": (player.get("current_index", 0) + 1) if player.get("playlist_size") else 0,
            "playlist_size": player.get("playlist_size", 0),
            "msg_id": stream.get("msg_id") or player.get("current_id"),
            "next_id": player.get("next_id"),
            "file_name": stream.get("file_name") or "Preparing...",
            "progress": stream.get("progress", 0),
            "speed_bps": stream.get("speed", 0),
            "bytes_sent": stream.get("bytes_sent", 0),
            "file_size": stream.get("file_size", 0),
            "client_index": controller.last_client.get(cid),
        })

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


@app.get("/api/streams")
async def api_streams():
    return JSONResponse(_collect_streams_payload())


@app.get("/hls")
async def hls_root():
    if Telegram.OWNER_ID:
        admin_lbl, admin_url = ClientManager.get_admin_link()
        admin_tg_link = (
            f'<a class="btn btn-sm" href="{html_lib.escape(admin_url)}">'
            f'👤 Admin ({html_lib.escape(admin_lbl)})</a>'
        )
    else:
        admin_tg_link = ""
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="theme-color" content="#060913" />
  <title>{html_lib.escape(__title__)} • Live Broadcast Console</title>
  <script src="https://cdn.jsdelivr.net/npm/hls.js@1.5.18/dist/hls.min.js"></script>
  <style>
    :root {{
      --bg: #050811;
      --bg-glow: #0f1b38;
      --surface: rgba(14, 21, 38, 0.88);
      --surface-solid: #0e1526;
      --surface-2: #15203b;
      --surface-3: #1b2a4d;
      --border: rgba(148, 163, 184, 0.16);
      --border-hi: rgba(56, 189, 248, 0.42);
      --text: #f8fafc;
      --muted: #94a3b8;
      --dim: #64748b;
      --accent: #38bdf8;
      --accent-2: #818cf8;
      --live: #22c55e;
      --paused: #f59e0b;
      --idle: #64748b;
      --danger: #ef4444;
      --radius: 18px;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; -webkit-tap-highlight-color: transparent; }}
    html, body {{ max-width: 100%; overflow-x: hidden; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background:
        radial-gradient(900px 500px at 90% -10%, rgba(56, 189, 248, 0.14), transparent 60%),
        radial-gradient(700px 450px at -10% 10%, rgba(99, 102, 241, 0.14), transparent 60%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      padding: 18px 16px 64px;
      line-height: 1.45;
    }}
    .wrap {{ width: 100%; max-width: 1180px; margin: 0 auto; min-width: 0; }}

    /* Top Bar */
    .topbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 16px 18px;
      background: var(--surface);
      backdrop-filter: blur(14px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      margin-bottom: 14px;
      box-shadow: 0 14px 36px rgba(0, 0, 0, 0.35);
    }}
    .brand {{ display: flex; align-items: center; gap: 13px; min-width: 0; }}
    .logo {{
      position: relative;
      width: 46px; height: 46px; flex-shrink: 0;
      border-radius: 14px;
      background: linear-gradient(135deg, #0ea5e9, #6366f1);
      display: grid; place-items: center; font-size: 21px;
      box-shadow: 0 10px 24px rgba(14, 165, 233, 0.35);
    }}
    .brand-text {{ min-width: 0; }}
    .title-row {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
    h1 {{ font-size: 1.25rem; font-weight: 750; letter-spacing: -0.02em; }}
    .ver {{
      font-size: 0.72rem; font-weight: 600; color: #7dd3fc;
      background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.25);
      padding: 2px 8px; border-radius: 999px;
    }}
    .sub {{ font-size: 0.82rem; color: var(--muted); margin-top: 2px; }}

    .stats {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    .pill {{
      display: inline-flex; align-items: center; gap: 6px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      padding: 7px 12px;
      border-radius: 999px;
      font-size: 0.78rem;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }}
    .pill b {{ color: var(--text); font-weight: 700; }}
    .live-dot {{
      width: 7px; height: 7px; border-radius: 50%;
      background: var(--live); box-shadow: 0 0 8px var(--live);
      animation: pulse 1.8s infinite;
    }}
    @keyframes pulse {{
      0%, 100% {{ opacity: 1; transform: scale(1); }}
      50% {{ opacity: 0.45; transform: scale(0.85); }}
    }}

    /* Same-Network Share Banner */
    .lan-banner {{
      display: none;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 10px;
      padding: 12px 16px;
      margin-bottom: 16px;
      border-radius: 14px;
      background: linear-gradient(90deg, rgba(14, 165, 233, 0.12), rgba(99, 102, 241, 0.10));
      border: 1px solid rgba(56, 189, 248, 0.28);
    }}
    .lan-banner.active {{ display: flex; }}
    .lan-info {{ display: flex; align-items: center; flex-wrap: wrap; gap: 8px 10px; min-width: 0; flex: 1 1 260px; max-width: 100%; }}
    .lan-label {{ font-size: 0.78rem; font-weight: 700; color: #7dd3fc; text-transform: uppercase; letter-spacing: 0.04em; white-space: nowrap; }}
    .lan-input {{
      flex: 1 1 180px; width: 0; min-width: 0; max-width: 100%;
      background: rgba(5, 8, 17, 0.55);
      border: 1px solid var(--border);
      color: var(--text);
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.82rem;
      padding: 7px 10px;
      border-radius: 10px;
      outline: none;
    }}
    .lan-input:focus {{ border-color: var(--accent); }}

    /* Filter Toolbar */
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 16px;
    }}
    .search-box {{
      position: relative;
      flex: 1 1 240px;
      max-width: 380px;
    }}
    .search-box input {{
      width: 100%;
      background: var(--surface-solid);
      border: 1px solid var(--border);
      color: var(--text);
      border-radius: 12px;
      padding: 10px 14px 10px 36px;
      font-size: 0.86rem;
      outline: none;
      transition: border-color 0.15s;
    }}
    .search-box input:focus {{ border-color: var(--accent); }}
    .search-icon {{
      position: absolute; left: 12px; top: 50%; transform: translateY(-50%);
      color: var(--dim); font-size: 0.85rem; pointer-events: none;
    }}
    .filter-tabs {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .tab {{
      padding: 7px 12px; border-radius: 999px; font-size: 0.78rem; font-weight: 600;
      background: var(--surface-solid); border: 1px solid var(--border); color: var(--muted);
      cursor: pointer; transition: all 0.15s;
    }}
    .tab.active {{
      background: rgba(56, 189, 248, 0.16);
      border-color: rgba(56, 189, 248, 0.45);
      color: #e0f2fe;
    }}

    /* Player Theater */
    .player-panel {{
      display: none;
      background: var(--surface-solid);
      border: 1px solid var(--border-hi);
      border-radius: var(--radius);
      overflow: hidden;
      margin-bottom: 20px;
      box-shadow: 0 22px 48px rgba(0, 0, 0, 0.55);
    }}
    .player-panel.active {{ display: block; }}
    .player-bar {{
      display: flex; align-items: center; justify-content: space-between;
      flex-wrap: wrap; gap: 10px; padding: 12px 16px;
      background: var(--surface-2); border-bottom: 1px solid var(--border);
    }}
    .player-title-wrap {{ display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; }}
    .player-title {{ font-weight: 650; font-size: 0.94rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .player-actions {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
    .audio-select {{
      display: none; background: var(--surface-solid); color: var(--text);
      border: 1px solid var(--border); border-radius: 8px;
      padding: 5px 8px; font-size: 0.76rem; font-weight: 600; outline: none;
    }}
    .audio-select.show {{ display: inline-block; }}
    .player-error {{
      display: none; padding: 10px 16px; font-size: 0.82rem; color: #fca5a5;
      background: rgba(239, 68, 68, 0.14); border-bottom: 1px solid rgba(239, 68, 68, 0.35);
    }}
    .player-error.show {{ display: block; }}
    video {{ width: 100%; max-height: 540px; background: #000; display: block; }}

    /* Cards Grid */
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(min(100%, 340px), 1fr));
      gap: 16px;
      min-width: 0;
    }}
    .card {{
      background: var(--surface);
      backdrop-filter: blur(10px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 12px;
      min-width: 0;
      max-width: 100%;
      overflow: hidden;
      transition: border-color 0.2s, transform 0.2s, box-shadow 0.2s;
    }}
    .card:hover {{
      border-color: var(--border-hi);
      transform: translateY(-2px);
      box-shadow: 0 14px 32px rgba(0, 0, 0, 0.32);
    }}
    .card-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; min-width: 0; }}
    .ch-ident {{ display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1 1 0%; }}
    .ch-avatar {{
      width: 38px; height: 38px; flex-shrink: 0; border-radius: 11px;
      background: linear-gradient(135deg, var(--surface-3), #253864);
      border: 1px solid var(--border);
      display: grid; place-items: center; font-weight: 700; font-size: 0.92rem; color: #bae6fd;
    }}
    .ch-meta {{ min-width: 0; }}
    .ch-name {{ font-size: 1.02rem; font-weight: 700; line-height: 1.25; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .ch-id {{ font-size: 0.75rem; color: var(--muted); font-family: ui-monospace, monospace; margin-top: 2px; }}

    .badge {{
      display: inline-flex; align-items: center; gap: 6px;
      font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em;
      padding: 4px 10px; border-radius: 999px; white-space: nowrap; border: 1px solid transparent;
    }}
    .dot {{ width: 7px; height: 7px; border-radius: 50%; }}
    .badge.live {{ color: #86efac; background: rgba(34, 197, 94, 0.14); border-color: rgba(34, 197, 94, 0.32); }}
    .badge.live .dot {{ background: var(--live); box-shadow: 0 0 8px var(--live); }}
    .badge.buffering {{ color: #7dd3fc; background: rgba(56, 189, 248, 0.14); border-color: rgba(56, 189, 248, 0.32); }}
    .badge.buffering .dot {{ background: var(--accent); }}
    .badge.paused {{ color: #fcd34d; background: rgba(245, 158, 11, 0.14); border-color: rgba(245, 158, 11, 0.32); }}
    .badge.paused .dot {{ background: var(--paused); }}
    .badge.idle {{ color: var(--muted); background: rgba(100, 116, 139, 0.16); }}
    .badge.idle .dot {{ background: var(--idle); }}

    .now-playing {{
      background: rgba(5, 8, 17, 0.52);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 10px 12px;
      min-width: 0; max-width: 100%; overflow: hidden;
    }}
    .np-top {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }}
    .np-label {{ font-size: 0.72rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
    .np-track {{ font-size: 0.74rem; font-weight: 700; color: #7dd3fc; font-family: ui-monospace, monospace; }}
    .np-file {{
      font-size: 0.85rem; font-family: ui-monospace, monospace;
      margin-top: 5px; color: #e2e8f0;
      white-space: normal; overflow-wrap: anywhere; word-break: break-word;
    }}

    .progress-wrap {{ display: flex; flex-direction: column; gap: 6px; }}
    .progress-track {{
      height: 7px; border-radius: 999px; background: rgba(148, 163, 184, 0.14); overflow: hidden;
    }}
    .progress-fill {{
      height: 100%; border-radius: 999px;
      background: linear-gradient(90deg, #0ea5e9, #38bdf8, #818cf8);
      transition: width 0.35s ease;
    }}
    .meta-row {{
      display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 10px;
      font-size: 0.78rem; color: var(--muted);
      font-variant-numeric: tabular-nums;
    }}

    /* Inline selectable URL row */
    .url-box {{
      display: flex; align-items: center; gap: 6px;
      background: rgba(5, 8, 17, 0.62);
      border: 1px solid var(--border);
      border-radius: 11px;
      padding: 4px 4px 4px 10px;
      min-width: 0; max-width: 100%;
    }}
    .url-input {{
      flex: 1 1 0%; width: 0; min-width: 0; border: none; background: transparent;
      color: #cbd5e1; font-family: ui-monospace, monospace; font-size: 0.76rem;
      outline: none;
    }}

    /* Buttons */
    .actions {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: auto; }}
    .actions-wide {{ grid-column: span 2; }}
    button, .btn {{
      cursor: pointer; font-family: inherit; font-size: 0.82rem; font-weight: 600;
      border-radius: 11px; padding: 9px 12px; min-height: 40px;
      border: 1px solid var(--border);
      background: var(--surface-2); color: var(--text); text-decoration: none;
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      transition: background 0.15s, border-color 0.15s, transform 0.1s;
      user-select: none;
    }}
    button:active, .btn:active {{ transform: scale(0.98); }}
    button:hover, .btn:hover {{ background: var(--surface-3); border-color: rgba(148, 163, 184, 0.35); }}
    .btn-primary {{
      background: linear-gradient(135deg, #0284c7, #4f46e5);
      border-color: transparent; color: #fff;
      box-shadow: 0 6px 18px rgba(37, 99, 235, 0.25);
    }}
    .btn-primary:hover {{ filter: brightness(1.08); }}
    .btn-sm {{ padding: 6px 10px; min-height: 32px; font-size: 0.75rem; border-radius: 8px; }}
    .btn-success {{ background: rgba(34, 197, 94, 0.16); border-color: rgba(34, 197, 94, 0.4); color: #86efac; }}
    button:disabled {{ opacity: 0.42; cursor: not-allowed; box-shadow: none; }}

    .empty {{
      text-align: center; padding: 52px 20px; color: var(--muted);
      background: var(--surface); border: 1px dashed var(--border); border-radius: var(--radius);
    }}

    /* Manual Copy Fallback Modal */
    .modal-backdrop {{
      display: none; position: fixed; inset: 0; z-index: 60;
      background: rgba(2, 6, 23, 0.72); backdrop-filter: blur(6px);
      align-items: center; justify-content: center; padding: 16px;
    }}
    .modal-backdrop.open {{ display: flex; }}
    .modal {{
      width: 100%; max-width: 460px;
      background: var(--surface-solid); border: 1px solid var(--border-hi);
      border-radius: 18px; padding: 18px; display: flex; flex-direction: column; gap: 12px;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.65);
    }}
    .modal h3 {{ font-size: 1rem; font-weight: 700; }}
    .modal p {{ font-size: 0.82rem; color: var(--muted); }}
    .modal input {{
      width: 100%; padding: 11px 12px; border-radius: 10px;
      background: #050811; border: 1px solid var(--border-hi); color: var(--text);
      font-family: ui-monospace, monospace; font-size: 14px; outline: none;
    }}

    .toast {{
      position: fixed; left: 50%; bottom: 20px; transform: translateX(-50%) translateY(10px);
      z-index: 70; max-width: calc(100vw - 24px);
      background: #0f172a; color: #f8fafc;
      padding: 10px 16px; border-radius: 14px; border: 1px solid var(--border-hi);
      font-size: 0.82rem; font-weight: 600; text-align: center;
      box-shadow: 0 12px 30px rgba(0, 0, 0, 0.5);
      opacity: 0; pointer-events: none; transition: opacity 0.2s, transform 0.2s;
      white-space: normal; word-break: break-word;
    }}
    .toast.show {{ opacity: 1; transform: translateX(-50%) translateY(0); }}

    @media (max-width: 640px) {{
      body {{ padding: 10px 10px 72px; }}
      .topbar {{ padding: 14px; gap: 12px; border-radius: 14px; }}
      .logo {{ width: 40px; height: 40px; font-size: 18px; border-radius: 12px; }}
      h1 {{ font-size: 1.08rem; }}
      .stats {{ width: 100%; gap: 6px; }}
      .pill {{ padding: 5px 10px; font-size: 0.74rem; }}
      .lan-banner {{ padding: 12px; border-radius: 12px; }}
      .lan-info {{ flex: 1 1 100%; flex-direction: column; align-items: stretch; }}
      .lan-input {{ width: 100%; flex: none; }}
      #lan-copy-btn {{ width: 100%; }}
      .search-box {{ flex: 1 1 100%; max-width: 100%; }}
      .filter-tabs {{ width: 100%; }}
      .tab {{ flex: 1 1 auto; text-align: center; padding: 7px 10px; }}
      .player-bar {{ padding: 10px 12px; }}
      .player-title-wrap {{ flex: 1 1 100%; }}
      .player-actions {{ width: 100%; }}
      .player-actions button, .player-actions .btn {{ flex: 1 1 auto; }}
      .grid {{ grid-template-columns: minmax(0, 1fr); gap: 12px; }}
      .card {{ padding: 14px; border-radius: 14px; }}
      button, .btn {{ padding: 8px 10px; font-size: 0.79rem; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <div class="logo">📡</div>
        <div class="brand-text">
          <div class="title-row">
            <h1>{html_lib.escape(__title__)}</h1>
            <span class="ver">{html_lib.escape(__version__)}</span>
          </div>
          <div class="sub">Gapless Telegram HLS Broadcast Console</div>
        </div>
      </div>
      <div class="stats">
        <div class="pill"><span class="live-dot"></span><span>Auto 3s</span></div>
        <div class="pill">Channels: <b id="stat-channels">0</b></div>
        <div class="pill">Workers: <b id="stat-workers">0</b></div>
        <div class="pill">Load: <b id="stat-load">0</b></div>
        <button class="btn-sm" type="button" onclick="fetchStreams(true)">🔄 Refresh</button>
        <a class="btn btn-sm" href="/admin">🔐 Admin Panel</a>
        {admin_tg_link}
      </div>
    </header>

    <section class="lan-banner" id="lan-banner">
      <div class="lan-info">
        <span class="lan-label">🌐 Same-Network LAN</span>
        <input class="lan-input" id="lan-home-input" type="text" readonly onclick="selectAllInput(this)" aria-label="Network Dashboard URL" />
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn-primary btn-sm" id="lan-copy-btn" onclick="copyLanHome(this)">📋 Copy LAN Link</button>
        <a class="btn btn-sm" href="/admin">🔐 Admin</a>
      </div>
    </section>

    <section class="toolbar">
      <div class="search-box">
        <span class="search-icon">🔍</span>
        <input id="search-input" type="search" placeholder="Filter channels by name or ID..." oninput="applyFilter()" />
      </div>
      <div class="filter-tabs" id="filter-tabs">
        <button type="button" class="tab active" data-state="all" onclick="setFilter('all', this)">All</button>
        <button type="button" class="tab" data-state="live" onclick="setFilter('live', this)">🟢 Live</button>
        <button type="button" class="tab" data-state="buffering" onclick="setFilter('buffering', this)">🔵 Buffering</button>
        <button type="button" class="tab" data-state="paused" onclick="setFilter('paused', this)">🟡 Paused</button>
      </div>
    </section>

    <section id="player-panel" class="player-panel">
      <div class="player-bar">
        <div class="player-title-wrap">
          <span class="live-dot"></span>
          <div class="player-title" id="player-title">Live Player</div>
        </div>
        <div class="player-actions">
          <select id="audio-track-select" class="audio-select" onchange="changeAudioTrack(this.value)" title="Select Audio Track"></select>
          <button type="button" class="btn-sm" onclick="copyActivePlayerUrl(this)">📋 Copy Stream</button>
          <a class="btn btn-sm" id="player-raw-link" href="#" target="_blank">📄 .m3u8</a>
          <button type="button" class="btn-sm" onclick="closePlayer()">✖ Close</button>
        </div>
      </div>
      <div id="player-error" class="player-error"></div>
      <video id="video" controls autoplay playsinline></video>
    </section>

    <main id="grid" class="grid"></main>
  </div>

  <div id="copy-modal" class="modal-backdrop" onclick="if(event.target===this)closeCopyModal()">
    <div class="modal">
      <h3>📋 Copy Stream URL</h3>
      <p>Your browser blocked automatic clipboard access on HTTP. Tap below and copy manually:</p>
      <input id="copy-modal-input" type="text" readonly onclick="selectAllInput(this)" />
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button type="button" onclick="selectAllInput(document.getElementById('copy-modal-input'))">Select All</button>
        <button type="button" class="btn-primary" onclick="closeCopyModal()">Done</button>
      </div>
    </div>
  </div>

  <div id="toast" class="toast">Copied</div>

  <script>
    let hlsInstance = null;
    let lastChannels = [];
    let networkBase = "";
    let activeFilter = "all";
    let activePlayerUrl = "";
    let preferredAudioLang = "";
    let preferredAudioIndex = 0;
    let toastTimer = null;

    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c]));

    function fmtBytes(b) {{
      if (!b) return "0 B";
      const u = ["B", "KB", "MB", "GB", "TB"];
      let i = 0;
      while (b >= 1024 && i < u.length - 1) {{ b /= 1024; i++; }}
      return b.toFixed(1) + " " + u[i];
    }}

    function showToast(msg) {{
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.classList.add("show");
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(() => t.classList.remove("show"), 2000);
    }}

    function selectAllInput(el) {{
      if (!el) return;
      el.focus();
      el.select();
      try {{ el.setSelectionRange(0, el.value.length); }} catch (_) {{}}
    }}

    function openCopyModal(text) {{
      const modal = document.getElementById("copy-modal");
      const inp = document.getElementById("copy-modal-input");
      inp.value = text;
      modal.classList.add("open");
      setTimeout(() => selectAllInput(inp), 40);
    }}

    function closeCopyModal() {{
      document.getElementById("copy-modal").classList.remove("open");
    }}

    function legacyExecCopy(text) {{
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "0";
      ta.style.left = "-9999px";
      ta.style.opacity = "0";
      ta.style.fontSize = "16px";
      document.body.appendChild(ta);
      const sel = document.getSelection();
      const prevRange = sel && sel.rangeCount > 0 ? sel.getRangeAt(0) : null;
      ta.focus();
      ta.select();
      try {{ ta.setSelectionRange(0, text.length); }} catch (_) {{}}
      let ok = false;
      try {{ ok = document.execCommand("copy"); }} catch (_) {{ ok = false; }}
      document.body.removeChild(ta);
      if (prevRange && sel) {{
        sel.removeAllRanges();
        sel.addRange(prevRange);
      }}
      return ok;
    }}

    function flashCopied(btn) {{
      if (!btn) return;
      const orig = btn.dataset.orig || btn.innerHTML;
      btn.dataset.orig = orig;
      btn.classList.add("btn-success");
      btn.innerHTML = "✅ Copied";
      clearTimeout(btn._copyTimer);
      btn._copyTimer = setTimeout(() => {{
        btn.classList.remove("btn-success");
        btn.innerHTML = orig;
      }}, 1400);
    }}

    function copyText(text, btn) {{
      if (!text) return;
      // Use synchronous execCommand first when insecure HTTP (common on LAN mobile browsers)
      if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(text)
          .then(() => {{ flashCopied(btn); showToast("✅ Copied: " + text); }})
          .catch(() => {{
            if (legacyExecCopy(text)) {{
              flashCopied(btn);
              showToast("✅ Copied: " + text);
            }} else {{
              openCopyModal(text);
            }}
          }});
        return;
      }}
      if (legacyExecCopy(text)) {{
        flashCopied(btn);
        showToast("✅ Copied: " + text);
      }} else {{
        openCopyModal(text);
      }}
    }}

    function getChannelUrls(ch) {{
      const currentUrl = location.origin + ch.hls_url;
      const lanUrl = (networkBase || location.origin) + ch.hls_url;
      return {{ currentUrl, lanUrl }};
    }}

    function copyLanHome(btn) {{
      const url = (networkBase || location.origin) + "/hls";
      copyText(url, btn);
    }}

    function copyUrl(cid, useNetwork, btn) {{
      const ch = lastChannels.find(c => String(c.cid) === String(cid));
      if (!ch) return;
      const {{ currentUrl, lanUrl }} = getChannelUrls(ch);
      copyText(useNetwork ? lanUrl : currentUrl, btn);
    }}

    function copyActivePlayerUrl(btn) {{
      if (!activePlayerUrl) return;
      copyText(activePlayerUrl, btn);
    }}

    function changeAudioTrack(idx) {{
      if (hlsInstance && idx !== "") {{
        const i = Number(idx);
        preferredAudioIndex = i;
        const tr = (hlsInstance.audioTracks || [])[i];
        preferredAudioLang = tr ? (tr.lang || tr.name || "") : "";
        hlsInstance.audioTrack = i;
      }}
    }}

    function showPlayerError(msg) {{
      const box = document.getElementById("player-error");
      if (!box) return;
      if (msg) {{
        box.textContent = msg;
        box.classList.add("show");
      }} else {{
        box.textContent = "";
        box.classList.remove("show");
      }}
    }}

    function playStream(cid) {{
      const ch = lastChannels.find(c => String(c.cid) === String(cid));
      if (!ch) return;
      const name = ch.channel_name;
      const url = ch.hls_url;
      const {{ lanUrl }} = getChannelUrls(ch);
      activePlayerUrl = lanUrl;

      const panel = document.getElementById("player-panel");
      const video = document.getElementById("video");
      const audioSel = document.getElementById("audio-track-select");
      audioSel.classList.remove("show");
      audioSel.innerHTML = "";
      showPlayerError("");

      document.getElementById("player-title").textContent = name + " • " + url;
      document.getElementById("player-raw-link").href = url;
      panel.classList.add("active");

      if (hlsInstance) {{ hlsInstance.destroy(); hlsInstance = null; }}

      if (window.Hls && Hls.isSupported()) {{
        let mediaRecoveries = 0;
        hlsInstance = new Hls({{ lowLatencyMode: false, liveSyncDurationCount: 3 }});
        hlsInstance.loadSource(url);
        hlsInstance.attachMedia(video);
        hlsInstance.on(Hls.Events.MANIFEST_PARSED, () => {{
          video.play().catch(() => {{}});
        }});
        hlsInstance.on(Hls.Events.AUDIO_TRACKS_UPDATED, (_, data) => {{
          const tracks = data.audioTracks || [];
          if (tracks.length > 0) {{
            let target = hlsInstance.audioTrack;
            if (preferredAudioLang) {{
              const match = tracks.findIndex(t => (t.lang || t.name || "") === preferredAudioLang);
              if (match >= 0) target = match;
            }} else if (preferredAudioIndex >= 0 && preferredAudioIndex < tracks.length) {{
              target = preferredAudioIndex;
            }}
            if (target < 0 || target >= tracks.length) target = 0;
            if (hlsInstance.audioTrack !== target) {{
              hlsInstance.audioTrack = target;
            }}
          }}
          if (tracks.length > 1) {{
            audioSel.innerHTML = tracks.map((t, i) =>
              `<option value="${{i}}" ${{i === hlsInstance.audioTrack ? "selected" : ""}}>🔊 ${{esc(t.name || t.lang || ("Track " + (i + 1)))}}</option>`
            ).join("");
            audioSel.classList.add("show");
          }} else {{
            audioSel.classList.remove("show");
          }}
        }});
        hlsInstance.on(Hls.Events.ERROR, (_, data) => {{
          if (!data.fatal) return;
          if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {{
            showPlayerError("⏳ Stream buffering or reconnecting (" + data.details + ")...");
            hlsInstance.startLoad();
          }} else if (data.type === Hls.ErrorTypes.MEDIA_ERROR && mediaRecoveries < 2) {{
            mediaRecoveries += 1;
            hlsInstance.recoverMediaError();
          }} else {{
            showPlayerError("⚠️ Browser cannot decode this stream (" + data.details + "). Try VLC / MPV with the Copy Stream link.");
          }}
        }});
      }} else if (video.canPlayType("application/vnd.apple.mpegurl")) {{
        video.src = url;
        video.onerror = () => showPlayerError("⚠️ Native HLS playback failed. Try copying the stream URL into VLC / MPV.");
        video.play().catch(() => {{}});
      }} else {{
        showPlayerError("⚠️ HLS playback is not supported in this browser. Copy the stream URL into VLC or MPV.");
      }}
      panel.scrollIntoView({{ behavior: "smooth", block: "start" }});
    }}

    function closePlayer() {{
      const panel = document.getElementById("player-panel");
      const video = document.getElementById("video");
      const audioSel = document.getElementById("audio-track-select");
      if (hlsInstance) {{ hlsInstance.destroy(); hlsInstance = null; }}
      audioSel.classList.remove("show");
      audioSel.innerHTML = "";
      showPlayerError("");
      video.onerror = null;
      video.pause();
      video.removeAttribute("src");
      video.load();
      activePlayerUrl = "";
      panel.classList.remove("active");
    }}

    function setFilter(state, btn) {{
      activeFilter = state;
      document.querySelectorAll("#filter-tabs .tab").forEach(el => el.classList.remove("active"));
      if (btn) btn.classList.add("active");
      renderGrid();
    }}

    function applyFilter() {{
      renderGrid();
    }}

    function renderGrid() {{
      const grid = document.getElementById("grid");
      const q = (document.getElementById("search-input").value || "").trim().toLowerCase();
      const filtered = lastChannels.filter(ch => {{
        if (activeFilter !== "all" && ch.state !== activeFilter) return false;
        if (q) {{
          const hay = (String(ch.channel_name || "") + " " + String(ch.cid || "") + " " + String(ch.file_name || "")).toLowerCase();
          if (!hay.includes(q)) return false;
        }}
        return true;
      }});

      if (!filtered.length) {{
        grid.className = "";
        grid.innerHTML = lastChannels.length
          ? '<div class="empty">No channels match your current filter.</div>'
          : '<div class="empty">No active HLS streams right now.</div>';
        return;
      }}
      grid.className = "grid";

      grid.innerHTML = filtered.map((ch) => {{
        const trackStr = ch.playlist_size ? `${{ch.track_index}} / ${{ch.playlist_size}}` : "—";
        const pct = Math.max(0, Math.min(100, Number(ch.progress || 0)));
        const speedStr = ch.speed_bps ? fmtBytes(ch.speed_bps) + "/s" : "—";
        const sizeStr = ch.file_size ? `${{fmtBytes(ch.bytes_sent)}} / ${{fmtBytes(ch.file_size)}}` : "—";
        const clientStr = ch.client_index != null ? `#${{ch.client_index}}` : "—";
        const initial = String(ch.channel_name || "C").trim().charAt(0).toUpperCase() || "C";
        const {{ currentUrl, lanUrl }} = getChannelUrls(ch);
        const cidAttr = esc(ch.cid);

        return `
          <article class="card">
            <div class="card-top">
              <div class="ch-ident">
                <div class="ch-avatar">${{esc(initial)}}</div>
                <div class="ch-meta">
                  <div class="ch-name" title="${{esc(ch.channel_name)}}">${{esc(ch.channel_name)}}</div>
                  <div class="ch-id">${{cidAttr}} • Worker ${{esc(clientStr)}}</div>
                </div>
              </div>
              <span class="badge ${{esc(ch.state)}}"><span class="dot"></span>${{esc(ch.state)}}</span>
            </div>

            <div class="now-playing">
              <div class="np-top">
                <span class="np-label">Now Playing</span>
                <span class="np-track">Track ${{esc(trackStr)}}</span>
              </div>
              <div class="np-file" title="${{esc(ch.file_name)}}">${{esc(ch.file_name)}}</div>
            </div>

            <div class="progress-wrap">
              <div class="progress-track"><div class="progress-fill" style="width:${{pct}}%"></div></div>
              <div class="meta-row">
                <span>${{esc(sizeStr)}} (${{pct.toFixed(1)}}%)</span>
                <span>⚡ ${{esc(speedStr)}}</span>
              </div>
            </div>

            <div class="url-box">
              <input class="url-input" type="text" readonly value="${{esc(lanUrl)}}" onclick="selectAllInput(this)" aria-label="Stream URL" />
              <button type="button" class="btn-sm" onclick="copyUrl('${{cidAttr}}', true, this)">🌐 Copy LAN</button>
            </div>

            <div class="actions">
              <button type="button" class="btn-primary actions-wide" ${{ch.hls_ready ? "" : "disabled"}} onclick="playStream('${{cidAttr}}')">▶ Watch Live</button>
              <button type="button" onclick="copyUrl('${{cidAttr}}', false, this)">📋 Copy URL</button>
              <a class="btn" href="${{esc(ch.hls_url)}}" target="_blank">📄 Open .m3u8</a>
            </div>
          </article>
        `;
      }}).join("");
    }}

    function render(data, force = false) {{
      lastChannels = data.channels || [];
      networkBase = data.network_base || "";

      const banner = document.getElementById("lan-banner");
      const lanInput = document.getElementById("lan-home-input");
      const shareBase = networkBase || location.origin;
      if (shareBase) {{
        const lanUrl = shareBase + "/hls";
        if (document.activeElement !== lanInput) {{
          lanInput.value = lanUrl;
        }}
        banner.classList.add("active");
      }} else {{
        banner.classList.remove("active");
      }}

      document.getElementById("stat-channels").textContent = lastChannels.length;
      document.getElementById("stat-workers").textContent = data.workers;
      document.getElementById("stat-load").textContent = data.total_load;

      // Avoid replacing DOM while user is selecting/focusing a URL input inside the grid
      const grid = document.getElementById("grid");
      const active = document.activeElement;
      if (!force && active && grid.contains(active) && active.tagName === "INPUT") {{
        return;
      }}
      renderGrid();
    }}

    async function fetchStreams(force = false) {{
      try {{
        const res = await fetch("/api/streams", {{ cache: "no-store" }});
        if (res.ok) render(await res.json(), force);
      }} catch (e) {{}}
    }}

    fetchStreams(true);
    setInterval(() => fetchStreams(false), 3000);
  </script>
</body>
</html>"""
    return HTMLResponse(page)


@app.get("/hls/{cid}/{file_name}")
async def hls_files(cid: str, file_name: str):
    if not _SAFE_SEGMENT_RE.match(cid) or not _SAFE_SEGMENT_RE.match(file_name):
        raise HTTPException(status_code=400, detail="Invalid path")

    if file_name == "index.m3u8":
        from tgstream import controller
        try:
            session = controller.hls_sessions.get(int(cid))
        except ValueError:
            session = None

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
        raise HTTPException(status_code=404, detail="Not found")

    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError:
        raise HTTPException(status_code=404, detail="Segment unavailable")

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


@app.get("/")
async def root():
    return {"status": "running", "service": "tgstream"}


@app.get("/health")
async def health():
    from tgstream import controller

    return {
        "clients": len(ClientManager.multi_clients),
        "workloads": ClientManager.work_loads,
        "playlists": len(controller.playlist_managers),
    }


@app.get("/status")
async def status():
    from tgstream import controller

    return JSONResponse({
        "clients": len(ClientManager.multi_clients),
        "dc_map": ClientManager.client_dc_map,
        "playlist_managers": list(controller.playlist_managers.keys()),
    })


class _NoSignalServer(uvicorn.Server):
    """Uvicorn server that delegates SIGINT/SIGTERM handling to the main runner."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def start_web_server():
    global _server, _server_task, ACTIVE_PORT
    _server_task = asyncio.current_task()
    candidates = []
    for p in (Telegram.PORT, 8000, 8081, 8082, 8888):
        if p not in candidates:
            candidates.append(p)

    for port in candidates:
        try:
            ACTIVE_PORT = port
            local_base, network_base = get_base_urls()
            if network_base:
                LOGGER.info(
                    f"Starting web server on port {port} | Local: {local_base}/hls | Network: {network_base}/hls"
                )
            else:
                LOGGER.info(f"Starting web server on port {port} | Local: {local_base}/hls")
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
            LOGGER.info("Web server shutdown gracefully.")
            return
        except (OSError, SystemExit) as e:
            LOGGER.warning(f"Port {port} unavailable ({e}); trying next port...")
            _server = None

    LOGGER.error("Failed to bind web server on any candidate port.")


async def stop_web_server():
    global _server, _server_task
    srv = _server
    task = _server_task
    if srv:
        LOGGER.info("Stopping web server...")
        srv.should_exit = True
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
                LOGGER.warning("Web server shutdown timed out.")
        elif srv.started:
            try:
                await asyncio.wait_for(srv.shutdown(), timeout=2)
            except asyncio.TimeoutError:
                LOGGER.warning("Web server shutdown timed out.")
    _server = None
    _server_task = None
