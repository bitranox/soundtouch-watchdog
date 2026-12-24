"""A :class:`~.mail_document.Document` as the plain text every notifier sends.

The text is the message: ntfy sends nothing else, and the email notifier sends it first, with the
HTML beside it. So this renderer is the reference, and it lays a document out exactly as the
composers laid their lines out before there was a document: blocks join by one blank line, a group
heading sits at the margin, a kind two spaces in, each fault and its ``Fix:`` line four. Every
value in a record is already cleaned and bounded by its composer; nothing here cleans again.
"""

from __future__ import annotations

from itertools import groupby
from typing import TYPE_CHECKING

from .mail_document import Alerts, FirstPassSummary, HeldNote, Note, PresetRepairs, WatchdogNote
from .text import plural
from .wifi_report import WifiReport
from .wifi_report_text import wifi_report_lines

if TYPE_CHECKING:
    from .mail_document import AlertGroup, Block, Document, Fault, PresetRepair, Repair, Repairs

__all__ = ["render_text"]

_TAKEN = "Last-known-good taken so far:"
_NOT_TAKEN = "Last-known-good not yet taken (a fault or no answer held it back): "
_REPAIRS_HEADING = "Clock repairs:"
_PRESET_REPAIRS_HEADING = "Preset repairs:"


def render_text(document: Document) -> str:
    """The plain text of ``document``: its blocks in order, one blank line between two.

    Args:
        document: The message as structure.

    Returns:
        The text, with no leading or trailing blank line.

    Examples:
        >>> from soundtouch_watchdog.domain.mail_document import Document, Note, Summary
        >>> document = Document(title="t", summary=Summary(site="home"), blocks=(Note(("a", "b")), Note(("c",))))
        >>> print(render_text(document))
        a
        b
        <BLANKLINE>
        c
    """
    return "\n\n".join("\n".join(_block_lines(block)) for block in document.blocks)


def _block_lines(block: Block) -> list[str]:
    if isinstance(block, (Note, WatchdogNote, HeldNote)):
        return list(block.lines)
    if isinstance(block, Alerts):
        return [line for group in block.groups for line in _group_lines(group)]
    if isinstance(block, FirstPassSummary):
        return _first_pass_lines(block)
    if isinstance(block, PresetRepairs):
        return [_PRESET_REPAIRS_HEADING, *(line for report in block.reports for line in _preset_repair_lines(report))]
    if isinstance(block, WifiReport):
        return wifi_report_lines(block)
    # What is left must be Repairs: a new kind of block is a type error here, not a silent fall-through.
    return _repairs_lines(block)


def _group_lines(group: AlertGroup) -> list[str]:
    # The faults arrive sorted by kind, so each kind's fix is named once, after its faults.
    lines = [group.label]
    for kind, same_kind in groupby(group.faults, key=lambda fault: fault.kind):
        lines.append(f"  {kind.value}")
        for fault in same_kind:
            lines.append(f"    {_fault_line(fault)}")
            if fault.repair_note:
                lines.append(f"      Repair: {fault.repair_note}")
        lines.append(f"    Fix: {kind.fix}")
    if group.recoveries:
        lines.append("  Recovered")
        lines += [f"    {back.name}: {back.kind.value}, fine again" for back in group.recoveries]
    return lines


def _fault_line(fault: Fault) -> str:
    stood = f"{fault.streak} passes since" if fault.streak > 1 else "since"
    return f"{fault.name}: {fault.detail} ({stood} {fault.since})"


def _first_pass_lines(summary: FirstPassSummary) -> list[str]:
    lines = [_TAKEN] if summary.groups else [f"{_TAKEN} none"]
    for group in summary.groups:
        lines.append(group.label)
        lines += [f"  {taken.name}: {plural(taken.presets, 'preset')}" for taken in group.speakers]
    if summary.missing:
        lines.append(_NOT_TAKEN + ", ".join(summary.missing))
    return lines


def _repairs_lines(block: Repairs) -> list[str]:
    return [_REPAIRS_HEADING, *(line for report in block.reports for line in _repair_lines(report))]


def _repair_lines(report: Repair) -> list[str]:
    return [
        f"  {report.speaker}: {report.result}",
        f"    Clock before: {report.clock_before}",
        f"    Tried: {report.tried}",
        *([] if report.fix is None else [f"    Fix: {report.fix}"]),
        f"    Source used: {report.source}",
        f"    Clock after: {report.clock_after}",
        f"    Next attempt: {report.next_attempt}",
    ]


def _preset_repair_lines(report: PresetRepair) -> list[str]:
    return [
        f"  Account {report.account}: {report.result}",
        f"    {report.sharing}",
        f"    Written: {report.written}",
        f"    Outcome: {report.outcome}",
        *(f"    {s.name}: before {s.before}; after {s.after}" for s in report.speakers),
        *([] if report.hint is None else [f"    {report.hint}"]),
        f"    Next repair of this account: {report.next_repair}",
        f"    Preset repair: {report.latch}",
    ]
