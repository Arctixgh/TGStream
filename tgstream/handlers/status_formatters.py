"""Pure formatting helpers for stream status, dashboards, and playback ETA."""

from datetime import datetime

from tgstream import timezone


def fmt_size(size: float) -> str:
    if not size:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def fmt_speed(bps: float) -> str:
    return f"{fmt_size(bps)}/s"


def fmt_duration(seconds) -> str:
    try:
        s = int(float(seconds or 0))
    except Exception:
        return "00:00"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02}:{m:02}:{sec:02}" if h else f"{m:02}:{sec:02}"


def fmt_playback_end(ctrl: dict | None, playback: dict | None) -> tuple[str, str, str]:
    """Return (position_str, ends_detail_str, compact_ends) for a running stream."""
    pb = playback or {}
    dur = float(pb.get("duration_sec") or 0.0)
    elapsed = float(pb.get("elapsed_sec") or 0.0)
    rem = pb.get("remaining_sec")
    ends_ts = pb.get("ends_at_ts")

    pos_str = f"{fmt_duration(elapsed)} / {fmt_duration(dur)}" if dur > 0 else f"{fmt_duration(elapsed)} played"
    if not ctrl or not ctrl.get("running"):
        return "—", "—", "—"
    if ctrl.get("paused_idle"):
        rem_txt = fmt_duration(rem) if rem is not None else "—"
        return pos_str, f"💤 Sleeping ({rem_txt} left)", "Sleeping"
    if ctrl.get("paused"):
        rem_txt = fmt_duration(rem) if rem is not None else "—"
        return pos_str, f"⏸ Paused ({rem_txt} left)", "Paused"
    if rem is not None and ends_ts:
        clock = datetime.fromtimestamp(ends_ts, timezone).strftime("%I:%M:%S %p")
        short_clock = datetime.fromtimestamp(ends_ts, timezone).strftime("%I:%M %p")
        rem_txt = fmt_duration(rem)
        return pos_str, f"{rem_txt} left ({clock})", f"{rem_txt} ({short_clock})"
    return pos_str, "Calculating…", "…"


def fmt_name(text: str, limit: int = 50) -> str:
    if not text:
        return "Unknown"
    return text if len(text) <= limit else text[:limit - 1] + "…"


def progress_bar(pct: float, width: int = 12) -> str:
    filled = round(width * pct / 100)
    return "█" * filled + "░" * (width - filled)


def state_icon(ctrl: dict, stream: dict) -> tuple[str, str]:
    """Return (icon, label) for the current stream state."""
    if not ctrl["running"]:
        return "⛔", "Idle"
    if ctrl.get("paused_idle"):
        return "💤", "Sleeping"
    if ctrl["paused"]:
        return "⏸", "Paused"
    if stream.get("running"):
        return "▶️", "Live"
    return "⏳", "Buffering"
