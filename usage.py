"""Counts this PC's Gemini requests per model per day, to show roughly how many are left.

Gemini doesn't report the remaining quota, so this is our own count against the free-tier
daily limits in config.json ("daily_limits"). Google resets the daily quota at midnight
Pacific time, so the day here is the Pacific day. Counts live in usage.json (git-ignored).
"""
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

FILE = Path(__file__).resolve().parent / "usage.json"
_lock = threading.Lock()


def _pacific_offset(utc_now):
    """-7h during US daylight saving (2nd Sunday of March 2:00 to 1st Sunday of November 2:00), else -8h."""
    year = utc_now.year

    def nth_sunday(month, n):
        first = datetime(year, month, 1, tzinfo=timezone.utc)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))

    dst_start = nth_sunday(3, 2) + timedelta(hours=10)  # 2:00 PST = 10:00 UTC
    dst_end = nth_sunday(11, 1) + timedelta(hours=9)    # 2:00 PDT = 09:00 UTC
    return timedelta(hours=-7) if dst_start <= utc_now < dst_end else timedelta(hours=-8)


def pacific_day(utc_now=None):
    utc_now = utc_now or datetime.now(timezone.utc)
    return (utc_now + _pacific_offset(utc_now)).date().isoformat()


def reset_time_local(utc_now=None):
    """When the quota resets (next Pacific midnight), in this PC's local time, e.g. '10:00'."""
    utc_now = utc_now or datetime.now(timezone.utc)
    offset = _pacific_offset(utc_now)
    local_pacific = utc_now + offset
    next_midnight = datetime.combine(local_pacific.date() + timedelta(days=1), datetime.min.time())
    reset_utc = (next_midnight - offset).replace(tzinfo=timezone.utc)
    return reset_utc.astimezone().strftime("%H:%M")


def _load():
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("day") != pacific_day():
        data = {"day": pacific_day(), "models": {}, "limited_at": None}
    return data


def _save(data):
    try:
        FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def record(model):
    """One answered request by `model`."""
    if not model:
        return
    with _lock:
        data = _load()
        data["models"][model] = data["models"].get(model, 0) + 1
        _save(data)


def note_rate_limited():
    """The server answered 429: every model it tried is out of quota (or too fast) right now."""
    with _lock:
        data = _load()
        data["limited_at"] = datetime.now().strftime("%H:%M")
        _save(data)


def summary(limits):
    """{"lines": [...], "left": {model: n or None}, "limited_at": "HH:MM" or None}"""
    with _lock:
        data = _load()
    used = data["models"]
    lines, left = [], {}
    for model in list(limits) + [m for m in used if m not in limits]:
        n = used.get(model, 0)
        limit = limits.get(model)
        left[model] = None if limit is None else max(0, limit - n)
        lines.append(f"{model}: {n} used" + ("" if limit is None else f" · ≈{left[model]} of {limit} left"))
    return {"lines": lines, "left": left, "limited_at": data.get("limited_at")}
