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

The set is advisory to the sampler, so a refused write is a warning and the pass goes on.

Memory: one entry per reading given, held for the one write; nothing is kept between passes.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..domain.errors import WifiStoreError
from ..domain.shell import SpeakerAddress
from ..domain.wifi import WifiSetEntry, judge_network

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from ..domain.readings import SpeakerReading
    from .ports import WifiSetStore

__all__ = ["record_wifi_set", "wifi_set_entries"]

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


def record_wifi_set(
    store: WifiSetStore,
    readings: Sequence[SpeakerReading],
    *,
    listed: Collection[str],
    exclude: Collection[str],
    read_at: int,
) -> None:
    """Write the pass's view of the Wi-Fi set; a refused write is logged and swallowed.

    Args:
        store: Where the set is kept.
        readings: The pass's speaker readings.
        listed: The device ids the service's device list named in this pass.
        exclude: Speaker names and device ids never in the set.
        read_at: The pass's time, epoch seconds.
    """
    entries = wifi_set_entries(readings, listed=listed, exclude=exclude)
    try:
        store.record_wifi_set(entries, read_at=read_at)
    except WifiStoreError as exc:
        # The sampler keeps probing the set it has; the next pass writes it again.
        logger.warning(
            "Wi-Fi set not recorded (%s): %s; the sampler keeps the set it has",
            exc.fault.value,
            exc.detail,
            extra={"wifi_store_fault": exc.fault.value},
        )


def _seen(reading: SpeakerReading, listed: Collection[str]) -> bool:
    return reading.reachable or reading.device.device_id in listed


def _excluded(reading: SpeakerReading, exclude: Collection[str]) -> bool:
    device = reading.device
    return device.device_id in exclude or device.name in exclude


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
