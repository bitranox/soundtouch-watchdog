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
from .wifi_report import WifiReport
from .wifi_report_text import wifi_report_lines

if TYPE_CHECKING:
    from .mail_document import AlertGroup, Block, Document, Fault, PresetRepair, Repair
    from .spoken import Words

__all__ = ["BEFORE_AND_AFTER", "render_text"]

#: A speaker's presets on both sides of a repair, as every form of the message says them.
BEFORE_AND_AFTER = "before {before}; after {after}"

_TAKEN = "Last-known-good taken so far:"
_NONE_TAKEN = "Last-known-good taken so far: none"
_NOT_TAKEN = "Last-known-good not yet taken (a fault or no answer held it back): {names}"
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
    return "\n\n".join("\n".join(_block_lines(block, document.words)) for block in document.blocks)


def _block_lines(block: Block, words: Words) -> list[str]:
    if isinstance(block, (Note, WatchdogNote, HeldNote)):
        return list(block.lines)
    if isinstance(block, Alerts):
        return [line for group in block.groups for line in _group_lines(group, words)]
    if isinstance(block, FirstPassSummary):
        return _first_pass_lines(block, words)
    if isinstance(block, PresetRepairs):
        heading = words.say(_PRESET_REPAIRS_HEADING)
        return [heading, *(line for report in block.reports for line in _preset_repair_lines(report, words))]
    if isinstance(block, WifiReport):
        return wifi_report_lines(block)
    # What is left must be Repairs: a new kind of block is a type error here, not a silent fall-through.
    heading = words.say(_REPAIRS_HEADING)
    return [heading, *(line for report in block.reports for line in _repair_lines(report, words))]


def _group_lines(group: AlertGroup, words: Words) -> list[str]:
    # The faults arrive sorted by kind, so each kind's fix is named once, after its faults.
    lines = [group.label]
    for kind, same_kind in groupby(group.faults, key=lambda fault: fault.kind):
        lines.append(f"  {words.say(kind.value)}")
        for fault in same_kind:
            lines.append(f"    {_fault_line(fault, words)}")
            if fault.repair_note:
                lines.append(f"      {words.say('Repair: {note}', note=fault.repair_note)}")
        lines.append(f"    {words.say('Fix: {fix}', fix=words.sentence(kind.fix))}")
    if group.recoveries:
        lines.append(f"  {words.say('Recovered')}")
        again = [
            (back.name, words.say("{kind}, fine again", kind=words.say(back.kind.value))) for back in group.recoveries
        ]
        lines += [f"    {name}: {what}" for name, what in again]
    return lines


def _fault_line(fault: Fault, words: Words) -> str:
    if fault.streak > 1:
        stood = words.say("{passes:n} passes since {since}", passes=fault.streak, since=fault.since)
    else:
        stood = words.say("since {since}", since=fault.since)
    return f"{fault.name}: {fault.detail} ({stood})"


def _first_pass_lines(summary: FirstPassSummary, words: Words) -> list[str]:
    lines = [words.say(_TAKEN if summary.groups else _NONE_TAKEN)]
    for group in summary.groups:
        lines.append(group.label)
        lines += [f"  {taken.name}: {words.count(taken.presets, 'preset')}" for taken in group.speakers]
    if summary.missing:
        lines.append(words.say(_NOT_TAKEN, names=", ".join(summary.missing)))
    return lines


def _repair_lines(report: Repair, words: Words) -> list[str]:
    say = words.say
    return [
        f"  {report.speaker}: {report.result}",
        f"    {say('Clock before: {clock}', clock=report.clock_before)}",
        f"    {say('Tried: {tried}', tried=report.tried)}",
        *([] if report.fix is None else [f"    {say('Fix: {fix}', fix=report.fix)}"]),
        f"    {say('Source used: {source}', source=report.source)}",
        f"    {say('Clock after: {clock}', clock=report.clock_after)}",
        f"    {say('Next attempt: {when}', when=report.next_attempt)}",
    ]


def _preset_repair_lines(report: PresetRepair, words: Words) -> list[str]:
    say = words.say
    return [
        f"  {say('Account {account}', account=report.account)}: {report.result}",
        f"    {report.sharing}",
        f"    {say('Written: {written}', written=report.written)}",
        f"    {say('Outcome: {outcome}', outcome=report.outcome)}",
        *(f"    {s.name}: {say(BEFORE_AND_AFTER, before=s.before, after=s.after)}" for s in report.speakers),
        *([] if report.hint is None else [f"    {report.hint}"]),
        f"    {say('Next repair of this account: {when}', when=report.next_repair)}",
        f"    {say('Preset repair: {what}', what=report.latch)}",
    ]
