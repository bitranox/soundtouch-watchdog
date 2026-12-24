"""When a daily Wi-Fi report is owed, and for which day.

A report covers the complete local days up to yesterday. It is due from ``report_at`` on, and one
delivered report settles its day and every day before it: after days without one, only the latest is
sent. The state keeps the last day settled. Without one (sampling was just switched on), the latest
day already due counts as settled and nothing is sent, so the first report comes at the next
``report_at``.

A settled day stays settled when its time of day comes again: ``report_at`` or the time zone moved
later the same day, or a clock that was some hours behind and is set right. Only a record later than
yesterday was made while the host's clock ran ahead, since no report covers a day that is not over;
it is taken back like a missing one, or no report would come until the clock caught up with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

__all__ = ["ReportDue", "ReportTime"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportDue:
    """What a pass owes.

    Attributes:
        day: The day to report, or ``None`` when no report is owed.
        settle: The day to record as settled without a report, or ``None`` to leave the record.
    """

    day: date | None = None
    settle: date | None = None


@dataclass(frozen=True, slots=True)
class ReportTime:
    """The time of day a report is due.

    Attributes:
        at: The time of day.
        tz: The zone it is read in; ``None`` for the host's own.
    """

    at: time
    tz: tzinfo | None

    def latest(self, now: int) -> date:
        """The latest day whose report is due at ``now``: yesterday, or the day before until ``at``.

        Examples:
            >>> from datetime import UTC
            >>> noon = int(datetime(2026, 12, 5, 12, tzinfo=UTC).timestamp())
            >>> str(ReportTime(time(7), UTC).latest(noon)), str(ReportTime(time(13), UTC).latest(noon))
            ('2026-12-04', '2026-12-03')
        """
        today = self._today(now)
        # As a moment, not as a wall time: on the day the clock is set back an hour comes twice.
        opens = datetime.combine(today, self.at, tzinfo=self.tz).timestamp()
        return today - timedelta(days=1 if now >= opens else 2)

    def _today(self, now: int) -> date:
        return datetime.fromtimestamp(now, tz=self.tz).date()

    def due(self, settled: date | None, *, now: int) -> ReportDue:
        """What is owed at ``now``.

        Args:
            settled: The last day settled, from the state; ``None`` when none ever was.
            now: Epoch seconds.

        Returns:
            The day to report, or the day to settle without a report, or neither.

        Examples:
            >>> from datetime import UTC
            >>> noon = int(datetime(2026, 12, 5, 12, tzinfo=UTC).timestamp())
            >>> seven = ReportTime(time(7), UTC)
            >>> seven.due(date(2026, 12, 1), now=noon)
            ReportDue(day=datetime.date(2026, 12, 4), settle=None)
            >>> seven.due(None, now=noon)
            ReportDue(day=None, settle=datetime.date(2026, 12, 4))
            >>> seven.due(date(2026, 12, 4), now=noon)
            ReportDue(day=None, settle=None)
            >>> ReportTime(time(13), UTC).due(date(2026, 12, 4), now=noon)
            ReportDue(day=None, settle=None)
        """
        latest = self.latest(now)
        yesterday = self._today(now) - timedelta(days=1)
        if settled is None or settled > yesterday:
            return ReportDue(settle=latest)
        return ReportDue(day=latest) if settled < latest else ReportDue()
