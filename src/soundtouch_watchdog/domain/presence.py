"""What the short repair's restore from peers remembers about each speaker between passes.

Pure. A both-sides loss (a button gone from the speaker and from its stored copy) is restored from
the other speakers only when, among the owner's conditions, the speaker held the button on the
last pass before the loss with the same set as its peers, and every peer answered on that pass and
on every pass since. Neither is in the last-known-good, which any alert freezes, so each speaker
keeps a :class:`Presence`: per button the last pass on which it held it and whether its set then
matched its peers', and the start of its unbroken run of answering passes.

A speaker "answers" when its presets are trusted (:func:`~.repair.presets_trusted`): it answered as
itself, its radio source is READY and it is not wedged. A wedged reading therefore never moves a
button's pass and breaks the run, since a wedged box's presets are not trusted. A gap between the
watchdog's own passes longer than twice the pass interval breaks every speaker's run: a pass nobody
ran saw nothing. Recheck passes count, since they read the site. What a speaker keeps is one pair
per button it ever held and one time, overwritten in place: nothing grows with the passes.

A host clock that stepped back behind any time a presence holds forgets every presence
(:func:`without_times_ahead`): the restore from peers reads the ORDER of those times (a peer's run
began no later than the last pass the speaker held the button), and times set back to the clock
would collapse that order, so a peer that missed a pass could read as having answered on every one.

What presence alone says of a restore from the peers (:func:`peer_restore`, per button, and
:func:`speaker_restore`, per speaker) is what the short repair refuses on and what ``self-check``
counts, so the two cannot differ: the peers' own entries and copies are read at the pass and are
not here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import auto
from types import MappingProxyType
from typing import TYPE_CHECKING

from .account_view import account_devices, account_readings
from .repair import presets_trusted
from .repair_types import HyphenatedEnum, StationKey

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .readings import SiteReading, SpeakerReading
    from .watch import WatchState

__all__ = [
    "PeerRestore",
    "Presence",
    "SlotHeld",
    "answered_since",
    "observed_presence",
    "peer_restore",
    "restore_by_speaker",
    "speaker_restore",
    "without_times_ahead",
]


@dataclass(frozen=True, slots=True)
class SlotHeld:
    """The last pass on which a speaker held one button.

    Attributes:
        at: Epoch seconds of that pass.
        matched: On that pass every other speaker of the account answered with the same station on
            every button as this one (empty matching empty).
    """

    at: int
    matched: bool


@dataclass(frozen=True, slots=True)
class Presence:
    """One speaker as the restore from peers knows it.

    Attributes:
        last_held: Per button, the last pass on which the speaker held it; a button it no longer
            holds keeps its last pass.
        answering_since: Epoch seconds of the first pass of the speaker's unbroken run of answering
            passes; ``None`` while the latest pass did not read it answering.
    """

    last_held: Mapping[int, SlotHeld]
    answering_since: int | None

    def __post_init__(self) -> None:
        """Keep a read-only copy, sorted, so equal records compare and save equal."""
        object.__setattr__(self, "last_held", MappingProxyType(dict(sorted(self.last_held.items()))))

    def ahead_of(self, now: int) -> bool:
        """Whether this record holds a time later than ``now``: the host clock stepped back since.

        Examples:
            >>> seen = Presence({3: SlotHeld(900, True)}, answering_since=600)
            >>> seen.ahead_of(900), seen.ahead_of(899), Presence({}, 900).ahead_of(899)
            (False, True, True)
        """
        times = (*(pair.at for pair in self.last_held.values()), self.answering_since or 0)
        return max(times) > now


def without_times_ahead(presences: Mapping[str, Presence], *, now: int) -> Mapping[str, Presence]:
    """``presences`` as they stand, or none at all when any of them holds a time later than ``now``.

    Set back to the clock, such times would collapse the order the restore from peers reads; a
    per-speaker rule would still let a run restarted on the very second a button was last held
    vouch for it. So every speaker starts again from this pass: a button lost before the step is
    never restored from the peers, which refuses it as never seen held.

    Examples:
        >>> kept = {"A": Presence({3: SlotHeld(600, True)}, 600)}
        >>> without_times_ahead(kept, now=600) == kept
        True
        >>> without_times_ahead({**kept, "B": Presence({}, 601)}, now=600)
        {}
    """
    if any(seen.ahead_of(now) for seen in presences.values()):
        return {}
    return presences


class PeerRestore(HyphenatedEnum):
    """What presence says of restoring a button from the peers: possible now, or the first condition it fails.

    The conditions in the order the short repair checks them (design 4.3 conditions 1 to 3, as far
    as presence holds them).
    """

    #: Presence allows it: held in a set matching the peers', every peer answered on every pass since.
    POSSIBLE = auto()
    #: The speaker has no other speaker on its account to restore from.
    NO_PEER = auto()
    #: No pass saw the speaker holding the button.
    NEVER_HELD = auto()
    #: The last pass that saw it holding the button saw a set unlike its peers'.
    SET_DIFFERED = auto()
    #: A peer did not answer on every pass since the button was last held.
    PEER_MISSED_PASS = auto()


#: A speaker's verdict is the furthest any of its buttons gets, furthest first.
_FURTHEST_FIRST = (
    PeerRestore.POSSIBLE,
    PeerRestore.PEER_MISSED_PASS,
    PeerRestore.SET_DIFFERED,
    PeerRestore.NEVER_HELD,
    PeerRestore.NO_PEER,
)


def answered_since(seen: Presence | None, held_at: int) -> bool:
    """Whether a peer answered on the pass at ``held_at`` and on every pass since.

    Examples:
        >>> answered_since(Presence({}, 600), 600), answered_since(Presence({}, 601), 600), answered_since(None, 600)
        (True, False, False)
    """
    return seen is not None and seen.answering_since is not None and seen.answering_since <= held_at


def peer_restore(seen: Presence | None, slot: int, peers: Sequence[Presence | None]) -> PeerRestore:
    """What presence says of restoring button ``slot`` of a speaker from its peers now.

    Args:
        seen: The speaker's presence; ``None`` when none is kept for it.
        slot: The button.
        peers: The presence of every other speaker of its account, ``None`` for one with none kept.

    Returns:
        ``POSSIBLE``, or the first condition that fails.

    Examples:
        >>> held = Presence({3: SlotHeld(600, matched=True)}, 300)
        >>> [peer_restore(held, 3, peers).value for peers in ((), (Presence({}, 300),), (Presence({}, 900),))]
        ['no-peer', 'possible', 'peer-missed-pass']
        >>> unmatched = Presence({3: SlotHeld(600, matched=False)}, 300)
        >>> peer_restore(held, 4, (held,)).value, peer_restore(unmatched, 3, (held,)).value
        ('never-held', 'set-differed')
    """
    if not peers:
        return PeerRestore.NO_PEER
    held = None if seen is None else seen.last_held.get(slot)
    if held is None:
        return PeerRestore.NEVER_HELD
    if not held.matched:
        return PeerRestore.SET_DIFFERED
    if not all(answered_since(peer, held.at) for peer in peers):
        return PeerRestore.PEER_MISSED_PASS
    return PeerRestore.POSSIBLE


def speaker_restore(seen: Presence | None, peers: Sequence[Presence | None]) -> PeerRestore:
    """The furthest any button the speaker was seen holding gets in :func:`peer_restore`.

    ``POSSIBLE`` when a button it holds now could, once lost from the speaker and its copy, be
    restored from its peers as presence stands.

    Examples:
        >>> held = Presence({3: SlotHeld(600, False), 4: SlotHeld(600, True)}, 300)
        >>> speaker_restore(held, (Presence({}, 300),)).value, speaker_restore(Presence({}, 300), (held,)).value
        ('possible', 'never-held')
    """
    if not peers:
        return PeerRestore.NO_PEER
    slots = () if seen is None else tuple(seen.last_held)
    verdicts = {peer_restore(seen, slot, peers) for slot in slots}
    return next((verdict for verdict in _FURTHEST_FIRST if verdict in verdicts), PeerRestore.NEVER_HELD)


def restore_by_speaker(presences: Mapping[str, Presence], accounts: Mapping[str, str]) -> dict[str, PeerRestore]:
    """:func:`speaker_restore` for every speaker ``presences`` or ``accounts`` names.

    Args:
        presences: Each speaker's presence, by device id.
        accounts: Each known speaker's account, by device id; an empty account shares with nobody.
            Its peers are the other speakers named with the same account.

    Returns:
        The verdicts, by device id.

    Examples:
        >>> seen = {"A": Presence({3: SlotHeld(600, True)}, 300), "B": Presence({3: SlotHeld(600, True)}, 300)}
        >>> {d: v.value for d, v in restore_by_speaker(seen, {"A": "x", "B": "x", "C": ""}).items()}
        {'A': 'possible', 'B': 'possible', 'C': 'no-peer'}
    """
    verdicts: dict[str, PeerRestore] = {}
    for device_id in sorted(set(presences) | set(accounts)):
        account = accounts.get(device_id, "")
        peers = tuple(
            presences.get(o) for o, a in sorted(accounts.items()) if account and a == account and o != device_id
        )
        verdicts[device_id] = speaker_restore(presences.get(device_id), peers)
    return verdicts


_NONE = Presence({}, None)

#: A speaker's stations, by button.
type _Stations = dict[int, StationKey]


def observed_presence(
    prior: Mapping[str, Presence], site: SiteReading, watch: WatchState, *, now: int, site_pass_s: int
) -> dict[str, Presence]:
    """Every speaker's presence after this pass.

    Kept for every speaker the pass read or a last-known-good names; any other is dropped. A
    speaker read answering keeps its run (or starts one now, after a pass gap or a pass that did
    not read it answering) and has every button it holds stamped with this pass, matched when
    every other speaker of its account (:func:`~.account_view.account_devices`) answered with the
    same station on every button. Any other speaker loses its run and keeps its buttons' passes.
    A ``prior`` holding a time later than ``now`` is forgotten first (:func:`without_times_ahead`).

    Args:
        prior: Each speaker's presence as the previous pass left it, by device id.
        site: What this pass read.
        watch: Every last-known-good, and when the previous pass ran (``last_pass_at``).
        now: Epoch seconds of this pass.
        site_pass_s: The pass interval; a gap above twice it breaks every speaker's run.

    Returns:
        The presences, by device id.
    """
    readings = account_readings(site)
    peers = _account_stations(site, watch, readings)
    gap = watch.last_pass_at is not None and now - watch.last_pass_at > 2 * site_pass_s
    known = without_times_ahead(prior, now=now)
    seen: dict[str, Presence] = {}
    for device_id in sorted(set(readings) | set(watch.baselines)):
        before = known.get(device_id, _NONE)
        reading = readings.get(device_id)
        if reading is None or not presets_trusted(reading.device, reading):
            seen[device_id] = Presence(before.last_held, None)
            continue
        since = now if gap or before.answering_since is None else before.answering_since
        stamp = SlotHeld(now, _matched(reading, peers))
        held = {**before.last_held, **{preset.slot: stamp for preset in reading.presets}}
        seen[device_id] = Presence(held, since)
    return seen


def _account_stations(
    site: SiteReading, watch: WatchState, readings: Mapping[str, SpeakerReading]
) -> dict[str, dict[str, _Stations | None]]:
    # Once per pass: every account a reading names, each of its speakers' stations by device id,
    # ``None`` for one not read with trusted presets. Built per speaker instead, every speaker
    # re-walked the site and re-read every peer: quadratic in the speakers of an account.
    accounts = {r.info.account for r in readings.values() if r.info is not None and r.info.account}
    return {account: _stations_of(account, site, watch, readings) for account in sorted(accounts)}


def _stations_of(
    account: str, site: SiteReading, watch: WatchState, readings: Mapping[str, SpeakerReading]
) -> dict[str, _Stations | None]:
    stations: dict[str, _Stations | None] = {}
    for device in account_devices(account, site, watch):
        peer = readings.get(device.device_id)
        stations[device.device_id] = _stations(peer) if peer is not None and presets_trusted(device, peer) else None
    return stations


def _matched(reading: SpeakerReading, peers: Mapping[str, Mapping[str, _Stations | None]]) -> bool:
    # Sharing is conditional on equal sets, so a button restored from the peers is one the speaker
    # held as part of the peers' set; a speaker without an account shares with nobody.
    info = reading.info
    if info is None or not info.account:
        return False
    own = _stations(reading)
    others = (s for d, s in peers[info.account].items() if d != reading.device.device_id)
    return all(s is not None and s == own for s in others)


def _stations(reading: SpeakerReading) -> _Stations:
    return {preset.slot: StationKey.of_preset(preset) for preset in reading.resolved().presets}
