"""Datetime parsing and formatting. Stored timestamps are UTC ISO-8601."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from xpulse.errors import XPulseError

_FORMATS = (
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%d %H:%M%z",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y",
    "%a %b %d %H:%M:%S %z %Y",
)


def ensure_aware(value: datetime, *, tz: ZoneInfo | None = None) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz or timezone.utc)
    return value.astimezone(timezone.utc)


def to_utc_iso(value: datetime) -> str:
    value = ensure_aware(value).replace(microsecond=0)
    return value.isoformat()


def parse_datetime(value: str, *, tz: ZoneInfo | None = None) -> datetime:
    """Parse an API, CSV, or ISO timestamp. Naive values use `tz` or UTC."""
    text = value.strip()
    if not text:
        raise XPulseError("Missing a datetime value.")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # "2026-02-01 15:00 +0000" -> space before offset becomes compatible.
    text = re.sub(r"\s+([+-]\d{4})$", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
        for fmt in _FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            raise XPulseError(f"Could not parse datetime: {value!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz or timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_timezone(name: str | None) -> ZoneInfo:
    label = (name or "UTC").strip() or "UTC"
    try:
        return ZoneInfo(label)
    except ZoneInfoNotFoundError as exc:
        raise XPulseError(
            f"Unknown timezone {label!r}. Use an IANA name such as America/Los_Angeles."
        ) from exc


def timezone_label(tz) -> str:
    """IANA name when the zone has one, otherwise UTC for the stdlib UTC singleton."""
    key = getattr(tz, "key", None)
    if isinstance(key, str) and key:
        return key
    if tz is timezone.utc:
        return "UTC"
    return str(tz)


def format_local(value: datetime, tz: ZoneInfo, *, seconds: bool = False) -> str:
    local = ensure_aware(value).astimezone(tz)
    pattern = "%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M"
    name = local.tzname() or timezone_label(tz)
    return f"{local.strftime(pattern)} {name}"


def day_name(dow: int) -> str:
    return ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[dow]


def parse_period(spec: str, *, now: datetime, tz: ZoneInfo) -> tuple[datetime, datetime, str]:
    """Return a half-open UTC interval [start, end) and a display label.

    `7d` is a rolling window ending at `now`. `YYYY-MM-DD:YYYY-MM-DD` is inclusive
    of both calendar dates in `tz`.
    """
    text = spec.strip()
    rolling = re.fullmatch(r"(\d+)d", text)
    if rolling:
        days = int(rolling.group(1))
        if days < 1 or days > 3650:
            raise XPulseError("A rolling period must be between 1 and 3650 days.")
        end = ensure_aware(now)
        start = end - timedelta(days=days)
        return start, end, f"last {days} days"
    bounded = re.fullmatch(r"(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})", text)
    if not bounded:
        raise XPulseError("Use a period like 7d, 30d, or 2026-01-01:2026-01-07.")
    try:
        start_day = date.fromisoformat(bounded.group(1))
        end_day = date.fromisoformat(bounded.group(2))
    except ValueError as exc:
        raise XPulseError(f"Invalid period dates in {spec!r}.") from exc
    if end_day < start_day:
        raise XPulseError("Period end date is before the start date.")
    start = datetime(start_day.year, start_day.month, start_day.day, tzinfo=tz)
    end = datetime(end_day.year, end_day.month, end_day.day, tzinfo=tz) + timedelta(days=1)
    return (
        start.astimezone(timezone.utc),
        end.astimezone(timezone.utc),
        f"{start_day.isoformat()} to {end_day.isoformat()}",
    )
