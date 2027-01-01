"""The serve loop: run the watched pass on a schedule, deliver what it made due, record the delivery.

One pass per tick (plan decision 4): a station pass every ``station_pass_s`` (the first pass after
a start is one, so a watchdog restarted more often than daily still probes its streams), a site
pass every ``site_pass_s``, and a station pass due on a tick replaces that tick's site pass (it
reads everything a site pass reads). A due alert held for confirmation (decision 12) is rechecked
by a :attr:`~.watch_pass.PassKind.RECHECK` pass once its hold ends, whatever the held key's kind:
the fold names that moment (:attr:`~..domain.policy.Folded.recheck_at`). The schedule counts from
the start of the pass that ran, read from the Clock port, so a pass that overran its interval, or
a host that slept, is followed by ONE pass at once and the regular cadence after it, never a burst
of catch-up passes; a clock set back never pushes a pass further off than one interval.

A pass holds the state lock for its reading and its save (decision 5); :func:`~.delivery.deliver_each`
sends its message outside the lock, and the delivery is recorded under the lock taken again, over
the state AS IT IS THEN (:func:`recorded_state`): an ``accept`` between the pass and the record
keeps what it changed. The record is taken at the Clock's reading once the message was delivered,
which is when a cooldown starts. Only then is the pass's one log line written (decision 14).

Before a message is sent, the pass deadline is extended by the sum of the notifiers' budgets
(:attr:`~.ports.Notifier.budget_s`; the settings check the pass still ends inside its interval).
Each notifier is held to its own budget, the second send after a refused Wi-Fi report included, so
a slow or hanging one spends its own share and never the read's or another notifier's: the
deadline cannot end the process before every notifier was tried. While the Wi-Fi speakers are
sampled the extension also holds the time the daily report may take
(:attr:`~.wifi_report.WifiReporter.budget_s`), which is built after the pass released the
state lock. A pass is extended for delivery once: a pass that sent its message and then failed (its
record could not be saved) sends its failing-pass report inside what that extension and its
deadline have left, so no pass works longer than the figure below. What is left is at least the
pass deadline less the longest its read can take under the timeouts' budgets, so that report can
meet the deadline (exit 70) only when ``pass_deadline_s`` is set within the notifiers' budgets of
that longest read (at the defaults 300 s against 195 s + 70 s, so it cannot); the start after it
then tells the gap, in the start message or, where that is sent to nobody, in the log.

One loop runs per state file: :meth:`ServeLoop.run` holds the instance lock
(:attr:`ServePorts.instance`) from before the start message until it returns, and a second loop
on the same state raises :class:`~..domain.errors.ServeAlreadyRunsError` having sent and read
nothing. The per-pass state lock below is a different lock, which ``accept`` takes too.

Every lock wait is bounded and the pass deadline never runs during one (:mod:`.pass_guard`). The
first wait past its bound skips the pass (:class:`~..domain.errors.StateLockBusyError`, counted
like any failing pass); the delivery re-lock past it leaves the delivery unrecorded, so the next
pass sends the message again: a duplicate, never a loss, never exit 70. That holds for the
message, not for the recovery of an alert in it: an alert delivered but not recorded (the re-lock
past its bound, or a kill before the record) is still unalerted in the state, so if its fault
clears before the next delivery the fold drops the key with no recovery, and the owner keeps an
alert that nothing clears.

A pass that raises (any ``Exception``) is logged and counted (decision 8), always in memory
(:attr:`ServeLoop.failing_passes`) and in the state's ``failing_passes`` when the state can still
be written: a pass that fails inside the load cannot write anything. Memory decides; the state
holds a copy for the next start, written whole from memory by every save of it that succeeds (the
failing count, the report's mark, the delivery record), so a save that missed the lock leaves the
copy behind memory, never ahead, and nothing merges the two. The copy is read back at a start
only, and after a start that could not read it, by the first read that can: that read joins this
process's count and mark to the stored streak (:meth:`~.state.FailingPasses.then`).

The watchdog tells its owner it lives (C1 decision 2, plan decisions 7 to 9):

* On start, before the first pass, a message says how long it was not running (from the last
  completed pass to now), or that this is its first start, and reports a corrupt state file the
  store moved aside. Each notifier is sent its own: the gap where its ``start`` switch is on, and
  the corrupt notice where its ``corrupt_state`` switch is on (alone when ``start`` is off, as a
  line of the start message when it is on); a notifier that carries neither is sent nothing. A
  start nobody is sent because nothing was wrong (every carrier at ``on_error``) is logged with the
  gap it was judged by. A
  corrupt notice no notifier carries is settled at once. The start's delivery is recorded under
  the lock taken again (:func:`started_state`): the notifier health learns each outcome of a
  notifier it was sent to by the rule a pass's record uses, so a notifier the start message
  reached ends its failing streak and one it failed through counts one more failure, and a
  corrupt notice a notifier took is cleared. When messages were sent and no notifier took one (one
  that raises counts as failed, :func:`~.delivery.deliver_each`), the loop raises
  :class:`~..domain.errors.StartMessageUndeliveredError` having recorded nothing: a watchdog that
  cannot alert must not run quietly.
* While Wi-Fi sampling is on (:attr:`ServePorts.check_wifi_db`), the start checks the sample
  database under the state lock, right after it loads the state and before the sampler opens the
  file. A damaged database is moved aside by the check, and its notice is saved in the state
  (:attr:`~.state.StoredState.db_corrupt_notice`) with the rest of the start's save. It is
  reported beside a corrupt state file, in its own words, through the same ``corrupt_state``
  switch, and settled exactly as that notice is: the start message names it, every pass's message
  carries it until a notifier that carries ``corrupt_state`` took it, and one no notifier carries
  is logged as a warning and settled. A check that raises is a warning, never a failed start: the
  sampler's own open then meets what is wrong.
* At ``ServeConfig.failing_passes_reported_at`` passes in a row that raise, ONE message names the latest
  error (every URL in it cut to its host). A streak is named by the moment its first failing pass
  started, and the report's mark names the streak it was delivered for, so a mark never stands
  for another streak. Within one process the report goes out once for each streak that reaches
  the threshold, and an undelivered one is sent again by the next failing pass. A streak that
  starts while an earlier streak's recovery is still owed (nobody received it) gets its own
  report; the one recovery then covers both. The failing pass's ERROR line carries its traceback
  as text with every URL cut to its host (``pass_traceback``), never the raw exception: a
  structured log backend would render that whole.
* The next completed pass after a reported streak carries the recovery, and every later one
  until it is delivered; a corrupt state found while running rides it too. Both go ahead of the
  pass's digest in its one message. A delivered recovery settles every mark in memory; the state
  learns it from the record. The corrupt notice is cleared only by the delivery that carried it
  (compare and clear), so a newer notice written between the delivery and its record is kept for
  the next message.
* What a restart can still repeat or delay, since the state's copy lags memory by any save that
  missed the lock or failed: a report delivered but not marked in the state is sent again after
  the restart; a recovery delivered but not recorded is sent again after it; failing counts not
  saved are lost, so the report comes later by them, never early. An owed recovery is never lost
  and a new streak's report is never silenced: the pass that completed saved its own
  ``last_pass_at``, so the restarted process treats the stored streak as ended when that pass
  started at or after the streak's first failure. A failing pass whose ``run_pass`` saved
  ``last_pass_at`` and whose delivery or record then raised starts its streak at that same moment,
  so after a restart that streak reads as ended too: its report comes late by the count it had, or
  is sent again if it was already delivered, never lost. The one exception is a clock set back
  between them: the ended streak then reads as still running, and after a restart its stale mark
  keeps the next failures, which continue it, from being reported. While the stored streak is unknown
  (a start that could not read the state, with nothing read since) the loop decides on this
  process's own count and mark: the report may come late by the stored streak, never early, and
  a streak reported before the restart may be reported again.
* Every clock repair attempt owes a report (:mod:`~..domain.clock_report`) but a ``not-connected``
  repeat inside the window of the last one reported, which is only logged
  (:func:`~..domain.clock_repair.quiet_repeat`): each record not yet reported rides every pass's
  message where a notifier is sent it, until one that
  carried it took it, and the record then marks it reported by compare and mark, so an attempt
  made since stays owed. A report is sent twice when its record could not be saved, never lost.
  A report no notifier carries is settled at once and logged as a warning; one that goes to none
  because the repair worked (every one of them at ``on_error``) is settled at once too and logged as
  information. The log is then the only place that says the attempt happened.
* A message that reached some of a notifier's recipients (:class:`~..domain.notify.Reached`) is
  taken by that notifier like one that reached all: everything in it is settled, and the log says
  how many have it.
* The settings changed while it runs (:attr:`ServePorts.settings`) are taken up before the start
  message and before each pass, never inside one: the routing, the alert policy and the repairs
  are swapped together (:mod:`.settings_feed`). A notifier that hears nothing any more loses its
  failure streak, since no delivery is left to end it. A damaged file is told of like a corrupt
  state file.
* The daily Wi-Fi report (:mod:`.wifi_report`) is settled by a notifier that took it. An error while the
  report is built or composed leaves the pass's message as it was; when the tries have failed for an
  hour, a note with the reason goes in the report's place, once for each day's report, and settles
  nothing. A notifier that refuses the
  message with the report is sent the rest of it alone in the same pass, inside what is left of its
  budget, and what it then takes counts as delivered to it (:mod:`.wifi_report_retry`, also for the
  two failures after which there is no second send). The day stays owed either way; a report that
  was refused or could not be built is tried again at most once per ``min_interval_s``. A report no
  notifier wants (:meth:`~..domain.wifi_report.WifiReport.tells_of_trouble`, every one of them at
  ``on_error``) settles its day without a message; a day with trouble no notifier was told of has the
  next report sent whose days still hold it.
* After a completed pass whose message, if it had one, was delivered (by at least one notifier,
  decision 9) and recorded, the dead-man heartbeat is pinged. Never after a failing pass, an
  undelivered message or a delivery not recorded: a watchdog that cannot alert stops pinging.
  A failed ping is a warning, never a failing pass; the next pass pings again.

Every message above goes through an hourly floor first (owner rule 2026-12-04, :mod:`.floor_gate`,
:mod:`~..domain.floor`). Each notifier has two: the start message (whatever it carries, the gap,
a corrupt notice, or both) is gated by and moves only the start floor, every other message only
the message floor. A notifier that took a message of a kind less than ``min_interval_s`` ago is
sent nothing more of that kind, whatever loops, and a start never delays an alert. The daily Wi-Fi
report, one a day by the day the state keeps, passes that floor and does not move it. A held pass
message keeps its parts owed (:func:`~..domain.routing.settle` with ``held``), so the next message
carries what is still true; a held start message or failing report is named in the notifier's next
message of either kind, or in a note of its own once its floor opens, which counts against that
floor. A held message neither ends serve (a start nobody was sent cannot be undelivered) nor stops
the heartbeat (nothing sent went missing). The floors are decided in memory, loaded at start and
written whole by every save of the state, as the failing passes are.

A stop (SIGTERM, SIGINT: the ``serve`` command's ``SignalStop``, which its signal handlers set) is
honoured between passes and inside every lock wait. A running pass finishes and delivers its
message; a lock wait gives up within one slice (:data:`~.pass_guard.LOCK_WAIT_SLICE_S`) of the
stop, having read and written nothing: a pass not yet started is not run, a delivery not yet
recorded is sent again after the restart, a failing count not yet persisted stays in memory. The
wait between passes returns at once. So the longest a stop waits is the running pass's working
time (its deadline, grown with the site's waves, plus the notifiers' budgets once when it sends a
message or a report, and the heartbeat's budget when it pings) and one slice for each lock wait
after it: a pass that pings waits once more (its record); a failing pass, which never pings, at
most three times (the record, the failing count, the report's mark). At the default settings for
a site read in one wave that is 300 s + 70 s + 10 s + 1 s = 381 s for a pass that pings and
300 s + 70 s + 3 s for a failing one, each extra speaker wave adding 60 s and each extra stream
wave 15 s, and 30 s more while the Wi-Fi speakers are sampled (the daily report is built in the
same extension). A service manager's stop timeout must be longer (``TimeoutStopSec``): :func:`stop_latency_s`
computes this figure, and ``install-service`` sizes the unit's timeout from it.

While Wi-Fi sampling is on (:attr:`ServePorts.sampler`), the sampler runs on its own thread
(:mod:`.sampler`), started right after the start message and on the same stop signal. Before each
site pass the loop checks it: a thread that ended though nobody asked it to stop, and not on
purpose (:attr:`~.sampler.Sampler.refused`: a database a newer release wrote, an SQLite older than
the floor, which leave sampling off until a restart while the passes run on), is logged as an error
and started anew, at most once per site pass. After the stop the loop joins the sampler for at most
one speaker's worst case (``ServeConfig.wifi_probe_s``, ``tcp_timeout_s + ssh_timeout_s``) plus
:data:`SAMPLER_JOIN_MARGIN_S`. That adds nothing to the figure above: the sampler sees the same
stop, so the probes it was running when the stop came end within one speaker's worst case of the
stop (a queued probe starts no more), WHILE the running pass finishes, and its one write
follows; that worst case is at most the pass deadline (the settings refuse more while sampling is
on), and every stop latency is at least the pass deadline plus the margin. So
:func:`stop_latency_s` stays the stop's bound. A write that a busy database holds past the join's
bound is left to the process exit, which ends the daemon thread; SQLite rolls that one round back
on the next open.

While the wedge repair is on (:attr:`ServeConfig.wedge_watch`, a dry run included), the loop also
LOOKS at every speaker the last completed pass knew, once per ``look_every_s`` while no pass is due
(:mod:`.wedge_look`): two GETs each, no state lock, nothing stored. Looking at all of them, not only
at one already seen wedged, is what notices a speaker that comes back stuck from an outage between
two passes. A speaker that read wedged for ``press_after_s`` without a break gets a recheck pass at
once (:mod:`~..domain.wedge_watch`), and that pass presses it with every check a press ever has. No
pass presses a speaker the looks did not find stuck. That recheck is a recheck like any other: it
hastens no alert's threshold or hold, and drops a held alert whose fault it finds gone. A look that
raises is a warning, never a failing pass, and it runs under a deadline no longer than a pass's, so
:func:`stop_latency_s` covers it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import math
import time
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from ..domain.account_report import latch_line, mark_account_reported
from ..domain.clock_report import mark_reported
from ..domain.errors import StartMessageUndeliveredError, StateLockBusyError, StateLockWaitStoppedError
from ..domain.findings import FindingKind
from ..domain.message_part import MessagePart
from ..domain.policy import record_delivery
from ..domain.repair_types import repair_modes_text
from ..domain.routing import (
    DueParts,
    Routed,
    Settled,
    route_start,
    settle,
    with_routed_notes,
    with_routed_wifi_report,
)
from ..domain.self_report import CorruptReport, SelfNotes, Start, compose_failing
from ..domain.text import describe_exception, scrubbed_traceback, without_url_secrets
from ..domain.wedge_report import mark_wedge_reported
from ..domain.wedge_watch import WedgeWatch
from ..domain.wifi_report_due import ReportDue
from .account_repair import AccountRepairPorts
from .clock_repair import ClockRepairPorts
from .confirm_clock import ConfirmClock
from .delivery import deliver_each
from .floor_gate import FloorKind, FloorPolicy, Floors, floors_after, gate
from .live_status import live_status
from .pass_guard import LOCK_WAIT_SLICE_S, LockWait, PassGuard, ProcessDeadline, SiteWaves
from .site import speaker_waves
from .state import CorruptNotice, CorruptNotices, FailingPasses
from .watch_pass import PassKind, PassPorts, fallback_devices, log_pass, run_pass
from .wedge_look import read_wedged
from .wedge_repair import WedgePorts
from .wifi_link import LinkWatch
from .wifi_report import WifiOwed
from .wifi_report_retry import ReportRetry, rest_within
from .wifi_set import WifiSetRecorder

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterable, Mapping
    from contextlib import AbstractContextManager
    from datetime import date
    from enum import StrEnum
    from pathlib import Path

    from ..domain.account_repair import RepairLatch
    from ..domain.digest import Message
    from ..domain.notify import Reached
    from ..domain.readings import DeviceRef
    from ..domain.repair_types import RepairMode
    from ..domain.routing import Settled
    from ..domain.spoken import Words
    from ..domain.wedge_watch import WedgeWatchPolicy
    from ..domain.wifi_report import WifiReport
    from ..domain.wifi_report_message import ReportNotMade
    from .delivery import Delivery
    from .floor_gate import Gated
    from .live_status import StatusBoard
    from .pass_guard import DeadlineBudget, StateLock
    from .ports import (
        Clock,
        ClockSetter,
        Heartbeat,
        KeyPresser,
        Notifier,
        OpenSamples,
        PresetStorer,
        RepairWriter,
        StateStore,
        StatusListener,
        WifiSetStore,
    )
    from .sampler import Sampler
    from .settings_feed import SettingsFeed
    from .settings_store import ReplacedFile
    from .site import SiteAccess
    from .state import StoredState
    from .watch_pass import PassConfig, PassOutcome
    from .wifi_report import WifiReporter, WifiSettled

__all__ = [
    "DELIVERY_NOT_RECORDED",
    "DELIVERY_NOT_RECORDED_ON_STOP",
    "LOCK_WAITS_AFTER_A_FAILING_PASS",
    "LOCK_WAITS_AFTER_A_PINGED_PASS",
    "SAMPLER_JOIN_MARGIN_S",
    "Carried",
    "SendRecord",
    "ServeConfig",
    "ServeLoop",
    "ServePorts",
    "ServeSeams",
    "StopSignal",
    "recorded_state",
    "started_state",
    "stop_latency_s",
]

logger = logging.getLogger(__name__)

#: What the pass's log line says when the delivery re-lock stayed held past its bound.
DELIVERY_NOT_RECORDED = "delivery not recorded: the state lock stayed held; the next pass sends it again"
#: What it says when a stop ended the delivery re-lock wait.
DELIVERY_NOT_RECORDED_ON_STOP = (
    "delivery not recorded: stopped while waiting for the state lock; the next start sends it again"
)
#: Lock waits after its working time that a pass which pings meets: the record of its delivery.
LOCK_WAITS_AFTER_A_PINGED_PASS = 1
#: Lock waits after its working time that a failing pass meets at most: the record, the failing
#: count and the report's mark.
LOCK_WAITS_AFTER_A_FAILING_PASS = 3
#: What the join of the Wi-Fi sampler after a stop waits past one speaker's worst case: the lock-wait
#: slices a failing pass adds past its working time, the least any stop latency adds past the pass
#: deadline, so the join's bound never exceeds :func:`stop_latency_s`.
SAMPLER_JOIN_MARGIN_S = LOCK_WAITS_AFTER_A_FAILING_PASS * LOCK_WAIT_SLICE_S


class StopSignal(Protocol):
    """Asks the loop to stop: ``serve``'s ``SignalStop``, which its signal handlers set, or a test's double."""

    def is_set(self) -> bool:
        """The loop was asked to stop."""
        ...

    def wait(self, timeout: float | None = None) -> bool:
        """Wait up to ``timeout`` seconds for a stop; ``True`` once asked to stop."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeConfig:
    """What the loop runs on, taken from the settings once.

    Attributes:
        passes: What each pass runs on.
        site_pass_s: Seconds between site passes.
        station_pass_s: Seconds between station passes.
        budget: The pass deadline and how it grows with the site.
        lock_wait_s: The most a wait for the state lock lasts on a site read in one wave: the
            pass deadline plus ``intervals.lock_wait_margin_s`` (:func:`~.pass_guard.lock_wait_bound`).
            Once the start read the state, every wait adds the budget of each further wave of the speakers it holds,
            and once a pass read the site, of each further wave that read took; so it covers the
            scaled deadline of any holder reading that site (an ``accept`` included).
        min_interval_s: The least time between two messages of one kind to one notifier (the
            hourly floors, :mod:`~..domain.floor`: the start message, and every other message);
            0 sends every message at once.
        failing_passes_reported_at: Passes in a row that raise before ONE message names the latest
            error (``alerts.failing_passes_reported_at``).
        repair_modes: Each kind repair acts on with its effective mode, logged at start; empty while
            repair is off.
        repair_warnings: What the repair settings leave to refuse pass by pass, each logged as a
            warning at start.
        wifi_probe_s: One Wi-Fi speaker's worst case, ``tcp_timeout_s + ssh_timeout_s``: what the
            join of the sampler after a stop waits, plus :data:`SAMPLER_JOIN_MARGIN_S`.
        words: What every message is said with, on its way to the notifiers.
        wedge_watch: How the loop looks for stuck speakers between its passes; ``None`` never looks.
    """

    passes: PassConfig
    site_pass_s: int
    station_pass_s: int
    budget: DeadlineBudget
    lock_wait_s: float
    min_interval_s: int
    failing_passes_reported_at: int
    words: Words
    repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ()
    repair_warnings: tuple[str, ...] = ()
    wifi_probe_s: float = 0.0
    wedge_watch: WedgeWatchPolicy | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ServePorts:
    """What the loop reads, writes and sends through.

    Attributes:
        open_site: Opens the connections of one pass, and closes them after it.
        store: ``serve``'s state store (it may create the state file).
        notifiers: Every configured notifier, each under a name of its own.
        clock: Schedules the passes and stamps each delivery record.
        heartbeat: The dead-man ping after every delivered pass; ``None`` when no URL is set.
        instance: Held for the loop's whole run, so a second loop on the same state refuses
            (:class:`~..domain.errors.ServeAlreadyRunsError`), as does a state directory it cannot
            set up (:class:`~..domain.errors.StateFileUnreadableError`); ``None`` holds nothing (a
            test's loop).
        instance_check: Refuses what taking ``instance`` would refuse, making nothing on disk
            (:meth:`ServeLoop.check_instance`); ``None`` checks nothing (a test's loop).
        clock_setter: Sets a reset speaker's clock inside every pass (:mod:`.clock_repair`) while
            the clock repair is live (enabled, not a dry run, ``clock-reset`` in its kinds);
            ``None`` while it is not: a pass then runs it as a dry run if repair is enabled with
            the kind listed, and not at all otherwise.
        repair_writer: Adopts a speaker's preset into its account's copy inside a pass
            (:mod:`.account_repair`) while the account repair is live; ``None`` while it is not,
            with a pass as for ``clock_setter``.
        key_presser: Presses POWER on a wedged speaker inside a pass (:mod:`.wedge_repair`) while
            the wedge repair is live; ``None`` while it is not, with a pass as for ``clock_setter``.
        preset_storer: Stores a preset on a speaker's own button inside a pass (a ``short`` plan,
            :mod:`.account_repair`); ``None`` unless the short repair is live, and then each pass
            stores nothing.
        check_wifi_db: Checks the Wi-Fi sample database at the start and moves a damaged one
            aside, given the clock's reading to name it by; returns where it moved it, or ``None``.
            ``None`` while sampling is off: a site that does not sample never opens or checks the file.
        wifi_set: Where each site and station pass records the set of Wi-Fi speakers
            (:mod:`.wifi_set`); ``None`` while Wi-Fi sampling is off, and then nothing is recorded.
        open_samples: Opens the stored samples, from which each pass judges the Wi-Fi links
            (:mod:`.wifi_link`); ``None`` while Wi-Fi sampling is off, and then none is judged.
        sampler: The Wi-Fi sampler the loop runs on its own thread (see the module); ``None`` while
            Wi-Fi sampling is off, and then nothing samples.
        wifi_report: Builds the daily Wi-Fi report between a pass and its delivery; ``None`` while
            Wi-Fi sampling is off, and then none is owed and the state keeps no day of one.
        board: Where the loop puts what each pass left, for other threads to read
            (:mod:`.live_status`); ``None`` while nobody reads it.
        settings: What was changed at run time, asked before the start message and before each
            pass; ``None`` for a loop that runs on its first configuration alone.
        listener: Answers other programs on this host from that board, from the start message to
            the end of the loop; ``None`` while the settings leave none. One that cannot open is a
            warning, once for each reason in a row, and is tried again after every pass:
            the watching does not depend on it. Only a look-up of the socket's group that hangs
            ends the loop, past the pass deadline.
    """

    open_site: Callable[[], AbstractContextManager[SiteAccess]]
    store: StateStore
    notifiers: tuple[Notifier, ...]
    clock: Clock
    heartbeat: Heartbeat | None = None
    instance: Callable[[], AbstractContextManager[None]] | None = None
    instance_check: Callable[[], None] | None = None
    clock_setter: ClockSetter | None = None
    repair_writer: RepairWriter | None = None
    key_presser: KeyPresser | None = None
    preset_storer: PresetStorer | None = None
    check_wifi_db: Callable[[int], Path | None] | None = None
    wifi_set: WifiSetStore | None = None
    open_samples: OpenSamples | None = None
    sampler: Sampler | None = None
    wifi_report: WifiReporter | None = None
    board: StatusBoard | None = None
    listener: StatusListener | None = None
    settings: SettingsFeed | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeSeams:
    """What a test (and M3's) replaces: the state lock, how a deadline ends the process, the settle's wait.

    Attributes:
        lock: The state lock; ``None`` takes the store's own.
        deadline: The deadline's timer factory, exit function and working-time clock; each alert's
            confirm hold is measured on that clock from pass to pass too (:mod:`.confirm_clock`).
        repair_wait: Sleeps an account repair's settle. A plain sleep, never the stop event's
            wait: a stop asked for during the settle must not cut it short.
    """

    lock: StateLock | None = None
    deadline: ProcessDeadline = field(default_factory=ProcessDeadline)
    repair_wait: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True, kw_only=True)
class Carried:
    """What a pass's message carried about the watchdog itself, beside the pass's digest.

    Attributes:
        notices: The corrupt notices it reported, the state file's and the database's.
        recovery: It said that passes complete again, after a reported failing streak.
    """

    notices: CorruptNotices = field(default_factory=CorruptNotices)
    recovery: bool = False

    @property
    def corrupt(self) -> bool:
        """It reported a corrupt notice, the state file's or the database's."""
        return self.notices.any


@dataclass(frozen=True, slots=True, kw_only=True)
class SendRecord:
    """What one send writes over the state loaded again for its record, a pass's or the start's.

    Attributes:
        delivery: What the notifiers did with their messages; ``None`` when none was sent.
        settled: What the delivery settled, part by part.
        notices: The corrupt notices the message carried (or the start was to report), the state
            file's and the database's.
        configured: The name of every configured notifier.
        floors: Each notifier's floors as the loop knows them after this send; ``None`` keeps the
            loaded ones.
        wifi: The day of the Wi-Fi report now settled; ``None`` leaves the loaded one.
    """

    delivery: Delivery | None
    settled: Settled
    notices: CorruptNotices
    configured: Collection[str]
    floors: Floors | None = None
    wifi: WifiSettled | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Sending:
    # What a pass let through, and what became of it; no delivery when nothing went out.
    gated: Gated
    delivery: Delivery | None = None


def _taken(delivery: Delivery | None) -> frozenset[str]:
    return frozenset() if delivery is None else frozenset(n for n, o in delivery.outcomes.items() if o.delivered)


def _reached(delivery: Delivery | None) -> dict[str, Reached]:
    # The notifiers that reached only some of their recipients.
    return {} if delivery is None else {n: o.reached for n, o in delivery.outcomes.items() if o.reached is not None}


def _due(outcome: PassOutcome, carried: Carried, *, wifi_report: bool) -> DueParts:
    return DueParts(
        recoveries=frozenset(outcome.folded.recoveries),
        first_pass=outcome.first_pass_summary_since is not None,
        corrupt=carried.corrupt,
        recovered=carried.recovery,
        clock_repairs=frozenset(report.key for report in outcome.clock_reports),
        account_repairs=frozenset(report.key for report in outcome.account_reports),
        wedge_repairs=frozenset(report.key for report in outcome.wedge_reports),
        wifi_report=wifi_report,
    )


def _log_quiet_start(start: Start) -> None:
    # The gap is what the start was judged by: with a clock set to a wrong time it can look short.
    gap_s = start.gap_s
    logger.info(
        "serve start: no start message is sent: nothing was wrong, and start is on_error; %s",
        "no pass has completed before" if gap_s is None else f"the last pass completed {gap_s} s before",
        extra={"start_gap_s": gap_s},
    )


class _RepairEnd(Protocol):
    @property
    def at(self) -> int: ...
    @property
    def result(self) -> StrEnum: ...


class _RepairReport(Protocol):
    @property
    def key(self) -> tuple[str, int]: ...
    @property
    def record(self) -> _RepairEnd: ...


def _unsent[R: _RepairReport](
    reports: Iterable[R], *, told: Iterable[Collection[tuple[str, int]]], of: Callable[[R], str]
) -> list[str]:
    # What the log says of each report of one kind that is in no notifier's message; told holds each
    # message's keys of that same kind.
    keys = {key for message in told for key in message}
    return [f"{of(r)} at {r.record.at}: {r.record.result.value}" for r in reports if r.key not in keys]


def _log_unsent(noun: str, extra_key: str, unsent: list[str], *, carried: bool) -> None:
    # One line per report kind a pass settled without a message; nothing when it had none.
    if not unsent:
        return
    logger.log(
        logging.INFO if carried else logging.WARNING,
        "pass: %d %s report(s) settled unsent; %s: %s",
        len(unsent),
        noun,
        "it worked, and repairs is on_error" if carried else "no notifier carries repairs",
        "; ".join(unsent),
        extra={extra_key: unsent},
    )


def stop_latency_s(budget: DeadlineBudget, *, site: SiteWaves, delivery_s: float, heartbeat_s: float) -> float:
    """The longest a stop of the loop waits, as the module docstring derives it.

    The running pass's working time (its deadline grown with the site's waves, plus the notifiers'
    budgets once), then whichever ending is longer: a pass that pings (the heartbeat's budget and
    one lock-wait slice for its record) or a failing pass (three slices, never a ping).

    Args:
        budget: The pass's working-time budget (:func:`~..adapters.config.watchdog.pass_budget`).
        site: The waves of reads the site takes.
        delivery_s: The notifiers' budgets together: what one delivery may take.
        heartbeat_s: The heartbeat's budget; 0 for a loop that never pings.

    Returns:
        Seconds from the stop to the loop's return, at worst.

    Examples:
        >>> from soundtouch_watchdog.application.pass_guard import DeadlineBudget
        >>> budget = DeadlineBudget(base_s=300, speaker_wave_s=60, stream_wave_s=15)
        >>> stop_latency_s(budget, site=SiteWaves(), delivery_s=70, heartbeat_s=10)
        381.0
        >>> stop_latency_s(budget, site=SiteWaves(), delivery_s=70, heartbeat_s=0)
        373.0
    """
    working = budget.scaled_s(site) + delivery_s
    pinged = working + heartbeat_s + LOCK_WAITS_AFTER_A_PINGED_PASS * LOCK_WAIT_SLICE_S
    failing = working + LOCK_WAITS_AFTER_A_FAILING_PASS * LOCK_WAIT_SLICE_S
    return max(pinged, failing)


def recorded_state(
    loaded: StoredState, outcome: PassOutcome, sent: SendRecord, *, at: int, failing: FailingPasses
) -> StoredState:
    """The state as loaded for the record, with this pass's delivery recorded over it.

    Only the delivery's marks are applied, and only to keys still there
    (:func:`~..domain.policy.record_delivery`); the pass's own keys are never written back. The
    notifier health learns each outcome (as :func:`started_state` does). Each part is settled when
    one notifier that carried it took it, or at once when no notifier carries it: alerts and
    recoveries by their delivery marks, a first-pass summary by the name it was due under, each
    corrupt notice (the state file's, the database's) by compare and clear, a repair report by
    compare and mark (only the stored record of the repair it carried:
    :func:`~..domain.clock_report.mark_reported`,
    :func:`~..domain.account_report.mark_account_reported`), the Wi-Fi report's day the same way
    (:meth:`~.state.StoredState.wifi_reported`). The failing
    passes are the loop's own, written whole: the loop is their only writer, and it decides them;
    so are the message floors.

    Args:
        loaded: The state loaded under the lock taken again for the record.
        outcome: The pass whose message was sent.
        sent: The delivery, what it settled, the corrupt notices the message carried, the
            configured notifiers and the floors after the send.
        at: The Clock's reading once the message was delivered.
        failing: The failing passes as the loop knows them once this pass completed.

    Returns:
        The state to save.
    """
    settled = sent.settled
    state = _with_floors(dataclasses.replace(loaded, failing_passes=failing), sent.floors)
    keys = record_delivery(
        loaded.watch.keys, outcome.folded, alerts=settled.alerts, recoveries=settled.recoveries, now=at
    )
    state = dataclasses.replace(state, watch=dataclasses.replace(loaded.watch, keys=keys))
    if sent.delivery is not None:
        state = _learnt(state, sent.delivery, configured=sent.configured)
    if settled.first_pass and outcome.first_pass_summary_since is not None:
        state = state.first_pass_summary_delivered(due_since=outcome.first_pass_summary_since)
    if settled.corrupt:
        # One switch carries both notices, so one settlement clears both, each only if it is the one sent.
        state = state.notices_delivered(sent.notices)
    if settled.clock_repairs:
        state = dataclasses.replace(state, clock_repairs=mark_reported(state.clock_repairs, settled.clock_repairs))
    if settled.account_repairs:
        marked = mark_account_reported(state.account_repairs, settled.account_repairs)
        state = dataclasses.replace(state, account_repairs=marked)
    if settled.wedge_repairs:
        marked = mark_wedge_reported(state.account_repairs, settled.wedge_repairs)
        state = dataclasses.replace(state, account_repairs=marked)
    if sent.wifi is not None:
        state = state.wifi_reported(sent.wifi.day, after=sent.wifi.after)
    return state


def started_state(loaded: StoredState, sent: SendRecord) -> StoredState:
    """The state as loaded for the start's record, with the start message's delivery recorded over it.

    The notifier health learns each outcome by the rule a pass's record uses
    (:func:`recorded_state`): a notifier that took its message loses its failing streak, one that
    failed adds one to it, one that was sent nothing keeps its streak. Settled corrupt notices
    (the state file's, the database's) are cleared by compare and clear, and the message floors
    are the loop's, written whole. Nothing else changes: the start ran no pass.

    Args:
        loaded: The state loaded under the lock taken again for the record.
        sent: The start messages' delivery, what it settled (whether the corrupt notice is), the
            corrupt notices the start was to report, the configured notifiers and the floors after
            the start.

    Returns:
        The state to save.
    """
    delivery = sent.delivery
    learnt = loaded if delivery is None else _learnt(loaded, delivery, configured=sent.configured)
    state = _with_floors(learnt, sent.floors)
    if sent.settled.corrupt:
        state = state.notices_delivered(sent.notices)
    return state


def _with_floors(state: StoredState, floors: Floors | None) -> StoredState:
    # Memory decides both floors; a save writes them whole.
    if floors is None:
        return state
    return dataclasses.replace(state, message_floors=floors.messages, start_floors=floors.starts)


def _learnt(state: StoredState, delivery: Delivery, *, configured: Collection[str]) -> StoredState:
    # The one rule by which a delivery teaches the notifier health, for a pass and for the start.
    return dataclasses.replace(
        state, notifier_health=state.notifier_health.after(delivery.outcomes, configured=configured)
    )


@dataclass(slots=True)
class _Schedule:
    site_pass_s: int
    station_pass_s: int
    next_site_at: int | None = None
    next_station_at: int | None = None
    recheck_at: int | None = None

    def due(self, now: int) -> PassKind | None:
        self._clamp(now)
        if self.next_station_at is None or now >= self.next_station_at:
            return PassKind.STATION
        if self.next_site_at is None or now >= self.next_site_at:
            return PassKind.SITE
        if self.recheck_at is not None and now >= self.recheck_at:
            return PassKind.RECHECK
        return None

    def wait_s(self, now: int) -> float:
        times = [at for at in (self.next_site_at, self.next_station_at, self.recheck_at) if at is not None]
        return float(max(0, min(times, default=now) - now))

    def ran(self, kind: PassKind, *, started: int, recheck_at: int | None) -> None:
        # Counted from the start of the pass that ran, not from the slot it was due in: a late
        # pass is followed by the regular cadence, never by the passes it was late for.
        if kind is PassKind.STATION:
            self.next_station_at = started + self.station_pass_s
        if kind is not PassKind.RECHECK:
            self.next_site_at = started + self.site_pass_s
        self.recheck_at = recheck_at

    def failed(self, kind: PassKind, *, started: int) -> None:
        # A failed pass is tried again on the next tick, never at once; a failed station pass is
        # still owed, so that tick is a station pass. A recheck is dropped and moves nothing else:
        # the next regular pass folds its held keys anyway, and a failing recheck must not repeat
        # without a pause. One that ran before its time (a look asked for it) leaves the recheck
        # that is still to come.
        if kind is PassKind.RECHECK and self.recheck_at is not None and self.recheck_at > started:
            return
        if kind is not PassKind.RECHECK:
            self.next_site_at = started + self.site_pass_s
        if kind is PassKind.STATION:
            self.next_station_at = self.next_site_at
        self.recheck_at = None

    def _clamp(self, now: int) -> None:
        # A clock set back would otherwise hold every pass until it caught up again.
        if self.next_site_at is not None and self.next_site_at - now > self.site_pass_s:
            self.next_site_at = now + self.site_pass_s
        if self.next_station_at is not None and self.next_station_at - now > self.station_pass_s:
            self.next_station_at = now + self.station_pass_s


@dataclass(frozen=True, slots=True, kw_only=True)
class _Opening:
    # What the start read: whether it could, when the last pass completed, the corrupt notices
    # (the state file's, the database's) no delivered message has reported yet, and the account
    # repair latch.
    read: bool
    last_pass_at: int | None = None
    notices: CorruptNotices = field(default_factory=CorruptNotices)
    latch: RepairLatch | None = None

    @property
    def carried(self) -> Carried:
        return Carried(notices=self.notices)


class _StatusDoor:
    # The way in for other programs. What serve does, and the reason it ends for, never depend on it.
    def __init__(self, listener: StatusListener | None) -> None:
        self._listener = listener
        self._open = False
        self._refused = ""

    @property
    def wanting(self) -> bool:
        """There is one to open and it is not open."""
        return self._listener is not None and not self._open

    def open(self) -> None:
        if self._listener is None:
            return
        try:
            self._listener.open()
        except Exception as exc:
            reason = _describe(exc)
            # It is tried again after every pass: the same reason each time would fill the log.
            if reason != self._refused:
                logger.warning("other programs cannot ask for the status: %s", reason)
            self._refused = reason
            return
        self._open = True
        logger.info("other programs can ask for the status")

    def close(self) -> None:
        if self._listener is None:
            return
        try:
            self._listener.close()
        except Exception as exc:
            logger.warning("closing the status socket failed: %s", _describe(exc))


def _require_routed_like_ported(ports: ServePorts, config: ServeConfig) -> None:
    routed = set(config.passes.routing.by_notifier)
    ported = {notifier.name for notifier in ports.notifiers}
    if routed != ported:
        raise ValueError(
            f"the message switches name notifiers {sorted(routed)} but the ports are {sorted(ported)}; "
            "they must be the same"
        )


class ServeLoop:
    """Runs passes on the schedule until asked to stop; see the module.

    Args:
        ports: What it reads, writes and sends through.
        config: The intervals, the pass settings, the deadline budget and the lock-wait bound.
        seams: The state lock and the deadline mechanism; the production ones when ``None``.

    Raises:
        ValueError: The notifiers the configuration routes messages for are not the notifiers
            given as ports: a name with no port would silently lose its message, and a part only
            it carries would stay owed for ever.
    """

    def __init__(self, ports: ServePorts, config: ServeConfig, *, seams: ServeSeams | None = None) -> None:
        """Keep the collaborators; nothing runs until :meth:`run`."""
        _require_routed_like_ported(ports, config)
        chosen = seams if seams is not None else ServeSeams()
        self._ports = ports
        self._config = config
        self._lock: StateLock = chosen.lock if chosen.lock is not None else ports.store.lock
        self._deadline = chosen.deadline
        self._repair_wait = chosen.repair_wait
        self._confirm_clock = ConfirmClock(chosen.deadline.monotonic)
        # Health is watched only where something is sent: a silent notifier's streak never ends.
        self._configured = config.passes.routing.heard_from()
        self._delivery_s = sum(notifier.budget_s for notifier in ports.notifiers)
        if ports.wifi_report is not None:
            # Built once the pass is over, so it is paid for out of the same extension.
            self._delivery_s += ports.wifi_report.budget_s
        # A damaged settings file moved aside that the state does not hold yet.
        self._settings_replaced: ReplacedFile | None = None
        # What was taken up while running still has to alter the state.
        self._settings_to_record = False
        self._paused_repairs: tuple[FindingKind, ...] = ()
        self._schedule = _Schedule(site_pass_s=config.site_pass_s, station_pass_s=config.station_pass_s)
        self._failing = FailingPasses()
        # Each notifier's two hourly floors: loaded at start, then decided here and written whole
        # by every save, as the failing passes are.
        self._floors = Floors(messages={}, starts={})
        # True while the stored streak is unknown (the start could not read the state): the first
        # read of it joins this process's count and mark to it (FailingPasses.then).
        self._streak_unknown = False
        # The state as this pass's delivery left it; None while the delivery recorded nothing.
        self._recorded: StoredState | None = None
        self._stop: StopSignal | None = None
        self._status = _StatusDoor(ports.listener)
        # The guard of the pass (or start) already given the notifiers' budgets: see _for_delivery.
        self._extended_for_delivery: PassGuard | None = None
        # The waves the site took on the latest pass that read it (until then, the speakers the
        # state read at start holds): every lock wait covers the scaled deadline of a holder
        # reading that site.
        self._site = SiteWaves()
        # One recorder for the whole run: it remembers which store faults it warned about this hour,
        # and which speakers' notes today.
        self._wifi_retry = ReportRetry(interval_s=config.min_interval_s)
        self._links = None if ports.open_samples is None else LinkWatch(ports.open_samples)
        self._wifi_set = None if ports.wifi_set is None else WifiSetRecorder(ports.wifi_set, tz=config.passes.tz)
        self._wedges = WedgeWatch()
        # Every speaker the last completed pass read or missed: what a look looks at.
        self._known: tuple[DeviceRef, ...] = ()
        # The last look's error, so one that stays is said once and not every minute.
        self._look_error: str | None = None

    @property
    def ports(self) -> ServePorts:
        """What the loop reads, writes and sends through, as it was built."""
        return self._ports

    @property
    def failing_passes(self) -> FailingPasses:
        """Passes in a row that raised, as this process counts them, and which streak was reported.

        Loaded from the state at start (a stored streak a pass has completed after is taken as
        ended) and counted here whether or not the state could be written; a completed pass
        ends the streak. ``reported`` names the streak once its report was delivered and is
        cleared once a recovery was. After a start that could not read the state it counts only
        this process's failures, until a read joins them to the stored streak. The state holds a
        copy of it, written whole by every save that succeeds.
        """
        return self._failing

    def check_instance(self) -> None:
        """Refuse what :meth:`run` meets first, taking this state's instance lock, making nothing.

        ``serve`` asks this before it decides how it exits, so a state directory it may not set up,
        or another serve on the same state, is refused as configuration and never hidden behind a
        start that could only be tried again later. Nothing is sent, read, recorded or made: a
        ``serve`` refused for any reason leaves no state directory or lock file behind, which
        only :meth:`run`'s start makes.

        Raises:
            ServeAlreadyRunsError: Another loop holds the instance lock of this state.
            StateFileUnreadableError: The instance lock could not be set up.
        """
        check = self._ports.instance_check
        if check is not None:
            check()

    def run(self, stop: StopSignal) -> None:
        """Run passes on the schedule until ``stop`` is set; returns once the running pass is done.

        Raises:
            ServeAlreadyRunsError: Another loop holds the instance lock of this state; nothing
                was sent, read or recorded.
            StateFileUnreadableError: The instance lock could not be set up (a state directory
                that may not be written to, a lock file another user left); nothing was sent, read
                or recorded.
            StartMessageUndeliveredError: The start message was due and no notifier took it; no
                pass ran and nothing was recorded.
        """
        instance = self._ports.instance
        with contextlib.nullcontext() if instance is None else instance():
            self._take_up_settings()
            # Only now, past the last refusal at its start (another serve, a state directory it
            # cannot set up), has serve started. Each repair kind's mode goes into the line's text:
            # the console and dump formats show the message, never a structured extra.
            modes = repair_modes_text(self._config.repair_modes)
            logger.info(
                "serve started%s",
                f"; repair: {modes}" if modes else "",
                extra={"notifiers": [notifier.name for notifier in self._ports.notifiers]},
            )
            for warning in self._config.repair_warnings:
                logger.warning("%s", warning)
            if self._config.passes.routing.sends_nothing:
                logger.warning(
                    "every message is switched off for every notifier ([watchdog.messages]): serve sends nothing"
                )
            self._stop = stop
            self._start()
            # After the start message: a sampler never runs for a serve that could not announce itself.
            self._start_sampler(stop)
            if self._ports.board is not None:
                # A caller asks before the first pass is done: the streak the start loaded stands.
                self._ports.board.failed(self._failing)
            with self._listening():
                self._run_passes(stop)
            self._join_sampler()
            logger.info("serve stopped")

    def _run_passes(self, stop: StopSignal) -> None:
        while not stop.is_set():
            now = self._ports.clock.now()
            kind = self._schedule.due(now)
            if kind is None:
                if not self._look_if_due(now):
                    stop.wait(min(self._schedule.wait_s(now), self._look_wait_s()))
                continue
            if kind is PassKind.SITE:
                self._revive_sampler(stop)
            self._tick(kind, started=now)
            # After the pass, so that a slow answer about the group's name delays no pass that is due.
            if not stop.is_set():
                self._open_status()

    def _look_wait_s(self) -> float:
        policy = self._config.wedge_watch
        if policy is None or not self._known:
            return math.inf
        return self._wedges.wait_s(self._deadline.monotonic(), policy=policy)

    def _look_if_due(self, now: int) -> bool:
        policy = self._config.wedge_watch
        if policy is None or self._look_wait_s() > 0:
            return False
        self._look(policy)
        stuck = self._wedges.ask(self._deadline.monotonic(), policy=policy)
        stop = self._stop
        if stuck and not (stop is not None and stop.is_set()):
            logger.info(
                "stuck for %d s or longer: %s; a recheck decides on the POWER press now",
                policy.press_after_s,
                self._named(stuck),
            )
            outcome = self._tick(PassKind.RECHECK, started=now)
            if outcome is None:
                self._wedges.pass_failed()
            else:
                self._log_not_found(stuck, outcome)
        return True

    def _log_not_found(self, stuck: frozenset[str], outcome: PassOutcome) -> None:
        # The log said a decision comes: a speaker the pass read too badly to call wedged gets none.
        found = {finding.subject for finding in outcome.findings if finding.kind is FindingKind.WEDGED}
        if stuck - found:
            logger.info("the recheck did not find it stuck, so no POWER press: %s", self._named(stuck - found))

    def _look(self, policy: WedgeWatchPolicy) -> None:
        began = self._deadline.monotonic()
        self._wedges.tried(began)
        guard, close = self._guard(self._config.budget.base_s)
        try:
            # A read that hangs would otherwise stop serve for good, with nothing to restart it.
            guard.working()
            with self._ports.open_site() as access:
                parallel = self._config.passes.max_parallel
                wedged = read_wedged(access.speakers, self._known, max_parallel=parallel, progress=guard)
        except Exception as exc:
            # No reading is no wedged reading: "without a break" must hold for a look that failed too.
            self._wedges.looked((), began, policy=policy)
            error = _describe(exc)
            if error != self._look_error:
                logger.warning("the look for stuck speakers failed: %s", error)
            self._look_error = error
            return
        finally:
            close()
        self._look_error = None
        looked = self._wedges.looked(wedged, began, policy=policy)
        if looked.began:
            logger.info(
                "reads wedged: %s; POWER is considered after %d s", self._named(looked.began), policy.press_after_s
            )
        if looked.ended:
            logger.info("no longer reads wedged, or gave no answer: %s", self._named(looked.ended))

    def _named(self, device_ids: Collection[str]) -> str:
        names = {ref.device_id: ref.name for ref in self._known}
        return ", ".join(f"{names.get(device_id, device_id)} ({device_id})" for device_id in sorted(device_ids))

    def _stuck(self) -> frozenset[str] | None:
        policy = self._config.wedge_watch
        return None if policy is None else self._wedges.stuck(self._deadline.monotonic(), policy=policy)

    def _watch_after(self, outcome: PassOutcome) -> None:
        self._known = tuple(reading.device for reading in outcome.site.speakers)
        unjudged = any(record.unjudged for record in outcome.state.account_repairs.wedges.values())
        self._wedges.passed(outcome.wedge_tried, press_unjudged=unjudged)

    @contextlib.contextmanager
    def _listening(self) -> Generator[None]:
        self._open_status()
        try:
            yield
        finally:
            self._status.close()

    def _open_status(self) -> None:
        if not self._status.wanting:
            return
        guard, close = self._guard(self._config.budget.base_s)
        try:
            # A look-up of the group that hangs would otherwise stop serve for good, with nothing to restart it.
            guard.working()
            self._status.open()
        finally:
            close()

    def _start_sampler(self, stop: StopSignal) -> None:
        sampler = self._ports.sampler
        if sampler is not None:
            sampler.start(stop)

    def _revive_sampler(self, stop: StopSignal) -> None:
        # Once per site pass, never more: a thread that dies at once is retried at the next one.
        sampler = self._ports.sampler
        if sampler is None or sampler.alive or sampler.refused is not None or stop.is_set():
            return
        logger.error(
            "the Wi-Fi sampler's thread ended (%s); a new one is started",
            sampler.ended_by or "no exception kept",
        )
        sampler.start(stop)

    def _join_sampler(self) -> None:
        sampler = self._ports.sampler
        if sampler is not None:
            sampler.join(self._config.wifi_probe_s + SAMPLER_JOIN_MARGIN_S)

    def _guard(self, deadline_s: float) -> tuple[PassGuard, Callable[[], None]]:
        deadline = self._deadline.budget(deadline_s)
        stop = self._stop
        wait = LockWait(
            lock=self._lock, wait_s=self._config.lock_wait_s, stopping=None if stop is None else stop.is_set
        )
        guard = PassGuard(wait=wait, deadline=deadline, budget=self._config.budget, site=self._site)
        return guard, deadline.close

    def _take_up_settings(self) -> bool:
        # Everything a change can alter is swapped here, between passes, as one: the routing, the
        # alert policy made from it and the repairs it pauses must never be of two minds.
        feed = self._ports.settings
        if feed is None:
            return False
        guard, close = self._guard(self._config.budget.base_s)
        try:
            # A read that hangs would otherwise stop serve for good, with nothing to restart it.
            guard.working()
            refreshed = feed.refresh()
        finally:
            close()
        self._settings_replaced = refreshed.replaced
        changed = refreshed.settings
        if changed is None:
            return False
        _require_routed_like_ported(self._ports, changed.config)
        self._config = changed.config
        self._configured = changed.config.passes.routing.heard_from()
        self._paused_repairs = changed.paused_repairs
        if self._ports.wifi_report is not None:
            self._ports.wifi_report.reschedule(changed.report_time)
        return True

    def _with_settings_taken_up(self, state: StoredState) -> StoredState:
        # A notifier that hears nothing any more keeps no streak: no delivery is left to end it.
        pruned = dataclasses.replace(
            state, notifier_health=state.notifier_health.after({}, configured=self._configured)
        )
        replaced = self._settings_replaced
        if replaced is None:
            return pruned
        notice = CorruptNotice(moved_to=replaced.moved_to, found_at=replaced.found_at)
        return dataclasses.replace(pruned, settings_corrupt_notice=notice)

    def _settings_notice_recorded(self) -> None:
        # Only now may the settings file forget it: until the state file held the notice, a stop
        # would have lost it.
        replaced, self._settings_replaced = self._settings_replaced, None
        if replaced is not None and self._ports.settings is not None:
            self._ports.settings.recorded(replaced)

    def _record_settings(self, guard: PassGuard) -> None:
        try:
            self._change(self._with_settings_taken_up, guard)
        except StateLockBusyError, StateLockWaitStoppedError:
            # The pass would wait for the same lock as long again: it ends here, and the next one records.
            raise
        except Exception as exc:
            logger.warning("what the changed settings alter in the state was not recorded: %s", _describe(exc))
            return
        self._settings_to_record = False
        self._settings_notice_recorded()

    def _start(self) -> None:
        guard, close = self._guard(self._config.budget.base_s)
        try:
            opening = self._open(guard)
            if opening is not None:
                self._announce(opening, guard)
        finally:
            close()

    def _open(self, guard: PassGuard) -> _Opening | None:
        # A notifier the owner removed keeps its stored streak, and a stored streak raises
        # notifier-failing on every pass (and "fine again" once dropped by a record): drop it now.
        # None: stopped while waiting for the lock, so nothing is announced.
        store = self._ports.store
        try:
            with guard.hold():
                loaded = store.load()
                opened = self._db_checked(loaded)
                opened = self._with_settings_taken_up(opened)
                if opened != loaded:
                    store.save(opened)
                self._failing = loaded.failing_passes.live(last_pass_at=loaded.watch.last_pass_at)
                self._floors = Floors(messages=loaded.message_floors, starts=loaded.start_floors)
                self._site = self._known_site(loaded)
            self._settings_notice_recorded()
        except StateLockWaitStoppedError:
            # Asked to stop: the loop ends before any pass, so there is nothing to warn about.
            self._streak_unknown = True
            logger.info("serve start: stopped while waiting for the state lock at start")
            return None
        except Exception as exc:
            self._streak_unknown = True
            logger.warning(
                "serve start: the state could not be read; the stored health of removed notifiers was not dropped: %s",
                _describe(exc),
                extra={"error": _describe(exc)},
            )
            return _Opening(read=False)
        return _Opening(
            read=True,
            last_pass_at=loaded.watch.last_pass_at,
            notices=opened.pending_notices,
            latch=loaded.account_repairs.latch,
        )

    def _db_checked(self, loaded: StoredState) -> StoredState:
        # Under the state lock, before the sampler opens the file: a damaged database is moved
        # aside and its notice joins the start's save. A check that fails is no reason not to
        # start; the sampler's open meets the file as it is and reports it.
        check = self._ports.check_wifi_db
        if check is None:
            return loaded
        now = self._ports.clock.now()
        try:
            moved = check(now)
        except Exception as exc:
            logger.warning(
                "serve start: the Wi-Fi sample database could not be checked; sampling's own open reports it: %s",
                _describe(exc),
                extra={"error": _describe(exc)},
            )
            return loaded
        if moved is None:
            return loaded
        # The log keeps the move on record should the save of the notice fail below.
        logger.warning(
            "serve start: the Wi-Fi sample database was damaged and was moved aside to %s; a new one is started",
            moved,
            extra={"db_corrupt_moved_to": str(moved)},
        )
        return dataclasses.replace(loaded, db_corrupt_notice=CorruptNotice(moved_to=moved, found_at=now))

    def _known_site(self, state: StoredState) -> SiteWaves:
        # Before its first pass a restarted serve knows the site only from the state: every
        # speaker with a last-known-good, which the next read (and an accept's) reads at least.
        # Its streams stay one wave until a station pass plans them; accept probes none.
        devices = fallback_devices(state.watch.baselines)
        return dataclasses.replace(
            self._site, speakers=speaker_waves(devices, max_parallel=self._config.passes.max_parallel)
        )

    def _announce(self, opening: _Opening, guard: PassGuard) -> None:
        # The start message, before any pass: each notifier is sent the gap and the corrupt notice it carries.
        passes = self._config.passes
        start = Start(
            started_at=self._ports.clock.now(),
            last_pass_at=opening.last_pass_at,
            state_read=opening.read,
            corrupt=_report(opening.notices.state_file),
            db_corrupt=_report(opening.notices.database),
            settings_corrupt=_report(opening.notices.settings),
            repair_latch=""
            if opening.latch is None
            else latch_line(opening.latch, tz=passes.tz, words=passes.latch_words),
            repair_modes=self._config.repair_modes,
        )
        routed = {
            name: route_start(
                switches, start=start, outage_s=passes.routing.start_outage_s, site=passes.site, tz=passes.tz
            )
            for name, switches in passes.routing.by_notifier.items()
        }
        gated = self._gate(routed, kind=FloorKind.START)
        messages = gated.messages
        carried = opening.carried
        due = DueParts(corrupt=carried.corrupt)
        self._log_uncarried_corrupt(carried, where="serve start")
        if passes.routing.holds_back_start(start):
            _log_quiet_start(start)
        delivery = None
        if messages:
            self._for_delivery(guard)
            delivery = self._delivered_or_end(messages)
        settled = settle(gated.routed, taken=_taken(delivery), due=due, held=gated.held)
        self._sent(gated, delivery, where="serve start", named=True)
        if delivery is not None or settled.anything or gated.held:
            sent = SendRecord(
                delivery=delivery,
                settled=settled,
                notices=carried.notices,
                configured=self._configured,
                floors=self._floors,
            )
            self._record_start(sent, guard)

    def _log_uncarried_corrupt(self, carried: Carried, *, where: str) -> None:
        # A corrupt notice no notifier carries is settled without a message, so the log is the
        # only place left that says the state file, or the database's samples, were lost.
        if self._config.passes.routing.carriers(MessagePart.CORRUPT_STATE):
            return
        for notice, lost, extra_key in (
            (carried.notices.state_file, "the state file", "corrupt_moved_to"),
            (carried.notices.database, "the Wi-Fi sample database", "db_corrupt_moved_to"),
            (carried.notices.settings, "the file with the changed settings", "settings_corrupt_moved_to"),
        ):
            if notice is None:
                continue
            logger.warning(
                "%s: %s was corrupt and was moved aside to %s; no notifier carries corrupt_state, "
                "so no message reports it",
                where,
                lost,
                notice.moved_to,
                extra={extra_key: str(notice.moved_to)},
            )

    def _log_unsent_repairs(self, outcome: PassOutcome) -> None:
        # A report no notifier is sent is settled without a message, so the log is the only place
        # left that says the repair happened: a warning when none carries repairs, no more than a
        # note when each is told of failed ones only. Each kind looks at its own keys: a clock and a
        # wedge repair of one speaker at one moment have equal ones.
        routed = tuple(outcome.routed.values())
        clock = _unsent(outcome.clock_reports, told=(r.clock_repairs for r in routed), of=lambda r: r.device_id)
        account = _unsent(
            outcome.account_reports, told=(r.account_repairs for r in routed), of=lambda r: f"account {r.shown}"
        )
        wedge = _unsent(outcome.wedge_reports, told=(r.wedge_repairs for r in routed), of=lambda r: r.device_id)
        carried = bool(self._config.passes.routing.carriers(MessagePart.REPAIRS))
        for noun, extra_key, unsent in (
            ("clock repair", "clock_reports_unsent", clock),
            ("preset repair", "account_reports_unsent", account),
            ("wedge repair", "wedge_reports_unsent", wedge),
        ):
            _log_unsent(noun, extra_key, unsent, carried=carried)

    def _record_start(self, sent: SendRecord, guard: PassGuard) -> None:
        # The start message's outcomes teach the notifier health as a pass's do: the first start
        # after a notifier was fixed ends its streak even when the first pass has nothing to send.
        unrecorded = self._update(lambda state: started_state(state, sent), guard)
        if unrecorded is None:
            return
        if sent.delivery is None:
            # Nothing was sent: a corrupt notice nobody carries was settled, or the floor held the
            # start message back; either is decided again by the next pass.
            logger.warning(
                "serve start: what the start settled or held back was not recorded; the next pass decides it again: %s",
                unrecorded,
            )
            return
        again = "; the next message reports the corrupt notice again" if sent.notices.any else ""
        logger.warning(
            "serve start: the start message was delivered, its delivery not recorded (the notifiers' health "
            "learns it from the next message%s): %s",
            again,
            unrecorded,
        )

    def _hand_over(
        self, messages: Mapping[str, Message], *, within_s: Mapping[str, float] = MappingProxyType({})
    ) -> Delivery:
        # The loop's one way out to the notifiers, so no message can leave in another language than the one set.
        return deliver_each(
            messages,
            self._ports.notifiers,
            within_s=within_s,
            monotonic=self._deadline.monotonic,
            words=self._config.words,
        )

    def _delivered_or_end(self, messages: Mapping[str, Message]) -> Delivery:
        delivery = self._hand_over(messages)
        if not delivery.delivered:
            logger.error("serve start: the start message was delivered by no notifier; serve ends")
            raise StartMessageUndeliveredError(
                {name: outcome.reason or "failed" for name, outcome in delivery.outcomes.items()}
            )
        return delivery

    def _for_delivery(self, guard: PassGuard) -> None:
        # The notifiers' budgets, once per pass: a report sent after the pass's own message fits
        # in what that extension left, so the stop latency in the module holds. The deadline runs
        # for every delivery, also one after a lock wait that gave up and left it paused.
        if self._extended_for_delivery is not guard:
            self._extended_for_delivery = guard
            guard.extend(self._delivery_s)
        guard.working()

    def _tick(self, kind: PassKind, *, started: int) -> PassOutcome | None:
        # The pass's outcome, or None when none completed.
        if self._take_up_settings():
            self._settings_to_record = True
        guard, close = self._guard(self._config.budget.base_s)
        self._recorded = None
        try:
            if self._settings_to_record or self._settings_replaced is not None:
                self._record_settings(guard)
            outcome = self._pass(kind, guard)
            self._deliver(outcome, guard)
        except StateLockWaitStoppedError:
            # Stopped before the pass held the lock: nothing ran, so nothing is counted.
            return None
        except Exception as exc:
            self._failed(kind, exc, guard, at=started)
            self._schedule.failed(kind, started=started)
            if self._ports.board is not None:
                self._ports.board.failed(self._failing)
            return None
        else:
            self._failing = self._failing.ended()
            self._schedule.ran(kind, started=started, recheck_at=outcome.folded.recheck_at)
            self._watch_after(outcome)
            self._show(outcome)
            return outcome
        finally:
            # However the pass ended, no deadline outlives it; what its read learned of the site
            # sizes every later wait.
            close()
            self._site = guard.site

    def _show(self, outcome: PassOutcome) -> None:
        # Showing a pass must never end the loop: what it read is already saved and sent.
        board = self._ports.board
        if board is None:
            return
        state = outcome.state if self._recorded is None else self._recorded
        try:
            board.completed(
                live_status(
                    outcome,
                    state,
                    passes=self._config.passes,
                    site_pass_s=self._config.site_pass_s,
                    paused_repairs=self._paused_repairs,
                )
            )
        except Exception as exc:
            logger.error("what the pass left could not be put on the status board: %s", _describe(exc))

    def _pass(self, kind: PassKind, guard: PassGuard) -> PassOutcome:
        setter, writer, storer = self._ports.clock_setter, self._ports.repair_writer, self._ports.preset_storer
        # The repair budget is measured on the clock the pass deadline runs on.
        monotonic = self._deadline.monotonic
        clocks = None if setter is None else ClockRepairPorts(setter=setter, monotonic=monotonic)
        accounts = (
            None
            if writer is None and storer is None
            else AccountRepairPorts(writer=writer, storer=storer, wait=self._repair_wait, monotonic=monotonic)
        )
        # A dry run waits its settle too, on the same seam: its two reads stand as far apart as a press's.
        presses = WedgePorts(presser=self._ports.key_presser, wait=self._repair_wait, monotonic=monotonic)
        with self._ports.open_site() as access:
            return run_pass(
                access,
                self._ports.store,
                kind=kind,
                config=self._config.passes,
                ports=PassPorts(
                    guard=guard,
                    clock_repair=clocks,
                    account_repair=accounts,
                    wedge_repair=presses,
                    wifi_set=self._wifi_set,
                    links=self._links,
                    confirm_clock=self._confirm_clock,
                    stuck=self._stuck(),
                ),
            )

    def _deliver(self, outcome: PassOutcome, guard: PassGuard) -> None:
        self._join(outcome.state.failing_passes)
        carried = self._owed(outcome)
        wifi = self._wifi_owed(outcome, guard)
        plain = self._with_notes(outcome.routed, carried)
        self._log_uncarried_corrupt(carried, where="pass")
        self._log_unsent_repairs(outcome)
        with_report, wifi = self._with_wifi_report(plain, wifi)
        first = self._send(self._gate(with_report, kind=FloorKind.MESSAGE), guard)
        # What a refused report kept from its notifier goes out now; everything below but the
        # report's own bookkeeping counts what each notifier has in the end.
        sending = self._send_the_rest(plain, first)
        gated, delivery = sending.gated, sending.delivery
        settled = settle(
            gated.routed,
            taken=_taken(delivery),
            due=_due(outcome, carried, wifi_report=any(r.wifi_report for r in gated.routed.values())),
            held=gated.held,
        )
        self._sent(gated, delivery, where="pass", named=False)
        self._learn_who_refused(wifi, first, sending)
        if carried.recovery and settled.recovered:
            # The owner was told passes complete again (or no notifier is to say it): every streak
            # so far is settled, whether the record below is saved or not (the state's copy then
            # lags until the next save).
            self._failing = FailingPasses()
        sent = SendRecord(
            delivery=delivery,
            settled=settled,
            notices=carried.notices,
            configured=self._configured,
            floors=self._floors,
            wifi=self._wifi_settled(wifi, first.delivery, delivered=settled.wifi_report),
        )
        self._record_and_beat(outcome, sent, guard=guard, held=bool(gated.held))

    def _send(self, gated: Gated, guard: PassGuard) -> _Sending:
        messages = gated.messages
        if not messages:
            return _Sending(gated=gated)
        # Every notifier may take its whole budget: the deadline grows by their sum first.
        self._for_delivery(guard)
        delivery = self._hand_over(messages)
        return _Sending(gated=gated, delivery=delivery)

    def _send_the_rest(self, plain: Mapping[str, Routed], first: _Sending) -> _Sending:
        # Inside what the first send left of the same budgets, so the pass takes no longer for it.
        if first.delivery is None:
            return first
        budgets = {n.name: n.budget_s for n in self._ports.notifiers}
        within_s = rest_within(first.gated, first.delivery, budgets=budgets)
        rest = self._gate({name: plain[name] for name in within_s}, kind=FloorKind.MESSAGE, past_floor=True)
        if not rest.messages:
            return first
        again = self._hand_over(rest.messages, within_s=within_s)
        return _Sending(gated=first.gated.then(rest), delivery=first.delivery.then(again))

    def _wifi_owed(self, outcome: PassOutcome, guard: PassGuard) -> WifiOwed:
        # Owed only while sampling is on and somebody would be sent it: with neither, the state
        # keeps no day, and a site switched on later starts with the next report.
        reporter = self._ports.wifi_report
        carriers = self._config.passes.routing.carriers(MessagePart.WIFI_REPORT)
        if reporter is None or not carriers:
            return WifiOwed(due=ReportDue())
        after, now = outcome.state.wifi_reported_day, self._ports.clock.now()
        due = reporter.due(after, now=now)
        offered_to = self._wifi_retry.may_have_it(carriers, now=now)
        if due.day is None or not offered_to:
            return WifiOwed(due=due, after=after)
        self._for_delivery(guard)
        report = reporter.report(due.day)
        settled = reporter.settled_before(due.day, recorded=after)
        if report is not None and self._unwanted(report, reporter=reporter, settled=settled):
            return self._settled_quietly(due.day, reporter=reporter, after=after)
        return WifiOwed(due=due, report=report, offered_to=offered_to, after=after, settled=settled)

    def _settled_quietly(self, day: date, *, reporter: WifiReporter, after: date | None) -> WifiOwed:
        # Nothing was wrong and nobody asked to hear that: the day is over like a sent one.
        reporter.nothing_to_tell(day)
        logger.info(
            "pass: the Wi-Fi report for %s is not sent: nothing was wrong, and wifi_report is on_error",
            day,
            extra={"wifi_report_quiet_day": day.isoformat()},
        )
        return WifiOwed(due=ReportDue(settle=day), after=after)

    def _unwanted(self, report: WifiReport, *, reporter: WifiReporter, settled: date | None) -> bool:
        # Nothing was wrong and no notifier asked to hear that. The alerts of this pass wait behind
        # the judgment, so an error in it leaves the report owed like one that cannot be composed.
        try:
            return not self._config.passes.routing.wants_wifi_report(report, settled=settled)
        except Exception as exc:
            reporter.not_composed(report.day, exc)
            return False

    def _with_wifi_report(self, routed: Mapping[str, Routed], wifi: WifiOwed) -> tuple[Mapping[str, Routed], WifiOwed]:
        # The messages with the report in them, or with why there is none once that is worth telling.
        reporter, day = self._ports.wifi_report, wifi.due.day
        if reporter is None or day is None or not wifi.offered_to:
            return routed, wifi
        if wifi.report is not None:
            try:
                with_report = self._with_part(routed, wifi, wifi.report)
            except Exception as exc:
                # The alerts are composed already and go as they are. The report stays built, so
                # trying it again with the next pass costs no read.
                reporter.not_composed(day, exc)
            else:
                reporter.made()
                return with_report, wifi
        not_made = reporter.not_made(day, now=self._ports.clock.now())
        if not_made is None:
            return routed, wifi
        try:
            with_note = self._with_part(routed, wifi, not_made)
        except Exception as exc:
            # What broke the report can break the note as well, and the alerts must still go.
            reporter.not_composed(day, exc)
            return routed, wifi
        return with_note, replace(wifi, not_made=not_made)

    def _with_part(
        self, routed: Mapping[str, Routed], wifi: WifiOwed, part: WifiReport | ReportNotMade
    ) -> Mapping[str, Routed]:
        switches = self._config.passes.routing.by_notifier
        with_part = {
            name: with_routed_wifi_report(r, switches=switches[name], report=part, settled=wifi.settled)
            for name, r in routed.items()
            if name in wifi.offered_to
        }
        return {**routed, **with_part}

    def _learn_who_refused(self, wifi: WifiOwed, first: _Sending, sending: _Sending) -> None:
        had_it = {name for name, r in first.gated.routed.items() if r.wifi_report}
        refused_by = sorted(had_it - _taken(first.delivery))
        self._wifi_retry.after_pass(refused_by=refused_by, unbuilt=wifi.unbuilt, at=self._ports.clock.now())
        has_the_rest = _taken(sending.delivery)
        for name in refused_by:
            logger.warning(
                "pass: %s did not take the %s for %s; %s",
                name,
                "Wi-Fi report" if wifi.not_made is None else "note on the missing Wi-Fi report",
                wifi.due.day,
                "it took the rest of that message without the report"
                if name in has_the_rest
                else "its next message goes without the report",
                extra={"wifi_report_refused_by": name},
            )

    def _wifi_settled(self, wifi: WifiOwed, delivery: Delivery | None, *, delivered: bool) -> WifiSettled | None:
        reporter, day = self._ports.wifi_report, wifi.due.day
        if delivered and reporter is not None and wifi.not_made is not None:
            reporter.not_made_told()
            logger.info("pass: the note on the missing Wi-Fi report for %s was delivered", day)
        elif delivered and reporter is not None and day is not None:
            reporter.delivered(day)
            self._log_wifi_told(day, delivery)
        return wifi.to_record(delivered=delivered)

    def _log_wifi_told(self, day: date, delivery: Delivery | None) -> None:
        # A recipient that was refused never gets this day's report, so the log is what says so.
        carriers = self._config.passes.routing.carriers(MessagePart.WIFI_REPORT)
        partly = {name: some for name, some in _reached(delivery).items() if name in carriers}
        for name, some in partly.items():
            logger.warning(
                "pass: the Wi-Fi report for %s reached %d of %d recipients (%s); it is not sent again",
                day,
                some.count,
                some.of,
                name,
                extra={"wifi_report_day": day.isoformat(), "wifi_report_reached": some.count},
            )
        if not partly:
            logger.info("pass: the Wi-Fi report for %s was delivered", day, extra={"wifi_report_day": day.isoformat()})

    def _gate(self, routed: Mapping[str, Routed], *, kind: FloorKind, past_floor: bool = False) -> Gated:
        # The hourly floor of kind, decided on the clock as the messages would go out.
        passes = self._config.passes
        policy = FloorPolicy(
            interval_s=self._config.min_interval_s, site=passes.site, tz=passes.tz, past_floor=past_floor
        )
        return gate(routed, self._floors, kind=kind, now=self._ports.clock.now(), policy=policy)

    def _sent(self, gated: Gated, delivery: Delivery | None, *, where: str, named: bool) -> None:
        # Memory decides the floors; every save writes them whole.
        at = self._ports.clock.now()
        taken = _taken(delivery)
        self._floors = floors_after(self._floors, gated, taken=taken, at=at, named=named)
        if gated.held:
            logger.info(
                "%s: message held back by the floor of one message every %d s for: %s",
                where,
                self._config.min_interval_s,
                ", ".join(sorted(gated.held)),
                extra={"floor_held": sorted(gated.held)},
            )

    def _record_and_beat(self, outcome: PassOutcome, sent: SendRecord, *, guard: PassGuard, held: bool = False) -> None:
        at = self._ports.clock.now()
        recorded: bool | None = None
        warning: str | None = None
        delivery = sent.delivery
        # A held message changed its notifier's floor, which is a mark to write too.
        if held or self._to_record(outcome, sent):
            warning = self._record(outcome, sent, guard=guard, at=at)
            recorded = warning is None
        # Every part that was sent reached a notifier that carried it (decision 9); nothing due
        # counts as reached.
        beat = recorded is not False and sent.settled.complete
        heartbeat_sent = self._beat(guard) if beat else None
        log_pass(
            outcome,
            extra={
                "pass_delivered": None if delivery is None else delivery.delivered,
                "pass_delivery_recorded": recorded,
                "pass_heartbeat_sent": heartbeat_sent,
            },
            warning=warning,
        )

    def _to_record(self, outcome: PassOutcome, sent: SendRecord) -> bool:
        # A delivery teaches the notifier health; a settled part is a mark to write; a stale
        # failing count is the loop's own to save.
        stale = outcome.state.failing_passes != self._failing.ended()
        return sent.delivery is not None or sent.settled.anything or stale or sent.wifi is not None

    def _join(self, stored: FailingPasses) -> None:
        # After a start that could not read the state, a completed pass is the first read of it:
        # this process's count and mark join the stored streak as the pass read it. From then on
        # memory decides alone.
        if self._streak_unknown:
            self._failing = stored.then(self._failing)
            self._streak_unknown = False

    def _owed(self, outcome: PassOutcome) -> Carried:
        # Memory decides whether a recovery is owed, never the state's copy: that copy may still
        # hold a mark a delivered recovery settled while the lock was busy.
        state = outcome.state
        return Carried(notices=state.pending_notices, recovery=self._failing.reported is not None)

    def _with_notes(self, routed: Mapping[str, Routed], carried: Carried) -> Mapping[str, Routed]:
        streak = self._failing.consecutive
        notes = SelfNotes(
            corrupt=_report(carried.notices.state_file),
            recovered=carried.recovery,
            failed_in_a_row=streak,
            db_corrupt=_report(carried.notices.database),
            settings_corrupt=_report(carried.notices.settings),
        )
        passes = self._config.passes
        switches = passes.routing.by_notifier
        return {
            name: with_routed_notes(r, switches=switches[name], notes=notes, site=passes.site, tz=passes.tz)
            for name, r in routed.items()
        }

    def _record(self, outcome: PassOutcome, sent: SendRecord, *, guard: PassGuard, at: int) -> str | None:
        # None once recorded; else why not, for the pass's log line. The pass completed, so the
        # failing passes are saved as memory has them once it ended its streak.
        store = self._ports.store
        failing = self._failing.ended()
        try:
            with guard.hold():
                loaded = store.load()
                recorded = recorded_state(loaded, outcome, sent, at=at, failing=failing)
                store.save(recorded)
                self._recorded = recorded
        except StateLockBusyError:
            return DELIVERY_NOT_RECORDED
        except StateLockWaitStoppedError:
            return DELIVERY_NOT_RECORDED_ON_STOP
        return None

    def _beat(self, guard: PassGuard) -> bool | None:
        # The dead-man ping, inside the pass's working time: the deadline grows by its budget.
        # None: no heartbeat is configured.
        heartbeat = self._ports.heartbeat
        if heartbeat is None:
            return None
        guard.extend(heartbeat.budget_s)
        guard.working()
        try:
            outcome = heartbeat.beat()
        except Exception as exc:
            # A ping must never fail the pass, and an exception's text may quote the secret URL:
            # its type alone is named.
            reason = f"the heartbeat raised {type(exc).__name__}"
        else:
            if outcome.ok:
                return True
            reason = outcome.reason or "failed"
        logger.warning("heartbeat not sent: %s", reason, extra={"heartbeat_reason": reason})
        return False

    def _failed(self, kind: PassKind, exc: Exception, guard: PassGuard, *, at: int) -> None:
        self._failing = self._failing.failed(at=at)
        # A busy lock is not waited for a second time just to count the skip; memory keeps it.
        busy = isinstance(exc, StateLockBusyError)
        unpersisted = "the state lock was busy" if busy else self._save_failing(guard)
        consecutive = self._failing.consecutive
        logger.error(
            "%s pass failed (%d in a row): %s",
            kind.value,
            consecutive,
            _describe(exc),
            extra={
                "pass_kind": kind.value,
                "pass_error": _describe(exc),
                "pass_traceback": None if busy else scrubbed_traceback(exc),
                "pass_failing_consecutive": consecutive,
                "pass_failing_persisted": unpersisted is None,
                "pass_failing_not_persisted": unpersisted,
            },
        )
        # Decided on memory: the count joined to the stored streak once the state could be read;
        # while the stored streak is unknown, this process's own count (late, never early). Due
        # while the mark names another streak or none, so an earlier streak's owed recovery
        # never keeps this one quiet.
        if consecutive >= self._config.failing_passes_reported_at and not self._failing.streak_reported:
            self._report_failing(exc, guard, persist=not busy)

    def _report_failing(self, exc: Exception, guard: PassGuard, *, persist: bool) -> None:
        carriers = self._config.passes.routing.carriers(MessagePart.FAILING_PASSES)
        if not carriers:
            # Nobody is to be told, so nothing is marked and no "passes complete again" is owed.
            return
        message = compose_failing(
            site=self._config.passes.site, consecutive=self._failing.consecutive, error=_describe(exc)
        )
        gated = self._gate({name: Routed(message=message) for name in carriers}, kind=FloorKind.MESSAGE)
        delivery = None
        if gated.messages:
            try:
                self._for_delivery(guard)
                delivery = self._hand_over(gated.messages)
            except Exception as report_exc:
                # The report must not end the loop: the pass is already counted as failing.
                logger.error("the failing-pass report could not be sent: %s", _describe(report_exc))
                return
        self._sent(gated, delivery, where="failing-pass report", named=True)
        if not gated.own:
            # Every carrier's floor is shut: the report stays due, the next failing pass after the
            # floor opens sends it, and a pass completing first sends the note that names it. What
            # went out is a held start's note alone, once the start floor opened.
            self._save_report(
                guard, persist=persist, unsaved="the held failing-pass report was not recorded in the state"
            )
            return
        if not _taken(delivery) & gated.own.keys():
            logger.warning("the failing-pass report was delivered by no notifier; the next failing pass sends it again")
            return
        self._failing = self._failing.marked()
        self._save_report(
            guard, persist=persist, unsaved="the failing-pass report was delivered but not marked in the state"
        )

    def _save_report(self, guard: PassGuard, *, persist: bool, unsaved: str) -> None:
        # The failing passes and the floors, written whole; a busy lock is not waited for again.
        unrecorded = self._save_failing(guard) if persist else "the state lock was busy"
        if unrecorded is not None:
            logger.warning("%s: %s", unsaved, unrecorded)

    def _update(self, change: Callable[[StoredState], StoredState], guard: PassGuard) -> str | None:
        # None once the change is saved, else why not.
        try:
            self._change(change, guard)
        except Exception as exc:
            return _describe(exc)
        return None

    def _change(self, change: Callable[[StoredState], StoredState], guard: PassGuard) -> None:
        # One change under the lock, over the state as it loads then.
        store = self._ports.store
        with guard.hold():
            loaded = store.load()
            changed = change(loaded)
            if changed != loaded:
                store.save(changed)

    def _save_failing(self, guard: PassGuard) -> str | None:
        # Memory, written whole: nothing in the state's copy is merged into it, since the copy can
        # only lag. After a start that could not read the state, this first read joins memory to
        # the stored streak, ended if a pass completed since it started. None once saved.
        store = self._ports.store
        try:
            with guard.hold():
                loaded = store.load()
                failing = self._failing
                if self._streak_unknown:
                    failing = loaded.failing_passes.live(last_pass_at=loaded.watch.last_pass_at).then(failing)
                store.save(_with_floors(dataclasses.replace(loaded, failing_passes=failing), self._floors))
                self._failing = failing
                self._streak_unknown = False
        except Exception as exc:
            return _describe(exc)
        return None


def _report(notice: CorruptNotice | None) -> CorruptReport | None:
    return None if notice is None else CorruptReport(moved_to=str(notice.moved_to), found_at=notice.found_at)


def _describe(exc: BaseException) -> str:
    # An exception's text may quote a URL with a secret in it: every URL is cut to its host.
    # describe_exception never raises, even when exc's own __str__ does: this is called while
    # handling a failing pass or a failed state read, and must not itself end serve.
    return without_url_secrets(describe_exception(exc))
