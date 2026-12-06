"""Datetime parsing and formatting. Stored timestamps are UTC ISO-8601."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from xpulse.errors import XPulseError

# (strptime pattern, precision). English month names in X's export are parsed
# separately so the result does not depend on the process locale.
_FORMATS = (
    ("%Y-%m-%dT%H:%M:%S.%f%z", "datetime"),
    ("%Y-%m-%dT%H:%M:%S%z", "datetime"),
    ("%Y-%m-%d %H:%M:%S%z", "datetime"),
    ("%Y-%m-%d %H:%M%z", "datetime"),
    ("%Y-%m-%d %H:%M:%S", "datetime"),
    ("%Y-%m-%d %H:%M", "datetime"),
    ("%Y-%m-%d %I:%M:%S %p", "datetime"),
    ("%Y-%m-%d %I:%M %p", "datetime"),
    ("%Y-%m-%d", "date"),
    ("%Y/%m/%d %H:%M:%S", "datetime"),
    ("%Y/%m/%d %H:%M", "datetime"),
    ("%Y/%m/%d %I:%M:%S %p", "datetime"),
    ("%Y/%m/%d %I:%M %p", "datetime"),
    ("%Y/%m/%d", "date"),
    ("%m/%d/%Y %H:%M:%S", "datetime"),
    ("%m/%d/%Y %H:%M", "datetime"),
    ("%m/%d/%Y %I:%M:%S %p", "datetime"),
    ("%m/%d/%Y %I:%M %p", "datetime"),
    ("%m/%d/%Y", "date"),
    ("%a %b %d %H:%M:%S %z %Y", "datetime"),
)

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
# "Wed, Dec 03, 2025" and "Dec 03, 2025", with an optional 12-hour or 24-hour time.
_EXPORT_DATE = re.compile(
    r"^(?:[A-Za-z]{3},?\s+)?([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{4})"
    r"(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([AaPp][Mm]))?)?$"
)


def ensure_aware(value: datetime, *, tz: ZoneInfo | None = None) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz or timezone.utc)
    return value.astimezone(timezone.utc)


def to_utc_iso(value: datetime) -> str:
    value = ensure_aware(value).replace(microsecond=0)
    return value.isoformat()


def calendar_day(value: str) -> str | None:
    """Return YYYY-MM-DD when the source is a calendar day with no clock time."""
    text = value.strip()
    exported = _parse_export_date(text)
    if exported is not None:
        parsed, precision = exported
        if precision != "date":
            return None
        return f"{parsed.year:04d}-{parsed.month:02d}-{parsed.day:02d}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    if re.fullmatch(r"\d{4}/\d{2}/\d{2}", text):
        year, month, day = (int(part) for part in text.split("/"))
        return f"{year:04d}-{month:02d}-{day:02d}"
    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", text):
        month, day, year = (int(part) for part in text.split("/"))
        return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def parse_datetime(value: str, *, tz: ZoneInfo | None = None) -> datetime:
    """Parse an API, CSV, or ISO timestamp. Naive values use `tz` or UTC."""
    parsed, _precision = parse_timestamp(value, tz=tz)
    return parsed


def parse_timestamp(value: str, *, tz: ZoneInfo | None = None) -> tuple[datetime, str]:
    """Return a UTC datetime and ``date`` or ``datetime``.

    ``date`` means the source had a calendar day and no clock time. Those rows
    must not be treated as midnight posts.
    """
    text = value.strip()
    if not text:
        raise XPulseError("Missing a datetime value.")
    exported = _parse_export_date(text)
    if exported is not None:
        parsed, precision = exported
    else:
        parsed, precision = _parse_generic(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz or timezone.utc)
    return parsed.astimezone(timezone.utc), precision


def _parse_export_date(text: str) -> tuple[datetime, str] | None:
    match = _EXPORT_DATE.match(text.strip())
    if match is None:
        return None
    month = _MONTHS.get(match.group(1).lower())
    if month is None:
        return None
    day = int(match.group(2))
    year = int(match.group(3))
    if match.group(4) is None:
        try:
            return datetime(year, month, day), "date"
        except ValueError:
            return None
    hour = int(match.group(4))
    minute = int(match.group(5))
    second = int(match.group(6) or 0)
    ampm = match.group(7)
    if ampm:
        hour = _hour_12_to_24(hour, ampm)
    try:
        return datetime(year, month, day, hour, minute, second), "datetime"
    except ValueError:
        return None


def _hour_12_to_24(hour: int, ampm: str) -> int:
    if not 1 <= hour <= 12:
        raise ValueError(hour)
    afternoon = ampm.lower() == "pm"
    if hour == 12:
        return 12 if afternoon else 0
    return hour + 12 if afternoon else hour


def _parse_generic(text: str) -> tuple[datetime, str]:
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = re.sub(r"\s+([+-]\d{4})$", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
        precision = "datetime"
        for fmt, kind in _FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)
            except ValueError:
                continue
            precision = kind
            break
        if parsed is None:
            raise XPulseError(f"Could not parse datetime: {text!r}") from None
        return parsed, precision
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return parsed, "date"
    return parsed, "datetime"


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
