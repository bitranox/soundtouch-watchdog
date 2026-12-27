"""Deliver one message through every configured notifier (plan decision 9).

Delivered means at least one notifier took the message: an owner reached once is an owner told. A
notifier that reached some of its recipients took it too; the log names it, and nothing is sent again.
Every notifier is tried every time, even after one took the message, because a notifier's health
is learnt only by sending through it, and a notifier that keeps failing is itself a finding
(:func:`~soundtouch_watchdog.domain.notify.notifier_findings`), sent through the ones that work.
There is no retry inside a delivery: the next pass sends what is still due, and the
``notifier-failing`` streak is what reports a notifier that never recovers. The one second send of
a pass is not a retry of the same message: a notifier that refused a message with the daily Wi-Fi
report is sent the rest of it alone (:mod:`.wifi_report_retry`), in what its first send left of its
budget, and :meth:`Delivery.then` makes the two one delivery with one outcome per notifier.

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
import time
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.notify import SendOutcome
from ..domain.spoken import ENGLISH, Words
from ..domain.spoken_message import Spoken, spoken
from ..domain.text import scrubbed_traceback

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from ..domain.digest import Message
    from .ports import Notifier

__all__ = ["Delivery", "deliver", "deliver_each", "send_in_language"]

logger = logging.getLogger(__name__)

_OK = "ok"
_FAILED = "failed"
_PARTLY = "partly"


@dataclass(frozen=True, slots=True)
class Delivery:
    """What every notifier did with one message.

    Attributes:
        outcomes: Each notifier's outcome, by notifier name, in the order they were sent through.
            The delivery keeps its own read-only copy.
        spent_s: How long each notifier's send took, by notifier name; read-only as well.
    """

    outcomes: Mapping[str, SendOutcome]
    spent_s: Mapping[str, float] = MappingProxyType({})

    def __post_init__(self) -> None:
        """Freeze the outcomes, so what was recorded is what was sent."""
        object.__setattr__(self, "outcomes", MappingProxyType(dict(self.outcomes)))
        object.__setattr__(self, "spent_s", MappingProxyType(dict(self.spent_s)))

    def then(self, later: Delivery) -> Delivery:
        """This delivery and a ``later`` one of the same pass as one: the later outcome of a notifier counts.

        Examples:
            >>> refused = {"email": SendOutcome.failed("552"), "ntfy": SendOutcome.sent()}
            >>> first = Delivery(outcomes=refused, spent_s={"email": 2.0, "ntfy": 1.0})
            >>> both = first.then(Delivery(outcomes={"email": SendOutcome.sent()}, spent_s={"email": 0.5}))
            >>> list(both.outcomes), both.all_delivered, dict(both.spent_s)
            (['email', 'ntfy'], True, {'email': 2.5, 'ntfy': 1.0})
        """
        spent = {name: self.spent_s.get(name, 0.0) + s for name, s in later.spent_s.items()}
        return Delivery(outcomes={**self.outcomes, **later.outcomes}, spent_s={**self.spent_s, **spent})

    @property
    def delivered(self) -> bool:
        """At least one notifier took the message (decision 9)."""
        return any(outcome.delivered for outcome in self.outcomes.values())

    @property
    def all_delivered(self) -> bool:
        """Every notifier took the message for all its recipients; ``False`` when there was none to take it."""
        return bool(self.outcomes) and all(outcome.ok for outcome in self.outcomes.values())


def deliver_each(
    messages: Mapping[str, Message],
    notifiers: Sequence[Notifier],
    *,
    within_s: Mapping[str, float] = MappingProxyType({}),
    monotonic: Callable[[], float] = time.monotonic,
    words: Words = ENGLISH,
) -> Delivery:
    """Send each notifier named in ``messages`` its own message; the others are not tried.

    Args:
        messages: The message for each notifier that is sent one, by notifier name.
        notifiers: Every configured notifier; their names must be unique.
        within_s: The longest a notifier's send may take where that is less than its budget, by
            notifier name.
        monotonic: The clock each send is timed on.
        words: What the messages, all in English, are said with on their way out.

    Returns:
        Each tried notifier's outcome and how long it took, in configuration order.

    Raises:
        ValueError: Two notifiers share a name: the name keys the health and names the
            ``notifier-failing`` subject, so they would share both.
    """
    _check_unique(notifiers)
    outcomes: dict[str, SendOutcome] = {}
    spent_s: dict[str, float] = {}
    for notifier in notifiers:
        name = notifier.name
        if name not in messages:
            continue
        started = monotonic()
        send = partial(_sent, notifier, within_s=within_s.get(name))
        outcomes[name] = send_in_language(send, messages[name], words, notifier=name)
        spent_s[name] = monotonic() - started
    delivery = Delivery(outcomes=outcomes, spent_s=spent_s)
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


def send_in_language(
    send: Callable[[Message], SendOutcome], message: Message, words: Words, *, notifier: str
) -> SendOutcome:
    """Send ``message`` in the owner's language, and log how much of it no translation was found for.

    Args:
        send: Sends the message it is given.
        message: The message, in English.
        words: What it is said with.
        notifier: The notifier it is for, named in the log.

    Returns:
        What ``send`` answers.
    """
    told = _in_language(message, words, notifier=notifier)
    try:
        return send(told.message)
    finally:
        # Only now: a page's labels are said while the page is written.
        _log_left(told, notifier=notifier)


def _in_language(message: Message, words: Words, *, notifier: str) -> Spoken:
    # In English when it goes wrong: an alert is never lost to its language.
    try:
        return spoken(message, words)
    except Exception as exc:
        raised = type(exc).__name__
        logger.error(
            "the message to %s could not be put into %s (%s) and is sent in English",
            notifier,
            words.language.value,
            raised,
            extra={"delivery_notifier": notifier, "delivery_traceback": scrubbed_traceback(exc)},
        )
        return Spoken(message)


def _log_left(told: Spoken, *, notifier: str) -> None:
    if told.words is not None and told.left:
        logger.info(
            "%d text(s) of the message to %s have no translation into %s and are sent in English",
            told.left,
            notifier,
            told.words.language.value,
            extra={"delivery_notifier": notifier, "delivery_untranslated": told.left},
        )


def _check_unique(notifiers: Sequence[Notifier]) -> None:
    names = [notifier.name for notifier in notifiers]
    shared = sorted({name for name in names if names.count(name) > 1})
    if shared:
        raise ValueError(f"notifier names must be unique: {', '.join(shared)}")


def _sent(notifier: Notifier, message: Message, *, within_s: float | None) -> SendOutcome:
    # One notifier that raises must not keep the message from the ones after it.
    try:
        return notifier.send(message, within_s=within_s)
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
    took = sum(outcome.delivered for outcome in outcomes.values())
    logger.log(
        logging.INFO if delivery.all_delivered else logging.WARNING,
        "delivery: %d of %d notifier(s) took the message",
        took,
        len(outcomes),
        extra={
            "delivery_notifiers": {name: _how(outcome) for name, outcome in outcomes.items()},
            "delivery_reasons": {name: o.reason for name, o in outcomes.items() if o.reason is not None},
            "delivery_delivered": delivery.delivered,
            "delivery_all": delivery.all_delivered,
        },
    )
    for name, outcome in outcomes.items():
        if outcome.reached is not None:
            # Nothing is sent again to the missing recipients, so this line is what says so.
            logger.warning(
                "delivery: %s reached %d of %d recipients and counts as delivered; "
                "the others are not sent it again: %s",
                name,
                outcome.reached.count,
                outcome.reached.of,
                outcome.reason,
                extra={"delivery_notifier": name, "delivery_reached": outcome.reached.count},
            )


def _how(outcome: SendOutcome) -> str:
    if outcome.ok:
        return _OK
    return _PARTLY if outcome.delivered else _FAILED
