"""The watchdog's messages about itself: its start, failing passes, their end, a lost state or database, a test.

A watchdog that restarts, fails or loses its memory must say so, or its silence reads as "all
fine" (C1 decision 2, plan decisions 7 and 8). These messages are composed like the digest's: the
subject names the site, every field that came from elsewhere (a file path, an exception's text) is
stripped of control characters and bounded (:func:`~.digest.clean_field`), and times are shown in
the configured zone. An exception's text may quote a URL with a secret in it, so every URL in an
error is cut to its host first (:func:`~.text.without_url_secrets`).

The start message goes out on its own before the first pass. A failing streak is reported on its
own, since no pass completed to carry it. A recovery and a corrupt state found while running ride
the next pass's message (:func:`with_self_notes`), ahead of its digest, so one pass still sends one
message. ``test-alert`` sends :func:`compose_test_alert` through each notifier on its own.

A damaged Wi-Fi sample database moved aside at the start is reported beside a corrupt state file,
in its own words, by the same ``corrupt_state`` switch: the start message names it, and until a
notifier took it every pass's message does.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .digest import TOOL, Message, clean_field, shown_at
from .mail_document import Document, Summary, WatchdogNote
from .mail_text import render_text
from .message_part import MessagePart
from .repair_types import repair_modes_text
from .text import without_url_secrets

if TYPE_CHECKING:
    from datetime import tzinfo

    from .findings import FindingKind
    from .repair_types import RepairMode

__all__ = [
    "CorruptReport",
    "SelfNotes",
    "Start",
    "compose_failing",
    "compose_start",
    "compose_test_alert",
    "with_self_notes",
]

_CORRUPT_SUBJECT = "the state file was corrupt"
_DB_CORRUPT_SUBJECT = "the Wi-Fi sample database was corrupt"
_SETTINGS_CORRUPT_SUBJECT = "the changed settings were corrupt"
_RECOVERED_SUBJECT = "passes complete again"


@dataclass(frozen=True, slots=True)
class CorruptReport:
    """A corrupt file was moved aside: the state file (plan decision 7) or the Wi-Fi sample database.

    Attributes:
        moved_to: Where the corrupt file now lies, for a person to look at.
        found_at: Epoch seconds it was found.
    """

    moved_to: str
    found_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Start:
    """What a start knows about the time before it.

    Attributes:
        started_at: Epoch seconds of this start.
        last_pass_at: Epoch seconds of the last completed pass; ``None`` when there was none, or
            when the state that would say so could not be read or was corrupt.
        state_read: The state could be read at start.
        corrupt: A corrupt state file no delivered message has reported yet.
        repair_latch: The line saying account repair is latched off for the site; empty while it
            is on or the state could not say.
        repair_modes: Each kind repair acts on, with its effective mode (live or dry run); empty
            while repair is off.
        db_corrupt: A damaged Wi-Fi sample database moved aside that no delivered message has
            reported yet.
        settings_corrupt: The same for a damaged file with the settings changed at run time.
    """

    started_at: int
    last_pass_at: int | None
    state_read: bool
    corrupt: CorruptReport | None
    repair_latch: str = ""
    repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ()
    db_corrupt: CorruptReport | None = None
    settings_corrupt: CorruptReport | None = None

    def troubled(self, *, outage_s: int) -> bool:
        """Whether the start tells of something wrong: lost data, an unreadable state or a long gap.

        Args:
            outage_s: Seconds without a completed pass after which the gap counts as an outage.

        Returns:
            ``False`` for a restart after a short gap, and for the first start of all, which has
            no pass to look back on. A last pass later than the start is trouble: the host's clock is
            behind, so how long the watchdog was away is not known.

        Examples:
            >>> first = Start(started_at=9000, last_pass_at=None, state_read=True, corrupt=None)
            >>> first.troubled(outage_s=3600)
            False
            >>> from dataclasses import replace
            >>> [replace(first, last_pass_at=at).troubled(outage_s=3600) for at in (9001, 9000, 5400, 5399)]
            [True, False, False, True]
        """
        if self.damage.troubled or not self.state_read:
            return True
        return self.gap_s is not None and not 0 <= self.gap_s <= outage_s

    @property
    def damage(self) -> SelfNotes:
        """What this start owes about damaged files, every one of them."""
        return SelfNotes(corrupt=self.corrupt, db_corrupt=self.db_corrupt, settings_corrupt=self.settings_corrupt)

    @property
    def gap_s(self) -> int | None:
        """Seconds since the last completed pass, below zero with a clock behind it; ``None`` without a pass."""
        return None if self.last_pass_at is None else self.started_at - self.last_pass_at


@dataclass(frozen=True, slots=True, kw_only=True)
class SelfNotes:
    """What the next pass's message owes about the watchdog itself.

    Attributes:
        corrupt: A corrupt state file no delivered message has reported yet.
        recovered: A reported streak of failing passes has ended with this pass.
        failed_in_a_row: How long that streak was; 0 when it is not known.
        db_corrupt: A damaged Wi-Fi sample database moved aside that no delivered message has
            reported yet.
        settings_corrupt: The same for a damaged file with the settings changed at run time.
    """

    corrupt: CorruptReport | None = None
    recovered: bool = False
    failed_in_a_row: int = 0
    db_corrupt: CorruptReport | None = None
    settings_corrupt: CorruptReport | None = None

    @property
    def empty(self) -> bool:
        """Nothing is owed."""
        return not self.troubled and not self.recovered

    @property
    def troubled(self) -> bool:
        """A damaged file is owed: what makes a note urgent."""
        return any(each is not None for each in (self.corrupt, self.db_corrupt, self.settings_corrupt))


def compose_start(start: Start, *, site: str, tz: tzinfo | None, report_corrupt: bool = True) -> Message:
    """The start message: the gap, a corrupt state or database if one was found, each repair kind's mode and the latch.

    Args:
        start: What this start knows about the time before it.
        site: The site's name, shown in the subject.
        tz: The zone times are shown in; ``None`` for the host's own.
        report_corrupt: Whether the message reports a corrupt state file and a damaged database;
            the gap line names a corrupt state file either way, since it is why the gap is not known.

    Returns:
        The message; urgent only when it reports a corrupt state file or database, since a lost
        last-known-good or lost samples need the owner.

    Examples:
        >>> from datetime import timezone
        >>> start = Start(started_at=7200, last_pass_at=3600, state_read=True, corrupt=None)
        >>> compose_start(start, site="home", tz=timezone.utc).body
        'Was not running from 1970-01-01 01:00 UTC (its last completed pass) to 1970-01-01 02:00 UTC.'
        >>> from dataclasses import replace
        >>> from .findings import FindingKind
        >>> from .repair_types import RepairMode
        >>> modes = ((FindingKind.ACCOUNT_SHORT, RepairMode.DRY_RUN), (FindingKind.CLOCK_RESET, RepairMode.LIVE))
        >>> compose_start(replace(start, repair_modes=modes), site="home", tz=timezone.utc).body.splitlines()[1]
        'Repair is on: account-short dry run, clock-reset live.'
    """
    lines = [_gap_line(start, tz)]
    parts = ["started"]
    switches = {MessagePart.START}
    reported = start.damage if report_corrupt else SelfNotes()
    _add_corrupt(reported, tz=tz, lines=lines, parts=parts, switches=switches)
    if start.repair_modes:
        # Each kind's own dry run decides whether it writes: the owner reads here which ones do.
        lines.append(f"Repair is on: {repair_modes_text(start.repair_modes)}.")
    if start.repair_latch:
        lines.append(clean_field(start.repair_latch))
    note = WatchdogNote(lines=tuple(lines), trouble=reported.troubled)
    return _watchdog_message(site, parts=parts, note=note, switches=switches, urgent=note.trouble)


def compose_failing(*, site: str, consecutive: int, error: str) -> Message:
    """The message that passes keep failing (plan decision 8), naming the latest error.

    Args:
        site: The site's name, shown in the subject.
        consecutive: Passes in a row that failed.
        error: The latest pass's error, as its type and text; every URL in it is cut to its host.

    Returns:
        The message, urgent: a watchdog that cannot complete a pass is watching nothing.

    Examples:
        >>> compose_failing(site="home", consecutive=3, error="OSError: disk full").subject
        '[home] soundtouch-watchdog: 3 passes failed in a row'
    """
    latest = clean_field(" ".join(without_url_secrets(error).split()))
    lines = [
        f"The last {consecutive} passes failed; the latest with: {latest}",
        "It keeps trying; a message follows once a pass completes again.",
    ]
    note = WatchdogNote(lines=tuple(lines), trouble=True)
    parts = [f"{consecutive} passes failed in a row"]
    return _watchdog_message(site, parts=parts, note=note, switches={MessagePart.FAILING_PASSES}, urgent=True)


def compose_test_alert(*, site: str, host: str, notifier: str, at: int, tz: tzinfo | None) -> Message:
    """The message ``test-alert`` sends through one notifier: clearly a test, naming where it came from.

    Args:
        site: The site's name, shown in the subject.
        host: The name of the host the watchdog runs on.
        notifier: The notifier it is sent through.
        at: Epoch seconds it was composed.
        tz: The zone the time is shown in; ``None`` for the host's own.

    Returns:
        The message, urgent: it is sent the way an alert is, so it proves the alert's way to the
        owner (an ntfy priority that makes a phone sound), not a quieter one.

    Examples:
        >>> from datetime import timezone
        >>> compose_test_alert(site="home", host="h", notifier="email", at=0, tz=timezone.utc).subject
        '[home] soundtouch-watchdog: TEST message via email'
    """
    lines = [
        f"This is a test message from {TOOL} on {clean_field(host)} at {shown_at(at, tz)}, "
        f"sent through the {clean_field(notifier)} notifier.",
        "Nothing is wrong: it only shows that this notifier reaches you.",
    ]
    # A test goes through every notifier whatever its switches say, so it names no switch.
    note = WatchdogNote(lines=tuple(lines), trouble=False)
    return _watchdog_message(
        site, parts=[f"TEST message via {clean_field(notifier)}"], note=note, switches=set(), urgent=True
    )


def with_self_notes(message: Message | None, *, notes: SelfNotes, site: str, tz: tzinfo | None) -> Message | None:
    """The pass's message with what it owes about the watchdog itself put ahead of its digest.

    Args:
        message: The pass's digest; ``None`` when the pass had nothing of its own to say.
        notes: What is owed: a corrupt state file or database, the end of a reported failing streak.
        site: The site's name, shown in the subject of a message made of notes alone.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        ``message`` itself when nothing is owed, a message of the notes alone when the pass had
        none, else both in one message whose subject names the notes too.

    Examples:
        >>> with_self_notes(None, notes=SelfNotes(recovered=True), site="home", tz=None).body
        'Passes complete again.'
    """
    if notes.empty:
        return message
    lines: list[str] = []
    parts: list[str] = []
    switches: set[MessagePart] = set()
    _add_corrupt(notes, tz=tz, lines=lines, parts=parts, switches=switches)
    if notes.recovered:
        lines.append(_recovered_line(notes.failed_in_a_row))
        parts.append(_RECOVERED_SUBJECT)
        switches.add(MessagePart.PASSES_COMPLETE_AGAIN)
    urgent = notes.troubled
    note = WatchdogNote(lines=tuple(lines), trouble=urgent)
    noted = _watchdog_message(site, parts=parts, note=note, switches=switches, urgent=urgent)
    if message is None:
        return noted
    return noted.followed_by(message, subject="; ".join([message.subject, *parts]), urgent=urgent or message.urgent)


def _watchdog_message(
    site: str, *, parts: list[str], note: WatchdogNote, switches: set[MessagePart], urgent: bool
) -> Message:
    # One "Watchdog" note: the subject's words are its summary, its lines the text.
    subject = _subject(site, parts)
    document = Document(
        title=subject, summary=Summary(site=site, notes=tuple(parts)), blocks=(note,), parts=frozenset(switches)
    )
    return Message(subject=subject, body=render_text(document), urgent=urgent, document=document)


def _gap_line(start: Start, tz: tzinfo | None) -> str:
    now = shown_at(start.started_at, tz)
    if start.last_pass_at is not None and start.last_pass_at > start.started_at:
        later = shown_at(start.last_pass_at, tz)
        unknown = f"Started at {now}; how long it was not running is not known"
        return f"{unknown}: its last completed pass is dated later, {later}."
    if start.last_pass_at is not None:
        return f"Was not running from {shown_at(start.last_pass_at, tz)} (its last completed pass) to {now}."
    if start.corrupt is not None:
        return f"Started at {now}; how long it was not running is not known: its state file was corrupt."
    if not start.state_read:
        return f"Started at {now}; how long it was not running is not known: its state could not be read."
    return f"Started at {now} for the first time: no pass has completed before."


def _add_corrupt(
    notes: SelfNotes, *, tz: tzinfo | None, lines: list[str], parts: list[str], switches: set[MessagePart]
) -> None:
    # The state file first, then the database, then the settings: each in its own words, all under corrupt_state.
    if notes.corrupt is not None:
        lines.append(_corrupt_line(notes.corrupt, tz))
        parts.append(_CORRUPT_SUBJECT)
    if notes.db_corrupt is not None:
        lines.append(_db_corrupt_line(notes.db_corrupt, tz))
        parts.append(_DB_CORRUPT_SUBJECT)
    if notes.settings_corrupt is not None:
        lines.append(_settings_corrupt_line(notes.settings_corrupt, tz))
        parts.append(_SETTINGS_CORRUPT_SUBJECT)
    if notes.troubled:
        switches.add(MessagePart.CORRUPT_STATE)


def _db_corrupt_line(corrupt: CorruptReport, tz: tzinfo | None) -> str:
    return (
        f"The Wi-Fi sample database was corrupt and was moved aside to {clean_field(corrupt.moved_to)} at "
        f"{shown_at(corrupt.found_at, tz)}, with its -wal and -shm files; a new database was started, so the "
        "Wi-Fi samples taken before then are not in it."
    )


def _settings_corrupt_line(corrupt: CorruptReport, tz: tzinfo | None) -> str:
    return (
        f"The file with the settings changed at run time was corrupt and was moved aside to "
        f"{clean_field(corrupt.moved_to)} at {shown_at(corrupt.found_at, tz)}; for every setting "
        "not changed since then the configuration holds again, so make your changes once more."
    )


def _corrupt_line(corrupt: CorruptReport, tz: tzinfo | None) -> str:
    return (
        f"The state file was corrupt and was moved aside to {clean_field(corrupt.moved_to)} at "
        f"{shown_at(corrupt.found_at, tz)}; a fresh state was started, so every speaker's last-known-good is "
        "taken anew."
    )


def _recovered_line(failed_in_a_row: int) -> str:
    if failed_in_a_row > 0:
        return f"Passes complete again, after {failed_in_a_row} failed in a row."
    return "Passes complete again."


def _subject(site: str, parts: list[str]) -> str:
    return f"[{site}] {TOOL}: {'; '.join(parts)}"
