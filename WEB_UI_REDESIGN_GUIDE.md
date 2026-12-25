# 🎨 TG Stream Web UI/UX Redesign Guide (AI Handoff Specification)

Use this document when changing TG Stream's web UI without breaking its versioned API, theme switching, mobile layouts, or automated tests.

---

## 1. Web Files & Architecture

Frontend templates, partials, styles, and scripts live in `tgstream/web/`; shared image assets live in `tgstream/assets/`. FastAPI loads these via `tgstream/web/__init__.py` (`load_template()` with `<!-- @include partials/... -->` composition + `get_asset_version()`) and serves assets via `GET /assets/{file_path:path}`:

| Path | Route(s) | Purpose |
|---|---|---|
| `tgstream/web/styles/theme.css` | `GET /assets/styles/theme.css` | Shared theme tokens, `[hidden]` guard, base controls, status badges, progress bars, modal, toast, and 55-theme picker styles |
| `tgstream/web/styles/studio.css` | `GET /assets/styles/studio.css` | Optional studio overrides |
| `tgstream/web/styles/hls.css` | `GET /assets/styles/hls.css` | Live Broadcast Hub layout, 16:9 theater player, equal-height channel cards, and mobile responsive rules |
| `tgstream/web/styles/login.css` | `GET /assets/styles/login.css` | Admin Gate asymmetric login console styles |
| `tgstream/web/styles/admin.css` | `GET /assets/styles/admin.css` | Admin Studio shell (desktop rail, tablet icon rail, mobile bottom tab bar), 5 workspace tabs, scrubber, and modals |
| `tgstream/web/scripts/common.js` | `GET /assets/scripts/common.js` | All 55 theme definitions (`THEMES`), instant boot-flash prevention (`tgstream_theme_boot`), theme picker popover, formatting helpers (`fmtBytes`, `fmtDuration`, `fmtEndsText`), toast, and HTTP-safe clipboard copy (`window.TgUI`) |
| `tgstream/web/scripts/hls.js` | `GET /assets/scripts/hls.js` | Live Broadcast Hub logic (`hls.js` player, audio track selector, PiP, live edge snap, filters, PWA install) |
| `tgstream/web/scripts/admin/*.js` | `GET /assets/scripts/admin/*.js` | Modular Admin Studio scripts: `core.js`, `channels.js`, `playlists.js`, `workers_logs.js`, `setup.js` |
| `tgstream/web/partials/` | *(composed server-side)* | Reusable HTML partials: `head_theme_boot.html`, `partials/hls/*`, and `partials/admin/*` |
| `tgstream/web/hls.html` | `GET /`, `GET /hls` | Public **Live Broadcast Hub** shell |
| `tgstream/web/admin_login.html` | `GET /admin` *(unauthenticated)* | Admin Gate login screen (`/api/v1/admin/login`) |
| `tgstream/web/admin_console.html` | `GET /admin` *(authenticated)* | 5-tab **Admin Studio** shell (`Channels`, `Playlists`, `Workers`, `Logs`, `Setup`) |
| `tgstream/web/manifest.json` & `sw.js` | `GET /manifest.json`, `GET /sw.js` | PWA manifest and network-first service worker (`tgstream-v2`) |
| `tgstream/assets/tgstream-icon.png` | `GET /assets/tgstream-icon.png` | Browser favicon and application icon |
| `tgstream/assets/tgstream-wordmark.png` | `GET /assets/tgstream-wordmark.png` | Horizontal TGStream wordmark |
| `tgstream/assets/main_bot.jpg` | `GET /assets/main_bot.jpg` | Default main bot profile photo |
| `tgstream/assets/helper_bot.jpg` | `GET /assets/helper_bot.jpg` | Default helper bot profile photo |
| `tgstream/assets/worker_bot.jpg` | `GET /assets/worker_bot.jpg` | Default worker profile photo |

> **Important Cache Behavior**: `load_template()` uses `@lru_cache(maxsize=16)` in Python, so restart the server after editing HTML templates or partials. `get_asset_version()` computes a cache-busting query string (`?v=__ASSET_VER__`) across all `.css`, `.js`, `.html`, and shared brand image assets.

---

## 2. Server-Injected Template Placeholders

The Python backend injects these exact placeholders via `.replace(...)` before serving HTML. **Every placeholder present in a template is replaced by the backend, and tests verify no `__UPPER_CASE__` placeholder remains in rendered output**:

### `hls.html` (`web_server.py`)
- `__APP_TITLE__` — App title (e.g. `TG Stream`)
- `__APP_VERSION__` — Version string (e.g. `v6.0.0`)
- `__ASSET_VER__` — Cache-busting asset version string
- `__ADMIN_TG_LINK__` — Optional `<a class="btn btn-sm" href="tg://openmessage?user_id=...">👤 ...</a>` (or empty string if `OWNER_ID` is unset)

### `admin_login.html` (`admin_web.py`)
- `__APP_TITLE__`, `__APP_VERSION__`, `__ASSET_VER__`
- `__OWNER_LOGIN_LINK__` — Optional Telegram owner contact link (or empty string)

### `admin_console.html` (`admin_web.py`)
- `__APP_TITLE__`, `__APP_VERSION__`, `__ASSET_VER__`
- `__ADMIN_USER__` — Logged-in admin username (`Telegram.ADMIN_USERNAME`)
- `__OWNER_CONSOLE_BTN__` — Optional owner Telegram button in topbar (or empty string)

---

## 3. Visual System & 55-Theme Support

The interface uses the TGStream logo palette of graphite, amber, and cyan, native system fonts, and no runtime Tailwind or web-font CDN dependency. `tgstream_brand` is the default; all other theme presets remain selectable.

### Zero-Flash Boot Script
Keep the tiny inline `<script>` in `<head>` (reading `localStorage.getItem("tgstream_theme_boot")`) before stylesheets load so switching pages never flashes the wrong theme.

### Required CSS Custom Properties (`theme.css` + `common.js`)
`common.js` dynamically writes theme colors onto `document.documentElement.style` for all **55 themes** (18 Dark/AMOLED, 22 Deep/Soft Dark, 15 Light/Soft Light; default `tgstream_brand`). Your CSS **must** consume these variables instead of hardcoded colors:
- **Backgrounds & Surfaces**: `--bg`, `--bg-2`, `--surface`, `--surface-solid`, `--surface-glass`, `--surface-2`, `--surface-3`, `--surface-subtle`, `--topbar-bg`, `--backdrop-bg`, `--media-bg`
- **Text**: `--text`, `--text-soft`, `--muted`, `--dim`, `--on-accent`
- **Accents & Status**: `--emerald` (primary accent), `--cyan` (secondary accent), `--amber` (warning/paused), `--rose` (danger/error), `--accent-grad`, `--accent-grad-h`, `--accent-grad-v`, `--accent-soft`, `--accent-soft-2`, `--accent-border`, `--accent-glow`, `--focus-ring`, `--success`, `--success-bg`, `--success-text`, `--danger-text`
- **Borders & Shadows**: `--border`, `--border-subtle`, `--border-hi`, `--shadow`

### `window.TgUI` API (`common.js`)
Exposed globally on `window.TgUI`:
- `THEMES` — Map of all 55 theme objects (`tgstream_brand`, `classic_dark`, `amoled_midnight`, `minimal_white`, etc.)
- `initTheme(btnId)`, `toggleTheme(btnId)`, `selectTheme(id)`, `applyTheme(id)`, `filterThemes(query)`
- `esc(str)`, `fmtBytes(bytes)`, `fmtDuration(sec)`, `fmtEndsText(playback, isPaused, isRunning)`
- `showToast(message)` (expects `<div id="toast" class="toast"></div>`)
- `selectAllInput(inputEl)`, `copyText(text, { btn, label, onFallback })`

---

## 4. Complete Backend API Contract

The FastAPI application publishes `/api/v1` as its canonical JSON API. `GET /api/v1` provides discovery metadata, and `/docs` plus `/openapi.json` describe the versioned routes. Existing `/api/*` paths remain backwards-compatible aliases and are excluded from the schema.

### Public Endpoints (`web_server.py`)
| Method & Path | Purpose | Key Response Fields |
|---|---|---|
| `GET /api/v1/health` | Liveness status and aggregate counts | `status`, `clients`, `playlists` |
| `GET /api/v1/streams` | Polled every `3s` by `hls.html` | `title`, `version`, `local_base`, `network_base`, `workers`, `total_load`, `channels[]` (`cid`, `channel_name`, `logo_url`, `state`, `hls_url`, `hls_ready`, `file_name`, `track_index`, `playlist_size`, `progress`, `bytes_sent`, `file_size`, `speed_bps`, `client_index`, `duration_sec`, `elapsed_sec`, `remaining_sec`, `ends_at_ts`) |
| `GET /api/v1/channel/{cid}/logo` | Channel avatar JPEG (`404` if none) | Image bytes (`image/jpeg`) |
| `GET /hls/{cid}/index.m3u8` | Live HLS playlist for `hls.js` / VLC / MPV | `application/vnd.apple.mpegurl` |

### Admin Auth & Overview (`admin_web.py`)
All `/api/v1/admin/*` routes except login and logout require a valid signed admin session (`401` JSON response), declared as cookie authentication in OpenAPI. Sessions use the `tgstream_admin` cookie, `SameSite=Lax`, and expire after eight hours. Set `ADMIN_COOKIE_SECURE=true` behind HTTPS. Login is rate-limited to five failed attempts in five minutes, followed by a five-minute lockout; the web server rejects the default `admin/admin` pair and passwords shorter than 12 characters.

| Method & Path | Payload / Query | Purpose |
|---|---|---|
| `POST /api/v1/admin/login` | `{ username, password }` | Sets session cookie (`429` + `Retry-After` on rate limit) |
| `POST /api/v1/admin/logout` | — | Clears session cookie |
| `GET /api/v1/admin/overview` | — | Returns `{ system, workers[], channels[] }` (polled every `3s`) |
| `GET /api/v1/admin/status` | — | Internal client/DC and playlist diagnostics |

### Channel & Playback Controls (`admin_web.py`)
| Method & Path | Payload / Query | Purpose |
|---|---|---|
| `POST /api/v1/admin/channels/add` | `{ cid, start_now: true }` | Add & start a channel |
| `DELETE /api/v1/admin/channel/{cid}` | — | Stop & remove channel persistently |
| `POST /api/v1/admin/streams/{action}` | `action` in `start_all`, `stop_all`, `pause_all`, `resume_all`, `restart_all` | Global stream actions |
| `POST /api/v1/admin/channel/{cid}/stream/{action}` | `action` in `start`, `stop`, `pause`, `resume`, `next`, `prev`, `skip`, `restart`, `reset` | Per-channel stream actions |
| `POST /api/v1/admin/channel/{cid}/jump` | `{ msg_id, start_at?, position?, duration_sec? }` | Jump to `msg_id`, optionally starting at `mm:ss`, `90s`, or `50%` |
| `POST /api/v1/admin/channel/{cid}/seek` | `{ position?, seconds?, delta? }` | Seek active track (`05:30`, `+30s`, `-30s`, `50%`) |
| `POST /api/v1/admin/channel_access/refresh` | — | Re-check Main, Helper & Worker bot membership |

### Playlists, Jump Browser & Cover Previews (`admin_web.py`)
| Method & Path | Payload / Query | Purpose |
|---|---|---|
| `POST /api/v1/admin/channel/{cid}/playlist/{action}` | `action` in `start`, `stop`, `pause`, `resume`, `scan`, `restart`, `clear` | Playlist scanner controls |
| `GET /api/v1/admin/channel/{cid}/playlist/items` | `?offset=0&limit=60&q=` (`q` supports Msg ID or `#track`) | Returns `{ cid, channel_name, current_index, total, full_total, offset, ranges[], items[] }` |
| `DELETE /api/v1/admin/channel/{cid}/playlist/{msg_id}` | — | Remove single track from playlist |
| `GET /api/v1/admin/channel/{cid}/message/{msg_id}/preview` | — | Metadata + `has_thumb`, `thumb_url`, `duration`, `file_size`, `resolution`, `mime_type`, `caption`, `in_playlist` |
| `GET /api/v1/admin/channel/{cid}/message/{msg_id}/thumb` | — | In-memory video cover / thumbnail JPEG (`404` if none) |

### Logs & Interactive Channel/Worker Setup (`admin_web.py`)
| Method & Path | Payload / Query | Purpose |
|---|---|---|
| `GET /api/v1/admin/logs` | `?mode=all\|err&page=0&per_page=50` | Paginated `log.txt` tail + error/warning counts |
| `GET /api/v1/admin/logs/download` | — | Download `log.txt` |
| `GET /api/v1/admin/channel_setup/state` | — | Returns user session status, `.env` session availability, QR login state, and configured worker bots |
| `POST /api/v1/admin/user_session/connect` | `{ session_string, use_env }` | Connect user session on demand |
| `POST /api/v1/admin/user_session/disconnect` | — | Disconnect shared user session |
| `POST /api/v1/admin/user_session/qr/start` | — | Start QR login (`qr_id`, `svg`, `expires_in`) |
| `GET /api/v1/admin/user_session/qr/poll` | `?qr_id=...` | Poll QR status (`waiting`, `need_password`, `authorized`, `expired`) |
| `POST /api/v1/admin/user_session/qr/password` | `{ qr_id, password }` | Submit Telegram 2FA password |
| `POST /api/v1/admin/user_session/qr/cancel` | — | Cancel active QR login |
| `GET /api/v1/admin/user_session/channels` | — | List creator/admin channels (`GetDialogs`) |
| `POST /api/v1/admin/user_session/create_channel` | `{ title, description, channel_type, visibility, username }` | Create Channel or Supergroup |
| `POST /api/v1/admin/user_session/resolve_bots` | `{ tokens: [...] }` | Validate custom bot tokens via Telegram `getMe` |
| `POST /api/v1/admin/user_session/add_workers` | `{ chat_id, selected_bots, custom_tokens, privileges, register_in_stream, notify_user }` | Promote bots as channel admins & optionally start stream |

---

## 5. UX Invariants & Automated Test Requirements

Any redesign **must preserve** these behaviors and identifiers checked by `tests/test_web_and_admin.py`:

1. **Valid JavaScript**: Every `.js` module in `tgstream/web/scripts/` (and any inline `<script>` block) must pass `node --check`.
2. **Required Markers in `hls.html` / `hls.js`**: Must include `"Live Broadcast Hub"` and `chLogoCache`.
3. **Required Markers in `common.js`**: Must keep all 55 theme keys in `THEMES`.
4. **Required Markers in `admin_console.html` / `partials/admin/` / `scripts/admin/`**:
   - `"Admin Studio"`, `channels-grid`, `ch-breakdown`, `syncChannelCover`, `syncChannelAvatar`
   - `pl-avatar`, `pl-auto-btn`, `pl-stats-grid`, `pl-track-card`, `pl-ranges-panel`, `jumpToCurrentPlaylistPage`
   - `seekTo`, `seekDelta`, `startSeekDrag`, `toggleSeekConfirm`, `SEEK_COOLDOWN_MS`, `seek-thumb`, `jm-start-at`
5. **UX Safeguards to Preserve**:
   - **3-second auto-refresh** must NOT steal focus while typing in an `<input>` or reset open/collapsed `<details class="ch-breakdown">` states.
   - **Seek Bar**: Smooth pointer drag + floating timestamp bubble + 16:9 seek preview, optimistic UI hold after release, `15s` per-channel cooldown warning, `touch-action: none` on `.progress-track.seekable` for smooth mobile scrubbing, and **Seek Confirm ON/OFF** toggle (`localStorage`).
   - **HTTP Clipboard Fallback**: Copy buttons must use `TgUI.copyText(..., { onFallback })` so copying works on `http://<LAN_IP>` where `navigator.clipboard` is blocked.
   - **Mobile Responsiveness**: No horizontal page overflow (`overflow-x: hidden`), `16px` input font-size on mobile (`<= 640px`) to prevent iOS zoom, and all modals/drawers usable on `360px` viewports.

---

## 6. Verification Command

After any UI redesign, run:
```powershell
.\myenv\Scripts\python.exe -m compileall -q tgstream tests
.\myenv\Scripts\python.exe -m unittest discover -s tests -v
```
The full test suite must pass, including `test_templates_assets_and_js_syntax`, `test_auth_login_rate_limit_and_logout`, and `test_admin_browser_message_preview_and_in_memory_thumb`.

---

## 7. Ready-to-Use Prompt for Another AI

Copy and paste this prompt when asking another AI to redesign your Web UI:

> Redesign the TG Stream web UI (`tgstream/web/styles/*`, `tgstream/web/partials/*`, `tgstream/web/*.html`, and `tgstream/web/scripts/*`) into a **[describe desired style, e.g., sleek dark minimal broadcast studio / bento dashboard / neon cyberpunk console]** that looks great on both desktop and mobile (`360px+`).
>
> **Strict rules:**
> 1. Read `WEB_UI_REDESIGN_GUIDE.md` first and follow every API route, placeholder (`__APP_TITLE__`, `__APP_VERSION__`, `__ASSET_VER__`, etc.), CSS variable, `window.TgUI` helper, and test marker listed there.
> 2. Keep all 55 themes in `tgstream/web/scripts/common.js` working via CSS variables (no hardcoded hex backgrounds/text that break light or dark themes).
> 3. Preserve all features: `hls.js` player + audio track switcher + LAN banner, Admin login + 2FA QR setup wizard, Jump Browser with 10k+ range drill-down + cover preview + Start-At input, smooth draggable seek bar with `15s` cooldown + Seek Confirm toggle, Playlists Studio with range drawer + 3s auto-refresh, Workers matrix, and Live Logs.
> 4. Run `.\myenv\Scripts\python.exe -m unittest discover -s tests -v` after editing and ensure the full suite (including `node --check`) passes.
