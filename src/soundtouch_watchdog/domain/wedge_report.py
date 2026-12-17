"""The wedge repair report: every ended press told to the owner, once a notifier that carries it took it.

A wedge record owes a report once its press ended (:attr:`~.wedge_repair.WedgeRecord.owes_report`):
a dry run, a press that never landed, a speaker that woke, a press a later pass judged, one given
up, one interrupted. A ``pressed`` record waits for its verdict, and a ``cleared`` one sent nothing
and owes no report: the pass logs it, and the speaker's ``wedged`` alert notes it while its window
stands (:mod:`.wedge_notes`). Each owed report rides in every pass's message until a notifier that carries
``repairs`` took it; a delivery marks a record by compare and mark, (device id, start time), as the
clock and account reports do.

A report is one line per press: the speaker, when it was pressed, the result and what the speaker
read 5 s after the press. A speaker that woke makes the section urgent: the preset and POWER-press
repairs are off until ``repair-reset`` (the clock repair is not latched), and only a person can say
whether the zone it joined is the house's. A press that did not clear its speaker says the watchdog
will not press it again and names the manual next step: restart it, then ``release-speaker``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, NamedTuple

from .account_repair import CLOCK_NOT_LATCHED, LATCHED_REPAIRS
from .digest import clean_field, shown_at
from .mail_document import Note
from .repair_message import ReportSection, with_report_section
from .wedge_repair import WedgeResult, release_step

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from datetime import tzinfo

    from .account_repair import AccountRepairs
    from .digest import Message
    from .wedge_repair import WedgeRecord

__all__ = ["WedgeRepairKey", "WedgeReport", "mark_wedge_reported", "owed_wedge_reports", "with_wedge_reports"]


class WedgeRepairKey(NamedTuple):
    """Which press a report is about: the speaker and the moment its repair started.

    Attributes:
        device_id: The speaker's device id.
        at: Epoch seconds the repair started (:attr:`~.wedge_repair.WedgeRecord.at`).
    """

    device_id: str
    at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class WedgeReport:
    """One owed wedge repair report.

    Attributes:
        device_id: The speaker's device id.
        speaker: The speaker's name: the newest one known, else the one the record kept.
        record: The repair as the state keeps it.
    """

    device_id: str
    speaker: str
    record: WedgeRecord

    @property
    def key(self) -> WedgeRepairKey:
        """The press this report is about."""
        return WedgeRepairKey(self.device_id, self.record.at)


def owed_wedge_reports(repairs: AccountRepairs, *, names: Mapping[str, str]) -> tuple[WedgeReport, ...]:
    """Every wedge report still owed, in device id order.

    Args:
        repairs: The account repairs, holding each speaker's last wedge repair.
        names: Speaker names by device id; one missing here is named as its record names it.

    Returns:
        The owed reports.
    """
    return tuple(
        WedgeReport(device_id=device_id, speaker=names.get(device_id, record.name or device_id), record=record)
        for device_id, record in sorted(repairs.wedges.items())
        if record.owes_report
    )


def with_wedge_reports(
    message: Message | None, reports: Sequence[WedgeReport], *, site: str, tz: tzinfo | None
) -> Message | None:
    """``message`` with the wedge repair reports put after it; urgent when a speaker woke.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        reports: The reports it carries.
        site: The site's name, shown in the subject of a message made of reports alone.
        tz: The zone the press times are shown in; ``None`` for the host's own.

    Returns:
        ``message`` itself when there is no report, else the reports after its body, or a message of
        the reports alone.

    Examples:
        >>> with_wedge_reports(None, [], site="home", tz=None) is None
        True
    """
    if not reports:
        return message
    block = Note(tuple(_line(report, tz) for report in reports))
    woke = any(report.record.result is WedgeResult.WOKE for report in reports)
    section = ReportSection(block=block, count=len(reports), noun="wedge repair", urgent=woke)
    return with_report_section(message, section, site=site)


def mark_wedge_reported(repairs: AccountRepairs, keys: Collection[WedgeRepairKey]) -> AccountRepairs:
    """``repairs`` with each wedge record a delivery carried marked reported, by compare and mark.

    Args:
        repairs: The account repairs as loaded for the record.
        keys: The presses the delivery settled.

    Returns:
        The repairs with a record marked only when it is still the press carried (same speaker and
        start) and still owes its report; a newer press of the speaker stays owed.
    """
    settled = frozenset(keys)
    wedges = {
        device_id: replace(record, reported=True)
        if WedgeRepairKey(device_id, record.at) in settled and record.owes_report
        else record
        for device_id, record in repairs.wedges.items()
    }
    return replace(repairs, wedges=wedges)


#: What a latching press's line says of the latch: what it stops, and that the clock repair is outside it.
_LATCHED = f"{LATCHED_REPAIRS} is off until repair-reset ({CLOCK_NOT_LATCHED})"
#: What each ended press asks of the owner, after its result.
_NEXT = {
    WedgeResult.WOKE: f"{_LATCHED}; check what the speaker plays",
    WedgeResult.INTERRUPTED: f"the watchdog stopped during the press; {_LATCHED}",
}
#: What a press that did not clear its speaker says first; the manual next step follows it.
_HELD = {
    WedgeResult.DID_NOT_HOLD: "the speaker is still wedged",
    WedgeResult.NOT_VERIFIED: "nothing showed the press cleared it",
}
#: Why the watchdog leaves a held speaker to a person.
_NOT_AGAIN = "the watchdog will not press it again (POWER is a toggle)"


def _line(report: WedgeReport, tz: tzinfo | None) -> str:
    record = report.record
    parts = [
        f"{clean_field(report.speaker)} ({report.device_id}): POWER press at {shown_at(record.at, tz)}",
        f"result {record.result.value}",
    ]
    if record.detail:
        parts.append(clean_field(record.detail))
    if record.result in _NEXT:
        parts.append(_NEXT[record.result])
    if record.result in _HELD:
        parts.extend((_HELD[record.result], _NOT_AGAIN, release_step(report.device_id)))
    return "; ".join(parts)
