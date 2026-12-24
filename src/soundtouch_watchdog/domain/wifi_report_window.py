"""The days a report asked for on the command line covers: whole local days, the first one perhaps cut."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Final

from .wifi import HOUR_S
from .wifi_report import day_windows

if TYPE_CHECKING:
    from datetime import date

    from .wifi_report import DayWindow

__all__ = ["REPORT_DAYS_MAX", "SinceRefusedError", "windows_since", "yesterday"]

#: The most days one report covers: the longest a sample is kept (``retention_days``).
REPORT_DAYS_MAX: Final = 365


class SinceRefusedError(ValueError):
    """The start asked for gives no window: no date, not before today, or too far back."""


def yesterday(now: int, *, tz: tzinfo | None) -> date:
    """The last complete local day at ``now``.

    Examples:
        >>> from datetime import UTC
        >>> str(yesterday(86_400, tz=UTC))
        '1970-01-01'
    """
    return datetime.fromtimestamp(now, tz=tz).date() - timedelta(days=1)


def windows_since(text: str, *, now: int, tz: tzinfo | None) -> tuple[DayWindow, ...]:
    """The days from ``text`` up to today's midnight, oldest first.

    A time cuts the first day, at the full hour it falls in: the report's cells are hours.

    Args:
        text: An ISO date, or an ISO date and time; read in ``tz`` unless it names its own offset.
        now: Epoch seconds.
        tz: The zone the days are cut in; ``None`` for the host's own.

    Returns:
        One window per day.

    Raises:
        SinceRefusedError: ``text`` is no such date, is not before today's midnight, or lies more
            than :data:`REPORT_DAYS_MAX` days back.

    Examples:
        >>> from datetime import UTC
        >>> now = int(datetime(2026, 12, 5, 9, tzinfo=UTC).timestamp())
        >>> [(str(w.day), w.hours) for w in windows_since("2026-12-03T22:30", now=now, tz=UTC)]
        [('2026-12-03', 2), ('2026-12-04', 24)]
    """
    since = _moment(text, tz)
    last = yesterday(now, tz=tz)
    first = datetime.fromtimestamp(since, tz=tz).date()
    days = (last - first).days + 1
    if days < 1:
        raise SinceRefusedError(f"{text!r} is not before today: the report ends at today's midnight")
    if days > REPORT_DAYS_MAX:
        raise SinceRefusedError(f"{text!r} is more than {REPORT_DAYS_MAX} days back")
    cut, *rest = day_windows(last, days=days, tz=tz)
    return (replace(cut, start=cut.start + (since - cut.start) // HOUR_S * HOUR_S), *rest)


def _moment(text: str, tz: tzinfo | None) -> int:
    try:
        read = datetime.fromisoformat(text)
        moment = read if read.tzinfo is not None else read.replace(tzinfo=tz)
        since = int(moment.timestamp())
        datetime.fromtimestamp(since, tz=tz)
    except ValueError, OverflowError, OSError:
        # A date near either end of the calendar has no timestamp on every platform.
        raise SinceRefusedError(f"{text!r} is no ISO date such as 2026-12-01 or 2026-12-01T14:00") from None
    return since
