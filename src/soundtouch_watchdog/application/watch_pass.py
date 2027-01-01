"""One watched pass: read the site, find what is wrong, fold it into the streaks, say what is due.

A pass holds the state lock from its first read to its state write (plan decision 5): it takes
the lock, loads the state, reads the site, classifies it, diffs it against every last-known-good,
folds the merged findings into the streaks, promotes, saves, and only then lets go. Delivering
what the pass made due is the caller's job, outside the lock (a slow notifier must not keep
``accept`` waiting). The caller sends each notifier its :attr:`PassOutcome.routed` message, then
takes the lock again briefly, LOADS the state, and records the delivery over what it loaded:
:func:`~soundtouch_watchdog.domain.policy.record_delivery` with the loaded keys and
:attr:`PassOutcome.folded` applies only the delivery marks, and only to keys still there, so what
``accept`` retired or changed meanwhile stays as ``accept`` left it; a delivered first-pass summary
is settled with ``StoredState.first_pass_summary_delivered`` and
:attr:`PassOutcome.first_pass_summary_since`; a part no notifier carries is settled at once. It
never writes the pass's own keys back. Last it writes the pass's one log line with
:func:`log_pass`. What was not delivered stays due: the next pass makes it due again.

The expected set is the service's device list plus every speaker with a last-known-good (decision
1): each such speaker the list does not name is read at the address its last-known-good recorded. A
service that is up and lists nothing while nothing is expected is a ``no-speakers`` finding
(:func:`~soundtouch_watchdog.domain.classify.nothing_to_watch`), counted like any other kind: one
empty list after an AfterTouch restart does not alert. Which keys a reading speaks for is
:func:`~soundtouch_watchdog.domain.observe.observe`'s answer, never inferred from a missing finding
(decision 3). A notifier whose deliveries have kept failing is found from the health the state
carries (decision 9): the pass reads it and never changes it, since only a delivery record learns
anything about a notifier. Every pass writes one structured log line (decision 14).

Every clock repair record not yet reported rides in the pass's messages where a notifier carries
``repairs`` (:mod:`~soundtouch_watchdog.domain.clock_report`), its own pass's attempts included:
:attr:`PassOutcome.clock_reports` names them, and the delivery record marks the ones a carrier took.
A record of a speaker the pass did not read goes once it is reported and its window, or for a
``not-connected`` one the window of the last report, has ended
(:func:`~soundtouch_watchdog.domain.clock_repair.kept_records`). Account repair reports ride the
same way (:attr:`PassOutcome.account_reports`), and so do the wedge repair reports
(:attr:`PassOutcome.wedge_reports`).

After the clock step, every regular pass judges the speakers an account repair left pending and
every press awaiting its verdict with its own readings, before either repair step chooses: a latch
a verdict sets (a press read woken) stops this pass's press and account repair too.

Then the wedge step, which may press POWER on one speaker; only a press that may have reached the
speaker is the pass's one repair, so a step that sent no key leaves the account step free. Such a
step holds its speaker back one judging age, a dry run's only from another dry run; while it does,
the speaker's wedged alert says why it was not pressed
(:func:`~soundtouch_watchdog.domain.wedge_notes.wedge_notes`).

Then the account step: every regular pass releases the held alert of every repair old enough to
judge; while account repair is on, the pass keeps its account views, chooses at most one account and
repairs it with the budget the clock and wedge steps left. A repair that may have written holds its
account's ``account-short`` alerts until the first regular pass at least the last
``verify_after_s`` after it, on every pass in between (rechecks and younger regular passes). An
alert says why repair did not put its fault right, and an alert released by this pass carries the
repair's outcome (:func:`~soundtouch_watchdog.domain.account_report.repair_notes`). While account
repair is latched off for the site, every digest says so.
"""

from __future__ import annotations

import dataclasses
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from ..domain.account_report import latch_line, owed_account_reports, repair_notes
from ..domain.account_view import RepairInputs, account_of, account_readings, observe_accounts
from ..domain.baseline import account_ending_width, baseline_findings, merge_findings, promote
from ..domain.classify import classify_site, nothing_to_watch
from ..domain.clock_repair import ahead_times_noted, clock_candidates, interrupt_stale, kept_records
from ..domain.clock_report import owed_reports
from ..domain.digest import DigestContext, VersionChange
from ..domain.findings import FindingKind
from ..domain.notify import notifier_findings
from ..domain.observe import last_seen_presets, observe
from ..domain.policy import confirm, fold, withheld
from ..domain.presence import observed_presence
from ..domain.readings import DeviceListing, ServiceStatus
from ..domain.repair_choice import choose_repair, judged_in_order, refusal_of
from ..domain.repair_types import Refusal, RefusalReason
from ..domain.routing import RepairReports, route_digest, with_routed_repairs
from ..domain.watch import AlertKey, WatchState
from ..domain.wedge_choice import choose_press
from ..domain.wedge_notes import wedge_notes
from ..domain.wedge_repair import WedgePolicy, WedgeRecord
from ..domain.wedge_report import owed_wedge_reports
from ..domain.wifi import NetworkState, judge_network
from ..domain.wifi_link import NO_LINKS, judged_links, link_findings
from .account_repair import AccountRepairRun, repair_first_account
from .clock_repair import ClockRepairRun, repair_clocks
from .site import read_site
from .wedge_repair import WedgePorts, WedgeRepairRun, run_press

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping
    from datetime import tzinfo

    from ..domain.account_repair import AccountRepairPolicy, AccountRepairs, LatchWords
    from ..domain.account_report import AccountReport
    from ..domain.clock_repair import ClockReading, ClockRepairPolicy, ClockRepairRecord
    from ..domain.clock_report import ClockReport
    from ..domain.findings import Finding
    from ..domain.policy import AlertPolicy, Folded
    from ..domain.readings import DeviceRef, SiteReading
    from ..domain.repair import RepairPlan
    from ..domain.routing import MessageRouting, Routed
    from ..domain.watch import Baseline, KeyState
    from ..domain.wedge_report import WedgeReport
    from ..domain.wifi_link import LinkPolicy, LinkView
    from .account_repair import AccountRepairPorts, AccountRepairResult
    from .clock_repair import ClockRepairPorts
    from .confirm_clock import ConfirmClock
    from .pass_guard import PassGuard
    from .ports import StateStore
    from .site import SiteAccess
    from .state import FirstPassSummary, StoredState
    from .wifi_link import LinkWatch
    from .wifi_set import WifiSetRecorder

__all__ = [
    "NO_WEDGE_REPAIR",
    "AccountRepairConfig",
    "AccountStep",
    "PassConfig",
    "PassKind",
    "PassOutcome",
    "PassPorts",
    "account_repair_run",
    "account_saver",
    "fallback_devices",
    "log_pass",
    "pass_ending_width",
    "repair_accounts",
    "run_pass",
]

logger = logging.getLogger(__name__)


class PassKind(StrEnum):
    """Which pass the loop runs; the value names it in the log line.

    ``SITE`` reads the service and every speaker (their clocks included, decision 4). ``STATION``
    also probes every preset stream. ``RECHECK`` confirms the alerts held for confirmation and
    moves nothing else (:func:`~soundtouch_watchdog.domain.policy.confirm`); it probes the streams
    only when a held key is a station's.
    """

    SITE = "site"
    STATION = "station"
    RECHECK = "recheck"


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountRepairConfig:
    """What the account repair step runs on, taken from the settings once.

    Attributes:
        policy: What the owner switched on; ``policy.enabled`` false updates no view and repairs
            nothing, though records left from before are still judged and reported. The views
            stored stay as they are (pruned with their account), so once repair is back on a
            view that still reads the same keeps its time toward the quiet period.
        settle_s: Seconds waited after the last write.
        quiet_s: How long the account must have stood unchanged before a write.
        min_age_s: How old a repair must be before a regular pass's reading judges it (the last
            ``verify_after_s``).
        service_budget_s: The longest one service call of the re-read takes.
        budget_advice: What a plan the whole repair budget can never carry says to raise, given the
            seconds it needs.
        site_pass_s: The site pass interval: a gap between passes above twice it breaks every
            speaker's run of answering passes (:func:`~..domain.presence.observed_presence`).
    """

    policy: AccountRepairPolicy
    settle_s: int
    quiet_s: int
    min_age_s: int
    service_budget_s: float
    budget_advice: Callable[[float], str]
    site_pass_s: int


#: The wedge repair of a pass configured without one: switched off, a dry run.
NO_WEDGE_REPAIR = WedgePolicy(enabled=False, dry_run=True, window_s=21_600, back_off_s=70, settle_s=5)


@dataclass(frozen=True, slots=True, kw_only=True)
class PassConfig:
    """What a pass runs on, taken from the settings once.

    Attributes:
        policy: Thresholds, cooldown and confirm hold.
        max_parallel: Most speakers (or streams) read at once.
        clock_tolerance_s: Allowed speaker clock offset, judged against the wall time each clock was read at.
        site: The site's name in every message subject.
        account_ending_chars: The fewest last characters of an account id a message's group label
            shows; more when two accounts end alike.
        tz: The zone message times are shown in; ``None`` for the host's own.
        routing: Which messages each configured notifier is sent.
        clock_repair: What the owner switched on for the clock repair.
        repair_budget_s: Seconds of wall time the repair steps may take in one pass together, from
            the clock step's start: the account step gets what the clock and wedge steps left.
        clock_read_budget_s: The longest one read of a speaker takes (its speaker budget); each
            repair step reserves it before each read.
        account_repair: What the owner switched on for the account repair, and its schedule.
        wedge_repair: What the owner switched on for the wedge repair; its step runs before the
            account step, on what the clock step left of the repair budget.
        latch_words: What the site latch stops, as the configured kinds name it, for every line
            that announces the latch.
        wifi_exclude: Speaker names and device ids the Wi-Fi set never holds.
        link: When a speaker's Wi-Fi link is bad; ``None`` while sampling is off, which judges none.
    """

    policy: AlertPolicy
    max_parallel: int
    clock_tolerance_s: int
    site: str
    account_ending_chars: int
    routing: MessageRouting
    clock_repair: ClockRepairPolicy
    repair_budget_s: float
    clock_read_budget_s: float
    account_repair: AccountRepairConfig
    latch_words: LatchWords
    tz: tzinfo | None = None
    wedge_repair: WedgePolicy = NO_WEDGE_REPAIR
    wifi_exclude: frozenset[str] = frozenset()
    link: LinkPolicy | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PassOutcome:
    """What one pass read, found and made due, and the state it saved.

    Attributes:
        kind: The pass that ran.
        now: Epoch seconds of the pass's start, from the Clock port. Not the time to record a
            delivery at: a delivery is recorded at the Clock's reading once it was delivered,
            which is when the cooldown starts.
        site: What the pass read.
        findings: What it found, merged to one finding per alert key.
        folded: The streaks after the pass and what is due. The delivery record passes it to
            ``record_delivery`` with the keys loaded at record time, never writes its keys back.
        routed: Each configured notifier's own message and the parts it carries (``message`` is
            ``None`` where the notifier has nothing due to carry).
        state: The state the pass saved.
        duration_s: Seconds from taking the lock to the saved state.
        first_pass_summary_since: The first-pass summary the messages carry, named by its
            ``due_since`` (what ``StoredState.first_pass_summary_delivered`` compares); ``None``
            when it carries none.
        clock_reports: Every clock repair report owed after the pass, whether or not a notifier
            carries it; the delivery record marks each one a carrier took, and settles at once
            those no notifier carries.
        account_reports: Every account repair report owed after the pass, settled the same way.
        wedge_reports: Every wedge repair report owed after the pass, settled the same way.
        wedge_tried: The speaker this pass's wedge step tried, by device id, with its record; empty
            when it tried none. A step that sent no key is among them.
    """

    kind: PassKind
    now: int
    site: SiteReading
    findings: tuple[Finding, ...]
    folded: Folded
    routed: Mapping[str, Routed]
    state: StoredState
    duration_s: float
    first_pass_summary_since: int | None = None
    clock_reports: tuple[ClockReport, ...] = ()
    account_reports: tuple[AccountReport, ...] = ()
    wedge_reports: tuple[WedgeReport, ...] = ()
    wedge_tried: Mapping[str, WedgeRecord] = field(default_factory=dict[str, WedgeRecord])


@dataclass(frozen=True, slots=True)
class _Pass:
    kind: PassKind
    now: int
    probe_stations: bool
    config: PassConfig
    #: How many last characters of an account id every part of the pass shows: sized once, over
    #: every account it can name, before any step drops one.
    ending_width: int
    #: What this pass read of the Wi-Fi links; without windows it judges none.
    links: LinkView = NO_LINKS
    #: The speakers ``serve``'s looks found stuck; ``None`` when nobody looks.
    stuck: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class _Judged:
    findings: tuple[Finding, ...]
    folded: Folded
    state: StoredState
    routed: Mapping[str, Routed]
    reports: RepairReports


@dataclass(frozen=True, slots=True)
class _Repaired:
    """The pass after its repair steps: what it read, its state, and what the account step refused and released."""

    site: SiteReading
    state: StoredState
    refused: tuple[Refusal, ...] = ()
    released: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class PassPorts:
    """What ``serve`` runs a pass with beyond the site and the store; a command's pass leaves each ``None``.

    Attributes:
        guard: How ``serve`` bounds the lock wait and the pass's working time; ``None`` waits for
            the lock as long as it takes and runs no deadline.
        clock_repair: The clock setter ``serve`` repairs through; ``None`` plans only dry runs: a
            live plan has no setter to run through, so it is not planned.
        account_repair: The writer ``serve`` adopts presets through and the storer it stores a
            speaker's button through, with the settle's wait; ``None`` runs every plan as a dry run.
        wedge_repair: The presser ``serve`` presses POWER through, with the settle's wait (a dry
            run waits its settle too); ``None`` runs every plan as a dry run, waiting with
            ``time.sleep``.
        wifi_set: What writes the set of Wi-Fi speakers; ``None`` while sampling is off.
        links: What reads each Wi-Fi speaker's last hour of samples; ``None`` while sampling is off.
        confirm_clock: What ``serve`` remembers of each alert's confirm hold from pass to pass, so a
            host clock set in between neither ends nor stretches it; ``None`` takes a hold as stored.
        stuck: The speakers ``serve``'s looks between the passes found stuck
            (:mod:`~..domain.wedge_watch`): the wedge step may press these alone, and need not
            wait for their alert. ``None`` when nobody looks.
    """

    guard: PassGuard | None = None
    clock_repair: ClockRepairPorts | None = None
    account_repair: AccountRepairPorts | None = None
    wedge_repair: WedgePorts | None = None
    wifi_set: WifiSetRecorder | None = None
    links: LinkWatch | None = None
    confirm_clock: ConfirmClock | None = None
    stuck: frozenset[str] | None = None


def run_pass(
    access: SiteAccess, store: StateStore, *, kind: PassKind, config: PassConfig, ports: PassPorts | None = None
) -> PassOutcome:
    """Run one watched pass under the state lock and save its state.

    The lock is taken here, not by the caller, so no pass can run without it (the store refuses
    a load or a save outside it besides). ``serve`` passes its ``guard``: the wait for the lock is
    then bounded, the pass deadline is armed once the lock is held, and it grows with the waves
    of reads the site takes. Without one the pass waits for the lock as long as it takes and runs
    no deadline. A normal pass carries the corrupt notice and the failing-pass streak through
    unchanged: reporting them is the loop's business once a message was delivered.

    Between the read and the judgement it repairs reset clocks (:mod:`.clock_repair`): a clock
    whose repair held is judged by its verify read and raises no ``clock-reset``; one that did not
    hold keeps its finding. A clock repair record left ``in-progress`` by a pass that was killed
    is marked ``interrupted`` first, keeping its window; an account repair record or a press left
    so is marked ``interrupted`` once the site is read, and latches account and wedge repair off.
    A regular pass then judges every earlier account repair and press by what it read, before
    either repair step chooses: a latch a verdict sets (a press read woken) stops this pass's
    repairs too. The wedge step (:mod:`.wedge_repair`) runs before the account step; a pass whose
    wedge step ran repairs no account: one repair per pass, site-wide.

    While Wi-Fi sampling is on (``ports.wifi_set`` given), a site or station pass records the set of
    Wi-Fi speakers from what it read (:mod:`.wifi_set`), right after the read; a refused write is
    a warning, never a failed pass.

    Args:
        access: Open connections for this pass; its clock supplies the pass's time.
        store: The state store; ``serve``'s creates the state file.
        kind: Which pass to run.
        config: Thresholds, parallelism, clock tolerance and message naming.
        ports: The guard and the repair and Wi-Fi ports ``serve`` runs the pass with; ``None``
            (a command's pass) runs with none of them.

    Returns:
        What the pass read, found and made due, and the state it saved. Nothing is delivered and
        nothing is logged: the caller writes the pass's one log line with :func:`log_pass`.

    Raises:
        StateLockBusyError: The guard's bound passed before the lock was free; nothing was read.
    """
    ports = PassPorts() if ports is None else ports
    guard = ports.guard
    with store.lock() if guard is None else guard.hold():
        started = time.monotonic()
        loaded = store.load()
        now = access.clock.now()
        # Here, before anything reads a record: every save of this pass stores what it noted.
        clock_repairs = ahead_times_noted(
            interrupt_stale(loaded.clock_repairs), now=now, window_s=config.clock_repair.window_s
        )
        account_repairs = loaded.account_repairs.with_times_ahead_noted(now=now)
        # Both repair steps and the fold read the holds from here, so none of them sees a jump of the clock.
        confirm_clock = ports.confirm_clock
        watch = loaded.watch
        if confirm_clock is not None:
            watch = dataclasses.replace(watch, keys=confirm_clock.restated(watch.keys, now=now))
        prior = dataclasses.replace(loaded, watch=watch, clock_repairs=clock_repairs, account_repairs=account_repairs)
        probe_stations = _probes_stations(kind, prior.watch.keys)
        site = read_site(
            access,
            max_parallel=config.max_parallel,
            probe_stations=probe_stations,
            fallback_devices=fallback_devices(prior.watch.baselines),
            progress=guard,
        )
        width = pass_ending_width(prior, shortest=config.account_ending_chars, site=site)
        this = _Pass(kind, now, probe_stations, config, width, stuck=ports.stuck)
        _record_wifi_set(ports.wifi_set, site, this)
        this = dataclasses.replace(this, links=_links(ports.links, site, prior.watch, this))
        prior = _interrupted(prior, site, this)
        run = _clock_repair_run(access, this, ports=ports.clock_repair, save=_saver(store, prior))
        clocked = _judged(_repaired(site, prior, this=this, run=run), this)
        findings = _findings(clocked.site, clocked.state, this)
        pressed = _wedge_step(
            clocked,
            findings,
            this=this,
            run=_wedge_run(
                access,
                this,
                # The wedge step presses with what the clock step left of the budget.
                budget_s=clocked.left_s,
                ports=WedgePorts() if ports.wedge_repair is None else ports.wedge_repair,
                save=account_saver(store, clocked.state),
            ),
        )
        repaired = _account_step(
            clocked.site,
            pressed,
            findings,
            this=this,
            run=dataclasses.replace(
                account_repair_run(
                    access,
                    config=config,
                    ending_width=this.ending_width,
                    ports=ports.account_repair,
                    save=account_saver(store, pressed.state),
                ),
                # The account step repairs with what the clock and wedge steps left of the budget.
                budget_s=pressed.left_s,
            ),
        )
        judged = _judge(repaired, findings, this)
        store.save(judged.state)
        if confirm_clock is not None:
            confirm_clock.remember(judged.state.watch.keys, now=now)
        duration_s = time.monotonic() - started
    return PassOutcome(
        kind=kind,
        now=this.now,
        site=repaired.site,
        findings=judged.findings,
        folded=judged.folded,
        routed=judged.routed,
        state=judged.state,
        duration_s=duration_s,
        first_pass_summary_since=_summary_carried(judged.state),
        clock_reports=judged.reports.clock,
        account_reports=judged.reports.account,
        wedge_reports=judged.reports.wedge,
        wedge_tried=pressed.tried,
    )


def _record_wifi_set(recorder: WifiSetRecorder | None, site: SiteReading, this: _Pass) -> None:
    # Every kind reads every speaker, but a station pass stands in for its tick's site pass (the
    # first pass after a start is one), while a recheck only confirms held alerts and moves nothing
    # else (PassKind): the set follows the regular cadence.
    if recorder is None or this.kind is PassKind.RECHECK:
        return
    recorder.record(site.speakers, listed=_listed(site), exclude=this.config.wifi_exclude, read_at=this.now)


def _links(watch: LinkWatch | None, site: SiteReading, known: WatchState, this: _Pass) -> LinkView:
    # Read after the set was recorded, on every kind of pass: a recheck confirms a held wifi-link
    # alert too. It records no set, so a speaker this pass found on a cable is left out here.
    if watch is None or this.config.link is None:
        return this.links
    watch.tell_deaf(this.config.routing.deaf_to_links())
    view = watch.read(_speaker_names(site, known.baselines), policy=this.config.link, now=this.now)
    view = view.of((view.windows or {}).keys() - _wired(site))
    # With the service down too: a speaker with a last-known-good stays judged, a retired one has none.
    answered = {reading.resolved().device.device_id for reading in site.speakers}
    return view.of(_expected(site, known) | answered)


def _clock_repair_run(
    access: SiteAccess,
    this: _Pass,
    *,
    ports: ClockRepairPorts | None,
    save: Callable[[Mapping[str, ClockRepairRecord]], None],
) -> ClockRepairRun:
    config = this.config
    return ClockRepairRun(
        policy=config.clock_repair,
        budget_s=config.repair_budget_s,
        read_budget_s=config.clock_read_budget_s,
        reader=access.speakers,
        clock=access.clock,
        ports=ports,
        save=save,
    )


def _interrupted(prior: StoredState, site: SiteReading, this: _Pass) -> StoredState:
    # A record a killed pass left in progress may have written: latched before anything else runs.
    repairs = prior.account_repairs.interrupted(now=this.now, ending_chars=this.ending_width)
    return dataclasses.replace(prior, account_repairs=repairs)


def pass_ending_width(state: StoredState, *, shortest: int, site: SiteReading | None = None) -> int:
    """How many last characters of each account id one pass, or one command, shows: one width per output.

    One ending for every account an output names, in messages, refusals and latches alike: sized
    over every account it starts with, so a record or view a later step drops still widens it, and
    no step's account is missing from it (they all come from the site or the state). A command that
    reads no site (``self-check``, ``repair-reset``) sizes it over the state alone.

    Args:
        state: The state as loaded.
        shortest: The fewest characters shown (``alerts.account_ending_chars``).
        site: What the pass read; ``None`` when nothing was read.

    Returns:
        The ending's width.
    """
    repairs = state.account_repairs
    accounts = (*_accounts(site, state.watch.baselines).values(), *repairs.records, *repairs.views)
    return account_ending_width(accounts, shortest=shortest)


def _saver(store: StateStore, prior: StoredState) -> Callable[[Mapping[str, ClockRepairRecord]], None]:
    # The write-ahead save: the state as loaded, with the records so far, so a pass killed in an
    # ssh call leaves its in-progress record behind and nothing else of its own.
    def save(records: Mapping[str, ClockRepairRecord]) -> None:
        store.save(dataclasses.replace(prior, clock_repairs=records))

    return save


@dataclass(frozen=True, slots=True)
class _Clocked:
    """The pass after its clock step, and the repair budget the step left."""

    site: SiteReading
    state: StoredState
    left_s: float


def _repaired(site: SiteReading, prior: StoredState, *, this: _Pass, run: ClockRepairRun) -> _Clocked:
    clocked = _clocks_set(site, prior, this=this, run=run)
    # Every pass, the step's or not: a speaker the pass read keeps its record (read_site reads every
    # speaker with a last-known-good too), a departed one's goes once nothing needs it.
    known = {reading.device.device_id for reading in site.speakers}
    records = kept_records(clocked.state.clock_repairs, known=known, now=this.now, window_s=run.policy.window_s)
    return dataclasses.replace(clocked, state=dataclasses.replace(clocked.state, clock_repairs=records))


def _clocks_set(site: SiteReading, prior: StoredState, *, this: _Pass, run: ClockRepairRun) -> _Clocked:
    # A preliminary classification finds the reset clocks; the judgement then sees each repaired
    # clock as its verify read found it.
    preliminary = classify_site(site, now=this.now, clock_tolerance_s=this.config.clock_tolerance_s)
    candidates = clock_candidates(preliminary)
    if not candidates:
        return _Clocked(site, prior, run.budget_s)
    repaired = repair_clocks(candidates, site=site, records=prior.clock_repairs, run=run)
    state = dataclasses.replace(prior, clock_repairs=repaired.records)
    return _Clocked(_with_verified(site, repaired.held), state, repaired.left_s)


def _judged(clocked: _Clocked, this: _Pass) -> _Clocked:
    # Judged before either repair step chooses: a press this pass reads woken latches before the
    # wedge step could press another speaker (OQ-B: a wrong press stops further presses at once),
    # and the account step sees the same latch. Judging runs on every regular pass, repair on or
    # off: a record left from before is still owed its verdict. A recheck can run seconds after a
    # repair, inside the player's cache lag: only a regular pass judges.
    if this.kind is PassKind.RECHECK:
        return clocked
    repairs = clocked.state.account_repairs.judged(
        account_readings(clocked.site),
        now=this.now,
        min_age_s=this.config.account_repair.min_age_s,
        ending_chars=this.ending_width,
    )
    state = dataclasses.replace(clocked.state, account_repairs=repairs)
    return dataclasses.replace(clocked, state=state)


@dataclass(frozen=True, slots=True)
class _Pressed:
    """The pass after its wedge step, the repair budget it left, and whom a key may have reached."""

    state: StoredState
    left_s: float
    #: The speaker a POWER key may have reached on this pass: the pass's one repair. ``None`` when
    #: the step planned none, the budget refused it, or it sent no key (cleared, a press never
    #: sent, a dry run): no key, nothing an account repair's verdict could be confused with.
    name: str | None = None
    #: The speaker the step tried, by device id, with its record, whether or not a key was sent.
    tried: Mapping[str, WedgeRecord] = field(default_factory=dict[str, WedgeRecord])


def _wedge_run(
    access: SiteAccess,
    this: _Pass,
    *,
    budget_s: float,
    ports: WedgePorts,
    save: Callable[[AccountRepairs], None],
) -> WedgeRepairRun:
    return WedgeRepairRun(
        policy=this.config.wedge_repair,
        budget_s=budget_s,
        read_budget_s=this.config.clock_read_budget_s,
        reader=access.speakers,
        clock=access.clock,
        ports=ports,
        save=save,
    )


def _wedge_step(clocked: _Clocked, findings: tuple[Finding, ...], *, this: _Pass, run: WedgeRepairRun) -> _Pressed:
    # Refusals are logged only: an alert's repair notes name the account repair's refusals.
    prior = clocked.state
    repairs = prior.account_repairs
    inputs = RepairInputs(
        findings=findings, site=clocked.site, watch=prior.watch, repairs=repairs, now=this.now, stuck=this.stuck
    )
    choice = choose_press(inputs, policy=this.config.wedge_repair, alerts=this.config.policy)
    for refusal in choice.refused:
        if refusal.reason is not RefusalReason.DISABLED:
            logger.info("wedge repair refused (%s) for %s: %s", refusal.reason.value, refusal.subject, refusal.detail)
    if choice.plan is None:
        return _Pressed(prior, clocked.left_s)
    result = run_press(choice.plan, repairs, run=run)
    state = dataclasses.replace(prior, account_repairs=result.repairs)
    if result.record is None:
        refused = result.refused
        if refused is not None:
            logger.warning(
                "wedge repair refused (%s) for %s: %s", refused.reason.value, refused.subject, refused.detail
            )
        return _Pressed(state, result.left_s)
    record = result.record
    logger.info("wedge repair of %s: %s, %s", record.name, record.result.value, record.detail)
    name = record.name if record.may_have_pressed else None
    return _Pressed(state, result.left_s, name, tried={choice.plan.device.device_id: record})


def account_repair_run(
    access: SiteAccess,
    *,
    config: PassConfig,
    ending_width: int,
    ports: AccountRepairPorts | None,
    save: Callable[[AccountRepairs], None],
) -> AccountRepairRun:
    """What one account repair step runs on, from the pass's settings: the pass's and the ``repair`` command's.

    Its budget is the whole repair budget; a pass replaces it with what its clock and wedge steps left.

    Args:
        access: Open connections to the site; its clock gives every time.
        config: The pass's settings: the account repair's policy and timings, the budgets and the read limits.
        ending_width: How many last characters of an account id the step's refusals and latches show.
        ports: The writer to adopt through, the storer to store through and the settle's wait;
            ``None`` runs dry.
        save: The write-ahead save (:func:`account_saver`).

    Returns:
        The run.
    """
    account = config.account_repair
    return AccountRepairRun(
        policy=account.policy,
        ending_width=ending_width,
        budget_s=config.repair_budget_s,
        whole_budget_s=config.repair_budget_s,
        budget_advice=account.budget_advice,
        read_budget_s=config.clock_read_budget_s,
        service_budget_s=account.service_budget_s,
        max_parallel=config.max_parallel,
        settle_s=account.settle_s,
        quiet_s=account.quiet_s,
        site=access,
        clock=access.clock,
        ports=ports,
        save=save,
    )


def account_saver(store: StateStore, prior: StoredState) -> Callable[[AccountRepairs], None]:
    """The write-ahead save of an account repair: ``prior`` with the account repairs it is given.

    A pass hands it the state after its clock step and the ``repair`` command the state it loaded
    under the lock, so a process killed in an adopt or the settle leaves the record in progress
    behind and nothing else of its own.

    Args:
        store: The state store, whose lock the caller holds.
        prior: The state the record is saved into.

    Returns:
        The save.
    """

    def save(repairs: AccountRepairs) -> None:
        store.save(dataclasses.replace(prior, account_repairs=repairs))

    return save


def _account_step(
    site: SiteReading, pressed: _Pressed, findings: tuple[Finding, ...], *, this: _Pass, run: AccountRepairRun
) -> _Repaired:
    # Releasing runs on every regular pass, account repair on or off: a held alert must never stay
    # held. The records come judged (:func:`_judged`).
    prior = pressed.state
    repairs = _with_presence(prior.account_repairs, site, prior.watch, this=this, policy=run.policy)
    regular = this.kind is not PassKind.RECHECK
    min_age_s = this.config.account_repair.min_age_s
    refused: tuple[Refusal, ...] = ()
    if run.policy.enabled and pressed.name is not None:
        refused = _one_per_pass(findings, pressed.name, policy=run.policy)
    elif run.policy.enabled:
        inputs = RepairInputs(findings=findings, site=site, watch=prior.watch, repairs=repairs, now=this.now)
        step = repair_accounts(inputs, run=run, alerts=this.config.policy)
        repairs, refused = step.repairs, step.refused
    # Released only after this pass's own repair: its write-ahead saves keep every hold, so a pass
    # killed in another account's settle leaves the hold for the next pass to release, with its note.
    released: frozenset[str] = frozenset()
    if regular:
        judged = repairs
        repairs = judged.released(now=this.now, min_age_s=min_age_s)
        released = _released(judged, repairs)
    known = {account for account in _accounts(site, prior.watch.baselines).values() if account}
    repairs = repairs.pruned(accounts=known, now=this.now, window_s=run.policy.window_s)
    return _Repaired(site, dataclasses.replace(prior, account_repairs=repairs), refused, released)


def _with_presence(
    repairs: AccountRepairs, site: SiteReading, watch: WatchState, *, this: _Pass, policy: AccountRepairPolicy
) -> AccountRepairs:
    # Every pass, recheck included, since each reads the site: the restore from peers needs the
    # last pass a speaker held a button and whether its peers answered on every pass since. Kept
    # only while the short repair is on; a site that does not repair short carries none.
    if not policy.repairs_shorts:
        return dataclasses.replace(repairs, presence={}) if repairs.presence else repairs
    presence = observed_presence(
        repairs.presence, site, watch, now=this.now, site_pass_s=this.config.account_repair.site_pass_s
    )
    return dataclasses.replace(repairs, presence=presence)


def _one_per_pass(findings: tuple[Finding, ...], pressed: str, *, policy: AccountRepairPolicy) -> tuple[Refusal, ...]:
    # Every preset fault the account step would have judged, in the order it judges them.
    detail = f"one repair per pass: {pressed} was pressed POWER on this one"
    refused = tuple(
        refusal_of(f, Refusal(RefusalReason.ONE_PER_PASS, f.subject, detail)) for f in judged_in_order(findings, policy)
    )
    for refusal in refused:
        logger.info("account repair refused (%s) for %s: %s", refusal.reason.value, refusal.subject, refusal.detail)
    return refused


def _released(before: AccountRepairs, after: AccountRepairs) -> frozenset[str]:
    return frozenset(
        account
        for account, record in before.records.items()
        if record.holds_alert and not after.records[account].holds_alert
    )


@dataclass(frozen=True, slots=True)
class AccountStep:
    """What one account repair step left.

    Attributes:
        repairs: The account repairs after it, the newest look at each account taken in.
        refused: Every refusal: the last choice's, then each attempt's.
        attempts: Every attempt in order; only the last can have been performed.
    """

    repairs: AccountRepairs
    refused: tuple[Refusal, ...]
    attempts: tuple[AccountRepairResult, ...]


def repair_accounts(
    inputs: RepairInputs, *, run: AccountRepairRun, alerts: AlertPolicy, only_account: str | None = None
) -> AccountStep:
    """Observe every account, choose and perform at most one repair, and take each re-read in.

    The one account step a pass and the ``repair`` command run: the choice
    (:func:`~..domain.repair_choice.choose_repair`), an account refused before its write-ahead
    left out and the others asked again (:func:`~.account_repair.repair_first_account`), and a
    refused attempt's re-read taken into the account's view.

    Args:
        inputs: What the step judges: the findings, the site, the last-known-goods, the account
            repairs and the time.
        run: What the step runs on; without ports, a repair runs dry.
        alerts: The alert policy: the confirm hold a faulty button stands before it is repaired.
        only_account: Judge only this account's findings; ``None`` judges every account.

    Returns:
        The repairs after it, every refusal and every attempt.
    """
    observed = dataclasses.replace(inputs, repairs=observe_accounts(inputs))
    choices: list[tuple[Refusal, ...]] = []

    def choose(excluded: Collection[str]) -> RepairPlan | None:
        # An account refused before its write-ahead is left out; the others are asked again.
        findings = tuple(
            finding
            for finding in observed.findings
            if account_of(finding.subject, observed.site, observed.watch) not in excluded
        )
        choice = choose_repair(
            dataclasses.replace(observed, findings=findings),
            policy=run.policy,
            alerts=alerts,
            ending_width=run.ending_width,
            only_account=only_account,
        )
        choices.append(choice.refused)
        return choice.plan

    attempts = repair_first_account(choose, run, observed.repairs)
    repairs = attempts[-1].repairs if attempts else observed.repairs
    repairs = _with_rereads(dataclasses.replace(observed, repairs=repairs), attempts, run=run)
    chosen = choices[-1] if choices else ()
    # An attempt's refusal is logged where the attempt ended, at the level its cause deserves.
    for refusal in chosen:
        logger.info("account repair refused (%s) for %s: %s", refusal.reason.value, refusal.subject, refusal.detail)
    return AccountStep(repairs, (*chosen, *_attempt_refusals(attempts)), attempts)


def _with_rereads(
    inputs: RepairInputs, attempts: tuple[AccountRepairResult, ...], *, run: AccountRepairRun
) -> AccountRepairs:
    # A refused attempt's re-read is the newest look at its account: the views take it, by the
    # same rule as the pass's own readings, at the time it is taken in (never earlier than the
    # re-read, so a change it saw restarts the quiet period no earlier than it was seen).
    fresh = {
        device_id: reading
        for attempt in attempts
        if attempt.outcome.refusal is not None and attempt.reread is not None
        for device_id, reading in attempt.reread.items()
    }
    if not fresh:
        return inputs.repairs
    speakers = tuple(fresh.get(reading.device.device_id, reading) for reading in inputs.site.speakers)
    site = dataclasses.replace(inputs.site, speakers=speakers)
    return observe_accounts(dataclasses.replace(inputs, site=site, now=run.clock.now()))


def _attempt_refusals(attempts: tuple[AccountRepairResult, ...]) -> tuple[Refusal, ...]:
    return tuple(refusal for attempt in attempts if (refusal := attempt.outcome.refusal) is not None)


def _with_verified(site: SiteReading, held: Mapping[str, ClockReading]) -> SiteReading:
    speakers = tuple(
        reading
        if (verify := held.get(reading.device.device_id)) is None
        else dataclasses.replace(reading, clock_epoch=verify.epoch, clock_read_at=verify.read_at)
        for reading in site.speakers
    )
    return dataclasses.replace(site, speakers=speakers)


def _probes_stations(kind: PassKind, keys: Mapping[AlertKey, KeyState]) -> bool:
    if kind is PassKind.RECHECK:
        return any(key.kind is FindingKind.STATION_DEAD and state.confirm_at is not None for key, state in keys.items())
    return kind is PassKind.STATION


def _expected(site: SiteReading, watch: WatchState) -> frozenset[str]:
    return _listed(site) | frozenset(watch.baselines)


def _listed(site: SiteReading) -> frozenset[str]:
    # An entry that names only an address stands for the speaker read there, once that is known.
    named = {each.device.ip: each.device.device_id for each in site.speakers if each.device.device_id != each.device.ip}
    return frozenset(named.get(device.device_id, device.device_id) for device in site.listed)


def _findings(site: SiteReading, prior: StoredState, this: _Pass) -> tuple[Finding, ...]:
    # One set of findings per pass: the account step chooses from the same ones the fold judges.
    watch = prior.watch
    listing = DeviceListing(site.listed, site.unreadable_device_entries)
    classified = classify_site(site, now=this.now, clock_tolerance_s=this.config.clock_tolerance_s)
    expected = _expected(site, watch)
    return tuple(
        merge_findings(
            (
                *classified,
                *nothing_to_watch(site, expected=expected),
                *baseline_findings(
                    site, watch.baselines, listing=listing, account_ending_chars=this.config.account_ending_chars
                ),
                *notifier_findings(prior.notifier_health, policy=this.config.policy),
                *_link_findings(site, watch, this),
            )
        )
    )


def _link_findings(site: SiteReading, watch: WatchState, this: _Pass) -> tuple[Finding, ...]:
    if this.config.link is None:
        return ()
    return link_findings(this.links, _speaker_names(site, watch.baselines), policy=this.config.link)


def _judge(repaired: _Repaired, findings: tuple[Finding, ...], this: _Pass) -> _Judged:
    site, prior = repaired.site, repaired.state
    watch = prior.watch
    expected = _expected(site, watch)
    last_seen = last_seen_presets(watch.last_seen, site)
    observed = observe(site, expected=expected, last_seen=last_seen, stations_probed=this.probe_stations)
    link, wired = this.config.link, _wired(site)
    if link is not None:
        observed = dataclasses.replace(
            observed, good_links=this.links.good(link) | wired, bad_links=this.links.bad(link)
        )
    names = _speaker_names(site, watch.baselines)
    keys = judged_links(watch.keys, this.links, names, policy=link, wired=wired)
    step = confirm if this.kind is PassKind.RECHECK else fold
    folded = step(keys, findings, observed, now=this.now, policy=this.config.policy)
    # A repair that may have written holds its account's alert until a regular pass can judge it.
    folded = withheld(folded, prior.account_repairs.held_keys(), prior=watch.keys)
    baselines = promote(watch.baselines, site, findings, now=this.now)
    service_version, version_change = _version(prior, site, now=this.now)
    state = dataclasses.replace(
        prior,
        watch=WatchState(keys=folded.keys, baselines=baselines, last_seen=last_seen, last_pass_at=this.now),
        service_version=service_version,
        version_change=version_change,
        first_pass_summary=_first_pass_summary(prior.first_pass_summary, site, expected=expected, now=this.now),
    )
    names = _speaker_names(site, baselines)
    # One width for every part of the message: the reports here and the digest's group labels.
    width = this.ending_width
    clock = owed_reports(state.clock_repairs, names=names, window_s=this.config.clock_repair.window_s)
    account = owed_account_reports(
        state.account_repairs, names=names, window_s=this.config.account_repair.policy.window_s, ending_chars=width
    )
    wedge = owed_wedge_reports(state.account_repairs, names=names, words=this.config.latch_words)
    reports = RepairReports(clock=clock, account=account, wedge=wedge)
    notes = repair_notes(
        state.account_repairs,
        repaired.refused,
        names=names,
        held_back=state.account_repairs.held_back(now=this.now, policy=this.config.account_repair.policy),
        released=repaired.released,
    )
    # Keyed by the wedged alert, never by account-short: the two sets of notes cannot collide.
    notes |= wedge_notes(state.account_repairs, now=this.now, policy=this.config.wedge_repair, tz=this.config.tz)
    context = _digest_context(site, state, this=this, notes=notes)
    routed = _routed(state, folded, this=this, context=context, reports=reports)
    return _Judged(findings, folded, state, routed, reports)


def _wired(site: SiteReading) -> frozenset[str]:
    return frozenset(
        reading.device.device_id
        for reading in site.speakers
        if reading.reachable and judge_network(reading.network).state is NetworkState.WIRED
    )


def _summary_carried(state: StoredState) -> int | None:
    summary = state.first_pass_summary
    return summary.due_since if summary.due else None


def _first_pass_summary(
    prior: FirstPassSummary, site: SiteReading, *, expected: frozenset[str], now: int
) -> FirstPassSummary:
    # Due from the first pass that could take at least one last-known-good, and owed until a
    # delivery settles it: a pass with the service down, or one whose expected set is empty (the
    # service listed nothing and no last-known-good exists yet), takes none, so it defers the
    # summary rather than consuming it with nothing to show.
    if prior.delivered or prior.due_since is not None or site.service.status is not ServiceStatus.UP or not expected:
        return prior
    return dataclasses.replace(prior, due_since=now)


def _version(prior: StoredState, site: SiteReading, *, now: int) -> tuple[str | None, VersionChange | None]:
    service = site.service
    if service.status is not ServiceStatus.UP or not service.version:
        return prior.service_version, prior.version_change
    if prior.service_version is None or prior.service_version == service.version:
        return service.version, prior.version_change
    return service.version, VersionChange(old=prior.service_version, new=service.version, at=now)


def _speaker_names(site: SiteReading, baselines: Mapping[str, Baseline]) -> dict[str, str]:
    # A report may be about a speaker this pass did not read: its last-known-good still names it.
    names = {device_id: baseline.device.name for device_id, baseline in baselines.items()}
    names.update((reading.device.device_id, reading.device.name) for reading in site.speakers)
    return names


def _digest_context(
    site: SiteReading, state: StoredState, *, this: _Pass, notes: Mapping[AlertKey, str]
) -> DigestContext:
    latch = state.account_repairs.latch
    return DigestContext(
        site=this.config.site,
        accounts=_accounts(site, state.watch.baselines),
        account_ending_chars=this.config.account_ending_chars,
        tz=this.config.tz,
        version_change=state.version_change,
        repair_notes=notes,
        repair_latch="" if latch is None else latch_line(latch, tz=this.config.tz, words=this.config.latch_words),
        ending_width=this.ending_width,
    )


def _routed(
    state: StoredState, folded: Folded, *, this: _Pass, context: DigestContext, reports: RepairReports
) -> Mapping[str, Routed]:
    baselines = state.watch.baselines
    # While the first-pass summary is owed, every message says what is held as last-known-good
    # (decision 11), so an install that starts broken is seen even if the first message was lost.
    taken = dict(baselines) if state.first_pass_summary.due else None
    routing = this.config.routing.by_notifier
    return {
        name: with_routed_repairs(
            route_digest(switches, folded=folded, context=context, first_pass=taken),
            switches=switches,
            reports=reports,
            site=this.config.site,
            tz=this.config.tz,
        )
        for name, switches in routing.items()
    }


def _accounts(site: SiteReading | None, baselines: Mapping[str, Baseline]) -> dict[str, str | None]:
    # Every expected speaker, by resolved id as every finding about a speaker is keyed: the
    # account it reports now, else the one its last-known-good recorded, else None (it said
    # nothing and was never taken). Every expected speaker is read, so each has a reading here;
    # with no reading, the last-known-goods alone.
    accounts: dict[str, str | None] = {device_id: baseline.account for device_id, baseline in baselines.items()}
    for reading in () if site is None else site.speakers:
        if reading.info is not None:
            accounts[reading.device.device_id] = reading.info.account
        else:
            accounts.setdefault(reading.device.device_id, None)
    return accounts


def log_pass(outcome: PassOutcome, *, extra: Mapping[str, object] | None = None, warning: str | None = None) -> None:
    """Write the pass's one structured log line (decision 14).

    The caller writes it once the pass is fully handled, so what only the caller knows (what was
    delivered) joins the same line through ``extra`` instead of a second one. The text names each
    finding kind with its count, in kind order, and the duration to a tenth of a second, so a
    journal that keeps only the text still has them; ``extra`` carries the same counts both nested
    (``pass_findings``) and flat (``pass_findings_<kind>``, the kind's value with every character
    outside ``a-z``, ``0-9`` and ``_`` turned into ``_``).

    Args:
        outcome: The pass.
        extra: More structured fields for the line, such as what was delivered.
        warning: Something the owner should know about how the pass was handled (its delivery
            was not recorded); the line then says it and is logged as a warning.

    Examples:
        A site pass finding one unreachable and one unregistered speaker in 1.34 s logs
        ``site pass: 2 finding(s) [unreachable 1, unregistered 1] in 1.3 s; 0 alert(s) and
        0 recovery(ies) due, 0 held`` with ``pass_findings_unreachable=1`` and
        ``pass_findings_unregistered=1`` among its fields.
    """
    folded = outcome.folded
    counts = dict(sorted(Counter(finding.kind.value for finding in outcome.findings).items()))
    logger.log(
        logging.INFO if warning is None else logging.WARNING,
        "%s pass: %d finding(s)%s in %.1f s; %d alert(s) and %d recovery(ies) due, %d held%s",
        outcome.kind.value,
        len(outcome.findings),
        _kinds_text(counts),
        outcome.duration_s,
        len(folded.alerts),
        len(folded.recoveries),
        len(folded.pending),
        "" if warning is None else f"; {warning}",
        extra={**_pass_fields(outcome, counts), **(extra or {})},
    )


def _kinds_text(counts: Mapping[str, int]) -> str:
    # The kinds go into the text itself because a journal without structured fields keeps only
    # the text; a pass with no findings gets no empty brackets.
    if not counts:
        return ""
    return " [" + ", ".join(f"{kind} {count}" for kind, count in counts.items()) + "]"


_FIELD_UNSAFE = re.compile(r"[^0-9a-z_]")


def _pass_fields(outcome: PassOutcome, counts: Mapping[str, int]) -> dict[str, object]:
    # The nested pass_findings stays for in-process readers; the flat pass_findings_<kind> keys
    # exist because a structured backend such as journald takes one flat field per key and would
    # store the nested dict as one string nobody can query by kind.
    folded = outcome.folded
    return {
        "pass_kind": outcome.kind.value,
        "pass_at": outcome.now,
        "pass_findings": dict(counts),
        **{f"pass_findings_{_FIELD_UNSAFE.sub('_', kind)}": count for kind, count in counts.items()},
        "pass_speakers_read": len(outcome.site.speakers),
        "pass_read_at_last_known_address": len(outcome.site.read_at_last_known_address),
        "pass_alerts_due": len(folded.alerts),
        "pass_recoveries_due": len(folded.recoveries),
        "pass_held": len(folded.pending),
        "pass_message_due": any(r.message is not None for r in outcome.routed.values()),
        "pass_duration_s": round(outcome.duration_s, 3),
    }


def fallback_devices(baselines: Mapping[str, Baseline]) -> tuple[DeviceRef, ...]:
    """Every speaker with a last-known-good, at the address it last answered on, in id order.

    What :func:`~.site.read_site` reads a speaker at when the device list does not name it
    (decision 1); ``accept`` reads the site the same way.
    """
    return tuple(baseline.device for _, baseline in sorted(baselines.items()))
