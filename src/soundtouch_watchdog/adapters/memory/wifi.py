"""Test doubles for the Wi-Fi sampler: a store for its rounds and its set, a scripted prober, a jumping stop.

:class:`MemoryWifiStore` is the database the sampler sees, both its ports at once
(:class:`~soundtouch_watchdog.application.ports.SampleSink` and
:class:`~soundtouch_watchdog.application.ports.WifiSetStore`): it keeps each round's samples, keys
them by speaker and minute as the real store does (so a minute stored twice is ignored, not
duplicated), records every prune and vacuum, and raises
:class:`~soundtouch_watchdog.domain.errors.WifiStoreError` for the calls a test queues a fault for.

:class:`ScriptedProber` answers each probe with a sample built by the domain's own
:func:`~soundtouch_watchdog.domain.wifi.build_sample`; a test scripts per speaker how it ends, how much
wall-clock time each probe takes, which calls raise, and whether probes block on an event, and
reads back which probes started and ended, in order.

:class:`JumpingStop` is :class:`~.serve.ClockedStop` with a wall clock that a test also steps after
chosen waits, as an NTP step or an operator's ``date -s`` would move it under a sleeping thread.

Memory: the store keeps every round it is given (a test's few rounds); nothing here is for
production.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.wifi import ProbeResult, SshOutcome, build_sample

from ..store.sqlite import RoundWritten, StoredWifiSet
from .serve import ClockedStop

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from soundtouch_watchdog.domain.wifi import Sample, WifiSetEntry, WifiSpeaker

    from .site import FakeClock

__all__ = ["JumpingStop", "MemoryWifiStore", "ProbeScript", "ScriptedProber"]

#: How long a gated probe waits for its release at most, so a test that never releases fails
#: instead of hanging the suite.
_GATE_LIMIT_S = 10.0


class MemoryWifiStore:
    """The sampler's database in memory: its rounds, its prunes and vacuums, and the Wi-Fi set.

    Args:
        speakers: The Wi-Fi set :meth:`wifi_speakers` returns.
        skipped: The set's rows that do not parse, as the real store counts them.
        stored: Speaker and minute pairs stored before the first round (minutes a clock stepped
            back will meet again).
    """

    def __init__(
        self,
        speakers: Sequence[WifiSpeaker],
        *,
        skipped: int = 0,
        stored: Iterable[tuple[str, int]] = (),
    ) -> None:
        """Hold the set; nothing written yet."""
        self._speakers = tuple(speakers)
        self._skipped = skipped
        self._keys: set[tuple[str, int]] = set(stored)
        self._faults: dict[str, deque[StoreFault]] = {}
        self.rounds: list[tuple[Sample, ...]] = []
        self.prunes: list[tuple[str, int]] = []
        self.vacuums = 0
        self.recorded: list[tuple[tuple[WifiSetEntry, ...], int]] = []

    def fail(self, method: str, fault: StoreFault, *, times: int = 1) -> None:
        """Make the next ``times`` calls of ``method`` raise a :class:`WifiStoreError` naming ``fault``.

        Faults queued for one method are raised in the order they were queued.
        """
        self._faults.setdefault(method, deque()).extend([fault] * times)

    def _refuse(self, method: str) -> None:
        queued = self._faults.get(method)
        if queued:
            fault = queued.popleft()
            raise WifiStoreError(f"{method} refused by the test", fault=fault)

    def write_round(self, samples: Sequence[Sample]) -> RoundWritten:
        """Store the round; a speaker and minute already stored is ignored, the first row kept."""
        self._refuse("write_round")
        fresh = [sample for sample in samples if (sample.device_id, sample.ts) not in self._keys]
        self._keys.update((sample.device_id, sample.ts) for sample in fresh)
        self.rounds.append(tuple(samples))
        return RoundWritten(inserted=len(fresh), ignored=len(samples) - len(fresh))

    def prune(self, device_id: str, *, before: int) -> int:
        """Record the prune and forget the speaker's minutes before ``before``; how many went."""
        self._refuse("prune")
        self.prunes.append((device_id, before))
        gone = {key for key in self._keys if key[0] == device_id and key[1] < before}
        self._keys -= gone
        return len(gone)

    def vacuum(self) -> None:
        """Count the vacuum."""
        self._refuse("vacuum")
        self.vacuums += 1

    def device_ids(self) -> tuple[str, ...]:
        """The speakers with a stored minute, sorted."""
        self._refuse("device_ids")
        return tuple(sorted({device_id for device_id, _ in self._keys}))

    def wifi_speakers(self) -> StoredWifiSet:
        """The set given at construction."""
        self._refuse("wifi_speakers")
        return StoredWifiSet(speakers=self._speakers, skipped=self._skipped)

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Record what a site pass would write; the set the sampler reads stays the one given."""
        self._refuse("record_wifi_set")
        self.recorded.append((tuple(entries), read_at))


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeScript:
    """How one speaker's probes end: the outcome and the error the sample carries.

    Attributes:
        outcome: The ssh outcome every probe of the speaker reports.
        error: The sample's ``error`` for an outcome other than ``ok``.
    """

    outcome: SshOutcome = SshOutcome.OK
    error: str = ""


class ScriptedProber:
    """A :class:`~soundtouch_watchdog.application.ports.WifiProber` whose probes a test scripts.

    Each probe records its speaker in :attr:`started`, sets :attr:`entered`, waits for ``gate``
    when one is given (at most ten seconds), moves ``clock`` by the next of ``durations_s``, then
    raises the exception ``raise_on`` names for its call number (from 0), or returns the sample
    its speaker's :class:`ProbeScript` describes, and records the speaker in :attr:`ended`.

    Args:
        clock: The wall clock each probe's duration moves; ``None`` for probes that take no time.
        scripts: Per device id, how its probes end; a speaker without one is ``ok``.
        durations_s: The wall-clock seconds each probe takes, in call order; 0 once used up.
        raise_on: Per call number, the exception that call raises.
        gate: An event every probe waits for before it ends.
    """

    def __init__(
        self,
        clock: FakeClock | None = None,
        *,
        scripts: Mapping[str, ProbeScript] | None = None,
        durations_s: Sequence[float] = (),
        raise_on: Mapping[int, Exception] | None = None,
        gate: threading.Event | None = None,
    ) -> None:
        """Keep the script; nothing probed yet."""
        self._clock = clock
        self._scripts = dict(scripts or {})
        self._durations = deque(durations_s)
        self._raise_on = dict(raise_on or {})
        self._gate = gate
        self._calls = 0
        self._lock = threading.Lock()
        self.entered = threading.Event()
        self.started: list[str] = []
        self.ended: list[str] = []

    def probe(self, speaker: WifiSpeaker, *, ts: int) -> Sample:
        """Run the scripted probe of ``speaker`` for the grid minute ``ts``."""
        with self._lock:
            call = self._calls
            self._calls += 1
            self.started.append(speaker.device_id)
        self.entered.set()
        if self._gate is not None:
            self._gate.wait(_GATE_LIMIT_S)
        self._take_time()
        if call in self._raise_on:
            raise self._raise_on[call]
        script = self._scripts.get(speaker.device_id, ProbeScript())
        found = ProbeResult(reachable=True, outcome=script.outcome, stdout="", stderr_tail=script.error, took_ms=0)
        with self._lock:
            self.ended.append(speaker.device_id)
        return build_sample(speaker, ts=ts, probe=found)

    def _take_time(self) -> None:
        with self._lock:
            seconds = self._durations.popleft() if self._durations else 0.0
        if self._clock is not None:
            self._clock.advance(seconds)


class JumpingStop:
    """:class:`~.serve.ClockedStop` whose wall clock a test also steps after chosen waits.

    Every wait first behaves as :class:`~.serve.ClockedStop`'s (the clock moves by the whole
    timeout, or the signal stops); a wait that resumes then steps the clock by ``jumps`` for its
    number (from 0), back for a negative value.

    Args:
        clock: The wall clock the waits and the steps move.
        waits: How many waits resume before one stops.
        jumps: Per wait number, the seconds the clock steps after that wait.
    """

    def __init__(self, clock: FakeClock, *, waits: int, jumps: Mapping[int, int]) -> None:
        """Start unset, no wait yet."""
        self._clock = clock
        self._stop = ClockedStop(clock, waits=waits)
        self._jumps = dict(jumps)
        self._count = 0

    @property
    def waited(self) -> list[float]:
        """The timeouts of the waits so far."""
        return self._stop.waited

    def is_set(self) -> bool:
        """The loop was asked to stop."""
        return self._stop.is_set()

    def set(self) -> None:
        """Ask the loop to stop."""
        self._stop.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait as :class:`~.serve.ClockedStop` does, then step the clock if this wait has a jump."""
        stopped = self._stop.wait(timeout)
        if not stopped:
            self._clock.advance(self._jumps.get(self._count, 0))
        self._count += 1
        return stopped
