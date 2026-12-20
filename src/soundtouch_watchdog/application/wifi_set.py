"""The set of Wi-Fi speakers, as a regular pass reads it: one entry per speaker seen, then one write.

A pass sees a speaker the service's device list names, and one that answered. A speaker read at its
last-known address because the list no longer names it, and that did not answer there, is not seen
and gives no entry: the store retires a row no pass saw for over
:data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S` once
:data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_PASSES` passes in a row missed it, so a
speaker that left the site leaves the set after about that hour, or after those passes when they
last longer.

Each reading of a seen speaker is judged by its ``/networkInfo`` answer
(:func:`~soundtouch_watchdog.domain.wifi.judge_network`): ``WIFI`` with the interface the sampler
probes, ``WIRED``, or ``UNANSWERED`` when the speaker did not answer or its ``/networkInfo`` read
failed, which keeps the stored row as the last good read left it and only refreshes its name and
address (design 6, owner decision Q4). An answer that is neither is ``UNCLEAR``, which changes no
row but marks the speaker seen. A connected Wi-Fi interface whose name
:class:`~soundtouch_watchdog.domain.wifi.Interface` refuses is ``UNCLEAR`` too, noted
(:class:`RefusedInterface`) with the refused value's length, never the value: it would reach a root
shell on the speaker (plan decision D-4). A speaker listed at an address ssh cannot be given gives
no entry and is noted (:class:`UnusableAddress`).

The set is advisory to the sampler, so a refused write is a warning and the pass goes on. A
:class:`WifiSetRecorder` lives as long as ``serve`` and warns about each store fault at most once a
wall-clock hour, as the sampler warns about its own (design 12): a locked or full database meets
every pass, and a warning each time would bury the log. It warns about each note at most once per
speaker and local day, as the sampler warns about a changed host key: the same speaker meets every
pass, 144 a day at the default ``site_pass_s``.

Memory: one entry and at most one note per reading given, held for the one write; between passes
the hour of the last warning per store fault (at most one entry per fault) and the notes warned
about on the current local day (at most two per speaker seen that day, cleared when the day changes).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from ..domain.errors import WifiStoreError
from ..domain.shell import SpeakerAddress
from ..domain.wifi import HOUR_S, WifiSetEntry, excludes, judge_network

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from datetime import date, tzinfo

    from ..domain.readings import DeviceRef, SpeakerReading
    from ..domain.wifi import NetworkJudgement
    from .ports import WifiSetStore

__all__ = [
    "DailyCap",
    "HourlyCap",
    "JudgedSet",
    "RefusedInterface",
    "SetNote",
    "UnusableAddress",
    "WifiSetRecorder",
    "wifi_set_entries",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class UnusableAddress:
    """A seen speaker listed at an address ssh cannot be given (an IPv6 scope id, no IP address): no entry.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name.
    """

    device_id: str
    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RefusedInterface:
    """A seen speaker naming a connected Wi-Fi interface that is not ``wlan0`` to ``wlan9``: an ``UNCLEAR`` entry.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name.
        length: The refused name's length in characters; the name itself is never kept.
    """

    device_id: str
    name: str
    length: int


#: What judging the set notes about one speaker for the owner, apart from its entry.
type SetNote = UnusableAddress | RefusedInterface


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgedSet:
    """A pass's view of the Wi-Fi set, and what it notes about speakers it could not use.

    Attributes:
        entries: One entry per seen speaker that is not excluded and whose address ssh may be
            given, in the readings' order.
        notes: One note per speaker left out for its address or given an ``UNCLEAR`` entry for its
            interface's name, in the readings' order.
    """

    entries: tuple[WifiSetEntry, ...]
    notes: tuple[SetNote, ...]


def wifi_set_entries(
    readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str]
) -> JudgedSet:
    """Judge each reading of a seen speaker for the Wi-Fi set; logs nothing.

    Args:
        readings: The pass's speaker readings.
        listed: The device ids the service's device list named in this pass; a reading that did
            not answer gives an entry only when its speaker is among them.
        exclude: Speaker names and device ids never in the set; a reading matching either, exactly,
            gives no entry.

    Returns:
        The entries, keyed by the id, name and address each reading resolved to (the address in
        canonical form), and the notes about the speakers it could not use.
    """
    resolved = (reading.resolved() for reading in readings)
    kept = (reading for reading in resolved if _seen(reading, listed) and not _excluded(reading, exclude))
    entries: list[WifiSetEntry] = []
    notes: list[SetNote] = []
    for reading in kept:
        device = reading.device
        try:
            # Parsed once, here: the set and every rule on its addresses see one spelling per address.
            address = SpeakerAddress.canonical(device.ip)
        except ValueError:
            notes.append(UnusableAddress(device_id=device.device_id, name=device.name))
            continue
        # An unreachable reading says nothing about the link, whatever it carries: UNANSWERED keeps the row.
        judgement = judge_network(reading.network if reading.reachable else None)
        entries.append(_entry(device, address, judgement))
        if judgement.refused_name_length is not None:
            notes.append(
                RefusedInterface(device_id=device.device_id, name=device.name, length=judgement.refused_name_length)
            )
    return JudgedSet(entries=tuple(entries), notes=tuple(notes))


@dataclass(slots=True)
class DailyCap:
    """Lets one warning per key through per local day of ``tz``; only the current day's keys are kept.

    Examples:
        >>> from datetime import UTC
        >>> cap = DailyCap(UTC)
        >>> [cap.first_today("hostkey", ts) for ts in (0, 86_399, 86_400)]
        [True, False, True]
    """

    tz: tzinfo | None
    _day: date | None = field(default=None, init=False)
    _keys: set[str] = field(default_factory=set[str], init=False)

    def first_today(self, key: str, ts: int) -> bool:
        """Whether ``key`` was not yet let through on the local day of ``ts``; marks it so."""
        day = datetime.fromtimestamp(ts, self.tz).date()
        if self._day != day:
            # A new day warns afresh and frees the old day's keys.
            self._day = day
            self._keys.clear()
        if key in self._keys:
            return False
        self._keys.add(key)
        return True


@dataclass(slots=True)
class HourlyCap:
    """Lets one warning per key through per wall-clock hour.

    Examples:
        >>> cap = HourlyCap()
        >>> [cap.first_this_hour("busy", ts) for ts in (0, 3599, 3600)]
        [True, False, True]
    """

    _hours: dict[str, int] = field(default_factory=dict[str, int])

    def first_this_hour(self, key: str, ts: int) -> bool:
        """Whether ``key`` was not yet let through in the wall-clock hour of ``ts``; marks it so."""
        hour = ts // HOUR_S
        if self._hours.get(key) == hour:
            return False
        self._hours[key] = hour
        return True


class WifiSetRecorder:
    """Writes each regular pass's view of the Wi-Fi set to one store, for as long as ``serve`` runs."""

    def __init__(self, store: WifiSetStore, *, tz: tzinfo | None) -> None:
        """Keep the store and the zone whose local day a note is warned about once in; nothing warned yet."""
        self._store = store
        self._warned = HourlyCap()
        self._noted = DailyCap(tz)

    def record(
        self, readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str], read_at: int
    ) -> None:
        """Write the pass's view of the Wi-Fi set; a refused write is logged and swallowed.

        Each note is warned about at most once per speaker and local day; a refused write at most
        once a wall-clock hour per store fault.

        Args:
            readings: The pass's speaker readings.
            listed: The device ids the service's device list named in this pass.
            exclude: Speaker names and device ids never in the set.
            read_at: The pass's time, epoch seconds.
        """
        judged = wifi_set_entries(readings, listed=listed, exclude=exclude)
        for note in judged.notes:
            if self._noted.first_today(f"{type(note).__name__}:{note.device_id}", read_at):
                _warn(note)
        try:
            self._store.record_wifi_set(judged.entries, read_at=read_at)
        except WifiStoreError as exc:
            # The sampler keeps probing the set it has; the next pass writes it again.
            if self._warned.first_this_hour(exc.fault.value, read_at):
                logger.warning(
                    "Wi-Fi set not recorded (%s): %s; the sampler keeps the set it has (warned at most once an hour)",
                    exc.fault.value,
                    exc.detail,
                    extra={"wifi_store_fault": exc.fault.value},
                )


def _seen(reading: SpeakerReading, listed: Collection[str]) -> bool:
    return reading.reachable or reading.device.device_id in listed


def _excluded(reading: SpeakerReading, exclude: Collection[str]) -> bool:
    return excludes(exclude, device_id=reading.device.device_id, name=reading.device.name)


def _entry(device: DeviceRef, address: SpeakerAddress, judgement: NetworkJudgement) -> WifiSetEntry:
    return WifiSetEntry(
        device_id=device.device_id,
        name=device.name,
        address=address,
        state=judgement.state,
        interface=judgement.interface,
    )


def _warn(note: SetNote) -> None:
    match note:
        case UnusableAddress():
            # The address is not shown: the text after an IPv6 scope's '%' is free text from the service.
            logger.warning(
                "Wi-Fi set: %s (%s) is listed at an address ssh cannot be given (an IPv6 scope id, or no IP "
                "address); it is left out of the set (warned once a day per speaker)",
                note.name,
                note.device_id,
                extra={"device_id": note.device_id},
            )
        case RefusedInterface():
            logger.warning(
                "Wi-Fi set: %s (%s) names a connected Wi-Fi interface that is not wlan0 to wlan9 (%d characters); "
                "it is left out of the set (warned once a day per speaker)",
                note.name,
                note.device_id,
                note.length,
                extra={"device_id": note.device_id},
            )
