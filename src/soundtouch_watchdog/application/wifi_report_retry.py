"""What a notifier that refused the daily Wi-Fi report is sent at once, and when the report is tried again.

The report rides in the message that carries a pass's alerts, so a notifier that refuses the report
refuses the alerts with it. It is therefore sent the rest of that message without the report in the
same pass, in the time its first send left of its budget (:func:`rest_within`). Only two failed
sends are not followed by that one: a send that used the whole budget up, and one that may have
arrived, whole or at some of its recipients, since they would get the alerts twice. What was in
such a message is settled as after any failed send: it stays owed unless another notifier took it.

Either way the notifier's next message goes without the report. The report is then tried again,
with whatever is due by then, at most once per ``min_interval_s``: a relay that delivers the mail
and loses the reply delivers one copy an hour and not one a pass. A report that could not be built
waits as long, and at least one pass as well, since building it may take its whole budget and every
alert of that pass waits for it.

All of it is kept in memory only and per notifier, whatever day the report is for. A restart
forgets it: the first pass after one tries the report once more.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..domain.floor import MessageFloor

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .delivery import Delivery
    from .floor_gate import Gated

__all__ = ["ReportRetry", "rest_within"]


def rest_within(gated: Gated, delivery: Delivery, *, budgets: Mapping[str, float]) -> dict[str, float]:
    """The notifiers to be sent the rest of their message without the report now, and how long each may take.

    Args:
        gated: What each notifier was sent.
        delivery: What became of it.
        budgets: Each notifier's budget for one pass, in seconds.

    Returns:
        By name, the seconds left of the budget of every notifier that was sent the report, is
        known not to have delivered it to anybody, and has time left.

    Examples:
        >>> from soundtouch_watchdog.application.delivery import Delivery
        >>> from soundtouch_watchdog.application.floor_gate import FloorKind, Gated
        >>> from soundtouch_watchdog.domain.notify import SendOutcome
        >>> from soundtouch_watchdog.domain.routing import Routed
        >>> with_report = {"email": Routed(message=None, wifi_report=True)}
        >>> gated = Gated(routed=with_report, held=frozenset(), kind=FloorKind.MESSAGE)
        >>> refused = Delivery(outcomes={"email": SendOutcome.failed("552")}, spent_s={"email": 2.0})
        >>> rest_within(gated, refused, budgets={"email": 60.0})
        {'email': 58.0}
        >>> rest_within(gated, refused, budgets={"email": 2.0})
        {}
    """
    left = {
        name: budgets[name] - delivery.spent_s.get(name, 0.0)
        for name, outcome in delivery.outcomes.items()
        if gated.routed[name].wifi_report
        and not (outcome.ok or outcome.may_have_arrived or outcome.reached is not None)
    }
    return {name: seconds for name, seconds in left.items() if seconds > 0}


@dataclass(frozen=True, slots=True, kw_only=True)
class _Failed:
    at: int
    # A pass has gone by without the report since, so its message went without waiting for it.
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
        self._refused: dict[str, _Failed] = {}
        self._unbuilt: _Failed | None = None

    def may_have_it(self, carriers: Collection[str], *, now: int) -> frozenset[str]:
        """Those of ``carriers`` the report may be sent to at ``now``; none while it is not to be built.

        Args:
            carriers: The notifiers whose switch for the report is on.
            now: Epoch seconds.

        Examples:
            >>> retry = ReportRetry(interval_s=3600)
            >>> retry.after_pass(refused_by=(), unbuilt=True, at=0)
            >>> retry.after_pass(refused_by=(), at=600)
            >>> [sorted(retry.may_have_it(["email"], now=now)) for now in (600, 3600)]
            [[], ['email']]
        """
        if not self._over(self._unbuilt, now=now):
            return frozenset()
        # A notifier that took it since keeps its old entry, which no longer holds anything back.
        return frozenset(name for name in carriers if self._over(self._refused.get(name), now=now))

    def after_pass(self, *, refused_by: Collection[str], at: int, unbuilt: bool = False) -> None:
        """Learn from one pass's delivery, also from one that sent nothing.

        Args:
            refused_by: The notifiers that were sent the report and did not take it.
            at: Epoch seconds of the delivery.
            unbuilt: The report was to be sent in this pass and could not be built.
        """
        self._refused = {name: replace(failed, sat_out=True) for name, failed in self._refused.items()}
        self._refused |= {name: _Failed(at=at) for name in refused_by}
        if unbuilt:
            self._unbuilt = _Failed(at=at)
        elif self._unbuilt is not None:
            self._unbuilt = replace(self._unbuilt, sat_out=True)

    def _over(self, failed: _Failed | None, *, now: int) -> bool:
        # The messages' own floor rule, a clock set back included.
        if failed is None:
            return True
        return failed.sat_out and MessageFloor(last_sent_at=failed.at).is_open(now, interval_s=self._interval_s)
