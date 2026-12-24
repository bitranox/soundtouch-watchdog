"""At most one message an hour per notifier, however often something is due (owner rule 2026-12-04).

A fault that loops (a speaker that drops off and comes back every pass, passes that fail and
complete in turn, a service manager restarting serve every minute) must not turn into a message
every pass. Each notifier therefore keeps two :class:`MessageFloor` s: once it took a message, it is
sent nothing more of that kind until ``min_interval_s`` has passed. The start message has a floor of
its own, every other message shares the message floor, and a message moves only its own floor: a
restart's start message never delays an alert that falls due after it, and a serve restarted every
minute still sends at most one start message an hour. The message floor is a whole-source total, on
top of the per-key cooldown of the alert policy, which bounds each fault on its own but not their
sum. The daily Wi-Fi report has a limit of its own, one a day, and neither waits for the message
floor nor restarts it (:mod:`~..application.floor_gate`).

A message a floor holds back is not lost:

* what a pass's message carried stays owed in the state (an alert even once its fault cleared,
  :attr:`.KeyState.due_at`; a recovery, the summary, a note, a repair report), and the next message
  that notifier is sent carries whatever of it is still true;
* a start message or a failing report owes nothing once held, so its floor names it (its subject
  and time) and the notifier's next message, of either kind, names it ahead of its own text
  (:func:`with_held_note`, over both floors joined: :meth:`MessageFloor.joined`); when nothing
  else names it once its floor opens, that note goes out on its own and counts against that floor.

A floor is decided on the time a message would go out; a floor set by a clock that ran more than
one interval ahead is treated as open, as the cooldown treats such an alert, or a corrected clock
would hold every message until that moment came round.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .digest import TOOL, Message, clean_field, shown_at
from .mail_document import Document, HeldNote, Summary
from .mail_text import render_text

if TYPE_CHECKING:
    from datetime import tzinfo

__all__ = ["HELD_SHOWN", "HeldMessage", "MessageFloor", "with_held_note"]

#: Held messages a floor names one by one; the count covers the rest, so the note stays short.
HELD_SHOWN = 10


@dataclass(frozen=True, slots=True)
class HeldMessage:
    """One message the floor held back.

    Attributes:
        at: Epoch seconds it would have gone out.
        subject: Its subject, as composed then.
    """

    at: int
    subject: str


@dataclass(frozen=True, slots=True)
class MessageFloor:
    """One notifier's floor: when it last took a message, and what was held back since.

    Attributes:
        last_sent_at: Epoch seconds the notifier last took a message; ``None`` before the first.
        held_count: Messages held back since then.
        held: The first :data:`HELD_SHOWN` of them, oldest first.
        last_held_at: Epoch seconds the latest one was held back; ``None`` when none was.

    Raises:
        ValueError: The count is negative, or does not cover the messages it names.
    """

    last_sent_at: int | None = None
    held_count: int = 0
    held: tuple[HeldMessage, ...] = ()
    last_held_at: int | None = None

    def __post_init__(self) -> None:
        """Refuse a floor whose count cannot be the number of messages it holds."""
        if self.held_count < len(self.held) or len(self.held) > HELD_SHOWN:
            raise ValueError(f"a floor holding {len(self.held)} named message(s) cannot count {self.held_count}")
        if (self.held_count == 0) != (self.last_held_at is None):
            raise ValueError("last_held_at is set exactly while messages are held")

    def is_open(self, now: int, *, interval_s: int) -> bool:
        """The notifier may be sent a message at ``now``.

        Args:
            now: Epoch seconds the message would go out.
            interval_s: The least time between two messages; 0 switches the floor off.

        Examples:
            >>> floor = MessageFloor(last_sent_at=1000)
            >>> floor.is_open(1000 + 3599, interval_s=3600), floor.is_open(1000 + 3600, interval_s=3600)
            (False, True)
            >>> floor.is_open(1000 - 3601, interval_s=3600)  # sent by a clock that ran ahead
            True
        """
        last = self.last_sent_at
        if last is None:
            return True
        return now - last >= interval_s or last - now > interval_s

    def holding(self, subject: str, *, at: int) -> MessageFloor:
        """This floor with one more message held back.

        Examples:
            >>> MessageFloor(last_sent_at=0).holding("started", at=60).held_count
            1
        """
        named = self.held if len(self.held) >= HELD_SHOWN else (*self.held, HeldMessage(at=at, subject=subject))
        return replace(self, held_count=self.held_count + 1, held=named, last_held_at=at)

    def sent(self, *, at: int) -> MessageFloor:
        """The notifier took a message at ``at``: the floor starts again and nothing is held.

        Examples:
            >>> MessageFloor(last_sent_at=0).holding("started", at=60).sent(at=3600)
            MessageFloor(last_sent_at=3600, held_count=0, held=(), last_held_at=None)
        """
        return MessageFloor(last_sent_at=at)

    def named(self) -> MessageFloor:
        """The notifier took a message of the other floor that named what this one held: nothing is held.

        The floor does not start again: that message counted against the other floor.

        Examples:
            >>> MessageFloor(last_sent_at=0).holding("started", at=60).named()
            MessageFloor(last_sent_at=0, held_count=0, held=(), last_held_at=None)
        """
        return MessageFloor(last_sent_at=self.last_sent_at)

    def joined(self, other: MessageFloor) -> MessageFloor:
        """This floor holding what ``other`` holds too, oldest first: what one note names of both.

        Each floor names its oldest held messages, so the oldest :data:`HELD_SHOWN` of the two
        named lists are the oldest of all; the count covers the rest.

        Examples:
            >>> starts = MessageFloor(last_sent_at=0).holding("started", at=600)
            >>> reports = MessageFloor(last_sent_at=0).holding("3 passes failed", at=300)
            >>> both = starts.joined(reports)
            >>> both.held_count, [h.subject for h in both.held], both.last_held_at
            (2, ['3 passes failed', 'started'], 600)
        """
        if other.held_count == 0:
            return self
        if self.held_count == 0:
            return replace(other, last_sent_at=self.last_sent_at)
        oldest = sorted((*self.held, *other.held), key=lambda h: h.at)[:HELD_SHOWN]
        last = max(at for at in (self.last_held_at, other.last_held_at) if at is not None)
        return replace(self, held_count=self.held_count + other.held_count, held=tuple(oldest), last_held_at=last)


def with_held_note(
    message: Message | None, floor: MessageFloor, *, site: str, interval_s: int, tz: tzinfo | None
) -> Message | None:
    """``message`` with the messages ``floor`` held back named ahead of it.

    Args:
        message: What the notifier is sent now; ``None`` when nothing else is due.
        floor: The notifier's floor, before this message.
        site: The site's name, shown in the subject of a note sent on its own.
        interval_s: The least time between two messages, named in the note.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        ``message`` itself when nothing was held back, the note alone when ``message`` is ``None``,
        else both in one message whose subject counts the held ones too. The note is a
        :class:`~.mail_document.HeldNote` block ahead of the message's own blocks, so the HTML
        part tells it too; a message with no document gets the note as text alone.

    Examples:
        >>> from datetime import timezone
        >>> floor = MessageFloor(last_sent_at=0).holding("[home] soundtouch-watchdog: started", at=600)
        >>> note = with_held_note(None, floor, site="home", interval_s=3600, tz=timezone.utc)
        >>> note.subject
        '[home] soundtouch-watchdog: 1 message held back'
        >>> print(note.body)
        Held back by the limit of one message every 60 min: 1 message, 1970-01-01 00:10 UTC.
          1970-01-01 00:10 UTC  started
        None of it is still open.
    """
    if floor.held_count == 0:
        return message
    counted = f"{floor.held_count} message{'' if floor.held_count == 1 else 's'} held back"
    lines = _note_lines(floor, site=site, interval_s=interval_s, tz=tz, alone=message is None)
    note = HeldNote(tuple(lines))
    noted = Summary(site=site, notes=(counted,))
    if message is None:
        alone = Document(title=f"[{site}] {TOOL}: {counted}", summary=noted, blocks=(note,))
        return Message(subject=alone.title, body=render_text(alone), urgent=False, document=alone)
    subject = f"{message.subject}; {counted}"
    if message.document is None:
        return Message(subject=subject, body="\n".join([*lines, "", message.body]), urgent=message.urgent)
    # The note comes first, as in the text; its count comes last, as in the subject.
    document = Document(
        title=subject,
        summary=message.document.summary.plus(noted),
        blocks=(note, *message.document.blocks),
        parts=message.document.parts,
    )
    return Message(subject=subject, body=render_text(document), urgent=message.urgent, document=document)


def _note_lines(floor: MessageFloor, *, site: str, interval_s: int, tz: tzinfo | None, alone: bool) -> list[str]:
    last = floor.last_held_at
    if last is None:
        return []
    first = floor.held[0].at if floor.held else last
    span = shown_at(first, tz) if first == last else f"{shown_at(first, tz)} to {shown_at(last, tz)}"
    count = floor.held_count
    lines = [
        f"Held back by the limit of one message every {_minutes(interval_s)}: "
        f"{count} message{'' if count == 1 else 's'}, {span}."
    ]
    prefix = f"[{site}] {TOOL}: "
    lines += [f"  {shown_at(h.at, tz)}  {clean_field(h.subject.removeprefix(prefix))}" for h in floor.held]
    if count > len(floor.held):
        lines.append(f"  and {count - len(floor.held)} more")
    # A note sent on its own goes out only when nothing this notifier carries is due any more.
    lines.append("None of it is still open." if alone else "What of it is still open is in this message.")
    return lines


def _minutes(seconds: int) -> str:
    return f"{seconds // 60} min" if seconds % 60 == 0 else f"{seconds} s"
