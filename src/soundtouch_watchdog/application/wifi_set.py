"""The set of Wi-Fi speakers, as a regular pass reads it: one entry per speaker seen, then one write.

A pass sees a speaker the service's device list names, and one that answered. A speaker read at its
last-known address because the list no longer names it, and that did not answer there, is not seen
and gives no entry: the store retires a row no pass saw for
:data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S`, so a speaker that left the site leaves
the set within that hour.

Each reading of a seen speaker is judged by its ``/networkInfo`` answer
(:func:`~soundtouch_watchdog.domain.wifi.judge_network`): ``WIFI`` with the interface the sampler
probes, ``WIRED``, or ``UNANSWERED`` when the speaker did not answer or its ``/networkInfo`` read
failed, which keeps the stored row as the last good read left it and only refreshes its name and
address (design 6, owner decision Q4). An answer that is neither is ``UNCLEAR``, which changes no
row but marks the speaker seen. A connected Wi-Fi interface whose name
:class:`~soundtouch_watchdog.domain.wifi.Interface` refuses is ``UNCLEAR`` too, with one warning
naming the speaker and the refused value's length, never the value: it would reach a root shell on
the speaker (plan decision D-4).

The set is advisory to the sampler, so a refused write is a warning and the pass goes on. A
:class:`WifiSetRecorder` lives as long as ``serve`` and warns about each store fault at most once a
wall-clock hour, as the sampler warns about its own (design 12): a locked or full database meets
every pass, and a warning each time would bury the log.

Memory: one entry per reading given, held for the one write; between passes only the hour of the
last warning per store fault, so at most one entry per fault.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..domain.errors import WifiStoreError
from ..domain.shell import SpeakerAddress
from ..domain.wifi import HOUR_S, WifiSetEntry, excludes, judge_network

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from ..domain.readings import SpeakerReading
    from .ports import WifiSetStore

__all__ = ["HourlyCap", "WifiSetRecorder", "wifi_set_entries"]

logger = logging.getLogger(__name__)


def wifi_set_entries(
    readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str]
) -> tuple[WifiSetEntry, ...]:
    """Judge each reading of a seen speaker for the Wi-Fi set.

    Args:
        readings: The pass's speaker readings.
        listed: The device ids the service's device list named in this pass; a reading that did
            not answer gives an entry only when its speaker is among them.
        exclude: Speaker names and device ids never in the set; a reading matching either, exactly,
            gives no entry.

    Returns:
        One entry per seen speaker that is not excluded and whose address ssh may be given, in the
        readings' order, keyed by the id, name and address the reading resolved to (the address in
        canonical form).
    """
    resolved = (reading.resolved() for reading in readings)
    kept = (reading for reading in resolved if _seen(reading, listed) and not _excluded(reading, exclude))
    return tuple(entry for entry in map(_entry, kept) if entry is not None)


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

    def __init__(self, store: WifiSetStore) -> None:
        """Keep the store; no store fault has been warned about yet."""
        self._store = store
        self._warned = HourlyCap()

    def record(
        self, readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str], read_at: int
    ) -> None:
        """Write the pass's view of the Wi-Fi set; a refused write is logged and swallowed.

        A refused write is warned about at most once a wall-clock hour per store fault.

        Args:
            readings: The pass's speaker readings.
            listed: The device ids the service's device list named in this pass.
            exclude: Speaker names and device ids never in the set.
            read_at: The pass's time, epoch seconds.
        """
        entries = wifi_set_entries(readings, listed=listed, exclude=exclude)
        try:
            self._store.record_wifi_set(entries, read_at=read_at)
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


def _entry(reading: SpeakerReading) -> WifiSetEntry | None:
    device = reading.device
    try:
        # Parsed once, here: the set and every rule on its addresses see one spelling per address.
        address = SpeakerAddress.canonical(device.ip)
    except ValueError:
        _warn_unusable_address(reading)
        return None
    # An unreachable reading says nothing about the link, whatever it carries: UNANSWERED keeps the row.
    judgement = judge_network(reading.network if reading.reachable else None)
    if judgement.refused_name_length is not None:
        _warn_refused(reading, judgement.refused_name_length)
    return WifiSetEntry(
        device_id=device.device_id,
        name=device.name,
        address=address,
        state=judgement.state,
        interface=judgement.interface,
    )


def _warn_unusable_address(reading: SpeakerReading) -> None:
    # The address is not shown: the text after an IPv6 scope's '%' is free text from the service.
    device = reading.device
    logger.warning(
        "Wi-Fi set: %s (%s) is listed at an address ssh cannot be given (an IPv6 scope id, or no IP "
        "address); it is left out of the set",
        device.name,
        device.device_id,
        extra={"device_id": device.device_id},
    )


def _warn_refused(reading: SpeakerReading, length: int) -> None:
    device = reading.device
    logger.warning(
        "Wi-Fi set: %s (%s) names a connected Wi-Fi interface that is not wlan0 to wlan9 (%d characters); "
        "it is left out of the set",
        device.name,
        device.device_id,
        length,
        extra={"device_id": device.device_id},
    )
