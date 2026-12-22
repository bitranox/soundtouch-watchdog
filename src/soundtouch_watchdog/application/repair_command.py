"""``repair``: one account (preset) repair the owner asks for, bound like a pass.

The command repairs the account of one speaker with the step a pass repairs with
(:func:`~.watch_pass.repair_accounts`, restricted to that account): the same choice, the same
re-read, write-ahead record, adopt and settle (:func:`~.account_repair.run_repair`), and the same
re-read taken into the account's view. The record it leaves is judged, reported and latched by the
next regular pass exactly as a pass's own: no repair is verified inside the run that made it, so a
live repair ends ``not-verified``, and the outcome says from when the next regular pass judges it.

The speaker is named by its device id (any case) or its address (:class:`SpeakerQuery`), among the
speakers the service lists, those read and every last-known-good. An address more than one device
id answers to is refused, naming each; a speaker found that names no account is told apart from
one not found.

Its order follows the rules every writer of the state file keeps:

* The first read is made WITHOUT the state lock, over a lock-free snapshot of the state
  (:meth:`~.ports.StateStore.snapshot`): it finds the speaker's account and takes the account's view
  as of that read (``at`` is the clock at the read; a slot faulty in the stored view too keeps its
  time). It then waits, still without the lock and in slices a stop ends, only when waiting can let
  the choice take a fault of the account: until the account has stood ``quiet_s`` since that read,
  every faulty button of the speaker its confirm hold and, per finding of a kind the account
  step judges (``account-short``, and ``short`` while it is listed), its key's armed hold (the
  earliest end at which one is confirmed). When no finding can be confirmed without a pass (no
  pass found it, none armed its hold, or it came back inside its alert cooldown, during which the
  fold arms no hold), it waits nothing and the choice refuses it at once. The wait is counted
  from the clock read after the first read, so the read's own time is not waited again; a pass
  is never kept waiting for the quiet period.
* Then it takes the state lock (waiting for a pass that holds it, saying so once, no longer than
  ``accept`` waits) and, once it holds it, runs under the pass deadline
  (:class:`~.pass_guard.PassGuard`); the deadline is closed in a ``finally``, so none outlives the
  command. Under the lock it reloads the state, turns a repair left in progress interrupted as a
  pass and ``repair-reset`` do (a live run saves that even when it repairs nothing), reads the site
  again and decides: the latch and the account's window are
  read only here, so a window a pass wrote while the command waited is honoured, and a change the
  second read sees restarts the quiet period, which refuses the repair ``not-quiet``. The first
  read's view of the account is merged with the one the state holds (:func:`~..domain.account_view.merged_view`),
  never put in its place: a pass that saw the account change during the wait keeps that change
  counting. A speaker the read under the lock finds in another account than the first read did
  is refused (its account moved during the wait). A read that finds no fault but did not read
  the account whole could not tell; only one that read it whole finds nothing to repair.
* A live repair saves its write-ahead record before its write and the state after its verify. A dry
  run gets no writer and saves nothing, so it neither owes a report nor holds the account in a
  window. The choice judges it with the configured account repair policy: under a live
  configuration as a live repair, which a dry-run record's window does not delay (a report it
  still owes refuses it ``report-owed``, as it refuses a pass); under a dry one, ``serve``'s own
  dry-run record of the account refuses it ``in-window`` or ``report-owed``, as it refuses a pass's
  dry run.
* Each preset writer goes live on its own switch, so a live run may choose a plan of a kind whose
  writer runs dry; the step then only ran it dry. Such a run is never reported or saved as a
  repair: it ends naming that kind (:attr:`RepairCommandOutcome.not_live`) and saves nothing of
  the attempt, as a dry run saves nothing.
"""

from __future__ import annotations

import dataclasses
import ipaddress
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from ..domain.account_view import (
    RepairInputs,
    account_devices,
    account_of,
    account_readings,
    merged_view,
    observe_accounts,
)
from ..domain.classify import classify_site
from ..domain.findings import FindingKind
from ..domain.policy import is_confirmed
from ..domain.repair import judgeable
from ..domain.text import strip_control_characters
from ..domain.watch import AlertKey
from .account_repair import runs_live
from .pass_guard import command_held
from .site import read_site
from .watch_pass import account_repair_run, account_saver, fallback_devices, pass_ending_width, repair_accounts

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ..domain.account_repair import AccountRepairs
    from ..domain.findings import Finding
    from ..domain.policy import AlertPolicy
    from ..domain.readings import DeviceRef, SiteReading
    from ..domain.repair import RepairPlan
    from ..domain.repair_types import AccountView, Refusal
    from ..domain.watch import KeyState, WatchState
    from .account_repair import AccountRepairPorts, AccountRepairResult
    from .pass_guard import DeadlineBudget, PassGuard, ProcessDeadline
    from .ports import StateStore
    from .site import SiteAccess
    from .state import StoredState
    from .watch_pass import PassConfig

__all__ = [
    "RepairCommandConfig",
    "RepairCommandOutcome",
    "RepairCommandRequest",
    "RepairEnd",
    "SpeakerFound",
    "SpeakerQuery",
    "run_repair_command",
]

#: The longest one slice of the quiet wait lasts: how soon a stop asked for during it is seen.
QUIET_SLICE_S = 1.0


class SpeakerFound(StrEnum):
    """What the speaker the owner named came to."""

    #: One speaker, whose account is known.
    FOUND = "found"
    #: No speaker the service lists, read or remembered has that device id or address.
    UNKNOWN = "unknown"
    #: The address is more than one speaker's: the device id tells them apart.
    AMBIGUOUS = "ambiguous"
    #: One speaker, which reports no account and whose last-known-good records none.
    NO_ACCOUNT = "no-account"


class RepairEnd(StrEnum):
    """How one ``repair`` ended: what its exit code, its verdict and its envelope's result are read from."""

    #: A stop was asked for before the lock: nothing was read under it or written.
    STOPPED = "stopped"
    #: No speaker has that device id or address.
    UNKNOWN = "unknown"
    #: The address is more than one speaker's.
    AMBIGUOUS = "ambiguous"
    #: The speaker names no account.
    NO_ACCOUNT = "no-account"
    #: The read under the lock found the speaker in another account than the first read did.
    MOVED = "moved"
    #: A live repair was asked for and the plan chosen is of a kind whose writer runs dry: nothing
    #: was written, and nothing of the attempt saved.
    NOT_LIVE = "not-live"
    #: The read under the lock read the account whole and found no fault the account step judges on it.
    NOTHING = "nothing-to-repair"
    #: The read under the lock found no fault but did not read the account whole: it could not tell.
    UNTOLD = "could-not-tell"
    #: The repair was refused, by the choice or in its attempt.
    REFUSED = "refused"
    #: The repair was made (live, for the next regular pass to judge) or, dry, planned.
    REPAIRED = "repaired"


#: How a speaker not found as one speaker with an account ends the command.
_UNFOUND_ENDS = {
    SpeakerFound.UNKNOWN: RepairEnd.UNKNOWN,
    SpeakerFound.AMBIGUOUS: RepairEnd.AMBIGUOUS,
    SpeakerFound.NO_ACCOUNT: RepairEnd.NO_ACCOUNT,
}


@dataclass(frozen=True, slots=True)
class SpeakerQuery:
    """The speaker the owner named: an address, else a device id.

    Attributes:
        text: As given, control characters taken out: what the output and the log line repeat.
        ip: The address it names, in its normal form; ``None`` when it is no address, so a device id.
    """

    text: str
    ip: str | None

    @classmethod
    def parse(cls, text: str) -> SpeakerQuery:
        """Read what the owner gave once, at the edge.

        Examples:
            >>> SpeakerQuery.parse("192.0.2.11")
            SpeakerQuery(text='192.0.2.11', ip='192.0.2.11')
            >>> SpeakerQuery.parse("f0f0\x1b00000001")
            SpeakerQuery(text='f0f000000001', ip=None)
        """
        cleaned = strip_control_characters(text).strip()
        return cls(text=cleaned, ip=_address(cleaned))

    def matches(self, device: DeviceRef) -> bool:
        """Whether ``device`` is the speaker named: by its address, else by its device id in any case.

        Examples:
            >>> from soundtouch_watchdog.domain.readings import DeviceRef
            >>> speaker = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Kitchen")
            >>> SpeakerQuery.parse("f0f000000001").matches(speaker), SpeakerQuery.parse("192.0.2.11").matches(speaker)
            (True, True)
        """
        if self.ip is not None:
            return _address(device.ip) == self.ip
        return device.device_id.casefold() == self.text.casefold()


def _address(text: str) -> str | None:
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairCommandConfig:
    """What the command runs on, from the settings, and how its waits and its deadline end.

    Attributes:
        passes: The pass's settings: the alert policy, the account repair's policy and timings, the
            repair budget and the read limits.
        budget: The pass deadline, which bounds the work under the lock.
        lock_wait_s: The most the wait for the state lock lasts, as ``accept``'s.
        deadline: The deadline's timer factory and exit function (``os._exit(70)`` in production).
        wait: Sleeps one slice of the quiet wait (``time.sleep`` in production).
    """

    passes: PassConfig
    budget: DeadlineBudget
    lock_wait_s: float
    deadline: ProcessDeadline
    wait: Callable[[float], None]


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairCommandRequest:
    """What the owner asked for.

    Attributes:
        speaker: The speaker whose account to repair: its device id or its address.
        dry_run: Judge as a live repair would, with no writer: write and save nothing.
        on_wait: Told once, with the lock file, when the lock is held elsewhere.
        stopping: Whether a stop was asked for: the quiet wait and the lock wait give up between
            two slices. ``None``: never stopped.
    """

    speaker: SpeakerQuery
    dry_run: bool = False
    on_wait: Callable[[Path], None] | None = None
    stopping: Callable[[], bool] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairCommandOutcome:
    """What one ``repair`` found and did.

    Attributes:
        state_path: The state file it used.
        found: What the speaker named came to.
        speaker: The speaker it named, as the service lists it, else as it was read or remembered;
            ``None`` unless exactly one speaker is named.
        candidates: Every speaker an ambiguous address answers to; empty otherwise.
        account: The speaker's account; ``None`` unless it was found with one.
        ending_width: How many last characters of an account id the output shows: the one width
            the run named every account by, sized as a pass sizes it.
        waited_s: How long it waited, before the lock, for the quiet period and the confirm hold.
        refused: Every refusal: the choice's, then the attempt's.
        attempt: How the attempt ended; ``None`` when none was made.
        judged_from: When the next regular pass may judge the repair it saved: a pass at or after
            this time judges and reports it. ``None`` when it saved no repair.
        stopped: A stop was asked for before the lock; nothing was read under it or written.
        saved: It wrote the state file.
        known: Every speaker the read under the lock knows (those the service lists, those read
            and every last-known-good), once per device id: the output names a refused speaker
            by it. Empty when nothing was read under the lock.
        moved: The read under the lock found the speaker in another account than the first read
            did: nothing was judged.
        unseen: The speakers of the account the read under the lock could not judge (not read,
            not trusted, or their copy unread), in device id order: a run that found no fault
            then could not tell. Empty unless the run attempted and refused nothing.
        kinds: The preset faults the account step judged (``account-short``, and ``short`` while it
            is listed): what "nothing to repair" found none of.
        not_live: The kind of the plan a live run chose whose writer runs dry, so the attempt ran
            only dry: no attempt and no refusal is reported, and nothing of it saved. ``None``
            otherwise.
    """

    state_path: Path
    found: SpeakerFound
    ending_width: int
    speaker: DeviceRef | None = None
    candidates: tuple[DeviceRef, ...] = ()
    account: str | None = None
    waited_s: float = 0.0
    refused: tuple[Refusal, ...] = ()
    attempt: AccountRepairResult | None = None
    judged_from: int | None = None
    stopped: bool = False
    saved: bool = False
    known: tuple[DeviceRef, ...] = ()
    moved: bool = False
    unseen: tuple[DeviceRef, ...] = ()
    kinds: tuple[FindingKind, ...] = (FindingKind.ACCOUNT_SHORT,)
    not_live: FindingKind | None = None

    def device(self, device_id: str) -> DeviceRef | None:
        """The speaker ``device_id`` names among :attr:`known`; ``None`` when the run knows none.

        Examples:
            >>> from pathlib import Path
            >>> from soundtouch_watchdog.domain.readings import DeviceRef
            >>> kitchen = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Kitchen")
            >>> outcome = RepairCommandOutcome(
            ...     state_path=Path("state.json"), found=SpeakerFound.FOUND, ending_width=4, known=(kitchen,)
            ... )
            >>> outcome.device("F0F000000001") == kitchen, outcome.device("F0F000000009")
            (True, None)
        """
        return next((device for device in self.known if device.device_id == device_id), None)

    @property
    def plan(self) -> RepairPlan | None:
        """The repair it attempted, as the attempt planned it; ``None`` when it attempted none."""
        return None if self.attempt is None else self.attempt.outcome.plan

    @property
    def end(self) -> RepairEnd:
        """How the command ended, decided here once for its exit code, its verdict and its result.

        :attr:`RepairEnd.NOTHING` is an account the read under the lock read whole (every speaker
        of it judgeable) and found no fault of :attr:`kinds` on: no repair was attempted and none was
        refused, since the choice refuses only a fault it was asked to repair. A latch or a window
        is no refusal then either: it holds back a repair, and there was none to hold back. The
        same with a speaker of the account not read well enough to judge (:attr:`unseen`) is
        :attr:`RepairEnd.UNTOLD`: no data is no healthy account. :attr:`RepairEnd.MOVED` is a
        speaker the read under the lock finds in another account: nothing is judged then.

        Examples:
            >>> from pathlib import Path
            >>> RepairCommandOutcome(state_path=Path("s"), found=SpeakerFound.FOUND, ending_width=4).end.value
            'nothing-to-repair'
            >>> RepairCommandOutcome(state_path=Path("s"), found=SpeakerFound.UNKNOWN, ending_width=4).end.value
            'unknown'
        """
        unfound = _UNFOUND_ENDS.get(self.found)
        if unfound is not None:
            return unfound
        for ended, end in (
            (self.stopped, RepairEnd.STOPPED),
            (self.moved, RepairEnd.MOVED),
            (self.not_live is not None, RepairEnd.NOT_LIVE),
        ):
            if ended:
                return end
        if self.attempt is None:
            if self.refused:
                return RepairEnd.REFUSED
            return RepairEnd.UNTOLD if self.unseen else RepairEnd.NOTHING
        return RepairEnd.REPAIRED if self.attempt.outcome.refusal is None else RepairEnd.REFUSED

    @property
    def nothing_to_repair(self) -> bool:
        """The speaker was found, and the read under the lock saw its account whole with no fault of :attr:`kinds`."""
        return self.end is RepairEnd.NOTHING


@dataclass(frozen=True, slots=True, kw_only=True)
class _FirstLook:
    """The lock-free first read: the speaker, its account, the account's view as of that read, the wait still due."""

    found: SpeakerFound
    speakers: tuple[DeviceRef, ...]
    width: int
    account: str | None = None
    view: AccountView | None = None
    wait_s: float = 0.0

    def outcome(self, path: Path, *, waited_s: float = 0.0, stopped: bool = False) -> RepairCommandOutcome:
        """The outcome so far, before anything is done under the lock."""
        return RepairCommandOutcome(
            state_path=path,
            found=self.found,
            ending_width=self.width,
            speaker=self.speakers[0] if len(self.speakers) == 1 else None,
            candidates=self.speakers if self.found is SpeakerFound.AMBIGUOUS else (),
            account=self.account,
            waited_s=waited_s,
            stopped=stopped,
        )


def run_repair_command(
    access: SiteAccess,
    store: StateStore,
    *,
    config: RepairCommandConfig,
    request: RepairCommandRequest,
    ports: AccountRepairPorts | None,
) -> RepairCommandOutcome:
    """Repair the account of ``request.speaker`` once, bound like a pass; see the module.

    Args:
        access: Open connections to the site; its clock gives every time.
        store: The state store; one that may not create the state file.
        config: The pass's settings, the deadline, the lock-wait bound and the quiet wait.
        request: The speaker, dry run, what to say while waiting, and whether a stop was asked for.
        ports: The writer to adopt through, the storer to store through and the settle's wait;
            ``None`` writes nothing.

    Returns:
        What it found, chose and did.

    Raises:
        StateFileMissingError: No state file (or directory): only ``serve`` creates it.
        StateFileForeignOwnerError: Another user owns the state file (POSIX): run as ``serve``'s user.
        StateFileUnreadableError: This user may not reach the state file.
        StateFileCorruptError: The state file is corrupt; ``serve`` moves it aside.
        StateLockBusyError: The lock stayed held past ``config.lock_wait_s``; nothing was written.
        StateLockWaitStoppedError: A stop was asked for while waiting; nothing was written.
    """
    snapshot = store.snapshot()
    first = _first_look(access, snapshot, config=config, speaker=request.speaker)
    if first.found is not SpeakerFound.FOUND:
        return first.outcome(store.path)
    waited = _quiet_wait(first.wait_s, config=config, stopping=request.stopping)
    if request.stopping is not None and request.stopping():
        return first.outcome(store.path, waited_s=waited, stopped=True)
    with command_held(store, config=config, request=request) as guard:
        held = _Held(access=access, store=store, config=config, guard=guard)
        outcome = held.repair(first, loaded=store.load(), ports=None if request.dry_run else ports)
    return dataclasses.replace(outcome, waited_s=waited)


def _first_look(
    access: SiteAccess, snapshot: StoredState, *, config: RepairCommandConfig, speaker: SpeakerQuery
) -> _FirstLook:
    now = access.clock.now()
    site = _read(access, snapshot, config=config, guard=None)
    # The wait still due is counted from the clock after the read: the read's own time is not waited again.
    read_at = access.clock.now()
    width = pass_ending_width(snapshot, shortest=config.passes.account_ending_chars, site=site)
    speakers = _named(speaker, site, snapshot.watch)
    if len(speakers) != 1:
        found = SpeakerFound.UNKNOWN if not speakers else SpeakerFound.AMBIGUOUS
        return _FirstLook(found=found, speakers=speakers, width=width)
    device_id = speakers[0].device_id
    account = account_of(device_id, site, snapshot.watch)
    if account is None:
        return _FirstLook(found=SpeakerFound.NO_ACCOUNT, speakers=speakers, width=width)
    inputs = _inputs(site, snapshot.watch, snapshot.account_repairs, config=config, now=now)
    seen = observe_accounts(inputs).views.get(account)
    if seen is None:
        # Not read whole: nothing to wait for, the choice refuses it under the lock.
        return _FirstLook(found=SpeakerFound.FOUND, speakers=speakers, width=width, account=account)
    view = dataclasses.replace(seen, at=now)
    end = _ready_at(view, inputs, account=account, device_id=device_id, config=config)
    wait_s = 0.0 if end is None else float(max(end - read_at, 0))
    return _FirstLook(
        found=SpeakerFound.FOUND, speakers=speakers, width=width, account=account, view=view, wait_s=wait_s
    )


def _ready_at(
    view: AccountView, inputs: RepairInputs, *, account: str, device_id: str, config: RepairCommandConfig
) -> int | None:
    # When the choice under the lock can take a fault of the account: the quiet period from the
    # first read and the speaker's faulty buttons' confirm hold, then, per finding of the account
    # of a kind the account step judges (short too while it is listed), its key's armed hold. The
    # earliest end at which one finding is confirmed; None when no finding is, however long the
    # command waits: only a pass arms a hold, so waiting cannot help, and the choice refuses at
    # once. A fault back inside its alert cooldown is one of those: the fold arms no hold while
    # a key cools down.
    alerts = config.passes.policy
    hold_s = alerts.confirm_hold_s
    since = view.slot_since(device_id).values()
    base = max((view.quiet_since + config.passes.account_repair.quiet_s, *(at + hold_s for at in since)))
    findings = [
        finding
        for finding in inputs.findings
        if finding.kind in config.passes.account_repair.policy.judged_kinds
        and account_of(finding.subject, inputs.site, inputs.watch) == account
    ]
    if not findings:
        # No fault of the account to confirm: the choice says what it makes of it.
        return base
    ends = (_confirmed_at(finding, inputs, base=base, policy=alerts) for finding in findings)
    return min((end for end in ends if end is not None), default=None)


def _confirmed_at(finding: Finding, inputs: RepairInputs, *, base: int, policy: AlertPolicy) -> int | None:
    # The first moment from ``base`` the fold would confirm the finding's key, if waiting reaches one.
    prior = inputs.watch.keys.get(AlertKey.of(finding))
    end = max(base, _armed_until(prior, now=inputs.now, policy=policy))
    return end if is_confirmed(prior, finding, now=end, policy=policy) else None


def _armed_until(prior: KeyState | None, *, now: int, policy: AlertPolicy) -> int:
    # The hold a pass armed; one armed further ahead than a hold from now is armed again by the
    # next pass, so it is no time to wait for (``now`` stands for it: no wait).
    if prior is None or prior.confirm_at is None or prior.confirm_at > now + policy.confirm_hold_s:
        return now
    return prior.confirm_at


def _read(
    access: SiteAccess, state: StoredState, *, config: RepairCommandConfig, guard: PassGuard | None
) -> SiteReading:
    return read_site(
        access,
        max_parallel=config.passes.max_parallel,
        probe_stations=False,
        fallback_devices=fallback_devices(state.watch.baselines),
        progress=guard,
    )


def _inputs(
    site: SiteReading, watch: WatchState, repairs: AccountRepairs, *, config: RepairCommandConfig, now: int
) -> RepairInputs:
    findings = classify_site(site, now=now, clock_tolerance_s=config.passes.clock_tolerance_s)
    return RepairInputs(findings=findings, site=site, watch=watch, repairs=repairs, now=now)


def _named(speaker: SpeakerQuery, site: SiteReading, watch: WatchState) -> tuple[DeviceRef, ...]:
    # Every speaker named, once per device id: the first sighting that matches gives its name (a
    # speaker listed at a new address is still named by the address its last-known-good keeps).
    return _once_per_device(_sightings(site, watch), keep=speaker.matches)


def _known(site: SiteReading, watch: WatchState) -> tuple[DeviceRef, ...]:
    # Every speaker known, once per device id: its first sighting gives its name.
    return _once_per_device(_sightings(site, watch), keep=_any_device)


def _any_device(_device: DeviceRef) -> bool:
    return True


def _unseen(account: str, inputs: RepairInputs, *, watch: WatchState) -> tuple[DeviceRef, ...]:
    # The speakers of the account this read could not judge, as the account view judges them.
    readings = account_readings(inputs.site)
    devices = account_devices(account, inputs.site, watch)
    return tuple(device for device in devices if not judgeable(device, readings.get(device.device_id)))


def _once_per_device(sightings: tuple[DeviceRef, ...], *, keep: Callable[[DeviceRef], bool]) -> tuple[DeviceRef, ...]:
    # Filtered first, then once per device id: the first sighting KEPT gives the entry, which for
    # an address can be a later sighting than the first one of that device id.
    once: dict[str, DeviceRef] = {}
    for device in sightings:
        if keep(device):
            once.setdefault(device.device_id, device)
    return tuple(once.values())


def _sightings(site: SiteReading, watch: WatchState) -> tuple[DeviceRef, ...]:
    # The speakers the service lists, those read and every last-known-good, in that order.
    return (
        *site.listed,
        *(reading.device for reading in site.speakers),
        *(baseline.device for baseline in watch.baselines.values()),
    )


def _quiet_wait(wait_s: float, *, config: RepairCommandConfig, stopping: Callable[[], bool] | None) -> float:
    waited = 0.0
    while waited < wait_s and not (stopping is not None and stopping()):
        step = min(QUIET_SLICE_S, wait_s - waited)
        config.wait(step)
        waited += step
    return waited


@dataclass(frozen=True, slots=True, kw_only=True)
class _UnderLock:
    """What the command takes in once it holds the lock: the state, the step's inputs, the ending width.

    ``state`` is the state as loaded with a repair a stopped process left in progress turned
    interrupted; ``inputs`` holds the read under the lock with the first look's view of the account.
    """

    state: StoredState
    inputs: RepairInputs
    width: int


@dataclass(frozen=True, slots=True, kw_only=True)
class _Held:
    """What the command works with once it holds the state lock."""

    access: SiteAccess
    store: StateStore
    config: RepairCommandConfig
    guard: PassGuard

    def repair(
        self, first: _FirstLook, *, loaded: StoredState, ports: AccountRepairPorts | None
    ) -> RepairCommandOutcome:
        held = self._under_lock(first, loaded=loaded)
        live = ports is not None
        found = dataclasses.replace(
            first.outcome(self.store.path),
            ending_width=held.width,
            known=_known(held.inputs.site, loaded.watch),
            kinds=self.config.passes.account_repair.policy.judged_kinds,
        )
        device_id = first.speakers[0].device_id
        if account_of(device_id, held.inputs.site, loaded.watch) != first.account:
            # Its account moved while the command waited: the account read first is not the
            # speaker's any more, and the one it reports now was never waited for.
            moved = dataclasses.replace(found, moved=True)
            return self._saved(moved, state=held.state, loaded=loaded, repairs=held.state.account_repairs, live=live)
        # The write-ahead save is into the state as loaded under the lock, the interruption included.
        run = account_repair_run(
            self.access,
            config=self.config.passes,
            ending_width=held.width,
            ports=ports,
            save=account_saver(self.store, held.state),
        )
        step = repair_accounts(held.inputs, run=run, alerts=self.config.passes.policy, only_account=first.account)
        attempt = step.attempts[-1] if step.attempts else None
        plan = None if attempt is None else attempt.outcome.plan
        if live and plan is not None and not runs_live(plan, run):
            # Its writer runs dry, so the step ran it dry: no repair to report or save, as for a
            # dry run; only a repair turned interrupted under the lock is saved.
            not_live = dataclasses.replace(found, not_live=plan.kind)
            return self._saved(not_live, state=held.state, loaded=loaded, repairs=held.state.account_repairs, live=live)
        outcome = dataclasses.replace(found, refused=step.refused, attempt=attempt)
        if attempt is None and not step.refused and first.account is not None:
            outcome = dataclasses.replace(outcome, unseen=_unseen(first.account, held.inputs, watch=loaded.watch))
        return self._saved(outcome, state=held.state, loaded=loaded, repairs=step.repairs, live=live)

    def _under_lock(self, first: _FirstLook, *, loaded: StoredState) -> _UnderLock:
        site = _read(self.access, loaded, config=self.config, guard=self.guard)
        now = self.access.clock.now()
        width = pass_ending_width(loaded, shortest=self.config.passes.account_ending_chars, site=site)
        # A repair a stopped process left in progress: no process holds the lock, so none runs it.
        state = dataclasses.replace(
            loaded, account_repairs=loaded.account_repairs.interrupted(now=now, ending_chars=width)
        )
        # Noted before the two takes of the account are compared; a repair saves the notes with its record.
        noted = state.account_repairs.with_times_ahead_noted(now=now)
        views = dict(noted.views)
        if first.view is not None and first.account is not None:
            # Merged, never replaced: a pass that saw the account during the wait saved a later view.
            views[first.account] = merged_view(first.view.noted(now=now), views.get(first.account))
        repairs = dataclasses.replace(noted, views=views)
        inputs = _inputs(site, loaded.watch, repairs, config=self.config, now=now)
        return _UnderLock(state=state, inputs=inputs, width=width)

    def _saved(
        self,
        outcome: RepairCommandOutcome,
        *,
        state: StoredState,
        loaded: StoredState,
        repairs: AccountRepairs,
        live: bool,
    ) -> RepairCommandOutcome:
        attempt = outcome.attempt
        if not live:
            # No writer: the step ran it dry, and a dry run leaves no record behind.
            return outcome
        if attempt is None:
            if state == loaded:
                return outcome
            # A live run that turned a repair interrupted saves that, as a pass and repair-reset do.
            self.store.save(state)
            return dataclasses.replace(outcome, saved=True)
        self.store.save(dataclasses.replace(state, account_repairs=repairs))
        judged_from = attempt.outcome.at + self.config.passes.account_repair.min_age_s
        return dataclasses.replace(outcome, saved=True, judged_from=None if attempt.outcome.refusal else judged_from)
