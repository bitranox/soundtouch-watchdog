"""What one send did, and how each notifier has fared across deliveries (plan decision 9).

A notifier never raises for a delivery failure: it answers with a :class:`SendOutcome`, whose
reason is text the notifier built itself, bounded and free of any secret, since it reaches the log,
the state file and, through a ``notifier-failing`` alert, a message that may go to a public ntfy
topic.

A notifier that keeps failing is itself a finding. :class:`NotifierHealth` counts each notifier's
failed deliveries in a row, and :func:`notifier_findings` turns every streak at the policy's
``notifier-failing`` threshold into a finding the alert policy folds like any other. The threshold
counts DELIVERIES, not passes (:attr:`.FindingKind.counted_in_passes`): a pass with nothing due
sends nothing and learns nothing about a notifier.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from .findings import Finding, FindingKind, notifier_subject
from .text import clip, strip_control_characters

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .policy import AlertPolicy

__all__ = ["NotifierHealth", "NotifierStreak", "Reached", "SendOutcome", "notifier_findings"]

#: The most characters of a failure reason kept: it is one line of a log and of an alert.
_REASON_LIMIT = 200
_NO_REASON = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class Reached:
    """How far a send got that did not reach everybody: some of its recipients have the message.

    Attributes:
        count: The recipients the message reached; at least 1.
        of: All its recipients.
    """

    count: int
    of: int


@dataclass(frozen=True, slots=True)
class SendOutcome:
    """What one notifier did with one message.

    Attributes:
        reason: Why the send failed, for all or for some recipients, in one bounded line with no
            secret; ``None`` when it went through.
        reached: The recipients a failed send is known to have reached all the same, which makes it
            a delivered one; ``None`` when it is known of none, or went through.
        may_have_arrived: A failed send that ended without an answer after the message may have
            been handed over (a timeout, a connection that broke), so the owner may have it. What
            is sent again to such a notifier may come twice.
    """

    reason: str | None = None
    reached: Reached | None = None
    may_have_arrived: bool = False

    @property
    def ok(self) -> bool:
        """The notifier took the message, for every recipient."""
        return self.reason is None

    @property
    def delivered(self) -> bool:
        """At least one recipient has the message, so it is not owed any more.

        Sent again until the last recipient took it, it would reach the others with every pass,
        for ever where an address is wrong.

        Examples:
            >>> SendOutcome.failed("550", reached=Reached(count=1, of=2)).delivered
            True
            >>> SendOutcome.failed("550").delivered
            False
        """
        return self.ok or self.reached is not None

    @classmethod
    def sent(cls) -> SendOutcome:
        """The notifier took the message.

        Examples:
            >>> SendOutcome.sent().ok
            True
        """
        return cls()

    @classmethod
    def failed(cls, reason: str, *, reached: Reached | None = None, may_have_arrived: bool = False) -> SendOutcome:
        """The notifier could not deliver the message, for ``reason``.

        Args:
            reason: Why, as the notifier words it. Control characters are removed and the text is
                bounded, so a peer's text inside it cannot forge a line; an empty one still says
                it failed.
            reached: The recipients that have the message although the send failed.
            may_have_arrived: Nobody answered whether the message was taken.

        Examples:
            >>> SendOutcome.failed("timed out\\r\\n").reason
            'timed out'
            >>> SendOutcome.failed("").reason
            'failed'
        """
        cleaned = clip(" ".join(strip_control_characters(reason.replace("\n", " ")).split()), _REASON_LIMIT)
        return cls(reason=cleaned or _NO_REASON, reached=reached, may_have_arrived=may_have_arrived)


@dataclass(frozen=True, slots=True)
class NotifierStreak:
    """One notifier's failed deliveries in a row.

    Attributes:
        failures: Deliveries in a row this notifier failed; at least 1 (a notifier that took its
            latest delivery has no streak).
        last_reason: Why its latest delivery failed.

    Raises:
        ValueError: ``failures`` is below 1.
    """

    failures: int
    last_reason: str

    def __post_init__(self) -> None:
        """Refuse a streak of no failures: a notifier that works has no streak at all."""
        if self.failures < 1:
            raise ValueError(f"a notifier's failure streak is at least 1, got {self.failures}")


@dataclass(frozen=True, slots=True)
class NotifierHealth:
    """Every notifier's streak of failed deliveries, by notifier name.

    Attributes:
        streaks: The streak of each notifier whose latest delivery failed; a notifier that took
            its latest one is absent. The health keeps its own read-only copy.
    """

    streaks: Mapping[str, NotifierStreak]

    def __post_init__(self) -> None:
        """Freeze the streaks: a caller editing its dict afterwards must not change the health."""
        object.__setattr__(self, "streaks", MappingProxyType(dict(sorted(self.streaks.items()))))

    @classmethod
    def empty(cls) -> NotifierHealth:
        """The health before any delivery.

        Examples:
            >>> dict(NotifierHealth.empty().streaks)
            {}
        """
        return cls(streaks={})

    def after(self, outcomes: Mapping[str, SendOutcome], *, configured: Collection[str]) -> NotifierHealth:
        """This health after one delivery through the notifiers ``outcomes`` names.

        A notifier that took the message loses its streak, also when it reached only some of its
        recipients; one that failed adds one to it. A
        configured notifier the delivery did not go through (a test alert through one notifier)
        keeps its streak, since the delivery learnt nothing about it. A notifier no longer
        configured is dropped: otherwise its ``notifier-failing`` key would fire for ever, with no
        delivery left to clear it.

        Args:
            outcomes: What each notifier did with the message, by notifier name.
            configured: The names of every notifier the configuration makes now.

        Returns:
            The health after the delivery.

        Raises:
            ValueError: ``outcomes`` names a notifier that is not configured.

        Examples:
            >>> both = ("email", "ntfy")
            >>> health = NotifierHealth.empty().after({"ntfy": SendOutcome.failed("timed out")}, configured=both)
            >>> health.streaks["ntfy"].failures
            1
            >>> health.after({"email": SendOutcome.sent()}, configured=both).streaks["ntfy"].failures
            1
            >>> dict(health.after({"ntfy": SendOutcome.sent()}, configured=both).streaks)
            {}
        """
        unknown = sorted(set(outcomes) - set(configured))
        if unknown:
            raise ValueError(f"a delivery went through notifiers that are not configured: {', '.join(unknown)}")
        streaks = {name: streak for name, streak in self.streaks.items() if name in configured}
        for name, outcome in outcomes.items():
            prior = streaks.pop(name, None)
            if outcome.reason is not None and not outcome.delivered:
                streaks[name] = NotifierStreak(
                    failures=1 if prior is None else prior.failures + 1, last_reason=outcome.reason
                )
        return NotifierHealth(streaks=streaks)


def notifier_findings(health: NotifierHealth, *, policy: AlertPolicy) -> tuple[Finding, ...]:
    """One ``notifier-failing`` finding per notifier whose streak reached the policy's threshold.

    Args:
        health: Each notifier's failed deliveries in a row, as the state holds them.
        policy: Its ``notifier-failing`` threshold is the number of failed deliveries in a row.

    Returns:
        The findings, in notifier-name order; none while every streak is below the threshold.

    Examples:
        >>> from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
        >>> policy = AlertPolicy(
        ...     thresholds=dict.fromkeys(FindingKind, 2),
        ...     cooldown_s=0,
        ...     confirm_hold_s=0,
        ...     unreachable_scope=UnreachableScope.SPEAKER,
        ... )
        >>> failed = {"ntfy": SendOutcome.failed("timed out")}
        >>> health = NotifierHealth.empty().after(failed, configured=["ntfy"]).after(failed, configured=["ntfy"])
        >>> [finding.subject for finding in notifier_findings(health, policy=policy)]
        ['notifier:ntfy']
    """
    threshold = policy.thresholds[FindingKind.NOTIFIER_FAILING]
    return tuple(
        Finding(
            FindingKind.NOTIFIER_FAILING,
            notifier_subject(name),
            f"{name} notifier",
            f"{streak.failures} deliveries in a row failed; last: {streak.last_reason}",
        )
        for name, streak in health.streaks.items()
        if streak.failures >= threshold
    )
