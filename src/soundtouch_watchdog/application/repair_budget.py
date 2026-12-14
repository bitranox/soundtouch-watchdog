"""The wall-time budget a repair step spends: the clock repair's and the account repair's alike.

A step starts each read, lookup and call only while what is left covers it at its own bound, so
the step ends inside its budget as long as each ends inside its own bound.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["RepairBudget", "TimedPorts"]


class TimedPorts(Protocol):
    """The ports of a live repair, as far as its budget needs them: the clock it is measured on."""

    @property
    def monotonic(self) -> Callable[[], float]:
        """The clock the repair budget is measured on."""
        ...


@dataclass(frozen=True, slots=True)
class RepairBudget:
    """Seconds of wall time a step may still spend, measured on ``monotonic``.

    Attributes:
        ends_at: When the budget ends, on ``monotonic``.
        monotonic: The clock it is measured on.
    """

    ends_at: float
    monotonic: Callable[[], float]

    @classmethod
    def after(cls, seconds: float, *, monotonic: Callable[[], float]) -> RepairBudget:
        """A budget of ``seconds`` from now.

        Examples:
            >>> RepairBudget.after(30, monotonic=lambda: 100.0).ends_at
            130.0
        """
        return cls(ends_at=monotonic() + seconds, monotonic=monotonic)

    @classmethod
    def for_ports(cls, seconds: float, ports: TimedPorts | None) -> RepairBudget:
        """A budget of ``seconds`` from now, on the ports' clock; ``time.monotonic`` without ports.

        A step without ports runs dry runs only, and its budget still bounds its reads.

        Examples:
            >>> RepairBudget.for_ports(30, None).monotonic is time.monotonic
            True
        """
        return cls.after(seconds, monotonic=time.monotonic if ports is None else ports.monotonic)

    def left(self) -> float:
        """The seconds still left.

        Examples:
            >>> RepairBudget(ends_at=130.0, monotonic=lambda: 100.0).left()
            30.0
        """
        return self.ends_at - self.monotonic()

    def covers(self, seconds: float) -> bool:
        """Is at least ``seconds`` left?

        Examples:
            >>> RepairBudget(ends_at=130.0, monotonic=lambda: 100.0).covers(30)
            True
        """
        return self.left() >= seconds
