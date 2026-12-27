"""The Wi-Fi link of the speakers as a status page asks for it: now, and over a while back.

Both read the stored samples on the caller's thread through a connection of their own, opened for
reading only, so an answer never waits for a pass or a sampling round and neither waits for it.

A name from the name service is found on a thread of its own: an answer carries the names known by
then, and the next one the rest.

Memory: the present reads at most the samples of the look-back below per speaker, one at a time. A
history streams its samples and holds what :mod:`~..domain.wifi_history` holds, and only one is
folded at a time. The names keep :data:`_NAMES_KEPT` radios, the oldest dropped first.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.errors import DatabaseMissingError
from ..domain.wifi import HOUR_S
from ..domain.wifi_history import fold_history, history_window
from ..domain.wifi_pace import LOOK_BACK_S
from ..domain.wifi_report import HourState

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping

    from ..domain.wifi_history import HistoryRange, WifiHistory
    from ..domain.wifi_report import Link, Reading, SignalLevel, SignalLimits
    from .ports import AccessPointNames, Clock, OpenSamples, SampleReader

__all__ = [
    "HistoryBusyError",
    "LinkNow",
    "NameBook",
    "SpeakerHistory",
    "UnknownSpeakerError",
    "WifiNow",
    "WifiView",
    "WifiViewConfig",
]

#: How far back the last sample of a speaker is looked for, seconds.
_LAST_SEEN_S = 12 * HOUR_S
#: How often a radio without a name is looked up again.
_ASK_AGAIN_S = HOUR_S
_NAMES_KEPT = 512


class UnknownSpeakerError(Exception):
    """No sample of this speaker is stored, and sampling does not measure it."""


class HistoryBusyError(Exception):
    """Another history is being read; one at a time keeps the host free for the passes."""


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiViewConfig:
    """What the settings say about it.

    Attributes:
        interval_s: Seconds between two samples.
        limits: The weakest reading of each level.
        access_points: Names given by hand, by radio address in lower case; they win.
    """

    interval_s: int
    limits: SignalLimits
    access_points: Mapping[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkNow:
    """One speaker's Wi-Fi link by its last sample.

    Attributes:
        device_id: The speaker.
        name: Its name at that sample; empty without one.
        sampled_at: Epoch seconds of the last sample; ``None`` without one in the last 12 hours.
        state: What that sample says; ``NO_SAMPLES`` when it is too old to speak for now.
        signal_dbm: The signal; ``None`` when unknown, which it is while the state is not of now.
        level: How good that is; ``None`` without a signal.
        link: The radio; ``None`` like the signal.
    """

    device_id: str
    name: str
    sampled_at: int | None
    state: HourState
    signal_dbm: int | None
    level: SignalLevel | None
    link: Link | None


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiNow:
    """Every speaker sampling measures, by device id, and the names of their access points."""

    speakers: tuple[LinkNow, ...]
    access_points: Mapping[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class SpeakerHistory:
    """One speaker's history.

    Attributes:
        device_id: The speaker's id as it is stored.
        history: The history.
        oldest_kept: Epoch seconds of its oldest stored sample; ``None`` without one.
        access_points: The names of the access points in it, by radio address.
    """

    device_id: str
    history: WifiHistory
    oldest_kept: int | None
    access_points: Mapping[str, str]


class NameBook:
    """The names of access points, asked for in the background.

    Args:
        names: Looks them up; ``None`` when the settings switch that off.
        by_hand: The names given in the settings.
        clock: The time.
    """

    def __init__(self, names: AccessPointNames | None, *, by_hand: Mapping[str, str], clock: Clock) -> None:
        """Know the names given by hand; ask nobody yet."""
        self._names = names
        self._by_hand = by_hand
        self._clock = clock
        self._lock = threading.Lock()
        self._asked: dict[str, int] = {}
        self._found: dict[str, str] = {}
        self._asking: threading.Thread | None = None

    def known(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        """The names known now of these radios; the others are asked for, for a later call.

        Args:
            radios: Radio addresses in lower case.
            near: Addresses of the speakers, which say which network to ask.
        """
        with self._lock:
            self._ask(sorted(set(radios) - self._by_hand.keys()), sorted(near))
            return {radio: name for radio in sorted(set(radios)) if (name := self._name(radio)) is not None}

    def join(self, timeout_s: float) -> None:
        """Wait up to ``timeout_s`` seconds for a lookup under way."""
        asking = self._asking
        if asking is not None:
            asking.join(timeout_s)

    def _name(self, radio: str) -> str | None:
        return self._by_hand.get(radio) or self._found.get(radio)

    def _ask(self, radios: list[str], near: list[str]) -> None:
        if self._names is None or (self._asking is not None and self._asking.is_alive()):
            return
        now = self._clock.now()
        due = [radio for radio in radios if self._is_due(radio, now)]
        if not due:
            return
        asking = threading.Thread(target=self._look_up, args=(self._names, due, near), name="page-names", daemon=True)
        try:
            asking.start()
        except RuntimeError:
            # A host with no thread left to give: the page shows the radio addresses, and its next question asks again.
            return
        self._asking = asking
        # After the start, and before the thread can store a name: the caller holds the lock it needs for that.
        self._note_asked(due, now)

    def _note_asked(self, radios: list[str], now: int) -> None:
        for radio in radios:
            self._asked.pop(radio, None)
            self._asked[radio] = now
        while len(self._asked) > _NAMES_KEPT:
            oldest = next(iter(self._asked))
            del self._asked[oldest]
            self._found.pop(oldest, None)

    def _is_due(self, radio: str, now: int) -> bool:
        asked = self._asked.get(radio)
        # A clock set back would otherwise keep a radio from being asked for until it caught up.
        return asked is None or not 0 <= now - asked < _ASK_AGAIN_S

    def _look_up(self, names: AccessPointNames, radios: list[str], near: list[str]) -> None:
        found = names.look_up(radios, near=near)
        with self._lock:
            self._found.update((radio, name) for radio, name in found.items() if radio in self._asked)


class WifiView:
    """Answers what a page asks about the Wi-Fi links.

    Args:
        config: The interval, the levels and the names given by hand.
        open_samples: Opens the stored samples for reading.
        names: Looks access points up; ``None`` when the settings switch that off.
        clock: The time.
    """

    def __init__(
        self, config: WifiViewConfig, *, open_samples: OpenSamples, names: AccessPointNames | None, clock: Clock
    ) -> None:
        """Keep what the answers are made from; nothing is read yet."""
        self.config = config
        self.names = NameBook(names, by_hand=config.access_points, clock=clock)
        self._open_samples = open_samples
        self._clock = clock
        self._history = threading.Lock()

    def now(self) -> WifiNow:
        """Every measured speaker by its last sample.

        Raises:
            DatabaseNewerError: A newer release wrote the database.
            DatabaseOlderError: ``serve`` has not migrated the database yet.
            SqliteTooOldError: The linked SQLite is older than the store's floor.
            WifiStoreError: The database refused the open or a read.
        """
        now = self._clock.now()
        last: dict[str, Reading | None] = {}
        try:
            with self._open_samples() as reader:
                last = {device: self._last(reader, device, now) for device in sorted(reader.wifi_set_ids())}
        except DatabaseMissingError:
            # Sampling has only just been switched on: nobody is measured yet.
            pass
        links = tuple(self._link(device, reading, now) for device, reading in last.items())
        radios = {each.link.bssid for each in links if each.link is not None}
        near = {reading.ip for reading in last.values() if reading is not None}
        return WifiNow(speakers=links, access_points=self.names.known(radios, near=near))

    def _last(self, reader: SampleReader, device_id: str, now: int) -> Reading | None:
        # Most of the time the newest is a round old: the long way back is for a speaker off the net.
        for reach_s in (self._fresh_s, _LAST_SEEN_S):
            last = None
            for reading in reader.readings(device_id, since=now - reach_s, until=now + 1):
                last = reading
            if last is not None:
                return last
        return None

    @property
    def _fresh_s(self) -> int:
        # A sample is stored within its round, so the newest is at most two intervals old.
        return 2 * self.config.interval_s

    def _link(self, device_id: str, reading: Reading | None, now: int) -> LinkNow:
        if reading is None or now - reading.ts > self._fresh_s:
            return LinkNow(
                device_id=device_id,
                name="" if reading is None else reading.name,
                sampled_at=None if reading is None else reading.ts,
                state=HourState.NO_SAMPLES,
                signal_dbm=None,
                level=None,
                link=None,
            )
        # A signal beside "on no network" is one of the connection it just lost.
        signal = None if reading.on_no_network else reading.signal_dbm
        return LinkNow(
            device_id=device_id,
            name=reading.name,
            sampled_at=reading.ts,
            state=reading.state,
            signal_dbm=signal,
            level=None if signal is None else self.config.limits.level(signal),
            link=None if reading.on_no_network else reading.link,
        )

    def history(self, device_id: str, asked: HistoryRange) -> SpeakerHistory:
        """One speaker's history up to now.

        Args:
            device_id: The speaker, its hex digits in either case.
            asked: How far back.

        Raises:
            DatabaseNewerError: A newer release wrote the database.
            DatabaseOlderError: ``serve`` has not migrated the database yet.
            HistoryBusyError: Another history is being read.
            SqliteTooOldError: The linked SQLite is older than the store's floor.
            UnknownSpeakerError: Nothing is stored of it and it is not measured.
            WifiStoreError: The database refused the open or a read, or a stored sample is damaged.
        """
        if not self._history.acquire(blocking=False):
            raise HistoryBusyError
        try:
            return self._read_history(device_id, asked)
        except DatabaseMissingError:
            raise UnknownSpeakerError(device_id) from None
        finally:
            self._history.release()

    def _read_history(self, device_id: str, asked: HistoryRange) -> SpeakerHistory:
        now = self._clock.now()
        window = history_window(asked, now=now)
        near: set[str] = set()
        with self._open_samples() as reader:
            measured = reader.wifi_set_ids()
            device_id = _as_stored(device_id, measured.union(reader.device_ids()))
            oldest = next(reader.readings(device_id, since=0, until=now + 1), None)
            if oldest is None and device_id not in measured:
                raise UnknownSpeakerError(device_id)
            readings = reader.readings(device_id, since=window.start - LOOK_BACK_S, until=window.end)
            history = fold_history(_noting(near, readings), window=window, usual_s=self.config.interval_s)
        radios = {link.bssid for link in _radios(history)}
        return SpeakerHistory(
            device_id=device_id,
            history=history,
            oldest_kept=None if oldest is None else oldest.ts,
            access_points=self.names.known(radios, near=near),
        )


def _as_stored(device_id: str, known: Collection[str]) -> str:
    """The one of ``known`` that is ``device_id``, spelled alike or in the other case."""
    if device_id in known:
        return device_id
    for each in sorted(known):
        if each.upper() == device_id.upper():
            return each
    raise UnknownSpeakerError(device_id)


def _noting(near: set[str], readings: Iterator[Reading]) -> Iterator[Reading]:
    """``readings`` as they come, the last address among them left in ``near``."""
    for reading in readings:
        if reading.ip not in near:
            near.clear()
            near.add(reading.ip)
        yield reading


def _radios(history: WifiHistory) -> Iterator[Link]:
    yield from (link for link in (history.first_link, history.link) if link is not None)
    for change in history.changes:
        yield change.before
        yield change.after
