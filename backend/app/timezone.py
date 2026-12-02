"""Timezone utilities for Legal Document Review backend.

Centralizes timezone handling to ensure consistency across the system.
All database timestamps are stored in UTC with timezone awareness.
This module provides utilities for timezone conversions and formatting.

Deployment: UTC+7 (Asia/Jakarta, Indonesia timezone).
Python 3.9+ uses zoneinfo (built-in) for timezone handling.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

# Display timezone for the application (UTC+7, Indonesia)
DISPLAY_TIMEZONE = ZoneInfo("Asia/Jakarta")

# UTC timezone (standard)
UTC_TIMEZONE = datetime.UTC


def get_utc_now() -> datetime.datetime:
    """Return current time in UTC as timezone-aware datetime."""
    return datetime.datetime.now(UTC_TIMEZONE)


def get_display_now() -> datetime.datetime:
    """Return current time in display timezone (UTC+7) as timezone-aware datetime."""
    return datetime.datetime.now(DISPLAY_TIMEZONE)


def to_display_timezone(dt: datetime.datetime | None) -> datetime.datetime | None:
    """Convert a UTC datetime to display timezone (UTC+7).

    Args:
        dt: A datetime object (typically in UTC).

    Returns:
        The same point in time, adjusted to display timezone (UTC+7).
        Returns None if input is None.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        # Assume UTC if no timezone info
        dt = dt.replace(tzinfo=UTC_TIMEZONE)
    return dt.astimezone(DISPLAY_TIMEZONE)


def to_utc(dt: datetime.datetime | None) -> datetime.datetime | None:
    """Convert a datetime to UTC.

    Args:
        dt: A datetime object (timezone-aware or naive).

    Returns:
        The same point in time, adjusted to UTC.
        Returns None if input is None.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        # Assume UTC if no timezone info
        dt = dt.replace(tzinfo=UTC_TIMEZONE)
    return dt.astimezone(UTC_TIMEZONE)


def format_display(dt: datetime.datetime | None, fmt: str = "%d %b %Y, %H:%M:%S") -> str:
    """Format a datetime for display in the application timezone (UTC+7).

    Args:
        dt: A datetime object (typically in UTC).
        fmt: strftime format string (default: "15 Jan 2024, 17:30:45").

    Returns:
        Formatted datetime string in display timezone.
        Returns "-" if input is None.
    """
    if dt is None:
        return "-"
    display_dt = to_display_timezone(dt)
    if display_dt is None:
        return "-"
    return display_dt.strftime(fmt)


def format_display_date(dt: datetime.datetime | None) -> str:
    """Format a datetime as date only in display timezone.

    Args:
        dt: A datetime object (typically in UTC).

    Returns:
        Formatted date string (e.g., "15 Jan 2024").
        Returns "-" if input is None.
    """
    return format_display(dt, "%d %b %Y")


def format_display_time(dt: datetime.datetime | None) -> str:
    """Format a datetime as time only in display timezone.

    Args:
        dt: A datetime object (typically in UTC).

    Returns:
        Formatted time string (e.g., "17:30:45").
        Returns "-" if input is None.
    """
    return format_display(dt, "%H:%M:%S")
