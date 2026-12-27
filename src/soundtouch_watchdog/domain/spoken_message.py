"""One finished message in the owner's language: its subject, every sentence in it, and its plain text.

What the watchdog wrote is said in the language; what names a thing is not: a speaker, a station, the
site, an account's ending, a device id. A name that equals one of the watchdog's own words ("Site", "started")
would otherwise be changed, so each field is listed here as one or the other, never looked for.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .account_report import PRESET_ANSWERS
from .findings import FindingKind
from .mail_document import (
    AlertGroup,
    Alerts,
    Block,
    Document,
    Fault,
    FirstPassSummary,
    HeldNote,
    Note,
    PresetRepair,
    PresetRepairs,
    Recovery,
    Repair,
    Repairs,
    SpeakerPresets,
    WatchdogNote,
)
from .mail_text import render_text
from .spoken import Language
from .text import Clipped, clip
from .wifi_report import UNNAMED_SPEAKER

if TYPE_CHECKING:
    from .digest import Message
    from .spoken import Words

__all__ = ["Spoken", "spoken", "spoken_document"]


@dataclass(frozen=True, slots=True)
class Spoken:
    """A message in a language.

    Attributes:
        message: The message.
        words: What it was said with; ``None`` for one left as it was.
        texts_left: How many of its finished texts are still English, wholly or in part.
    """

    message: Message
    words: Words | None = None
    texts_left: int = 0

    @property
    def left(self) -> int:
        """How many texts and labels are still English because no translation fits them.

        A page is written while the message is sent, so its labels count from then on.
        """
        return self.texts_left + (0 if self.words is None else len(self.words.unsaid))


def spoken(message: Message, words: Words) -> Spoken:
    """``message`` said with ``words``.

    Args:
        message: The message, in English.
        words: The language's texts.

    Returns:
        The message in the language, urgent as it was; in English the same message, untouched.

    Examples:
        >>> from .digest import Message
        >>> from .spoken import Words
        >>> words = Words(language=Language.DE, texts={"{x} started": "{x} gestartet"}, nouns={}, decimal=",")
        >>> told = spoken(Message(subject="it started", body="  it started\\nx", urgent=False), words)
        >>> told.message.subject, told.message.body, told.left
        ('it gestartet', '  it gestartet\\nx', 1)
    """
    if words.language is Language.EN:
        return Spoken(message)
    teller = _Teller(words)
    if message.document is None:
        body = "\n".join(teller.line(line) for line in message.body.split("\n"))
        told = replace(message, subject=teller.text(message.subject), body=body)
        return Spoken(told, words=teller.words, texts_left=teller.left)
    document = teller.document(message.document)
    told = replace(message, subject=document.title, body=render_text(document), document=document)
    return Spoken(told, words=teller.words, texts_left=teller.left)


def spoken_document(document: Document, words: Words) -> Document:
    """``document`` alone said with ``words``, as :func:`spoken` says a message's.

    Args:
        document: The message as structure, in English.
        words: The language's texts.

    Returns:
        The document in the language; in English the same document.
    """
    return document if words.language is Language.EN else _Teller(words).document(document)


class _Teller:
    """Says one message's texts, and counts those it had to leave in English."""

    def __init__(self, words: Words) -> None:
        self.words = words.for_one_message()
        self.left = 0

    def text(self, english: str) -> str:
        if isinstance(english, Clipped):
            return clip(self.text(english.uncut), english.limit)
        if not english:
            return english
        said = self.words.recognised(english)
        if said is not None:
            return said
        self.left += 1
        return self.words.sentence(english)

    def names(self, english: str) -> str:
        """A text of names or another program's words: what is known of it is said, the rest is no gap."""
        if isinstance(english, Clipped):
            return clip(self.words.sentence(english.uncut), english.limit)
        return self.words.sentence(english)

    def line(self, english: str) -> str:
        # The plain text sets one line under another by its indent, which no template carries.
        words = english.lstrip(" ")
        return english[: len(english) - len(words)] + self.text(words)

    def lines(self, english: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(self.line(line) for line in english)

    def document(self, document: Document) -> Document:
        summary = document.summary
        return replace(
            document,
            title=self.text(document.title),
            summary=replace(summary, notes=tuple(self.text(note) for note in summary.notes)),
            blocks=tuple(self._block(block) for block in document.blocks),
            words=self.words,
        )

    def _block(self, block: Block) -> Block:
        match block:
            case Note() | WatchdogNote() | HeldNote():
                return replace(block, lines=self.lines(block.lines))
            case Alerts():
                return Alerts(tuple(self._group(group) for group in block.groups))
            case FirstPassSummary():
                groups = tuple(replace(group, label=self.text(group.label)) for group in block.groups)
                return replace(block, groups=groups)
            case Repairs():
                return Repairs(tuple(self._repair(report) for report in block.reports))
            case PresetRepairs():
                return PresetRepairs(tuple(self._preset_repair(report) for report in block.reports))
            case _:
                # The Wi-Fi report is figures and names; its renderers put them into words.
                named = tuple(
                    replace(speaker, name=self.words.say(UNNAMED_SPEAKER))
                    if speaker.name == UNNAMED_SPEAKER
                    else speaker
                    for speaker in block.speakers
                )
                return replace(block, words=self.words, speakers=named)

    def _group(self, group: AlertGroup) -> AlertGroup:
        return AlertGroup(
            label=self.text(group.label),
            faults=tuple(self._fault(fault) for fault in group.faults),
            recoveries=tuple(replace(back, name=self._name(back)) for back in group.recoveries),
        )

    def _name(self, record: Fault | Recovery) -> str:
        # A speaker and a station have names of their own; what else there is, such as the service or a
        # notifier, the watchdog named itself.
        given = record.names_a_speaker or record.kind is FindingKind.STATION_DEAD
        return record.name if given else self.names(record.name)

    def _fault(self, fault: Fault) -> Fault:
        return replace(
            fault,
            name=self._name(fault),
            detail=self.text(fault.detail),
            repair_note=self.text(fault.repair_note),
        )

    def _repair(self, report: Repair) -> Repair:
        return replace(
            report,
            result=self.text(report.result),
            clock_before=self.text(report.clock_before),
            tried=self.names(report.tried),
            fix=None if report.fix is None else self.names(report.fix),
            source=self.names(report.source),
            clock_after=self.text(report.clock_after),
            next_attempt=self.text(report.next_attempt),
        )

    def _preset_repair(self, report: PresetRepair) -> PresetRepair:
        return replace(
            report,
            result=self.text(report.result),
            sharing=self.text(report.sharing),
            written=self.text(report.written),
            outcome=self.text(report.outcome),
            speakers=tuple(self._presets(speaker) for speaker in report.speakers),
            hint=None if report.hint is None else self.text(report.hint),
            next_repair=self.text(report.next_repair),
            latch=self.text(report.latch),
        )

    def _presets(self, speaker: SpeakerPresets) -> SpeakerPresets:
        return replace(speaker, before=self._buttons(speaker.before), after=self._buttons(speaker.after))

    def _buttons(self, english: str) -> str:
        # A list of buttons names stations; only what stands in its place is the watchdog's.
        return self.text(english) if english in PRESET_ANSWERS else english
