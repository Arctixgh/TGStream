<div align="center">

# 📡 TG Stream

**Gapless Multi-Channel Telegram Live HLS Broadcaster & Web Control Console**

[![Version](https://img.shields.io/badge/version-v3.1.0-0ea5e9?style=for-the-badge)](tgstream/__init__.py)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.136-009688?style=for-the-badge&logo=fastapi&logoColor=white)](requirements.txt)
[![License](https://img.shields.io/badge/License-MIT-22c55e?style=for-the-badge)](tgstream/__init__.py)
[![GitHub](https://img.shields.io/badge/GitHub-Arctixgh%2FTGStream-181717?style=for-the-badge&logo=github)](https://github.com/Arctixgh/TGStream)

*Stream Telegram channel video playlists continuously as live HLS feeds with zero gap between tracks, multi-worker round-robin downloading, dual Telegram bot management, and an authenticated Web Admin Console.*

</div>

---

## ✨ Highlights

- **🎬 Gapless Live HLS Streaming** — Pre-buffers the next track in the background while the current track streams, seamlessly inserting `#EXT-X-DISCONTINUITY` into a sliding `.m3u8` window (`list_size = 10`, `2s` `.ts` segments).
- **⚡ In-Memory Streaming & Bounded Disk Buffer** — `ByteStreamer` pulls `1 MB` chunks straight from Telegram into FFmpeg over an internal HTTP range source (`/_internal/media/{job_id}`) without saving full videos to disk.
- **🤖 Multi-Worker Client Pool** — Balances load across `MULTI_TOKEN1`–`MULTI_TOKEN15` via round-robin client rotation and pre-warmed DC media sessions, skipping expired/deactivated tokens automatically on startup.
- **🎛 Dual Telegram Bots with Rich UI** — Built on `wzgram` (`RichText` cards, colored `ButtonStyle` / `RichButtonStyle` inline buttons, native numeric `user_id` Admin profile links, and 3-second live auto-refresh panels for `/status`, `/load`, and `/log`).
- **🌐 Responsive Web Player (`/hls`)** — Built-in `hls.js` player, channel search & state filters, automatic LAN IP detection for same-network devices, and mobile-safe HTTP clipboard fallback.
- **🔐 Authenticated Web Admin Console (`/admin`)** — Session-protected browser dashboard exposing playback, playlist, worker, and live log controls directly from desktop or mobile.

---

## 🏗 Architecture

```mermaid
flowchart LR
    TG["Telegram Channels<br/>(Playlists)"] --> PM["PlaylistManager<br/>Auto-Scan & Cache"]
    PM --> SC["StreamController<br/>Playback & Pre-Buffer"]
    MC["Worker Bots Pool<br/>(MULTI_TOKEN 1..15)"] --> BS["ByteStreamer<br/>1 MB In-Memory Chunks"]
    SC --> BS
    BS --> HTTP["FastAPI Internal Range<br/>/_internal/media/{job_id}"]
    HTTP --> FF["FFmpeg Segmenter<br/>2s .ts + Copy/x264 Fallback"]
    FF --> HLS["HLSStreamSession<br/>Sliding Window index.m3u8"]
    HLS --> WEB["/hls Live Player & LAN Feeds"]
    SC <--> BOTS["Main & Helper Bots<br/>+ /admin Web Console"]
```

---

## 📦 Requirements

- **Python** `3.10+`
- **FFmpeg** installed and available in system `PATH`
- **Telegram Credentials** (`API_ID`, `API_HASH`, `BOT_TOKEN`, `HELPER_BOT_TOKEN`, plus optional worker tokens `MULTI_TOKEN1..15`)
- **Python Packages** (from [`requirements.txt`](requirements.txt)):
  - `wzgram[fast]==3.1.7` & `WarpCrypto==2.1.0`
  - `fastapi==0.136.1` & `uvicorn==0.46.0`
  - `pydantic_core==2.46.3`, `PySocks==1.7.1`, `pytz==2026.1.post1`

---

## 🚀 Quick Start

### 1. Clone & Create Virtual Environment

```bash
git clone https://github.com/Arctixgh/TGStream.git
cd TGStream
python -m venv myenv
```

Activate the environment:

- **Windows (PowerShell):**
  ```powershell
  .\myenv\Scripts\Activate.ps1
  ```
- **Linux / macOS:**
  ```bash
  source myenv/bin/activate
  ```

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure `.env`

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

### 4. Run TG Stream

```bash
python -m tgstream
```

On startup, the web server automatically binds to `PORT` (falling back through `8000`, `8081`, `8082`, `8888` if unavailable) on `0.0.0.0`, logs both local and LAN URLs, registers Telegram slash command menus, and sends a Rich startup summary to `OWNER_ID`.

---

## ⚙️ Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `API_ID` | Yes | — | Telegram API ID from [my.telegram.org](https://my.telegram.org) |
| `API_HASH` | Yes | — | Telegram API Hash |
| `BOT_TOKEN` | Yes | — | Main Bot token (playlist & stream controls) |
| `HELPER_BOT_TOKEN` | Yes | — | Helper Bot token (workers, logs, diagnostics) |
| `DB_URI` | Yes | — | Configured database URI (checked on startup) |
| `DB_NAME` | No | `tgstream` | Database name |
| `MULTI_TOKEN1`..`15` | No | `""` | Additional bot tokens used as download workers |
| `CHANNELS` | No | `""` | Comma-separated channel IDs (e.g. `-1001234567890`) |
| `OWNER_ID` | No | `0` | Owner Telegram numeric user ID |
| `AUTHORIZED_USERS` | No | `""` | Comma-separated Telegram user IDs allowed control access |
| `LOG_CHANNEL` | No | `0` | Target log channel/user ID |
| `BIN_CHANNEL` | No | `0` | Optional bin channel ID |
| `PORT` | No | `8080` | Preferred web server port (`0.0.0.0`) |
| `HLS_VIDEO_MODE` | No | `auto` | Video codec mode: `auto`, `copy`, or `h264` (see options below) |
| `BASE_URL` | No | Auto LAN IP | Optional custom base URL (overrides auto-detected LAN IP) |
| `WORKERS` | No | `6` | Pyrogram worker count per client |
| `SLEEP_THRESHOLD` | No | `30` | Automatic FloodWait sleep threshold (seconds) |
| `MAX_CONCURRENT_TRANSMISSIONS` | No | `10` | Max concurrent transmissions per client |
| `LOG_LEVEL` | No | `INFO` | Logging level (`INFO`, `DEBUG`, `WARNING`, etc.) |
| `USER_SESSION` | No | `""` | Optional Pyrogram user session string |
| `ADMIN_USERNAME` | No | `admin` | Web `/admin` console username |
| `ADMIN_PASSWORD` | No | `admin` | Web `/admin` console password |
| `ADMIN_SESSION_SECRET` | No | Built-in | Secret key for signing `/admin` session cookies |

### 🎥 `HLS_VIDEO_MODE` Options

| Value | Behavior | CPU Usage | Browser Support | External Players (VLC / MPV) |
|---|---|---|---|---|
| `auto` *(default)* | Probes each video with `ffprobe`: uses `-c:v copy` for H.264 8-bit (`yuv420p`), and transcodes HEVC/x265, 10-bit, AV1, or VP9 to H.264 `yuv420p` | Low on H.264, Medium on HEVC/10-bit | ✅ Full | ✅ Full |
| `copy` | Always passes `-c:v copy` without transcoding video | Very Low (~0% video CPU) | ⚠️ H.264 only (HEVC/10-bit fails) | ✅ Full |
| `h264` | Always transcodes every video to H.264 `yuv420p` (`libx264 veryfast`) | Medium–High | ✅ Full | ✅ Full |

> [!TIP]
> Same-network devices (phones, smart TVs, VLC, IPTV players) can open `http://<LAN_IP>:<PORT>/hls` or `http://<LAN_IP>:<PORT>/hls/<channel_id>/index.m3u8` directly when `0.0.0.0` is reachable through your local firewall.

---

## 🤖 Telegram Bot Commands

Commands are split cleanly between the **Main Bot** and **Helper Bot** and registered automatically at startup via `register_bot_commands()`.

### Main Bot (Playback & Playlists)

| Command | Alias | Access | Description |
|---|---|---|---|
| `/start` | — | Private | Bot overview, Admin ID & Admin Web UI links |
| `/help` | — | Private | Interactive command reference |
| `/panel` | `/p` | Authorized | Playlist Manager panel (Start, Stop, Pause, Resume, Scan, Restart, Clear) |
| `/status` | `/s` | Authorized | Live stream monitor with 3s auto-refresh |
| `/control` | `/c` | Authorized | Remote playback dashboard per channel |
| `/streams` | `/hls` | Authorized | Local & LAN HLS `.m3u8` URLs and dashboard links |
| `/pause` | — | Authorized | Pause stream (`/pause [channel_id]`) |
| `/resume` | — | Authorized | Resume stream (`/resume [channel_id]`) |
| `/next` | — | Authorized | Skip to next video (`/next [channel_id]`) |
| `/prev` | — | Authorized | Jump to previous video (`/prev [channel_id]`) |
| `/skip` | — | Authorized | Skip current video (`/skip [channel_id]`) |
| `/jump` | — | Authorized | Jump to message ID (`/jump [channel_id] <msg_id>`) |

### Helper Bot (Workers, Diagnostics & Logs)

| Command | Access | Description |
|---|---|---|
| `/start` | Private | Helper overview & Admin links |
| `/help` | Private | Diagnostics command list |
| `/load` | Owner | Worker client load & DC dashboard with 3s auto-refresh |
| `/speed` | Owner | Benchmark worker download speeds (`/speed <cid> <msg_id>`) |
| `/log` | Owner | Paginated RichText log viewer with `Errors Only`, 3s live auto-refresh, and `Send File` (`log.txt`) |
| `/ask` | Authorized | Interactive name prompt utility |
| `/upload` | Authorized | Interactive media/file upload utility |
| `/confirm` | Authorized | Interactive confirmation dialog utility |

---

## 🌐 Web Endpoints & Admin Console

### Public Routes
| Endpoint | Description |
|---|---|
| `GET /` | Service health & active client/playlist counts |
| `GET /status` | JSON client, DC map, and playlist manager IDs |
| `GET /hls` | Mobile-responsive Live Broadcast Console (`hls.js` player, search, filters, LAN share bar) |
| `GET /api/streams` | Live channel state, track progress, throughput, and base URLs |
| `GET /hls/{cid}/{file_name}` | Live `.m3u8` playlist and `.ts` media segments |

### Authenticated Admin Console (`/admin`)
- `GET /admin` serves the login form when unauthenticated and the full control console once signed in (`ADMIN_USERNAME` / `ADMIN_PASSWORD`).
- Every `/api/admin/*` control endpoint validates a signed session cookie (`require_admin`) and returns `401 Unauthorized` without valid credentials:
  - **Channels & Remote**: Start/Stop All, Add & Start Channel live, per-channel Start, Stop, Pause, Resume, Skip, Prev, Next, Restart, Hard Reset, and Jump to `msg_id`.
  - **Playlists**: Start, Stop, Pause, Resume, Scan Now, Restart, Clear, browse/search track IDs, jump-to-play, or delete single track IDs.
  - **Workers & Logs**: Live worker load/DC table, filtered log viewer (`All` / `Errors Only`), 3s auto-refresh, and direct `log.txt` download.

---

## 📁 Project Structure

<details>
<summary>Click to expand directory tree</summary>

```text
TgStream3.0Code/
├── tgstream/
│   ├── __init__.py                 # Version metadata (v3.1.0), loop & controller init
│   ├── __main__.py                 # Startup banner, service orchestration & clean shutdown
│   ├── config.py                   # Environment loader & Telegram/Admin config
│   ├── logger.py                   # Console + log.txt rotating logger
│   ├── handlers/
│   │   ├── ask.py                  # /ask, /upload, /confirm handlers
│   │   ├── load.py                 # /load worker load dashboard
│   │   ├── playlist.py             # /panel playlist manager UI
│   │   ├── speed.py                # /speed worker download benchmark
│   │   ├── start.py                # /start & /help views for both bots
│   │   └── status.py               # /status, /control, /streams, /log & playback commands
│   ├── helpers/
│   │   ├── admin_web.py            # Session-authenticated /admin API & console UI
│   │   ├── bootup.py               # Startup notification builder
│   │   ├── byteStreamer.py         # Multi-worker in-memory Telegram chunk streamer
│   │   ├── client_speed.py         # Worker speed benchmarking helper
│   │   ├── command_handlers.py     # Bot handler registration & slash menus
│   │   ├── hls_cleaner.py          # FFmpeg segmenter & bounded staging queue
│   │   ├── hls_session.py          # Sliding-window m3u8 publisher & segment cleanup
│   │   ├── playlist_manager.py     # Channel scanner & playlist JSON persistence
│   │   ├── playlist_player.py      # Always-loop track cursor & navigation
│   │   ├── stream_controller.py    # Pre-buffering, job lifecycle & channel controls
│   │   ├── tgstream_client.py      # Main, Helper & multi-worker client lifecycle
│   │   └── web_server.py           # FastAPI server, /hls UI, LAN URLs & internal media stream
│   └── utils/
│       ├── button.py               # Smart ButtonStyle inference wrapper
│       ├── button_build.py         # ButtonBuilder (url_button, user_button, data_button)
│       ├── database.py             # Database module placeholder
│       ├── filter_code.py          # Owner & authorized user filters
│       ├── pro.py                  # Task decorators, SetInterval & file ID helpers
│       └── rich_styles.py          # Telegram InputRichMessage & RichButton builders
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment template
└── README.md
```

</details>

---

## 💾 Storage Footprint

- **Runtime Buffer Footprint**: Each active channel retains ~29–31 `.ts` segments (`2s` each) across the live window (`10 + 3` grace) and pre-buffer staging (`max_buffered_segments = 8` for active + next video), which clears automatically as segments rotate and upon `stop()`.

---

## 📄 License

Licensed under the **MIT License** — Copyright 2026, **Arctix Inc.**
