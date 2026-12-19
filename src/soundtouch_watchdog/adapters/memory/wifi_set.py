"""An in-memory Wi-Fi set: the ``WifiSetStore`` port without a database, for the pass's tests.

It keeps every set a pass recorded, and the rows those sets leave by the store's rules
(``WIFI``/``WIRED`` replace a row, ``UNANSWERED`` refreshes the name and address of a row it holds,
``UNCLEAR`` changes nothing; every entry marks its row seen; an answer retires another speaker's row
at its address, and a row unseen for longer than ``SET_RETIRE_AFTER_S`` is retired), so
:meth:`RecordingWifiSet.wifi_speakers` answers what the real store would (a test runs both).
``refuse`` makes every call raise the store's own error, as a busy or full database does. Test
support only: it holds every recorded set for the test to read back.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ...domain.errors import StoreFault, WifiStoreError
from ...domain.shell import SpeakerAddress
from ...domain.wifi import SET_RETIRE_AFTER_S, NetworkState, WifiSetEntry, WifiSpeaker
from ..store.sqlite import StoredWifiSet

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["RecordedSet", "RecordingWifiSet"]


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedSet:
    """One call of ``record_wifi_set``, as it was made.

    Attributes:
        entries: The entries given.
        read_at: The pass's time given.
    """

    entries: tuple[WifiSetEntry, ...]
    read_at: int


class RecordingWifiSet:
    """A ``WifiSetStore`` that records every write and keeps the rows in a dict."""

    def __init__(self, *, refuse: StoreFault | None = None) -> None:
        """Start empty; ``refuse`` names the fault every call raises, ``None`` refuses nothing."""
        self.refuse = refuse
        self.recorded: list[RecordedSet] = []
        self._rows: dict[str, WifiSetEntry] = {}
        self._seen: dict[str, int] = {}

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Record ``entries`` and apply them to the rows, or raise the scripted fault first."""
        self._refuse()
        self.recorded.append(RecordedSet(entries=tuple(entries), read_at=read_at))
        for entry in entries:
            self._apply(entry)
        self._seen.update((entry.device_id, read_at) for entry in entries if entry.device_id in self._rows)
        for device_id in self._retired(entries, read_at=read_at):
            del self._rows[device_id]
            del self._seen[device_id]

    def wifi_speakers(self) -> StoredWifiSet:
        """The rows marked Wi-Fi whose address parses, by device id, as the real store reads them."""
        self._refuse()
        wifi = [row for _, row in sorted(self._rows.items()) if row.state is NetworkState.WIFI]
        speakers = tuple(speaker for speaker in map(_speaker, wifi) if speaker is not None)
        return StoredWifiSet(speakers=speakers, skipped=len(wifi) - len(speakers))

    def _refuse(self) -> None:
        if self.refuse is not None:
            raise WifiStoreError("scripted refusal", fault=self.refuse)

    def _retired(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> list[str]:
        answered = [entry for entry in entries if entry.state in {NetworkState.WIFI, NetworkState.WIRED}]
        taken = {entry.ip for entry in answered}
        owners = {entry.device_id for entry in answered}
        cutoff = read_at - SET_RETIRE_AFTER_S
        return [
            device_id
            for device_id, row in self._rows.items()
            if (row.ip in taken and device_id not in owners) or self._seen[device_id] < cutoff
        ]

    def _apply(self, entry: WifiSetEntry) -> None:
        held = self._rows.get(entry.device_id)
        match entry.state:
            case NetworkState.WIFI | NetworkState.WIRED:
                self._rows[entry.device_id] = entry
            case NetworkState.UNANSWERED if held is not None:
                self._rows[entry.device_id] = replace(held, name=entry.name, ip=entry.ip)
            case _:
                pass


def _speaker(row: WifiSetEntry) -> WifiSpeaker | None:
    if row.interface is None:
        return None
    try:
        address = SpeakerAddress(row.ip)
    except ValueError:
        return None
    return WifiSpeaker(device_id=row.device_id, name=row.name, address=address, interface=row.interface)
