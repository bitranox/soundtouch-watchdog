"""Hold back what the hourly floor does not let through, and say so in the next message that goes out.

Every send of ``serve`` (the start message, a pass's message, the failing-passes report) goes
through :func:`gate` first. A notifier whose floor is shut (:meth:`.MessageFloor.is_open`) is sent
nothing: its routed message is kept, so :func:`~..domain.routing.settle` knows the parts it carries
are owed rather than carried by nobody.

What a held message said survives in one of two ways. A pass's message is made of parts the state
keeps owing (alerts, recoveries, the summary, the notes, repair reports), so the next pass composes
whatever of it is still true and nothing more is kept: a recovery whose fault came back before it
went out is not told, as without the floor. A start message or a failing report owes nothing
afterwards, so :func:`floors_after` names it in the notifier's floor (``named=True``), and the next
message that notifier is sent names it ahead of its own text, or goes out as that note alone once
the floor opens.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.floor import MessageFloor, with_held_note

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import tzinfo

    from ..domain.digest import Message
    from ..domain.routing import Routed

__all__ = ["FloorPolicy", "Gated", "floors_after", "gate"]


@dataclass(frozen=True, slots=True, kw_only=True)
class FloorPolicy:
    """How the floor is applied: its interval, and how its note names the site and its times.

    Attributes:
        interval_s: The least time between two messages to one notifier; 0 switches the floor off.
        site: The site's name, for the subject of a note sent on its own.
        tz: The zone the note's times are shown in; ``None`` for the host's own.
    """

    interval_s: int
    site: str
    tz: tzinfo | None


@dataclass(frozen=True, slots=True)
class Gated:
    """Each notifier's routed message after the floor, and which of them it held back.

    Attributes:
        routed: Every notifier's routed message: a held one as it was composed, a sent one with the
            note of what was held before it. The gate keeps its own read-only copy.
        held: The notifiers whose message is held back.
    """

    routed: Mapping[str, Routed]
    held: frozenset[str]

    def __post_init__(self) -> None:
        """Freeze the routed messages, so what was settled is what was gated."""
        object.__setattr__(self, "routed", MappingProxyType(dict(self.routed)))

    @property
    def messages(self) -> dict[str, Message]:
        """The message each notifier is sent now; a held notifier and one with nothing due are absent."""
        return {n: r.message for n, r in self.routed.items() if r.message is not None and n not in self.held}


def gate(routed: Mapping[str, Routed], floors: Mapping[str, MessageFloor], *, now: int, policy: FloorPolicy) -> Gated:
    """Apply each notifier's floor at ``now`` to its routed message.

    Args:
        routed: Each notifier's routed message; a ``None`` message has nothing due.
        floors: Each notifier's floor; a notifier absent from it was never sent anything.
        now: Epoch seconds the messages would go out.
        policy: The floor's interval and how its note is worded.

    Returns:
        The routed messages after the floor, and the notifiers it held back.

    Examples:
        >>> from soundtouch_watchdog.domain.digest import Message
        >>> from soundtouch_watchdog.domain.routing import Routed
        >>> policy = FloorPolicy(interval_s=3600, site="home", tz=None)
        >>> due = {"email": Routed(message=Message(subject="s", body="b", urgent=True))}
        >>> sorted(gate(due, {"email": MessageFloor(last_sent_at=100)}, now=200, policy=policy).held)
        ['email']
        >>> gate(due, {}, now=200, policy=policy).messages["email"].body
        'b'
    """
    gated: dict[str, Routed] = {}
    held: set[str] = set()
    for name, r in routed.items():
        floor = floors.get(name, MessageFloor())
        if not floor.is_open(now, interval_s=policy.interval_s):
            if r.message is not None:
                held.add(name)
            gated[name] = r
            continue
        noted = with_held_note(r.message, floor, site=policy.site, interval_s=policy.interval_s, tz=policy.tz)
        gated[name] = replace(r, message=noted)
    return Gated(routed=gated, held=frozenset(held))


def floors_after(
    floors: Mapping[str, MessageFloor], gated: Gated, *, taken: Collection[str], at: int, named: bool
) -> dict[str, MessageFloor]:
    """Each notifier's floor once ``gated`` was sent: a held message named, a taken one restarting it.

    A notifier that was sent its message and did not take it keeps its floor as it was: nothing
    reached the owner, so the next message may go at once and still names what was held.

    Args:
        floors: Each notifier's floor before the send.
        gated: What the gate held back and what it let through.
        taken: The notifiers that took their message.
        at: Epoch seconds of the send.
        named: A held message is named in the next one: a start or a failing report, which
            nothing owes once held; a pass's message is not, its parts stay owed in the state.

    Returns:
        Every notifier's floor after it.
    """
    after = dict(floors)
    for name in sorted(gated.held) if named else ():
        message = gated.routed[name].message
        if message is not None:
            after[name] = after.get(name, MessageFloor()).holding(message.subject, at=at)
    for name in taken:
        after[name] = after.get(name, MessageFloor()).sent(at=at)
    return after
