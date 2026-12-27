"""Read a whole site: the service, then every speaker, then (optionally) every station."""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from itertools import chain
from typing import TYPE_CHECKING, Protocol

from ..domain.errors import ServiceUnavailableError
from ..domain.readings import (
    DeviceRef,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerReading,
    StationHolder,
    StationReading,
)
from ..domain.text import exception_text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .ports import Clock, ServiceReader, SpeakerReader, StreamProber

__all__ = [
    "SERVICE_CALLS_BEFORE_SPEAKERS",
    "SERVICE_CALLS_PER_ADDRESS",
    "ReadProgress",
    "SiteAccess",
    "by_address",
    "read_address",
    "read_site",
    "speaker_waves",
    "waves",
]

#: The service calls a read makes before any speaker: liveness, devices, version and registry.
#: The pass deadline is sized from this count (a test pins it to what :func:`read_site` calls).
SERVICE_CALLS_BEFORE_SPEAKERS = 4
#: The service calls each address adds to its speaker read: its stored presets.
SERVICE_CALLS_PER_ADDRESS = 1


class ReadProgress(Protocol):
    """Told how many waves of parallel reads a site takes, before they start.

    The serve loop's pass guard listens, so the pass deadline grows with the site.
    """

    def speakers_planned(self, waves: int) -> None:
        """The speakers are read in ``waves`` waves of at most ``max_parallel`` addresses."""
        ...

    def streams_planned(self, waves: int) -> None:
        """The streams are probed in ``waves`` waves of at most ``max_parallel`` streams."""
        ...


@dataclass(frozen=True, slots=True)
class SiteAccess:
    """The open connections of one pass."""

    service: ServiceReader
    speakers: SpeakerReader
    prober: StreamProber
    clock: Clock


def read_site(
    access: SiteAccess,
    *,
    max_parallel: int,
    probe_stations: bool,
    fallback_devices: Sequence[DeviceRef] = (),
    progress: ReadProgress | None = None,
) -> SiteReading:
    """Read everything one pass needs.

    Speakers are read in parallel, at most ``max_parallel`` at once, each with its own requests in
    sequence. The service's stored rows are asked for only for a speaker that answered, and only
    while the service is up.

    A speaker in ``fallback_devices`` that the device list does not name (every one, when the list
    could not be read) is read at the address given there, through the same reader and so within
    the same per-speaker deadline (plan decision 1). Each address is read once, however many
    speakers are expected there: every reading is then keyed by the id the box gives for itself
    (:meth:`~soundtouch_watchdog.domain.readings.SpeakerReading.resolved`), so a speaker whose
    address another box answers at did not answer, with nothing of that box kept (decision 15).
    A speaker the list names only by its address and that answers as a fallback speaker is read
    once, under the list's entry. When nobody answers at such an address, it is the one fallback
    speaker last known there, so one silent speaker is not two faults.

    Args:
        access: Open connections for this pass.
        max_parallel: Most speakers (or streams) read at once.
        probe_stations: Also probe every distinct preset stream.
        fallback_devices: Every speaker with a last-known-good, at the address it last answered on.
        progress: Told the waves of speaker reads and of stream probes before each starts.

    Returns:
        The site reading: the listed speakers in list order, then the ones read from their
        last-known-good, named in ``read_at_last_known_address``.
    """
    service, devices, unreadable = _read_service(access.service)
    up = service.status is ServiceStatus.UP
    fallbacks = _not_listed(fallback_devices, listed=devices)
    addresses = by_address((*devices, *fallbacks))

    def read_one(refs: tuple[DeviceRef, ...]) -> tuple[SpeakerReading, ...]:
        return read_address(access, refs, service_up=up)

    workers = _parallel(len(addresses), max_parallel=max_parallel)
    if progress is not None:
        progress.speakers_planned(waves(len(addresses), max_parallel=max_parallel))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        read = dict(
            zip(chain.from_iterable(addresses), chain.from_iterable(pool.map(read_one, addresses)), strict=True)
        )
    listed = _recognised(tuple(read[each] for each in devices), last_known=tuple(read[each] for each in fallbacks))
    identified = {reading.device.device_id for reading in listed}
    kept = tuple(ref for ref in fallbacks if read[ref].device.device_id not in identified)
    speakers = (*listed, *(read[ref] for ref in kept))
    stations = (
        _probe_stations(access.prober, speakers, workers=max_parallel, progress=progress) if probe_stations else ()
    )
    return SiteReading(
        service=service,
        speakers=speakers,
        stations=stations,
        unreadable_device_entries=unreadable,
        listed=devices,
        read_at_last_known_address=tuple(ref.device_id for ref in kept),
    )


def _recognised(
    listed: tuple[SpeakerReading, ...], *, last_known: tuple[SpeakerReading, ...]
) -> tuple[SpeakerReading, ...]:
    """``listed``, a reading still named by its address taken as the one speaker last known at it."""
    named = {reading.device.device_id for reading in listed}
    there: dict[str, list[SpeakerReading]] = {}
    for reading in last_known:
        if reading.device.device_id not in named:
            there.setdefault(reading.device.ip, []).append(reading)

    def recognised(reading: SpeakerReading) -> SpeakerReading:
        # Two speakers last known at one address leave open which of them the entry means.
        known = there.get(reading.device.ip, [])
        return known[0] if reading.device.device_id == reading.device.ip and len(known) == 1 else reading

    return tuple(recognised(reading) for reading in listed)


def waves(count: int, *, max_parallel: int) -> int:
    """How many waves ``count`` parallel reads take, at most ``max_parallel`` at once.

    What :func:`read_site` tells its progress, for speaker addresses and for streams alike.

    Examples:
        >>> waves(17, max_parallel=8)
        3
        >>> waves(0, max_parallel=8)
        0
    """
    return math.ceil(count / _parallel(count, max_parallel=max_parallel))


def speaker_waves(devices: Sequence[DeviceRef], *, max_parallel: int) -> int:
    """The waves of speaker reads :func:`read_site` plans for ``devices``: one read per address.

    Examples:
        >>> two_at_one_address = [DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1"),
        ...                       DeviceRef("192.0.2.11", "F0F000000002", "Speaker 2")]
        >>> speaker_waves(two_at_one_address, max_parallel=1)
        1
    """
    return waves(len(by_address(tuple(devices))), max_parallel=max_parallel)


def _parallel(count: int, *, max_parallel: int) -> int:
    # At least one worker, and never more than there are reads.
    return max(1, min(max_parallel, count or 1))


def _read_service(service: ServiceReader) -> tuple[ServiceReading, tuple[DeviceRef, ...], tuple[str, ...]]:
    try:
        service.liveness()
        listing = service.devices()
    except ServiceUnavailableError as exc:
        return ServiceReading(ServiceStatus.DOWN, error=exception_text(exc), url=service.base_url), (), ()
    # An unreadable registry does not fail the pass: the reading keeps why, and classify judges
    # an answering service whose registry cannot be read as registry-unreadable.
    try:
        registry, registry_error = service.registry(), ""
    except ServiceUnavailableError as exc:
        registry, registry_error = None, exception_text(exc) or type(exc).__name__
    reading = ServiceReading(
        ServiceStatus.UP,
        version=service.version(),
        url=service.base_url,
        registry=registry,
        registry_error=registry_error,
    )
    return reading, listing.devices, listing.unreadable


def _not_listed(fallback_devices: Sequence[DeviceRef], *, listed: tuple[DeviceRef, ...]) -> tuple[DeviceRef, ...]:
    # One reading per speaker: the list's entry wins, and a speaker given twice is read once.
    seen = {device.device_id for device in listed}
    kept: list[DeviceRef] = []
    for device in fallback_devices:
        if device.device_id not in seen:
            seen.add(device.device_id)
            kept.append(device)
    return tuple(kept)


def by_address(refs: tuple[DeviceRef, ...]) -> list[tuple[DeviceRef, ...]]:
    """``refs`` grouped by address, each group in the order given: one read of the box serves a group.

    Examples:
        >>> one = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
        >>> two = DeviceRef("192.0.2.11", "F0F000000002", "Speaker 2")
        >>> [[ref.device_id for ref in group] for group in by_address((one, two))]
        [['F0F000000001', 'F0F000000002']]
    """
    grouped: dict[str, list[DeviceRef]] = {}
    for ref in refs:
        grouped.setdefault(ref.ip, []).append(ref)
    return [tuple(group) for group in grouped.values()]


def read_address(access: SiteAccess, refs: tuple[DeviceRef, ...], *, service_up: bool) -> tuple[SpeakerReading, ...]:
    """Read the box at ``refs[0]``'s address once, as each speaker in ``refs``, with the service's copy for it.

    The service's copy is asked for only while ``service_up`` and the box answered; one it cannot
    give reads as ``None``.

    Args:
        access: The site's readers.
        refs: The speakers expected at one address, the one read first.
        service_up: The service answered this pass.

    Returns:
        One reading per speaker in ``refs``, keyed by the id the box gave for itself.
    """
    # One read of the box at this address, then keyed by the id the box gives for itself before
    # anything else sees it, so the table, the JSON, the station holders and the findings all name
    # one speaker the same way; a speaker expected here that the box contradicts did not answer.
    raw = access.speakers.read(refs[0])
    readings = tuple(replace(raw, device=ref).resolved() for ref in refs)
    if not (service_up and any(reading.reachable for reading in readings)):
        return readings
    try:
        rows = access.service.stored_rows(refs[0].ip)
    except ServiceUnavailableError:
        rows = None
    return tuple(replace(reading, stored_rows=rows) if reading.reachable else reading for reading in readings)


def _probe_stations(
    prober: StreamProber, speakers: tuple[SpeakerReading, ...], *, workers: int, progress: ReadProgress | None
) -> tuple[StationReading, ...]:
    holders: dict[str, list[StationHolder]] = {}
    for reading in speakers:
        for preset in reading.presets:
            if preset.stream:
                holders.setdefault(preset.stream, []).append(
                    StationHolder(reading.device.name, preset.slot, preset.name)
                )
    streams = sorted(holders)
    parallel = _parallel(len(streams), max_parallel=workers)
    if progress is not None:
        progress.streams_planned(waves(len(streams), max_parallel=workers))
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        probes = list(pool.map(prober.probe, streams))
    return tuple(
        StationReading(stream, probe, tuple(holders[stream])) for stream, probe in zip(streams, probes, strict=True)
    )
