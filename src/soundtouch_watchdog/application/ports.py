"""Application ports: callable Protocol definitions for adapter functions.

Each Protocol class defines a ``__call__`` method whose signature exactly
matches the corresponding adapter function.  Existing module-level functions
satisfy these protocols automatically via structural subtyping (PEP 544).

System Role:
    Sits between domain and adapters.  Infrastructure types (``Config``,
    ``EmailConfig``) are imported under ``TYPE_CHECKING`` only so that
    import-linter layer contracts remain satisfied at runtime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager
    from pathlib import Path

    from lib_layered_config import Config

    from ..adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
    from ..adapters.email.sender import EmailConfig
    from ..adapters.speaker.ssh import SpeakerShell
    from ..domain.clock_repair import ClockReading, ClockSetAttempt
    from ..domain.digest import Message
    from ..domain.enums import DeployTarget, OutputFormat
    from ..domain.notify import SendOutcome
    from ..domain.readings import BmxService, DeviceListing, DeviceRef, SpeakerReading, StoredRow, StreamProbe
    from ..domain.repair_types import AdoptAttempt, RepairWrite
    from ..domain.wedge_repair import PressAttempt
    from ..domain.wifi import RoundWritten, Sample, StoredWifiSet, WifiSetEntry, WifiSpeaker
    from ..domain.wifi_report import DayWindow, Reading, WifiReport
    from .accept import AcceptOutcome, AcceptRequest
    from .change_settings import SettingsDesk
    from .install_ports import InstallPorts
    from .live_status import ServedSite
    from .release_speaker import ReleaseOutcome, ReleaseRequest
    from .repair_command import RepairCommandOutcome, RepairCommandRequest
    from .repair_reset import ResetOutcome, ResetRequest
    from .sampler import Sampler
    from .self_check import StateAccess
    from .serve import ServeLoop
    from .site import SiteAccess
    from .state import StoredState
    from .wifi_report import WifiReporter


class GetConfig(Protocol):
    """Load layered configuration with application defaults."""

    def __call__(
        self, *, profile: str | None = ..., start_dir: str | None = ..., dotenv_path: str | None = ...
    ) -> Config: ...


class GetDefaultConfigPath(Protocol):
    """Return the path to the bundled default configuration file."""

    def __call__(self) -> Path: ...


class DeployConfiguration(Protocol):
    """Deploy default configuration to specified target layers."""

    def __call__(
        self,
        *,
        targets: Sequence[DeployTarget],
        force: bool = ...,
        profile: str | None = ...,
        set_permissions: bool | None = ...,
        dir_mode: int | None = ...,
        file_mode: int | None = ...,
        permission_overrides: Mapping[str, object] | None = ...,
    ) -> list[Path]: ...


class DisplayConfig(Protocol):
    """Display the provided configuration in the requested format."""

    def __call__(
        self, config: Config, *, output_format: OutputFormat = ..., section: str | None = ..., profile: str | None = ...
    ) -> None: ...


class SendEmail(Protocol):
    """Send an email using configured SMTP settings."""

    def __call__(
        self,
        *,
        config: EmailConfig,
        recipients: str | Sequence[str] | None = ...,
        subject: str,
        body: str = ...,
        body_html: str = ...,
        from_address: str | None = ...,
        attachments: Sequence[Path] | None = ...,
    ) -> bool: ...


class SendNotification(Protocol):
    """Send a simple plain-text notification email."""

    def __call__(
        self,
        *,
        config: EmailConfig,
        recipients: str | Sequence[str] | None = ...,
        subject: str,
        message: str,
        from_address: str | None = ...,
    ) -> bool: ...


class LoadEmailConfigFromDict(Protocol):
    """Load EmailConfig from a configuration dictionary."""

    def __call__(self, config_dict: Mapping[str, Any]) -> EmailConfig: ...


class InitLogging(Protocol):
    """Initialize lib_log_rich runtime with the provided configuration.

    ``dotenv_path`` is the ``.env`` the configuration was loaded with, or None for the nearest one;
    only its ``LOG_*`` lines reach the environment.
    """

    def __call__(self, config: Config, *, dotenv_path: str | None = None) -> None: ...


class CheckLoggingConfig(Protocol):
    """Refuse a configuration's logging settings as :class:`InitLogging` would, starting nothing.

    Raises ``ValueError`` for what ``InitLogging`` refuses; the running runtime is left alone.
    """

    def __call__(self, config: Config) -> None: ...


class ServiceReader(Protocol):
    """The AfterTouch service, read-only."""

    @property
    def base_url(self) -> str: ...
    def liveness(self) -> None: ...
    def version(self) -> str: ...
    def registry(self) -> tuple[BmxService, ...]:
        """The BMX registry's entries; raises ServiceUnavailableError naming why it cannot be read."""
        ...

    def devices(self) -> DeviceListing: ...
    def stored_rows(self, ip: str) -> tuple[StoredRow, ...] | None: ...


class SpeakerReader(Protocol):
    """One speaker, read-only."""

    def read(self, device: DeviceRef) -> SpeakerReading: ...

    def read_now_playing(self, device: DeviceRef) -> SpeakerReading:
        """Read only the speaker's id and what it plays (``info``, ``wedged``, ``playing``): the wedge step's read.

        A failure of an endpoint this read does not use cannot make the speaker unreachable here.
        """
        ...

    def read_clock(self, device: DeviceRef) -> ClockReading:
        """Read only the speaker's clock, stamped with the watchdog's wall time when the read ended."""
        ...


class ClockSetter(Protocol):
    """Sets a speaker's clock from a time server: the one clock-reset repair write.

    An attempt never raises for a failure: a server that does not answer, a speaker that cannot be
    reached or a deadline that passes is an attempt with a non-zero exit status and one line
    saying why. That line is the setter's to bound: one line, no control characters, short (the
    ssh setter keeps its last 200 characters), because the clock step logs it unbounded.
    """

    @property
    def call_budget_s(self) -> float:
        """The longest one :meth:`set_from` takes, everything included."""
        ...

    @property
    def sources_budget_s(self) -> float:
        """The longest one :meth:`sources` takes (it may ask this host for its default gateway)."""
        ...

    def sources(self) -> tuple[str, ...]:
        """The time servers to try, in order, each once, within :attr:`sources_budget_s`.

        Empty when there is none to try: the repair step then sends nothing and keeps no record.
        """
        ...

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Set the clock of the speaker at ``ip`` from ``source`` once, within :attr:`call_budget_s`.

        ``source`` must be one :meth:`sources` returned: a setter may put it into a command on the
        speaker unchecked, and :meth:`sources` returns only names it can stand behind (the ssh
        setter: the configured servers, checked at load, and a gateway address its own pattern read).
        """
        ...


class RepairWriter(Protocol):
    """Adopts a speaker's own preset into its account's stored copy: the one account repair write.

    An attempt never raises for a failure: a refusal, an HTTP error, a service that cannot be
    reached or a deadline that passes is an attempt that did not succeed, with one line saying why.
    """

    @property
    def call_budget_s(self) -> float:
        """The longest one :meth:`adopt` takes, everything included."""
        ...

    def adopt(self, write: RepairWrite) -> AdoptAttempt:
        """Send ``write`` to the service once, within :attr:`call_budget_s`."""
        ...


class PresetStorer(Protocol):
    """Writes one preset to a speaker's own button with its ``storePreset``: the one short repair write.

    The speaker then hands the preset to its account, which carries it to the stored copy and, as
    the share allows, to the account's other speakers. An attempt never raises for a failure: a
    refusal, an HTTP error, a speaker that cannot be reached or a deadline that passes is an
    attempt that did not succeed, with one line saying why, told apart as an adopt's failures are.
    """

    @property
    def call_budget_s(self) -> float:
        """The longest one :meth:`store` takes, everything included."""
        ...

    def store(self, write: RepairWrite) -> AdoptAttempt:
        """Send ``write`` to its speaker once, within :attr:`call_budget_s`."""
        ...


class KeyPresser(Protocol):
    """Presses a speaker's POWER key, press then release: the one wedge repair action.

    An attempt never raises for a failure: a refusal, an HTTP error, a speaker that cannot be
    reached or a deadline that passes is an attempt that did not succeed, with one line saying why.
    """

    @property
    def call_budget_s(self) -> float:
        """The longest one :meth:`press_power` takes, press and release included."""
        ...

    def press_power(self, device: DeviceRef) -> PressAttempt:
        """Press POWER on ``device`` once, within :attr:`call_budget_s`."""
        ...


class StreamProber(Protocol):
    """Probe one stream URL."""

    def probe(self, url: str) -> StreamProbe: ...


class Notifier(Protocol):
    """One way of reaching the owner (email, ntfy).

    A notifier never raises for a delivery failure: a server that refuses, a connection that
    fails or a deadline that passes is a failed :class:`~soundtouch_watchdog.domain.notify.SendOutcome`
    whose reason holds no secret. Only a programming error raises. A configuration that cannot
    send is no notifier at all: the composition root does not build one over it.
    """

    @property
    def name(self) -> str:
        """Stable and unique among the notifiers: it keys the health and names ``notifier:<name>``."""
        ...

    @property
    def budget_s(self) -> float:
        """The longest one :meth:`send` takes, everything included; ``serve`` gives a delivery this much."""
        ...

    def send(self, message: Message, *, within_s: float | None = None) -> SendOutcome:
        """Send ``message`` once, within the notifier's own deadline, and say what happened.

        Args:
            message: What to send.
            within_s: The longest this send may take when that is less than :attr:`budget_s`: what
                an earlier send of the same pass left of it. ``None`` for the whole budget.
        """
        ...


class Heartbeat(Protocol):
    """The dead-man ping: tells a monitoring service the watchdog is alive and can alert (plan decision 8).

    ``serve`` pings after every pass whose message, if it had one, was delivered and recorded, so
    a watchdog that cannot alert also stops pinging and the monitoring service raises the alarm.
    A ping never raises for a failure: it is a failed outcome whose reason names neither the URL
    nor any part of it (the URL is a secret). There is no retry: the next pass pings again.
    """

    @property
    def budget_s(self) -> float:
        """The longest one :meth:`beat` takes, everything included; ``serve`` gives a pass this much more."""
        ...

    def beat(self) -> SendOutcome:
        """Ping once, within the budget, and say what happened."""
        ...


class Clock(Protocol):
    """The watchdog's clock, epoch seconds."""

    def now(self) -> int: ...


class Now(Protocol):
    """The current time in epoch seconds: a :class:`Clock`'s reading, as a callable service."""

    def __call__(self) -> int: ...


class OpenSite(Protocol):
    """Open the connections one pass needs, and close them afterwards."""

    def __call__(self, settings: WatchdogSettings) -> AbstractContextManager[SiteAccess]: ...


class StateStore(Protocol):
    """The one way to the state file: ``load`` and ``save`` happen under its lock, ``snapshot`` without.

    The lock is an OS lock on a separate ``<state file>.lock``, released by the OS when its holder
    dies. ``serve`` holds it across a whole pass (read, fold, promote, save) and waits for it no
    longer than its bound (the pass deadline scaled to the site it knows, plus ``intervals.lock_wait_margin_s``:
    :func:`~.pass_guard.lock_wait_bound`), skipping the pass past it; ``accept`` waits too (a dry
    run exactly like a saving run), but is told when it has to (``on_wait``) so it can say so, and
    may bound the wait. ``load`` and ``save`` refuse outside the lock
    (:class:`~soundtouch_watchdog.domain.errors.StateLockNotHeldError`).

    :meth:`snapshot` is the one reader without the lock (``self-check``; in M3 the ``repair``
    command's first read before its quiet wait): it never waits for a pass and changes nothing,
    not even what ``load`` would convert or repair, so it may show a pass mid-way at its last
    save. The one write ``serve``'s store makes on the file itself, its replace (a ``save``, and the
    fresh state ``load`` writes over a corrupt file), swaps the directory entry, which a reader
    holding the file open never stops. Nor does a snapshot ever find the file missing because
    ``serve`` is recovering it: the corrupt bytes are copied aside first and the fresh state then
    replaces them in one step.

    Only a store opened with ``create`` (``serve``'s) makes the directory and the file; any other
    refuses a missing one (:class:`~soundtouch_watchdog.domain.errors.StateFileMissingError`), and
    one another user owns
    (:class:`~soundtouch_watchdog.domain.errors.StateFileForeignOwnerError`), and one this user
    may not reach, that is a directory, whose name the system refuses or whose path it cannot
    follow, or that can never exist because a part of its path is a file
    (:class:`~soundtouch_watchdog.domain.errors.StateFileUnreadableError`), before it locks or
    reads anything, so it leaves no lock file behind either. A corrupt file is copied aside and
    replaced by a fresh state only by ``serve``'s store, which records the copy in the state it writes
    (:attr:`StoredState.corrupt_notice`) so that every later load, by any process and after any
    restart, returns it until a caller clears it and saves; any other store refuses a corrupt
    file (:class:`~soundtouch_watchdog.domain.errors.StateFileCorruptError`) and leaves it for
    ``serve``.

    Every writer must run as the user ``serve`` runs as (``install-service`` sets both up that
    way): a save leaves a 0o600 file owned by the saving user, which no other user can read.
    """

    @property
    def path(self) -> Path:
        """The state file."""
        ...

    def lock(
        self, *, timeout_s: float | None = ..., on_wait: Callable[[Path], None] | None = ...
    ) -> AbstractContextManager[None]:
        """Hold the state lock for the ``with`` block.

        Args:
            timeout_s: Seconds to wait for another holder; ``None`` waits as long as it takes.
            on_wait: Called once, with the lock file, when the lock is held elsewhere and the
                caller has to wait; never called when the lock is free.

        Raises:
            StateLockTimeoutError: The lock stayed held for ``timeout_s``.
            StateFileMissingError: The state file (or its directory) is missing and this store
                may not create it.
            StateFileForeignOwnerError: This store may not create the state file and another
                user owns it (POSIX).
            StateFileUnreadableError: This user may not reach the state file (its directory
                refuses this user) or read it, it is a directory, or the system refuses its name; whichever
                store this is, as no store could use it.
        """
        ...

    def check_path(self) -> None:
        """Refuse, touching nothing, a state path this store could never use.

        ``serve`` asks it once at start, so that a state path no pass could use ends it with a
        refusal instead of failing every pass. A missing file is no problem for ``serve``'s store,
        which creates it; any other store refuses here what its :meth:`lock` would refuse.

        Raises:
            StateFileMissingError: The state file (or its directory) is missing and this store
                may not create it.
            StateFileForeignOwnerError: This store may not create the state file and another
                user owns it (POSIX).
            StateFileUnreadableError: This user may not reach or read the state file, it is a
                directory, or the system refuses its name.
        """
        ...

    def load(self) -> StoredState:
        """The stored state; see the class for a missing or corrupt file.

        Raises:
            StateLockNotHeldError: Called outside :meth:`lock`.
            StateFileMissingError: The file is missing and this store may not create it.
            StateFileCorruptError: The file is corrupt and this store may not replace it.
        """
        ...

    def save(self, state: StoredState) -> None:
        """Replace the stored state atomically: a crash leaves the old file or the new, never half.

        Raises:
            StateLockNotHeldError: Called outside :meth:`lock`.
        """
        ...

    def snapshot(self) -> StoredState:
        """The stored state as the file holds it now, read WITHOUT the lock; nothing is written.

        No lock (and no lock file), no temporary-file sweep, and a corrupt file is left exactly
        as it is, whichever store this is (``serve``'s included).

        Raises:
            StateFileMissingError: The file (or its directory) is missing.
            StateFileForeignOwnerError: Another user owns the file (POSIX).
            StateFileUnreadableError: This user may not reach or read the file, it is a directory,
                or the system refuses its name.
            StateFileCorruptError: The file is corrupt.
        """
        ...


class SampleReader(Protocol):
    """The stored samples as the daily Wi-Fi report reads them."""

    def wifi_set_ids(self) -> frozenset[str]:
        """The speakers in the Wi-Fi set: those sampling measures now.

        Raises:
            WifiStoreError: The read was refused.
        """
        ...

    def device_ids(self) -> tuple[str, ...]:
        """The speakers that have samples.

        Raises:
            WifiStoreError: The read was refused.
        """
        ...

    def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
        """One speaker's samples from ``since`` up to but not including ``until``, oldest first, one at a time.

        Raises:
            WifiStoreError: The read was refused, at its start or on a later row, or a row is damaged.
        """
        ...


class OpenSamples(Protocol):
    """Open the stored samples for reading; nothing is created or migrated.

    Raises:
        DatabaseMissingError: No sample was ever stored.
        DatabaseNewerError: A newer release wrote the file.
        DatabaseOlderError: ``serve`` has not migrated the file yet.
        SqliteTooOldError: The linked SQLite is older than the store's floor.
        WifiStoreError: The database refused the open.
    """

    def __call__(self) -> AbstractContextManager[SampleReader]: ...


class MakeWifiReporter(Protocol):
    """Make what builds the daily Wi-Fi report, reading the database at ``db_path``."""

    def __call__(self, settings: WatchdogSettings, /, *, db_path: Path) -> WifiReporter: ...


class OpenSettings(Protocol):
    """What tells and changes the settings of this configuration, stored beside its state file."""

    def __call__(self, settings: WatchdogSettings, /) -> SettingsDesk: ...


class BuildWifiReport(Protocol):
    """The Wi-Fi report over ``windows``, from the samples ``serve`` stored beside the state file."""

    def __call__(self, settings: WatchdogSettings, /, *, windows: Sequence[DayWindow]) -> WifiReport: ...


class AccessPointNames(Protocol):
    """Find names for radio addresses on this host's own network."""

    @property
    def budget_s(self) -> float:
        """The longest one lookup can take, in seconds."""
        ...

    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        """A name per radio address, for those that have one; never an error.

        Args:
            radios: The radio addresses, in lower case.
            near: Addresses of the speakers, which say which network to ask.
        """
        ...


class ProbeStateAccess(Protocol):
    """Prove whether this user may write the state at ``path``, without writing the state.

    A uniquely named file is created in the state directory and removed (``os.access`` does not
    answer for ACLs or every platform), and the state file is opened for writing and closed
    untouched. A refusal is an answer, never an exception; so is a probe file that could not be
    removed, which the answer names (and the next probe removes first).
    """

    def __call__(self, path: Path) -> StateAccess: ...


class Which(Protocol):
    """Find the program ``name`` as this user's ``PATH`` finds it; ``None`` when it finds none.

    A name with a directory in it is judged as it stands: there and executable, or ``None``.
    """

    def __call__(self, name: str, /) -> str | None: ...


class WhoRuns(Protocol):
    """Name who runs this command, for its log line and its output: a name, never proof of identity."""

    def __call__(self) -> str: ...


class MakeInstallPorts(Protocol):
    """Every side effect of ``install-service`` and the host facts it decides on, built when it runs.

    Built on demand rather than with the services: no other command asks the host whether it is
    root, and a test hands its own doubles.
    """

    def __call__(self) -> InstallPorts: ...


class OpenStateStore(Protocol):
    """The state store at the state file the settings name; ``create`` only for ``serve``."""

    def __call__(self, settings: WatchdogSettings, *, create: bool) -> StateStore: ...


class RunAccept(Protocol):
    """One ``accept`` with the real adapters over ``store``, which may not create the state file.

    The caller opens the store (``open_state_store(settings, create=False)``) so it can name the
    state file before anything is read. The read, the deadline budget and the lock-wait bound
    come from the settings.
    """

    def __call__(self, settings: WatchdogSettings, *, store: StateStore, request: AcceptRequest) -> AcceptOutcome: ...


class RunRepair(Protocol):
    """One ``repair`` over ``store``, which may not create the state file.

    The pass's settings, the deadline budget and the lock-wait bound come from the settings; the
    writer only when the account repair is live and the request is no dry run.
    """

    def __call__(
        self, settings: WatchdogSettings, *, store: StateStore, request: RepairCommandRequest
    ) -> RepairCommandOutcome: ...


class RunRepairReset(Protocol):
    """One ``repair-reset`` over ``store``, which may not create the state file.

    The deadline budget and the lock-wait bound come from the settings, as ``accept`` has them.
    """

    def __call__(self, settings: WatchdogSettings, *, store: StateStore, request: ResetRequest) -> ResetOutcome: ...


class RunReleaseSpeaker(Protocol):
    """One ``release-speaker`` over ``store``, which may not create the state file.

    The deadline budget and the lock-wait bound come from the settings, as ``repair-reset`` has them.
    """

    def __call__(self, settings: WatchdogSettings, *, store: StateStore, request: ReleaseRequest) -> ReleaseOutcome: ...


class ConfiguredNotifiers(Protocol):
    """The notifiers the configuration makes, email first; empty when it makes none."""

    def __call__(self, *, email: EmailConfig, settings: WatchdogSettings) -> tuple[Notifier, ...]: ...


class BuildServeLoop(Protocol):
    """The serve loop over the site and the state file the settings name.

    It sends through ``notifiers``, and its store is ``serve``'s: it creates the state file.
    """

    def __call__(self, settings: WatchdogSettings, *, notifiers: Sequence[Notifier]) -> ServeLoop: ...


class MakeClockSetter(Protocol):
    """Build the clock setter ``serve`` repairs through, or ``None`` when the clock repair is not live.

    Its ssh runs through ``speaker_shell``, the one speaker shell ``serve`` holds for every ssh it runs.
    """

    def __call__(self, settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None: ...


class MakeSampler(Protocol):
    """Build the Wi-Fi sampler ``serve`` runs, for settings that switch sampling on.

    Its probes' ssh runs through ``speaker_shell``, the one speaker shell ``serve`` holds for every
    ssh it runs; its thread opens the database at ``db_path``; ``clock`` is the wall clock its grid
    is read on.
    """

    def __call__(
        self, settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock
    ) -> Sampler: ...


class StatusListener(Protocol):
    """What answers other programs on this host while ``serve`` runs."""

    def open(self) -> None:
        """Answer from now on, on threads of its own; raises when it cannot, and may then be called again."""
        ...

    def close(self) -> None:
        """Answer nobody any more; called once at the end, also when :meth:`open` raised."""
        ...


class MakeStatusListener(Protocol):
    """Build what answers other programs, or ``None`` where the settings leave none.

    It shows what ``serve`` puts on the board of ``served``, reads the Wi-Fi samples beside the state file, which it
    opens only while sampling is on, and keeps changed settings there.
    """

    def __call__(self, settings: WatchdogSettings, /, *, served: ServedSite, clock: Clock) -> StatusListener | None: ...


class MakeRepairWriter(Protocol):
    """Build the writer ``serve`` adopts presets through, or ``None`` when the account repair is not live."""

    def __call__(self, settings: WatchdogSettings, /) -> RepairWriter | None: ...


class MakePresetStorer(Protocol):
    """Build the storer ``serve`` stores a speaker's preset through, or ``None`` when the short repair is not live."""

    def __call__(self, settings: WatchdogSettings, /) -> PresetStorer | None: ...


class MakeKeyPresser(Protocol):
    """Build the presser ``serve`` presses POWER through, or ``None`` when the wedge repair is not live."""

    def __call__(self, settings: WatchdogSettings, /) -> KeyPresser | None: ...


class MakeHeartbeat(Protocol):
    """The heartbeat to ping through, for settings that name a heartbeat URL."""

    def __call__(self, settings: HeartbeatSettings, /) -> Heartbeat: ...


class LoadWatchdogSettings(Protocol):
    """Parse the ``[watchdog]`` section of the layered configuration."""

    def __call__(self, config_dict: Mapping[str, Any]) -> WatchdogSettings: ...


class SampleSink(Protocol):
    """Where the sampler writes its rounds, and prunes them by retention.

    Each method is its own transaction; a refused one raises
    :class:`~soundtouch_watchdog.domain.errors.WifiStoreError` naming its fault (busy, full,
    damaged, other) and leaves nothing half-written.
    """

    def write_round(self, samples: Sequence[Sample]) -> RoundWritten: ...

    def prune(self, device_id: str, *, before: int) -> int: ...

    def vacuum(self) -> None: ...

    def device_ids(self) -> tuple[str, ...]: ...


class WifiSetStore(Protocol):
    """The set of Wi-Fi speakers: written by a site pass, read by the sampler every round.

    A write marks every entry's speaker seen; a speaker that answered takes its address from every
    other row there, and a row is retired once no write saw it for over ``SET_RETIRE_AFTER_S`` and
    the last ``SET_RETIRE_AFTER_PASSES`` writes in a row missed it.
    A refused read or write raises :class:`~soundtouch_watchdog.domain.errors.WifiStoreError`
    naming its fault (busy, full, damaged, other); a refused write leaves the set as it was.
    """

    def wifi_speakers(self) -> StoredWifiSet: ...

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None: ...


class SamplerStore(SampleSink, WifiSetStore, Protocol):
    """The database as the sampler's thread uses it: its rounds, its retention and the Wi-Fi set.

    The sampler opens it on its own thread and closes it when it ends (an ``sqlite3`` connection
    may only be used by the thread that opened it).
    """


class WifiProber(Protocol):
    """Probes one speaker's Wi-Fi link once: the sampler's view of ``adapters/speaker/wifi_probe.py``."""

    def probe(self, speaker: WifiSpeaker, *, ts: int) -> Sample:
        """Probe ``speaker`` and build its sample for the grid minute ``ts``; never raises for its failure."""
        ...


__all__ = [
    "BuildServeLoop",
    "CheckLoggingConfig",
    "Clock",
    "ClockSetter",
    "ConfiguredNotifiers",
    "DeployConfiguration",
    "DisplayConfig",
    "GetConfig",
    "GetDefaultConfigPath",
    "Heartbeat",
    "InitLogging",
    "KeyPresser",
    "LoadEmailConfigFromDict",
    "LoadWatchdogSettings",
    "MakeClockSetter",
    "MakeHeartbeat",
    "MakeInstallPorts",
    "MakeKeyPresser",
    "MakePresetStorer",
    "MakeRepairWriter",
    "MakeSampler",
    "Notifier",
    "Now",
    "OpenSettings",
    "OpenSite",
    "OpenStateStore",
    "PresetStorer",
    "ProbeStateAccess",
    "RepairWriter",
    "RunAccept",
    "RunReleaseSpeaker",
    "RunRepair",
    "RunRepairReset",
    "SampleSink",
    "SamplerStore",
    "SendEmail",
    "SendNotification",
    "ServiceReader",
    "SpeakerReader",
    "StateStore",
    "StreamProber",
    "Which",
    "WhoRuns",
    "WifiProber",
    "WifiSetStore",
]
