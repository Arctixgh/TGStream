"""Central Telegram/WzGram exception classification and bounded recovery policy."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from enum import Enum
from typing import Awaitable, Callable, Optional, TypeVar

from pyrogram import errors

from tgstream.logger import get_logger

LOGGER = get_logger("tgstream.telegram_recovery")
T = TypeVar("T")


class RecoveryKind(str, Enum):
    FLOOD_WAIT = "flood_wait"
    CONNECTION = "connection"
    AUTH_SESSION = "auth_session"
    FILE_REFERENCE = "file_reference"
    PERMANENT_ACCESS = "permanent_access"
    PERMANENT_INVALID_REQUEST = "permanent_invalid_request"
    TEMPORARY_RPC = "temporary_rpc"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class RecoveryDecision:
    kind: RecoveryKind
    retry: bool
    wait_seconds: float = 0.0
    refresh_file_reference: bool = False
    invalidate_session: bool = False
    switch_worker: bool = False


_AUTH_CLASS_NAMES = {
    "AccessTokenExpired", "AccessTokenInvalid", "AuthKeyDuplicated",
    "AuthKeyInvalid", "AuthKeyPermEmpty", "AuthKeyUnregistered",
    "SessionExpired", "SessionRevoked", "SessionPasswordNeeded",
    "SessionTooFresh", "AuthRestart", "AuthBytesInvalid",
    "TempAuthKeyEmpty", "Unauthorized", "UserDeactivated",
    "UserDeactivatedBan", "PasswordRequired", "PasswordHashInvalid",
}

_ACCESS_CLASS_NAMES = {
    "ChannelInvalid", "ChannelPrivate", "ChannelPrivate400", "ChannelBanned",
    "ChannelPublicGroupNa", "ChatForbidden", "ChatRestricted",
    "ChatAdminRequired", "ChatAdminInviteRequired", "ChatWriteForbidden",
    "ChatSendMediaForbidden", "ChatSendGifsForbidden",
    "ChatSendInlineForbidden", "ChatSendStickersForbidden",
    "PeerIdInvalid", "PeerIdNotSupported", "PeerFlood",
    "UserNotParticipant", "UserKicked", "UserBannedInChannel",
    "UserRestricted", "UserRestricted403", "BannedRightsInvalid",
    "Forbidden", "RightForbidden", "PrivacyKeyInvalid",
    "PrivacyValueInvalid", "UserPrivacyRestricted", "BotMissing",
    "InviteHashExpired", "InviteHashInvalid", "InviteRevokedMissing",
}

_FILE_REFERENCE_CLASS_NAMES = {
    "FileReferenceExpired", "FileReferenceInvalid", "FileReferenceEmpty",
    "FilerefUpgradeNeeded",
}

_TEMPORARY_CLASS_NAMES = {
    "RpcCallFail", "RpcConnectFailed", "RpcMcgetFail", "RpcCallError",
    "InterdcCallError", "InterdcCallRichError", "InternalServerError",
    "ServiceUnavailable", "Timeout", "UnknownError", "ApiCallError",
    "ApiCallError500", "NetworkMigrate", "PhoneMigrate", "DcIdInvalid",
    "NoWorkersRunning", "WorkerBusyTooLongRetry", "PostponedTimeout",
    "MsgWaitFailed", "MemberFetchFailed", "PersistentTimestampOutdated",
}

_CONNECTION_MARKERS = (
    "connection closed", "connection reset", "not connected",
    "session is stopped", "broken pipe", "desynchronised",
    "desynchronized", "request timed out", "timed out",
    "connection lost", "client has not been started",
)

_SENSITIVE_PATTERNS = (
    re.compile(r"(?i)(bot_token|session_string|auth_key|phone)(=|:)\s*[^\s,;]+"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b"),
)


def sanitize_diagnostic(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    for pattern in _SENSITIVE_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text[:500]


def classify_telegram_exception(exc: BaseException) -> RecoveryDecision:
    """Classify a Telegram/WzGram/Pyrogram exception for safe recovery."""
    name = type(exc).__name__

    if isinstance(exc, getattr(errors, "FloodWait", ())):
        return RecoveryDecision(
            kind=RecoveryKind.FLOOD_WAIT,
            retry=True,
            wait_seconds=float(getattr(exc, "value", 0) or 0) + 1.0,
        )
    if isinstance(exc, getattr(errors, "FloodPremiumWait", ())):
        return RecoveryDecision(
            kind=RecoveryKind.FLOOD_WAIT,
            retry=True,
            wait_seconds=float(getattr(exc, "value", 0) or 0) + 1.0,
        )
    if isinstance(exc, getattr(errors, "SlowmodeWait", ())):
        return RecoveryDecision(
            kind=RecoveryKind.FLOOD_WAIT,
            retry=True,
            wait_seconds=float(getattr(exc, "value", 0) or 0) + 1.0,
        )

    if name in _FILE_REFERENCE_CLASS_NAMES:
        return RecoveryDecision(
            kind=RecoveryKind.FILE_REFERENCE,
            retry=True,
            refresh_file_reference=True,
            switch_worker=True,
        )
    if name in _AUTH_CLASS_NAMES:
        return RecoveryDecision(
            kind=RecoveryKind.AUTH_SESSION,
            retry=False,
            invalidate_session=True,
            switch_worker=True,
        )
    if name in _ACCESS_CLASS_NAMES:
        return RecoveryDecision(
            kind=RecoveryKind.PERMANENT_ACCESS,
            retry=False,
            switch_worker=False,
        )
    if name in _TEMPORARY_CLASS_NAMES:
        return RecoveryDecision(
            kind=RecoveryKind.TEMPORARY_RPC,
            retry=True,
            switch_worker=True,
        )

    if isinstance(exc, (ConnectionError, TimeoutError, OSError, asyncio.TimeoutError)):
        return RecoveryDecision(
            kind=RecoveryKind.CONNECTION,
            retry=True,
            switch_worker=True,
        )
    message = sanitize_diagnostic(exc).lower()
    if any(marker in message for marker in _CONNECTION_MARKERS):
        return RecoveryDecision(
            kind=RecoveryKind.CONNECTION,
            retry=True,
            switch_worker=True,
        )

    rpc_error_type = getattr(errors, "RPCError", None)
    if rpc_error_type is not None and isinstance(exc, rpc_error_type):
        bad_request_type = getattr(errors, "BadRequest", ())
        forbidden_type = getattr(errors, "Forbidden", ())
        if isinstance(exc, bad_request_type) or isinstance(exc, forbidden_type):
            return RecoveryDecision(
                kind=RecoveryKind.PERMANENT_INVALID_REQUEST,
                retry=False,
            )
        return RecoveryDecision(
            kind=RecoveryKind.TEMPORARY_RPC,
            retry=True,
            switch_worker=True,
        )

    invalid_name_markers = (
        "invalid", "empty", "missing", "not modified", "not changed",
        "too much", "too long", "banned", "restricted",
    )
    if any(marker in name.lower() for marker in invalid_name_markers):
        return RecoveryDecision(
            kind=RecoveryKind.PERMANENT_INVALID_REQUEST,
            retry=False,
        )

    return RecoveryDecision(kind=RecoveryKind.UNKNOWN, retry=False)


async def retry_telegram_operation(
    operation: Callable[[], Awaitable[T]],
    *,
    operation_name: str,
    max_attempts: int = 4,
    idempotent: bool = False,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    refresh_file_reference: Optional[Callable[[], Awaitable[bool]]] = None,
    invalidate_session: Optional[Callable[[BaseException], Awaitable[None] | None]] = None,
    switch_worker: Optional[Callable[[], Awaitable[object] | object]] = None,
) -> T:
    """Retry an idempotent operation with bounded, exception-aware recovery."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    attempts = 0
    while True:
        attempts += 1
        try:
            return await operation()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            decision = classify_telegram_exception(exc)
            LOGGER.warning(
                "Telegram operation %s failed: kind=%s exception=%s attempts=%d/%d",
                operation_name,
                decision.kind.value,
                type(exc).__name__,
                attempts,
                max_attempts,
                exc_info=(type(exc), exc, exc.__traceback__) if decision.kind == RecoveryKind.UNKNOWN else False,
            )

            if decision.kind == RecoveryKind.UNKNOWN:
                raise
            if not decision.retry or attempts >= max_attempts:
                raise
            if decision.kind == RecoveryKind.FLOOD_WAIT and not idempotent:
                LOGGER.warning(
                    "Not retrying non-idempotent Telegram operation %s after FloodWait",
                    operation_name,
                )
                raise

            if decision.refresh_file_reference and refresh_file_reference is not None:
                refreshed = await refresh_file_reference()
                if not refreshed:
                    raise
            if decision.invalidate_session and invalidate_session is not None:
                result = invalidate_session(exc)
                if asyncio.iscoroutine(result):
                    await result
            if decision.switch_worker and switch_worker is not None:
                await_result = switch_worker()
                if asyncio.iscoroutine(await_result):
                    await await_result

            if decision.kind == RecoveryKind.FLOOD_WAIT:
                await asyncio.sleep(decision.wait_seconds)
            else:
                await asyncio.sleep(min(base_delay * (2 ** (attempts - 1)), max_delay))
