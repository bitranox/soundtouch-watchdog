"""Hold back what the hourly floor does not let through, and say so in the next message that goes out.

Every send of ``serve`` goes through :func:`gate` first, against one of each notifier's two floors
(:class:`Floors`): the start message against its start floor, every other message (a pass's
message, the failing-passes report) against its message floor. A message counts against its own
floor only, so a restart's start message never delays an alert, and a start loop is still held to
one start message an hour.

The daily Wi-Fi report passes a shut message floor: its own limit is the day the state keeps, one
report each day. So does the note that it could not be made, one for
each day's report. What else is due goes out with it, since a message goes out anyway, and that
message then restarts the floor as any other; the report alone does not, so an alert that falls
due in the hour after it is sent at once. What rode with a report that the notifier refused goes
past the floor the same way when it is sent alone in that pass (:attr:`FloorPolicy.past_floor`):
the owner is told as often as if the report had been taken.

A notifier whose own floor is shut is sent nothing of that kind: its
routed message is kept, so :func:`~..domain.routing.settle` knows the parts it carries are owed
rather than carried by nobody.

What a held message said survives in one of two ways. A pass's message is made of parts the state
keeps owing (alerts, recoveries, the summary, the notes, repair reports), so the next pass composes
whatever of it is still true and nothing more is kept: a recovery whose fault came back before it
went out is not told, as without the floor. A start message or a failing report owes nothing
afterwards, so :func:`floors_after` names it in its floor (``named=True``). Every message that goes
out names what both floors hold ahead of its own text, and is then the one that names them. A
notifier sent nothing else is sent a floor's note on its own once that floor opens, and the note
counts against that floor.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.floor import MessageFloor, with_held_note

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import tzinfo

    from ..domain.digest import Message
    from ..domain.routing import Routed

__all__ = ["FloorKind", "FloorPolicy", "Floors", "Gated", "floors_after", "gate"]


class FloorKind(StrEnum):
    """Which of a notifier's two floors a message counts against."""

    #: Every message but the start message; the Wi-Fi report sent alone moves neither floor.
    MESSAGE = "message"
    #: The start message, whatever it carries (the gap, a corrupt notice, or both).
    START = "start"

    @property
    def other(self) -> FloorKind:
        """The other floor."""
        return FloorKind.MESSAGE if self == FloorKind.START else FloorKind.START


@dataclass(frozen=True, slots=True, kw_only=True)
class Floors:
    """Each notifier's two floors, by notifier name; a notifier absent from one was never sent its kind.

    Attributes:
        messages: The floor of every message but the start message.
        starts: The floor of the start message.
    """

    messages: Mapping[str, MessageFloor]
    starts: Mapping[str, MessageFloor]

    def __post_init__(self) -> None:
        """Freeze both mappings, so the floors decided are the floors kept."""
        object.__setattr__(self, "messages", MappingProxyType(dict(self.messages)))
        object.__setattr__(self, "starts", MappingProxyType(dict(self.starts)))

    def of(self, kind: FloorKind) -> Mapping[str, MessageFloor]:
        """The floors of ``kind``.

        Examples:
            >>> Floors(messages={}, starts={"email": MessageFloor(last_sent_at=5)}).of(FloorKind.START)["email"]
            MessageFloor(last_sent_at=5, held_count=0, held=(), last_held_at=None)
        """
        return self.starts if kind == FloorKind.START else self.messages

    def with_kind(self, kind: FloorKind, floors: Mapping[str, MessageFloor]) -> Floors:
        """These floors with those of ``kind`` replaced by ``floors``."""
        if kind == FloorKind.START:
            return replace(self, starts=floors)
        return replace(self, messages=floors)


@dataclass(frozen=True, slots=True, kw_only=True)
class FloorPolicy:
    """How the floor is applied: its interval, and how its note names the site and its times.

    Attributes:
        interval_s: The least time between two messages of one kind to one notifier; 0 switches
            both floors off.
        site: The site's name, for the subject of a note sent on its own.
        tz: The zone the note's times are shown in; ``None`` for the host's own.
        past_floor: The messages go out whatever the floor: they rode with a Wi-Fi report that was
            refused. A note of what was held, with no message to ride, still waits for its floor.
    """

    interval_s: int
    site: str
    tz: tzinfo | None
    past_floor: bool = False


@dataclass(frozen=True, slots=True)
class Gated:
    """Each notifier's routed message after the floor, which of them it held back, and the notes sent alone.

    Attributes:
        routed: Every notifier's routed message: a held one as it was composed, a sent one with the
            note of what was held before it. The gate keeps its own read-only copy.
        held: The notifiers whose message is held back.
        kind: The floor the routed messages count against; a note sent alone counts against the other.
        notes: The note of what the OTHER floor held, sent alone to a notifier that is sent no
            message of this kind (held, or none due) once that floor opened. It carries no part.
    """

    routed: Mapping[str, Routed]
    held: frozenset[str]
    kind: FloorKind
    notes: Mapping[str, Message] = MappingProxyType({})

    def __post_init__(self) -> None:
        """Freeze the routed messages and the notes, so what was settled is what was gated."""
        object.__setattr__(self, "routed", MappingProxyType(dict(self.routed)))
        object.__setattr__(self, "notes", MappingProxyType(dict(self.notes)))

    @property
    def own(self) -> dict[str, Message]:
        """The message of this kind each notifier is sent now; a held notifier and one with nothing due are absent."""
        return {n: r.message for n, r in self.routed.items() if r.message is not None and n not in self.held}

    @property
    def messages(self) -> dict[str, Message]:
        """Everything each notifier is sent now: its message of this kind, else the other floor's note."""
        return {**self.notes, **self.own}

    def then(self, later: Gated) -> Gated:
        """This and what ``later`` sent of the same pass as one: a notifier sent something later counts by that."""
        again = {name: later.routed[name] for name in later.messages}
        return replace(self, routed={**self.routed, **again}, notes={**self.notes, **later.notes})


def gate(routed: Mapping[str, Routed], floors: Floors, *, kind: FloorKind, now: int, policy: FloorPolicy) -> Gated:
    """Apply each notifier's floor of ``kind`` at ``now`` to its routed message.

    A message that goes out names what both of the notifier's floors held. A notifier sent no
    message of ``kind`` is sent the other floor's note alone, once that floor is open and holds one.
    A message carrying the daily Wi-Fi report goes out whatever the floor.

    Args:
        routed: Each notifier's routed message; a ``None`` message has nothing due.
        floors: Each notifier's two floors.
        kind: The floor the routed messages count against.
        now: Epoch seconds the messages would go out.
        policy: The floors' interval and how a note is worded.

    Returns:
        The routed messages after the floor, the notifiers it held back, and the notes sent alone.

    Examples:
        >>> from soundtouch_watchdog.domain.digest import Message
        >>> from soundtouch_watchdog.domain.routing import Routed
        >>> policy = FloorPolicy(interval_s=3600, site="home", tz=None)
        >>> due = {"email": Routed(message=Message(subject="s", body="b", urgent=True))}
        >>> shut = Floors(messages={"email": MessageFloor(last_sent_at=100)}, starts={})
        >>> sorted(gate(due, shut, kind=FloorKind.MESSAGE, now=200, policy=policy).held)
        ['email']
        >>> gate(due, shut, kind=FloorKind.START, now=200, policy=policy).messages["email"].body
        'b'
    """
    gated: dict[str, Routed] = {}
    held: set[str] = set()
    notes: dict[str, Message] = {}
    for name, r in routed.items():
        own = floors.of(kind).get(name, MessageFloor())
        other = floors.of(kind.other).get(name, MessageFloor())
        let_past = r.wifi_report or (policy.past_floor and r.message is not None)
        may_go = let_past or own.is_open(now, interval_s=policy.interval_s)
        if may_go and (r.message is not None or own.held_count):
            gated[name] = replace(r, message=_noted(r.message, own.joined(other), policy=policy))
            continue
        gated[name] = r
        if r.message is not None:
            held.add(name)
        if other.held_count and other.is_open(now, interval_s=policy.interval_s):
            note = _noted(None, other.joined(own), policy=policy)
            if note is not None:
                notes[name] = note
    return Gated(routed=gated, held=frozenset(held), kind=kind, notes=notes)


def _noted(message: Message | None, floor: MessageFloor, *, policy: FloorPolicy) -> Message | None:
    return with_held_note(message, floor, site=policy.site, interval_s=policy.interval_s, tz=policy.tz)


def floors_after(floors: Floors, gated: Gated, *, taken: Collection[str], at: int, named: bool) -> Floors:
    """Each notifier's floors once ``gated`` was sent: a held message named, a taken one restarting its floor.

    A notifier that took a message restarts the floor that message counts against, and nothing is
    held on either floor any more: the message named it all. The Wi-Fi report sent alone counts
    against neither floor, so it only clears what they held. A notifier that was sent a message
    and did not take it keeps its floors as they were: nothing reached the owner, so the next
    message may go at once and still names what was held.

    Args:
        floors: Each notifier's floors before the send.
        gated: What the gate held back and what it let through, and the floor it counts against.
        taken: The notifiers that took what they were sent.
        at: Epoch seconds of the send.
        named: A held message is named in the next one: a start or a failing report, which
            nothing owes once held; a pass's message is not, its parts stay owed in the state.

    Returns:
        Every notifier's floors after it.

    Examples:
        >>> from soundtouch_watchdog.domain.digest import Message
        >>> from soundtouch_watchdog.domain.routing import Routed
        >>> start = Routed(message=Message(subject="started", body="b", urgent=False))
        >>> gated = Gated(routed={"email": start}, held=frozenset(), kind=FloorKind.START)
        >>> none = Floors(messages={}, starts={})
        >>> after = floors_after(none, gated, taken=["email"], at=9, named=True)
        >>> dict(after.starts), dict(after.messages)
        ({'email': MessageFloor(last_sent_at=9, held_count=0, held=(), last_held_at=None)}, {})
    """
    kind = gated.kind
    own = dict(floors.of(kind))
    other = dict(floors.of(kind.other))
    for name in taken:
        if name in gated.own and gated.routed[name].wifi_report_alone:
            _named(own, name=name)
            _named(other, name=name)
        elif name in gated.own:
            _restart(own, other, name=name, at=at)
        elif name in gated.notes:
            _restart(other, own, name=name, at=at)
    for name in sorted(gated.held) if named else ():
        message = gated.routed[name].message
        if message is not None:
            own[name] = own.get(name, MessageFloor()).holding(message.subject, at=at)
    return floors.with_kind(kind, own).with_kind(kind.other, other)


def _restart(counted: dict[str, MessageFloor], named: dict[str, MessageFloor], *, name: str, at: int) -> None:
    # The message counts against one floor, and named what the other held without restarting it.
    counted[name] = counted.get(name, MessageFloor()).sent(at=at)
    _named(named, name=name)


def _named(floors: dict[str, MessageFloor], *, name: str) -> None:
    if name in floors:
        floors[name] = floors[name].named()
