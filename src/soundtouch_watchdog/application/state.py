"""What the state store keeps across restarts.

The store persists these values and nothing else; how they look on disk is the state adapter's
business (schema v1), so the domain types stay free of any file format.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.account_repair import AccountRepairs
from ..domain.notify import NotifierHealth
from ..domain.watch import WatchState

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from ..domain.clock_repair import ClockRepairRecord
    from ..domain.digest import VersionChange
    from ..domain.floor import MessageFloor

__all__ = ["CorruptNotice", "FailingPasses", "FirstPassSummary", "StoredState"]


@dataclass(frozen=True, slots=True)
class CorruptNotice:
    """A corrupt file was moved aside, and no delivered message has said so yet.

    The state file's (:attr:`StoredState.corrupt_notice`) or the Wi-Fi sample database's
    (:attr:`StoredState.db_corrupt_notice`): which one, the slot that holds it says.

    Attributes:
        moved_to: Where the corrupt file now lies, for a person to look at.
        found_at: Epoch seconds it was found (the same epoch names ``moved_to``).
    """

    moved_to: Path
    found_at: int


@dataclass(frozen=True, slots=True)
class FailingPasses:
    """The watchdog's own health (decision 8), kept so a restart does not forget it.

    A streak is named by ``since``, the moment its first failing pass started, and the report mark
    names the streak its report was delivered for. So a mark never speaks for another streak: the
    current streak's report is due while the mark names any other streak or none, and a mark
    naming an ended streak says only that its recovery is still owed.

    Attributes:
        consecutive: Passes in a row that raised; a completed pass puts it back to 0.
        since: Epoch seconds the current streak's first failing pass started; ``None`` exactly
            while ``consecutive`` is 0.
        reported: The ``since`` of the streak whose "watchdog failing" message was delivered and
            whose recovery message was not yet: the next completed pass owes the recovery.
            ``None`` when no recovery is owed.
    """

    consecutive: int = 0
    since: int | None = None
    reported: int | None = None

    @property
    def streak_reported(self) -> bool:
        """The current streak's report was delivered.

        Examples:
            >>> FailingPasses(consecutive=3, since=60, reported=60).streak_reported
            True
            >>> FailingPasses(consecutive=3, since=900, reported=60).streak_reported
            False
        """
        return self.since is not None and self.reported == self.since

    def failed(self, *, at: int) -> FailingPasses:
        """One more failing pass, which started at ``at``; the first one names the streak.

        Examples:
            >>> FailingPasses().failed(at=60).failed(at=120)
            FailingPasses(consecutive=2, since=60, reported=None)
        """
        since = at if self.since is None else self.since
        return FailingPasses(consecutive=self.consecutive + 1, since=since, reported=self.reported)

    def marked(self) -> FailingPasses:
        """The current streak's report was delivered: the mark names it.

        Examples:
            >>> FailingPasses(consecutive=3, since=60, reported=10).marked()
            FailingPasses(consecutive=3, since=60, reported=60)
        """
        return dataclasses.replace(self, reported=self.since)

    def ended(self) -> FailingPasses:
        """A pass completed: no streak runs, and a reported one still owes its recovery.

        Examples:
            >>> FailingPasses(consecutive=4, since=60, reported=60).ended()
            FailingPasses(consecutive=0, since=None, reported=60)
        """
        return FailingPasses(reported=self.reported)

    def live(self, *, last_pass_at: int | None) -> FailingPasses:
        """This stored streak, ended if a pass completed since it started.

        A completed pass saves ``last_pass_at`` in the same save that completes it, while the
        record that ends the streak is a later save that can miss the lock. A pass that started at
        or after the streak's first failure ended it, whatever the stored count says.

        Args:
            last_pass_at: When the last completed pass started, as the same state stores it.

        Examples:
            >>> FailingPasses(consecutive=3, since=60, reported=60).live(last_pass_at=660)
            FailingPasses(consecutive=0, since=None, reported=60)
            >>> FailingPasses(consecutive=3, since=60).live(last_pass_at=0).consecutive
            3
        """
        if self.since is None or last_pass_at is None or last_pass_at < self.since:
            return self
        return self.ended()

    def then(self, mine: FailingPasses) -> FailingPasses:
        """This stored streak, followed by the failures a process counted without reading it.

        ``mine`` began after this state was saved: its failures extend a stored streak that still
        runs, or start the streak themselves. A report ``mine`` delivered names its current
        streak, so it names the joined one; any other mark of ``mine`` is newer than the stored
        one; without either the stored mark stays (a reported streak that still runs, or a
        recovery still owed).

        Args:
            mine: What a process that could not read the state counted and delivered since.

        Examples:
            >>> FailingPasses(consecutive=2, since=60).then(FailingPasses(consecutive=1, since=900, reported=900))
            FailingPasses(consecutive=3, since=60, reported=60)
            >>> FailingPasses(reported=60).then(FailingPasses(consecutive=1, since=900))
            FailingPasses(consecutive=1, since=900, reported=60)
        """
        joined = FailingPasses(
            consecutive=self.consecutive + mine.consecutive,
            since=self.since if self.since is not None else mine.since,
            reported=self.reported if mine.reported is None else mine.reported,
        )
        return joined.marked() if mine.streak_reported else joined


@dataclass(frozen=True, slots=True)
class FirstPassSummary:
    """The first-pass summary (decision 11): owed from the first pass the service answered on until
    a message carrying it was delivered.

    A pass with the service down defers it rather than consuming it: nothing can be taken as
    last-known-good then, and the summary exists to show what was.

    Attributes:
        due_since: Epoch seconds of the first pass the service answered on, which made the summary
            due; ``None`` before such a pass. It names the summary, so a delivery record can tell
            the summary it delivered from one a fresh state owes since.
        delivered: A message carrying the summary was delivered; it is never due again.
    """

    due_since: int | None = None
    delivered: bool = False

    @property
    def due(self) -> bool:
        """The next message must carry the summary."""
        return self.due_since is not None and not self.delivered


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredState:
    """Everything ``serve`` must still know after a restart.

    Every field is required: a caller building the next state names each one (or derives it with
    ``dataclasses.replace``), so a pending notice cannot be dropped by leaving it out.

    Attributes:
        watch: Every key's streak, each speaker's last-known-good and latest presets, and when
            the last pass completed (``watch.last_pass_at``: the start message's gap begins there).
        service_version: The AfterTouch version the latest pass read; ``None`` before one was read.
            The next pass compares against it to notice a version change.
        version_change: The latest version change; ``None`` while none is known.
        failing_passes: The streak of passes that raised, and which streak's report was delivered
            with its recovery still owed. ``serve`` alone writes it, whole, from what it counts.
        corrupt_notice: A corrupt state file the next delivered message must report; the caller
            clears it with :meth:`corrupt_notice_delivered`, naming the notice, once a message
            carrying it was delivered, and saves. Until then every load, by any process, still
            returns it.
        first_pass_summary: Whether the first-pass summary is owed; the caller clears it with
            :meth:`first_pass_summary_delivered` once a message carrying it was delivered.
        notifier_health: Each notifier's failed deliveries in a row. A pass reads it for its
            ``notifier-failing`` findings and carries it through; only a delivery record changes
            it, applying ``NotifierHealth.after`` to the health as loaded under the lock.
        clock_repairs: Each speaker's last clock repair, by device id; a speaker never repaired is
            absent. The state keeps its own read-only copy.
        message_floors: Each notifier's hourly floor (:mod:`~..domain.floor`), by notifier name: when
            it last took a message and what was held back since; a notifier never sent anything is
            absent. ``serve`` alone writes it, whole, from what it decides. The state keeps its own
            read-only copy.
        account_repairs: Each account's last account repair, the account views and the site latch.
            Only a holder of the state lock turns a record left ``in-progress`` into ``interrupted``.
        db_corrupt_notice: A damaged Wi-Fi sample database ``serve``'s start moved aside, which
            the next delivered message must report; cleared like ``corrupt_notice``, with
            :meth:`db_corrupt_notice_delivered`.
    """

    watch: WatchState
    service_version: str | None
    version_change: VersionChange | None
    failing_passes: FailingPasses
    corrupt_notice: CorruptNotice | None
    first_pass_summary: FirstPassSummary
    notifier_health: NotifierHealth
    clock_repairs: Mapping[str, ClockRepairRecord]
    message_floors: Mapping[str, MessageFloor]
    account_repairs: AccountRepairs
    db_corrupt_notice: CorruptNotice | None

    def __post_init__(self) -> None:
        """Freeze the mappings: a caller editing its dict afterwards must not change the state."""
        object.__setattr__(self, "clock_repairs", MappingProxyType(dict(sorted(self.clock_repairs.items()))))
        object.__setattr__(self, "message_floors", MappingProxyType(dict(sorted(self.message_floors.items()))))

    @classmethod
    def fresh(cls, *, corrupt_notice: CorruptNotice | None = None) -> StoredState:
        """The state of a watchdog that has never run, or whose state file was corrupt.

        Examples:
            >>> StoredState.fresh().service_version is None
            True
        """
        return cls(
            watch=WatchState.empty(),
            service_version=None,
            version_change=None,
            failing_passes=FailingPasses(),
            corrupt_notice=corrupt_notice,
            first_pass_summary=FirstPassSummary(),
            notifier_health=NotifierHealth.empty(),
            clock_repairs={},
            message_floors={},
            account_repairs=AccountRepairs.empty(),
            db_corrupt_notice=None,
        )

    def corrupt_notice_delivered(self, notice: CorruptNotice) -> StoredState:
        """This state without its corrupt notice, if it is the one a delivered message reported.

        Compare and clear: ``notice`` is what the delivered message carried, and only the same
        stored notice (the same file moved aside at the same moment) is cleared. A newer one,
        found between the delivery and its record (a second corrupt file, moved aside under its
        own name, even within the same second), stays until a message reports it too.

        Args:
            notice: The notice the delivered message reported.

        Returns:
            The state without its notice, or this state unchanged.

        Examples:
            >>> from pathlib import Path
            >>> notice = CorruptNotice(moved_to=Path("state.json.corrupt-60"), found_at=60)
            >>> StoredState.fresh(corrupt_notice=notice).corrupt_notice_delivered(notice).corrupt_notice is None
            True
            >>> newer = StoredState.fresh(corrupt_notice=CorruptNotice(moved_to=Path("x"), found_at=90))
            >>> newer.corrupt_notice_delivered(notice) == newer
            True
        """
        if self.corrupt_notice != notice:
            return self
        return dataclasses.replace(self, corrupt_notice=None)

    def db_corrupt_notice_delivered(self, notice: CorruptNotice) -> StoredState:
        """This state without its database notice, if it is the one a delivered message reported.

        Compare and clear, as :meth:`corrupt_notice_delivered`: a newer notice, a database moved
        aside again between the delivery and its record, stays until a message reports it too.

        Args:
            notice: The database notice the delivered message reported.

        Returns:
            The state without its database notice, or this state unchanged.

        Examples:
            >>> from pathlib import Path
            >>> notice = CorruptNotice(moved_to=Path("watchdog.sqlite.corrupt-60"), found_at=60)
            >>> waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=notice)
            >>> waiting.db_corrupt_notice_delivered(notice).db_corrupt_notice is None
            True
            >>> waiting.db_corrupt_notice_delivered(CorruptNotice(moved_to=Path("x"), found_at=90)) == waiting
            True
        """
        if self.db_corrupt_notice != notice:
            return self
        return dataclasses.replace(self, db_corrupt_notice=None)

    def first_pass_summary_delivered(self, *, due_since: int) -> StoredState:
        """This state with the first-pass summary settled, if it is the one a message delivered.

        Compare and clear: ``due_since`` names the summary the delivered message carried (the
        pass outcome says which). Only a summary still due under that name is settled; any other
        state, a fresh one owing a newer summary included, is returned as it is.

        Args:
            due_since: The ``due_since`` of the summary that was delivered.

        Returns:
            The state with the summary marked delivered, or this state unchanged.

        Examples:
            >>> owed = dataclasses.replace(StoredState.fresh(), first_pass_summary=FirstPassSummary(due_since=60))
            >>> owed.first_pass_summary_delivered(due_since=60).first_pass_summary.due
            False
            >>> owed.first_pass_summary_delivered(due_since=30) == owed
            True
        """
        summary = self.first_pass_summary
        if not summary.due or summary.due_since != due_since:
            return self
        return dataclasses.replace(self, first_pass_summary=dataclasses.replace(summary, delivered=True))
