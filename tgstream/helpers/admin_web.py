import hmac
import html as html_lib
import os
from time import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from tgstream import StartTime, __author__, __title__, __version__
from tgstream.config import Telegram
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger

LOGGER = get_logger("tgstream.admin_web")

admin_router = APIRouter()


class LoginPayload(BaseModel):
    username: str
    password: str


class JumpPayload(BaseModel):
    msg_id: int


class AddChannelPayload(BaseModel):
    cid: int
    start_now: bool = True


def is_admin_authenticated(request: Request) -> bool:
    session = getattr(request, "session", None)
    if not session or session.get("admin_auth") is not True:
        return False
    sess_user = str(session.get("admin_user", ""))
    return hmac.compare_digest(sess_user, Telegram.ADMIN_USERNAME)


def require_admin(request: Request) -> str:
    if not is_admin_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required")
    return Telegram.ADMIN_USERNAME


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

    controller = _ctrl()
    local_base, network_base = web_server.get_base_urls()
    channels = []
    for cid, pm in controller.playlist_managers.items():
        st = controller.status(cid)
        ctrl = st.get("controller") or {}
        stream = st.get("stream") or {}
        player = st.get("player") or {}
        plist = st.get("playlist") or {}
        hls = controller.hls_sessions.get(cid)
        hls_ready = bool(
            hls and hls.running and (hls.latest_playlist or os.path.isfile(hls.playlist_path))
        )

        if not ctrl.get("running"):
            stream_state = "idle"
        elif ctrl.get("paused"):
            stream_state = "paused"
        elif stream.get("running"):
            stream_state = "live"
        else:
            stream_state = "buffering"

        channels.append({
            "cid": cid,
            "channel_name": plist.get("channel_name") or str(cid),
            "stream_state": stream_state,
            "controller": {
                "running": bool(ctrl.get("running")),
                "paused": bool(ctrl.get("paused")),
                "client_index": controller.last_client.get(cid),
            },
            "stream": {
                "running": bool(stream.get("running")),
                "msg_id": stream.get("msg_id") or player.get("current_id"),
                "file_name": stream.get("file_name") or "Preparing...",
                "progress": stream.get("progress", 0),
                "bytes_sent": stream.get("bytes_sent", 0),
                "file_size": stream.get("file_size", 0),
                "speed": stream.get("speed", 0),
                "duration": stream.get("duration", 0),
                "current_part": stream.get("current_part", 0),
                "total_parts": stream.get("total_parts", 0),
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
                "playlist_size": plist.get("playlist_size", 0),
                "latest_id": plist.get("latest_id", 0),
                "check_interval": plist.get("check_interval", 3600),
                "next_scan_in": plist.get("next_scan_in"),
                "batch_size": plist.get("batch_size", 200),
            },
            "hls_ready": hls_ready,
            "hls_path": f"/hls/{cid}/index.m3u8",
            "local_hls_url": f"{local_base}/hls/{cid}/index.m3u8",
            "network_hls_url": f"{network_base}/hls/{cid}/index.m3u8" if network_base else None,
            "membership": ClientManager.channel_membership.get(cid),
        })

    workers = []
    for cid in sorted(ClientManager.multi_clients.keys()):
        client = ClientManager.multi_clients[cid]
        me = getattr(client, "me", None)
        load = ClientManager.work_loads.get(cid, 0)
        workers.append({
            "id": cid,
            "username": getattr(me, "username", None) or "NoUsername",
            "dc_id": ClientManager.client_dc_map.get(cid, "?"),
            "load": load,
            "status": "busy" if load > 0 else "idle",
        })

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
            "local_base": local_base,
            "network_base": network_base,
            "owner_id": Telegram.OWNER_ID,
        },
        "channels": channels,
        "workers": workers,
    }


@admin_router.post("/api/admin/login")
async def admin_login(payload: LoginPayload, request: Request):
    user_ok = hmac.compare_digest(payload.username.strip(), Telegram.ADMIN_USERNAME)
    pass_ok = hmac.compare_digest(payload.password, Telegram.ADMIN_PASSWORD)
    if not (user_ok and pass_ok):
        LOGGER.warning(f"Failed admin login attempt for user={payload.username!r} from {request.client.host if request.client else 'unknown'}")
        raise HTTPException(status_code=401, detail="Invalid username or password")

    request.session["admin_auth"] = True
    request.session["admin_user"] = Telegram.ADMIN_USERNAME
    LOGGER.info(f"Admin logged in from {request.client.host if request.client else 'unknown'}")
    return JSONResponse({"ok": True, "username": Telegram.ADMIN_USERNAME})


@admin_router.post("/api/admin/logout")
async def admin_logout(request: Request):
    request.session.clear()
    return JSONResponse({"ok": True})


@admin_router.get("/api/admin/overview")
async def admin_overview(_: str = Depends(require_admin)):
    return JSONResponse(_build_overview())


@admin_router.post("/api/admin/streams/{action}")
async def admin_all_streams(action: str, _: str = Depends(require_admin)):
    controller = _ctrl()
    if action == "start_all":
        await controller.start()
    elif action == "stop_all":
        await controller.stop()
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported action: {action}")
    return JSONResponse({"ok": True, "action": action, "overview": _build_overview()})


@admin_router.post("/api/admin/channel_access/refresh")
async def admin_refresh_channel_access(_: str = Depends(require_admin)):
    channels = list(_ctrl().playlist_managers.keys())
    await ClientManager.check_channels_membership(channels)
    return JSONResponse({"ok": True, "overview": _build_overview()})


@admin_router.post("/api/admin/channels/add")
async def admin_add_channel(payload: AddChannelPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    cid = payload.cid
    if cid in controller.playlist_managers:
        raise HTTPException(status_code=409, detail=f"Channel {cid} already registered")
    try:
        await controller.add_channel(cid, start_now=payload.start_now)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return JSONResponse({"ok": True, "cid": cid, "overview": _build_overview()})


@admin_router.delete("/api/admin/channel/{cid}")
async def admin_remove_channel(cid: int, _: str = Depends(require_admin)):
    controller = _ctrl()
    if not await controller.remove_channel(cid):
        raise HTTPException(status_code=404, detail=f"Channel {cid} not found")
    return JSONResponse({"ok": True, "cid": cid, "overview": _build_overview()})


@admin_router.post("/api/admin/channel/{cid}/stream/{action}")
async def admin_channel_stream(cid: int, action: str, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    if action == "start":
        await controller.start(cid)
    elif action == "stop":
        await controller.stop(cid)
    elif action == "pause":
        controller.pause(cid)
    elif action == "resume":
        controller.resume(cid)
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
        raise HTTPException(status_code=400, detail=f"Unsupported stream action: {action}")
    return JSONResponse({"ok": True, "cid": cid, "action": action, "overview": _build_overview()})


@admin_router.post("/api/admin/channel/{cid}/jump")
async def admin_channel_jump(cid: int, payload: JumpPayload, _: str = Depends(require_admin)):
    controller = _ctrl()
    _get_pm(cid)
    ok = controller.play_now(cid, payload.msg_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Message ID {payload.msg_id} not found in playlist")
    return JSONResponse({"ok": True, "cid": cid, "msg_id": payload.msg_id, "overview": _build_overview()})


@admin_router.post("/api/admin/channel/{cid}/playlist/{action}")
async def admin_channel_playlist(cid: int, action: str, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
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
        raise HTTPException(status_code=400, detail=f"Unsupported playlist action: {action}")
    return JSONResponse({"ok": True, "cid": cid, "action": action, "overview": _build_overview()})


@admin_router.get("/api/admin/channel/{cid}/playlist/items")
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

    items = [
        {"index": idx + 1, "msg_id": mid, "is_current": mid == current_id, "is_next": mid == next_id}
        for idx, mid in enumerate(pm.playlist)
        if not q.strip() or q.strip() in str(mid)
    ]
    total = len(items)
    return JSONResponse({
        "cid": cid,
        "total": total,
        "offset": offset,
        "items": items[offset : offset + limit],
    })


@admin_router.delete("/api/admin/channel/{cid}/playlist/{msg_id}")
async def admin_delete_playlist_item(cid: int, msg_id: int, _: str = Depends(require_admin)):
    pm = _get_pm(cid)
    if not pm.remove_id(msg_id):
        raise HTTPException(status_code=404, detail=f"Message ID {msg_id} not in playlist")
    return JSONResponse({"ok": True, "cid": cid, "msg_id": msg_id, "overview": _build_overview()})


@admin_router.get("/api/admin/logs")
async def admin_logs(
    mode: str = "all",
    page: int = 0,
    per_page: int = 40,
    _: str = Depends(require_admin),
):
    log_path = "log.txt"
    if not os.path.isfile(log_path) or os.path.getsize(log_path) == 0:
        return JSONResponse({
            "size_bytes": 0,
            "total_lines": 0,
            "errors": 0,
            "warnings": 0,
            "page": 0,
            "total_pages": 1,
            "lines": [],
        })

    size_bytes = os.path.getsize(log_path)
    with open(log_path, "rb") as f:
        raw_text = f.read().replace(b"\x00", b"").decode("utf-8", errors="replace")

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

    return JSONResponse({
        "size_bytes": size_bytes,
        "total_lines": len(all_lines),
        "errors": err_count,
        "warnings": warn_count,
        "page": page,
        "total_pages": total_pages,
        "lines": filtered[start_idx:end_idx],
    })


@admin_router.get("/api/admin/logs/download")
async def admin_logs_download(_: str = Depends(require_admin)):
    log_path = "log.txt"
    if not os.path.isfile(log_path):
        raise HTTPException(status_code=404, detail="log.txt not found")
    return FileResponse(log_path, filename="log.txt", media_type="text/plain")


_LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <title>__APP_TITLE__ • Admin Login</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body { height: 100%; max-width: 100%; overflow-x: hidden; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background:
        radial-gradient(800px 460px at 85% 0%, rgba(56, 189, 248, 0.16), transparent 60%),
        radial-gradient(700px 420px at 10% 100%, rgba(99, 102, 241, 0.16), transparent 60%),
        #050811;
      color: #f8fafc;
      display: grid;
      place-items: center;
      padding: 16px;
    }
    .card {
      width: 100%;
      max-width: 400px;
      background: rgba(14, 21, 38, 0.92);
      border: 1px solid rgba(148, 163, 184, 0.18);
      border-radius: 20px;
      padding: 26px 22px;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
    }
    .head { display: flex; align-items: center; gap: 12px; margin-bottom: 18px; }
    .logo {
      width: 44px; height: 44px; border-radius: 13px; flex-shrink: 0;
      background: linear-gradient(135deg, #0ea5e9, #6366f1);
      display: grid; place-items: center; font-size: 20px;
    }
    h1 { font-size: 1.18rem; font-weight: 750; }
    .sub { font-size: 0.8rem; color: #94a3b8; margin-top: 2px; }
    label { display: block; font-size: 0.78rem; font-weight: 600; color: #cbd5e1; margin: 12px 0 6px; }
    input {
      width: 100%; padding: 11px 12px; border-radius: 11px;
      background: #070b14; border: 1px solid rgba(148, 163, 184, 0.22);
      color: #f8fafc; font-size: 0.92rem; outline: none;
    }
    input:focus { border-color: #38bdf8; }
    .err {
      display: none; margin-top: 12px; padding: 9px 12px; border-radius: 10px;
      background: rgba(239, 68, 68, 0.14); border: 1px solid rgba(239, 68, 68, 0.38);
      color: #fca5a5; font-size: 0.8rem;
    }
    .err.show { display: block; }
    button {
      width: 100%; margin-top: 18px; padding: 11px 14px; border-radius: 11px;
      border: none; cursor: pointer; font-weight: 700; font-size: 0.92rem; color: #fff;
      background: linear-gradient(135deg, #0284c7, #4f46e5);
    }
    button:disabled { opacity: 0.6; cursor: wait; }
    .foot { margin-top: 14px; text-align: center; font-size: 0.78rem; color: #64748b; }
    .foot a { color: #7dd3fc; text-decoration: none; }
  </style>
</head>
<body>
  <form class="card" id="login-form">
    <div class="head">
      <div class="logo">🔐</div>
      <div>
        <h1>__APP_TITLE__ Admin</h1>
        <div class="sub">Sign in to control streams, playlists &amp; logs • __APP_VERSION__</div>
      </div>
    </div>
    <label for="username">Username</label>
    <input id="username" name="username" type="text" autocomplete="username" required />
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required />
    <div class="err" id="err-box"></div>
    <button type="submit" id="submit-btn">Sign In</button>
    <div class="foot">
      <a href="/hls">← Back to Live Stream Viewer</a>
      __OWNER_LOGIN_LINK__
    </div>
  </form>
  <script>
    const form = document.getElementById("login-form");
    const errBox = document.getElementById("err-box");
    const btn = document.getElementById("submit-btn");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      errBox.classList.remove("show");
      btn.disabled = true;
      btn.textContent = "Signing in...";
      try {
        const res = await fetch("/api/admin/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: document.getElementById("username").value,
            password: document.getElementById("password").value
          })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          errBox.textContent = data.detail || "Invalid credentials";
          errBox.classList.add("show");
          btn.disabled = false;
          btn.textContent = "Sign In";
          return;
        }
        location.replace("/admin");
      } catch (err) {
        errBox.textContent = "Network error while logging in";
        errBox.classList.add("show");
        btn.disabled = false;
        btn.textContent = "Sign In";
      }
    });
  </script>
</body>
</html>"""


_CONSOLE_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <title>__APP_TITLE__ • Admin Console</title>
  <style>
    :root {
      --bg: #050811;
      --surface: rgba(14, 21, 38, 0.92);
      --surface-solid: #0e1526;
      --surface-2: #15203b;
      --surface-3: #1b2a4d;
      --border: rgba(148, 163, 184, 0.16);
      --border-hi: rgba(56, 189, 248, 0.42);
      --text: #f8fafc;
      --muted: #94a3b8;
      --live: #22c55e;
      --warn: #f59e0b;
      --danger: #ef4444;
      --accent: #38bdf8;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; -webkit-tap-highlight-color: transparent; }
    html, body { max-width: 100%; overflow-x: hidden; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background:
        radial-gradient(900px 500px at 90% -10%, rgba(56, 189, 248, 0.12), transparent 60%),
        radial-gradient(700px 450px at -10% 10%, rgba(99, 102, 241, 0.12), transparent 60%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      padding: 16px 14px 68px;
      line-height: 1.4;
    }
    .wrap { width: 100%; max-width: 1220px; margin: 0 auto; min-width: 0; }
    .topbar {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
      background: var(--surface); border: 1px solid var(--border); border-radius: 18px;
      padding: 14px 16px; margin-bottom: 14px;
    }
    .brand { display: flex; align-items: center; gap: 12px; min-width: 0; }
    .logo {
      width: 42px; height: 42px; border-radius: 12px; flex-shrink: 0;
      background: linear-gradient(135deg, #0ea5e9, #6366f1);
      display: grid; place-items: center; font-size: 19px;
    }
    h1 { font-size: 1.18rem; font-weight: 750; }
    .sub { font-size: 0.78rem; color: var(--muted); }
    .top-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .stats-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr));
      gap: 10px; margin-bottom: 14px;
    }
    .stat-card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
      padding: 12px 14px; min-width: 0;
    }
    .stat-label { font-size: 0.72rem; text-transform: uppercase; color: var(--muted); letter-spacing: 0.04em; }
    .stat-val { font-size: 1.05rem; font-weight: 750; margin-top: 4px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

    .nav-tabs {
      display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px;
    }
    .tab-btn {
      padding: 9px 14px; border-radius: 12px; border: 1px solid var(--border);
      background: var(--surface-solid); color: var(--muted); font-weight: 650; font-size: 0.84rem;
      cursor: pointer;
    }
    .tab-btn.active {
      background: rgba(56, 189, 248, 0.16); border-color: var(--border-hi); color: #e0f2fe;
    }
    .panel-section { display: none; }
    .panel-section.active { display: block; }

    .bar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between;
      background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
      padding: 12px 14px; margin-bottom: 14px;
    }
    .inline-form { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; flex: 1 1 260px; min-width: 0; }
    input, select {
      background: #070b14; border: 1px solid var(--border); color: var(--text);
      border-radius: 10px; padding: 8px 11px; font-size: 0.84rem; outline: none; min-width: 0;
    }
    input:focus, select:focus { border-color: var(--accent); }

    .grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 360px), 1fr));
      gap: 14px; min-width: 0;
    }
    .card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
      padding: 16px; display: flex; flex-direction: column; gap: 12px; min-width: 0; max-width: 100%; overflow: hidden;
    }
    .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
    .ch-title { font-size: 1rem; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .ch-sub { font-size: 0.74rem; color: var(--muted); font-family: ui-monospace, monospace; margin-top: 2px; }
    .badge {
      padding: 4px 10px; border-radius: 999px; font-size: 0.72rem; font-weight: 700; text-transform: uppercase;
      border: 1px solid var(--border); white-space: nowrap;
    }
    .badge.live { color: #86efac; background: rgba(34, 197, 94, 0.14); border-color: rgba(34, 197, 94, 0.35); }
    .badge.buffering { color: #7dd3fc; background: rgba(56, 189, 248, 0.14); border-color: rgba(56, 189, 248, 0.35); }
    .badge.paused { color: #fcd34d; background: rgba(245, 158, 11, 0.14); border-color: rgba(245, 158, 11, 0.35); }
    .badge.idle, .badge.stopped { color: #94a3b8; background: rgba(100, 116, 139, 0.16); }

    .kv-list { display: flex; flex-direction: column; gap: 7px; font-size: 0.8rem; min-width: 0; width: 100%; }
    .kv {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline;
      gap: 4px 10px; padding: 7px 10px; background: rgba(5, 8, 17, 0.5);
      border-radius: 9px; border: 1px solid var(--border); min-width: 0; width: 100%;
    }
    .kv span:first-child { color: var(--muted); flex-shrink: 0; }
    .kv span:last-child {
      font-family: ui-monospace, monospace; min-width: 0; max-width: 100%;
      white-space: normal; overflow-wrap: anywhere; word-break: break-word; text-align: right;
    }
    .kv.kv-stack { flex-direction: column; align-items: stretch; gap: 3px; }
    .kv.kv-stack span:last-child { text-align: left; color: #e2e8f0; }

    .progress-track { height: 7px; border-radius: 999px; background: rgba(148, 163, 184, 0.14); overflow: hidden; }
    .progress-fill { height: 100%; background: linear-gradient(90deg, #0ea5e9, #818cf8); transition: width 0.3s; }

    .btn-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
    .btn-grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
    button, .btn {
      cursor: pointer; font-family: inherit; font-size: 0.8rem; font-weight: 650;
      padding: 8px 10px; min-height: 38px; border-radius: 10px;
      border: 1px solid var(--border); background: var(--surface-2); color: var(--text);
      text-decoration: none; display: inline-flex; align-items: center; justify-content: center; gap: 5px;
    }
    button:hover, .btn:hover { background: var(--surface-3); }
    .btn-primary { background: linear-gradient(135deg, #0284c7, #4f46e5); border-color: transparent; color: #fff; }
    .btn-success { background: rgba(34, 197, 94, 0.18); border-color: rgba(34, 197, 94, 0.42); color: #86efac; }
    .btn-warn { background: rgba(245, 158, 11, 0.18); border-color: rgba(245, 158, 11, 0.42); color: #fcd34d; }
    .btn-danger { background: rgba(239, 68, 68, 0.18); border-color: rgba(239, 68, 68, 0.42); color: #fca5a5; }
    button:disabled { opacity: 0.45; cursor: not-allowed; }

    .jump-row { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }
    .jump-row input { flex: 1 1 120px; min-width: 0; }

    .table-wrap { width: 100%; overflow-x: auto; background: var(--surface); border: 1px solid var(--border); border-radius: 14px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
    th, td { padding: 10px 12px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }
    th { color: var(--muted); font-size: 0.74rem; text-transform: uppercase; background: rgba(5, 8, 17, 0.45); }

    pre.log-box {
      background: #050811; border: 1px solid var(--border); border-radius: 14px;
      padding: 14px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.76rem;
      line-height: 1.5; color: #cbd5e1; max-height: 520px; overflow: auto; white-space: pre-wrap; word-break: break-word;
    }

    .playlist-list { display: grid; gap: 6px; max-height: 440px; overflow-y: auto; }
    .pl-item {
      display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
      padding: 8px 10px; background: rgba(5, 8, 17, 0.55); border: 1px solid var(--border); border-radius: 10px; font-size: 0.8rem;
    }

    .toast {
      position: fixed; left: 50%; bottom: 18px; transform: translateX(-50%) translateY(10px);
      z-index: 80; max-width: calc(100vw - 24px); background: #0f172a; color: #f8fafc;
      padding: 10px 16px; border-radius: 12px; border: 1px solid var(--border-hi);
      font-size: 0.82rem; font-weight: 600; opacity: 0; pointer-events: none; transition: 0.2s;
      text-align: center;
    }
    .toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }

    @media (max-width: 640px) {
      body { padding: 10px 10px 68px; }
      .grid { grid-template-columns: minmax(0, 1fr); }
      .btn-grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .top-actions { width: 100%; }
      .top-actions > * { flex: 1 1 auto; }
      .tab-btn { flex: 1 1 auto; text-align: center; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <div class="logo">🎛</div>
        <div>
          <h1>__APP_TITLE__ Admin Console</h1>
          <div class="sub">__APP_VERSION__ • Authenticated as <b>__ADMIN_USER__</b></div>
        </div>
      </div>
      <div class="top-actions">
        <a class="btn" href="/hls">📡 Live Viewer</a>
        __OWNER_CONSOLE_BTN__
        <button type="button" onclick="refreshAll(true)">🔄 Refresh</button>
        <button type="button" class="btn-danger" onclick="logout()">🚪 Logout</button>
      </div>
    </header>

    <section class="stats-grid">
      <div class="stat-card"><div class="stat-label">Main Bot</div><div class="stat-val" id="st-main">—</div></div>
      <div class="stat-card"><div class="stat-label">Helper Bot</div><div class="stat-val" id="st-helper">—</div></div>
      <div class="stat-card"><div class="stat-label">Workers / Load</div><div class="stat-val" id="st-workers">—</div></div>
      <div class="stat-card"><div class="stat-label">Network URL</div><div class="stat-val" id="st-net">—</div></div>
    </section>

    <nav class="nav-tabs">
      <button type="button" class="tab-btn active" onclick="switchTab('channels', this)">🎛 Channels &amp; Remote</button>
      <button type="button" class="tab-btn" onclick="switchTab('playlists', this)">📋 Playlists</button>
      <button type="button" class="tab-btn" onclick="switchTab('workers', this)">⚖️ Workers</button>
      <button type="button" class="tab-btn" onclick="switchTab('logs', this)">📄 Live Logs</button>
    </nav>

    <!-- Tab: Channels & Remote -->
    <section id="tab-channels" class="panel-section active">
      <div class="bar">
        <form class="inline-form" onsubmit="addChannel(event)">
          <input id="add-cid" type="number" placeholder="Channel ID (e.g. -1001234567890)" required style="flex:1 1 200px" />
          <button type="submit" class="btn-primary">➕ Add &amp; Start Channel</button>
        </form>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn-success" onclick="allStreams('start_all')">▶ Start All</button>
          <button type="button" class="btn-danger" onclick="allStreams('stop_all', true)">🛑 Stop All</button>
        </div>
      </div>
      <div id="channels-grid" class="grid"></div>
    </section>

    <!-- Tab: Playlists -->
    <section id="tab-playlists" class="panel-section">
      <div class="bar">
        <div class="inline-form">
          <select id="pl-cid" onchange="loadPlaylistItems(0)"></select>
          <input id="pl-search" type="search" placeholder="Filter by Msg ID..." oninput="loadPlaylistItems(0)" style="flex:1 1 160px" />
        </div>
        <div id="pl-actions" style="display:flex;gap:8px;flex-wrap:wrap"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <div>
            <div class="ch-title" id="pl-title">Playlist Tracks</div>
            <div class="ch-sub" id="pl-meta">Select a channel</div>
          </div>
          <div style="display:flex;gap:6px">
            <button type="button" onclick="loadPlaylistItems(Math.max(0, plOffset - 60))">⬅️ Prev</button>
            <button type="button" onclick="loadPlaylistItems(plOffset + 60)">➡️ Next</button>
          </div>
        </div>
        <div id="pl-items" class="playlist-list"></div>
      </div>
    </section>

    <!-- Tab: Workers -->
    <section id="tab-workers" class="panel-section">
      <div class="bar">
        <div class="ch-sub">Verify which bots &amp; workers are present inside each configured channel</div>
        <button type="button" class="btn-primary" onclick="refreshChannelAccess()">🔎 Re-check Channel Access</button>
      </div>
      <div class="table-wrap" style="margin-bottom:14px">
        <table>
          <thead>
            <tr><th>Worker #</th><th>Bot Username</th><th>DC</th><th>Load</th><th>Status</th></tr>
          </thead>
          <tbody id="workers-body"></tbody>
        </table>
      </div>
      <div id="access-grid" class="grid"></div>
    </section>

    <!-- Tab: Logs -->
    <section id="tab-logs" class="panel-section">
      <div class="bar">
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <button type="button" id="log-mode-btn" onclick="toggleLogMode()">⚠️ Errors Only</button>
          <button type="button" id="log-auto-btn" onclick="toggleLogAuto()">⏱ Auto OFF</button>
          <button type="button" onclick="loadLogs()">🔄 Refresh</button>
          <a class="btn btn-success" href="/api/admin/logs/download">📥 Download log.txt</a>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          <span class="ch-sub" id="log-stats">—</span>
          <button type="button" onclick="changeLogPage(logPage + 1)">⬅️ Older</button>
          <button type="button" onclick="changeLogPage(Math.max(0, logPage - 1))">➡️ Newer</button>
        </div>
      </div>
      <pre id="log-box" class="log-box">Loading logs...</pre>
    </section>
  </div>

  <div id="toast" class="toast"></div>

  <script>
    let overviewData = null;
    let activeTab = "channels";
    let plOffset = 0;
    let logMode = "all";
    let logPage = 0;
    let logAuto = false;

    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

    function fmtBytes(b) {
      if (!b) return "0 B";
      const u = ["B", "KB", "MB", "GB", "TB"];
      let i = 0;
      while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
      return b.toFixed(1) + " " + u[i];
    }

    function showToast(msg) {
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.classList.add("show");
      clearTimeout(t._timer);
      t._timer = setTimeout(() => t.classList.remove("show"), 2200);
    }

    async function api(url, opts = {}) {
      const res = await fetch(url, {
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
        ...opts
      });
      if (res.status === 401) {
        location.replace("/admin");
        throw new Error("Session expired");
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Request failed");
      return data;
    }

    async function logout() {
      await fetch("/api/admin/logout", { method: "POST", credentials: "same-origin" });
      location.replace("/admin");
    }

    function switchTab(tab, btn) {
      activeTab = tab;
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".panel-section").forEach(s => s.classList.remove("active"));
      if (btn) btn.classList.add("active");
      document.getElementById("tab-" + tab).classList.add("active");
      if (tab === "playlists") loadPlaylistItems(0);
      if (tab === "logs") loadLogs();
    }

    async function refreshAll(showErr = false) {
      try {
        overviewData = await api("/api/admin/overview");
        renderOverview();
      } catch (e) {
        if (showErr) showToast("❌ " + e.message);
      }
    }

    function renderOverview() {
      if (!overviewData) return;
      const sys = overviewData.system;
      document.getElementById("st-main").textContent = "@" + sys.main_bot;
      document.getElementById("st-helper").textContent = "@" + sys.helper_bot;
      document.getElementById("st-workers").textContent = `${sys.worker_count} workers / ${sys.total_load} active`;
      document.getElementById("st-net").textContent = (sys.network_base || sys.local_base) + "/hls";

      renderChannels(overviewData.channels || []);
      renderPlaylistSelector(overviewData.channels || []);
      renderWorkers(overviewData.workers || []);
      renderAccessMatrix(overviewData.channels || []);
    }

    function renderChannels(channels) {
      const grid = document.getElementById("channels-grid");
      const active = document.activeElement;
      if (active && grid.contains(active) && active.tagName === "INPUT") return;

      if (!channels.length) {
        grid.innerHTML = '<div class="card">No channels registered yet. Add a Channel ID above.</div>';
        return;
      }

      grid.innerHTML = channels.map(ch => {
        const pct = Math.max(0, Math.min(100, Number(ch.stream.progress || 0)));
        const speedStr = ch.stream.speed ? fmtBytes(ch.stream.speed) + "/s" : "—";
        const sizeStr = ch.stream.file_size ? `${fmtBytes(ch.stream.bytes_sent)} / ${fmtBytes(ch.stream.file_size)}` : "—";
        const hlsUrl = ch.network_hls_url || ch.local_hls_url;
        const mem = ch.membership;
        const memStr = mem
          ? `Main ${mem.main.present ? "✅" : "❌"} · Helper ${mem.helper.present ? "✅" : "❌"} · Workers ${mem.ready_workers.length}/${mem.total_workers}`
          : "Not checked";
        return `
          <article class="card">
            <div class="card-head">
              <div style="min-width:0;flex:1 1 0%">
                <div class="ch-title" title="${esc(ch.channel_name)}">${esc(ch.channel_name)}</div>
                <div class="ch-sub">${esc(ch.cid)} • Worker #${esc(ch.controller.client_index ?? "—")}</div>
              </div>
              <span class="badge ${esc(ch.stream_state)}">${esc(ch.stream_state)}</span>
            </div>

            <div class="kv-list">
              <div class="kv"><span>Track</span><span>${ch.player.current_index}/${ch.player.playlist_size} (Msg ${esc(ch.stream.msg_id ?? "—")})</span></div>
              <div class="kv kv-stack"><span>File</span><span title="${esc(ch.stream.file_name)}">${esc(ch.stream.file_name)}</span></div>
              <div class="kv"><span>Size / Speed</span><span>${esc(sizeStr)} • ${esc(speedStr)}</span></div>
              <div class="kv"><span>Playlist State</span><span>${esc(ch.playlist.state)} (next ${ch.playlist.next_scan_in ?? "—"}s)</span></div>
              <div class="kv"><span>Bot Access</span><span>${esc(memStr)}</span></div>
              <div class="kv kv-stack"><span>HLS URL</span><span title="${esc(hlsUrl)}">${esc(hlsUrl)}</span></div>
            </div>

            <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>

            <div class="btn-grid-3">
              ${ch.controller.running
                ? `<button type="button" class="btn-danger" onclick="streamAction(${ch.cid}, 'stop', true)">🛑 Stop</button>`
                : `<button type="button" class="btn-success" onclick="streamAction(${ch.cid}, 'start')">▶ Start</button>`
              }
              ${ch.controller.paused
                ? `<button type="button" class="btn-success" onclick="streamAction(${ch.cid}, 'resume')">▶ Resume</button>`
                : `<button type="button" class="btn-warn" onclick="streamAction(${ch.cid}, 'pause')">⏸ Pause</button>`
              }
              <button type="button" onclick="streamAction(${ch.cid}, 'skip')">⏩ Skip</button>
              <button type="button" onclick="streamAction(${ch.cid}, 'prev')">⏮ Prev</button>
              <button type="button" onclick="streamAction(${ch.cid}, 'next')">⏭ Next</button>
              <button type="button" onclick="streamAction(${ch.cid}, 'restart', true)">🔁 Restart</button>
            </div>

            <div class="jump-row">
              <input id="jump-${ch.cid}" type="number" placeholder="Jump to Msg ID..." />
              <button type="button" class="btn-primary" onclick="jumpTo(${ch.cid})">🎯 Jump</button>
              <button type="button" class="btn-danger" onclick="streamAction(${ch.cid}, 'reset', true)">💥 Reset</button>
              <button type="button" class="btn-danger" onclick="removeChannel(${ch.cid})">🗑 Remove</button>
            </div>
          </article>
        `;
      }).join("");
    }

    function renderPlaylistSelector(channels) {
      const sel = document.getElementById("pl-cid");
      const prev = sel.value;
      sel.innerHTML = channels.map(ch => `<option value="${ch.cid}">${esc(ch.channel_name)} (${ch.cid})</option>`).join("");
      if (prev && channels.some(c => String(c.cid) === String(prev))) sel.value = prev;

      const cid = sel.value;
      const ch = channels.find(c => String(c.cid) === String(cid));
      const box = document.getElementById("pl-actions");
      if (!ch) {
        box.innerHTML = "";
        return;
      }
      box.innerHTML = `
        <button type="button" class="btn-success" onclick="playlistAction(${ch.cid}, 'start')">▶ Start</button>
        <button type="button" class="btn-danger" onclick="playlistAction(${ch.cid}, 'stop', true)">🛑 Stop</button>
        <button type="button" onclick="playlistAction(${ch.cid}, 'pause')">⏸ Pause</button>
        <button type="button" onclick="playlistAction(${ch.cid}, 'resume')">▶ Resume</button>
        <button type="button" class="btn-primary" onclick="playlistAction(${ch.cid}, 'scan')">🔍 Scan Now</button>
        <button type="button" onclick="playlistAction(${ch.cid}, 'restart', true)">🔄 Restart</button>
        <button type="button" class="btn-danger" onclick="playlistAction(${ch.cid}, 'clear', true)">🧹 Clear</button>
      `;
    }

    function renderWorkers(workers) {
      const body = document.getElementById("workers-body");
      body.innerHTML = workers.length
        ? workers.map(w => `
            <tr>
              <td>#${w.id}</td>
              <td>@${esc(w.username)}</td>
              <td>DC ${esc(w.dc_id)}</td>
              <td>${w.load}</td>
              <td><span class="badge ${w.status === 'busy' ? 'live' : 'idle'}">${esc(w.status)}</span></td>
            </tr>
          `).join("")
        : '<tr><td colspan="5">No active workers</td></tr>';
    }

    function renderAccessMatrix(channels) {
      const box = document.getElementById("access-grid");
      if (!box) return;
      box.innerHTML = channels.length
        ? channels.map(ch => {
            const mem = ch.membership;
            if (!mem) {
              return `<article class="card"><div class="ch-title">${esc(ch.channel_name)}</div><div class="ch-sub">Not checked yet — tap Re-check Channel Access</div></article>`;
            }
            const rows = [
              { name: "Main Bot", ...mem.main },
              { name: "Helper Bot", ...mem.helper },
              ...Object.keys(mem.workers || {}).sort((a,b) => Number(a) - Number(b)).map(wid => ({ name: `Worker #${wid}`, ...mem.workers[wid] }))
            ];
            return `
              <article class="card">
                <div class="card-head">
                  <div style="min-width:0;flex:1 1 0%">
                    <div class="ch-title">${esc(mem.title || ch.channel_name)}</div>
                    <div class="ch-sub">${esc(ch.cid)} • ${mem.ready_workers.length}/${mem.total_workers} workers ready</div>
                  </div>
                  <span class="badge ${mem.missing.length ? 'paused' : 'live'}">${mem.missing.length ? mem.missing.length + ' MISSING' : 'ALL OK'}</span>
                </div>
                <div class="kv-list">
                  ${rows.map(r => `
                    <div class="kv">
                      <span>${esc(r.name)} ${r.username ? '(@' + esc(r.username) + ')' : ''}</span>
                      <span>${r.present ? '✅ ' + esc(r.status) : '❌ ' + esc(r.status)}</span>
                    </div>
                  `).join("")}
                </div>
              </article>
            `;
          }).join("")
        : '<div class="card">No channels configured</div>';
    }

    async function refreshChannelAccess() {
      try {
        const res = await api("/api/admin/channel_access/refresh", { method: "POST" });
        overviewData = res.overview;
        renderOverview();
        showToast("✅ Channel access check updated");
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function allStreams(action, needConfirm = false) {
      if (needConfirm && !confirm(`Confirm ${action.replace('_', ' ')}?`)) return;
      try {
        const res = await api(`/api/admin/streams/${action}`, { method: "POST" });
        overviewData = res.overview;
        renderOverview();
        showToast("✅ Action completed: " + action);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function addChannel(e) {
      e.preventDefault();
      const cid = Number(document.getElementById("add-cid").value);
      if (!cid) return;
      try {
        const res = await api("/api/admin/channels/add", {
          method: "POST",
          body: JSON.stringify({ cid, start_now: true })
        });
        overviewData = res.overview;
        renderOverview();
        document.getElementById("add-cid").value = "";
        showToast("✅ Channel added & started: " + cid);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function removeChannel(cid) {
      if (!confirm(`Remove channel ${cid} permanently? (Stops stream and removes from saved channels)`)) return;
      try {
        const res = await api(`/api/admin/channel/${cid}`, { method: "DELETE" });
        overviewData = res.overview;
        renderOverview();
        showToast("🗑 Removed channel " + cid);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function streamAction(cid, action, needConfirm = false) {
      if (needConfirm && !confirm(`Confirm ${action.toUpperCase()} for channel ${cid}?`)) return;
      try {
        const res = await api(`/api/admin/channel/${cid}/stream/${action}`, { method: "POST" });
        overviewData = res.overview;
        renderOverview();
        showToast(`✅ ${action} on ${cid}`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function jumpTo(cid, explicitId = null) {
      const inp = document.getElementById(`jump-${cid}`);
      const msgId = explicitId !== null ? explicitId : Number(inp ? inp.value : 0);
      if (!msgId) return showToast("⚠️ Enter a valid message ID");
      try {
        const res = await api(`/api/admin/channel/${cid}/jump`, {
          method: "POST",
          body: JSON.stringify({ msg_id: msgId })
        });
        overviewData = res.overview;
        renderOverview();
        if (inp) inp.value = "";
        showToast(`🎯 Jumped ${cid} → ${msgId}`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function playlistAction(cid, action, needConfirm = false) {
      if (needConfirm && !confirm(`Confirm playlist ${action.toUpperCase()} for ${cid}?`)) return;
      try {
        const res = await api(`/api/admin/channel/${cid}/playlist/${action}`, { method: "POST" });
        overviewData = res.overview;
        renderOverview();
        loadPlaylistItems(0);
        showToast(`✅ Playlist ${action} executed`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function loadPlaylistItems(offset = 0) {
      const cid = document.getElementById("pl-cid").value;
      const q = document.getElementById("pl-search").value || "";
      if (!cid) return;
      plOffset = Math.max(0, offset);
      try {
        const data = await api(`/api/admin/channel/${cid}/playlist/items?offset=${plOffset}&limit=60&q=${encodeURIComponent(q)}`);
        document.getElementById("pl-title").textContent = `Playlist Tracks (${cid})`;
        document.getElementById("pl-meta").textContent = `Showing ${data.items.length} of ${data.total} (offset ${data.offset})`;
        const box = document.getElementById("pl-items");
        box.innerHTML = data.items.length
          ? data.items.map(it => `
              <div class="pl-item">
                <span>
                  <b>#${it.index}</b> • Msg <code>${it.msg_id}</code>
                  ${it.is_current ? '<span class="badge live">NOW</span>' : ''}
                  ${it.is_next ? '<span class="badge buffering">NEXT</span>' : ''}
                </span>
                <span style="display:flex;gap:6px">
                  <button type="button" class="btn-primary" onclick="jumpTo(${cid}, ${it.msg_id})">▶ Play</button>
                  <button type="button" class="btn-danger" onclick="removePlaylistItem(${cid}, ${it.msg_id})">🗑</button>
                </span>
              </div>
            `).join("")
          : '<div class="pl-item">No tracks found</div>';
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function removePlaylistItem(cid, msgId) {
      if (!confirm(`Remove message ${msgId} from playlist?`)) return;
      try {
        const res = await api(`/api/admin/channel/${cid}/playlist/${msgId}`, { method: "DELETE" });
        overviewData = res.overview;
        renderOverview();
        loadPlaylistItems(plOffset);
        showToast("🗑 Removed " + msgId);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function loadLogs() {
      try {
        const data = await api(`/api/admin/logs?mode=${logMode}&page=${logPage}&per_page=50`);
        document.getElementById("log-stats").textContent =
          `${fmtBytes(data.size_bytes)} • ${data.total_lines} lines • ${data.errors} err / ${data.warnings} warn • Page ${data.page + 1}/${data.total_pages}`;
        document.getElementById("log-box").textContent = data.lines.length ? data.lines.join("\n") : "No matching log lines.";
      } catch (e) { showToast("❌ " + e.message); }
    }

    function toggleLogMode() {
      logMode = logMode === "all" ? "err" : "all";
      logPage = 0;
      document.getElementById("log-mode-btn").textContent = logMode === "err" ? "📋 Show All" : "⚠️ Errors Only";
      loadLogs();
    }

    function toggleLogAuto() {
      logAuto = !logAuto;
      const btn = document.getElementById("log-auto-btn");
      btn.textContent = logAuto ? "⏱ Auto ON (3s)" : "⏱ Auto OFF";
      btn.className = logAuto ? "btn-success" : "";
    }

    function changeLogPage(p) {
      logPage = Math.max(0, p);
      loadLogs();
    }

    refreshAll(true);
    setInterval(() => {
      refreshAll(false);
      if (activeTab === "logs" && logAuto) loadLogs();
    }, 3000);
  </script>
</body>
</html>"""


def _render_html(template: str) -> str:
    owner_id = Telegram.OWNER_ID
    if owner_id:
        admin_lbl, admin_url = ClientManager.get_admin_link()
        safe_url = html_lib.escape(admin_url)
        safe_lbl = html_lib.escape(admin_lbl)
        owner_login_link = (
            f' &nbsp;•&nbsp; <a href="{safe_url}">👤 Admin ID ({safe_lbl})</a>'
        )
        owner_console_btn = (
            f'<a class="btn" href="{safe_url}">👤 Admin ({safe_lbl})</a>'
        )
    else:
        owner_login_link = ""
        owner_console_btn = ""
    return (
        template.replace("__APP_TITLE__", html_lib.escape(__title__))
        .replace("__APP_VERSION__", html_lib.escape(__version__))
        .replace("__ADMIN_USER__", html_lib.escape(Telegram.ADMIN_USERNAME))
        .replace("__OWNER_LOGIN_LINK__", owner_login_link)
        .replace("__OWNER_CONSOLE_BTN__", owner_console_btn)
    )


@admin_router.get("/admin")
async def admin_page(request: Request):
    headers = {"Cache-Control": "no-store"}
    if not is_admin_authenticated(request):
        return HTMLResponse(_render_html(_LOGIN_HTML), headers=headers)
    return HTMLResponse(_render_html(_CONSOLE_HTML), headers=headers)
