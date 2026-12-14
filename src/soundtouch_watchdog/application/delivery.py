"""Deliver one message through every configured notifier (plan decision 9).

Delivered means at least one notifier took the message: an owner reached once is an owner told.
Every notifier is tried every time, even after one took the message, because a notifier's health
is learnt only by sending through it, and a notifier that keeps failing is itself a finding
(:func:`~soundtouch_watchdog.domain.notify.notifier_findings`), sent through the ones that work.
There is no retry inside a delivery: the next pass sends what is still due, and the
``notifier-failing`` streak is what reports a notifier that never recovers.

A notifier that raises (which the port forbids: only a programming error does) is a failed
outcome naming the exception's type alone, since its text may quote a URL or a secret; it is
logged at ERROR with its traceback (every URL cut to its host, as serve's own failing-pass
traceback is scrubbed, since logging's own ``exc_info`` would carry the raw text into every
handler and structured backend), and every notifier after it is still tried.

The delivery is recorded by the caller, under the state lock taken again, over the state as it
loads then: the alert keys with ``record_delivery`` and the health with
``loaded.notifier_health.after(delivery.outcomes, configured=<every configured notifier's name>)``.
A :class:`Delivery` carries only the outcomes, so that is the one way to record the health.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.notify import SendOutcome
from ..domain.text import scrubbed_traceback

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from ..domain.digest import Message
    from .ports import Notifier

__all__ = ["Delivery", "deliver", "deliver_each"]

logger = logging.getLogger(__name__)

_OK = "ok"
_FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Delivery:
    """What every notifier did with one message.

    Attributes:
        outcomes: Each notifier's outcome, by notifier name, in the order they were sent through.
            The delivery keeps its own read-only copy.
    """

    outcomes: Mapping[str, SendOutcome]

    def __post_init__(self) -> None:
        """Freeze the outcomes, so what was recorded is what was sent."""
        object.__setattr__(self, "outcomes", MappingProxyType(dict(self.outcomes)))

    @property
    def delivered(self) -> bool:
        """At least one notifier took the message (decision 9)."""
        return any(outcome.ok for outcome in self.outcomes.values())

    @property
    def all_delivered(self) -> bool:
        """Every notifier took the message; ``False`` when there was none to take it."""
        return bool(self.outcomes) and all(outcome.ok for outcome in self.outcomes.values())


def deliver_each(messages: Mapping[str, Message], notifiers: Sequence[Notifier]) -> Delivery:
    """Send each notifier named in ``messages`` its own message; the others are not tried.

    Args:
        messages: The message for each notifier that is sent one, by notifier name.
        notifiers: Every configured notifier; their names must be unique.

    Returns:
        Each tried notifier's outcome, in configuration order.

    Raises:
        ValueError: Two notifiers share a name: the name keys the health and names the
            ``notifier-failing`` subject, so they would share both.
    """
    _check_unique(notifiers)
    outcomes = {n.name: _sent(n, messages[n.name]) for n in notifiers if n.name in messages}
    delivery = Delivery(outcomes=outcomes)
    _log(delivery)
    return delivery


def deliver(message: Message, notifiers: Sequence[Notifier]) -> Delivery:
    """Send ``message`` through every notifier (:func:`deliver_each` with one message for all).

    Args:
        message: The message to send.
        notifiers: The notifiers to send through, each under a name of its own.

    Returns:
        Each notifier's outcome, and so whether the message was delivered.

    Raises:
        ValueError: Two notifiers share a name.
    """
    return deliver_each({notifier.name: message for notifier in notifiers}, notifiers)


def _check_unique(notifiers: Sequence[Notifier]) -> None:
    names = [notifier.name for notifier in notifiers]
    shared = sorted({name for name in names if names.count(name) > 1})
    if shared:
        raise ValueError(f"notifier names must be unique: {', '.join(shared)}")


def _sent(notifier: Notifier, message: Message) -> SendOutcome:
    # One notifier that raises must not keep the message from the ones after it.
    try:
        return notifier.send(message)
    except Exception as exc:
        raised = type(exc).__name__
        logger.error(
            "notifier %s raised %s instead of answering with an outcome; the others are still tried",
            notifier.name,
            raised,
            extra={
                "delivery_notifier": notifier.name,
                "delivery_raised": raised,
                "delivery_traceback": scrubbed_traceback(exc),
            },
        )
        return SendOutcome.failed(f"the notifier raised {raised}")


def _log(delivery: Delivery) -> None:
    # One line per delivery: who took it and who did not, and why. The message itself (subject
    # and body) stays out: it is the owner's, not the log's.
    outcomes = delivery.outcomes
    took = sum(outcome.ok for outcome in outcomes.values())
    logger.log(
        logging.INFO if delivery.all_delivered else logging.WARNING,
        "delivery: %d of %d notifier(s) took the message",
        took,
        len(outcomes),
        extra={
            "delivery_notifiers": {name: _OK if outcome.ok else _FAILED for name, outcome in outcomes.items()},
            "delivery_reasons": {name: o.reason for name, o in outcomes.items() if o.reason is not None},
            "delivery_delivered": delivery.delivered,
            "delivery_all": delivery.all_delivered,
        },
    )
