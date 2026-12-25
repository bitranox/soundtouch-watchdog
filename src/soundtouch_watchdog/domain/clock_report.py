"""The clock repair report: one for each result, owed until a notifier it goes to took it.

Every clock repair attempt leaves a record with ``reported`` false (:mod:`.clock_repair`), except
a ``not-connected`` repeat inside the window of the last one reported, which is only logged
(:func:`~.clock_repair.quiet_repeat`). Each record not yet reported rides in every pass's message
until a notifier it goes to took it, so a report can be sent twice but is never lost. One that goes
to no notifier (a repair that worked, with ``repairs`` at ``on_error``) is settled at once and logged.
A record still ``in-progress`` belongs to a step that is running; it is never reported (a killed
step's record is ``interrupted`` by the next pass, and that is reported). A delivery marks a
record by compare and mark: only the stored record with the key it carried, (device id, start
time), so a newer attempt on the same speaker stays owed.

A report names the speaker, its clock before the repair (in UTC, and as an offset from the
watchdog's time when the repair started), every source tried with its exit status (as the record
keeps them), what the owner can run to clear the failure when an attempt named it (on a ``Fix:``
line of its own, so its own field's bound is the only one that can cut it), the source used, the
verified clock after, the result, and when the speaker may be tried again (the domain's window
decision, :func:`~.clock_repair.starts_window`). Every field that came from elsewhere is stripped
of control characters and bounded: the fix at :data:`_FIX_LIMIT`, so that its command stays whole
with paths of up to 850 bytes, every other one by :func:`~.digest.clean_field`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, NamedTuple

from .clock_repair import ClockRepairResult, report_owed, starts_window
from .digest import FIELD_LIMIT, Message, clean_field, shown_not_before
from .mail_document import Repair, Repairs
from .repair_message import ReportSection, with_report_section
from .text import clip_bytes, strip_control_characters

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from datetime import tzinfo

    from .clock_repair import ClockRepairRecord

__all__ = ["ClockReport", "RepairKey", "mark_reported", "owed_reports", "with_clock_reports"]

_NOT_READ = "not read"
_WORKED: Final = frozenset({ClockRepairResult.HELD})
_UNITS = ((86_400, "d"), (3600, "h"), (60, "min"), (1, "s"))
#: The bound of the ``Fix:`` line in bytes of UTF-8, which is what ntfy counts: room for the two paths
#: the fix names (the ``ssh-keygen`` beside the configured ssh, and ``known_hosts`` in the state
#: directory) at 850 bytes each, besides its sentence and the speaker's address, which one field
#: holds. An ntfy message holds 3840 bytes and loses a line that does not fit with every line after
#: it, so a longer line would hide the rest.
_FIX_LIMIT = 2 * 850 + FIELD_LIMIT


class RepairKey(NamedTuple):
    """Which attempt a report is about: the speaker and the moment the attempt started.

    Attributes:
        device_id: The speaker's device id.
        at: Epoch seconds the attempt started (:attr:`~.clock_repair.ClockRepairRecord.at`).
    """

    device_id: str
    at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ClockReport:
    """One owed clock repair report.

    Attributes:
        device_id: The speaker's device id.
        speaker: The speaker's name, or its device id when no name is known.
        record: The attempt as the state keeps it.
        window_ends_at: Epoch seconds before which the speaker is not tried again; ``None`` when
            the attempt starts no window and the next pass may try again.
    """

    device_id: str
    speaker: str
    record: ClockRepairRecord
    window_ends_at: int | None

    @property
    def worked(self) -> bool:
        """Whether the clock was set and held. A dry run left the fault, and its report is its whole point."""
        return self.record.result in _WORKED

    @property
    def key(self) -> RepairKey:
        """The attempt this report is about."""
        return RepairKey(self.device_id, self.record.at)


def owed_reports(
    records: Mapping[str, ClockRepairRecord], *, names: Mapping[str, str], window_s: int
) -> tuple[ClockReport, ...]:
    """Every report still owed: each record not yet reported and not still running, by device id.

    Args:
        records: Every speaker's last clock repair, by device id.
        names: Speaker names by device id; a speaker missing here is named by its device id.
        window_s: Seconds after an attempt that starts a window before the speaker is tried again.

    Returns:
        The owed reports, in device id order.
    """
    return tuple(
        ClockReport(
            device_id=device_id,
            speaker=names.get(device_id, device_id),
            record=record,
            window_ends_at=_window_ends_at(record, window_s),
        )
        for device_id, record in sorted(records.items())
        if report_owed(record)
    )


def with_clock_reports(
    message: Message | None, reports: Sequence[ClockReport], *, site: str, tz: tzinfo | None
) -> Message | None:
    """``message`` with the clock repair reports put after it.

    A report alone is not urgent: a repair that did not hold leaves the speaker's ``clock-reset``
    finding, which alerts by its own threshold.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        reports: The reports it carries.
        site: The site's name, shown in the subject of a message made of reports alone.
        tz: The zone the window's end is shown in; ``None`` for the host's own. Clocks are shown in UTC.

    Returns:
        ``message`` itself when there is no report, else the reports after its body, or a message of
        the reports alone.

    Examples:
        >>> with_clock_reports(None, [], site="home", tz=None) is None
        True
    """
    if not reports:
        return message
    block = Repairs(tuple(_repair(report, tz) for report in reports))
    section = ReportSection(block=block, count=len(reports), noun="clock repair", urgent=False)
    return with_report_section(message, section, site=site)


def mark_reported(
    records: Mapping[str, ClockRepairRecord], keys: Collection[RepairKey]
) -> dict[str, ClockRepairRecord]:
    """``records`` with each record a delivery carried marked reported, by compare and mark.

    Args:
        records: Every speaker's last clock repair, by device id, as loaded for the record.
        keys: The attempts the delivery settled.

    Returns:
        A new mapping: a record is marked only when it is still the attempt carried (same device id
        and start time) and not still running; the input is untouched.
    """
    settled = frozenset(keys)
    return {
        device_id: replace(record, reported=True) if _carried(device_id, record, settled) else record
        for device_id, record in records.items()
    }


def _window_ends_at(record: ClockRepairRecord, window_s: int) -> int | None:
    start = record.counts_from if starts_window(record) else None
    return None if start is None else start + window_s


def _carried(device_id: str, record: ClockRepairRecord, settled: frozenset[RepairKey]) -> bool:
    return RepairKey(device_id, record.at) in settled and record.result is not ClockRepairResult.IN_PROGRESS


def _repair(report: ClockReport, tz: tzinfo | None) -> Repair:
    record = report.record
    return Repair(
        subject=report.device_id,
        speaker=clean_field(report.speaker),
        result=clean_field(record.result.value),
        held=record.result is ClockRepairResult.HELD,
        dry_run=record.result is ClockRepairResult.DRY_RUN,
        clock_before=_before(record),
        tried=clean_field(record.detail),
        fix=None if record.fix is None else clip_bytes(strip_control_characters(record.fix), _FIX_LIMIT),
        source="none" if record.source is None else clean_field(record.source),
        clock_after=_NOT_READ if record.clock_after is None else _utc(record.clock_after),
        next_attempt=_next_attempt(report.window_ends_at, tz, held=record.result is ClockRepairResult.HELD),
    )


def _before(record: ClockRepairRecord) -> str:
    if record.clock_before is None:
        return _NOT_READ
    offset = record.clock_before - record.at
    if offset == 0:
        return f"{_utc(record.clock_before)}, the same as the watchdog's time"
    direction = "behind" if offset < 0 else "ahead of"
    return f"{_utc(record.clock_before)}, {_span(abs(offset))} {direction} the watchdog's time"


def _next_attempt(window_ends_at: int | None, tz: tzinfo | None, *, held: bool) -> str:
    if window_ends_at is None:
        return "on the next pass"
    when = f"not before {shown_not_before(window_ends_at, tz)}"
    # A clock that held needs no further attempt: the window only says when a new reset may be tried.
    return f"only if the clock is reset again, {when}" if held else when


def _utc(epoch: int) -> str:
    # A speaker's clock is whatever it said: one no calendar can show is reported by its number.
    try:
        return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    except OverflowError, OSError, ValueError:
        return f"epoch {epoch} (not a date)"


def _span(seconds: int) -> str:
    # The two largest units that are not zero: enough to read how far off a clock was.
    parts: list[str] = []
    for size, unit in _UNITS:
        if seconds >= size or (size == 1 and not parts):
            parts.append(f"{seconds // size} {unit}")
            seconds %= size
    return " ".join(parts[:2])
