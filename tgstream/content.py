"""Central user-facing text and reusable text templates."""

SEEK_ABSOLUTE_EXAMPLES = "`05:30`, `1:10:00`, `1:2:3`"
SEEK_DURATION_EXAMPLES = "`90`, `90s`, `2m`, `1.5h`"
SEEK_OFFSET_EXAMPLES = "`+30s`, `-30s`"
SEEK_PERCENTAGE_EXAMPLES = "`50%`"

SEEK_FORMAT_HINT = (
    f"Type an absolute time ({SEEK_ABSOLUTE_EXAMPLES}), "
    f"duration ({SEEK_DURATION_EXAMPLES}), "
    f"offset ({SEEK_OFFSET_EXAMPLES}), or percentage ({SEEK_PERCENTAGE_EXAMPLES})."
)
SEEK_START_FORMAT_HINT = (
    f"Tap ▶ Play It or type a start time "
    f"({SEEK_ABSOLUTE_EXAMPLES}, {SEEK_DURATION_EXAMPLES}"
)
SEEK_FORMAT_USAGE = (
    "<05:30 | 1:10:00 | 1:2:3 | 90 | 90s | 2m | 1.5h "
    "| +30s | -30s | 50%>"
)

LOG_CHANNEL_LABEL_TEMPLATE = "{name} ({cid})"
ALERT_SERVICE_SHUTTING_DOWN = "Service Shutting Down"
ALERT_CHANNEL_STREAM_PAUSED = "Channel Stream Paused"
ALERT_CHANNEL_STREAM_RESUMED = "Channel Stream Resumed"

# Common UI labels
UI_STATE_SCHEDULE = "Schedule"
UI_STATE_SCHEDULE_PAUSED = "Schedule Paused"
UI_STATE_SCHEDULED_OFF = "Scheduled off"
UI_CHANNEL_ID = "Channel ID"
UI_CHANNEL = "Channel"
UI_STATUS = "Status"
UI_CLIENT = "Client"
UI_PLAYLIST = "Playlist"
UI_TRACK = "Track"
UI_STARTED_AND_SAVED = "Started & Saved"
UI_STOPPED_AND_REMOVED = "Stopped & Removed"
UI_PLAYLIST_EMPTY = "Playlist empty"
UI_NO_CHANNELS = "No channels available."
UI_SELECT_CHANNEL = "Choose a channel below to manage playback:"
UI_STREAM_MONITOR = "Stream Monitor"
UI_MAIN_BOT_COMMANDS = "Main Bot Commands"
UI_HELPER_BOT_COMMANDS = "Helper Bot Commands"
UI_INVALID_USAGE = "Invalid Usage"
UI_INVALID_CHANNEL_ID = "Invalid Channel ID"
UI_CHANNEL_REMOVED = "Channel Removed"
UI_CHANNEL_NOT_FOUND = "Not Found"
UI_CHANNEL_ID_MUST_BE_NUMERIC = "Channel ID must be numeric."

# Shared footers
FOOTER_TG_STREAM_CONTROL = "TG Stream Control"
FOOTER_TG_STREAM_REMOTE = "TG Stream Remote"
FOOTER_WORKER_LOAD_MONITOR = "TG Stream • Worker Load Monitor"
FOOTER_LOG_UPDATED = "TG Stream • Updated {now}"
FOOTER_CHANNEL_CONTROL = "Channel {cid} • TG Stream Control"
FOOTER_CHANNEL_REMOTE = "Channel {cid} • TG Stream Remote"
FOOTER_CHANNEL_MSG_CONTROL = "Channel {cid} • Msg #{msg_id} • TG Stream Control"
FOOTER_CHANNEL_MSG_REMOTE = "Channel {cid} | Msg #{msg_id} | TG Stream Remote"
FOOTER_CHANNEL_TIMEOUT_REMOTE = "Channel {cid} | ⏱ {remaining}s | TG Stream Remote"
FOOTER_CHANNEL_PLAYLIST = "Channel {cid} • Playlist Manager"
FOOTER_EXPIRES_IN = "⏳ Expires in {remaining}s"
FOOTER_TIMEOUT = "⏳ Timeout: {remaining}s"
FOOTER_TOTAL_TIMEOUT = "⏳ Total timeout: {remaining}s"
FOOTER_SECONDS_REMAINING = "⏳ {remaining}s remaining..."
FOOTER_MONITORED_CHANNELS = "TG Stream • {count} channel(s) monitored"
FOOTER_NEVER_SHARE_SESSION = "TG Stream • Never share your USER_SESSION string"
FOOTER_ALL_SERVICES_READY = "✅ All services initialized and ready."
FOOTER_ALL_ACCESS_OK = "✅ All bots and workers have channel access."
FOOTER_ACCESS_ISSUES = "⚠️ Access issues detected. Add missing clients and re-check."
FOOTER_ALL_ACCESS_ISSUES = FOOTER_ACCESS_ISSUES
FOOTER_SAME_NETWORK = "Same-network users can open {url}/"
FOOTER_REMOTE_ALERT_TEMPLATE = "{title} {version} • Remote Alert"
FOOTER_OWNER_COMMANDS = "Owner commands: /load, /speed, /log, /check, /cmd, /eval, /aexec, /clear — or /help."
FOOTER_HELPER_MAIN_BOT = "Use the Main Bot for playback controls, or /help here."
FOOTER_USE_HELP = "Use /help to view available commands."
FOOTER_OWNER_PANEL_HELP = "Use /panel, /status, /control, /streams, /addchannel, or /help."
FOOTER_AUTHORIZED_PANEL_HELP = "Use /panel, /status, /control, /streams, or /help."
FOOTER_PUBLIC_HELP = "Use /help to see public commands."
FOOTER_GUEST_ACCESS = "Guest access • Public view"
FOOTER_OWNER_ACCESS = "Owner access • Full control enabled."
FOOTER_AUTHORIZED_ACCESS = "Authorized access • Playback & playlist commands."
FOOTER_OWNER_DIAGNOSTICS = "Owner access • Full diagnostics & utilities."
FOOTER_AUTHORIZED_UTILITIES = "Authorized access • Interactive utilities."
FOOTER_WORKER_OWNER = "This worker only handles background media transfers. Use the Main Bot for playback & controls."
FOOTER_WORKER_AUTHORIZED = "Use the Main Bot for playback & controls, or the Helper Bot for utilities."
FOOTER_WORKER_GUEST = "This worker does not accept commands. Please use the Main Bot instead."

# Service/log text
LOG_LIVE_HLS_STARTED = "Live HLS session started"
LOG_LIVE_HLS_STOPPING = "Stopping Live HLS session"
LOG_PLAYLIST_UPDATED = "Playlist updated"
LOG_SEGMENT_JOB_STARTED = "Segment job started"

# Bot Profile Configuration text
BOT_PROFILE = {
    # Bot naming convention
    "main_bot_name": "TGStream Main",
    "helper_bot_name": "TGStream Helper",
    "worker_bot_name_template": "TGStream Worker {worker_id}",
    
    # Bot bios/descriptions
    "main_bot_bio": "TGStream bot for managing and streaming Telegram content.",
    "main_bot_description": "TGStream bot for managing and streaming Telegram content.",
    "helper_bot_bio": "TGStream helper bot for media and streaming tasks.",
    "helper_bot_description": "TGStream helper bot for media and streaming tasks.",
    "worker_bot_bio": "TGStream worker bot for reliable media delivery.",
    "worker_bot_description": "TGStream worker bot for reliable media delivery.",
    
    # Log messages
    "starting": "Starting automatic bot profile configuration...",
    "complete": "Bot profile configuration complete | Main: name={main_name} photo={main_photo} | Helper: name={helper_name} photo={helper_photo} | Workers: {worker_count} total, {names_updated} names updated, {photos_updated} photos updated",
    "sync_complete": "Bot profile sync complete | bots={bot_count} updates={updates} errors={errors}",
    "main_success": "{role} bot @{username} profile configured successfully",
    "main_skipped": "{role} bot @{username} profile already correct, skipped",
    "worker_success": "Worker bot #{worker_id} @{username} profile configured successfully",
    "worker_skipped": "Worker bot #{worker_id} @{username} profile already correct, skipped",
    "name_already_correct": "Bot @{username} name already matches target; skipping",
    "telegram_no_confirm_name": "Telegram did not confirm name update for @{username}",
    "name_updated": "Updated bot @{username} name to: {target_name}",
    "name_update_failed": "Failed to update name for @{username}: {error}",
    "description_already_correct": "Bot @{username} description already matches target; skipping",
    "telegram_no_confirm_description": "Telegram did not confirm description update for @{username}",
    "description_updated": "Updated bot @{username} description",
    "description_update_failed": "Failed to update description for @{username}: {error}",
    "bio_already_correct": "Bot @{username} bio already matches target; skipping",
    "telegram_no_confirm_bio": "Telegram did not confirm bio update for @{username}",
    "bio_updated": "Updated bot @{username} bio",
    "bio_update_failed": "Failed to update bio for @{username}: {error}",
    "photo_already_exists": "Bot @{username} already has a profile photo",
    "photo_updated": "Updated bot @{username} profile photo from: {image_name}",
    "photo_update_failed": "Failed to update photo for @{username}: {error}",
    "get_profile_failed": "Failed to get current profile for @{username}: {error}",
    "no_workers": "No worker bots to configure",
    "client_unavailable": "Client not available",
    "bot_not_started": "Bot not started (no me attribute)",
    "fetch_profile_failed": "Failed to fetch current profile",
    "missing_assets": "Missing profile image assets: {missing_list}",
    "config_error": "{role} bot configuration error: {error}",
    "worker_config_error": "Worker #{worker_id} (@{username}) configuration error: {error}",
    "background_failed": "Background bot profile configuration failed",
    "alert_title": "Bot profile configuration failed",
}

# Alert titles
ALERT_TITLES = {
    "channel_added": "Channel Added",
    "channel_removed": "Channel Removed",
    "channel_name_changed": "Channel Name Changed",
    "channel_membership_lost": "Channel Membership Lost",
    "channel_access_missing": "Channel Access Missing",
    "membership_check_failed": "Channel Membership Check Failed",
    "unknown_channel_start": "Unknown Channel Start Requested",
    "hls_stop_failed": "HLS Stop Failed",
    "stream_started": "Channel Stream Started",
    "stream_stopped": "Channel Stream Stopped",
    "stream_stopped_after_current": "Stream Stopped After Track",
    "playback_mode_changed": "Playback Mode Changed",
    "audio_preference_changed": "Audio Preference Changed",
    "quarantine_cleared": "Quarantine List Cleared",
    "scheduled_action": "Scheduled Stream Action",
    "track_queued_next": "Track Queued Next",
    "track_queue_cleared": "Play Next Queue Cleared",
    "video_quality_changed": "Video Quality Changed",
    "schedule_updated": "Channel Schedule Updated",
    "stream_paused": ALERT_CHANNEL_STREAM_PAUSED,
    "stream_resumed": ALERT_CHANNEL_STREAM_RESUMED,
    "stream_restarted": "Channel Restarted",
    "app_restart_initiated": "Application Restart Initiated",
    "app_restarted": "Application Restarted",
    "stream_hard_reset": "Channel Hard Reset",
    "stream_skipped": "Stream Skipped",
    "next_track": "Next Track",
    "previous_track": "Previous Track",
    "manual_track_jump": "Manual Track Jump",
    "seek_preview_failed": "Seek Preview Failed",
    "seek_preview_timeout": "Seek Preview Timed Out",
    "prebuffer_failed": "Pre-buffer Failed",
    "worker_lost": "Worker Lost Mid-Stream",
    "stream_error": "Stream Error",
    "runner_crashed": "Channel Runner Crashed",
    "playlist_updated": "Playlist Updated",
    "ffmpeg_fallback": "FFmpeg Transcode Fallback",
    "ffmpeg_failed": "FFmpeg Job Failed",
    "stream_seeked": "Stream Seeked",
    "stream_resumed_position": "Playback Resumed",
    "idle_pause": "Channel Idle Pause",
    "idle_wake": "Channel Viewer Wake-Up",
    "consecutive_failures": "Channel Consecutive Failures",
    "unreadable_video_skipped": "Unreadable Video Skipped",
    "deleted_video_removed": "Deleted Video Removed",
    "stream_buffering": "Stream Buffering",
    "stream_timeout": "Stream Timeout",
    "stream_recovered": "Stream Buffer Recovered",
    "seek_preview_created": "Seek Preview Created",
    "document_video_preview": "Document Video Preview Used",
    "playlist_built": "Playlist Built",
    "playlist_scan_completed": "Playlist Scan Completed",
    "deleted_videos_pruned": "Deleted Videos Pruned",
    "telegram_floodwait": "Telegram FloodWait",
    "playlist_track_removed": "Playlist Track Removed",
    "admin_login_rate_limited": "Admin Login Rate-Limited",
    "admin_action_failed": "Admin Action Failed",
    "admin_web_login_failed": "Admin Web Login Failed",
    "admin_web_login": "Admin Web Login",
    "admin_bulk_stream_action": "Admin Bulk Stream Action",
    "admin_playlist_action": "Admin Playlist Action",
    "channel_created_setup": "Channel Created via Setup",
    "workers_promoted_setup": "Workers Promoted via Setup",
    "worker_floodwait": "Worker FloodWait",
    "file_reference_refresh_failed": "File Reference Refresh Failed",
    "worker_speed_test": "Worker Speed Test",
    "worker_speed_test_failed": "Worker Speed Test Failed",
    "startup_failed": "Startup Failed",
    "web_server_bind_failed": "Web Server Bind Failed",
    "segment_job_error": "Segment Job Error",
    "storage_bridge_error": "Database Bridge Error",
    "storage_bridge_recovered": "Database Bridge Recovered",
    "storage_mongo_error": "MongoDB Storage Error",
    "storage_error": "Database Storage Error",
    "storage_started": "Database Storage Started",
    "storage_stopped": "Database Storage Stopped",
    "storage_migration": "Database Migration Summary",
}

# Telegram bot command menu descriptions
MAIN_COMMANDS = {
    "start": "Bot overview & quick links",
    "help": "List Main Bot commands",
    "panel": "Playlist manager panel",
    "status": "Live stream monitor",
    "control": "Stream remote control",
    "streams": "Active HLS stream URLs",
    "pause": "Pause live stream",
    "resume": "Resume live stream",
    "next": "Skip to next video",
    "prev": "Jump to previous video",
    "skip": "Skip current video",
    "jump": "Jump to message ID",
    "queuenext": "Queue a track to play next",
    "seek": "Seek playback time [cid] <pos>",
    "seekpreview": "Preview frame at seek time [cid] <pos>",
    "schedule": "Manage channel schedule [cid] <on|off|HH:MM-HH:MM>",
    "check": "Verify bots & workers in channels",
    "addchannel": "Add & start a channel (Owner)",
    "removechannel": "Stop & remove a channel (Owner)",
    "restart": "Restart the entire application (Admin)",
}

HELPER_COMMANDS = {
    "start": "Helper bot overview",
    "help": "List Helper Bot commands",
    "check": "Verify bots & workers in channels",
    "ask": "Name prompt utility",
    "upload": "Upload file or media",
    "confirm": "Confirmation dialog utility",
    "load": "Worker client load dashboard",
    "speed": "Benchmark worker download speed",
    "log": "Inspect runtime logs",
    "restart": "Restart the entire application (Admin)",
    "cmd": "Run a shell command",
    "eval": "Run Python code",
    "aexec": "Run async Python code",
    "clear": "Clear saved Python variables",
}

ADMIN_CONSOLE_TEXT = {
    "shell_title": "🖥 Shell",
    "shell_prompt": "Provide a command.",
    "shell_usage": "/cmd <command>",
    "shell_output_title": "🖥 Shell Output",
    "shell_output_file_name": "shell_output.txt",
    "shell_exit_code": "[exit code: {code}]",
    "shell_timeout": "[timeout: command exceeded {seconds} seconds]",
    "execution_error": "[error: {error_type}: {error}]",
    "eval_timeout": "[timeout: execution exceeded {seconds} seconds]",
    "eval_error": "{error_type}: {error}",
    "no_output": "(execution completed; no console output was captured)",
    "output_file_name": "eval_output.txt",
    "output_file_caption": "{title} • {length} characters",
    "invalid_file_title": "❌ Invalid Code File",
    "file_extension_error": "Use a .py or .txt code file, either as a reply or with /eval or /aexec in its caption.",
    "file_size_error": "Code file exceeds the {limit_kb} KB limit.",
    "file_download_error": "Could not download code file: {error_type}: {error}",
    "file_missing_error": "Telegram did not provide the code file.",
    "file_read_error": "Could not read the downloaded code file.",
    "file_encoding_error": "Code files must use UTF-8 text encoding.",
    "eval_title": "🐍 Python Eval",
    "eval_help": "Python variables persist in this chat until /clear; Telegram context (client, message, user, and chat) refreshes for every execution. Reply to a .py or .txt file with /eval, or send the file with /eval in its caption. Editing an /eval message executes it again.",
    "eval_examples": (
        "/eval saved_value = 42\n"
        "/eval print(saved_value)\n"
        "/eval print(message.id)\n"
        "/eval print(chat.id)\n"
        "/eval from tgstream import controller; "
        "print(list(controller.playlist_managers))"
    ),
    "eval_result_title": "🐍 Python Result",
    "aexec_title": "⚡ Async Python",
    "aexec_help": "Run Python code with top-level await, reply to a .py or .txt file with /aexec, or send the file with /aexec in its caption. Editing an /aexec message executes it again:",
    "aexec_examples": (
        "/aexec await message.reply_text('Hello')\n"
        "/aexec result = await client.get_me(); print(result.username)"
    ),
    "aexec_result_title": "⚡ Async Python Result",
    "clear_title": "🧹 Eval Session",
    "clear_done": "Saved Python variables cleared. Runtime changes are not rolled back.",
    "clear_empty": "There are no saved Python variables to clear.",
    "eval_help_row": "Run Python code; e.g. /eval 2 ** 10",
    "aexec_help_row": "Run Python code with top-level await",
}

WORKER_COMMANDS = {
    "start": "Show worker bot info & purpose",
}

WORKER_START = {
    "worker_label": "Worker #{worker_id}",
    "worker_label_fallback": "a Worker Bot",
    "greeting_owner": "👑 Hey, {first}!",
    "greeting_other": "⚙️ Hey, {first}!",
    "im_prefix": "I'm ",
    "for_joiner": " for ",
    "role_owner": "Owner",
    "role_authorized": "Authorized User",
    "role_guest": "Guest",
    "unknown": "Unknown",
    "dc_template": "DC {dc_id}",
    "owner_intro": " — a dedicated background bot used for parallel media downloading, chunk streaming, and load balancing.",
    "authorized_intro_prefix": " — a background worker bot for parallel media downloading and chunk streaming. You have ",
    "authorized_intro_suffix": " access.",
    "guest_intro_prefix": "I'm a background worker bot for ",
    "guest_intro_suffix": ", used internally for media streaming and load balancing. Worker diagnostics are restricted to the Owner.",
    "owner_table_title": "Worker & System Info",
    "authorized_table_title": "Worker Info",
    "guest_table_title": "Bot Info",
    "need_access_prefix": "Need access? Contact ",
    "admin_label": "Admin",
    "btn_main_bot": "🚀 Main Bot",
    "btn_helper_bot": "⚡ Helper Bot",
    "btn_contact_admin": "👤 Contact Admin",
    "btn_admin": "👤 Admin",
    "btn_source": "📦 Source",
    "source_url": "https://github.com/Arctixgh/TGStream",
}

# Shared UI titles, messages, labels, and toasts
UI_LABELS = {
    "severity": "Severity",
    "time": "Time",
    "error": "Error",
    "version": "Version",
    "channel": "Channel",
    "channel_id": "Channel ID",
    "client": "Client",
    "workers": "Workers",
    "worker": "Worker",
    "msg_id": "Msg ID",
    "timestamp": "Timestamp",
    "target_pos": "Target Pos",
    "current_pos": "Current Pos",
    "file": "File",
    "file_name": "File Name",
    "file_size": "File Size",
    "status": "Status",
    "progress": "Progress",
    "playback": "Playback",
    "track": "Track",
    "play_next_queue": "Play Next Queue",
    "seek_to": "Seek To",
    "from": "From",
    "summary": "Summary",
    "dc": "DC",
    "speed": "Speed",
    "time_status": "Time / Status",
    "name": "Name",
    "state": "State",
    "videos": "Videos",
    "latest_id": "Latest ID",
    "interval": "Interval",
    "next_scan": "Next Scan",
    "schedule": "Schedule",
    "batch_size": "Batch Size",
    "next_up": "Next Up",
    "action": "Action",
    "playlist": "Playlist",
    "metrics": "Metrics",
    "hls_url": "HLS URL",
    "size": "Size",
    "parts": "Parts",
    "ends": "Ends",
    "local_url": "Local URL",
    "network_url": "Network URL",
    "role": "Role",
    "helper_bot": "Helper Bot",
    "main_bot": "Main Bot",
    "worker_id": "Worker ID",
    "worker_bot": "Worker Bot",
    "datacenter": "Datacenter",
    "active_load": "Active Load",
    "total_workers": "Total Workers",
    "active_workers": "Active Workers",
    "online_since": "Online Since",
    "admin": "Admin",
    "db_system": "Database",
    "live_streams": "Live Streams",
    "admin_web_ui": "Admin Web UI",
    "admin_console": "Admin Console",
    "local_web_ui": "Local Web UI",
    "network_web_ui": "Network Web UI",
    "channels": "Channels",
    "booted_at": "Booted At",
    "author": "Author",
    "failed_workers": "⚠️ Failed Workers",
    "channel_access": "Channel Access",
    "account": "Account",
    "user_id": "User ID",
    "username": "Username",
    "best": "Best",
}

UI_TITLES = {
    "name_prompt": "Name Prompt",
    "received": "Received",
    "timeout": "Timeout",
    "upload_media": "Upload Media / File",
    "file_received": "File Received",
    "upload_timed_out": "Upload Timed Out",
    "confirm": "Confirm",
    "invalid_usage": "Invalid Usage",
    "invalid_numbers": "Invalid Numbers",
    "missing_msg_id": "Missing Message ID",
    "missing_seek_pos": "Missing Seek Position",
    "queued_next": "Queued Next",
    "queue_next_failed": "Queue Next Failed",
    "invalid_msg_id": "Invalid Message ID",
    "live_speed_test": "Live Speed Test",
    "speed_test_results": "Speed Test Results",
    "live_worker_throughput": "Live Worker Throughput",
    "final_benchmark": "Final Benchmark",
    "client_load_dashboard": "Client Load Dashboard",
    "seek_preview": "Seek Preview",
    "manager_not_found": "Manager Not Found",
    "stream_control_panel": "Stream Control Panel",
    "playlist_control_panel": "Playlist Control Panel",
    "playlist_details": "Playlist Details",
    "playlist_manager": "Playlist Manager",
    "configured_channels": "Configured Channels",
    "no_channels_configured": "No Channels Configured",
    "stream_monitor": "Stream Monitor",
    "live_stream_remote": "Live Stream Remote",
    "now_playing_cover": "Now Playing Cover",
    "loading_video_cover": "Loading Video Cover…",
    "channel_setup": "Channel Setup",
    "bot_worker_access": "Bot & Worker Access",
    "worker_access": "Bot & Worker Access",
    "startup_summary": "Startup Summary",
    "public_commands": "Public Commands",
    "clear_playlist": "Clear Playlist?",
    "channel_removed": "Channel Removed",
    "channel_added": "Channel Added",
    "adding_channel": "Adding Channel…",
    "add_channel_failed": "Failed to Add Channel",
    "already_added": "Already Added",
    "channel_add_result": "Add Channel Result",
    "remove_channel_confirm": "Remove Channel?",
    "select_channel": "Select Channel",
    "access_matrix": "Bot & Worker Access",
    "extracting_frame": "Extracting frame via FFmpeg…",
}

UI_MESSAGES = {
    "send_name": "Send me your name:",
    "name_timeout": "No response received. Try again.",
    "send_upload": "Send any document, video, photo, or audio:",
    "upload_timeout": "No file was sent in time.",
    "confirm": "Are you sure?",
    "pick_channel_qnext": "Choose a channel below to queue a track to play next:",
    "no_active_clients": "No active clients.",
    "manager_disappeared": "Was the bot restarted?",
    "panel_closed": "Panel closed.",
    "provide_speed_ids": "Provide a channel ID and message ID to benchmark:",
    "speed_ids_must_be_integers": "Channel ID and Message ID must be integers.",
    "no_speed_results": "No successful speed test results.",
    "seek_preview_snapshot": "Seek preview snapshot",
    "refreshed": "Refreshed.",
    "already_updated": "Already updated.",
    "seeking_playback": "Seeking playback",
    "fetching_video_details": "Fetching cover & video details…",
    "no_channels_available": "No channels available.",
    "no_channels_to_start": "No stopped channels to start. Use Resume for paused channels.",
    "no_channels_to_pause": "No running channels need pausing.",
    "no_channels_to_resume": "No paused channels to resume.",
    "no_channels_to_stop": "No running channels to stop.",
    "no_active_stream_to_pause": "No active stream to pause; the schedule is unchanged.",
    "channel_already_paused": "The channel is already paused or sleeping; the schedule is unchanged.",
    "playback_paused_schedule_unchanged": "Playback paused; the schedule is unchanged.",
    "stream_already_active": "Stream is already active.",
    "not_running_use_start": "Channel is stopped; use Start instead.",
    "started_schedule_override": "Stream started (manual schedule override).",
    "resumed_schedule_override": "Playback resumed (manual schedule override).",
    "channel_control_stale": "That channel is no longer available. The control panel was refreshed.",
    "channel_unavailable": "That channel is no longer available. The channel list was refreshed.",
    "select_channel_playlist": "Select a channel below to manage its playlist:",
    "playlist_scheduled_off": "⏰ Playlist scanning is disabled during scheduled off-hours.",
    "no_cover_thumbnail": "No cover thumbnail available for this track.",
    "fetching_cover": "Fetching cover thumbnail in background…",
    "switching_track": "Switching track…",
    "switching": "Switching",
    "clear_playlist_confirm": "Remove {count} video(s) from {cid}?",
    "worker_diagnostics_restricted": "Worker diagnostics and tools are restricted to Authorized Users & Owner.",
    "stream_controls_restricted": "Control & playback commands are restricted.",
    "gapless_active": "Gapless live HLS streaming is active.",
    "add_channel_prompt": "Send one or more numeric Channel IDs or t.me/c/... links to add & start (comma or space-separated):",
    "channel_id_or_link": "Channel ID must be numeric or a t.me/c/... link.",
    "remove_channel_select": "Select a channel below to stop and remove it permanently:",
    "remove_channel_confirm": "Stops the stream and removes this channel from saved channels. This cannot be undone.",
    "select_channel_multiple": "Multiple channels are configured. Choose one below or pass the channel ID:",
    "blocked_by_schedule": "⏰ Blocked by active schedule (currently in off-hours).",
}

UI_BUTTONS = {
    "yes": "Yes",
    "no": "No",
    "refresh": "Refresh",
    "close": "Close",
    "auto_on": "Auto ON",
    "auto_off": "Auto OFF",
    "start": "Start",
    "start_now": "Start Now",
    "start_all": "Start All",
    "bulk_command_count": "{label} ({count})",
    "start_scanner": "Start Scanner",
    "stop": "Stop",
    "stop_all": "Stop All",
    "pause": "Pause",
    "pause_all": "Pause All",
    "resume": "Resume",
    "resume_now": "Resume Now",
    "wake_up": "Wake Up",
    "resume_all": "Resume All",
    "restart": "Restart",
    "restart_all": "Restart Running",
    "previous": "Prev",
    "next": "Next",
    "skip": "Skip",
    "seek_back_30": "-30s",
    "seek_forward_30": "+30s",
    "seek": "Seek…",
    "schedule": "Schedule",
    "jump_to": "Jump To",
    "queue_next": "Queue Next",
    "clear_queue": "Clear Queue ({count})",
    "seek_preview": "Seek Preview",
    "mode_loop_all": "Loop All",
    "mode_shuffle": "Shuffle",
    "mode_loop_one": "Loop One",
    "mode_stop_after": "Stop After",
    "hard_reset": "Hard Reset",
    "dashboard": "Dashboard",
    "channel_select": "{icon} {name}  [{track}/{total}]",
    "page_indicator": "Page {page}/{pages}",
    "scan": "Scan Now",
    "clear_playlist": "Clear Playlist",
    "add_channel": "Add Channel",
    "add_another": "Add Another",
    "remove_channel": "Remove Channel",
    "remove": "Remove",
    "yes_remove": "Yes, Remove",
    "open_remote": "Open Remote",
    "cancel": "Cancel",
    "channels": "Channels",
    "back": "Back",
    "auto": "Auto",
    "control_panel": "Control Panel",
    "copy_channel_id": "Copy Channel ID",
    "copy_message_id": "Copy Message ID",
    "copy_iptv_m3u": "Copy IPTV M3U URL",
}

PRISMPLAY_TEXT = {
    "telegram_playlist_button": "▶ PrismPlay M3U",
    "telegram_stream_button": "▶ PrismPlay {channel}",
    "web_playlist_button": "Open Playlist in PrismPlay",
    "web_stream_button": "PrismPlay",
    "handoff_title": "Open in PrismPlay",
    "handoff_opening": "Opening the {media_label} in PrismPlay. If it does not open automatically, tap below.",
    "handoff_button": "Open in PrismPlay",
    "apk_button": "Get the PrismPlay APK",
    "playlist_label": "playlist",
    "stream_label": "stream",
    "apk_url": "https://github.com/Arctixgh/PrismPlay/releases/latest",
}

UI_TOASTS = {
    "already_updated": "Already updated ✅",
    "refreshed": "Refreshed 🔄",
    "auto_disabled": "Auto update disabled ❌",
    "auto_enabled": "Auto update enabled ✅",
    "manager_not_found": "Manager not found.",
    "panel_closed": "Panel closed.",
    "starting": "Starting…",
    "stopping": "Stopping…",
    "restarting": "Restarting…",
    "already_running": "Already running.",
    "already_stopped": "Already stopped.",
    "paused_manager": "Manager is paused. Use Resume.",
    "not_running": "Not running.",
    "already_paused": "Already paused.",
    "not_paused": "Not paused.",
    "manager_stopped": "Manager is stopped. Start it first.",
    "manager_paused_resume": "Manager is paused. Resume first.",
    "scan_triggered": "Scan triggered.",
    "refreshed_short": "Refreshed.",
    "cleared": "Cleared.",
    "auto_refresh_off": "Auto-refresh OFF",
    "auto_refresh_on": "Auto-refresh ON (3s)",
    "owner_only": "Owner only.",
}

LOG_MESSAGES = {
    "shutting_down": "Shutting down tgStream",
    "stopped_cleanly": "tgStream stopped cleanly",
    "all_services_started": "All services started",
    "keyboard_interrupt": "KeyboardInterrupt received.",
    "timed_out_controller": "Timed out stopping controller",
    "timed_out_web": "Timed out stopping web server",
    "timed_out_clients": "Timed out stopping Telegram clients",
    "tasks_cancel_timeout": "Some background tasks did not cancel in time",
    "startup_failed": "Startup failed",
    "shutdown_error": "Shutdown error",
    "channel_removed": "Channel removed and persisted",
    "channel_membership_check_error": "Membership check error on add",
    "controller_started": "Controller started",
    "controller_stopped": "Stopped",
    "stopped_after_current": "Stopped after current track finished",
    "stream_paused": "Paused",
    "stream_resumed": "Resumed",
    "stream_restarted": "Restarted",
    "idle_pause_sleeping": "Idle pause ({idle_sec:.0f}s without viewers); sleeping until viewer connects",
    "idle_wake_resuming": "Viewer connected; resuming stream from saved position",
    "hard_reset_started": "Performing hard reset",
    "hard_reset_complete": "Hard restarted",
    "next_track": "Next track",
    "previous_track": "Previous track",
    "skip_requested": "Skip requested",
    "video_interrupted": "Video interrupted/skipped",
    "segment_stall": "Segment stall (>60s)",
    "stream_error": "Stream error",
    "runner_crashed": "Channel runner crashed",
    "prebuffer_failed": "Pre-buffer failed",
    "hls_stop_failed": "Failed stopping HLS",
    "web_server_starting": "Starting web server",
    "web_server_stopping": "Stopping web server",
    "web_server_shutdown": "Web server shutdown gracefully",
    "web_server_shutdown_timeout": "Web server shutdown timed out",
    "failed_bind_port": "Failed to bind web server on any candidate port",
    "cleaning_hls_session": "Cleaning stopped Live HLS session",
    "stopping_services": "Stopping active streams and web server",
}

# Reusable API/validation error details. Dynamic IDs and exceptions stay at call sites.
ERROR_MESSAGES = {
    "authentication_required": "Authentication required",
    "invalid_username_password": "Invalid username or password",
    "invalid_asset_name": "Invalid asset name",
    "asset_not_found": "Asset not found",
    "media_source_not_found": "Media source not found",
    "empty_media": "Empty media",
    "invalid_range": "Invalid Range",
    "range_not_satisfiable": "Range Not Satisfiable",
    "invalid_path": "Invalid path",
    "not_found": "Not found",
    "segment_unavailable": "Segment unavailable",
    "channel_not_found": "Channel not found",
    "channel_logo_unavailable": "Channel logo unavailable",
    "provide_position_delta": "Provide position, seconds, or delta",
    "seek_timestamp_nonnegative": "Seek timestamp must be zero or greater",
    "no_active_video": "No active video is available",
    "video_message_not_found": "Video message not found",
    "seek_preview_timed_out": "Seek preview timed out",
    "log_file_not_found": "log.txt not found",
    "user_session_not_connected": "User session is not connected",
    "paste_bot_token": "Paste at least one bot token",
    "channel_title_empty": "Channel title cannot be empty",
    "channel_type_invalid": "Channel type must be 'channel' or 'supergroup'",
    "channel_visibility_invalid": "Channel visibility must be 'private' or 'public'",
    "qr_session_required": "User session string is required",
    "qr_session_expired": "QR login session expired or cancelled.",
    "qr_session_timed_out": "QR login timed out.",
    "qr_login_failed": "QR login failed",
    "two_factor_required": "Two-Step Verification password is required.",
    "two_factor_incorrect": "Incorrect Two-Step Verification password.",
    "select_bot_or_token": "Select at least one configured bot or paste a bot token",
    "unsupported_action": "Unsupported action",
    "unsupported_stream_action": "Unsupported stream action",
    "channel_id_numeric": "Channel ID must be numeric.",
}
