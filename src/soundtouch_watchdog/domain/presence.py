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
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from .account_view import account_devices, account_readings
from .repair import presets_trusted
from .repair_types import StationKey

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .readings import SiteReading, SpeakerReading
    from .watch import WatchState

__all__ = ["Presence", "SlotHeld", "observed_presence"]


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

    def at_most(self, now: int) -> Presence:
        """This record with every time later than ``now`` set to ``now`` (the host clock stepped back).

        Examples:
            >>> Presence({3: SlotHeld(900, True)}, answering_since=900).at_most(600)
            Presence(last_held=mappingproxy({3: SlotHeld(at=600, matched=True)}), answering_since=600)
        """
        held = {slot: replace(pair, at=min(pair.at, now)) for slot, pair in self.last_held.items()}
        since = None if self.answering_since is None else min(self.answering_since, now)
        return Presence(held, since)


_NONE = Presence({}, None)


def observed_presence(
    prior: Mapping[str, Presence], site: SiteReading, watch: WatchState, *, now: int, site_pass_s: int
) -> dict[str, Presence]:
    """Every speaker's presence after this pass.

    Kept for every speaker the pass read or a last-known-good names; any other is dropped. A
    speaker read answering keeps its run (or starts one now, after a pass gap or a pass that did
    not read it answering) and has every button it holds stamped with this pass, matched when
    every other speaker of its account (:func:`~.account_view.account_devices`) answered with the
    same station on every button. Any other speaker loses its run and keeps its buttons' passes.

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
    gap = watch.last_pass_at is not None and now - watch.last_pass_at > 2 * site_pass_s
    seen: dict[str, Presence] = {}
    for device_id in sorted(set(readings) | set(watch.baselines)):
        before = prior.get(device_id, _NONE).at_most(now)
        reading = readings.get(device_id)
        if reading is None or not presets_trusted(reading.device, reading):
            seen[device_id] = Presence(before.last_held, None)
            continue
        since = now if gap or before.answering_since is None else before.answering_since
        stamp = SlotHeld(now, _matched(reading, site, watch, readings))
        held = {**before.last_held, **{preset.slot: stamp for preset in reading.presets}}
        seen[device_id] = Presence(held, since)
    return seen


def _matched(
    reading: SpeakerReading, site: SiteReading, watch: WatchState, readings: Mapping[str, SpeakerReading]
) -> bool:
    # Sharing is conditional on equal sets, so a button restored from the peers is one the speaker
    # held as part of the peers' set; a speaker without an account shares with nobody.
    info = reading.info
    if info is None or not info.account:
        return False
    own = _stations(reading)
    for device in account_devices(info.account, site, watch):
        if device.device_id == reading.device.device_id:
            continue
        peer = readings.get(device.device_id)
        if peer is None or not presets_trusted(device, peer) or _stations(peer) != own:
            return False
    return True


def _stations(reading: SpeakerReading) -> dict[int, StationKey]:
    return {preset.slot: StationKey.of_preset(preset) for preset in reading.resolved().presets}
