"""Pure formatting helpers for stream status, dashboards, and playback ETA."""

from datetime import datetime

from tgstream import timezone
from tgstream.content import UI_STATE_SCHEDULE, UI_STATE_SCHEDULE_PAUSED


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
    if ctrl.get("paused"):
        rem_txt = fmt_duration(rem) if rem is not None else "—"
        return pos_str, f"⏸ Paused ({rem_txt} left)", "Paused"
    if ctrl.get("paused_idle"):
        rem_txt = fmt_duration(rem) if rem is not None else "—"
        return pos_str, f"💤 Sleeping ({rem_txt} left)", "Sleeping"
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


def fmt_schedule_countdown(sched: dict | None, now_dt: datetime | None = None) -> tuple[str, str, str]:
    """Return (action_icon, compact_countdown, next_detail) for the next schedule transition."""
    if not sched or not sched.get("enabled"):
        return "", "", ""
    raw_slots = sched.get("slots")
    slots = [s for s in raw_slots if isinstance(s, dict)] if isinstance(raw_slots, list) and raw_slots else []
    if not slots and (sched.get("start_at") or sched.get("pause_at")):
        slots = [{"enabled": True, "start_at": sched.get("start_at", ""), "pause_at": sched.get("pause_at", "")}]
    events: list[tuple[int, str, str]] = []
    for s in slots:
        if s.get("enabled") is False:
            continue
        for key, action in (("start_at", "Start"), ("pause_at", "Pause")):
            hhmm = str(s.get(key) or "").strip()
            if len(hhmm) == 5 and hhmm[2] == ":":
                try:
                    hh, mm = int(hhmm[:2]), int(hhmm[3:])
                    events.append((hh * 60 + mm, hhmm, action))
                except ValueError:
                    pass
    if not events:
        return "", "", ""
    cur_dt = now_dt or datetime.now(timezone)
    now_sec = cur_dt.hour * 3600 + cur_dt.minute * 60 + cur_dt.second
    best_delta: int | None = None
    best_hhmm = ""
    best_action = ""
    for mins, hhmm, action in events:
        target_sec = mins * 60
        delta = target_sec - now_sec
        if delta <= 0:
            delta += 86400
        if best_delta is None or delta < best_delta:
            best_delta = delta
            best_hhmm = hhmm
            best_action = action
    assert best_delta is not None
    h, rem = divmod(best_delta, 3600)
    m, sec = divmod(rem, 60)
    compact = f"{h}h {m:02d}m" if h else (f"{m}m {sec:02d}s" if m < 10 else f"{m}m")
    icon = "▶" if best_action == "Start" else "⏸"
    return icon, compact, f"{best_action} at {best_hhmm} (in {compact})"


def fmt_next_schedule_start(sched: dict | None, now_hm: str = "") -> str:
    """Return the next enabled start HH:MM across schedule slots, or ''."""
    if not sched or not sched.get("enabled"):
        return ""
    raw_slots = sched.get("slots")
    slots = [s for s in raw_slots if isinstance(s, dict)] if isinstance(raw_slots, list) and raw_slots else []
    if not slots and (sched.get("start_at") or sched.get("pause_at")):
        slots = [{"enabled": True, "start_at": sched.get("start_at", ""), "pause_at": sched.get("pause_at", "")}]
    starts: list[str] = []
    for s in slots:
        if s.get("enabled") is False:
            continue
        st = str(s.get("start_at") or "").strip()
        if len(st) == 5 and st[2] == ":":
            starts.append(st)
    if not starts:
        return ""
    starts.sort()
    if now_hm:
        for st in starts:
            if st > now_hm:
                return st
    return starts[0]


def fmt_next_schedule(sched: dict | None, now_hm: str) -> str:
    if not sched or not sched.get("enabled"):
        return "—"
    raw_slots = sched.get("slots")
    slots = [s for s in raw_slots if isinstance(s, dict)] if isinstance(raw_slots, list) and raw_slots else []
    if not slots and (sched.get("start_at") or sched.get("pause_at")):
        slots = [{"enabled": True, "start_at": sched.get("start_at", ""), "pause_at": sched.get("pause_at", "")}]
    events: list[tuple[str, str]] = []
    for s in slots:
        if s.get("enabled") is False:
            continue
        st = str(s.get("start_at") or "").strip()
        pa = str(s.get("pause_at") or "").strip()
        if st:
            events.append((st, "Start"))
        if pa:
            events.append((pa, "Pause"))
    if not events:
        return "—"
    events.sort(key=lambda item: item[0])
    for hhmm, action in events:
        if hhmm > now_hm:
            return f"{action} at {hhmm}"
    hhmm, action = events[0]
    return f"{action} at {hhmm}"


def fmt_schedule(sched: dict | None, in_sched_pause: bool = False, now_hm: str = "") -> str:
    if not sched or not sched.get("enabled"):
        return "Off"
    raw_slots = sched.get("slots")
    slots = [s for s in raw_slots if isinstance(s, dict)] if isinstance(raw_slots, list) and raw_slots else []
    if not slots and (sched.get("start_at") or sched.get("pause_at")):
        slots = [{"start_at": sched.get("start_at", ""), "pause_at": sched.get("pause_at", "")}]
    if not slots:
        return "Enabled (no times)"
    parts = [
        f"{s.get('start_at') or '—'}–{s.get('pause_at') or '—'}"
        + (" (off)" if s.get("enabled") is False else "")
        for s in slots
    ]
    suffix = " (Off-hours)" if in_sched_pause else " (Active)"
    out = ", ".join(parts) + suffix
    if now_hm:
        nxt = fmt_next_schedule(sched, now_hm)
        if nxt != "—":
            out += f" · Next: {nxt}"
    return out


def state_icon(
    ctrl: dict,
    stream: dict,
    in_sched_pause: bool = False,
    schedule_active: bool = False,
) -> tuple[str, str]:
    """Return (icon, label) for the current stream state."""
    if ctrl.get("running") and not ctrl.get("paused") and not ctrl.get("paused_idle"):
        if schedule_active:
            return "⏰", UI_STATE_SCHEDULE
        if stream.get("running"):
            return "▶️", "Live"
        return "⏳", "Buffering"
    if not ctrl.get("running"):
        if in_sched_pause:
            return "⏰", "Scheduled"
        return "⛔", "Idle"
    if ctrl.get("paused"):
        if in_sched_pause or schedule_active:
            return "⏰", UI_STATE_SCHEDULE_PAUSED
        return "⏸", "Paused"
    if ctrl.get("paused_idle") and schedule_active:
        return "⏰", "Schedule • Sleeping"
    if ctrl.get("paused_idle") and in_sched_pause:
        return "⏰", "Scheduled • Sleeping"
    if in_sched_pause:
        return "⏰", "Scheduled"
    return "💤", "Sleeping"
