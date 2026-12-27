"""The account repair report: one for each ended repair, owed until a notifier it goes to took it.

An account repair's record owes its report once the repair has ended
(:attr:`~.account_repair.AccountRepairRecord.owes_report`): held, did not hold, spread, interrupted,
a dry run, or not verified with every speaker given up. A record still in progress or with a
speaker pending is not reported yet: under the next-pass verify the repair's own pass ends with
every speaker pending, so one repair is told once, with its judgement. Each owed report rides in
every pass's message until a notifier it goes to took it, so a report can be sent twice but is never
lost. One that goes to no notifier (a repair that worked, with ``repairs`` at ``on_error``) is
settled at once and logged. A delivery marks a record by compare and mark, keyed (account, start
time), so a newer repair of the same account stays owed.

A report names the account by its ending only, says what the repair reaches or is judged on (one
adopt reaches every speaker of the account through its sharing; a store on one speaker's own buttons
is judged on them, on the service's copy read by every speaker of the account, and on another
speaker's own buttons only where it held something on a written button before the store), what was
adopted or stored (or what a dry run would write), the
outcome with speakers by name, every speaker's buttons before the write and as the judging pass
read them (an interrupted repair kept none from before the write, and says so for each speaker of
the account), when the account may be repaired again, and whether account repair is now latched off
for the site. A spread report says that a person's own preset change in the window reads the same
and is cleared with ``repair-reset``; a spread or did-not-hold report also says that a speaker
moved to another account or reset in that hour reads the same. Every field from elsewhere is
stripped of control characters and bounded (:func:`~.digest.clean_field`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, NamedTuple

from .account_repair import LatchReason, latches, outcome_line
from .baseline import shortened_account
from .digest import TOOL, Message, clean_field, shown_at, shown_not_before
from .findings import FindingKind
from .mail_document import PresetRepair, PresetRepairs, SpeakerPresets
from .repair_message import ReportSection, with_report_section
from .repair_types import RefusalReason, RepairResult
from .watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence
    from datetime import tzinfo

    from .account_repair import AccountRepairRecord, AccountRepairs, LatchWords, RepairLatch
    from .readings import Preset
    from .repair_types import Refusal

__all__ = [
    "PRESET_ANSWERS",
    "SPREAD_BY_HAND",
    "STANDING_REFUSALS",
    "AccountRepairKey",
    "AccountReport",
    "latch_line",
    "mark_account_reported",
    "owed_account_reports",
    "repair_notes",
    "spread_hint",
    "with_account_reports",
]

_RESET = f"`{TOOL} repair-reset`"
_WORKED: Final = frozenset({RepairResult.HELD})
#: Refusals no later pass lifts by itself: a person must act, so the alert says why repair waits.
STANDING_REFUSALS: Final = frozenset(
    {
        RefusalReason.FOREIGN_LOCATION,
        RefusalReason.ACCOUNT_DIVERGES,
        RefusalReason.HOST_MISMATCH,
        RefusalReason.NO_SOURCE,
        RefusalReason.BUDGET_TOO_SMALL,
        # A short restored from its peers is anchored to the last pass the speaker held the
        # button; neither fact changes once the speaker lost it, so no later pass lifts these.
        RefusalReason.SET_DIFFERED,
        RefusalReason.PEER_MISSED_PASS,
    }
)
#: An alert's note while account repair is latched off: the digest's latch line says why, once.
_LATCHED_NOTE = "preset repair is latched off (the latch line below says why and how to reset it)"
_MOVED = "A speaker moved to another account or reset within the hour after the repair reads the same."
#: What a person reads beside a spread, in the report and in ``self-check``: their own preset edit in
#: the window reads as a spread too.
SPREAD_BY_HAND = f"If you changed a preset yourself in the window, reset with {_RESET}."

# What stands where a speaker's buttons would be listed. Only an interrupted repair keeps no presets
# from before: the record of how it ended, which holds them, was never written.
_NOT_KEPT: Final = "not kept, the repair was interrupted"
_NOT_JUDGED: Final = "not judged"
_UNCHANGED: Final = "unchanged"
_NO_BUTTONS: Final = "no buttons"
#: The answers a report gives in place of a list of buttons: the watchdog's words, not stations.
PRESET_ANSWERS: Final = frozenset({_NOT_KEPT, _NOT_JUDGED, _UNCHANGED, _NO_BUTTONS})


def spread_hint(latch: RepairLatch) -> str | None:
    """What a person reads beside ``latch``: :data:`SPREAD_BY_HAND` for a spread, else nothing.

    Examples:
        >>> from soundtouch_watchdog.domain.account_repair import RepairLatch
        >>> spread_hint(RepairLatch(since=0, reason=LatchReason.SPREAD, detail="")) == SPREAD_BY_HAND
        True
        >>> spread_hint(RepairLatch(since=0, reason=LatchReason.INTERRUPTED, detail="")) is None
        True
    """
    return SPREAD_BY_HAND if latch.reason is LatchReason.SPREAD else None


class AccountRepairKey(NamedTuple):
    """Which repair a report is about: the account and the moment the repair started.

    Attributes:
        account: The account id.
        at: Epoch seconds the repair started (:attr:`~.account_repair.AccountRepairRecord.at`).
    """

    account: str
    at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountReport:
    """One owed account repair report.

    Attributes:
        account: The account id.
        shown: The account as messages show it: by its ending.
        record: The repair as the state keeps it.
        names: Speaker names by device id; a speaker missing here is named by its device id.
        window_ends_at: Epoch seconds before which the account is not repaired again.
        latch: Why account repair is latched off for the site; ``None`` while it is on.
    """

    account: str
    shown: str
    record: AccountRepairRecord
    names: Mapping[str, str]
    window_ends_at: int
    latch: RepairLatch | None

    @property
    def worked(self) -> bool:
        """Whether the presets were put back and held. A dry run left the fault: its report is its whole point."""
        return self.record.result in _WORKED

    @property
    def key(self) -> AccountRepairKey:
        """The repair this report is about."""
        return AccountRepairKey(self.account, self.record.at)


def owed_account_reports(
    repairs: AccountRepairs, *, names: Mapping[str, str], window_s: int, ending_chars: int
) -> tuple[AccountReport, ...]:
    """Every account repair report still owed, in account order.

    Args:
        repairs: The account repairs as the pass leaves them.
        names: Speaker names by device id.
        window_s: Seconds after a repair before the same account may be repaired again.
        ending_chars: The width accounts are shown with: the pass's one ending for every account.

    Returns:
        The owed reports.
    """
    return tuple(
        AccountReport(
            account=account,
            shown=shortened_account(account, width=ending_chars),
            record=record,
            names=names,
            window_ends_at=record.counts_from + window_s,
            latch=repairs.latch,
        )
        for account, record in repairs.records.items()
        if record.owes_report
    )


def repair_notes(
    repairs: AccountRepairs,
    refused: Iterable[Refusal],
    *,
    names: Mapping[str, str],
    held_back: Collection[str],
    released: Collection[str] = (),
) -> dict[AlertKey, str]:
    """Why repair did not put an ``account-short`` or ``short`` fault right, for the alerts of this pass.

    Each note goes on the alert of the kind its repair or refusal was for: a store's on ``short``,
    an adopt's on ``account-short``.

    Every speaker of an account whose last repair did not hold, spread or was interrupted gets
    that repair's outcome while the account is held back from a new repair
    (:meth:`~.account_repair.AccountRepairs.held_back`: account repair latched off, the repair's
    window still open, or its report still owed). Once nothing holds it back, the next pass may
    repair the account again, so the note of the old repair goes. Every
    speaker of an account whose held alert this pass released gets the repair's outcome too,
    whatever it is: the alert then carries what the repair came to. A speaker
    refused this pass for a reason no later pass lifts (:data:`STANDING_REFUSALS`) gets the
    refusal, and one refused because account repair is latched off says so and points at the
    digest's latch line (:func:`latch_line`), which every digest of a latched pass carries and
    which alone says why and how to reset it, so a message names the latch's reason once. Notes
    are taken afresh each pass, so one never outlives the record or the refusal it names.

    Args:
        repairs: The account repairs as the pass leaves them.
        refused: Every refusal of this pass's account repair step.
        names: Speaker names by device id, which the notes use; a speaker missing here is named by
            its device id.
        held_back: The accounts a repair of would be refused now, by the window rule
            (:meth:`~.account_repair.AccountRepairs.held_back`).
        released: The accounts whose held alert this pass released.

    Returns:
        The note for each key that has one.

    Examples:
        >>> from .account_repair import AccountRepairs
        >>> from .repair_types import Refusal
        >>> diverges = Refusal(RefusalReason.ACCOUNT_DIVERGES, "F0F000000001", "the copies differ")
        >>> notes = repair_notes(AccountRepairs.empty(), [diverges], names={}, held_back=())
        >>> [(key.subject, note) for key, note in notes.items()]
        [('F0F000000001', 'not repaired (account-diverges): the copies differ')]
    """
    notes: dict[AlertKey, list[str]] = {}
    for account, record in repairs.records.items():
        # While the latch, the window or the owed report keeps the account from a new repair, the
        # old repair is why the fault stands.
        if (latches(record.result) and account in held_back) or account in released:
            said = f"the preset repair {record.result.value}: {outcome_line(record, names)}"
            _note(notes, record.speakers, said, kind=record.kind)
    for refusal in refused:
        kind = refusal.kind or FindingKind.ACCOUNT_SHORT
        if refusal.reason in STANDING_REFUSALS:
            _note(notes, (refusal.subject,), f"not repaired ({refusal.reason.value}): {refusal.detail}", kind=kind)
        elif refusal.reason is RefusalReason.LATCHED and repairs.latch is not None:
            _note(notes, (refusal.subject,), _LATCHED_NOTE, kind=kind)
    return {key: "; ".join(dict.fromkeys(lines)) for key, lines in notes.items()}


def latch_line(latch: RepairLatch, *, tz: tzinfo | None, words: LatchWords) -> str:
    """The line a digest and the start message carry while the site latch stands.

    Args:
        latch: The site's latch.
        tz: The zone times are shown in; ``None`` for the host's own.
        words: What the latch stops, from the configured kinds.

    Returns:
        What the latch stops, since when and why, that the clock repair keeps running where it is
        configured, and the command that turns the latched repairs back on; the detail cleaned.

    Examples:
        >>> from datetime import timezone
        >>> from .account_repair import LatchReason, RepairLatch, latch_words
        >>> from .findings import FindingKind
        >>> latch = RepairLatch(since=0, reason=LatchReason.STATE_REPLACED, detail="the state file was replaced")
        >>> words = latch_words({FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED, FindingKind.CLOCK_RESET})
        >>> for sentence in latch_line(latch, tz=timezone.utc, words=words).split(". "):
        ...     print(sentence)
        Automatic preset and POWER-press repair is latched off since 1970-01-01 00:00 UTC: the state file was replaced
        The clock repair is not latched and keeps running
        Reset it with `soundtouch-watchdog repair-reset`.
        >>> latch_line(latch, tz=timezone.utc, words=latch_words({FindingKind.ACCOUNT_SHORT})).split(":")[0]
        'Automatic preset repair is latched off since 1970-01-01 00'
    """
    since = shown_at(latch.since, tz)
    clock = f" {words.clock[0].upper()}{words.clock[1:]}." if words.clock else ""
    return (
        f"Automatic {words.stopped} is latched off since {since}: {clean_field(latch.detail)}.{clock} "
        f"Reset it with {_RESET}."
    )


def _note(notes: dict[AlertKey, list[str]], device_ids: Iterable[str], note: str, *, kind: FindingKind) -> None:
    for device_id in device_ids:
        notes.setdefault(AlertKey(kind, device_id), []).append(note)


def with_account_reports(
    message: Message | None,
    reports: Sequence[AccountReport],
    *,
    site: str,
    tz: tzinfo | None,
    latch_said: bool = False,
) -> Message | None:
    """``message`` with the account repair reports put after it.

    A report that latched account repair off for the site is urgent: a person must look and reset.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        reports: The reports it carries.
        site: The site's name, shown in the subject of a message made of reports alone.
        tz: The zone times are shown in; ``None`` for the host's own.
        latch_said: ``message`` already says why account repair is latched off (a digest's latch
            line), so a report says only that it is, and the command that resets it.

    Returns:
        ``message`` itself when there is no report, else the reports after its body, or a message of
        the reports alone.

    Examples:
        >>> with_account_reports(None, [], site="home", tz=None) is None
        True
    """
    if not reports:
        return message
    block = PresetRepairs(tuple(_report(report, tz, latch_said=latch_said) for report in reports))
    urgent = any(latches(report.record.result) for report in reports)
    section = ReportSection(block=block, count=len(reports), noun="preset repair", urgent=urgent)
    return with_report_section(message, section, site=site)


def mark_account_reported(repairs: AccountRepairs, keys: Collection[AccountRepairKey]) -> AccountRepairs:
    """``repairs`` with each record a delivery carried marked reported, by compare and mark.

    Args:
        repairs: The account repairs as loaded for the record.
        keys: The repairs the delivery settled.

    Returns:
        The repairs with a record marked only when it is still the repair carried (same account and
        start) and has ended; a newer repair of the account stays owed.
    """
    settled = frozenset(keys)
    records = {
        account: replace(record, reported=True)
        if AccountRepairKey(account, record.at) in settled and record.owes_report
        else record
        for account, record in repairs.records.items()
    }
    return replace(repairs, records=records)


def _report(report: AccountReport, tz: tzinfo | None, *, latch_said: bool) -> PresetRepair:
    record = report.record
    return PresetRepair(
        account=report.shown,
        result=record.result.value,
        alerting=latches(record.result),
        dry_run=record.result is RepairResult.DRY_RUN,
        sharing=_sharing(report),
        written=_written(report),
        outcome=clean_field(outcome_line(record, report.names)),
        speakers=tuple(
            SpeakerPresets(
                name=_name(report, device_id), before=_before(record, device_id), after=_after(record, device_id)
            )
            for device_id in sorted(record.speakers, key=lambda device_id: _name(report, device_id))
        ),
        hint=_hint(record),
        next_repair=_next_repair(report, tz),
        latch=_latch_status(report.latch, latch_said=latch_said),
    )


def _sharing(report: AccountReport) -> str:
    if report.record.kind is FindingKind.SHORT:
        # Whether the share passes a store on to a speaker that lacked the button is not known
        # (``_on_buttons`` in account_repair), so the line says where the store is judged, not where it reaches.
        return (
            f"A store on {_name(report, report.record.target)}'s own buttons is judged on them, on the service's "
            f"copy read by every speaker of account {report.shown}, and on another speaker's own buttons only "
            "where it held something on a written button before the store."
        )
    return (
        f"Preset sharing is account-wide: one adopt into account {report.shown}'s copy reaches every speaker of "
        "the account."
    )


def _next_repair(report: AccountReport, tz: tzinfo | None) -> str:
    when = f"not before {shown_not_before(report.window_ends_at, tz)}"
    if report.record.result is RepairResult.DRY_RUN:
        # A dry run's window holds back another dry run only: a live repair never waits for it.
        return f"{when} for a dry run; a live repair does not wait for this one"
    return when


def _latch_status(latch: RepairLatch | None, *, latch_said: bool) -> str:
    if latch is None:
        return "on"
    if latch_said:
        return f"latched off until {_RESET}"
    return f"latched off until {_RESET}: {clean_field(latch.detail)}"


def _name(report: AccountReport, device_id: str) -> str:
    return clean_field(report.names.get(device_id, device_id))


def _written(report: AccountReport) -> str:
    record = report.record
    if record.result is RepairResult.DRY_RUN:
        # A dry run writes nothing; its detail says what it would have adopted.
        return f"nothing (dry run): {clean_field(record.detail)}"
    if not record.writes:
        return "nothing"
    buttons = ", ".join(f"button {w.slot} ({clean_field(w.station.name)})" for w in record.writes)
    # An adopt copies the target's button into the account's copy; a store writes the target's own.
    direction = "to" if record.kind is FindingKind.SHORT else "from"
    return f"{buttons} {direction} {_name(report, record.target)}"


def _hint(record: AccountRepairRecord) -> str | None:
    if record.result is RepairResult.SPREAD:
        return f"{SPREAD_BY_HAND} {_MOVED}"
    if record.result is RepairResult.DID_NOT_HOLD:
        return _MOVED
    return None


def _before(record: AccountRepairRecord, device_id: str) -> str:
    presets = record.before.get(device_id)
    if presets is None:
        return _NOT_KEPT
    return _buttons(presets)


def _after(record: AccountRepairRecord, device_id: str) -> str:
    presets = record.after.get(device_id)
    if presets is None:
        return _NOT_JUDGED
    if presets == record.before.get(device_id):
        return _UNCHANGED
    return _buttons(presets)


def _buttons(presets: tuple[Preset, ...]) -> str:
    if not presets:
        return _NO_BUTTONS
    return clean_field(", ".join(f"{p.slot} {p.name}" for p in sorted(presets, key=lambda p: p.slot)))
