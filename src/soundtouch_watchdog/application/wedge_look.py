"""One look between two passes: which of the speakers read wedged right now.

A look asks each speaker only for its id and what it plays, holds no lock and stores nothing. It
decides nothing either: :mod:`~soundtouch_watchdog.domain.wedge_watch` counts, and a pass presses.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import TYPE_CHECKING

from .site import by_address, waves
from .wedge_repair import reads_wedged

if TYPE_CHECKING:
    from ..domain.readings import DeviceRef
    from .ports import SpeakerReader
    from .site import ReadProgress

__all__ = ["read_wedged"]


def read_wedged(
    reader: SpeakerReader, devices: tuple[DeviceRef, ...], *, max_parallel: int, progress: ReadProgress
) -> dict[str, str]:
    """Every speaker that reads wedged, by the id it gives for itself, with its name.

    Args:
        reader: What reads one speaker.
        devices: The speakers to look at; two at one address are read once, and the
            box there is whichever of them its own id says.
        max_parallel: How many addresses are read at the same time.
        progress: Told how many waves the look takes, before the first read.

    Returns:
        The wedged ones only: one that gave no answer is not among them.
    """
    groups = by_address(devices)
    if not groups:
        return {}
    progress.speakers_planned(waves(len(groups), max_parallel=max_parallel))
    with ThreadPoolExecutor(max_workers=min(len(groups), max_parallel)) as pool:
        raw = pool.map(reader.read_now_playing, [same[0] for same in groups])
        readings = [replace(one, device=ref).resolved() for one, same in zip(raw, groups, strict=True) for ref in same]
    return {reading.device.device_id: reading.device.name for reading in readings if reads_wedged(reading)}
