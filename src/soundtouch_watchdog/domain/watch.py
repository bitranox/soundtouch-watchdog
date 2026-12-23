"""What the watchdog remembers between passes.

A pass reads the site and classifies it without memory (:mod:`.classify`). Everything that needs
memory lives here as frozen values: which faults are on a streak (``KeyState`` per ``AlertKey``)
and what each speaker looked like when it was last healthy (``Baseline``, its last-known-good).
The alert policy folds a pass into these values; the state store persists them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .findings import SITE_SUBJECT

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .findings import Finding, FindingKind
    from .readings import DeviceRef, Preset

__all__ = ["AlertKey", "Baseline", "KeyState", "WatchState"]


@dataclass(frozen=True, slots=True, order=True)
class AlertKey:
    """One fault on one subject: the unit a streak, an alert and a recovery belong to.

    The detail is deliberately not part of the key: "button 3 missing" becoming "buttons 3 and 4
    missing" is the same fault getting worse, and must not restart its streak. Keys order by kind,
    then subject, so a message lists them the same way every time.

    Attributes:
        kind: What is wrong.
        subject: Who it is wrong with, as ``Finding.subject`` names it.
    """

    kind: FindingKind
    subject: str

    @classmethod
    def of(cls, finding: Finding) -> AlertKey:
        """The key a finding counts towards."""
        return cls(finding.kind, finding.subject)

    @property
    def names_a_speaker(self) -> bool:
        """Is this key's subject a speaker? The site-wide ``unreachable`` key's is the site.

        Examples:
            >>> from soundtouch_watchdog.domain.findings import FindingKind
            >>> AlertKey(FindingKind.UNREACHABLE, "F0F000000001").names_a_speaker
            True
            >>> AlertKey(FindingKind.UNREACHABLE, SITE_SUBJECT).names_a_speaker
            False
        """
        return self.kind.names_a_speaker and self.subject != SITE_SUBJECT


@dataclass(frozen=True, slots=True)
class KeyState:
    """One key's streak, as the alert policy last left it.

    Attributes:
        streak: Consecutive observing passes that found this fault.
        first_seen_at: Epoch seconds of the first pass of the current streak.
        last_seen_at: Epoch seconds of the latest pass that found it.
        subject_name: What a person calls the subject, from the latest finding.
        detail: What the latest finding measured.
        accept_may_fix: ``accept`` may settle the latest finding (see ``Finding``).
        alerted: An alert for this streak was delivered, so a recovery is owed when it clears.
        last_alert_at: Epoch seconds of the latest delivered alert; ``None`` when there was none.
            Never inferred from 0: a clock that starts at 0 would otherwise lose the first alert.
        confirm_at: Epoch seconds from which a pass that still finds the fault sends its alert;
            ``None`` while no alert is being held for confirmation. ``serve`` states it anew when
            the host's clock was set since the pass before (``application/confirm_clock.py``).
        cleared_at: Epoch seconds of the pass that saw an alerted fault gone; the recovery is
            owed until it is delivered. ``None`` while the fault stands.
        due_at: Epoch seconds the alert first fell due while no notifier has taken it yet; ``None``
            while no alert is owed. An owed alert stays due even once its fault clears (it then
            goes out together with its recovery), so an alert the hourly floor held back is never
            lost.
    """

    streak: int
    first_seen_at: int
    last_seen_at: int
    subject_name: str
    detail: str
    accept_may_fix: bool = False
    alerted: bool = False
    last_alert_at: int | None = None
    confirm_at: int | None = None
    cleared_at: int | None = None
    due_at: int | None = None

    @classmethod
    def first(cls, finding: Finding, *, now: int) -> KeyState:
        """The state of a fault seen for the first time (or again after it cleared)."""
        return cls(
            streak=1,
            first_seen_at=now,
            last_seen_at=now,
            subject_name=finding.subject_name,
            detail=finding.detail,
            accept_may_fix=finding.accept_may_fix,
        )


@dataclass(frozen=True, slots=True)
class Baseline:
    """A speaker's last-known-good: how it looked the last time it was healthy.

    Attributes:
        device: The speaker, with the IP it last answered on; a pass reads it there even when the
            service no longer lists it.
        account: The account the speaker was bound to.
        presets: Its buttons at that moment.
        taken_at: Epoch seconds of the pass that took it.
    """

    device: DeviceRef
    account: str
    presets: tuple[Preset, ...]
    taken_at: int


@dataclass(frozen=True, slots=True)
class WatchState:
    """Everything the watchdog carries from one pass to the next.

    Attributes:
        keys: The streak of every key that is firing, that alerted and has not recovered, or
            that recovered inside the cooldown of its last alert (kept, quiet, with streak 0).
        baselines: Each speaker's last-known-good, by device id.
        last_seen: The presets each speaker held on its latest trusted reading, by device id
            and by the address it answered at.
            Unlike a last-known-good it is taken whatever the pass found, so it says which
            streams a speaker the next pass cannot see may still hold.
        last_pass_at: Epoch seconds of the latest completed pass; ``None`` before the first.
    """

    keys: Mapping[AlertKey, KeyState]
    baselines: Mapping[str, Baseline]
    last_seen: Mapping[str, tuple[Preset, ...]]
    last_pass_at: int | None = None

    @classmethod
    def empty(cls) -> WatchState:
        """The state of a watchdog that has never run a pass."""
        return cls(keys={}, baselines={}, last_seen={})
