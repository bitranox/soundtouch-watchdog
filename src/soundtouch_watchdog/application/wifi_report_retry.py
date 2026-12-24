"""When ``serve`` tries the daily Wi-Fi report again, so that a report that fails never costs an alert.

The report rides in the message that carries a pass's alerts. A notifier that refuses the message
because of the report would refuse the alerts with it on every pass, so after a failed send the
notifier's next message goes without the report. The report is then tried again, with whatever is
due by then, at most once per ``min_interval_s``: a relay that delivers the mail and loses the reply
delivers one copy an hour and not one a pass. A report that could not be built waits as long, since
building it may take its whole budget and every alert of that pass waits for it.

All of it is kept in memory only and per notifier, whatever day the report is for. A restart
forgets it: the first pass after one tries the report once more.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..domain.floor import MessageFloor

if TYPE_CHECKING:
    from collections.abc import Collection

__all__ = ["ReportRetry"]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Refused:
    at: int
    # A pass has gone by without the report since, so what the notifier was owed could go alone.
    sat_out: bool = False


class ReportRetry:
    """Which notifiers may be sent the report now, by what became of the last tries.

    Examples:
        >>> retry = ReportRetry(interval_s=3600)
        >>> retry.after_pass(refused_by={"email"}, at=0)
        >>> retry.may_have_it(["email", "ntfy"], now=7200)
        frozenset({'ntfy'})
        >>> retry.after_pass(refused_by=(), at=600)
        >>> [sorted(retry.may_have_it(["email"], now=now)) for now in (3599, 3600)]
        [[], ['email']]
    """

    def __init__(self, *, interval_s: int) -> None:
        """Start with nothing refused.

        Args:
            interval_s: The least time between two tries; 0 leaves out one pass and no more.
        """
        self._interval_s = interval_s
        self._refused: dict[str, _Refused] = {}
        self._unbuilt_at: int | None = None

    def may_have_it(self, carriers: Collection[str], *, now: int) -> frozenset[str]:
        """Those of ``carriers`` the report may be sent to at ``now``; none while it is not to be built.

        Args:
            carriers: The notifiers whose switch for the report is on.
            now: Epoch seconds.

        Examples:
            >>> retry = ReportRetry(interval_s=3600)
            >>> retry.not_built(at=0)
            >>> [sorted(retry.may_have_it(["email"], now=now)) for now in (600, 3600)]
            [[], ['email']]
        """
        if not self._waited(self._unbuilt_at, now=now):
            return frozenset()
        return frozenset(name for name in carriers if self._open_to(name, now=now))

    def not_built(self, *, at: int) -> None:
        """The report could not be built at ``at``."""
        self._unbuilt_at = at

    def after_pass(self, *, refused_by: Collection[str], at: int) -> None:
        """Learn from one pass's delivery, also from one that sent nothing.

        Args:
            refused_by: The notifiers that were sent the report and did not take it.
            at: Epoch seconds of the delivery.
        """
        self._refused = {name: replace(refused, sat_out=True) for name, refused in self._refused.items()}
        self._refused |= {name: _Refused(at=at) for name in refused_by}

    def _open_to(self, name: str, *, now: int) -> bool:
        # A notifier that took it since keeps its old entry, which no longer holds anything back.
        refused = self._refused.get(name)
        return refused is None or (refused.sat_out and self._waited(refused.at, now=now))

    def _waited(self, since: int | None, *, now: int) -> bool:
        # The messages' own floor rule, a clock set back included.
        return MessageFloor(last_sent_at=since).is_open(now, interval_s=self._interval_s)
