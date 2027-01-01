"""What the watchdog remembers about account repairs between passes: their windows and the latch.

Pure, like :mod:`.clock_repair`, whose shape it follows with one record per ACCOUNT instead of
per speaker: one adopt changes the account's stored copy, and preset sharing carries it to every
speaker of the account, so the window and the record belong to the account. Unlike the clock
repair, a repair that did not hold, that left another speaker of the account worse, or that was
interrupted latches automatic account repair off for the whole site until a person resets it, and
a dry run never starts or extends a window for a live repair: it only keeps a dry run from
planning the same account again within the window. A record keeps what a later pass needs to judge
a speaker still to verify and to report how the repair went: the target, the slots written, and
every speaker's presets before and after. An account id in a latch is shown by its ending only.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .account_view import seen_unchanged
from .ahead_note import AheadNote, ahead_note, counted_from, note_needed, said_since, said_when
from .baseline import shortened_account
from .findings import FindingKind
from .presence import Presence, without_times_ahead
from .readings import RowVerdict
from .repair import judgeable, presets_trusted
from .repair_types import AccountView, Refusal, RefusalReason, RepairResult, StationKey
from .watch import AlertKey
from .wedge_repair import WedgeRecord, WedgeResult, judge_wedge, wedge_alert_key

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from .findings import Finding
    from .readings import DeviceRef, Preset, SpeakerReading
    from .repair import RepairOutcome, RepairPlan
    from .repair_types import RepairPlanSettings, RepairWrite
    from .wedge_repair import WedgePolicy

__all__ = [
    "CLOCK_NOT_LATCHED",
    "GIVE_UP_AFTER_S",
    "AccountHold",
    "AccountRepairPolicy",
    "AccountRepairRecord",
    "AccountRepairs",
    "LatchReason",
    "LatchWords",
    "NotHeldIn",
    "OpenPress",
    "OpenRepair",
    "RepairLatch",
    "WedgeEntry",
    "WrittenSlot",
    "judge_repair",
    "judged_latch",
    "latch_words",
    "latches",
    "outcome_line",
    "precondition",
    "read_whole",
    "spread_speakers",
]


#: The clock repair beside the latch, as the lines that announce the latch say it where the clock
#: repair is configured: it never reads the latch, and a reader told only "automatic repair is
#: latched off" would take the clock fixes as stopped too.
CLOCK_NOT_LATCHED: Final = "the clock repair is not latched and keeps running"


@dataclass(frozen=True, slots=True)
class LatchWords:
    """How the lines that announce the site latch name what it stops, from the configured kinds.

    Attributes:
        stopped: What the latch stops, as the latch line and a press's report name it.
        reset: The same, as ``repair-reset`` names it.
        clock: :data:`CLOCK_NOT_LATCHED` where the clock repair is configured, else empty.
    """

    stopped: str
    reset: str
    clock: str


def latch_words(kinds: Collection[FindingKind]) -> LatchWords:
    """The latch's words for a site that repairs these kinds.

    A site without ``wedged`` keeps the words 0.2.0 used ("preset repair", and "account repair" in
    ``repair-reset``); one with it names the POWER press, and the presets only beside
    ``account-short`` or ``short``. Only a site that lists ``clock-reset`` is told the clock repair
    keeps running.

    Args:
        kinds: The kinds ``[watchdog.repair] kinds`` lists.

    Returns:
        The words.

    Examples:
        >>> latch_words({FindingKind.ACCOUNT_SHORT})
        LatchWords(stopped='preset repair', reset='account repair', clock='')
        >>> latch_words({FindingKind.WEDGED, FindingKind.CLOCK_RESET}).stopped
        'POWER-press repair'
        >>> latch_words({FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED}).reset
        'preset and POWER-press repair'
        >>> latch_words({FindingKind.SHORT, FindingKind.WEDGED}).stopped
        'preset and POWER-press repair'
    """
    clock = CLOCK_NOT_LATCHED if FindingKind.CLOCK_RESET in kinds else ""
    if FindingKind.WEDGED not in kinds:
        return LatchWords(stopped="preset repair", reset="account repair", clock=clock)
    presets = FindingKind.ACCOUNT_SHORT in kinds or FindingKind.SHORT in kinds
    stopped = "preset and POWER-press repair" if presets else "POWER-press repair"
    return LatchWords(stopped=stopped, reset=stopped, clock=clock)


class AccountHold(StrEnum):
    """Why an account's last repair still holds the account back from another repair or a POWER press."""

    UNVERIFIED = "unverified"
    """A speaker the repair wrote for still waits for its verdict."""
    IN_WINDOW = "in-window"
    """The repair has not ended, or is younger than ``window_s``."""


class LatchReason(StrEnum):
    """Why automatic account and wedge repair is off until ``repair-reset``."""

    DID_NOT_HOLD = "did-not-hold"
    SPREAD = "spread"
    INTERRUPTED = "interrupted"
    STATE_REPLACED = "state-replaced"
    WOKE_AFTER_PRESS = "woke-after-press"


#: How old a repair is when the speakers still pending stop being waited for: about six regular
#: passes at the 600 s default. Fixed, not a setting.
GIVE_UP_AFTER_S: Final = 3600

#: What a repair that held says when every speaker's own buttons hold the written stations: an adopt
#: always, a store unless another speaker still lacks a written button it lacked before
#: (:func:`_held_said`). Its verdict's detail and its outcome line alike.
_HELD_SAID: Final = "every speaker of the account holds the written buttons"

#: What a held store says when another speaker still lacks a written button it lacked before: where
#: it was judged, then each such speaker (:func:`_on_buttons` leaves that button of it unjudged).
_STORE_HELD_SAID: Final = "{target}'s own buttons and the service's copy read by every speaker hold the written buttons"
_STILL_SHORT_SAID: Final = "{name} lacked {buttons} before the store and still lacks {them}: no verdict on the store"

#: What each result says on its own; ``None`` where the record's speakers are named (spread, not verified).
_SAID: Final[Mapping[RepairResult, str | None]] = MappingProxyType(
    {
        RepairResult.HELD: _HELD_SAID,
        RepairResult.DID_NOT_HOLD: "the service's copy does not hold every written button",
        RepairResult.SPREAD: None,
        RepairResult.NOT_VERIFIED: None,
        RepairResult.IN_PROGRESS: "the repair is still in progress",
        RepairResult.INTERRUPTED: (
            "the watchdog stopped during the repair; any button it set out to write may be written"
        ),
        RepairResult.REFUSED: "the repair was refused",
        RepairResult.DRY_RUN: "nothing was written",
    }
)


class NotHeldIn(StrEnum):
    """Where a speaker judged after a store lacks a station the store wrote."""

    BUTTONS = "buttons"
    """Its own buttons; the service's copy read through it holds every written station."""
    COPY = "copy"
    """The service's copy read through it; its own buttons hold every written station."""
    BOTH = "buttons-and-copy"
    """Its own buttons and the service's copy read through it."""


#: How each place a written station is missing from is said, per speaker: the verdict's detail,
#: the outcome line and with it the report, the alert note and the latch all say it from here.
_NOT_HELD_SAID: Final[Mapping[NotHeldIn, str]] = MappingProxyType(
    {
        NotHeldIn.BUTTONS: "{name}'s own buttons lack a written station",
        NotHeldIn.COPY: "the service's copy read by {name} lacks a written station",
        NotHeldIn.BOTH: "{name}'s own buttons and the service's copy read by it lack a written station",
    }
)

#: What a store that did not hold says when its record names no speaker: one judged before the
#: record kept where each speaker lacked the station.
_STORE_NOT_HELD_UNNAMED: Final = "a speaker's own buttons or the service's copy read by it lack a stored station"

#: Every result, and the reason its latch names when it turns automatic account repair off until a
#: person resets it (``None``: it does not latch). Total over :class:`RepairResult` and read by
#: index, so a result added later without a row here fails loudly instead of silently latching
#: nothing; ``AccountRepairs.recorded``'s example pins that every member has its row.
_LATCHING: Final[Mapping[RepairResult, LatchReason | None]] = MappingProxyType(
    {
        RepairResult.HELD: None,
        RepairResult.DID_NOT_HOLD: LatchReason.DID_NOT_HOLD,
        RepairResult.SPREAD: LatchReason.SPREAD,
        RepairResult.NOT_VERIFIED: None,
        RepairResult.IN_PROGRESS: None,
        RepairResult.INTERRUPTED: LatchReason.INTERRUPTED,
        RepairResult.REFUSED: None,
        RepairResult.DRY_RUN: None,
    }
)


def latches(result: RepairResult) -> bool:
    """Whether a repair that ended ``result`` latches automatic account repair off until a reset.

    The one statement of which results ask a person to act: their report makes its message urgent
    and its card an alert, and every later alert of a speaker of the account names the repair that
    did not put the fault right. Read from the latching table, so a result that starts or stops
    latching changes all of them at once.

    Examples:
        >>> sorted(result.value for result in RepairResult if latches(result))
        ['did-not-hold', 'interrupted', 'spread']
    """
    return _LATCHING[result] is not None


@dataclass(frozen=True, slots=True)
class WrittenSlot:
    """One slot a preset repair wrote, as a later verify read looks for it.

    An adopt writes it into the account's copy, a store to the target's own button.

    Attributes:
        slot: The button.
        station: The station the adopt or the store wrote, compared as the re-read before the
            write compared it: by what the location compares as, never by a decoded stream field
            beside it.
    """

    slot: int
    station: StationKey

    @classmethod
    def of(cls, write: RepairWrite) -> WrittenSlot:
        """The slot ``write`` adopts or stores and the station it puts there."""
        return cls(slot=write.slot, station=StationKey.of_write(write))


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairRecord:
    """The last preset repair of one account, an adopt or a short store: what a later pass judges and the report tells.

    Attributes:
        at: Epoch seconds read once the precondition re-read had answered, before any write. It
            names the repair in its report and never moves; the window, the minimum age before a
            judgement and ``GIVE_UP_AFTER_S`` run from :attr:`counts_from`.
        result: How it ended (``in-progress`` while it runs).
        target: The device id of the speaker whose own presets were adopted.
        writes: The slots whose adopt may have reached the service, in order (one the service
            refused, or that was never sent, wrote nothing and is left out); while
            ``in-progress`` or ``interrupted``, the slots it set out to send, any of which may
            have been sent. A dry run sends none.
        before: Every speaker of the account at the precondition re-read, its presets by device
            id; empty until the repair ends.
        after: Every speaker a later regular pass has judged (:func:`judge_repair`), its presets
            by device id; empty when the repair ends, since nothing is verified inside the
            repair's own pass.
        pending_verify: The speakers a later regular pass is still to judge, in device id order:
            every speaker of the account once a write may have reached the service. Their presets
            before the write are in ``before``. While any is pending the window does not end,
            until the repair is ``GIVE_UP_AFTER_S`` old and a regular pass has looked at it, and
            they are given up.
        detail: One line of how it ended; empty while it runs.
        looked_at: Epoch seconds of the first regular pass that judged the record while a speaker
            was pending, at least the minimum age after the repair, whether or not any speaker
            could be judged; ``None`` until then. A record written before this was kept loads
            with ``None``.
        reported: A notifier that carries repair reports took this record's report, or none
            carries them; it is owed until then (:attr:`owes_report`).
        holds_alert: The repair may have written, and the alert of the account's speakers waits
            for its judgement; the first regular pass old enough to judge it releases it, whatever
            it judges (:meth:`AccountRepairs.released`).
        account_speakers: Every speaker of the account the plan was made for, by device id, as the
            write-ahead record keeps them: a repair interrupted before it ended has nothing in
            ``before``, and its alert notes and report name its speakers from here
            (:attr:`speakers`). Empty on a record a repair ended, whose ``before`` names them, and
            on a write-ahead record saved before this was kept, which then names none.
        kind: The fault the repair put right: ``account-short`` for an adopt into the account's
            copy, ``short`` for a store to the target's own button. Its alert is the one the
            record holds and notes (:meth:`alert_key`).
        not_held: For a store that did not hold, each speaker judged without a written station,
            by device id, and where it lacked one; its outcome line names them from here. Empty on
            every other record, an adopt's included, and on a store judged before this was kept.
        ahead: What the passes noted that saw ``at`` lie after this host's time; ``None`` when none
            did, or when it no longer matters (:meth:`AccountRepairs.with_times_ahead_noted`).
    """

    at: int
    result: RepairResult
    target: str
    writes: tuple[WrittenSlot, ...]
    before: Mapping[str, tuple[Preset, ...]]
    after: Mapping[str, tuple[Preset, ...]]
    pending_verify: tuple[str, ...]
    detail: str
    looked_at: int | None = None
    reported: bool = False
    holds_alert: bool = False
    account_speakers: tuple[str, ...] = ()
    kind: FindingKind = FindingKind.ACCOUNT_SHORT
    not_held: Mapping[str, NotHeldIn] = field(default_factory=dict[str, NotHeldIn])
    ahead: AheadNote | None = None

    @property
    def counts_from(self) -> int:
        """The time this repair's age and window are counted from: the note's while there is one, else ``at``."""
        return counted_from(self.at, self.ahead)

    def alert_key(self, device_id: str) -> AlertKey:
        """The alert this repair answers for one speaker of its account: the speaker's key of the repaired kind.

        Examples:
            >>> record = AccountRepairRecord(
            ...     at=0, result=RepairResult.DRY_RUN, target="T", writes=(), before={}, after={},
            ...     pending_verify=(), detail="", kind=FindingKind.SHORT,
            ... )
            >>> record.alert_key("F0F000000001").kind.value
            'short'
        """
        return AlertKey(self.kind, device_id)

    def kept(self, *, known: bool, now: int, window_s: int) -> bool:
        """Whether the state must keep this record: its report or its window still needs it, or its account is known.

        Every record stays while no notifier took its report (one still in progress or to be
        verified included) or its window is open. Past that an adopt (``account-short``) stays
        while its account is known; a store (``short``) goes whether or not its account is known,
        as a wedge record does, so a state that holds none any more is saved as the builds before
        the short repair save it.

        Args:
            known: A speaker is known in the record's account, read or last-known-good.
            now: Epoch seconds of the pass.
            window_s: Seconds after a repair before the same account may be repaired again.

        Returns:
            Whether to keep it.

        Examples:
            >>> store = AccountRepairRecord(
            ...     at=0, result=RepairResult.DRY_RUN, target="T", writes=(), before={}, after={},
            ...     pending_verify=(), detail="", reported=True, kind=FindingKind.SHORT,
            ... )
            >>> store.kept(known=True, now=599, window_s=600), store.kept(known=True, now=600, window_s=600)
            (True, False)
            >>> replace(store, kind=FindingKind.ACCOUNT_SHORT).kept(known=True, now=600, window_s=600)
            True
        """
        if not self.reported or self.counts_from + window_s > now:
            return True
        return known and self.kind is FindingKind.ACCOUNT_SHORT

    def __post_init__(self) -> None:
        """Keep read-only copies, so a caller's dict edited later cannot change the record.

        The record holds the rules the state document holds, so a record the document would
        refuse as never written cannot be built and fail the save after it.

        Raises:
            ValueError: A shape no repair records: a speaker pending twice, or pending without its
                presets from before the write, which a later pass needs to judge it; a speaker
                pending after any result but ``not-verified``; writes on a dry run, which sends
                nothing; presets before or after on a repair still in progress, which has read
                neither yet; an alert held for a repair that wrote nothing; a kind no preset repair
                puts right; speakers named as not holding on anything but a store that did not hold.
        """
        if len(set(self.pending_verify)) != len(self.pending_verify):
            raise ValueError(f"a speaker is pending twice: {', '.join(self.pending_verify)}")
        if not set(self.pending_verify) <= set(self.before):
            raise ValueError("a pending speaker has no presets from before the write")
        if self.pending_verify and self.result is not RepairResult.NOT_VERIFIED:
            raise ValueError("only a not-verified repair leaves speakers to verify")
        if self.writes and self.result is RepairResult.DRY_RUN:
            raise ValueError("a dry run sends nothing")
        if (self.before or self.after) and self.result is RepairResult.IN_PROGRESS:
            raise ValueError("a repair in progress has read nothing before or after its write yet")
        if self.holds_alert and not self.writes:
            raise ValueError("only a repair that may have written holds an alert")
        if self.kind not in {FindingKind.ACCOUNT_SHORT, FindingKind.SHORT}:
            raise ValueError(f"no preset repair puts {self.kind.value} right")
        if self.not_held and (self.result is not RepairResult.DID_NOT_HOLD or self.kind is not FindingKind.SHORT):
            raise ValueError("only a store that did not hold names where it was not held")
        object.__setattr__(self, "not_held", MappingProxyType(dict(sorted(self.not_held.items()))))
        object.__setattr__(self, "before", MappingProxyType(dict(sorted(self.before.items()))))
        object.__setattr__(self, "after", MappingProxyType(dict(sorted(self.after.items()))))
        object.__setattr__(self, "pending_verify", tuple(sorted(self.pending_verify)))
        object.__setattr__(self, "account_speakers", tuple(sorted(set(self.account_speakers))))

    @property
    def speakers(self) -> tuple[str, ...]:
        """Every speaker of the account this repair was made on, in device id order.

        The speakers ``before`` holds once the repair ended; else, the write-ahead record's.

        Examples:
            >>> record = AccountRepairRecord(
            ...     at=0, result=RepairResult.INTERRUPTED, target="T", writes=(), before={}, after={},
            ...     pending_verify=(), detail="", account_speakers=("T", "P"),
            ... )
            >>> record.speakers
            ('P', 'T')
        """
        return tuple(self.before) or self.account_speakers

    def awaits_verify(self, *, now: int) -> bool:
        """Whether a speaker is still pending and still waited for.

        It is, while the repair is under ``GIVE_UP_AFTER_S`` old, and past that until a regular
        pass has looked at it: however late the first look comes (a long pass interval, a watchdog
        that was down, a clock stepped forward), it judges, so no repair goes unchecked.

        Examples:
            >>> record = AccountRepairRecord(
            ...     at=0, result=RepairResult.NOT_VERIFIED, target="T", writes=(), before={"P": ()},
            ...     after={}, pending_verify=("P",), detail="", looked_at=600,
            ... )
            >>> record.awaits_verify(now=GIVE_UP_AFTER_S - 1), record.awaits_verify(now=GIVE_UP_AFTER_S)
            (True, False)
            >>> replace(record, looked_at=None).awaits_verify(now=GIVE_UP_AFTER_S)
            True
        """
        if not self.pending_verify:
            return False
        return self.looked_at is None or now - self.counts_from < GIVE_UP_AFTER_S

    def holds_account(self, *, now: int, window_s: int, dry_run: bool) -> AccountHold | None:
        """Why this repair holds its account back now; the one window rule the account repair and the press share.

        A dry run's window counts only for another dry run. A repair not ended holds the account
        however old it is, as a speaker still waiting for its verdict does.

        Args:
            now: Epoch seconds of this pass.
            window_s: The account's window.
            dry_run: The repair or press asking runs dry.

        Returns:
            ``UNVERIFIED`` or ``IN_WINDOW``; ``None`` when this repair holds nothing back.

        Examples:
            >>> record = AccountRepairRecord(
            ...     at=0, result=RepairResult.IN_PROGRESS, target="T", writes=(), before={}, after={},
            ...     pending_verify=(), detail="",
            ... )
            >>> record.holds_account(now=10**9, window_s=60, dry_run=False).value
            'in-window'
            >>> replace(record, result=RepairResult.DRY_RUN).holds_account(now=0, window_s=60, dry_run=False) is None
            True
        """
        if self.result is RepairResult.DRY_RUN and not dry_run:
            return None
        if self.awaits_verify(now=now):
            return AccountHold.UNVERIFIED
        if self.result is RepairResult.IN_PROGRESS or self.counts_from + window_s > now:
            return AccountHold.IN_WINDOW
        return None

    def judgeable_at(self, *, now: int, min_age_s: int) -> bool:
        """Whether a reading taken at ``now`` can judge this repair: it is at least ``min_age_s`` old.

        Younger, the player may still serve its copy from before the write, so a reading then says
        nothing about the write.

        Examples:
            >>> record = AccountRepairRecord(
            ...     at=600, result=RepairResult.NOT_VERIFIED, target="T", writes=(), before={"P": ()},
            ...     after={}, pending_verify=("P",), detail="",
            ... )
            >>> record.judgeable_at(now=669, min_age_s=70), record.judgeable_at(now=670, min_age_s=70)
            (False, True)
        """
        return now - self.counts_from >= min_age_s

    @property
    def owes_report(self) -> bool:
        """Whether this record's report is owed: it ended, and no notifier took its report yet.

        A repair has ended when it is no longer in progress and no speaker is pending; a refusal
        is never recorded.

        Examples:
            >>> record = AccountRepairRecord(
            ...     at=0, result=RepairResult.HELD, target="T", writes=(), before={}, after={},
            ...     pending_verify=(), detail="",
            ... )
            >>> record.owes_report, replace(record, reported=True).owes_report
            (True, False)
            >>> replace(record, result=RepairResult.IN_PROGRESS).owes_report
            False
        """
        return not self.reported and self.result is not RepairResult.IN_PROGRESS and not self.pending_verify


@dataclass(frozen=True, slots=True)
class RepairLatch:
    """Automatic account repair is off for the whole site.

    Attributes:
        since: Epoch seconds the latch was set.
        reason: What set it.
        detail: One line for the log and the messages.
    """

    since: int
    reason: LatchReason
    detail: str


@dataclass(frozen=True, slots=True)
class WedgeEntry:
    """One speaker's last wedge repair, by the speaker's device id.

    Attributes:
        device_id: The speaker's device id.
        record: Its last wedge repair, as the state keeps it.
    """

    device_id: str
    record: WedgeRecord


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenPress:
    """A POWER press the state holds as in progress: its write-ahead record, saved before the key.

    Kept apart from :class:`OpenRepair`, so no output names a press as a preset repair of an account.

    Attributes:
        device_id: The pressed speaker's device id.
        name: The speaker's name, as its record keeps it.
        at: Epoch seconds the repair started.
    """

    device_id: str
    name: str
    at: int


@dataclass(frozen=True, slots=True)
class OpenRepair:
    """An account repair the state holds as not ended.

    Attributes:
        account: The account's id.
        at: Epoch seconds the repair started.
        speakers: For a repair in progress, every speaker of the account it may reach; for one
            waiting to be judged, the speakers not judged yet. Device ids.
    """

    account: str
    at: int
    speakers: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairPolicy:
    """What the owner switched on for the preset repairs: the account repair and the short repair.

    Both run in the account step on one window per account; which kinds are listed is in
    ``plan.kinds``.

    Attributes:
        enabled: A preset repair may plan at all: repair enabled with ``account-short`` or
            ``short`` listed.
        dry_run: The account repair plans and re-reads, but writes nothing.
        window_s: Seconds after a repair before the same account may be repaired again.
        plan: What planning needs (the speaker-reachable service and the kinds); ``None`` while no
            ``speaker_service_url`` is set, which plans nothing.
        ending_chars: The fewest last characters of an account id a refusal shows
            (``alerts.account_ending_chars``); messages may go to a public topic.
    """

    enabled: bool
    dry_run: bool
    window_s: int
    plan: RepairPlanSettings | None
    ending_chars: int
    short_dry_run: bool = True

    def dry_for(self, kind: FindingKind) -> bool:
        """Whether a repair of ``kind`` runs dry: ``short_dry_run`` for ``short``, ``dry_run`` for the rest.

        Examples:
            >>> policy = AccountRepairPolicy(
            ...     enabled=True, dry_run=False, window_s=60, plan=None, ending_chars=4, short_dry_run=True
            ... )
            >>> policy.dry_for(FindingKind.SHORT), policy.dry_for(FindingKind.ACCOUNT_SHORT)
            (True, False)
        """
        return self.short_dry_run if kind is FindingKind.SHORT else self.dry_run

    @property
    def judged_kinds(self) -> tuple[FindingKind, ...]:
        """The preset faults the account step judges: ``account-short``, and ``short`` while it is listed.

        Examples:
            >>> policy = AccountRepairPolicy(enabled=True, dry_run=False, window_s=60, plan=None, ending_chars=4)
            >>> [kind.value for kind in policy.judged_kinds]
            ['account-short']
        """
        if self.plan is not None and FindingKind.SHORT in self.plan.kinds:
            return (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT)
        return (FindingKind.ACCOUNT_SHORT,)

    @property
    def repairs_shorts(self) -> bool:
        """A pass may plan a ``short`` store: a preset repair is on and ``short`` is listed."""
        return self.enabled and FindingKind.SHORT in self.judged_kinds


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairs:
    """Every account's last repair, every speaker's last wedge repair, the site latch, every account view and presence.

    The wedge repairs live here because they share the latch, the write-ahead turned
    ``interrupted`` at load, ``repair-reset`` and the held alerts with the account repairs. The
    presences live here beside the views: both are what the repairs observe between passes.

    Attributes:
        records: Each account's last repair, by account id; an account never repaired is absent.
        views: Each account as last seen whole (:class:`.AccountView`), by account id; the quiet
            period and the per-slot hold are measured from it.
        latch: Why automatic account and wedge repair is off; ``None`` while it is on.
        wedges: Each speaker's last wedge repair, by device id; a speaker never pressed is absent.
        presence: Each speaker's presence (:mod:`.presence`), by device id; kept only while the
            short repair is on, empty otherwise.
    """

    records: Mapping[str, AccountRepairRecord]
    views: Mapping[str, AccountView]
    latch: RepairLatch | None = None
    wedges: Mapping[str, WedgeRecord] = field(default_factory=dict[str, WedgeRecord])
    presence: Mapping[str, Presence] = field(default_factory=dict[str, Presence])

    def __post_init__(self) -> None:
        """Keep read-only copies of the mappings, sorted, so equal states compare and save equal."""
        object.__setattr__(self, "records", MappingProxyType(dict(sorted(self.records.items()))))
        object.__setattr__(self, "views", MappingProxyType(dict(sorted(self.views.items()))))
        object.__setattr__(self, "wedges", MappingProxyType(dict(sorted(self.wedges.items()))))
        object.__setattr__(self, "presence", MappingProxyType(dict(sorted(self.presence.items()))))

    @classmethod
    def empty(cls) -> AccountRepairs:
        """Nothing repaired, nothing seen, not latched."""
        return cls(records={}, views={})

    @classmethod
    def replaced(cls, *, at: int) -> AccountRepairs:
        """The repairs of a state file that had to be replaced: nothing known, and latched.

        A replaced file may have held a latch, an interrupted repair or a window; none of that can
        be read back, so automatic repair stays off until a person resets it.

        Examples:
            >>> AccountRepairs.replaced(at=60).latch.reason.value
            'state-replaced'
        """
        latch = RepairLatch(since=at, reason=LatchReason.STATE_REPLACED, detail="the state file had to be replaced")
        return cls(records={}, views={}, latch=latch)

    def window_problem(
        self, finding: Finding, account: str, *, now: int, policy: AccountRepairPolicy
    ) -> Refusal | None:
        """Why ``account`` may not be repaired now: the site latch, its window still open, or its report owed.

        The latch (the account repair's own) first, then the clock repair's order: the window,
        then the report. A record with speakers still to verify keeps its window open whatever the
        window says, while :meth:`AccountRepairRecord.awaits_verify` (under ``GIVE_UP_AFTER_S``
        old, or no regular pass has looked at it yet): then only the window counts, whether or not
        a pass has given its speakers up yet. A ``dry-run`` record's window counts only for another
        dry run, which it keeps from planning the same account again within the window; it never
        delays a live repair. Whether the repair asking runs dry is the policy's for the finding's
        kind (:meth:`AccountRepairPolicy.dry_for`). A record whose report is still owed refuses ``report-owed`` until a
        notifier took it, a dry run's under a live policy included: a new repair would replace the
        record the report is made from, and the report would be lost.

        Args:
            finding: The repairable finding the refusal would name.
            account: The account the repair would write.
            now: Epoch seconds of this pass.
            policy: The window and whether this is a dry run.

        Returns:
            ``LATCHED``, ``REPORT_OWED`` or ``IN_WINDOW``; ``None`` when it may be repaired.
        """
        dry_run = policy.dry_for(finding.kind)
        return self._held(account, subject=finding.subject, now=now, window_s=policy.window_s, dry_run=dry_run)

    def held_back(self, *, now: int, policy: AccountRepairPolicy) -> frozenset[str]:
        """The accounts a record is kept for that a repair would be refused now, by :meth:`window_problem`'s rule.

        The latch, the record's window (speakers still to verify included) or its owed report: what
        keeps the account from a new repair. An alert's note of the record stands exactly while it
        holds the account back (:func:`~.account_report.repair_notes`).

        Args:
            now: Epoch seconds of this pass.
            policy: The window and whether this is a dry run.

        Returns:
            The accounts held back.

        Examples:
            >>> AccountRepairs.empty().held_back(now=0, policy=AccountRepairPolicy(
            ...     enabled=True, dry_run=False, window_s=60, plan=None, ending_chars=4))
            frozenset()
        """
        return frozenset(
            account
            for account in self.records
            if self._held(account, subject=account, now=now, window_s=policy.window_s, dry_run=policy.dry_run)
            is not None
        )

    def _held(self, account: str, *, subject: str, now: int, window_s: int, dry_run: bool) -> Refusal | None:
        if self.latch is not None:
            return Refusal(RefusalReason.LATCHED, subject, f"repair is latched off: {self.latch.detail}")
        record = self.records.get(account)
        if record is None:
            return None
        hold = record.holds_account(now=now, window_s=window_s, dry_run=dry_run)
        if hold is AccountHold.UNVERIFIED:
            names = ", ".join(record.pending_verify)
            return Refusal(RefusalReason.IN_WINDOW, subject, f"speaker(s) {names} not verified yet")
        if hold is AccountHold.IN_WINDOW:
            detail = f"the {record.result.value} repair {said_since(record.at, now=now)}"
            return Refusal(RefusalReason.IN_WINDOW, subject, detail)
        if record.owes_report:
            detail = f"the {record.result.value} repair is not reported yet"
            return Refusal(RefusalReason.REPORT_OWED, subject, detail)
        return None

    def with_times_ahead_noted(self, *, now: int) -> AccountRepairs:
        """These repairs, each time later than ``now`` with the note its waits are counted from (:mod:`.ahead_note`).

        A time ahead of the clock was taken while the host's clock ran ahead and was corrected
        since, or the clock is behind just now. So every repair and every press keeps its own time,
        with a note beside it, and every view notes the same for its own time and its slot times
        (:meth:`.AccountView.noted`). A record's first look is asked only whether there was one, so
        it stays as it is. A presence is no wait to count: one holding a time ahead of the clock forgets
        every presence (:func:`~.presence.without_times_ahead`), whose order a note would not keep.

        Args:
            now: Epoch seconds of this pass.

        Returns:
            The repairs, which the caller stores: a note taken anew on every pass would never end.
            Noted twice at one ``now``, they stay as they are.

        Examples:
            >>> from soundtouch_watchdog.domain.ahead_note import NotedTime
            >>> repairs = AccountRepairs(records={}, views={"1000001": AccountView(NotedTime(900), speakers={})})
            >>> view = repairs.with_times_ahead_noted(now=600).views["1000001"]
            >>> view.since.own, view.quiet_since
            (900, 600)
        """
        records = {account: replace(r, ahead=ahead_note(r.at, r.ahead, now=now)) for account, r in self.records.items()}
        views = {account: view.noted(now=now) for account, view in self.views.items()}
        wedges = {d: replace(w, ahead=ahead_note(w.at, w.ahead, now=now)) for d, w in self.wedges.items()}
        presence = without_times_ahead(self.presence, now=now)
        return replace(self, records=records, views=views, wedges=wedges, presence=presence)

    def press_problem(self, subject: str, account: str | None, *, now: int, policy: WedgePolicy) -> Refusal | None:
        """Why the speaker ``subject`` may not be pressed now: the site latch, its account's repair, or its own window.

        The latch first, as for an account repair. Then the speaker's account: while a preset repair
        of it is in progress, waits for its verdict or is younger than ``window_s``, a press could
        change what that repair's verdict reads (a dry run's window counts only for a dry run).
        A press never opens the account's window: an account repair may follow it on the next pass.
        Then a press of ANOTHER speaker nobody could judge yet (:attr:`.WedgeRecord.unjudged`): it
        may have woken that speaker, which would stop this press.
        Last the speaker's own wedge record (:meth:`.WedgeRecord.window_problem`).

        Args:
            subject: The speaker's device id.
            account: The speaker's account; ``None`` when it has none known.
            now: Epoch seconds of this pass.
            policy: The wedge repair's window and whether this is a dry run.

        Returns:
            ``LATCHED``, ``IN_WINDOW``, ``HELD_UNTIL_RELEASED`` or ``REPORT_OWED``; ``None`` when it may
            be pressed.
        """
        if self.latch is not None:
            return Refusal(RefusalReason.LATCHED, subject, f"repair is latched off: {self.latch.detail}")
        record = None if account is None else self.records.get(account)
        hold = (
            None if record is None else record.holds_account(now=now, window_s=policy.window_s, dry_run=policy.dry_run)
        )
        if record is not None and hold is not None:
            detail = f"its account's {record.result.value} preset repair {said_since(record.at, now=now)}"
            return Refusal(RefusalReason.IN_WINDOW, subject, detail)
        for device_id, other in self.wedges.items():
            if other.unjudged and device_id != subject:
                detail = f"the POWER press of {other.name} is not judged yet ({said_when(other.at, now=now)})"
                return Refusal(RefusalReason.IN_WINDOW, subject, detail)
        wedge = self.wedges.get(subject)
        return None if wedge is None else wedge.window_problem(subject, now=now, policy=policy)

    def wedge_recorded(self, device_id: str, record: WedgeRecord) -> AccountRepairs:
        """These repairs with ``record`` as the speaker's wedge repair, latched when the speaker woke.

        The write-ahead record (``in-progress``) and the record the repair ends with both come
        here. A latch already set is kept: it names the first thing that went wrong.

        Examples:
            >>> from soundtouch_watchdog.domain.wedge_repair import AfterPress
            >>> woke = WedgeRecord(
            ...     at=60, name="Speaker 1", account=None, result=WedgeResult.WOKE, after=AfterPress.PLAYING
            ... )
            >>> AccountRepairs.empty().wedge_recorded("F0F000000001", woke).latch.reason.value
            'woke-after-press'
        """
        latched = _woke_latch(record, since=record.at)
        return replace(self, wedges={**self.wedges, device_id: record}, latch=_first_latch(self.latch, latched))

    def begun(self, plan: RepairPlan, *, at: int) -> AccountRepairs:
        """These repairs with ``plan``'s account recorded ``in-progress``: the write-ahead record.

        It keeps the account's speakers, which a repair interrupted before it ended names.
        """
        record = AccountRepairRecord(
            at=at,
            result=RepairResult.IN_PROGRESS,
            target=plan.target.device_id,
            writes=tuple(WrittenSlot.of(write) for write in plan.writes),
            before={},
            after={},
            pending_verify=(),
            detail="",
            account_speakers=tuple(device.device_id for device in plan.account_devices),
            kind=plan.kind,
        )
        return replace(self, records={**self.records, plan.account: record})

    def recorded(self, outcome: RepairOutcome) -> AccountRepairs:
        """These repairs with ``outcome`` recorded, latched when it did not hold, spread or was interrupted.

        A refusal, or an outcome with no plan, sent nothing and starts nothing: the repairs are
        returned unchanged. The record keeps the target, the slots sent, every speaker's presets
        before and after, and the detail. A ``not-verified`` outcome keeps every unverified speaker
        that has a before, for a later pass to judge, and, when it sent anything, holds the alert of
        the account's speakers until a regular pass can judge it. A latch already set is kept: it names
        the first thing that went wrong.

        Args:
            outcome: How the attempt ended.

        Returns:
            The repairs after it.

        Examples:
            >>> set(_LATCHING) == set(RepairResult)
            True
        """
        plan = outcome.plan
        if plan is None or outcome.result is RepairResult.REFUSED:
            return self
        not_verified = outcome.result is RepairResult.NOT_VERIFIED
        record = AccountRepairRecord(
            at=outcome.at,
            result=outcome.result,
            target=plan.target.device_id,
            writes=tuple(WrittenSlot.of(write) for write in outcome.sent),
            before={device_id: reading.presets for device_id, reading in outcome.before.items()},
            after={device_id: reading.presets for device_id, reading in outcome.after.items()},
            pending_verify=tuple(d for d in outcome.unverified if not_verified and d in outcome.before),
            detail=outcome.detail,
            holds_alert=not_verified and bool(outcome.sent),
            kind=plan.kind,
        )
        reason = _LATCHING[outcome.result]
        latched = None if reason is None else RepairLatch(since=outcome.at, reason=reason, detail=outcome.detail)
        return replace(self, records={**self.records, plan.account: record}, latch=_first_latch(self.latch, latched))

    def interrupted(self, *, now: int, ending_chars: int) -> AccountRepairs:
        """These repairs with every ``in-progress`` record turned ``interrupted``, and latched if any was.

        Only a holder of the state lock calls this, right after its load: a record still
        ``in-progress`` then belongs to a process that ended mid-repair, while a reader without the
        lock may be looking at a repair that is running. The record keeps its start, so its window
        stands, and the account's speakers, whom its notes and report name. The latch names each
        account by its ending, as every message does.

        Args:
            now: Epoch seconds of the load.
            ending_chars: How many last characters of an account id the latch shows: the pass's
                one width for every account it names.

        Returns:
            The repairs after it; unchanged when nothing was in progress.
        """
        stale = [repair.account for repair in self.in_progress()]
        pressing = [press.device_id for press in self.presses_in_progress()]
        if not stale and not pressing:
            return self
        records = {**self.records}
        for account in stale:
            records[account] = replace(records[account], result=RepairResult.INTERRUPTED)
        wedges = {**self.wedges}
        cut = "the watchdog stopped before the POWER press ended; it may have pressed"
        for device_id in pressing:
            wedges[device_id] = replace(wedges[device_id], result=WedgeResult.INTERRUPTED, detail=cut)
        said: list[str] = []
        if stale:
            names = ", ".join(shortened_account(account, width=ending_chars) for account in stale)
            said.append(f"the repair of account(s) {names} was interrupted")
        if pressing:
            said.append(f"the POWER press on {', '.join(self.wedges[d].name for d in pressing)} was interrupted")
        latched = RepairLatch(since=now, reason=LatchReason.INTERRUPTED, detail="; ".join(said))
        return replace(self, records=records, wedges=wedges, latch=_first_latch(self.latch, latched))

    def in_progress(self) -> tuple[OpenRepair, ...]:
        """Every account repair held as in progress, in account order, with every speaker of its account.

        As loaded: ``self-check`` shows them, ``repair-reset`` names those it turns interrupted, and
        :meth:`interrupted` turns exactly these. A press is never one of them
        (:meth:`presses_in_progress`).

        Examples:
            >>> AccountRepairs.empty().in_progress()
            ()
        """
        return tuple(
            OpenRepair(account, record.at, record.speakers)
            for account, record in self.records.items()
            if record.result is RepairResult.IN_PROGRESS
        )

    def presses_in_progress(self) -> tuple[OpenPress, ...]:
        """Every POWER press held as in progress, in device id order.

        As loaded: ``self-check`` shows them, ``repair-reset`` names those it turns interrupted, and
        :meth:`interrupted` turns exactly these.

        Examples:
            >>> from soundtouch_watchdog.domain.wedge_repair import WedgeRecord, WedgeResult
            >>> pressing = WedgeRecord(at=60, name="Speaker 1", account=None, result=WedgeResult.IN_PROGRESS)
            >>> AccountRepairs.empty().wedge_recorded("F0F000000001", pressing).presses_in_progress()
            (OpenPress(device_id='F0F000000001', name='Speaker 1', at=60),)
        """
        return tuple(
            OpenPress(device_id=device_id, name=w.name, at=w.at)
            for device_id, w in self.wedges.items()
            if w.result is WedgeResult.IN_PROGRESS
        )

    def latch_reset(self) -> AccountRepairs:
        """These repairs with the latch cleared, and nothing else: every record and its window stays."""
        return replace(self, latch=None)

    def held_speakers(self) -> tuple[WedgeEntry, ...]:
        """Every speaker a press that did not clear it holds, by device id, with that press's record.

        As loaded: ``self-check`` lists them, and ``release-speaker`` releases one of them by name
        (:meth:`hold_released`).

        Examples:
            >>> AccountRepairs.empty().held_speakers()
            ()
        """
        return tuple(WedgeEntry(device_id, w) for device_id, w in self.wedges.items() if w.holds_speaker)

    def hold_released(self, device_id: str) -> AccountRepairs:
        """These repairs with the hold on ``device_id`` released; unchanged when that speaker is not held.

        Only the named speaker: releasing a hold is a person's act about one speaker they restarted,
        never a side effect. Its record stays, so its window still counts from its press and its
        report is still owed until a notifier takes it; only the hold ends.

        Examples:
            >>> from soundtouch_watchdog.domain.wedge_repair import AfterPress
            >>> stuck = WedgeRecord(
            ...     at=0, name="Speaker 1", account=None, result=WedgeResult.DID_NOT_HOLD, after=AfterPress.STILL_WEDGED
            ... )
            >>> held = AccountRepairs.empty().wedge_recorded("F0F000000001", stuck)
            >>> held.hold_released("F0F000000001").held_speakers()
            ()
            >>> held.hold_released("F0F000000002") == held
            True
        """
        record = self.wedges.get(device_id)
        if record is None or not record.holds_speaker:
            return self
        return replace(self, wedges={**self.wedges, device_id: replace(record, released=True)})

    def judged(
        self, readings: Mapping[str, SpeakerReading], *, now: int, min_age_s: int, ending_chars: int
    ) -> AccountRepairs:
        """These repairs with every pending speaker and every press judged by a regular pass's ``readings``.

        Each record goes through :func:`judge_repair`; a record that comes out SPREAD or
        did-not-hold latches the site (``_LATCHING``) from ``now``, its latch naming the account by
        its ending, the verdict and its outcome (:func:`outcome_line`), the speakers by the names
        ``readings`` give them. Each press goes through :func:`judge_wedge`; one that comes out
        ``woke`` latches the site from ``now``. A latch already set is kept.

        Args:
            readings: The regular pass's readings, by device id.
            now: Epoch seconds of the pass.
            min_age_s: How old a repair must be before a reading judges it: the last ``verify_after_s``.
            ending_chars: How many last characters of an account id the latch shows: the pass's
                one width for every account it names.

        Returns:
            The repairs after the judgement.
        """
        records = {
            account: judge_repair(record, readings, now=now, min_age_s=min_age_s)
            for account, record in self.records.items()
        }
        latch = self.latch
        names = {device_id: reading.device.name for device_id, reading in readings.items()}
        for account, record in records.items():
            if record != self.records[account]:
                latch = _first_latch(latch, judged_latch(account, record, names, now=now, ending_width=ending_chars))
        # A press that did not clear stays an alert with its fix line and latches nothing; a press
        # this pass judges woke (:func:`judge_wedge`) latches from now, as one the read right after
        # it saw awake.
        wedges = {
            device_id: judge_wedge(
                record, readings.get(device_id), now=now, min_age_s=min_age_s, give_up_after_s=GIVE_UP_AFTER_S
            )
            for device_id, record in self.wedges.items()
        }
        for device_id, record in wedges.items():
            if record != self.wedges[device_id]:
                latch = _first_latch(latch, _woke_latch(record, since=now))
        return replace(self, records=records, latch=latch, wedges=wedges)

    def released(self, *, now: int, min_age_s: int) -> AccountRepairs:
        """These repairs with the hold of every repair a reading at ``now`` can judge released.

        A regular pass calls it after judging, whatever it judged: the alert then goes out with the
        repair's outcome when the fault still stands. A repair younger than ``min_age_s`` could not
        be judged (:meth:`AccountRepairRecord.judgeable_at`), so its hold stands until the first
        regular pass old enough to judge it.

        Args:
            now: Epoch seconds of the regular pass.
            min_age_s: How old a repair must be before a reading judges it: the last ``verify_after_s``.

        Returns:
            The repairs with those holds released.
        """
        records = {
            account: replace(record, holds_alert=False)
            if record.holds_alert and record.judgeable_at(now=now, min_age_s=min_age_s)
            else record
            for account, record in self.records.items()
        }
        return replace(self, records=records)

    def held_keys(self) -> frozenset[AlertKey]:
        """The alerts held for a repair's judgement: each speaker's of an account holding one, and a pressed speaker's.

        An account's record holds each speaker's alert of the kind it repaired
        (:meth:`AccountRepairRecord.alert_key`).

        Examples:
            >>> AccountRepairs.empty().held_keys()
            frozenset()
        """
        accounts = (
            record.alert_key(d) for record in self.records.values() if record.holds_alert for d in record.speakers
        )
        presses = (wedge_alert_key(device_id) for device_id, w in self.wedges.items() if w.holds_alert)
        return frozenset((*accounts, *presses))

    def pruned(self, *, accounts: Collection[str], now: int, window_s: int) -> AccountRepairs:
        """These repairs without the records nothing needs any more.

        A record goes by :meth:`AccountRepairRecord.kept`: once its report was taken and its window
        has ended, an adopt when its account has no speaker left in ``accounts``, a store whether
        or not it has. A wedge record goes by its own rule (:meth:`~.wedge_repair.WedgeRecord.kept`): it
        stays while its press has not ended, its report is owed, it holds the alert or the speaker,
        or its window is open, and goes once nothing needs it, whether or not the speaker's
        account is still known. A record that stays loses its note (``ahead``) once its own time is
        a window old: neither time can hold anything any more.

        Args:
            accounts: Every account a speaker is known in, read or last-known-good.
            now: Epoch seconds of the pass.
            window_s: Seconds after a repair before the same account may be repaired again.

        Returns:
            The repairs without those records.
        """
        records = {
            account: replace(record, ahead=note_needed(record.at, record.ahead, now=now, window_s=window_s))
            for account, record in self.records.items()
            if record.kept(known=account in accounts, now=now, window_s=window_s)
        }
        wedges = {
            device_id: replace(w, ahead=note_needed(w.at, w.ahead, now=now, window_s=window_s))
            for device_id, w in self.wedges.items()
            if w.kept(now=now, window_s=window_s)
        }
        return replace(self, records=records, wedges=wedges)


def precondition(plan: RepairPlan, fresh: Mapping[str, SpeakerReading], *, now: int, quiet_s: int) -> Refusal | None:
    """Refuse ``plan`` unless the re-read of its account says it may still write, checks in a fixed order.

    In order, each with its own reason: the target answered as itself (``not-answering``); every
    speaker of the account answered with its copy read (``account-not-read``); every speaker's
    radio source is READY and none is wedged, as planning trusts presets (:func:`.presets_trusted`),
    the target named first (``radio-not-ready``, ``wedged``); the target and the copy hold
    each planned button as they did when the plan was made (``plan-stale``); every speaker holds
    the station each write adopts (``account-diverges``), and for a ``short`` store every speaker
    but the target, which lacks it by definition, holds it as an OK row of its copy and, on the
    speaker, holds it for a button restored from the peers or holds no other station there for
    one stored from the own copy (a speaker lacking it does not block: the share may restore it,
    and if not it stays its own short); the account last changed at least ``quiet_s`` ago and
    nothing changed since it was last seen whole (``not-quiet``).

    Args:
        plan: The plan about to be performed.
        fresh: The re-read of every speaker of the account, by device id.
        now: Epoch seconds of the re-read.
        quiet_s: How long the account must have stood unchanged.

    Returns:
        The first check's refusal, or ``None`` when the plan may write.
    """
    for check in (_answered, _account_read, _radio_ready, _as_planned, _account_holds):
        refusal = check(plan, fresh)
        if refusal is not None:
            return refusal
    return _quiet(plan, fresh, now=now, quiet_s=quiet_s)


def read_whole(plan: RepairPlan, fresh: Mapping[str, SpeakerReading]) -> bool:
    """Whether ``fresh`` read every speaker of ``plan``'s account well enough to judge it.

    Only such a re-read may stand for the account's view, and the view takes presets by the rule
    planning takes them by (:func:`.judgeable`): answered as itself, radio source READY, not
    wedged, its copy read. A re-read the precondition refuses as not answering, not read, not
    READY or wedged fails it; one refused by a later check passes it.

    Args:
        plan: The plan whose account was re-read.
        fresh: The re-read, by device id.

    Returns:
        ``True`` when every speaker of the account is judgeable in it.
    """
    return all(judgeable(device, fresh.get(device.device_id)) for device in plan.account_devices)


def _refusal(plan: RepairPlan, reason: RefusalReason, detail: str) -> Refusal:
    return Refusal(reason=reason, subject=plan.target.device_id, detail=detail)


def _answering(device: DeviceRef, reading: SpeakerReading | None) -> SpeakerReading | None:
    if reading is None:
        return None
    resolved = reading.resolved()
    if not resolved.reachable or resolved.info is None or resolved.device.device_id != device.device_id:
        return None
    return resolved


def _answered(plan: RepairPlan, fresh: Mapping[str, SpeakerReading]) -> Refusal | None:
    if _answering(plan.target, fresh.get(plan.target.device_id)) is not None:
        return None
    return _refusal(plan, RefusalReason.NOT_ANSWERING, f"{plan.target.name} did not answer the re-read")


def _account_read(plan: RepairPlan, fresh: Mapping[str, SpeakerReading]) -> Refusal | None:
    for device in plan.account_devices:
        reading = _answering(device, fresh.get(device.device_id))
        if reading is None or reading.stored_rows is None:
            detail = f"{device.name} ({device.device_id}) was not re-read with the service's copy"
            return _refusal(plan, RefusalReason.ACCOUNT_NOT_READ, detail)
    return None


def _radio_ready(plan: RepairPlan, fresh: Mapping[str, SpeakerReading]) -> Refusal | None:
    # Every speaker, not the target alone: sharing carries the adopt to each of them, and their
    # presets decide _account_holds and become the record's before. Planning's own trust rule
    # decides; the target is asked first, so it is the one named when both fail. The two checks
    # before this one passed, so a speaker the rule does not trust is wedged or not READY, and
    # only which of the two is told apart here.
    peers = tuple(d for d in plan.account_devices if d.device_id != plan.target.device_id)
    for device in (plan.target, *peers):
        reading = fresh[device.device_id]
        if presets_trusted(device, reading):
            continue
        if reading.resolved().wedged:
            return _refusal(plan, RefusalReason.WEDGED, f"{device.name} is wedged")
        return _refusal(plan, RefusalReason.RADIO_NOT_READY, f"{device.name}'s radio source is not READY")
    return None


def _as_planned(plan: RepairPlan, fresh: Mapping[str, SpeakerReading]) -> Refusal | None:
    target = fresh[plan.target.device_id].resolved()
    for write in plan.writes:
        if _held(target.presets, write.slot) != _held(plan.planned_from.presets, write.slot):
            return _refusal(plan, RefusalReason.PLAN_STALE, f"button {write.slot} changed since the plan was made")
        if _copy_rows(target, write.slot) != _copy_rows(plan.planned_from, write.slot):
            detail = f"the service's copy of button {write.slot} changed since the plan was made"
            return _refusal(plan, RefusalReason.PLAN_STALE, detail)
    return None


def _account_holds(plan: RepairPlan, fresh: Mapping[str, SpeakerReading]) -> Refusal | None:
    # Device-major, as the refusal names the first speaker that diverges. A store's own target is
    # the speaker lacking the button; a delete reaching the peers between plan and re-read (the
    # delete's own transient) shows here as a peer's copy, or for a store from the peers the peer
    # itself, no longer holding it, and for a store from the own copy as a change _quiet refuses.
    store = plan.kind is FindingKind.SHORT
    holders = tuple(d for d in plan.account_devices if not (store and d.device_id == plan.target.device_id))
    for device, write in itertools.product(holders, plan.writes):
        reading = fresh[device.device_id].resolved()
        detail = _speaker_diverges(plan, device, write, reading)
        if detail is not None:
            return _refusal(plan, RefusalReason.ACCOUNT_DIVERGES, detail)
        if store and not _holds((WrittenSlot.of(write),), reading):
            detail = f"{device.name}'s copy does not hold {write.name} on button {write.slot}"
            return _refusal(plan, RefusalReason.ACCOUNT_DIVERGES, detail)
    return None


def _speaker_diverges(plan: RepairPlan, device: DeviceRef, write: RepairWrite, reading: SpeakerReading) -> str | None:
    held = [StationKey.of_preset(preset) for preset in reading.presets if preset.slot == write.slot]
    if held == [StationKey.of_write(write)]:
        return None
    if plan.kind is FindingKind.SHORT and write.slot not in plan.from_peers:
        # A store from the own copy (design 4.2, owner Q1): only a peer holding another station
        # there could be overwritten by the share; a peer lacking the button may get it from the
        # share too, and if not it stays its own short (the judge leaves it out, _on_buttons).
        return f"{device.name} holds another station than {write.name} on button {write.slot}" if held else None
    return f"{device.name} does not hold {write.name} on button {write.slot}"


def _quiet(plan: RepairPlan, fresh: Mapping[str, SpeakerReading], *, now: int, quiet_s: int) -> Refusal | None:
    # The clock may have been set since the pass noted the view: the note is brought up to the re-read.
    still = now - plan.quiet_view.noted(now=now).quiet_since
    if still < quiet_s:
        return _refusal(plan, RefusalReason.NOT_QUIET, f"the account changed {still} s ago, under {quiet_s} s")
    for device in plan.account_devices:
        if not seen_unchanged(plan.quiet_view, device.device_id, fresh[device.device_id].resolved()):
            return _refusal(
                plan, RefusalReason.NOT_QUIET, f"{device.name} changed since the account was last seen whole"
            )
    return None


def _copy_rows(reading: SpeakerReading, slot: int) -> list[tuple[StationKey, RowVerdict]]:
    rows = reading.stored_rows or ()
    return sorted((StationKey.of_row(r), r.verdict) for r in rows if r.slot == slot)


def judge_repair(
    record: AccountRepairRecord, readings: Mapping[str, SpeakerReading], *, now: int, min_age_s: int
) -> AccountRepairRecord:
    """``record`` with each pending speaker that ``readings`` let judge, judged.

    Only a ``not-verified`` record with speakers pending, at least ``min_age_s`` old, has speakers
    to judge; any other comes back unchanged. Younger, the player may still serve its copy from
    before the write, so a reading then says nothing about the write. A speaker whose presets are
    trusted (answered as itself, READY, not wedged) that no longer holds a button it held before the
    write makes the repair SPREAD, whether or not its copy was read; one whose copy was read and
    lacks a row judged OK with each written station, or whose own buttons lack one, did not hold.
    The buttons matter for a store, whose target lacked the button before the write; after an adopt
    a speaker lacking a written station lost a button it held, which is SPREAD and outranks it. A
    store judges another speaker's own buttons only on a written button it held something on
    before the write: whether the account's share passes the stored preset on to a speaker that
    lacked the button is not known, so one still lacking it stays its own short for a later pass. A
    copy that was not read never judges a write as not held. The worst of those wins and is final:
    the speakers still pending are judged no more, and the site latches on this pass. With neither,
    a speaker whose copy was read is done, the others stay pending, and the repair HELD once none
    is. Every speaker no longer pending that this pass read with trusted presets goes into
    ``after``.

    Every such pass is a look at the repair, whether or not a speaker could be judged; the first
    one's time is kept. Once the repair is ``GIVE_UP_AFTER_S`` old AND an earlier pass has looked,
    the speakers still pending are given up, unread: the repair ends ``not-verified`` with nothing
    pending, which latches nothing, and a reading taken later is never judged, since a button lost
    by then is as likely a person's own edit as the repair's. The first look judges however late
    it comes, so a long pass interval, a watchdog that was down or a clock stepped forward still
    gets the repair checked once.

    Args:
        record: The account's last repair.
        readings: A regular pass's readings, by device id.
        now: Epoch seconds of the pass.
        min_age_s: How old the repair must be before a reading judges it: the last
            ``verify_after_s``.

    Returns:
        The record as judged.
    """
    # A record holds pending speakers only while it is not-verified (its own rules), so an empty
    # pending list stands for every other result too.
    if not record.pending_verify:
        return record
    if not record.awaits_verify(now=now):
        # Cause-neutral: the speaker may never have answered, or answered without a reading a
        # pass could judge (not READY, wedged, its copy unread).
        names = ", ".join(record.pending_verify)
        detail = f"{names} not judged within {GIVE_UP_AFTER_S} s of the repair: given up"
        return replace(record, pending_verify=(), detail=detail)
    if not record.judgeable_at(now=now, min_age_s=min_age_s):
        return record
    trusted = {
        device_id: reading.resolved()
        for device_id, reading in readings.items()
        if device_id in record.pending_verify and _presets_trusted(device_id, reading)
    }
    copied = {d: reading for d, reading in trusted.items() if reading.stored_rows is not None}
    spread = [d for d, reading in trusted.items() if _lost(record.before[d], reading.presets)]
    not_held = {
        d: where
        for d, reading in copied.items()
        if (where := _not_held_in(record.writes, _on_buttons(record, d), reading)) is not None
    }
    pending = tuple(d for d in record.pending_verify if d not in copied)
    result, detail = _verdict(spread=spread, not_held=not_held, pending=pending)
    done = copied
    if result is not RepairResult.NOT_VERIFIED:
        # A spread or a copy that did not hold decides the repair whatever the rest would show.
        pending = ()
        done = trusted
    after = {**record.after, **{d: reading.presets for d, reading in done.items()}}
    if result is RepairResult.HELD:
        # Read off the presets just judged: a store's peer still short of a button is named, not counted.
        detail = _held_said(record, after, {})
    looked_at = now if record.looked_at is None else record.looked_at
    # Kept for a store only: an adopt's outcome line names no speaker, and a file holding only
    # adopts stays readable by the build before the short repair.
    named = not_held if result is RepairResult.DID_NOT_HOLD and record.kind is FindingKind.SHORT else {}
    return replace(
        record,
        result=result,
        after=after,
        pending_verify=pending,
        detail=detail,
        looked_at=looked_at,
        not_held=named,
    )


def spread_speakers(record: AccountRepairRecord) -> tuple[str, ...]:
    """The speakers a judging pass read without a button they held before the write, in device id order.

    The rule :func:`judge_repair` judges SPREAD by, applied to the presets the record kept: a
    speaker in ``after`` that no longer holds a button it held in ``before``.

    Examples:
        >>> record = AccountRepairRecord(
        ...     at=0, result=RepairResult.HELD, target="T", writes=(), before={"P": ()}, after={"P": ()},
        ...     pending_verify=(), detail="",
        ... )
        >>> spread_speakers(record)
        ()
    """
    return tuple(
        device_id for device_id, presets in record.after.items() if _lost(record.before.get(device_id, ()), presets)
    )


def _first_latch(current: RepairLatch | None, candidate: RepairLatch | None) -> RepairLatch | None:
    # A latch already set is kept: it names what first turned repair off, until a reset clears it.
    return candidate if current is None else current


def _woke_latch(record: WedgeRecord, *, since: int) -> RepairLatch | None:
    # The latch outlives the report, which names the zone's speaker from the names it holds then;
    # the latch names it by the device id the record keeps.
    if record.result is not WedgeResult.WOKE:
        return None
    zone = f" ({record.playing_device})" if record.playing_device else ""
    return RepairLatch(since=since, reason=LatchReason.WOKE_AFTER_PRESS, detail=record.detail + zone)


def judged_latch(
    account: str, record: AccountRepairRecord, names: Mapping[str, str], *, now: int, ending_width: int
) -> RepairLatch | None:
    """The latch a regular pass sets when its judgement leaves ``record`` with a latching result.

    The latch names the account by its ending, the verdict and its outcome (:func:`outcome_line`),
    the speakers by ``names``.

    Args:
        account: The repaired account.
        record: Its record as the judgement left it.
        names: Speaker names by device id.
        now: Epoch seconds of the pass: when the latch is set.
        ending_width: How many last characters of the account id the latch shows: the pass's one
            width for every account it names.

    Returns:
        The latch; ``None`` for a result that does not latch.

    Examples:
        >>> record = AccountRepairRecord(
        ...     at=0,
        ...     result=RepairResult.DID_NOT_HOLD,
        ...     target="A",
        ...     writes=(),
        ...     before={},
        ...     after={},
        ...     pending_verify=(),
        ...     detail="",
        ... )
        >>> judged_latch("1000001", record, {}, now=60, ending_width=6).detail.split(":")[0]
        'account ...000001, preset repair did-not-hold'
        >>> judged_latch("1000001", replace(record, result=RepairResult.HELD), {}, now=60, ending_width=6) is None
        True
    """
    reason = _LATCHING[record.result]
    if reason is None:
        return None
    shown = shortened_account(account, width=ending_width)
    said = f"account {shown}, preset repair {record.result.value}: {outcome_line(record, names)}"
    return RepairLatch(since=now, reason=reason, detail=said)


def outcome_line(record: AccountRepairRecord, names: Mapping[str, str]) -> str:
    """What ``record``'s repair came to, in one line naming speakers by name.

    The one wording of an outcome: the report, an alert's repair note and a latch all say it.

    Args:
        record: The account's last repair.
        names: Speaker names by device id; a speaker missing here is named by its device id.

    Returns:
        The line, with the names as given: a caller that puts it into a message cleans it.

    Examples:
        >>> set(_SAID) == set(RepairResult), set(_NOT_HELD_SAID) == set(NotHeldIn)
        (True, True)
    """
    if record.result is RepairResult.DID_NOT_HOLD and record.kind is FindingKind.SHORT:
        # A store is judged on the copy read through every speaker, on the target's own buttons and on
        # another speaker's only where it held something before (``_on_buttons``).
        return _not_held_said(record.not_held, names) if record.not_held else _STORE_NOT_HELD_UNNAMED
    if record.result is RepairResult.HELD:
        return _held_said(record, record.after, names)
    said = _SAID[record.result]
    if said is not None:
        return said
    if record.result is RepairResult.SPREAD:
        lost = spread_speakers(record)
        held = "it" if len(lost) == 1 else "they"
        return f"{_named(lost, names)} lost a button {held} held before the write"
    pending = record.pending_verify
    if pending:
        verb = "is" if len(pending) == 1 else "are"
        return f"{_named(pending, names)} {verb} not judged yet: not read with the service's copy since the repair"
    given_up = record.before.keys() - record.after.keys()
    return f"{_named(given_up, names)} not judged within {GIVE_UP_AFTER_S} s of the repair: given up"


def _named(device_ids: Collection[str], names: Mapping[str, str]) -> str:
    return ", ".join(sorted(names.get(device_id, device_id) for device_id in device_ids))


def _held(presets: tuple[Preset, ...], slot: int) -> StationKey | None:
    held = [StationKey.of_preset(preset) for preset in presets if preset.slot == slot]
    return held[0] if len(held) == 1 else None


def _presets_trusted(device_id: str, reading: SpeakerReading) -> bool:
    return presets_trusted(replace(reading.device, device_id=device_id), reading)


def _lost(before: tuple[Preset, ...], presets: tuple[Preset, ...]) -> bool:
    # The one lost-button rule: judging reads it off a reading's presets, the report off the record's.
    return any(_held(presets, preset.slot) != StationKey.of_preset(preset) for preset in before)


def _holds(writes: tuple[WrittenSlot, ...], reading: SpeakerReading) -> bool:
    kept = {(row.slot, StationKey.of_row(row)) for row in reading.stored_rows or () if row.verdict is RowVerdict.OK}
    return all((write.slot, write.station) in kept for write in writes)


def _on_buttons(record: AccountRepairRecord, device_id: str) -> tuple[WrittenSlot, ...]:
    # The writes a speaker's own buttons are judged on. A store is known to reach its target's
    # button; whether the share passes it on to a speaker that lacked the button is not known
    # (decloud's documented rule passes it on when the speakers already hold the same presets, or
    # none), so such a speaker still lacking it is its own short, not a store that did not hold.
    # Any other speaker is judged on every written button it held something on before the write:
    # still holding another station there, the share did not replace it; having lost the written
    # station it held, it is SPREAD, which outranks this.
    if record.kind is not FindingKind.SHORT or device_id == record.target:
        return record.writes
    held = {preset.slot for preset in record.before[device_id]}
    return tuple(w for w in record.writes if w.slot in held)


def _still_short(record: AccountRepairRecord, after: Mapping[str, tuple[Preset, ...]]) -> dict[str, tuple[int, ...]]:
    # Per speaker other than a store's target: the written buttons its own buttons were not judged on
    # (it lacked them before, ``_on_buttons``) that ``after`` still finds it lacking. An adopt has none.
    if record.kind is not FindingKind.SHORT:
        return {}
    short: dict[str, tuple[int, ...]] = {}
    for device_id in record.before.keys() - {record.target}:
        judged = _on_buttons(record, device_id)
        presets = after.get(device_id, ())
        slots = tuple(w.slot for w in record.writes if w not in judged and _held(presets, w.slot) != w.station)
        if slots:
            short[device_id] = slots
    return short


def _held_said(record: AccountRepairRecord, after: Mapping[str, tuple[Preset, ...]], names: Mapping[str, str]) -> str:
    # What a held repair says, read off ``after``: "every speaker holds" only where it is true.
    short = _still_short(record, after)
    if not short:
        return _HELD_SAID
    peers = sorted((names.get(device_id, device_id), slots) for device_id, slots in short.items())
    said = [_STORE_HELD_SAID.format(target=names.get(record.target, record.target))]
    for name, slots in peers:
        buttons = f"button {slots[0]}" if len(slots) == 1 else f"buttons {', '.join(map(str, slots))}"
        said.append(_STILL_SHORT_SAID.format(name=name, buttons=buttons, them="it" if len(slots) == 1 else "them"))
    return "; ".join(said)


def _not_held_in(
    writes: tuple[WrittenSlot, ...], on_buttons: tuple[WrittenSlot, ...], reading: SpeakerReading
) -> NotHeldIn | None:
    # Held after a write: the copy keeps each written station and so does the speaker's own button
    # for each write in ``on_buttons``.
    buttons = all(_held(reading.presets, w.slot) == w.station for w in on_buttons)
    copy = _holds(writes, reading)
    if buttons and copy:
        return None
    if copy:
        return NotHeldIn.BUTTONS
    return NotHeldIn.COPY if buttons else NotHeldIn.BOTH


def _not_held_said(not_held: Mapping[str, NotHeldIn], names: Mapping[str, str]) -> str:
    # One clause per speaker, in name order; a speaker missing from ``names`` is named by its id.
    said = sorted((names.get(device_id, device_id), where) for device_id, where in not_held.items())
    return "; ".join(_NOT_HELD_SAID[where].format(name=name) for name, where in said)


def _verdict(
    *, spread: list[str], not_held: Mapping[str, NotHeldIn], pending: tuple[str, ...]
) -> tuple[RepairResult, str]:
    if spread:
        lost = "holds what it held" if len(spread) == 1 else "hold what they held"
        return RepairResult.SPREAD, f"{', '.join(spread)} no longer {lost} before the write"
    if not_held:
        return RepairResult.DID_NOT_HOLD, _not_held_said(not_held, {})
    if pending:
        verb = "is" if len(pending) == 1 else "are"
        return RepairResult.NOT_VERIFIED, f"{', '.join(pending)} {verb} still to judge"
    return RepairResult.HELD, _HELD_SAID
