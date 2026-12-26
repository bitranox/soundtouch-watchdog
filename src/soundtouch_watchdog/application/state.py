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
    from datetime import date
    from pathlib import Path

    from ..domain.clock_repair import ClockRepairRecord
    from ..domain.digest import VersionChange
    from ..domain.floor import MessageFloor

__all__ = ["CorruptNotice", "CorruptNotices", "FailingPasses", "FirstPassSummary", "StoredState"]


@dataclass(frozen=True, slots=True)
class CorruptNotice:
    """A corrupt file was moved aside, and no delivered message has said so yet.

    The state file's (:attr:`StoredState.corrupt_notice`), the Wi-Fi sample database's
    (:attr:`StoredState.db_corrupt_notice`) or the changed settings'
    (:attr:`StoredState.settings_corrupt_notice`): which one, the slot that holds it says.

    Attributes:
        moved_to: Where the corrupt file now lies, for a person to look at.
        found_at: Epoch seconds it was found (the same epoch names ``moved_to``).
    """

    moved_to: Path
    found_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class CorruptNotices:
    """The corrupt notices one message carries, one for each file kept, as one value.

    One switch carries both, so whatever reads, reports or clears them takes this whole value:
    a caller cannot hand on one notice and forget the other (:meth:`StoredState.notices_delivered`).

    Attributes:
        state_file: The corrupt state file's notice; ``None`` when there is none.
        database: The damaged Wi-Fi sample database's notice; ``None`` when there is none.
        settings: The notice of the damaged file with the settings changed at run time; ``None``
            when there is none.

    Examples:
        >>> CorruptNotices().any
        False
    """

    state_file: CorruptNotice | None = None
    database: CorruptNotice | None = None
    settings: CorruptNotice | None = None

    @property
    def any(self) -> bool:
        """It holds a notice, whichever file's."""
        return any(notice is not None for notice in (self.state_file, self.database, self.settings))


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
            clears it with :meth:`notices_delivered`, naming the notices the message carried, once
            it was delivered, and saves. Until then every load, by any process, still returns it.
        first_pass_summary: Whether the first-pass summary is owed; the caller clears it with
            :meth:`first_pass_summary_delivered` once a message carrying it was delivered.
        notifier_health: Each notifier's failed deliveries in a row. A pass reads it for its
            ``notifier-failing`` findings and carries it through; only a delivery record changes
            it, applying ``NotifierHealth.after`` to the health as loaded under the lock.
        clock_repairs: Each speaker's last clock repair, by device id; a speaker never repaired is
            absent. The state keeps its own read-only copy, in key order, as the state file holds it.
        message_floors: Each notifier's hourly floor for every message but the start message
            (:mod:`~..domain.floor`), by notifier name: when it last took one and what was held back
            since; a notifier never sent one is absent. ``serve`` alone writes it, whole, from what
            it decides. The state keeps its own read-only copy.
        start_floors: Each notifier's hourly floor for the start message, kept like
            ``message_floors``: a start moves only this floor, every other message only that one.
        account_repairs: Each account's last account repair, the account views and the site latch.
            Only a holder of the state lock turns a record left ``in-progress`` into ``interrupted``.
        db_corrupt_notice: A damaged Wi-Fi sample database ``serve``'s start moved aside, which
            the next delivered message must report; cleared like ``corrupt_notice``, by the same
            :meth:`notices_delivered`.
        settings_corrupt_notice: The damaged file with the settings changed at run time ``serve``
            moved aside; reported and cleared the same way.
        wifi_reported_day: The last day whose daily Wi-Fi report is settled
            (:mod:`~..domain.wifi_report_due`); ``None`` until a pass ran with sampling on. Changed
            only by :meth:`wifi_reported`.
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
    start_floors: Mapping[str, MessageFloor]
    account_repairs: AccountRepairs
    db_corrupt_notice: CorruptNotice | None
    settings_corrupt_notice: CorruptNotice | None
    wifi_reported_day: date | None

    def __post_init__(self) -> None:
        """Freeze the mappings: a caller editing its dict afterwards must not change the state."""
        object.__setattr__(self, "clock_repairs", MappingProxyType(dict(sorted(self.clock_repairs.items()))))
        object.__setattr__(self, "message_floors", MappingProxyType(dict(sorted(self.message_floors.items()))))
        object.__setattr__(self, "start_floors", MappingProxyType(dict(sorted(self.start_floors.items()))))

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
            start_floors={},
            account_repairs=AccountRepairs.empty(),
            db_corrupt_notice=None,
            settings_corrupt_notice=None,
            wifi_reported_day=None,
        )

    @property
    def pending_notices(self) -> CorruptNotices:
        """The corrupt notices no delivered message has reported yet, every slot as one value."""
        return CorruptNotices(
            state_file=self.corrupt_notice, database=self.db_corrupt_notice, settings=self.settings_corrupt_notice
        )

    def notices_delivered(self, delivered: CorruptNotices) -> StoredState:
        """This state without the corrupt notices a delivered message reported.

        Compare and clear, slot by slot: each notice ``delivered`` holds clears only the same stored
        notice (the same file moved aside at the same moment). A newer one, found between the
        delivery and its record (a second corrupt file or database moved aside under its own
        name, even within the same second), stays until a message reports it too; a slot
        ``delivered`` leaves empty is not touched.

        Args:
            delivered: The notices the delivered message reported.

        Returns:
            The state without the notices it reported, or this state unchanged.

        Examples:
            >>> from pathlib import Path
            >>> notice = CorruptNotice(moved_to=Path("state.json.corrupt-60"), found_at=60)
            >>> waiting = StoredState.fresh(corrupt_notice=notice)
            >>> waiting.notices_delivered(CorruptNotices(state_file=notice)).corrupt_notice is None
            True
            >>> newer = StoredState.fresh(corrupt_notice=CorruptNotice(moved_to=Path("x"), found_at=90))
            >>> newer.notices_delivered(CorruptNotices(state_file=notice)) == newer
            True
            >>> db = CorruptNotice(moved_to=Path("watchdog.sqlite.corrupt-60"), found_at=60)
            >>> both = dataclasses.replace(waiting, db_corrupt_notice=db)
            >>> both.notices_delivered(CorruptNotices(database=db)).corrupt_notice == notice
            True
        """
        state = self
        if delivered.state_file is not None and state.corrupt_notice == delivered.state_file:
            state = dataclasses.replace(state, corrupt_notice=None)
        if delivered.database is not None and state.db_corrupt_notice == delivered.database:
            state = dataclasses.replace(state, db_corrupt_notice=None)
        if delivered.settings is not None and state.settings_corrupt_notice == delivered.settings:
            state = dataclasses.replace(state, settings_corrupt_notice=None)
        return state

    def wifi_reported(self, day: date, *, after: date | None) -> StoredState:
        """This state with ``day``'s Wi-Fi report settled, if it still holds the day the pass read.

        Args:
            day: The day now settled.
            after: The day the state held when the pass decided.

        Returns:
            The state with the day recorded, or this state unchanged.

        Examples:
            >>> from datetime import date
            >>> state = StoredState.fresh().wifi_reported(date(2026, 12, 4), after=None)
            >>> state.wifi_reported(date(2026, 12, 5), after=None) == state
            True
        """
        if self.wifi_reported_day != after:
            return self
        return dataclasses.replace(self, wifi_reported_day=day)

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
