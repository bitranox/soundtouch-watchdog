"""``test-alert``: one test message through each configured notifier on its own, and on request a ping.

Before an owner trusts ``serve`` they need proof that each way of alerting really reaches them.
Each notifier gets a message of its own (:func:`~..domain.self_report.compose_test_alert`, naming
the notifier), and every notifier is tried even after one failed. The dead-man heartbeat is pinged
once when asked for.

It touches no state at all: it neither reads the state file nor records notifier health from what
it sent. A delivery through only some notifiers says nothing about the others, and a health record
needs the state lock, so a test run as any user cannot disturb ``serve``; ``serve`` learns a
notifier's health from its own deliveries.

A notifier never raises for a failed delivery (the port's contract), nor does a heartbeat. One that
does all the same is reported as failed, naming only the exception's type (its text may quote a
secret URL), and the notifiers after it are still tried.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.notify import SendOutcome
from ..domain.self_report import compose_test_alert
from ..domain.spoken import ENGLISH, Words
from .delivery import send_in_language

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import tzinfo

    from ..domain.digest import Message
    from .ports import Heartbeat, Notifier, Now

__all__ = ["AlertTrial", "AlertTrialOutcome", "run_alert_trial"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertTrial:
    """What a test message says about where it came from.

    Attributes:
        site: The site's name, shown in the subject.
        host: The name of the host the watchdog runs on.
        tz: The zone the time is shown in; ``None`` for the host's own.
    """

    site: str
    host: str
    tz: tzinfo | None


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertTrialOutcome:
    """What each notifier did with its test message, and what the ping did.

    Attributes:
        outcomes: Each notifier's outcome, by name, in the order they were tried. The outcome
            keeps its own read-only copy.
        heartbeat: The ping's outcome; ``None`` when no ping was asked for.
    """

    outcomes: Mapping[str, SendOutcome]
    heartbeat: SendOutcome | None = None

    def __post_init__(self) -> None:
        """Freeze the outcomes, so what is reported is what was sent."""
        object.__setattr__(self, "outcomes", MappingProxyType(dict(self.outcomes)))

    @property
    def all_delivered(self) -> bool:
        """Every notifier took its message and the ping, when asked for, was answered.

        Examples:
            >>> AlertTrialOutcome(outcomes={"ntfy": SendOutcome.sent()}).all_delivered
            True
            >>> sent = {"ntfy": SendOutcome.sent()}
            >>> AlertTrialOutcome(outcomes=sent, heartbeat=SendOutcome.failed("x")).all_delivered
            False
        """
        heartbeat_ok = self.heartbeat is None or self.heartbeat.ok
        return bool(self.outcomes) and heartbeat_ok and all(outcome.ok for outcome in self.outcomes.values())


def run_alert_trial(
    notifiers: Sequence[Notifier],
    *,
    trial: AlertTrial,
    now: Now,
    heartbeat: Heartbeat | None,
    words: Words = ENGLISH,
) -> AlertTrialOutcome:
    """Send a test message through each notifier, then ping the heartbeat if one is given; log one line.

    Args:
        notifiers: The notifiers to try, each under a name of its own.
        trial: What each message says about where it came from.
        now: Stamps each message with the moment it was composed.
        heartbeat: The heartbeat to ping once; ``None`` pings nothing.
        words: What each message is said with.

    Returns:
        Each notifier's outcome and the ping's.
    """
    outcomes = {
        notifier.name: send_in_language(
            partial(_sent, notifier.send),
            compose_test_alert(site=trial.site, host=trial.host, notifier=notifier.name, at=now(), tz=trial.tz),
            words,
            notifier=notifier.name,
        )
        for notifier in notifiers
    }
    pinged = None if heartbeat is None else _pinged(heartbeat)
    outcome = AlertTrialOutcome(outcomes=outcomes, heartbeat=pinged)
    _log(outcome)
    return outcome


def _sent(send: Callable[[Message], SendOutcome], message: Message) -> SendOutcome:
    try:
        return send(message)
    except Exception as exc:
        # The port forbids it; the type alone is named, since the text may quote a secret.
        return SendOutcome.failed(f"the notifier raised {type(exc).__name__}")


def _pinged(heartbeat: Heartbeat) -> SendOutcome:
    try:
        return heartbeat.beat()
    except Exception as exc:
        return SendOutcome.failed(f"the heartbeat raised {type(exc).__name__}")


def _log(outcome: AlertTrialOutcome) -> None:
    # One line: who took the test message and who did not, and why; never the message itself.
    outcomes = outcome.outcomes
    took = sum(sent.ok for sent in outcomes.values())
    heartbeat = outcome.heartbeat
    logger.log(
        logging.INFO if outcome.all_delivered else logging.WARNING,
        "test-alert: %d of %d notifier(s) took the test message",
        took,
        len(outcomes),
        extra={
            "trial_notifiers": {name: "ok" if sent.ok else "failed" for name, sent in outcomes.items()},
            "trial_reasons": {name: sent.reason for name, sent in outcomes.items() if sent.reason is not None},
            "trial_heartbeat": None if heartbeat is None else ("ok" if heartbeat.ok else heartbeat.reason),
        },
    )
