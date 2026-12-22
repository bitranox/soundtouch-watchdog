"""How long a stored time has held something when the host's clock was wrong in between.

Pure. What a repair leaves behind (its record, the account as last seen whole) holds something back
for a while from a stored wall time. The host's clock can be wrong for a while, in either direction,
so such a time can lie after the host's time: the clock ran ahead when it was taken and was corrected
since, or it is behind just now. One reading cannot tell which. Moved back to the host's time it would
end the wait early once a clock that was behind is right again; waited for, it would hold for as long
as the clock had been ahead. So the time is kept, and an :class:`AheadNote` beside it says what the
wait is counted from.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["AheadNote", "NotedTime", "ahead_note", "counted_from", "note_needed", "said_since", "said_when"]


@dataclass(frozen=True, slots=True)
class AheadNote:
    """That a stored time lay after this host's clock, and what is known of the time since.

    The two moments are stored together, in every save: a pass that is killed after its first save
    leaves a pair that still belongs together.

    Attributes:
        since: The time the hold is counted from.
        seen_at: The time of the last pass that looked while the stored time lay ahead, or of the
            one that saw the clock reach it.
    """

    since: int
    seen_at: int


def ahead_note(own: int, note: AheadNote | None, *, now: int) -> AheadNote | None:
    """The note that holds at ``now`` beside the stored time ``own``.

    While ``own`` lies ahead, the hold is counted from the first pass that saw it so (a clock that
    falls back further moves this along). When the clock has reached ``own``, the note moves to
    ``now`` less the time that had passed between its two moments. A clock that was behind and is
    right again gives ``own`` exactly; one that walked there gives the first pass that saw it ahead,
    later by the gap between two passes at most. The note stays, so that ``own`` starts no second
    hold; the caller drops it once neither time can hold any more.

    Args:
        own: The stored time, as it was taken.
        note: The note the last pass left; ``None`` when there is none.
        now: Epoch seconds of this pass.

    Returns:
        The note to store, ``None`` while ``own`` never lay ahead.

    Examples:
        >>> first = ahead_note(900, None, now=600)
        >>> first
        AheadNote(since=600, seen_at=600)
        >>> ahead_note(900, first, now=1000)
        AheadNote(since=900, seen_at=1000)
        >>> ahead_note(900, None, now=900) is None
        True
    """
    if own > now:
        return AheadNote(since=now if note is None else min(note.since, now), seen_at=now)
    if note is None or note.seen_at >= own:
        return note
    # Reached since the last look: at least the time between the note's two moments has passed.
    return AheadNote(since=min(own, now - (note.seen_at - note.since)), seen_at=now)


def counted_from(own: int, note: AheadNote | None) -> int:
    """The time a hold that began at ``own`` is counted from: the note's while there is one.

    Examples:
        >>> counted_from(900, None), counted_from(900, AheadNote(600, 660))
        (900, 600)
    """
    return own if note is None else note.since


@dataclass(frozen=True, slots=True)
class NotedTime:
    """A stored time and the note of its own, as one value.

    The two are never apart, so what was noted of one time can never age another that was taken
    since: a new time is a new value, and holds no note.

    Attributes:
        own: The stored time, as it was taken.
        ahead: What the passes noted that saw it lie ahead; ``None`` while it does not.
    """

    own: int
    ahead: AheadNote | None = None

    @property
    def counts_from(self) -> int:
        """The time a wait that began at ``own`` is counted from."""
        return counted_from(self.own, self.ahead)

    def noted(self, *, now: int) -> NotedTime:
        """The time with the note that holds at ``now`` (:func:`ahead_note`).

        One the clock has reached becomes the time its wait is counted from, and needs no note any
        more; unlike a repair's time, it names nothing that a later pass looks up by it.

        Args:
            now: Epoch seconds of this pass.

        Returns:
            The time to store; noted twice at one ``now``, it stays as it is.

        Examples:
            >>> behind = NotedTime(900).noted(now=600)
            >>> behind.own, behind.counts_from
            (900, 600)
            >>> behind.noted(now=1000)
            NotedTime(own=900, ahead=None)
        """
        note = ahead_note(self.own, self.ahead, now=now)
        return NotedTime(self.own, note) if self.own > now else NotedTime(counted_from(self.own, note))

    def later(self, other: NotedTime) -> NotedTime:
        """The one of the two whose wait is counted from later; this one when both count from one time.

        Examples:
            >>> NotedTime(900, AheadNote(since=600, seen_at=700)).later(NotedTime(650))
            NotedTime(own=650, ahead=None)
        """
        return other if other.counts_from > self.counts_from else self


def note_needed(own: int, note: AheadNote | None, *, now: int, window_s: int) -> AheadNote | None:
    """``note``, or ``None`` once ``own`` is ``window_s`` old: neither time can hold any more.

    Args:
        own: The stored time.
        note: The note that holds at ``now``.
        now: Epoch seconds of this pass.
        window_s: The longest hold counted from the time.

    Returns:
        The note to store.

    Examples:
        >>> note = AheadNote(since=600, seen_at=900)
        >>> note_needed(900, note, now=1499, window_s=600) == note, note_needed(900, note, now=1500, window_s=600)
        (True, None)
    """
    return None if own + window_s <= now else note


def said_when(at: int, *, now: int) -> str:
    """How long ago ``at`` was, for a log line; one after ``now`` is said as what it is, never as a negative age.

    Examples:
        >>> said_when(60, now=90)
        '30 s ago'
        >>> said_when(90, now=60)
        "dated 30 s after this host's time (its clock was ahead or is behind)"
    """
    if at > now:
        return f"dated {at - now} s after this host's time (its clock was ahead or is behind)"
    return f"{now - at} s ago"


def said_since(at: int, *, now: int) -> str:
    """:func:`said_when` with its verb, to follow the name of what happened at ``at``.

    Examples:
        >>> said_since(60, now=90)
        'was 30 s ago'
        >>> said_since(90, now=60)
        "is dated 30 s after this host's time (its clock was ahead or is behind)"
    """
    return f"{'is' if at > now else 'was'} {said_when(at, now=now)}"
