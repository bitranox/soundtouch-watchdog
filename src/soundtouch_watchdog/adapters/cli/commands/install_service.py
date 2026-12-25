"""The install-service command: run serve as a systemd service, written and verified as the user it runs as."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.config.watchdog import serve_stop_sizing
from soundtouch_watchdog.application.install_refusals import InstallRefusedError
from soundtouch_watchdog.application.install_service import (
    CheckedInstall,
    InstallOutcome,
    InstallRequest,
    check_installable,
    install_checked,
    plan_install,
)
from soundtouch_watchdog.application.systemd_unit import RunIdentity, UnitTimings

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..refusal import refuse, refuse_crash
from ..render_install_service import render_install_json, render_install_text, render_plan_text
from ..typed_click import option
from ..watchdog_settings import ERROR_KIND_CONFIG, SettingsChecks, refuse_startup_failure, settings_or_exit

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.install_ports import InstallPorts

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["DEFAULT_ACCOUNT", "DEFAULT_UNIT_NAME", "ERROR_KIND_USAGE", "cli_install_service"]

_COMMAND = "install-service"
#: The run user and group a default install expects (created by the owner, never by the command).
DEFAULT_ACCOUNT = __init__conf__.LAYEREDCONF_SLUG
DEFAULT_UNIT_NAME = f"{__init__conf__.LAYEREDCONF_SLUG}.service"
#: The ``error.kind`` of an envelope for options that cannot go together.
ERROR_KIND_USAGE = "usage"
#: The exit code of options that cannot go together: click's own for a usage error.
_USAGE = 2


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@option("--user", "user", default=DEFAULT_ACCOUNT, show_default=True, help="The user serve runs as (must exist).")
@option("--group", "group", default=DEFAULT_ACCOUNT, show_default=True, help="The group serve runs as (must exist).")
@option(
    "--exec",
    "executable",
    default=None,
    metavar="PATH",
    help="The soundtouch-watchdog executable the unit starts; default: the running one.",
)
@option(
    "--unit-name",
    "unit_name",
    default=DEFAULT_UNIT_NAME,
    show_default=True,
    help="The unit's file name; serve's state goes in /var/lib/<this name without .service>.",
)
@option(
    "--speakers",
    "speakers",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help=(
        "How many speakers the site has: sizes the stop timeout. Default: the speakers serve's state "
        "knows (a re-install), else one wave (as many as watchdog.timeouts.max_parallel)."
    ),
)
@option(
    "--streams",
    "streams",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help="How many streams the presets hold: sizes the stop timeout. Default: one wave (max_parallel streams).",
)
@option("--print", "print_only", is_flag=True, default=False, help="Print the unit and the drop-in; change nothing.")
@option("--no-start", "no_start", is_flag=True, default=False, help="Write and reload, but do not enable or start.")
@option(
    "--wait",
    "wait_s",
    type=click.FloatRange(min=0),
    default=0.0,
    show_default=True,
    metavar="SECONDS",
    help=(
        "After the start, run self-check (and ask systemd) until it reports nothing but what stood before "
        "the install, at most this long."
    ),
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_install_service(
    ctx: click.Context,
    *,
    user: str,
    group: str,
    executable: str | None,
    unit_name: str,
    speakers: int,
    streams: int,
    print_only: bool,
    no_start: bool,
    wait_s: float,
    as_json: bool,
) -> None:
    """Install serve as a systemd service (Linux, systemd 242 or newer, as root), then verify it as the user it runs as.

    Writes /etc/systemd/system/<unit> (User=, Group=, StateDirectory=, hardening, a stop timeout
    sized from the configuration) and a drop-in in the configuration's app layer that points
    watchdog.state.directory at the unit's state directory, reloads systemd, runs self-check as the
    run user, then enables the unit and restarts it (a stopped unit starts; one that already ran
    restarts on what was just written) and runs self-check again. The user and group must exist: the
    command prints the useradd/groupadd lines, never runs them. Nothing secret is written into the
    unit.

    self-check runs as a transient service with the unit's own user, group and sandbox
    (ProtectHome=, ProtectSystem=strict, ...), so it meets what serve will meet; that needs
    systemd-run to know every one of them (RestrictSUIDSGID= came last), so systemd 242 or newer.
    Before the start, what it reports about earlier passes (stale, failing passes, a failing
    notifier, an unreported corrupt state) is shown but does not stop the install, since serve
    clears it once it runs: its first completed pass ends staleness and a failing streak, its start
    reports a corrupt state where corrupt_state is not never (with never everywhere the corrupt
    notice is settled and logged as a warning), and a notifier's failing streak ends with the first
    message delivered through it (a notifier carrying only rare parts ends it only when such a part
    is delivered, and one with every message at never has its streak dropped) - the start message
    (sent to each notifier whose [watchdog.messages.<notifier>] start is always, or on_error after
    an outage, a corrupt state to each whose corrupt_state is not never; serve exits 75 when none it
    was sent to took it) or any message a pass sends; with no start message due, as after a short
    stop by default, and nothing for a pass to send, a notifier fixed since still reports failing
    after the first pass. After the start nothing counts before a pass has run since the start: one
    that completed, or the first of a streak of failing passes that began after the start (a streak
    that began before the start and still runs is judged as earlier passes' until a pass completes);
    the command also asks systemd whether the unit runs (or restarted). Until such a pass, the
    command ends with "installed, not yet run (first pass pending)", and a serve that fails after it
    ended (a start message no notifier took, minutes later) is not seen. After such a pass, two
    problems the check before the start already reported stood before the install: a notifier that
    keeps failing (the same notifier), and a corrupt state file no message has reported yet (the
    same file). They are shown as "stood before" and do not fail the install. So a release that
    breaks a notifier already failing before it is verified too: both versions fail to deliver
    through it. Where a start message goes to a failing notifier and no notifier delivers, serve
    cannot run at all (its start message reaches no notifier), so the install still fails there;
    where none is due (start at never, or at on_error after a short stop), serve runs, so a lone
    notifier, or every notifier, failing before and after stands before too, and the install is
    verified though no notifier delivers. A Wi-Fi sample database serve's start moved aside, whose
    notice no message has delivered yet (db-corrupt-not-reported), is shown and never fails the
    install, before or after the start: a rollback cannot repair the database. Every other problem
    fails the install, also a notifier failing since the start, another corrupt file, a self-check
    too old to name the notifier, and a first install. --wait SECONDS keeps checking, self-check and
    systemd, until self-check reports nothing after a pass since the start but what stood before the
    install.

    The stop timeout is the longest stop of serve under the configuration serve sees (as
    self-check computes it as the run user) plus a margin, for the larger of the site
    --speakers/--streams name and the speakers serve's state knows; a site never read counts one
    wave of each. The output says what site it was sized for; --print sizes it from the
    configuration as this command reads it.

    Exit codes: 0 verified, or installed and not yet run; 1 problems self-check found, a unit
    systemd reports failed or restarting, or still pending after --wait; 2 could not tell (a
    systemctl call failed, self-check printed no report, the command itself failed) or options
    that cannot go together; 75 the resolver could not answer for repair.speaker_service_url's
    name now and nothing it checks before it installs is wrong; it installed nothing (try again
    later); 78 cannot install (not root,
    systemd older than 242, LIB_LAYERED_CONFIG_ETC set, a missing user or group, root or root's
    group as the run user, an executable the user cannot run or under a home directory, a drop-in
    with other content, a unit file it did not write, a masked unit, or one already running
    another profile) or the configuration self-check refused. --print works anywhere, as anyone who can read the
    configuration.
    """
    cli_ctx = get_cli_context(ctx)
    refuse_startup_failure(ctx, cli_ctx, command=_COMMAND, as_json=as_json)
    ports = cli_ctx.services.install_ports()
    _refuse_root_overrides(ctx, cli_ctx, ports=ports, as_json=as_json)
    _refuse_wait_without_start(ctx, no_start=no_start, wait_s=wait_s, as_json=as_json)

    def request_for(settings: WatchdogSettings) -> InstallRequest:
        return InstallRequest(
            identity=RunIdentity(user=user, group=group),
            unit_name=unit_name,
            executable=executable,
            profile=cli_ctx.profile,
            stop=serve_stop_sizing(settings, speakers=speakers, streams=streams),
            timings=UnitTimings(
                restart_sec_s=settings.service_manager.restart_sec_s,
                stop_margin_s=settings.service_manager.stop_margin_s,
            ),
            command_timeout_s=settings.service_manager.command_timeout_s,
            speakers=speakers,
            streams=streams,
            start=not no_start,
            wait_s=wait_s,
        )

    # It never reads the site, so an unset service_url is no problem of its own.
    preflight = _Preflight(ports, request_for=request_for, print_only=print_only)
    settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=SettingsChecks(refused=(preflight,)))
    with lib_log_rich.runtime.bind(job_id="cli-install-service", extra={"command": _COMMAND}):
        outcome = _run(ctx, cli_ctx, preflight.passed(), ports=ports, as_json=as_json)
    if as_json:
        safe_console.echo(render_install_json(outcome, printed_only=print_only))
    elif print_only:
        safe_console.echo(render_plan_text(outcome.plan))
    else:
        safe_console.echo(render_install_text(outcome))
    ctx.exit(outcome.exit_code)


def _refuse_root_overrides(ctx: click.Context, cli_ctx: CLIContext, *, ports: InstallPorts, as_json: bool) -> None:
    # The unit runs serve with the configuration alone: an override on this command line would size
    # the unit for settings serve never sees. The file named is the app layer's config.toml: the
    # config.d companions config-deploy writes beside it only show each key commented out.
    if cli_ctx.set_overrides or cli_ctx.env_file:
        config_toml = ports.config_directory(cli_ctx.profile).parent / "config.toml"
        message = (
            "install-service writes a unit that runs serve without --set or --env-file: put those settings "
            f"in {config_toml} (config-deploy writes it), and run install-service without them"
        )
        refuse(ctx, message, kind=ERROR_KIND_CONFIG, code=ExitCode.CONFIG_ERROR, as_json=as_json, command=_COMMAND)


def _refuse_wait_without_start(ctx: click.Context, *, no_start: bool, wait_s: float, as_json: bool) -> None:
    if no_start and wait_s > 0:
        message = "--wait waits for the started service: it cannot go with --no-start"
        refuse(ctx, message, kind=ERROR_KIND_USAGE, code=_USAGE, as_json=as_json, command=_COMMAND)


class _Preflight:
    """install-service's own settings check: every refusal before it writes anything.

    Judged with the settings, so "not root", a missing user or a systemd too old is named beside
    a name lookup that could not be answered rather than hidden behind a 75. What it checked is
    kept for the install, which must not ask the host again (``systemctl --version`` once).
    """

    def __init__(
        self, ports: InstallPorts, *, request_for: Callable[[WatchdogSettings], InstallRequest], print_only: bool
    ) -> None:
        self._ports = ports
        self._request_for = request_for
        self._print_only = print_only
        self._passed: InstallOutcome | CheckedInstall | None = None

    def __call__(self, settings: WatchdogSettings) -> tuple[str, ...]:
        """The refusal's lines, or none."""
        request = self._request_for(settings)
        try:
            if self._print_only:
                # --print is refused only what it cannot render: it is this plan alone.
                self._passed = InstallOutcome(plan=plan_install(request, ports=self._ports))
            else:
                self._passed = check_installable(request, ports=self._ports)
        except InstallRefusedError as exc:
            return exc.problems
        return ()

    def passed(self) -> InstallOutcome | CheckedInstall:
        """With ``--print`` the outcome to show, else the checked install.

        Raises:
            RuntimeError: The check never ran, or refused, so nothing may be installed.
        """
        if self._passed is None:
            raise RuntimeError("install-service's checks never passed")
        return self._passed


class _SaysTheRestartWait:
    """Says, before the restart, how long it may wait for the old serve to stop.

    The text lines go to stdout ahead of the report; with ``--json`` the line goes to stderr, so
    stdout stays the one envelope while an operator watching the run still sees why it waits.
    """

    def __init__(self, *, as_json: bool) -> None:
        self._as_json = as_json

    def restarting(self, *, timeout_s: int) -> None:
        """Print ``stopping the old serve (up to N s)``."""
        safe_console.echo(f"stopping the old serve (up to {timeout_s} s)", err=self._as_json)


def _run(
    ctx: click.Context,
    cli_ctx: CLIContext,
    passed: InstallOutcome | CheckedInstall,
    *,
    ports: InstallPorts,
    as_json: bool,
) -> InstallOutcome:
    if isinstance(passed, InstallOutcome):
        return passed
    try:
        outcome = install_checked(passed, ports=ports, progress=_SaysTheRestartWait(as_json=as_json))
    except InstallRefusedError as exc:
        code = ExitCode.CONFIG_ERROR
        refuse(ctx, *exc.problems, kind=ERROR_KIND_CONFIG, code=code, as_json=as_json, command=_COMMAND)
    except Exception as exc:
        refuse_crash(ctx, exc, command=_COMMAND, as_json=as_json, show_traceback=cli_ctx.traceback)
    logger.log(
        logging.INFO if outcome.exit_code == 0 else logging.WARNING,
        "install-service: %s",
        outcome.verification.value,
        extra={"unit": str(outcome.plan.unit.path), "started": outcome.started, "exit_code": outcome.exit_code},
    )
    return outcome
