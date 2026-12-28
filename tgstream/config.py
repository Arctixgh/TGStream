import json
import os
import secrets
from dotenv import load_dotenv

load_dotenv()


def _parse_channel_ids(value: str) -> list[int]:
    channel_ids = []
    for raw_id in value.split(","):
        channel_id = raw_id.strip()
        digits = channel_id[1:] if channel_id.startswith("-") else channel_id
        if digits.isdigit():
            channel_ids.append(int(channel_id))
    return channel_ids


def _parse_channel_lists(channel_list: str, channels: str) -> tuple[list[int], list[int]]:
    startup_channels = _parse_channel_ids(channels)
    available_channels = _parse_channel_ids(channel_list) or startup_channels
    return available_channels, startup_channels


def _parse_channel_names(value: str) -> dict[str, str]:
    try:
        channel_names = json.loads(value or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("CHANNELS_DICT must be valid JSON") from exc
    if not isinstance(channel_names, dict) or any(
        not isinstance(name, str) for name in channel_names.values()
    ):
        raise ValueError(
            "CHANNELS_DICT must be a JSON object mapping channel IDs to names"
        )
    return channel_names


class Telegram:
    API_ID = int(os.getenv("API_ID", 0))
    API_HASH = os.getenv("API_HASH", "")

    BOT_TOKEN = os.getenv("BOT_TOKEN", "")
    HELPER_BOT_TOKEN = os.getenv("HELPER_BOT_TOKEN", "")

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
    USER_SESSION = os.getenv("USER_SESSION", "")

    MULTI_TOKEN1 = os.getenv("MULTI_TOKEN1", "")
    MULTI_TOKEN2 = os.getenv("MULTI_TOKEN2", "")
    MULTI_TOKEN3 = os.getenv("MULTI_TOKEN3", "")
    MULTI_TOKEN4 = os.getenv("MULTI_TOKEN4", "")
    MULTI_TOKEN5 = os.getenv("MULTI_TOKEN5", "")
    MULTI_TOKEN6 = os.getenv("MULTI_TOKEN6", "")
    MULTI_TOKEN7 = os.getenv("MULTI_TOKEN7", "")
    MULTI_TOKEN8 = os.getenv("MULTI_TOKEN8", "")
    MULTI_TOKEN9 = os.getenv("MULTI_TOKEN9", "")
    MULTI_TOKEN10 = os.getenv("MULTI_TOKEN10", "")
    MULTI_TOKEN11 = os.getenv("MULTI_TOKEN11", "")
    MULTI_TOKEN12 = os.getenv("MULTI_TOKEN12", "")
    MULTI_TOKEN13 = os.getenv("MULTI_TOKEN13", "")
    MULTI_TOKEN14 = os.getenv("MULTI_TOKEN14", "")
    MULTI_TOKEN15 = os.getenv("MULTI_TOKEN15", "")

    BIN_CHANNEL = int(os.getenv("BIN_CHANNEL", 0))
    DB_MODE = os.getenv("DB_MODE", "json").strip().lower() or "json"
    DB_URI = os.getenv("DB_URI", "").strip()
    DB_NAME = os.getenv("DB_NAME", "tgstream").strip() or "tgstream"
    DB_BRIDGE_URL = os.getenv("DB_BRIDGE_URL", "").strip().rstrip("/")
    DB_BRIDGE_TOKEN = os.getenv("DB_BRIDGE_TOKEN", "").strip()
    DB_SQLITE_PATH = os.getenv("DB_SQLITE_PATH", "").strip()

    PORT = int(os.getenv("PORT", 8080))
    BASE_URL = os.getenv("BASE_URL", "").strip().rstrip("/")
    WORKERS = int(os.getenv("WORKERS", 6))
    SLEEP_THRESHOLD = int(os.getenv("SLEEP_THRESHOLD", 30))
    MAX_CONCURRENT_TRANSMISSIONS = int(os.getenv("MAX_CONCURRENT_TRANSMISSIONS", 10))
    HLS_VIDEO_MODE = os.getenv("HLS_VIDEO_MODE", "auto").strip().lower() or "auto"
    IDLE_PAUSE_SEC = float(os.getenv("IDLE_PAUSE_SEC", "0") or 0)
    COMMAND_REACTIONS_ENABLED = (
        os.getenv("COMMAND_REACTIONS_ENABLED", "true").strip().lower()
        in ("1", "true", "yes", "on")
    )

    ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip() or "admin"
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin").strip() or "admin"
    ADMIN_USING_DEFAULT_CREDS = (
        ADMIN_USERNAME == "admin" and ADMIN_PASSWORD == "admin"
    )
    ADMIN_SESSION_SECRET = (
        os.getenv("ADMIN_SESSION_SECRET", "").strip()
        or secrets.token_hex(32)
    )
    ADMIN_COOKIE_SECURE = os.getenv("ADMIN_COOKIE_SECURE", "false").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    OWNER_ID = int(os.getenv("OWNER_ID", 0))
    LOG_CHANNEL = int(os.getenv("LOG_CHANNEL", 0))
    
    AUTHORIZED_USERS = [
        int(x)
        for x in os.getenv("AUTHORIZED_USERS", "").split(",")
        if x.strip().isdigit()
    ]

    CHANNELS_DICT = _parse_channel_names(os.getenv("CHANNELS_DICT", "{}").strip())

    CHANNELSLIST, CHANNELS = _parse_channel_lists(
        os.getenv("CHANNELSLIST", ""),
        os.getenv("CHANNELS", ""),
    )



_REQUIRED = {
    "API_ID": Telegram.API_ID,
    "API_HASH": Telegram.API_HASH,
    "BOT_TOKEN": Telegram.BOT_TOKEN,
    "HELPER_BOT_TOKEN": Telegram.HELPER_BOT_TOKEN,
}

if Telegram.DB_MODE not in ("json", "sqlite", "mongodb", "bridge"):
    raise EnvironmentError(
        f"Invalid DB_MODE={Telegram.DB_MODE!r}; expected one of: json, sqlite, mongodb, bridge"
    )

if Telegram.DB_MODE == "mongodb":
    _REQUIRED["DB_URI"] = Telegram.DB_URI
elif Telegram.DB_MODE == "bridge":
    _REQUIRED["DB_BRIDGE_URL"] = Telegram.DB_BRIDGE_URL

missing = [k for k, v in _REQUIRED.items() if not v]

if missing:
    raise EnvironmentError(f"Missing env vars: {', '.join(missing)}")