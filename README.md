<div align="center">
  <p><img src="./tgstream/assets/tgstream-wordmark.png" alt="TGStream" width="520" /></p>
  <p><strong>Gapless Multi-Channel Telegram Live HLS Broadcaster, Web Player &amp; Interactive Admin Console</strong></p>
  <p>
    <a href="tgstream/__init__.py"><img src="https://img.shields.io/badge/version-v7.2.9-0ea5e9?style=for-the-badge" alt="Version v7.2.9" /></a>
    <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&amp;logo=python&amp;logoColor=white" alt="Python 3.10+" /></a>
    <a href="requirements.txt"><img src="https://img.shields.io/badge/FastAPI-0.136-009688?style=for-the-badge&amp;logo=fastapi" alt="FastAPI 0.136" /></a>
    <a href="tgstream/__init__.py"><img src="https://img.shields.io/badge/License-MIT-22c55e?style=for-the-badge" alt="MIT License" /></a>
    <a href="https://github.com/Arctixgh/TGStream"><img src="https://img.shields.io/badge/GitHub-Arctixgh%2FTGStream-181717?style=for-the-badge&amp;logo=github" alt="GitHub Arctixgh/TGStream" /></a>
  </p>
  <p><em>Stream Telegram channel video playlists continuously as live HLS feeds with zero gap between tracks, least-loaded multi-worker downloading, dual Telegram bot management, remote alerting, interactive QR/session channel setup, and an authenticated Web Admin Console.</em></p>
</div>

---

> [!TIP]
> **Looking for a minimal, low-resource edition?** Check out **[TGStream-Lite](https://github.com/Arctixgh/TGStream-Lite)** — a lightweight, self-contained version built for single-board computers (Raspberry Pi, low-power CPUs) that streams configured Telegram channels directly to live `.m3u8` HLS feeds and `/playlist.m3u` (with `MULTI_TOKEN` worker support and channel logos), without the web player UI, admin console, Telegram bot commands, or database service.

---

## ✨ Highlights

- **🎬 Gapless Live HLS Streaming** — Pre-buffers the next track in the background while the current track streams, seamlessly inserting `#EXT-X-DISCONTINUITY` and maintaining continuous MPEG-TS PTS continuity across tracks (`list_size = 10`, `2s` `.ts` segments, immediate 1-segment startup publishing + `liveSyncDurationCount = 2` for fast first-frame playback).
- **⚡ In-Memory Chunk Streaming & Bounded Disk Buffer** — `ByteStreamer` pulls `1 MB` chunks straight from Telegram into FFmpeg via `/_internal/media/{job_id}` without saving full videos to disk, keeping only the sliding live window + bounded staging queue (`max_buffered_segments = 8`); worker-indexed retry and connection logs identify the affected client.
- **💾 Configurable Persistence (`json` / `sqlite` / `mongodb` / `bridge`)** — Choose between local atomic JSON files (`DB_MODE=json`), a single-file ACID SQLite database (`DB_MODE=sqlite`, WAL mode), direct MongoDB (`DB_MODE=mongodb`), or a Termux-friendly HTTPS Cloudflare Worker → MongoDB Atlas bridge (`DB_MODE=bridge`) with Keep-Alive connection reuse, retries, dirty-check/progress throttling, idempotent batch migration on startup, and a persistent SQLite offline write queue (`playlist/bridge_queue.db`) with background auto-sync, crash/restart recovery, and `X-Sync-Version` stale-write protection.
- **🤖 Multi-Worker Client Pool & Auto-Failover** — Balances downloads across `MULTI_TOKEN1`–`MULTI_TOKEN15` by selecting the least-loaded healthy worker, with FloodWait/error cooldown tracking, automatic mid-stream failover on `FloodWait > 5s`, pre-warmed DC media sessions, automatic startup webhook cleanup, role-based `/start` info with command reactions, and automatic skipping of expired/invalid worker tokens at startup.
- **🧰 Helper Bot Code Console** — `/cmd` runs shell commands; `/eval` runs persistent Python statements; `/aexec` supports top-level `await`; reply to either Python command with a UTF-8 `.py` or `.txt` file (up to 256 KB) to execute it in memory, and use `/clear` to reset the chat's saved Python namespace.
- **⏱ Progress Seek, Start-At & Resume Playback** — Seek live tracks with timestamps (`05:30`, `1:10:00`, `1:2:3`), durations (`90`, `90s`, `2m`, `1.5h`), relative offsets (`+30s`, `-30s`, `+2m`), or percentages (`50%`) via `/seek`, `/control` quick buttons, or `/admin` (clickable progress bar + seek input), and jump directly to tracks at a chosen start time using FFmpeg HTTP `Range` input seeking (`-ss` before `-i`) with seek-aligned `Size`, `Parts`, `Progress`, and `Ends` metrics. Playback position (`elapsed_sec`) is persisted in `playlist/<cid>.json` so streams automatically resume from where they stopped on restart (with a `Playback Resumed` alert).
- **💤 On-Demand Auto-Pause (`IDLE_PAUSE_SEC`)** — Saves CPU and Telegram bandwidth by pausing FFmpeg and `ByteStreamer` downloads after `IDLE_PAUSE_SEC` seconds with no HLS viewer requests (protected by a `min(3, list_size)` segment warmup guard), persists the exact playback offset, keeps buffered `.ts` segments ready for instant startup, and wakes immediately when a viewer requests `/hls/{cid}/index.m3u8` or an operator clicks **`▶ Wake`** (`/admin`) or **`▶️ Wake Up`** (`/control`).
- **🎛 Dual Telegram Bots with Rich UI** — Built on `wzgram` with `InputRichMessage` tables/cards, colored `ButtonStyle` / `RichButtonStyle` inline buttons, role-based `/start` & `/help` views (**Owner** / **Authorized** / **Guest**, hiding `/admin` links from non-owners), collapsible **Now Playing Cover** previews on `/control` & `/status` (Telegram thumbnails first, generated 5-second frames when missing), playback duration probing for document videos, action-specific live counts and no-op feedback for `/control` bulk actions, per-channel playback mode cycling and `/status` playback-mode reporting (`Loop All` / `Shuffle` / `Loop One` / `Stop After`), channel logos + Refresh & 3-second Auto-Refresh on selected `/panel` playlists, interactive **🎯 Jump To** picker with cover preview & range drill-down for 10,000+ track playlists, and 3-second auto-refresh monitors (`/status`, `/load`, `/log`, `/panel`).
- **🔔 Remote Alerting, Hourly Digest & Channel Health Checks** — Cooldown-deduplicated alerts sent to `LOG_CHANNEL` on worker/media errors, FloodWaits, FFmpeg failures, playlist changes, playback actions (including **Next/Previous Track**, **Manual Jump**, **Track Queued Next**, **Playback Mode / Audio / Quality Changes**, **Scheduled Auto-Start/Pause**, **Stop After Track**, **Quarantine Clear**, & **Stream Seeked** with resolved **Playing File** names), speed tests, setup actions, hourly + on-demand **Analytics & Health Digests** (active/peak viewers, egress, workers, FloodWaits, failovers), and admin logins/lockouts — with inline `tg://privatepost` deep links on channel names — plus `/check [channel_id]` membership verification across Main, Helper, and Worker bots.
- **📺 Root Live Broadcast Hub (`/`) & IPTV Export (`/playlist.m3u`)** — Redesigned responsive `hls.js` theater player served directly at `/` (with `/hls` alias), fixed top navbar with direct section links (`Overview`, `Channels`, `TV Guide`, `Player`), split-docked channel switcher on desktop when watching, 16:9 player stage, **Coming Up Next** mini-EPG strip & dedicated **TV Guide (`#hub-epg`)** section (Now Playing progress + up to 4 upcoming tracks with ETAs and XMLTV `/epg.xml` export, auto-hidden when no channels are active), live track ETA / `Ends` telemetry, one-click **`📺 M3U`** IPTV playlist export (`/playlist.m3u` with category `group-title` for VLC, TiviMate, Kodi, also surfaced in `/start`, `/streams`, and bootup summary), **PrismPlay deep links** in the web hub and HTTPS Telegram handoff buttons in `/start` and `/streams` for opening a channel HLS stream (`prismplay://stream`) or the IPTV playlist (`prismplay://playlist`), with the [PrismPlay Android APK available from its latest release](https://github.com/Arctixgh/PrismPlay/releases/latest), equal-height channel cards with clearly separated playback and sharing actions, circular branded channel fallback logo (`channel_fallback.png`), search, category dropdown & wrapped state filters (`All`, `Live`, `Buffering`, `Paused`, `Sleeping`, `Scheduled`), searchable 55-theme picker (**18 Dark / AMOLED**, **22 Deep / Soft Dark**, **15 Light / Soft Light**, default **TGStream Brand** in graphite, amber, and cyan), automatic LAN or configured `BASE_URL` banner, PWA manifest/service worker, and mobile-safe clipboard fallback.
- **🔐 Authenticated Admin Studio (`/admin`)** — Redesigned cookie-session command console (with brute-force rate limiting) featuring a compact mobile topbar, left navigation rail on desktop, icon rail on tablet, and bottom tab bar on mobile across 5 workspaces, unified color-coded Main/Helper/Worker `#1`–`#15` bot avatars, and Font Awesome icons with accessible names/tooltips on compact controls: **Channels** (full-width comma-separated channel add, searchable player-channel selector with channel names from optional `CHANNELS_DICT`, add/start and remove actions, live search filter, 3×2 mobile bulk-action bar + **Bulk Schedule & Quality Presets** (`playlist/presets.json`), live **Viewers**, peak viewers & egress bytes per channel, **Category** & custom **Sort Order** controls, touch-friendly timeline scrubber with 16:9 seek frame preview, per-channel **Playback Mode**, **Video Quality** (`Auto`, `Copy`, `1080p`, `720p`, `480p`), `ffprobe` **Preferred Audio / Multi-Audio** selectors, **Play Next Queue**, collapsible **⏰ Schedule** dropdown with multiple daily `Start` / `Pause` slots, per-slot enable toggles, live next-transition countdowns, immediate off-hours/active-hours sync on save, and `⏰ scheduled` / `💤 sleeping` badges, full-screen **Choose Message ID** jump modal with title search & **⏭ Queue Next**, and **🔁 Restart App** with 2-step randomized 4+4 Telegram bot verification sent to `OWNER_ID`), **Playlists** (channel picker with logos, instant hero updates, **Failed / Skipped Tracks** local quarantine list, 3×2 mobile scanner controls, track cards with **Queue / Unqueue** controls and queued-state indicators, and range-jump popover), **Workers & Access Matrix** (3-column KPI summary bar, **Live Throughput & Stability** SVG sparkline chart with **Viewers**, **Egress**, **Failovers** & **Send Digest**, numbered worker cards with cooldown badges, and expandable bot coverage), **Live Logs** (2-tier terminal toolbar, search filter, copy, pagination, & download), and **Setup** (3-step wizard with QR/2FA login, Channel/Supergroup creation, highlighted `Streaming` channel cards, and compact 2-column bot/permission grids).
- **📐 Responsive Channel Cards** — Channel card rows resize independently when breakdowns are opened or closed, preventing empty vertical gaps; Size, Speed, Ends, and Bot Access remain readable, while long filenames use a middle ellipsis.
- **⏰ Scheduled-Off Playlist Scanning** — Playlist scanners pause during scheduled off-hours and resume at the next start time; scanner controls are visibly disabled in the Telegram Playlist Manager and Web Admin Studio while off.
- **📱 Adaptive Console & Clean Startup Logs** — Automatically switches between compact Termux-friendly terminal logs (`< 70` columns, no ANSI color clutter) and full desktop logs, displays channel names with CID fallbacks and truncates long names in runtime logs, and truncates `log.txt` cleanly on every app startup.

---

## 🏗 Architecture

```mermaid
flowchart LR
    TG["Telegram Channels<br/>(Video Playlists)"] --> PM["PlaylistManager<br/>Auto-Scan & JSON State"]
    PM --> SC["StreamController<br/>Playback & Pre-Buffer"]
    MC["Worker Bots Pool<br/>(MULTI_TOKEN 1..15)"] --> BS["ByteStreamer<br/>1 MB In-Memory Chunks"]
    SC --> BS
    BS --> HTTP["FastAPI Internal Range<br/>/_internal/media/{job_id}"]
    HTTP --> FF["FFmpeg Segmenter<br/>2s .ts + Auto/Copy/x264"]
    FF --> HLS["HLSStreamSession<br/>Sliding Window index.m3u8"]
    HLS --> WEB["/ Live Player &<br/>/hls/{cid}/index.m3u8"]
    SC <--> BOTS["Main & Helper Bots<br/>+ Alerts to LOG_CHANNEL"]
    ADMIN["/admin Console<br/>(Controls, QR Setup, Logs)"] <--> SC
    ADMIN <--> SETUP["ChannelSetup<br/>QR / User Session API"]
```

---

## 📦 Requirements

- **Python** `3.10+`
- **FFmpeg & FFprobe** installed and available in system `PATH`
- **Telegram Credentials** (`API_ID`, `API_HASH`, `BOT_TOKEN`, `HELPER_BOT_TOKEN`, plus optional worker tokens `MULTI_TOKEN1..15`)
- **Python Packages** (from [`requirements.txt`](requirements.txt)):
  - `wzgram[fast]==3.1.7` & `WarpCrypto==2.1.0`
  - `fastapi==0.136.1` & `uvicorn==0.46.0`
  - `pymongo>=4.6.0` for direct MongoDB storage
  - `pydantic_core==2.46.3`, `PySocks==1.7.1`, `pytz==2026.1.post1`
  - `python-dotenv` & `itsdangerous`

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
- **Linux / macOS / Termux:**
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

On startup, TG Stream truncates `log.txt` for a clean run, binds the web server to `PORT` (falling back through `8000`, `8081`, `8082`, `8888` if busy) on `0.0.0.0`, logs the local root URL (`http://127.0.0.1:<PORT>/`) plus the network URL (`BASE_URL` when configured, otherwise `http://<LAN_IP>:<PORT>/`), checks bot channel access, registers Telegram bot command menus, and sends a Rich bootup summary (including the active database backend) to `LOG_CHANNEL` (when configured), along with storage start/stop/error alerts.

### 5. Run with Docker (Optional)

Ensure `.env` is configured, then build and start the container:

```bash
docker compose up -d --build
```

View logs:

```bash
docker compose logs -f
```

---

### Docker

Run directly from Docker Hub using your own `.env` file (no source code required):

```bash
docker run -d --name tgstream --env-file .env -p 8080:8080 arctixhub/tgstream:latest
```

## ⚙️ Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `API_ID` | Yes | — | Telegram API ID from [my.telegram.org](https://my.telegram.org) |
| `API_HASH` | Yes | — | Telegram API Hash |
| `BOT_TOKEN` | Yes | — | Main Bot token (playlist & stream playback controls) |
| `HELPER_BOT_TOKEN` | Yes | — | Helper Bot token (workers, speed test, logs, membership checks) |
| `DB_MODE` | No | `json` | Storage backend: `json` (local files), `sqlite` (local ACID SQLite), `mongodb` (direct `pymongo`), or `bridge` (Cloudflare Worker HTTPS bridge) |
| `DB_URI` | When `DB_MODE=mongodb` | `""` | MongoDB connection string |
| `DB_NAME` | No | `tgstream` | Database name |
| `DB_BRIDGE_URL` | When `DB_MODE=bridge` | `""` | Deployed Cloudflare Worker URL (e.g. `https://tgstream-db-bridge.<subdomain>.workers.dev`) |
| `DB_BRIDGE_TOKEN` | When `DB_MODE=bridge` | `""` | Required bearer secret shared between `.env` and the Cloudflare Worker |
| `DB_SQLITE_PATH` | No | `""` | Optional SQLite database path; defaults to `playlist/tgstream.db` |
| `MULTI_TOKEN1`..`15` | No | `""` | Additional bot tokens used as download workers |
| `CHANNELS` | No | `""` | Legacy comma-separated startup channel IDs; merged with channels saved from the admin player selector. |
| `CHANNELSLIST` | No | `""` | Comma-separated IDs available in the admin selector; this list alone does not register them for startup. Admin selections are saved for startup. |
| `CHANNELS_DICT` | No | `{}` | Optional JSON object mapping channel IDs to display names in the admin selector, e.g. `{"-1001234567890":"News"}`. |
| `OWNER_ID` | No | `0` | Owner Telegram numeric user ID |
| `AUTHORIZED_USERS` | No | `""` | Comma-separated Telegram user IDs allowed control access |
| `LOG_CHANNEL` | No | `0` | Target channel/chat ID for bootup notifications & remote alerts |
| `BIN_CHANNEL` | No | `0` | Optional bin channel ID |
| `PORT` | No | `8080` | Preferred web server port (`0.0.0.0`) |
| `HLS_VIDEO_MODE` | No | `auto` | Video codec mode: `auto`, `copy`, or `h264` |
| `IDLE_PAUSE_SEC` | No | `0` | Auto-pause FFmpeg & downloads after N seconds with no HLS viewers (`0` = disabled / 24/7) |
| `COMMAND_REACTIONS_ENABLED` | No | `true` | React randomly to registered bot commands |
| `BASE_URL` | No | Auto LAN IP | Optional public/custom base URL (overrides auto-detected LAN IP), for example `https://streams.example.com` |
| `WORKERS` | No | `6` | Pyrogram worker count per client |
| `SLEEP_THRESHOLD` | No | `30` | Automatic FloodWait sleep threshold (seconds) |
| `MAX_CONCURRENT_TRANSMISSIONS` | No | `10` | Max concurrent transmissions per client |
| `LOG_LEVEL` | No | `INFO` | Minimum log level. At `INFO`, warnings are hidden from the console but remain in `log.txt`; see logging levels below. |
| `USER_SESSION` | No | `""` | Optional Pyrogram user session string (also obtainable via Admin QR Login) |
| `ADMIN_USERNAME` | Yes for web console | — | Choose a unique web console username |
| `ADMIN_PASSWORD` | Yes for web console | — | Set a unique password of at least 12 characters |
| `ADMIN_SESSION_SECRET` | No | Random hex | Secret key for signing `/admin` session cookies |
| `ADMIN_COOKIE_SECURE` | No | `false` | Set `true` when HTTPS terminates in front of the app |

### Logging Levels

`LOG_LEVEL` sets the minimum level for both handlers. At `INFO`, warning records are filtered from the console but are still written to `log.txt`. Change it in `.env` and restart the application for the new level to take effect.

| Value | Logs shown |
|---|---|
| `DEBUG` | Debug, info, warning, error, and critical |
| `INFO` *(default)* | Info and above in `log.txt`; warnings are hidden from the console |
| `WARNING` | Warning, error, and critical |
| `ERROR` | Error and critical |
| `CRITICAL` | Critical only |

### 🎥 `HLS_VIDEO_MODE` Options

| Value | Behavior | CPU Usage | Browser Support | External Players (VLC / MPV) |
|---|---|---|---|---|
| `auto` *(default)* | Probes each video with `ffprobe`: uses `-c:v copy` for H.264 8-bit (`yuv420p`), and transcodes HEVC/x265, 10-bit, AV1, or VP9 to H.264 `yuv420p` | Low on H.264, Medium on HEVC/10-bit | ✅ Full | ✅ Full |
| `copy` | Always passes `-c:v copy` without transcoding video | Very Low (~0% video CPU) | ⚠️ H.264 only (HEVC/10-bit fails) | ✅ Full |
| `h264` | Always transcodes every video to H.264 `yuv420p` (`libx264 veryfast`) | Medium–High | ✅ Full | ✅ Full |

> [!TIP]
> Same-network devices (phones, smart TVs, VLC, IPTV players) can open `http://<LAN_IP>:<PORT>/` in a browser or play `http://<LAN_IP>:<PORT>/hls/<channel_id>/index.m3u8` directly when `0.0.0.0` is reachable through your local firewall. Set `BASE_URL` to a reachable HTTPS/domain URL when sharing public or reverse-proxy URLs; it overrides the auto-detected LAN URL. Do not include a trailing `/`.

---

## 🤖 Telegram Bot Commands

Commands are split between the **Main Bot** and **Helper Bot** and registered automatically at startup via `register_bot_commands()`.

### Main Bot (Playback & Playlists)

| Command | Alias | Access | Description |
|---|---|---|---|
| `/start` | — | Private | Role-based overview (`Owner` / `Authorized` / `Guest`; `/admin` links shown to Owner only) |
| `/help` | — | Private | Role-aware command reference |
| `/panel` | `/p` | Authorized | Playlist Manager panel (Start, Stop, Pause, Resume, Scan, Restart, Clear) |
| `/status` | `/s` | Authorized | Live stream monitor with 3s auto-refresh & ETA |
| `/control` | `/c` | Authorized | Remote playback dashboard with live eligible counts and no-op feedback for bulk actions, quick seek (`-30s` / `+30s` / `Seek…`), & interactive Jump To picker (cover preview, start-at presets, range drill-down, `#track` / `p <page>`) |
| `/streams` | `/hls` | Authorized | Local & LAN HLS `.m3u8` URLs and `/` Web UI links |
| `/pause` | — | Authorized | Pause stream (`/pause [channel_id]`) |
| `/resume` | — | Authorized | Resume stream (`/resume [channel_id]`) |
| `/next` | — | Authorized | Skip to next video (`/next [channel_id]`) |
| `/prev` | — | Authorized | Jump to previous video (`/prev [channel_id]`) |
| `/skip` | — | Authorized | Skip current video (`/skip [channel_id]`) |
| `/jump` | — | Authorized | Jump to message ID or post link (`/jump [channel_id] <msg_id\|t.me/c/...>`, or `/jump` for channel picker) |
| `/queuenext` | `/qnext` | Authorized | Queue a track to play next (`/queuenext [channel_id] <msg_id\|t.me/c/...>`, or `/queuenext` for channel picker) |
| `/seek` | — | Authorized | Seek active track (`/seek [channel_id] <05:30 \| 1:10:00 \| 1:2:3 \| 90s \| 2m \| 1.5h \| +30s \| -30s \| 50%>`, or `/seek` for channel picker) |
| `/schedule` | — | Authorized | Manage channel daily schedules (`/schedule [channel_id] <on\|off\|clear\|HH:MM-HH:MM>` — includes `/control` `⏰ Schedule` sub-panel with live countdown & 60s add-slot timer) |
| `/addchannel` | — | Owner | Dynamically add, check & start a channel (`/addchannel <channel_id\|t.me/c/...>`) |
| `/removechannel` | — | Owner | Stop & remove a persisted channel (`/removechannel [channel_id\|t.me/c/...]` — shows channel list when omitted) |
| `/restart` | — | Owner | Confirmed full-process application restart with `.restartmessage` status update on recovery |
| `/check` | — | Authorized | Check if Main, Helper & Worker bots are present in channel(s) (`/check [channel_id]`) |

### Helper Bot (Workers, Diagnostics & Logs)

| Command | Access | Description |
|---|---|---|
| `/start` | Private | Role-based Helper overview (`/admin` links shown to Owner only) |
| `/help` | Private | Role-aware diagnostics & utility command list |
| `/load` | Owner | Worker client load & DC dashboard with 3s auto-refresh |
| `/speed` | Owner | Benchmark worker download speeds (`/speed <cid> <msg_id>` or `/speed https://t.me/c/<id>/<msg_id>`) |
| `/log` | Owner | Paginated RichText log viewer with `Errors Only`, 3s live auto-refresh, and `Send File` (`log.txt`) |
| `/restart` | Owner | Confirmed full-process application restart with `.restartmessage` status update on recovery |
| `/check` | Owner | Verify Main, Helper & Worker membership across channels (`/check [channel_id]`) |
| `/cmd` | Owner | Run a shell command on the bot host |
| `/eval` | Owner | Run Python expressions/statements with a chat-persistent namespace; reply with a `.py` or `.txt` file (up to 256 KB) to execute it |
| `/aexec` | Owner | Run Python with top-level `await`; also accepts replied `.py` or `.txt` code files |
| `/clear` | Owner | Clear the chat's saved Python namespace; does not undo runtime changes |
| `/ask` | Authorized | Interactive name prompt utility |
| `/upload` | Authorized | Interactive document upload utility |
| `/confirm` | Authorized | Interactive confirmation dialog utility |

### Worker Bots (`MULTI_TOKEN1`..`15`)

| Command | Access | Description |
| :--- | :--- | :--- |
| `/start` | Public | Role-based worker overview (`Owner` / `Authorized` / `Guest`) with command reaction & quick links |

---

## 💾 Storage Backends & Cloudflare Worker Bridge

TGStream persists playlists and channel state via [storage.py](tgstream/helpers/storage.py) using one of four `DB_MODE` options:

| Mode | Best For | Requirements |
|---|---|---|
| `json` *(default)* | Local PC / quick start | None (writes `playlist/*.json`) |
| `sqlite` | Single-server / Termux (ACID local DB) | None (writes `playlist/tgstream.db`, optional `DB_SQLITE_PATH`) |
| `mongodb` | VPS / Docker / PC | `DB_URI` (`pymongo` is included in `requirements.txt`) |
| `bridge` | **Termux (Android)** / restricted networks | Deployed `cf-worker/` + `DB_BRIDGE_URL` + `DB_BRIDGE_TOKEN` |

### Setting Up `DB_MODE=bridge` (Cloudflare Worker → MongoDB Atlas)

1. **MongoDB Atlas:**
   - Allow `0.0.0.0/0` in **Security → Network Access** (Cloudflare Workers use dynamic edge IPs).
   - In **Connect → Drivers → Node.js**, enable **Legacy URI String** (non-SRV `mongodb://...` with `:27017` shard hostnames).
2. **Deploy the Worker (`cf-worker/`):**

   [![Deploy to Cloudflare Workers](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/Arctixgh/TGStream/tree/main/cf-worker)

   Click the button above for one-click Cloudflare Dashboard deployment and enter `MONGODB_URI` and `DB_BRIDGE_TOKEN` in the setup popup, **or** deploy via CLI:

   ```bash
   cd cf-worker
   npm install
   npx wrangler login
   npx wrangler secret put MONGODB_URI      # Paste your non-SRV mongodb://... string
   npx wrangler secret put DB_BRIDGE_TOKEN  # Any strong random secret token
   npx wrangler deploy
   ```
   Verify with:
   ```bash
   curl -H "Authorization: Bearer <DB_BRIDGE_TOKEN>" \
     "https://tgstream-db-bridge.<your-subdomain>.workers.dev/health?deep=1&db=tgstream"
   ```
3. **Configure TGStream (`.env`):**
   ```env
   DB_MODE=bridge
   DB_BRIDGE_URL=https://tgstream-db-bridge.<your-subdomain>.workers.dev
   DB_BRIDGE_TOKEN=<your-secret-token>
   DB_NAME=tgstream
   ```
4. **Automatic Safe Migration:** On startup with `DB_MODE=bridge` or `mongodb`, `migrate_json_to_storage()` checks MongoDB and only uploads local `playlist/*.json` files that do **not** exist in MongoDB yet—existing remote playlists are never overwritten.
5. **Offline Write Queue & Background Auto-Sync:** If the Cloudflare Worker or MongoDB is temporarily unreachable, `BridgeStorage` persists failed `save_playlist`, `delete_playlist`, and `save_channels` operations to `playlist/bridge_queue.db` (SQLite WAL, coalesced per document with monotonic versions) without blocking playback, serves pending local state on reads, and automatically resumes syncing in the background on recovery or app restart.

---

## 🌐 Versioned API & Admin Console

The web server is a FastAPI application. `/api/v1` is the canonical, OpenAPI-documented JSON API; `/docs` and `/openapi.json` describe its available routes. Existing `/api/*` URLs remain as backwards-compatible aliases but are omitted from the schema. The web UI uses same-origin `/api/v1` endpoints.

### Public Routes

| Endpoint | Description |
|---|---|
| `GET /` | Mobile-responsive Live Broadcast Console (`hls.js` player, search, status filters including Scheduled, `Ends` countdown, collapsible mobile LAN sharing) |
| `GET /hls` | Compatibility alias serving the same Live Broadcast Console |
| `GET /api/v1` | API version and resource discovery |
| `GET /api/v1/health` | Liveness and aggregate client/playlist counts |
| `GET /api/v1/streams` | Live channel state, track progress, `Ends` ETA, throughput, and base URLs |
| `GET /playlist.m3u` | IPTV M3U playlist with `url-tvg` EPG auto-discovery, `tvg-id`, `tvg-chno`, and `tvg-logo` (excludes `idle`, `paused`, and off-hours scheduled channels, except scheduled channels sleeping due to idle pause) |
| `GET /epg.xml` | Standard XMLTV EPG (Now Playing + upcoming queue with auto-cached track metadata); gzipped alias at `/epg.xml.gz` |
| `GET /api/v1/channel/{cid}/logo` | Cached Telegram channel logo JPEG (`404` when unavailable) |
| `GET /hls/{cid}/{file_name}` | Live `.m3u8` playlist and `.ts` media segments |
| `GET /health` | Backwards-compatible liveness alias |
| `GET /status` | Backwards-compatible diagnostic alias; requires an admin session |
| `GET /assets/{file_path}` | Grouped frontend stylesheets (`styles/`), scripts (`scripts/`), and brand image assets |

The web UI loads Font Awesome Free 6.7.2 from jsDelivr for decorative icons, so browsers need internet access to display those icons.

### Authenticated Admin Console (`/admin`)

- `GET /admin` serves the login page when unauthenticated and the 5-tab control console once signed in (`ADMIN_USERNAME` / `ADMIN_PASSWORD`), protected by signed session cookies and login rate limiting (`5` attempts in `300s`, followed by a `300s` lockout). Sessions expire after 8 hours, use `SameSite=Lax`, and are marked `Secure` when `ADMIN_COOKIE_SECURE=true` behind HTTPS. The web server refuses to start with the default `admin/admin` credential pair or a password shorter than 12 characters.
- Every `/api/v1/admin/*` route except login and logout requires a valid admin session (`401 Unauthorized` otherwise). The diagnostic `/status` compatibility route is also protected:
  - **Session & Overview**: `POST /api/v1/admin/login`, `POST /api/v1/admin/logout`, `GET /api/v1/admin/overview`, and `GET /api/v1/admin/status`.
  - **Channels & Playback**: Start/Stop All, add & start one or more comma-separated channel IDs in the web console (`/api/v1/admin/channels/add`), channel logo avatars, live-channel count badge in the navigation bar (hidden when zero channels are live), collapsed-by-default **Now Playing & Breakdown** card with current video cover preview, per-channel Start, Stop, Pause, Resume, Skip, Prev, Next, Restart, Hard Reset, clear no-op Pause feedback that preserves schedules, live clickable timeline seek bar & quick seek controls (`-30s`, `+30s`, `+2m`, `mm:ss` / `%`), schedule-aware status badges (**Schedule** while scheduled playback is active and **Schedule Paused** while it is paused), and an interactive **Jump Browser** (48 tracks/page, clickable `📄 X/Y` range cards, `#track`/Msg ID search, cover & metadata preview including generated 5-second covers and probed metadata for document videos, optional **Start At** timestamp with a one-click **⏱ Current** live position button, and centered seek frame preview).
  - **Playlists**: Select channels using the visual picker with channel names, IDs, avatars, and selected-state styling; Start, Stop, Pause, Resume, Scan Now, Restart, Clear, channel logo header, manual Refresh + 3s Auto-Refresh toggle, browse/search track IDs, jump-to-play, or delete single track IDs.
  - **Workers & Access Matrix**: Live worker load/DC table, including active preview transfers, and per-channel bot membership check (`/api/v1/admin/channels/check_access`).
  - **Live Logs**: Tail/filter `log.txt` (`All` / `Errors Only`), 3s auto-refresh, and direct `log.txt` download (`/api/v1/admin/logs/download`).
  - **Interactive Channel & Worker Setup (`🛠 Setup`)**:
    - **On-Demand Shared User Session**: Never connects automatically on page open; connects only when triggered and shares a single Pyrogram user client across all open admin tabs.
    - **3 Login Modes**: **⚡ Connect `.env Session`**, **📱 Login via QR** (local pure-Python SVG QR code with DC migration, 2FA password prompt, and automatic `InputRichMessage` `USER_SESSION` delivery to Saved Messages), or **🔑 Custom String**.
    - **Target Channel Picker & Creator**: Browse Creator/Admin channels via paged raw `GetDialogs` results, use **Scan More Channels** to continue discovery, or create a new **Channel** / **Supergroup** (**Private** or **Public** with `@username`).
    - **Bot & Worker Promotion**: Select configured `.env` bots and/or paste custom bot tokens (`✅ Verify & Add Bot` live via Telegram `getMe`), customize Telegram admin privileges (`Stream Default`, `Post Only`, `Full Admin`, or granular flags), optionally deliver `MULTI_TOKEN<N>` `.env` snippets to Saved Messages, and register/start streaming immediately.

---

## 🧪 Running Tests

```powershell
.\myenv\Scripts\python.exe -m unittest discover -s tests -v
```

The live Telegram bot test is skipped unless `TEST_USER_SESSION` is set. It contacts the configured bots and exercises their commands and buttons, so set it only when you intend to run that integration test.

Includes unit & live integration tests covering HLS MPEG-TS PTS continuity, `IDLE_PAUSE_SEC` auto-pause & on-demand viewer wake-up, multi-slot channel scheduling & countdown timers, scheduled/live state classification, Admin and Telegram Pause no-op feedback, Admin Stop action routing, `/playlist.m3u` active-channel filtering, playlist persistence, storage backends (`json`, `sqlite` WAL roundtrip & JSON migration, `mongodb`, `bridge` keep-alive/retries/throttling/batch migration, SQLite offline write queue, background auto-sync, crash/restart recovery, duplicate coalescing, optimistic version guard, and start/stop/error/recovery alerts), ETA & progress seek (`-ss` input seeking, `parse_seek_spec`, seek-aligned `Size`), playback duration probing and fallback, RichText message enforcement, adaptive terminal logging & startup log truncation, remote alerts (including Next/Prev track & Stream Seeked file lookup & `tg://privatepost` deep links) & bootup delivery, worker speed benchmarks (with `t.me/c/...` post-link support), background worker webhook cleanup, and preview-transfer load accounting, `/check`, `/addchannel`, `/removechannel` channel-list picker, interactive Telegram Add/Remove Channel controls with 60s countdowns, no-arg channel pickers, & `/restart` full-process restart with `.restartmessage` recovery and 2-step randomized 4+4 Web Admin Panel verification, role-based `/start` (Main, Helper, & Worker bots with reactions) & `/help` views, `/panel` & Web channel logos, background `/control` & `/status` covers including generated 5-second document-video frames, document-video metadata, idle preview-streamer cleanup, multi-channel browser add and partial-failure handling, no-channel admin empty states, owner first-name links, live bulk-action counts and no-op alerts, Jump picker ranges (10k+ IDs) and expiry lock handling, `/seek` & seek callbacks, automatic `session/` folder creation, web/admin auth, seek/jump endpoints & JS syntax (`node --check`), QR SVG generation/login, and channel setup APIs.

---

## 📁 Project Structure

<details>
<summary>Click to expand directory tree</summary>

This representative tree highlights major components; it omits some implementation and test modules for readability.

```text
TgStream3.0Code/
├── cf-worker/                      # Cloudflare Worker HTTPS-to-MongoDB Atlas bridge (for Termux / DB_MODE=bridge)
│   ├── src/index.js                # Worker REST API (/health, /playlists, /state, /batch)
│   ├── package.json                # Worker dependencies (mongodb@^8.0.0, wrangler@^4.177.0)
│   ├── wrangler.toml               # compatibility_date = "2026-01-01" & nodejs_compat
│   └── README.md                   # Worker setup & deployment guide
├── tgstream/
│   ├── __init__.py                 # Version metadata, loop & controller init
│   ├── __main__.py                 # Log reset, startup banner, services & clean shutdown
│   ├── assets/
│   │   ├── helper_bot.jpg          # Helper bot profile image
│   │   ├── main_bot.jpg            # Main bot profile image
│   │   ├── tgstream-icon.png       # Browser favicon and application icon
│   │   ├── tgstream-wordmark.png   # Horizontal TGStream wordmark
│   │   └── worker_bot.jpg          # Worker bot profile image
│   ├── config.py                   # Environment loader, HLS_VIDEO_MODE & Admin config
│   ├── content.py                  # Central UI labels, titles, footers, alerts & reusable text
│   ├── logger.py                   # ConsoleAdaptiveFormatter + log.txt truncation/rotation
│   ├── handlers/
│   │   ├── ask.py                  # /ask, /upload, /confirm handlers
│   │   ├── load.py                 # /load worker load dashboard
│   │   ├── playlist.py             # /panel playlist manager UI
│   │   ├── speed.py                # /speed worker download benchmark
│   │   ├── start.py                # Role-based /start & /help views (Owner / Authorized / Guest)
│   │   ├── status.py               # /status, /control, Jump picker & ranges, /streams & callbacks
│   │   ├── status_formatters.py    # Duration, ETA, size & progress formatters
│   │   ├── jump_picker.py          # Interactive Jump To picker, ranges & track preview
│   │   ├── seek_handlers.py        # /seek, /seekpreview & interactive seek prompts
│   │   ├── log_viewer.py           # /log viewer & live refresh callbacks
│   │   ├── restart.py              # /restart confirmation & full-process restart handler
│   │   └── channel_check.py        # /addchannel, /removechannel & /check inspector
│   ├── helpers/
│   │   ├── admin_web.py            # Session-authenticated /admin API, Jump preview/thumb, auth rate limit & setup routes
│   │   ├── alerts.py               # Cooldown-deduplicated RichText alerts to LOG_CHANNEL
│   │   ├── bootup.py               # Startup notification builder (Main/Helper/Workers/Access → LOG_CHANNEL)
│   │   ├── byteStreamer.py         # Multi-worker in-memory Telegram chunk streamer
│   │   ├── channel_setup.py        # Shared user session, QR login, channel create & bot promoter
│   │   ├── client_speed.py         # Worker speed benchmarking helper
│   │   ├── command_handlers.py     # Bot handler registration & slash menus
│   │   ├── hls_cleaner.py          # FFmpeg segmenter, ffprobe video mode & bounded staging queue
│   │   ├── hls_session.py          # Sliding-window m3u8 publisher, PTS continuity & cleanup
│   │   ├── playlist_manager.py     # Channel scanner, alerts & playlist/channels JSON persistence
│   │   ├── playlist_player.py      # Always-loop track cursor & navigation
│   │   ├── restart.py              # .restartmessage persistence, process relaunch & startup verification
│   │   ├── bridge_queue.py         # Persistent SQLite WAL write queue & version coalescing for BridgeStorage
│   │   ├── storage.py              # Unified persistence layer (JsonStorage, SqliteStorage, MongoStorage, BridgeStorage)
│   │   ├── stream_controller.py    # Pre-buffering, job lifecycle, ETA & channel controls
│   │   ├── tgstream_client.py      # Main, Helper, worker pool & channel membership checker
│   │   └── web_server.py           # FastAPI server, root `/` & `/hls` UI, LAN/public URLs & segments
│   ├── utils/
│   │   ├── button.py               # Smart ButtonStyle inference wrapper
│   │   ├── button_build.py         # ButtonBuilder (url_button, user_button, data_button)
│   │   ├── filter_code.py          # Owner & authorized user filters
│   │   ├── pro.py                  # Task decorators, SetInterval & file ID helpers
│   │   ├── qr_svg.py               # Pure-Python ISO/IEC 18004 QR SVG generator
│   │   └── rich_styles.py          # InputRichMessage, RichButton & Saved Messages helpers
│   └── web/
│       ├── __init__.py             # Template @include composer & asset mtime versioner
│       ├── admin_console.html      # 5-tab /admin Studio shell
│       ├── admin_login.html        # /admin Broadcast Command Gate login screen
│       ├── hls.html                # Root `/` Live Broadcast Hub shell
│       ├── manifest.json           # PWA web app manifest
│       ├── sw.js                   # Web app service worker (network-first app shell/assets)
│       ├── partials/               # Modular HTML partials (head_theme_boot, hls/, admin/)
│       ├── scripts/                # Modular JS (common.js, hls.js, admin/{core,channels,playlists,workers_logs,setup}.js)
│       └── styles/                 # Modular CSS (theme.css, studio.css, hls.css, login.css, admin.css)
├── tests/
│   ├── test_alerts.py
│   ├── test_channel_setup.py
│   ├── test_check_cmd.py
│   ├── test_hls_pts.py
│   ├── test_jump_10k.py
│   ├── test_jump_picker.py
│   ├── test_live_bots.py
│   ├── test_logger.py
│   ├── test_playback_eta.py
│   ├── test_playlist.py
│   ├── test_restart.py
│   ├── test_rich_styles.py
│   ├── test_speed_test.py
│   ├── test_start_roles.py
│   └── test_web_and_admin.py
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment template
└── README.md
```

</details>

---

## 💾 Storage Footprint

- **Runtime Buffer Footprint**: Each active channel retains ~29–31 `.ts` segments (`2s` each) across the live window (`10 + 3` grace) and pre-buffer staging (`max_buffered_segments = 8` for active + next video), which clears automatically as segments rotate and upon `stop()`.
- **Log Cap**: `log.txt` resets on each startup and rolls over at `5 MB` (`backupCount=1`).

---

## 📄 License

Licensed under the **MIT License** — Copyright 2027, **Arctix Inc.**
