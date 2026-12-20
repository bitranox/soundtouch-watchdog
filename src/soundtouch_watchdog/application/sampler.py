"""The Wi-Fi sampler: one round per wall-clock grid minute, probed on a bounded pool, written as one transaction.

A round runs at each multiple of ``interval_s`` of the wall clock (design 4.1): it reads the Wi-Fi
set, leaves out the excluded speakers, probes the rest on a pool of at most ``max_parallel``
workers and writes what it gathered with one :meth:`~.ports.SampleSink.write_round`, every sample
stamped with the round's grid minute. On the grid a minute without a row is a gap, unambiguously:

* The wait for the next grid minute is ``stop.wait(seconds)``, which runs on the monotonic clock,
  so a wall clock stepped under the wait never makes it sleep an hour. After it the wall clock is
  read again: still before the minute (it stepped back), the sampler waits for the grid minute
  that clock now reads next; at or past it (it stepped forward), the round runs for the grid
  minute now current, and the minutes jumped over stay gaps, never catch-up rows.
* A round that ends at or after the next grid minute skips the minutes it ran into. An overrun
  episode logs one warning when it starts and one, naming the minutes skipped, when a round fits
  again (not one per minute: a site always over its minute would log 1440 a day). Whether a round
  overran is read from its duration on the monotonic clock: a wall clock stepped forward while the
  round ran leaves the minutes it jumped over as gaps, silently, as a step during the wait does,
  and is no overrun (plan decision D-33).
* Speakers are probed on a pool of ``max_parallel`` workers, each taking the next speaker as soon
  as its probe ends (D-31), so a stalled speaker holds one worker and no other speaker. Every probe
  checks the stop signal before it starts, so a stop waits for the probes already running only
  (one speaker's worst case, ``tcp_timeout_s + ssh_timeout_s``, which the settings keep below the
  interval) and a queued probe ends at once without probing. A round takes no longer than waves of
  ``max_parallel`` would at worst (``ceil(speakers / max_parallel)`` worst cases), and usually far
  less. The samples gathered before a stop are real measurements and are written, in the set's
  order. The pool lives for one round, so no worker outlives it.
* Every warning is capped. A store fault (busy, full, damaged, other) on reading the set, writing
  the round or pruning: at most once per wall-clock hour per fault, the round dropped (or
  skipped) and sampling going on every minute. Any other exception in a round: logged with its
  type and message at most once per hour per exception type (a defect that fails every round
  would otherwise log 1440 lines a day; one an hour still shows it persists), and the next round
  runs. Minutes stored already (a clock stepped back): one warning per run of such rounds, the
  rows measured first kept. Rows of the set that do not parse: one warning per process. A changed
  host key: one warning per speaker and local day (``tz``), naming the speaker, its address and
  the sample's error, which is the shell's fix with the pasteable ``ssh-keygen -R``. A speaker that
  refused ssh's connection or login: one warning per speaker and local day, naming it and asking
  for ssh on it or an ``[watchdog.wifi] exclude`` entry (D-34). A reading the
  store could not hold (a number past SQLite's integer range, stored absent while the rest of the
  round is written): one warning per speaker, reading and local day.
* Retention runs in the first round of each wall-clock hour (the hour of the round's grid minute,
  not a monotonic hour): every stored device id is pruned of the rows older than
  ``retention_s`` before the round's minute, then the file is vacuumed once. A refused retention
  is warned about as any store fault and tried again in the next round.

The store: :meth:`Sampler.run` opens its own (``SamplerPorts.open_store``) on the thread it runs on
and closes it when it ends, since an ``sqlite3`` connection may only be used by the thread that
opened it. A store the sampler may not use ends :meth:`Sampler.run` on purpose, with one error line
naming why (design 7.3): a file a newer release wrote (its path and both schema versions) or an
SQLite library older than the floor (both library versions). Sampling is then off until ``serve``
restarts, :attr:`Sampler.refused` says why, and the serve loop, which runs its passes on, does not
start the sampler again.

Otherwise only a stop ends :meth:`Sampler.run`. On the thread :meth:`Sampler.start` starts, any
other exception (an open the store refused, a defect outside a round) ends the thread with its text
kept in :attr:`Sampler.ended_by`, and the serve loop starts a new thread at its next site pass,
naming it; a ``BaseException`` that is not an ``Exception`` ends the thread as well, with nothing
kept. A stopped round writes what it gathered and leaves retention to the next run, so a stop waits
for the running probes and that one write only.

Memory: a round holds the set it read (one :class:`~..domain.wifi.WifiSpeaker` per Wi-Fi speaker),
one :class:`~..domain.wifi.Sample` per speaker probed, and at most ``max_parallel`` running
probes, each bounded by the speaker shell's output caps (64 KiB of stdout, 16 KiB of stderr); the
write holds that one round. The store is one connection for the whole run, its SQLite page cache
capped at 2 MB. Between rounds the sampler keeps its warning memory only: the hour each
store fault and each exception type was last warned in (one entry per fault and type seen), the
speakers warned about a changed host key or a refused ssh and the readings warned about as not stored on the
current local day (cleared when the day changes), three flags and counters, and the two texts
:attr:`Sampler.refused` and :attr:`Sampler.ended_by`.
Nothing grows with the rounds run or with time.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from ..domain.errors import DatabaseNewerError, SqliteTooOldError, StoreFault, WifiStoreError
from ..domain.text import describe_exception, without_url_secrets
from ..domain.wifi import HOUR_S, SshOutcome, excludes
from .wifi_set import DailyCap, HourlyCap

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from contextlib import AbstractContextManager
    from datetime import tzinfo

    from ..domain.wifi import Sample, UnstoredReading, WifiSpeaker
    from .ports import Clock, SamplerStore, WifiProber
    from .serve import StopSignal

__all__ = ["Sampler", "SamplerConfig", "SamplerPorts"]

logger = logging.getLogger(__name__)

#: How far a round's end on the wall clock may lie past its start plus its monotonic duration before
#: the difference is a wall-clock step: both wall readings drop the fraction of their second.
_READING_SLACK_S = 2
#: The outcomes of a speaker that would not let ssh in, warned once a day per speaker and outcome.
_REFUSALS = frozenset({SshOutcome.HOSTKEY, SshOutcome.REFUSED})

#: What each store fault means for the sampling, as its warning says it; one entry per fault, pinned
#: by the doctest of :meth:`Sampler._warn_fault`.
_FAULT_TEXT: Final[Mapping[StoreFault, str]] = MappingProxyType(
    {
        StoreFault.FULL: "the disk is full; rounds are dropped until there is space again",
        StoreFault.DAMAGED: (
            "the database is damaged; rounds are dropped until serve restarts, when it is checked and moved aside"
        ),
        StoreFault.BUSY: "the database stayed locked past its busy timeout; the next round tries again",
        StoreFault.OTHER: "the database refused; the next round tries again",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class SamplerConfig:
    """What the sampler runs on, taken from ``[watchdog.wifi]`` (and ``alerts.timezone``) once.

    Attributes:
        interval_s: Seconds between rounds, a divisor of 3600 (the settings refuse any other).
        exclude: Speakers never probed, by name or device id.
        max_parallel: The most probes running at once, the size of the round's pool.
        retention_s: How long a sample is kept, seconds.
        tz: The zone whose local day a changed host key, a refused ssh and a reading not stored
            are warned about once in; ``None`` for the host's own.
    """

    interval_s: int
    exclude: frozenset[str]
    max_parallel: int
    retention_s: int
    tz: tzinfo | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SamplerPorts:
    """What the sampler talks to.

    Attributes:
        open_store: Opens the database :meth:`Sampler.run` writes its rounds to, prunes and reads the
            Wi-Fi set from, on the thread it runs on; closed when it ends.
        prober: Probes one speaker.
        clock: The wall clock the grid is read on.
        monotonic: The clock a round's duration is measured on (``time.monotonic``), which no
            wall-clock step moves.
    """

    open_store: Callable[[], AbstractContextManager[SamplerStore]]
    prober: WifiProber
    clock: Clock
    monotonic: Callable[[], float]


@dataclass(slots=True)
class _Memory:
    """What the sampler keeps between rounds, only to cap its warnings and to run retention hourly."""

    day_warned: DailyCap
    hour_warned: HourlyCap = field(default_factory=HourlyCap)
    skipped_warned: bool = False
    overrun_skipped: int | None = None
    colliding: bool = False
    retained_hour: int | None = None


class Sampler:
    """Samples the Wi-Fi speakers once per grid minute until stopped.

    Args:
        config: The cadence, the exclusions, the pool size, the retention and the zone.
        ports: The store, the set, the prober and the wall clock.
    """

    def __init__(self, config: SamplerConfig, ports: SamplerPorts) -> None:
        """Keep the configuration and the ports; no thread yet."""
        self._config = config
        self._ports = ports
        self._memory = _Memory(day_warned=DailyCap(config.tz))
        self._thread: threading.Thread | None = None
        self._refused: str | None = None
        self._ended_by: str | None = None

    def start(self, stop: StopSignal) -> None:
        """Run :meth:`run` on a daemon thread named ``wifi-sampler``.

        Args:
            stop: The signal that ends it.

        Raises:
            RuntimeError: The sampler's thread is still alive.
        """
        if self.alive:
            raise RuntimeError("the Wi-Fi sampler already runs")
        self._ended_by = None
        thread = threading.Thread(target=self._thread_body, args=(stop,), name="wifi-sampler", daemon=True)
        self._thread = thread
        thread.start()

    @property
    def alive(self) -> bool:
        """The thread :meth:`start` started is running."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def refused(self) -> str | None:
        """Why sampling is off until ``serve`` restarts: the store's refusal; ``None`` while it is not."""
        return self._refused

    @property
    def ended_by(self) -> str | None:
        """The exception that ended the latest thread :meth:`start` started; ``None`` while none did."""
        return self._ended_by

    def join(self, timeout_s: float) -> None:
        """Wait up to ``timeout_s`` seconds for the thread to end (at once when none was started)."""
        if self._thread is not None:
            self._thread.join(timeout_s)

    def run(self, stop: StopSignal) -> None:
        """Open the store, then run a round at every grid minute until ``stop`` is set.

        Args:
            stop: The signal that ends it, checked before each wait and before each probe starts.

        Raises:
            WifiStoreError: The store refused the open (busy past its timeout, damaged).
        """
        try:
            with self._ports.open_store() as store:
                self._sample(store, stop)
        except (DatabaseNewerError, SqliteTooOldError) as refusal:
            # Raised by the open only (a round catches every Exception): this store is not ours to
            # use, so sampling stays off for the run and the passes run on (design 7.3).
            self._refused = without_url_secrets(describe_exception(refusal))
            logger.error("Wi-Fi sampling is off until serve restarts: %s; the passes run on", self._refused)

    def _thread_body(self, stop: StopSignal) -> None:
        try:
            self.run(stop)
        except Exception as error:
            # Kept for the serve loop's error line, which starts a new thread at its next site pass.
            self._ended_by = without_url_secrets(describe_exception(error))

    def _sample(self, store: SamplerStore, stop: StopSignal) -> None:
        due = self._next_grid(self._ports.clock.now())
        while (ts := self._await(due, stop)) is not None:
            began_at = self._ports.clock.now()
            began = self._ports.monotonic()
            self._guarded_round(store, ts=ts, stop=stop)
            due = self._after_round(ts, ran_to=began_at + self._ports.monotonic() - began)

    def _next_grid(self, now: int) -> int:
        """The grid minute strictly after ``now``."""
        return now - now % self._config.interval_s + self._config.interval_s

    def _await(self, due: int, stop: StopSignal) -> int | None:
        """Wait for the wall clock to reach ``due``: the grid minute then current, or None on a stop."""
        clock = self._ports.clock
        while not stop.is_set():
            now = clock.now()
            if now >= due:
                # Past ``due`` after a forward jump: this minute, never the ones jumped over.
                return now - now % self._config.interval_s
            # A clock stepped back reads an earlier minute next: wait for that one, not an hour.
            due = self._next_grid(now)
            if stop.wait(due - now):
                return None
        return None

    def _after_round(self, ts: int, *, ran_to: float) -> int:
        """The next round's grid minute: the first after the round ended, skipping what it ran into.

        ``ran_to`` is the wall-clock time the round's own duration took it to. The minutes up to the
        wall clock beyond it were jumped over by a step, so only those up to it count as overrun.
        """
        now = self._ports.clock.now()
        overran_to = min(now, int(ran_to) + _READING_SLACK_S)
        skipped = (self._next_grid(overran_to) - ts) // self._config.interval_s - 1
        self._note_overrun(ts, skipped=max(0, skipped))
        return self._next_grid(now)

    def _note_overrun(self, ts: int, *, skipped: int) -> None:
        memory = self._memory
        if skipped:
            if memory.overrun_skipped is None:
                logger.warning(
                    "a sampling round ran past its minute: the round of %s ran into the next one; "
                    "rounds skip the minutes they run into (gaps) until one fits again",
                    self._minute(ts),
                )
                memory.overrun_skipped = 0
            memory.overrun_skipped += skipped
            return
        if memory.overrun_skipped is not None:
            logger.warning(
                "sampling rounds fit their minute again; %d sampling times were skipped while they overran",
                memory.overrun_skipped,
            )
            memory.overrun_skipped = None

    def _guarded_round(self, store: SamplerStore, *, ts: int, stop: StopSignal) -> None:
        try:
            self._round(store, ts=ts, stop=stop)
        except Exception as error:
            # A round never ends the thread: the next minute is sampled whatever broke this one.
            if self._first_this_hour(f"exception:{type(error).__name__}", ts):
                logger.error(
                    "a Wi-Fi sampling round failed (%s); the next round runs (logged at most once an hour)",
                    without_url_secrets(describe_exception(error)),
                )

    def _round(self, store: SamplerStore, *, ts: int, stop: StopSignal) -> None:
        speakers = self._read_set(store, ts)
        if speakers is None:
            return
        samples = self._probe(speakers, ts=ts, stop=stop)
        self._write(store, samples, ts)
        self._warn_refusals(samples, ts)
        if stop.is_set():
            # The stop waits for the running probes and their write only; retention is the next run's.
            return
        self._retain(store, ts)

    def _read_set(self, store: SamplerStore, ts: int) -> tuple[WifiSpeaker, ...] | None:
        """The speakers to probe, or None when the set could not be read (the round is skipped)."""
        try:
            stored = store.wifi_speakers()
        except WifiStoreError as error:
            self._warn_fault(error, ts, doing="reading the Wi-Fi set; the round is skipped")
            return None
        if stored.skipped and not self._memory.skipped_warned:
            self._memory.skipped_warned = True
            logger.warning(
                "the Wi-Fi set holds %d rows the sampler cannot use (an address or interface that does not "
                "parse); they are not sampled",
                stored.skipped,
            )
        exclude = self._config.exclude
        return tuple(
            speaker
            for speaker in stored.speakers
            if not excludes(exclude, device_id=speaker.device_id, name=speaker.name)
        )

    def _probe(self, speakers: Sequence[WifiSpeaker], *, ts: int, stop: StopSignal) -> list[Sample]:
        """Probe ``speakers`` on a pool of ``max_parallel``; after a stop no further probe starts.

        The samples come back in the order of ``speakers``; a speaker whose turn came after the
        stop has none.
        """
        probe = partial(self._probe_unless_stopped, ts=ts, stop=stop)
        with ThreadPoolExecutor(max_workers=self._config.max_parallel, thread_name_prefix="wifi-probe") as pool:
            return [sample for sample in pool.map(probe, speakers) if sample is not None]

    def _probe_unless_stopped(self, speaker: WifiSpeaker, *, ts: int, stop: StopSignal) -> Sample | None:
        # Checked as each probe is about to start, not once per batch: a queued probe after a stop
        # ends here at once, so the stop waits for the running probes only.
        if stop.is_set():
            return None
        return self._ports.prober.probe(speaker, ts=ts)

    def _write(self, store: SamplerStore, samples: Sequence[Sample], ts: int) -> None:
        if not samples:
            return
        try:
            written = store.write_round(samples)
        except WifiStoreError as error:
            self._warn_fault(error, ts, doing=f"writing the round of {self._minute(ts)}; the round is dropped")
            return
        self._warn_unstored(written.unstored, ts)
        if not written.ignored:
            self._memory.colliding = False
            return
        if self._memory.colliding:
            return
        self._memory.colliding = True
        logger.warning(
            "the round of %s met %d samples stored already (the wall clock stepped back); the samples "
            "measured first are kept, and this run of such rounds is not warned about again",
            self._minute(ts),
            written.ignored,
        )

    def _warn_unstored(self, unstored: Sequence[UnstoredReading], ts: int) -> None:
        for reading in unstored:
            if not self._memory.day_warned.first_today(f"unstored:{reading.device_id}:{reading.column}", ts):
                continue
            logger.warning(
                "the Wi-Fi probe of %s at %s read a %s past what the database can hold (a signed 64-bit "
                "integer); the sample is stored without that reading (warned once a day per speaker and reading)",
                reading.name,
                reading.ip,
                reading.column,
            )

    def _warn_refusals(self, samples: Sequence[Sample], ts: int) -> None:
        for sample in samples:
            if sample.ssh_outcome not in _REFUSALS:
                continue
            if not self._memory.day_warned.first_today(f"{sample.ssh_outcome}:{sample.device_id}", ts):
                continue
            if sample.ssh_outcome is SshOutcome.HOSTKEY:
                logger.warning(
                    "the Wi-Fi probe of %s at %s was refused: %s (warned once a day per speaker)",
                    sample.name,
                    sample.ip,
                    sample.error,
                )
                continue
            logger.warning(
                "the Wi-Fi probe of %s at %s: ssh refused: enable ssh on it or add it to [watchdog.wifi] "
                "exclude (ssh said: %s; warned once a day per speaker)",
                sample.name,
                sample.ip,
                sample.error,
            )

    def _retain(self, store: SamplerStore, ts: int) -> None:
        hour = ts // HOUR_S
        if self._memory.retained_hour == hour:
            return
        before = ts - self._config.retention_s
        try:
            for device_id in store.device_ids():
                store.prune(device_id, before=before)
            store.vacuum()
        except WifiStoreError as error:
            self._warn_fault(error, ts, doing="pruning the samples past their retention; the next round tries again")
            return
        self._memory.retained_hour = hour

    def _warn_fault(self, error: WifiStoreError, ts: int, *, doing: str) -> None:
        """Warn about a store fault, at most once per wall-clock hour per fault, naming what it means.

        Every fault has its text, so no fault's warning is lost to a missing entry:

        Examples:
            >>> set(_FAULT_TEXT) == set(StoreFault)
            True
        """
        if self._first_this_hour(f"fault:{error.fault}", ts):
            logger.warning(
                "Wi-Fi sampling failed %s: %s (%s); warned at most once an hour",
                doing,
                _FAULT_TEXT[error.fault],
                error.detail,
            )

    def _first_this_hour(self, key: str, ts: int) -> bool:
        """Whether ``key`` was not yet warned about in the wall-clock hour of ``ts``; marks it warned."""
        return self._memory.hour_warned.first_this_hour(key, ts)

    def _minute(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, self._config.tz).isoformat(timespec="minutes")
