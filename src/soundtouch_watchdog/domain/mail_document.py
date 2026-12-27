"""What a message says, as structure: the one source both its plain text and its HTML are drawn from.

A composer (:mod:`.digest`, :mod:`.self_report`, :mod:`.clock_report`, :mod:`.account_report`,
:mod:`.wifi_report_message`, the held-back note of :mod:`.floor`) builds a :class:`Document`
first; :func:`~.mail_text.render_text` turns it into the plain text every notifier sends, and the
email notifier's HTML renderer turns the same records into a page. Nothing here knows HTML or any
other markup: the records hold the words a person reads,
already cleaned and bounded by the composer (:func:`~.digest.clean_field`; a clock repair's fix has
a longer bound of its own, :mod:`.clock_report`), and times already shown in the configured zone.

A document is a title, a summary of what it holds and a sequence of blocks, in the order the plain
text tells them. Blocks join by a blank line in the text; combining two messages (a pass's digest
and the watchdog's own notes, or the clock repair reports after it) joins their blocks the same way
(:meth:`Document.followed_by`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .spoken import ENGLISH, Words
from .watch import AlertKey

if TYPE_CHECKING:
    from .findings import FindingKind
    from .message_part import MessagePart
    from .wifi_report import WifiReport

__all__ = [
    "AlertGroup",
    "Alerts",
    "Block",
    "Document",
    "Fault",
    "FirstPassSummary",
    "HeldNote",
    "Note",
    "PresetRepair",
    "PresetRepairs",
    "Recovery",
    "Repair",
    "Repairs",
    "SpeakerPresets",
    "Summary",
    "Taken",
    "TakenGroup",
    "WatchdogNote",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Fault:
    """One due alert.

    Attributes:
        subject: The speaker's device id, or the site subject (``service``, ``station:<url>``, ...)
            for a kind that names no speaker, and ``site`` for the one ``unreachable`` fault of
            ``unreachable_scope = "site"``.
        name: What a person calls the subject.
        kind: What is wrong; its :attr:`~.findings.FindingKind.fix` is the action it needs.
        detail: What the latest finding measured.
        since: When the current streak began, as a message shows a time.
        streak: Consecutive passes that found it.
        repair_note: What account repair says about it: a repair's outcome, a standing refusal or
            the latch (:func:`~.account_report.repair_notes`); empty when there is nothing to say.
    """

    subject: str
    name: str
    kind: FindingKind
    detail: str
    since: str
    streak: int
    repair_note: str = ""

    @property
    def fix(self) -> str:
        """The action this kind of fault needs."""
        return self.kind.fix

    @property
    def names_a_speaker(self) -> bool:
        """Is the subject a speaker? The site-wide ``unreachable`` fault's is the site (:class:`~.watch.AlertKey`)."""
        return AlertKey(self.kind, self.subject).names_a_speaker


@dataclass(frozen=True, slots=True, kw_only=True)
class Recovery:
    """One alerted fault that cleared.

    Attributes:
        subject: As :attr:`Fault.subject`.
        name: What a person calls the subject.
        kind: What was wrong.
        at: When the pass saw it gone, as a message shows a time; ``None`` when not known.
    """

    subject: str
    name: str
    kind: FindingKind
    at: str | None

    @property
    def names_a_speaker(self) -> bool:
        """Is the subject a speaker? As :attr:`Fault.names_a_speaker`."""
        return AlertKey(self.kind, self.subject).names_a_speaker


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertGroup:
    """The due alerts and recoveries of one group: the site, one account, or the speakers of no known account.

    Attributes:
        label: The group's heading, as the plain text names it (``Site``, ``Account ...1c3e``).
        faults: Its alerts, in the order the text tells them (by kind, then subject).
        recoveries: Its recoveries, in that order too.
    """

    label: str
    faults: tuple[Fault, ...] = ()
    recoveries: tuple[Recovery, ...] = ()


@dataclass(frozen=True, slots=True)
class Alerts:
    """Every due alert and recovery of a pass, group by group.

    Attributes:
        groups: The groups, the site first, then each account, then the speakers of no known account.
    """

    groups: tuple[AlertGroup, ...]


@dataclass(frozen=True, slots=True)
class Note:
    """A remark about the speakers or the service (the version-change remark, the accept hint).

    Attributes:
        lines: Its lines, each one line of the plain text.
    """

    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchdogNote:
    """What the watchdog says about itself: its start, failing passes, a corrupt state, a test.

    Attributes:
        lines: Its lines, each one line of the plain text.
        trouble: The watchdog itself needs the owner (a corrupt state, failing passes); ``False``
            for a start, a recovery or a test.
    """

    lines: tuple[str, ...]
    trouble: bool


@dataclass(frozen=True, slots=True)
class HeldNote:
    """The messages the hourly floor held back, named ahead of the next message (:mod:`.floor`).

    No message switch governs it: it goes to a notifier because that notifier's floor held
    something back (``[watchdog.alerts] min_interval_s``).

    Attributes:
        lines: Its lines, each one line of the plain text.
    """

    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Taken:
    """One speaker whose last-known-good is taken.

    Attributes:
        name: The speaker's name.
        presets: How many presets its last-known-good holds.
    """

    name: str
    presets: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TakenGroup:
    """The speakers of one account whose last-known-good is taken.

    Attributes:
        label: The account's heading, as the plain text names it.
        speakers: The speakers, in device id order.
    """

    label: str
    speakers: tuple[Taken, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class FirstPassSummary:
    """Until every speaker has a last-known-good: what is taken so far, and who is missing.

    Attributes:
        groups: The speakers taken, by account; empty when none is.
        missing: The names of the speakers not yet taken, in device id order.
    """

    groups: tuple[TakenGroup, ...]
    missing: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Repair:
    """One clock repair report, every value as the plain text shows it.

    Attributes:
        subject: The speaker's device id.
        speaker: The speaker's name.
        result: How the attempt ended (a :class:`~.clock_repair.ClockRepairResult` value).
        held: The clock was set and held.
        dry_run: The attempt was a dry run: nothing was set, so it is neither held nor failed.
        clock_before: The clock before the repair.
        tried: Every source tried, with its exit status.
        fix: What the owner can run to clear the failure; ``None`` when the attempt named none.
        source: The source used.
        clock_after: The clock after the repair.
        next_attempt: When the speaker may be tried again.
    """

    subject: str
    speaker: str
    result: str
    held: bool
    dry_run: bool
    clock_before: str
    tried: str
    fix: str | None
    source: str
    clock_after: str
    next_attempt: str


@dataclass(frozen=True, slots=True)
class Repairs:
    """The clock repair reports a message carries.

    Attributes:
        reports: The reports, in device id order.
    """

    reports: tuple[Repair, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class SpeakerPresets:
    """One speaker of a repaired account: its buttons before the write and as the judging pass read them.

    Attributes:
        name: The speaker's name.
        before: Its buttons at the re-read before the write.
        after: Its buttons as the judging pass read them, or why there is no such reading.
    """

    name: str
    before: str
    after: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PresetRepair:
    """One account repair report, every value as the plain text shows it.

    Attributes:
        account: The account, by its ending.
        result: How the repair ended (a :class:`~.repair_types.RepairResult` value).
        alerting: The report asks a person to act: its result latches account repair off, which
            also makes its message urgent.
        dry_run: The repair was a dry run: nothing was written.
        sharing: What one adopt reaches through the account's preset sharing, or where a store is judged.
        written: What was adopted, or what a dry run would adopt.
        outcome: The judgement, naming speakers by name.
        speakers: Every speaker of the account, before and after.
        hint: What a person may do about it; ``None`` when nothing is asked.
        next_repair: When the account may be repaired again.
        latch: Whether account repair is latched off for the site, and why.
    """

    account: str
    result: str
    alerting: bool
    dry_run: bool
    sharing: str
    written: str
    outcome: str
    speakers: tuple[SpeakerPresets, ...]
    hint: str | None
    next_repair: str
    latch: str


@dataclass(frozen=True, slots=True)
class PresetRepairs:
    """The account repair reports a message carries.

    Attributes:
        reports: The reports, in account order.
    """

    reports: tuple[PresetRepair, ...]


#: One block of a document, in the order the plain text tells them.
type Block = Note | WatchdogNote | HeldNote | Alerts | FirstPassSummary | Repairs | PresetRepairs | WifiReport


@dataclass(frozen=True, slots=True, kw_only=True)
class Summary:
    """What a document holds, counted: the words of its summary line and its preview text.

    Attributes:
        site: The site's name.
        alerts: Due alerts.
        recoveries: Due recoveries.
        watching: Speakers watched, while the first-pass summary is in it; ``None`` otherwise.
        repairs: Repair reports, clock and account alike.
        notes: What the watchdog says about itself, as its subject words it (``started``,
            ``3 passes failed in a row``).
    """

    site: str
    alerts: int = 0
    recoveries: int = 0
    watching: int | None = None
    repairs: int = 0
    notes: tuple[str, ...] = ()

    def plus(self, other: Summary) -> Summary:
        """Both summaries' counts added up, and their notes this one's first.

        The site is always this one's; a watching count is this one's, else ``other``'s.

        Args:
            other: The summary added after this one.

        Returns:
            One summary of both.

        Examples:
            >>> Summary(site="home", alerts=2).plus(Summary(site="home", recoveries=1, notes=("started",)))
            Summary(site='home', alerts=2, recoveries=1, watching=None, repairs=0, notes=('started',))
        """
        return Summary(
            site=self.site,
            alerts=self.alerts + other.alerts,
            recoveries=self.recoveries + other.recoveries,
            watching=self.watching if self.watching is not None else other.watching,
            repairs=self.repairs + other.repairs,
            notes=(*self.notes, *other.notes),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Document:
    """One message as structure.

    Attributes:
        title: The message's subject.
        summary: What it holds, counted.
        blocks: Its blocks, in the order the plain text tells them; never empty.
        parts: The message switches whose parts it holds (``[watchdog.messages.<notifier>]``);
            empty for a message no switch governs (the test message).
        words: What the renderers say their own words with. The texts in the document are in the
            same language already (:mod:`.spoken_message`).
    """

    title: str
    summary: Summary
    blocks: tuple[Block, ...]
    parts: frozenset[MessagePart] = frozenset()
    words: Words = field(default=ENGLISH, repr=False, hash=False)

    def followed_by(self, other: Document, *, title: str) -> Document:
        """This document with ``other``'s blocks after its own, under ``title``.

        Args:
            other: The document whose blocks follow.
            title: The combined message's subject.

        Returns:
            One document: the blocks of both, both summaries added up, the parts of both.

        Examples:
            >>> first = Document(title="a", summary=Summary(site="home"), blocks=(Note(("x",)),))
            >>> second = Document(title="b", summary=Summary(site="home"), blocks=(Note(("y",)),))
            >>> first.followed_by(second, title="a; b").blocks
            (Note(lines=('x',)), Note(lines=('y',)))
        """
        return Document(
            title=title,
            summary=self.summary.plus(other.summary),
            blocks=(*self.blocks, *other.blocks),
            parts=self.parts | other.parts,
            words=self.words,
        )
