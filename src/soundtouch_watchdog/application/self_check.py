"""``self-check``: can THIS user, with THIS configuration, run ``serve``, and what does its state say?

``install-service`` runs it as the service's user to verify an install, and the owner runs it to
see whether the watchdog is alive. So it judges the user it runs as, and changes nothing that
``serve`` relies on:

* The state is read without the state lock (:meth:`~.ports.StateStore.snapshot`): it never waits
  for a pass, never writes and never moves a corrupt file aside; a corrupt file is reported and
  left for ``serve``. A state file that is missing, that another user owns or that this user may
  not reach is refused exactly as ``accept`` refuses it (plan decision 6), and nothing else of the
  state is checked then: no lock file is made for a user ``serve`` does not run as. A missing
  file has its own kind (``state-missing``), since before ``serve``'s first start it is expected:
  ``install-service`` tells it from every other refusal by that kind.
* Whether another process holds the state lock is probed once without waiting (a ``serve`` pass,
  or an ``accept``): it is reported, never waited for. A free lock is taken and let go at once,
  which also proves this user can make and open the lock file; a pass starting in that moment
  waits for it no longer than the probe lasts. When the state file changed between the snapshot
  and the probe (someone removed it, or replaced it with another user's), the lock and the rights
  are not probed, and the snapshot's finding stands. ``serve`` itself never makes the file vanish:
  it replaces a corrupt one in one step.
* Whether this user may write the state is proven without writing it
  (:class:`~.ports.ProbeStateAccess`): a uniquely named file is created in the state directory and
  removed, and the state file is opened for writing and closed untouched. A state file this user
  may not write is no problem: a save replaces it through the directory. A probe file that could
  not be removed is a problem naming it.
* While the clock repair is live (``serve`` then sets reset clocks over ssh) or Wi-Fi sampling is
  on (``serve`` then logs in to the Wi-Fi speakers over ssh), whether this user finds the ssh
  program and the ``ssh-keygen`` that goes with it (:class:`~.ports.Which`), naming what needs
  them; otherwise neither is looked for, as ``serve`` never runs them then. A missing
  ``ssh-keygen`` is a problem only while sampling is on: without it every ssh call is a first
  contact and runs alone, which makes the sampler's probes wait for each other, while the clock
  repair runs one call at a time anyway. With sampling off it is a warning in the log, so a
  configuration a release before sampling accepted never fails ``install-service`` over it.
* What the state says: the last completed pass and its age against the site interval, a failing
  streak and whether it was reported, a corrupt notice no message carried yet (the state file's,
  and the Wi-Fi sample database's, each its own problem kind), the alert keys that
  are alerting, the notifiers that keep failing, and the account repair: whether it is latched off
  for the site, a repair the state holds as in progress, and the speakers a repair still waits to
  judge. A repair in progress is shown as the file holds it: only a holder of the state lock turns
  it ``interrupted`` (the next pass), and ``self-check`` holds the lock only for its probe, which
  never loads the state. Each repair kind's effective mode comes from the configuration. None of
  these is a problem: a latch and an interrupted repair were already told to the owner by the
  messages, and ``serve`` runs with either.
* While the short repair is listed, the presence history its restore from the other speakers reads
  (:mod:`~..domain.presence`): how many speakers some pass saw holding a button, for how many a
  button lost from the speaker and its copy could be restored from the peers now (by the repair's
  own rule, :func:`~..domain.presence.restore_by_speaker`) and why not for the others, and since
  when every answering speaker has answered, so a history that is not growing, or one the restore
  can never use, shows. None of it is a problem, in any state: what it shows is a condition of the
  site (speakers off, holding no preset, alone on their account, holding different sets), which no
  install or restart can change, so it must not fail ``install-service``.

Every problem found is listed; the verdict is the most severe of them.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, assert_never

from ..domain.account_repair import OpenPress, OpenRepair, WedgeEntry
from ..domain.baseline import ACCOUNT_ENDING_CHARS
from ..domain.errors import (
    StateFileCorruptError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
    StateLockTimeoutError,
)
from ..domain.presence import PeerRestore, restore_by_speaker
from ..domain.text import exception_text
from .settings_store import StoredSettings
from .watch_pass import fallback_devices, pass_ending_width

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from ..domain.account_repair import AccountRepairs, LatchWords, RepairLatch
    from ..domain.findings import FindingKind
    from ..domain.notify import NotifierStreak
    from ..domain.readings import DeviceRef
    from ..domain.repair_types import RepairMode
    from .ports import ProbeStateAccess, StateStore, Which
    from .state import CorruptNotice, FailingPasses, StoredState

__all__ = [
    "LOOKUP_UNANSWERED",
    "AccountRepairState",
    "LockProbe",
    "Problem",
    "ProblemKind",
    "SelfCheckConfig",
    "SelfCheckReport",
    "SelfCheckVerdict",
    "ShortPresence",
    "SshNeed",
    "SshUse",
    "StateAccess",
    "StateSummary",
    "run_self_check",
    "state_refusal",
]

logger = logging.getLogger(__name__)

#: The kind a refusal names a name lookup the resolver could not answer now with, problem by
#: problem beside the others (``error.problems`` of the envelope): ``self-check`` refused for a
#: missing state file beside it names ``state-missing`` and this, so ``install-service`` can tell
#: a fresh install whose lookup did not answer (could not tell) from a real problem.
LOOKUP_UNANSWERED = "lookup-unanswered"
# What the snapshot refuses as configuration (exit 78): a missing file, and one this user may not use.
_REFUSALS = (StateFileMissingError, StateFileForeignOwnerError, StateFileUnreadableError)


class LockProbe(StrEnum):
    """What the one try at the state lock found."""

    FREE = "free"
    HELD = "held"
    UNAVAILABLE = "unavailable"
    #: The state file changed between the snapshot and the lock probe (someone removed it, or
    #: replaced it with another user's), so the lock was not tried; the snapshot's finding stands.
    NOT_PROBED = "not-probed"


class ProblemKind(StrEnum):
    """What kind of problem ``self-check`` found; the JSON envelope names it."""

    NO_NOTIFIER = "no-notifier"
    #: No state file: ``serve`` has not created it yet, or this user's configuration names another.
    STATE_MISSING = "state-missing"
    #: A state file that is there but refused: another user's, unreachable, or not a file.
    STATE_REFUSED = "state-refused"
    STATE_CORRUPT = "state-corrupt"
    LOCK_UNAVAILABLE = "lock-unavailable"
    DIRECTORY_NOT_WRITABLE = "state-directory-not-writable"
    PROBE_FILE_LEFT = "probe-file-left"
    NONE_COMPLETED = "no-pass-yet"
    LAST_COMPLETED_STALE = "last-pass-stale"
    PASSES_FAILING = "passes-failing"
    CORRUPT_NOT_REPORTED = "corrupt-not-reported"
    #: A damaged Wi-Fi sample database serve's start moved aside that no message has reported yet.
    DB_CORRUPT_NOT_REPORTED = "db-corrupt-not-reported"
    NOTIFIER_FAILING = "notifier-failing"
    #: Every message is switched off for every configured notifier: serve would send nothing.
    SENDS_NOTHING = "sends-nothing"
    #: The clock repair is live or Wi-Fi sampling is on, but this user finds no program by the ssh's
    #: name; or sampling is on and it finds no ssh-keygen beside that ssh.
    SSH_MISSING = "ssh-missing"


class SshNeed(StrEnum):
    """What in ``serve`` runs ssh, as a problem names it."""

    CLOCK_REPAIR = "the clock repair"
    WIFI_SAMPLING = "Wi-Fi sampling"

    @property
    def state(self) -> str:
        """The state that makes it run ssh: what the ``ssh-missing`` problem names first.

        Examples:
            >>> SshNeed.CLOCK_REPAIR.state, SshNeed.WIFI_SAMPLING.state
            ('the clock repair is live', 'Wi-Fi sampling is on')
        """
        match self:
            case SshNeed.CLOCK_REPAIR:
                return f"{self.value} is live"
            case SshNeed.WIFI_SAMPLING:
                return f"{self.value} is on"
            case _:
                assert_never(self)

    @property
    def loss(self) -> str:
        """What ``serve`` cannot do without ssh.

        Examples:
            >>> SshNeed.WIFI_SAMPLING.loss
            "sample the speakers' Wi-Fi"
        """
        match self:
            case SshNeed.CLOCK_REPAIR:
                return "set a reset clock"
            case SshNeed.WIFI_SAMPLING:
                return "sample the speakers' Wi-Fi"
            case _:
                assert_never(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class SshUse:
    """The ssh program ``serve`` runs, and what runs it.

    Attributes:
        binary: The ssh program as configured: a name looked up on ``PATH``, or an absolute path.
        needed_by: What runs it, in a fixed order (the clock repair first); never empty, since
            nothing running ssh is no use at all (``None`` in :class:`SelfCheckConfig`).
        keygen: The ``ssh-keygen`` the speaker shell asks whether a speaker is in ``known_hosts``
            (the one beside ``binary`` when that is a path). Named by whoever builds this from the
            settings, as that rule lives in the speaker shell's adapter, which this layer cannot
            import.
    """

    binary: str
    needed_by: tuple[SshNeed, ...]
    keygen: str


class SelfCheckVerdict(StrEnum):
    """The most severe thing found: the command's exit code follows it."""

    OK = "ok"
    PROBLEMS = "problems"
    STATE_UNREADABLE = "state-unreadable"
    CONFIG = "config"


@dataclass(frozen=True, slots=True)
class Problem:
    """One problem, in one line naming what to look at.

    Attributes:
        kind: What kind of problem.
        message: What was found.
        notifier: The notifier a ``notifier-failing`` problem is about; ``None`` for every other kind.
    """

    kind: ProblemKind
    message: str
    notifier: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StateAccess:
    """Whether this user may write the state, proven without writing it.

    Attributes:
        directory_writable: A file could be created (and removed again) in the state directory,
            as every save creates its temporary file there.
        file_writable: The state file could be opened for writing. A save replaces the file
            through the directory, so ``False`` does not stop ``serve`` from saving.
        leftover_probes: Probe files that could not be removed, this one's or an earlier one's;
            each stays in the state directory until a later check removes it.
    """

    directory_writable: bool
    file_writable: bool
    leftover_probes: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class SelfCheckConfig:
    """What ``self-check`` judges against, from the configuration.

    Attributes:
        notifiers: The names of the notifiers the configuration makes.
        health_notifiers: The notifiers watched for health: those carrying any message
            (:meth:`~.routing.MessageRouting.heard_from`). A silent notifier's stored streak
            raises no problem.
        heartbeat: A dead-man heartbeat URL is configured.
        site_pass_s: The site interval the last pass's age is judged against.
        stale_after_site_intervals: How many site intervals old the last completed pass may be
            before it is stale: older than that, at least one regular pass was missed, since a pass
            starts one interval after the last one started and ends within its deadline.
        no_notifier: What to say when ``notifiers`` is empty: which settings make one. It names
            the configuration's own keys, so the configuration's side supplies it, and ``serve``
            refuses to start in the same words.
        sends_nothing: Every message is switched off for every configured notifier
            (:attr:`~.routing.MessageRouting.sends_nothing`), in the configuration too.
        sends_nothing_message: What to say then; names the configuration's own keys, so the
            configuration's side supplies it.
        changes_send_nothing: Only the changes of ``stored_settings`` switch every message off.
            Shown, never a problem, as they are.
        ssh: The ssh program ``serve`` runs and what runs it, while the clock repair is live or
            Wi-Fi sampling is on; ``None`` while neither, when ``serve`` runs no ssh.
        repair_modes: Each kind repair acts on, with its effective mode; empty while repair is off.
        paused_repairs: The kinds the configuration has repaired and a changed setting pauses. Shown,
            never a problem.
        account_ending_chars: How many last characters of an account id the report shows.
        latch_words: What the site latch stops, as the configured kinds name it.
        short_listed: The short repair is listed, a dry run included
            (:attr:`~..domain.account_repair.AccountRepairPolicy.repairs_shorts`, what the pass keeps presence
            by): the report then shows the presence history.
        status_socket: ``serve`` answers other programs on this host.
        status_socket_path: Where, as the settings name it; ``None`` when they leave it to the
            directory systemd makes for the service, which only the service itself is told.
        stored_settings: What was changed at run time, which ``serve`` puts over the configuration;
            ``None`` when this user cannot read it. Shown, never a problem: a problem would let a
            changed setting undo an update (``install-service`` runs this check).
    """

    notifiers: tuple[str, ...]
    health_notifiers: tuple[str, ...]
    heartbeat: bool
    site_pass_s: int
    stale_after_site_intervals: int
    no_notifier: str
    sends_nothing: bool
    sends_nothing_message: str
    changes_send_nothing: bool = False
    ssh: SshUse | None = None
    repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ()
    paused_repairs: tuple[FindingKind, ...] = ()
    account_ending_chars: int = ACCOUNT_ENDING_CHARS
    latch_words: LatchWords
    short_listed: bool = False
    status_socket: bool = False
    status_socket_path: Path | None = None
    stored_settings: StoredSettings | None = field(default_factory=StoredSettings)


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairState:
    """The account repair as the state file holds it, read without the lock and changed in nothing.

    Attributes:
        latch: Why account repair is latched off for the site; ``None`` while it is not.
        in_progress: Every repair the file holds as in progress, in account order: one a lock
            holder is running now, or one a process was stopped in, which the next pass latches.
        pending: Every repair with speakers still to judge, in account order.
        presses: Every POWER press the file holds as in progress, in device id order: one a lock
            holder is running now, or one a process was stopped in, which the next pass latches.
        held: Every speaker a POWER press did not clear, in device id order: the watchdog will not
            press it again until a person releases it with ``release-speaker``. Read only:
            self-check releases nothing.
        ending_width: How many last characters of an account id the report shows: one width for
            every account it names, sized over every account the state holds as a pass sizes it
            (:func:`~.watch_pass.pass_ending_width`), never shorter than the configured ending.
    """

    latch: RepairLatch | None = None
    in_progress: tuple[OpenRepair, ...] = ()
    pending: tuple[OpenRepair, ...] = ()
    presses: tuple[OpenPress, ...] = ()
    held: tuple[WedgeEntry, ...] = ()
    ending_width: int = ACCOUNT_ENDING_CHARS


@dataclass(frozen=True, slots=True, kw_only=True)
class ShortPresence:
    """The short repair's presence history as the state file holds it: whether it grows, and is usable.

    Attributes:
        kept: A pass kept presence: one with ``short`` listed, as a pass without it keeps none.
        speakers: Every speaker a presence or a last-known-good names (a pass keeps presence for
            each one it read or a last-known-good names).
        seen_holding: How many of them some pass saw holding a button.
        restore: Per speaker, in device id order, whether a button lost from it and its copy could
            be restored from its peers now as presence stands, else the first condition that fails
            (:func:`~..domain.presence.restore_by_speaker`; its peers are the other speakers the
            file places on its account, by their last-known-good or an account view).
        answering: How many of them the latest pass read answering, in a run of answering passes.
        answering_since: When the newest of those runs began, so every one of them has answered
            since; the restore from peers needs each peer to have answered since the button was
            last held. ``None`` while none answers.
        last_held_at: The latest pass that saw any of them holding a button; ``None`` while none did.
    """

    kept: bool
    speakers: int
    seen_holding: int
    restore: tuple[PeerRestore, ...]
    answering: int
    answering_since: int | None
    last_held_at: int | None

    def count(self, verdict: PeerRestore) -> int:
        """How many speakers ``restore`` gives ``verdict``."""
        return self.restore.count(verdict)


@dataclass(frozen=True, slots=True, kw_only=True)
class StateSummary:
    """What the state says about the watchdog.

    Attributes:
        last_pass_at: When the last completed pass started; ``None`` before the first.
        last_pass_age_s: How long ago that was; ``None`` before the first.
        stale: The last completed pass is older than
            :attr:`SelfCheckConfig.stale_after_site_intervals` site intervals.
        failing_passes: The failing streak, as it stands after that pass
            (:meth:`~.state.FailingPasses.live`).
        corrupt_notice: A corrupt state file no delivered message has reported yet.
        alerting: How many alert keys are alerting (alerted, and the fault still stands).
        notifier_streaks: Each configured notifier's failed deliveries in a row, by name.
        known_speakers: Every speaker with a last-known-good: what ``serve`` reads at least, so
            what its stop is sized for after a restart.
        account_repair: The latch and the repairs not ended, as the file holds them.
        short_presence: The short repair's presence history; ``None`` while ``short`` is not listed.
        db_corrupt_notice: A damaged Wi-Fi sample database moved aside that no delivered message
            has reported yet.
        settings_corrupt_notice: The same for the file with the settings changed at run time.
    """

    last_pass_at: int | None
    last_pass_age_s: int | None
    stale: bool
    failing_passes: FailingPasses
    corrupt_notice: CorruptNotice | None
    alerting: int
    notifier_streaks: Mapping[str, NotifierStreak]
    known_speakers: tuple[DeviceRef, ...] = ()
    account_repair: AccountRepairState = field(default_factory=AccountRepairState)
    short_presence: ShortPresence | None = None
    db_corrupt_notice: CorruptNotice | None = None
    settings_corrupt_notice: CorruptNotice | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SelfCheckReport:
    """Everything ``self-check`` found.

    Attributes:
        state_path: The state file it looked at.
        checked_at: Epoch seconds of the check.
        config: What it judged against.
        lock: What the try at the state lock found; ``None`` when the state was refused.
        access: Whether this user may write the state; ``None`` when the state was refused, or
            when the lock was not probed (:attr:`LockProbe.NOT_PROBED`).
        state: What the state says; ``None`` when it was refused or is corrupt.
        problems: Every problem found, in the order the checks ran.
    """

    state_path: Path
    checked_at: int
    config: SelfCheckConfig
    lock: LockProbe | None = None
    access: StateAccess | None = None
    state: StateSummary | None = None
    problems: tuple[Problem, ...] = field(default=())

    @property
    def verdict(self) -> SelfCheckVerdict:
        """The most severe problem: a missing or refused state, then a corrupt one, then any other; else OK."""
        kinds = {problem.kind for problem in self.problems}
        if kinds & {ProblemKind.STATE_MISSING, ProblemKind.STATE_REFUSED}:
            return SelfCheckVerdict.CONFIG
        if ProblemKind.STATE_CORRUPT in kinds:
            return SelfCheckVerdict.STATE_UNREADABLE
        return SelfCheckVerdict.PROBLEMS if kinds else SelfCheckVerdict.OK


def run_self_check(
    store: StateStore, *, probe: ProbeStateAccess, which: Which, config: SelfCheckConfig, now: int
) -> SelfCheckReport:
    """Check the notifiers, the ssh ``serve`` runs and the state as this user meets them; see the module.

    Args:
        store: The state store; one that may not create the state file.
        probe: Proves whether this user may write the state.
        which: Finds a program as this user's ``PATH`` does; asked only while something runs ssh.
        config: The notifiers, the heartbeat, the site interval and the ssh ``serve`` runs.
        now: Epoch seconds of the check, the last pass's age is measured from.

    Returns:
        What was found, every problem listed.
    """
    report = SelfCheckReport(state_path=store.path, checked_at=now, config=config)
    found = (*_configuration_problems(config), *_ssh_problems(config.ssh, which=which))
    try:
        checked = _checked_state(store, probe=probe, config=config, now=now)
    except _REFUSALS as exc:
        return dataclasses.replace(report, problems=(*found, _refused(exc)))
    return dataclasses.replace(checked, problems=(*found, *checked.problems))


def _configuration_problems(config: SelfCheckConfig) -> tuple[Problem, ...]:
    """No notifier, or notifiers that are sent nothing: what the configuration alone shows."""
    if not config.notifiers:
        return (Problem(ProblemKind.NO_NOTIFIER, config.no_notifier),)
    if config.sends_nothing:
        return (Problem(ProblemKind.SENDS_NOTHING, config.sends_nothing_message),)
    return ()


def _ssh_problems(ssh: SshUse | None, *, which: Which) -> tuple[Problem, ...]:
    """Something in ``serve`` runs ssh and this user finds no ssh, or no ssh-keygen while sampling.

    The message names what needs ssh. A missing ``ssh-keygen`` while sampling is off is logged as a
    warning instead, never a problem: see the module.
    """
    if ssh is None:
        return ()
    if which(ssh.binary) is None:
        states = " and ".join(need.state for need in ssh.needed_by)
        losses = " or ".join(need.loss for need in ssh.needed_by)
        message = (
            f"{states}, but this user finds no ssh program {ssh.binary!r}: serve cannot {losses} "
            "(install an ssh client, or name the one to run in [watchdog.ssh] binary)"
        )
        return (Problem(ProblemKind.SSH_MISSING, message),)
    return _keygen_problem(ssh, which=which)


def _keygen_problem(ssh: SshUse, *, which: Which) -> tuple[Problem, ...]:
    """The ssh is found: its ``ssh-keygen`` missing is a problem while sampling, else a warning."""
    if which(ssh.keygen) is not None:
        return ()
    # serve still runs: the shell cannot tell a speaker it knows, so the first-contact lock takes
    # every call. Only the sampler's probes, which run side by side, pay for that.
    keygen = f"this user finds no ssh-keygen program {ssh.keygen!r}, the one that goes with ssh {ssh.binary!r}"
    if SshNeed.WIFI_SAMPLING not in ssh.needed_by:
        logger.warning(
            "%s, and %s: no problem while Wi-Fi sampling is off, as the clock repair runs one ssh call at a "
            "time; with sampling on it is an ssh-missing problem (install the ssh-keygen of that ssh client)",
            " and ".join(need.state for need in ssh.needed_by),
            keygen,
        )
        return ()
    message = (
        f"{SshNeed.WIFI_SAMPLING.state}, but {keygen}: without it every ssh call is a first contact and runs "
        "alone under the process-wide lock, so the sampler reaches the speakers one at a time (install the "
        "ssh-keygen of that ssh client)"
    )
    return (Problem(ProblemKind.SSH_MISSING, message),)


def state_refusal(store: StateStore) -> Problem | None:
    """What :func:`run_self_check` would report as configuration about the state file; ``None`` when nothing.

    The same read the report starts with (:meth:`~.ports.StateStore.snapshot`: no lock, nothing
    changed), so a file this user may look at but not read is found as the report finds it. A
    corrupt file is no configuration (``state-corrupt``): ``None``.

    Args:
        store: The state store; one that may not create the state file.

    Returns:
        A ``state-missing`` or ``state-refused`` problem, or ``None``.
    """
    try:
        store.snapshot()
    except _REFUSALS as exc:
        return _refused(exc)
    except StateFileCorruptError:
        return None
    return None


def _refused(exc: StateFileMissingError | StateFileForeignOwnerError | StateFileUnreadableError) -> Problem:
    kind = ProblemKind.STATE_MISSING if isinstance(exc, StateFileMissingError) else ProblemKind.STATE_REFUSED
    return Problem(kind, exception_text(exc))


def _checked_state(store: StateStore, *, probe: ProbeStateAccess, config: SelfCheckConfig, now: int) -> SelfCheckReport:
    # The snapshot first: it refuses a missing or foreign file before the lock probe could make
    # a lock file for a user serve does not run as.
    problems: list[Problem] = []
    try:
        stored: StoredState | None = store.snapshot()
    except StateFileCorruptError as exc:
        stored = None
        problems.append(Problem(ProblemKind.STATE_CORRUPT, exception_text(exc)))
    lock = _probe_lock(store)
    # A file that changed under the lock probe is gone or new: probing it would report on neither.
    access = None if lock is LockProbe.NOT_PROBED else probe(store.path)
    problems.extend(_access_problems(store.path, lock=lock, access=access))
    summary = None if stored is None else _summary(stored, config=config, now=now)
    if summary is not None:
        problems.extend(_state_problems(summary, config=config))
    return SelfCheckReport(
        state_path=store.path,
        checked_at=now,
        config=config,
        lock=lock,
        access=access,
        state=summary,
        problems=tuple(problems),
    )


def _probe_lock(store: StateStore) -> LockProbe:
    try:
        with store.lock(timeout_s=0):
            pass
    except StateLockTimeoutError:
        return LockProbe.HELD
    except StateFileMissingError, StateFileForeignOwnerError, StateFileUnreadableError:
        # The lock re-checks the file before it locks: the file changed after the snapshot read it.
        # What the snapshot found is the answer; this is no refusal of the state.
        return LockProbe.NOT_PROBED
    except OSError:
        # The lock file could not be made or opened: serve, run as this user, could not lock either.
        return LockProbe.UNAVAILABLE
    return LockProbe.FREE


def _access_problems(path: Path, *, lock: LockProbe, access: StateAccess | None) -> list[Problem]:
    problems: list[Problem] = []
    if lock is LockProbe.UNAVAILABLE:
        message = f"this user cannot make or open the state lock file beside {path}: serve could not lock its state"
        problems.append(Problem(ProblemKind.LOCK_UNAVAILABLE, message))
    if access is None:
        return problems
    for probe in access.leftover_probes:
        message = f"self-check could not remove its probe file {probe}: the next self-check tries again"
        problems.append(Problem(ProblemKind.PROBE_FILE_LEFT, message))
    if not access.directory_writable:
        message = f"this user may not create files in the state directory {path.parent}: serve could not save its state"
        problems.append(Problem(ProblemKind.DIRECTORY_NOT_WRITABLE, message))
    return problems


def _summary(stored: StoredState, *, config: SelfCheckConfig, now: int) -> StateSummary:
    last = stored.watch.last_pass_at
    age = None if last is None else now - last
    alerting = sum(1 for key in stored.watch.keys.values() if key.alerted and key.cleared_at is None)
    watched = config.health_notifiers
    streaks = {name: streak for name, streak in stored.notifier_health.streaks.items() if name in watched}
    return StateSummary(
        last_pass_at=last,
        last_pass_age_s=age,
        stale=age is not None and age > config.stale_after_site_intervals * config.site_pass_s,
        failing_passes=stored.failing_passes.live(last_pass_at=last),
        corrupt_notice=stored.corrupt_notice,
        alerting=alerting,
        notifier_streaks=streaks,
        known_speakers=fallback_devices(stored.watch.baselines),
        account_repair=_account_repair(
            stored.account_repairs, width=pass_ending_width(stored, shortest=config.account_ending_chars)
        ),
        short_presence=_short_presence(stored) if config.short_listed else None,
        db_corrupt_notice=stored.db_corrupt_notice,
        settings_corrupt_notice=stored.settings_corrupt_notice,
    )


def _accounts(stored: StoredState) -> dict[str, str]:
    # The file holds no reading: a speaker's account is what its last-known-good names, else what an
    # account view (an account with a fault, as a pass saw it whole) places it in. A view wins, as a
    # pass's account_devices took it from that pass's readings too.
    accounts = {device_id: baseline.account for device_id, baseline in stored.watch.baselines.items()}
    for account, view in sorted(stored.account_repairs.views.items()):
        accounts.update(dict.fromkeys(view.speakers, account))
    return accounts


def _short_presence(stored: StoredState) -> ShortPresence:
    # As loaded: a presence ahead of the clock is the pass's to forget (without_times_ahead), under the lock.
    presence = stored.account_repairs.presence
    restore = restore_by_speaker(presence, _accounts(stored))
    holding = [seen for seen in presence.values() if seen.last_held]
    runs = [seen.answering_since for seen in presence.values() if seen.answering_since is not None]
    return ShortPresence(
        kept=bool(presence),
        speakers=len(restore),
        seen_holding=len(holding),
        restore=tuple(restore[device_id] for device_id in sorted(restore)),
        answering=len(runs),
        answering_since=max(runs, default=None),
        last_held_at=max((pair.at for seen in holding for pair in seen.last_held.values()), default=None),
    )


def _account_repair(repairs: AccountRepairs, *, width: int) -> AccountRepairState:
    # As loaded, never through AccountRepairs.interrupted: the pass, repair and repair-reset do that under the lock.
    records = sorted(repairs.records.items())
    return AccountRepairState(
        latch=repairs.latch,
        in_progress=repairs.in_progress(),
        pending=tuple(
            OpenRepair(account, record.at, record.pending_verify)
            for account, record in records
            if record.pending_verify
        ),
        presses=repairs.presses_in_progress(),
        held=tuple(sorted(repairs.held_speakers(), key=lambda entry: entry.device_id)),
        ending_width=width,
    )


def _state_problems(summary: StateSummary, *, config: SelfCheckConfig) -> list[Problem]:
    problems: list[Problem] = []
    if summary.last_pass_at is None:
        message = "no pass has completed yet: serve has not run its first pass, or every pass so far failed"
        problems.append(Problem(ProblemKind.NONE_COMPLETED, message))
    elif summary.stale:
        message = (
            f"the last completed pass started {summary.last_pass_age_s} s ago, more than "
            f"{config.stale_after_site_intervals} site intervals of {config.site_pass_s} s: serve is not running, "
            "or its passes fail"
        )
        problems.append(Problem(ProblemKind.LAST_COMPLETED_STALE, message))
    failing = summary.failing_passes
    if failing.consecutive:
        told = "reported to you" if failing.streak_reported else "not reported yet"
        message = f"{failing.consecutive} pass(es) failed in a row ({told})"
        problems.append(Problem(ProblemKind.PASSES_FAILING, message))
    problems.extend(_notice_problems(summary))
    for name, streak in summary.notifier_streaks.items():
        message = f"the {name} notifier failed {streak.failures} delivery(ies) in a row; last: {streak.last_reason}"
        problems.append(Problem(ProblemKind.NOTIFIER_FAILING, message, notifier=name))
    return problems


def _notice_problems(summary: StateSummary) -> list[Problem]:
    """A corrupt state file and a damaged database no message has reported yet, each its own kind."""
    problems: list[Problem] = []
    notice = summary.corrupt_notice
    if notice is not None:
        message = f"the state file was corrupt and was moved aside to {notice.moved_to}; no message has reported it yet"
        problems.append(Problem(ProblemKind.CORRUPT_NOT_REPORTED, message))
    db_notice = summary.db_corrupt_notice
    if db_notice is not None:
        message = (
            f"the Wi-Fi sample database was corrupt and was moved aside to {db_notice.moved_to} with its -wal and "
            "-shm files; no message has reported it yet"
        )
        problems.append(Problem(ProblemKind.DB_CORRUPT_NOT_REPORTED, message))
    return problems
