"""What one pass reads about a site: the service, each speaker, each station.

Frozen dataclasses: the trusted internal shapes adapters parse external bodies into. Nothing
here performs I/O or parsing.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .wifi import NetworkInfo

__all__ = [
    "RADIO_SOURCE",
    "BmxService",
    "DeviceListing",
    "DeviceRef",
    "NowPlaying",
    "Preset",
    "RowVerdict",
    "ServiceReading",
    "ServiceStatus",
    "SiteReading",
    "SpeakerInfo",
    "SpeakerReading",
    "StationHolder",
    "StationReading",
    "StoredRow",
    "StreamProbe",
    "StreamVerdict",
]

#: The source internet-radio presets name. Its READY status doubles as "the speaker has finished
#: booting": presets written or judged before it mounts are discarded or unreliable.
RADIO_SOURCE = "LOCAL_INTERNET_RADIO"


class RowVerdict(StrEnum):
    """How AfterTouch judges one row of the preset list it stores for a speaker.

    Mirrors upstream's ``StoredPresetRow.Verdict`` (v0.137.1). ``UNKNOWN`` holds a verdict a later
    upstream adds, so an unfamiliar row is counted as one the speaker cannot recall rather than
    silently as fine.
    """

    OK = "ok"
    NO_SLOT = "no-slot"
    OUT_OF_RANGE = "out-of-range"
    EMPTY_CONTENT = "empty-content"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: str) -> RowVerdict:
        """Map a wire verdict to a member, keeping anything unfamiliar as ``UNKNOWN``.

        Examples:
            >>> RowVerdict.parse("no-slot").value, RowVerdict.parse("new").value
            ('no-slot', 'unknown')
        """
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN


@dataclass(frozen=True, slots=True)
class DeviceRef:
    """A speaker as the service's player knows it. The player keys speakers by IP address."""

    ip: str
    device_id: str
    name: str


@dataclass(frozen=True, slots=True)
class DeviceListing:
    """What the service's ``/api/control/devices`` answer held.

    ``unreadable`` carries the raw key of every entry that was not a valid IP address, verbatim,
    so a caller can report exactly what the service listed and why nothing was read for it.
    """

    devices: tuple[DeviceRef, ...]
    unreadable: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Preset:
    """One button on a speaker. ``stream`` is the decoded stream URL, ``""`` when there is none."""

    slot: int
    name: str
    source: str
    location: str
    stream: str


@dataclass(frozen=True, slots=True)
class SpeakerInfo:
    """What a speaker's own ``/info`` says. ``account`` is ``""`` when it reports none."""

    device_id: str
    name: str
    account: str
    marge_url: str


@dataclass(frozen=True, slots=True)
class StoredRow:
    """One row of the preset list the service stores for a speaker. ``slot`` is 0 for no button."""

    index: int
    slot: int
    verdict: RowVerdict
    location: str
    name: str


@dataclass(frozen=True, slots=True)
class NowPlaying:
    """What a speaker's ``/now_playing`` names: the source it plays from, and whose stream that is.

    A speaker playing its own internet radio names its own device id. One taken into the house
    zone names the zone master's, though its source reads ``LOCAL_INTERNET_RADIO`` all the same
    (soundtouch-zonemaster's membership notes). A wedged answer (``EVENT_IN_WRONG_STATE``, sent
    with HTTP 500) names neither and is read as no ``NowPlaying`` at all.

    Attributes:
        source: The ``source`` attribute, such as ``STANDBY``, ``SETUP`` or ``LOCAL_INTERNET_RADIO``.
        device_id: The ``deviceID`` attribute; empty when the answer names none.
    """

    source: str
    device_id: str


@dataclass(frozen=True, slots=True)
class SpeakerReading:
    """One speaker at one moment.

    ``stored_rows`` is ``None`` when the service could not be asked, which is different from an
    empty tuple (the service was asked and stores nothing). ``clock_read_at`` is the watchdog's
    own wall time when ``clock_epoch`` was read: a pass reads speaker after speaker, so its start
    can lie minutes before this read, and a clock judged against that start would show the delay
    as drift. ``playing`` is what ``/now_playing`` named; ``None`` when it named nothing (a wedged
    answer) or the speaker was not read. ``network`` is what ``/networkInfo`` answered, read only
    while Wi-Fi sampling is on; ``None`` when it was not asked, did not answer or answered garbage,
    which says nothing about the speaker's other fields: that read never makes a reading unreachable.
    """

    device: DeviceRef
    reachable: bool
    info: SpeakerInfo | None = None
    presets: tuple[Preset, ...] = ()
    radio_ready: bool = False
    wedged: bool = False
    playing: NowPlaying | None = None
    clock_epoch: int | None = None
    clock_read_at: int | None = None
    stored_rows: tuple[StoredRow, ...] | None = None
    error: str = ""
    network: NetworkInfo | None = None

    def resolved(self) -> SpeakerReading:
        """This reading, keyed by the id the speaker gave for itself.

        The device list names a speaker by its address when the service holds no ``info`` for
        it; a speaker that answers ``/info`` then takes its own id and name. A box that answers
        with a DIFFERENT id than the one it was read as is not that speaker: the address has
        passed to another box (DHCP), so the speaker read as ``device`` did not answer, and
        nothing the other box said is kept (its ``network`` included). A reading without ``/info``
        is returned unchanged.

        Examples:
            >>> listed = DeviceRef("192.0.2.11", "192.0.2.11", "192.0.2.11")
            >>> info = SpeakerInfo("F0F000000001", "Speaker 1", "", "")
            >>> SpeakerReading(listed, reachable=True, info=info).resolved().device.device_id
            'F0F000000001'
            >>> known = DeviceRef("192.0.2.11", "F0F000000002", "Speaker 2")
            >>> SpeakerReading(known, reachable=True, info=info).resolved().reachable
            False
        """
        info = self.info
        if info is None or not info.device_id or info.device_id == self.device.device_id:
            return self
        if self.device.device_id == self.device.ip:
            return replace(self, device=DeviceRef(self.device.ip, info.device_id, info.name or self.device.name))
        return SpeakerReading(
            self.device, reachable=False, error=f"another speaker ({info.device_id}) answers at {self.device.ip}"
        )


@dataclass(frozen=True, slots=True)
class BmxService:
    """One service the AfterTouch BMX registry advertises to speakers.

    ``base_url`` is what a speaker prepends to a relative location of that service, so it must
    name a host the speakers reach.
    """

    name: str
    base_url: str


class ServiceStatus(StrEnum):
    """Whether the AfterTouch service answered its liveness endpoint."""

    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class ServiceReading:
    """The service at one moment.

    ``version`` is ``""`` when it could not be read; ``registry`` is ``None`` when the BMX
    registry was not read, which is different from an empty tuple (it advertises nothing).
    ``registry_error`` says why an answering service's registry could not be read; it is ``""``
    when the registry was read and when it was not asked for (the service was down).
    ``url`` is the base URL the watchdog reached the service at.
    """

    status: ServiceStatus
    version: str = ""
    error: str = ""
    url: str = ""
    registry: tuple[BmxService, ...] | None = None
    registry_error: str = ""

    def __post_init__(self) -> None:
        """Refuse a registry that was read together with a reason it could not be read.

        Raises:
            ValueError: ``registry`` and ``registry_error`` are both set.
        """
        if self.registry is not None and self.registry_error:
            raise ValueError("a read registry carries no registry_error")

    @property
    def registry_unreadable(self) -> bool:
        """The service answered, was asked for its registry, and the registry could not be read.

        Examples:
            >>> ServiceReading(ServiceStatus.UP, registry_error="GET /registry: 404").registry_unreadable
            True
            >>> ServiceReading(ServiceStatus.UP, registry=()).registry_unreadable
            False
        """
        return self.status is ServiceStatus.UP and self.registry is None and bool(self.registry_error)


class StreamVerdict(StrEnum):
    """What fetching a station's stream URL returned."""

    AUDIO = "audio"
    PLAYLIST = "playlist"
    HLS = "hls"
    NOT_AUDIO = "not-audio"
    DEAD = "dead"

    @property
    def playable(self) -> bool:
        """Only audio plays; a playlist is followed one level before it is judged."""
        return self is StreamVerdict.AUDIO


@dataclass(frozen=True, slots=True)
class StreamProbe:
    """The result of probing one stream URL, after following a playlist at most one level."""

    verdict: StreamVerdict
    status: int | None
    content_type: str
    resolved_to: str = ""


@dataclass(frozen=True, slots=True)
class StationHolder:
    """Which speaker holds a station on which button, for the alert text."""

    speaker: str
    slot: int
    name: str


@dataclass(frozen=True, slots=True)
class StationReading:
    """One distinct stream held by one or more presets, and what probing it returned."""

    stream: str
    probe: StreamProbe
    holders: tuple[StationHolder, ...]


@dataclass(frozen=True, slots=True)
class SiteReading:
    """Everything one pass read.

    ``unreadable_device_entries`` holds the raw key of every device-list entry the service listed
    that was not a valid IP address; the pass could not read a speaker for it, but it is not
    silently dropped.

    ``listed`` is the device list as the service gave it, entries named only by their address
    included; empty when it could not be read. ``read_at_last_known_address`` names, by device id,
    every speaker read at the address its last-known-good recorded because the list did not name
    it (or could not be read); its reading is among ``speakers`` like any other.
    """

    service: ServiceReading
    speakers: tuple[SpeakerReading, ...]
    stations: tuple[StationReading, ...] = ()
    unreadable_device_entries: tuple[str, ...] = ()
    listed: tuple[DeviceRef, ...] = ()
    read_at_last_known_address: tuple[str, ...] = ()
