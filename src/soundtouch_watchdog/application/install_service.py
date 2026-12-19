"""``install-service``: run ``serve`` as a systemd service, set up and verified as the user it runs as.

C1 decision 3 makes this a command rather than a documented file: the run identity and the file
modes are set explicitly, and the install is VERIFIED AS THE TARGET USER, which only a command
can do. What it does, in order, every side effect through a port (:mod:`.install_ports`):

1. Refuses (:class:`~.install_refusals.InstallRefusedError`, exit 78) what cannot be installed,
   each check in :mod:`.install_refusals`: another platform than Linux, a caller that is not
   root, ``LIB_LAYERED_CONFIG_ETC`` in the caller's environment, names systemd or useradd would
   refuse, missing or root accounts, an executable under a home directory or one the run user
   cannot run, a drop-in with other content, a unit file it did not write, a masked unit, or one
   it wrote for a different ``--profile`` (owner decision: its state directory follows the unit
   name, not the profile), a systemd older than :data:`~.unit_status.MINIMUM_SYSTEMD`. ``--print`` is
   refused only what it cannot render or what would make it show a file ``serve`` never reads.
2. Writes the drop-in (skipped when it already sets the same).
3. Runs ``self-check --json`` BEFORE starting, as a transient service with the unit's own user,
   group and sandbox (:func:`~.systemd_unit.service_sandbox`) through the unit's own executable,
   so a configuration, notifier, permission or ``ProtectHome=`` problem stops the install before
   anything runs.
4. Writes the unit, its ``TimeoutStopSec=`` sized from the stop latency that check reported (the
   configuration ``serve`` sees, the site its state knows), and reloads systemd.
5. Enables the unit and restarts it (not with ``--no-start``): a stopped unit starts, and one that
   already ran is restarted, so what is verified is what was just written, and a pass of the
   process that ran before can never verify it. The restart waits for the old ``serve`` to stop,
   so that one call gets the unit's ``TimeoutStopSec=`` on top of the command timeout
   (:func:`restart_timeout_s`), and the progress is told so before it starts. Then it runs
   ``self-check`` again and asks systemd whether the unit runs, and with ``--wait`` keeps doing
   both until ``self-check`` reports nothing after a pass since the start, or the wait is spent.

What the check before the start said about earlier passes is kept for the outcome from step 3 on,
so a failure after it (a ``daemon-reload`` that failed) still reports it.

How each answer is judged, what earlier passes left included, is :mod:`.install_verdict`. The
outcome always ends with one of "verified", "installed, not yet run (first pass pending)" or the
failure; its exit code is always one of :data:`~.install_verdict.EXIT_CODES`.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

from ..domain.text import exception_text
from .install_ports import InstallPlan, PlannedFile, StopSource
from .install_refusals import (
    InstallRefusedError,
    check_accounts_and_executable,
    check_dropin_free,
    check_environment,
    check_host,
    check_names,
    check_systemd,
    check_unit_free,
    checked_executable,
)
from .install_verdict import (
    Judged,
    Verification,
    judge_after_start,
    judge_before_start,
    not_started,
    read_unit_status,
    show_arguments,
    systemctl_failure,
    wait_ran_out,
    with_unit_status,
)
from .systemd_unit import (
    DROPIN_NAME,
    UnitSpec,
    dropin_matches,
    render_dropin,
    render_unit,
    service_sandbox,
    state_directory_name,
    timeout_stop_s,
    unit_settings_match,
)
from .unit_status import UnitStatus

if TYPE_CHECKING:
    from collections.abc import Callable

    from .install_ports import InstallFiles, InstallPorts, SelfCheckRun
    from .pass_guard import StopSizing
    from .systemd_unit import RunIdentity, UnitTimings

__all__ = [
    "STATE_ROOT",
    "UNIT_DIRECTORY",
    "WAIT_POLL_S",
    "CheckedInstall",
    "InstallOutcome",
    "InstallProgress",
    "InstallRequest",
    "WrittenFile",
    "check_installable",
    "install_checked",
    "install_service",
    "plan_install",
    "restart_timeout_s",
]

#: Where the unit goes: the directory for units the administrator installs.
UNIT_DIRECTORY = PurePosixPath("/etc/systemd/system")
#: Where systemd makes ``StateDirectory=``.
STATE_ROOT = PurePosixPath("/var/lib")
#: How often ``--wait`` asks ``self-check`` again.
WAIT_POLL_S = 5.0


@dataclass(frozen=True, slots=True, kw_only=True)
class InstallRequest:
    """What to install.

    Attributes:
        identity: The user and group ``serve`` runs as.
        unit_name: The unit's file name (``soundtouch-watchdog.service``).
        executable: ``--exec``; ``None`` for the running executable.
        profile: The configuration profile ``serve`` loads; ``None`` for none.
        stop: The longest stop of ``serve`` as this command reads the configuration, for the site
            ``speakers`` and ``streams`` name: the figure ``--print`` shows.
        speakers: ``--speakers``: how many speakers the site has (0: not said).
        streams: ``--streams``: how many streams its presets hold (0: not said).
        start: Enable and start the unit (``--no-start`` turns it off).
        wait_s: How long to wait for ``self-check`` to report nothing after the start.
        timings: ``RestartSec=`` and the stop margin, from ``[watchdog.service_manager]``.
        command_timeout_s: The most seconds each ``systemctl`` and ``systemd-run`` call may take
            (``[watchdog.service_manager] command_timeout_s``); the restart gets the unit's
            ``TimeoutStopSec=`` on top (:func:`restart_timeout_s`).
    """

    identity: RunIdentity
    unit_name: str
    executable: str | None
    profile: str | None
    stop: StopSizing
    timings: UnitTimings
    command_timeout_s: int
    speakers: int = 0
    streams: int = 0
    start: bool = True
    wait_s: float = 0.0


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckedInstall:
    """A request every refusal before the first write passed, with the plan those checks rendered.

    Made by :func:`check_installable`, the one way to :func:`install_checked`.

    Attributes:
        request: What to install.
        plan: The unit and the drop-in, rendered from ``request``.
    """

    request: InstallRequest
    plan: InstallPlan


@dataclass(frozen=True, slots=True, kw_only=True)
class WrittenFile:
    """A file the install wrote, or found already holding the same bytes.

    Attributes:
        path: The file.
        changed: Its bytes were written; ``False`` when it already held them.
        replaced: A file with other bytes was there before (an earlier install's unit).
        settings_changed: What it sets changed, not only its comments or layout (the unit is
            restarted on it whenever the install starts it).
    """

    path: PurePosixPath
    changed: bool
    replaced: bool = False
    settings_changed: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class InstallOutcome:
    """What the install did and what ``self-check`` said.

    Attributes:
        plan: What was (or, with ``--print``, would be) written.
        written: The files written (the unit, then the drop-in); empty with ``--print``.
        started: The unit was enabled and (re)started.
        verification: What ``self-check`` as the run user said.
        exit_code: The install's exit code: one of :data:`~.install_verdict.EXIT_CODES`.
        problems: The failure's lines, or what is still pending for a not-yet-run install.
        before_start: What the check before the start reported about earlier passes
            (:data:`~.install_verdict.HISTORY_KINDS`), which did not block it, also beside a
            problem that did.
        stood_before: What a check after a pass since the start still reported of those, about
            the same notifier or corrupt file (:data:`~.install_verdict.STANDING_KINDS`), which
            does not fail the install, also beside a problem that did.
        never_blocking: What the last check made reported of
            :data:`~.install_verdict.NEVER_BLOCKING_KINDS` (the check after the start when there
            was one, else the check before it), so a line both reported is shown once; it never
            fails the install.
        summary: The outcome's last line: ``verified``, ``installed, not yet run (first pass
            pending)``, or the failure.
    """

    plan: InstallPlan
    written: tuple[WrittenFile, ...] = ()
    started: bool = False
    verification: Verification = Verification.NOT_CHECKED
    exit_code: int = 0
    problems: tuple[str, ...] = ()
    before_start: tuple[str, ...] = ()
    stood_before: tuple[str, ...] = ()
    never_blocking: tuple[str, ...] = ()
    summary: str = ""


class InstallProgress(Protocol):
    """Told what the install is about to wait for, before it waits."""

    def restarting(self, *, timeout_s: int) -> None:
        """The unit is restarted now: the call waits for the old ``serve`` to stop, up to ``timeout_s`` seconds."""
        ...


def restart_timeout_s(plan: InstallPlan, *, command_timeout_s: int) -> int:
    """The bound of the one ``systemctl restart`` call: the unit's stop timeout plus the command timeout.

    ``systemctl restart`` returns only once the old ``serve`` stopped, which systemd lets take up
    to ``TimeoutStopSec=`` (sized from the site, so it grows with the speakers); the command
    timeout on top covers the start and systemctl's own work. Every other call keeps the command
    timeout alone: none of them waits for a stop.

    Args:
        plan: The plan whose unit is restarted (its ``timeout_stop_s`` is the unit's, after the
            check before the start re-sized it).
        command_timeout_s: ``[watchdog.service_manager] command_timeout_s``.

    Returns:
        Seconds.

    Examples:
        At the defaults (a stop timeout of 441 s and a command timeout of 120 s) it is 561 s.
    """
    return plan.timeout_stop_s + command_timeout_s


def plan_install(request: InstallRequest, *, ports: InstallPorts) -> InstallPlan:
    """Render what the install writes, refusing what cannot be rendered or run under systemd.

    It has no side effect: it asks the ports only for the running executable (when the request
    names none), what that executable resolves to and runs, the caller's
    ``LIB_LAYERED_CONFIG_ETC`` and the app layer's directory. ``--print`` is this alone.

    Args:
        request: What to install.
        ports: The host's facts.

    Returns:
        The unit and the drop-in, with their paths.

    Raises:
        InstallRefusedError: A name, the executable's path, or the caller's environment cannot be used.
    """
    check_names(request.identity, unit_name=request.unit_name)
    check_environment(ports.host)
    executable = checked_executable(request.executable, ports=ports)
    # Named after the unit, never the profile (owner decision): two units, two states, and the
    # default unit keeps the directory every earlier install used.
    state_directory = STATE_ROOT / state_directory_name(request.unit_name)
    dropin = PlannedFile(
        path=ports.config_directory(request.profile) / DROPIN_NAME, text=render_dropin(state_directory)
    )
    return _sized(
        _Unsized(
            unit_name=request.unit_name,
            identity=request.identity,
            executable=executable,
            global_arguments=() if request.profile is None else ("--profile", request.profile),
            state_directory=state_directory,
            dropin=dropin,
            timings=request.timings,
        ),
        stop=request.stop,
        source=StopSource.THIS_COMMAND,
    )


def install_service(
    request: InstallRequest, *, ports: InstallPorts, progress: InstallProgress | None = None
) -> InstallOutcome:
    """Install, start and verify the unit; see the module.

    Args:
        request: What to install.
        ports: Every side effect.
        progress: Told before the restart how long it may wait; ``None`` tells no one.

    Returns:
        What was done and what ``self-check`` said; a failure after writing is an outcome too.

    Raises:
        InstallRefusedError: Nothing was written (exit 78).
    """
    return install_checked(check_installable(request, ports=ports), ports=ports, progress=progress)


def check_installable(request: InstallRequest, *, ports: InstallPorts) -> CheckedInstall:
    """Step 1 of the module: every refusal before the first write, writing nothing.

    It reads the host's facts, the accounts, the executable and the files in the way, and asks
    ``systemctl --version``; the command asks it with the settings, so a refusal here is named
    beside a name lookup that could not be answered rather than hidden behind a 75.

    Args:
        request: What to install.
        ports: The host's facts.

    Returns:
        The request and its plan, for :func:`install_checked`.

    Raises:
        InstallRefusedError: The install cannot go on (exit 78); nothing was written.
    """
    check_host(ports.host)
    planned = plan_install(request, ports=ports)
    check_accounts_and_executable(planned, ports=ports)
    check_dropin_free(planned, files=ports.files)
    check_unit_free(planned, files=ports.files, profile=request.profile)
    check_systemd(ports.systemctl("--version", timeout_s=request.command_timeout_s))
    return CheckedInstall(request=request, plan=planned)


def install_checked(
    checked: CheckedInstall, *, ports: InstallPorts, progress: InstallProgress | None = None
) -> InstallOutcome:
    """Steps 2 to 5 of the module, for a request :func:`check_installable` passed.

    Args:
        checked: The request and its plan.
        ports: Every side effect.
        progress: Told before the restart how long it may wait; ``None`` tells no one.

    Returns:
        What was done and what ``self-check`` said; a failure after writing is an outcome too.

    Raises:
        InstallRefusedError: The stop the check before the start reported could not size the
            unit; only the drop-in was written.
    """
    request, planned = checked.request, checked.plan
    dropin = _write(planned.dropin, files=ports.files, same=lambda data: dropin_matches(data, planned.state_directory))
    run = _self_check(planned, request=request, ports=ports)
    plan = (
        planned
        if run.stop is None
        else _sized(_unsized(planned, timings=request.timings), stop=run.stop, source=StopSource.SELF_CHECK)
    )
    unit = _write(plan.unit, files=ports.files, same=lambda data: unit_settings_match(data, plan.unit.text))
    # Judged before the reload: what the check said of earlier passes is reported on every path after it.
    before = judge_before_start(run, plan=plan)
    done = InstallOutcome(
        plan=plan, written=(unit, dropin), before_start=before.noted, never_blocking=before.never_blocking
    )
    failed = systemctl_failure(ports.systemctl("daemon-reload", timeout_s=request.command_timeout_s), "daemon-reload")
    if failed is not None:
        return _with(done, failed)
    if before.verification is Verification.FAILED or not request.start:
        return _with(done, not_started(before))
    failed = _systemctl_each(ports, ("enable", plan.unit_name), timeout_s=request.command_timeout_s)
    if failed is not None:
        return _with(done, failed)
    # A restart, never enable --now: that would leave a running unit on its old settings, and its
    # next pass would read as one since the start. Not --no-block: its return is what says the
    # old process is gone (read below), so it is given the stop the unit allows instead.
    restart_s = restart_timeout_s(plan, command_timeout_s=request.command_timeout_s)
    if progress is not None:
        progress.restarting(timeout_s=restart_s)
    failed = _systemctl_each(ports, ("restart", plan.unit_name), timeout_s=restart_s)
    if failed is not None:
        return _with(done, failed)
    # The start as this command's wall clock reads it, the clock serve stamps last_pass_at with:
    # systemd's own start time is monotonic, or a formatted local time (epoch only from systemd
    # 251). Read only AFTER restart returns: the old process is gone by then, with
    # Type=simple the new one cannot have completed a pass yet, so a pass the OLD process
    # completed and saved while systemd was still stopping it (between the enable above and the
    # kill) can no longer land inside the floored second that counts as "since the start".
    started_at = ports.clock()
    after = _verified_after_start(plan, before=run, request=request, ports=ports, started_at=started_at)
    # The check after the start replaces the one before it as what never blocks: it is the newer
    # word on the same notice, so a line both reported is shown once.
    started = dataclasses.replace(done, started=True, stood_before=after.noted, never_blocking=after.never_blocking)
    return _with(started, after)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Unsized:
    """A plan before its unit is rendered: everything but the stop timeout."""

    unit_name: str
    identity: RunIdentity
    executable: PurePosixPath
    global_arguments: tuple[str, ...]
    state_directory: PurePosixPath
    dropin: PlannedFile
    timings: UnitTimings


def _unsized(plan: InstallPlan, *, timings: UnitTimings) -> _Unsized:
    return _Unsized(
        unit_name=plan.unit_name,
        identity=plan.identity,
        executable=plan.executable,
        global_arguments=plan.global_arguments,
        state_directory=plan.state_directory,
        dropin=plan.dropin,
        timings=timings,
    )


def _sized(base: _Unsized, *, stop: StopSizing, source: StopSource) -> InstallPlan:
    timeout = timeout_stop_s(stop.latency_s, margin_s=base.timings.stop_margin_s)
    spec = UnitSpec(
        identity=base.identity,
        state_directory_name=base.state_directory.name,
        executable=base.executable,
        global_arguments=base.global_arguments,
        timeout_stop_s=timeout,
        stop=stop,
        timings=base.timings,
    )
    try:
        unit_text = render_unit(spec)
    except ValueError as exc:
        raise InstallRefusedError(exception_text(exc)) from None
    return InstallPlan(
        unit_name=base.unit_name,
        identity=base.identity,
        executable=base.executable,
        global_arguments=base.global_arguments,
        state_directory=base.state_directory,
        stop=stop,
        stop_source=source,
        timeout_stop_s=timeout,
        unit=PlannedFile(path=UNIT_DIRECTORY / base.unit_name, text=unit_text),
        dropin=base.dropin,
    )


def _write(planned: PlannedFile, *, files: InstallFiles, same: Callable[[bytes], bool]) -> WrittenFile:
    """Write ``planned`` unless it holds those bytes; ``same`` says whether other bytes set the same."""
    data = planned.text.encode()
    present = files.read(planned.path)
    if present == data:
        return WrittenFile(path=planned.path, changed=False)
    files.write(planned.path, data)
    if present is None:
        return WrittenFile(path=planned.path, changed=True)
    return WrittenFile(path=planned.path, changed=True, replaced=True, settings_changed=not same(present))


def _self_check(plan: InstallPlan, *, request: InstallRequest, ports: InstallPorts) -> SelfCheckRun:
    site = (("--speakers", str(request.speakers)) if request.speakers else ()) + (
        ("--streams", str(request.streams)) if request.streams else ()
    )
    argv = (str(plan.executable), *plan.global_arguments, "self-check", "--json", *site)
    sandbox = service_sandbox(plan.identity, state_directory_name=plan.state_directory.name)
    return ports.self_check(sandbox, argv, timeout_s=request.command_timeout_s)


def _verified_after_start(
    plan: InstallPlan, *, before: SelfCheckRun, request: InstallRequest, ports: InstallPorts, started_at: float
) -> Judged:
    """Check and ask systemd after the start; with ``--wait`` again until verified or the wait is spent.

    ``before`` is the check before the start, against which each check after it is judged.

    systemd's status is read once right after the start too: a unit that restarted between that
    read and a later one failed in between. A failing first read only leaves that comparison out;
    every later read is judged.
    """
    show = show_arguments(plan.unit_name)
    right_after = read_unit_status(
        ports.systemctl(*show, timeout_s=request.command_timeout_s), unit_name=plan.unit_name
    )
    baseline = right_after if isinstance(right_after, UnitStatus) else None
    begun = ports.monotonic()
    while True:
        run = _self_check(plan, request=request, ports=ports)
        judged = judge_after_start(run, before=before, plan=plan, started_at=started_at, now=ports.clock())
        status = ports.systemctl(*show, timeout_s=request.command_timeout_s)
        judged = with_unit_status(judged, status, unit_name=plan.unit_name, baseline=baseline)
        if judged.verification is not Verification.NOT_YET_RUN or request.wait_s <= 0:
            return judged
        left = request.wait_s - (ports.monotonic() - begun)
        if left <= 0:
            return wait_ran_out(judged, wait_s=request.wait_s)
        ports.sleep(min(WAIT_POLL_S, left))


def _systemctl_each(ports: InstallPorts, arguments: tuple[str, ...], *, timeout_s: int) -> Judged | None:
    return systemctl_failure(ports.systemctl(*arguments, timeout_s=timeout_s), *arguments)


def _with(outcome: InstallOutcome, judged: Judged) -> InstallOutcome:
    return dataclasses.replace(
        outcome,
        verification=judged.verification,
        exit_code=judged.exit_code,
        problems=judged.problems,
        summary=judged.summary,
    )
