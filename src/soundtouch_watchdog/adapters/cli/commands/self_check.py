"""The self-check command: can this user, with this configuration, run serve, and what does its state say?"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.adapters.config.api_settings import api_socket_path
from soundtouch_watchdog.adapters.config.stored_settings import live_settings
from soundtouch_watchdog.adapters.config.watchdog import account_repair_policy, message_routing, serve_stop_sizing
from soundtouch_watchdog.adapters.speaker.ssh import keygen_beside
from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.application.self_check import (
    ProblemKind,
    SelfCheckConfig,
    SelfCheckVerdict,
    SshNeed,
    SshUse,
    run_self_check,
    state_refusal,
)
from soundtouch_watchdog.domain.account_repair import latch_words

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..notifier_config import (
    NO_NOTIFIER,
    SENDS_NOTHING,
    configured_notifiers_or_exit,
    notifier_problems,
    unrouted_repair_problems,
)
from ..refusal import RefusalProblem, refuse_crash
from ..render_self_check import render_self_check_json, render_self_check_text
from ..typed_click import option
from ..watchdog_settings import SettingsChecks, service_url_problems, settings_or_exit

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.self_check import SelfCheckReport
    from soundtouch_watchdog.application.settings_store import StoredSettings

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_self_check"]

_COMMAND = "self-check"
_EXIT = {
    SelfCheckVerdict.OK: ExitCode.SUCCESS,
    SelfCheckVerdict.PROBLEMS: CheckVerdict.FINDINGS,
    SelfCheckVerdict.STATE_UNREADABLE: CheckVerdict.UNKNOWN,
    SelfCheckVerdict.CONFIG: ExitCode.CONFIG_ERROR,
}
#: Problems the state could not be checked past: also said on stderr, as ``accept`` says them.
_STATE_ERRORS = frozenset({ProblemKind.STATE_MISSING, ProblemKind.STATE_REFUSED, ProblemKind.STATE_CORRUPT})


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@option(
    "--speakers",
    "speakers",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help="Size the reported stop latency for this many speakers when the state knows fewer.",
)
@option(
    "--streams",
    "streams",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help="Size the reported stop latency for this many streams (one wave when 0).",
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_self_check(ctx: click.Context, *, speakers: int, streams: int, as_json: bool) -> None:
    """Check that this user, with this configuration, can run serve, and summarise what its state says.

    It checks the configuration, that a notifier is configured, that one configured notifier
    carries both the ``account-short`` alert and the repair reports while account repair is on (dry
    run included; refused otherwise, with no notifier at all among it), that this user finds the
    ssh program while the clock repair is live or Wi-Fi sampling is on, that this user may read and
    write the state file and its directory and take the state lock, and whether another process holds the lock now
    (never waited for). The state is read without the lock and nothing in it is changed: a corrupt
    file is left for serve. Then: the last completed pass and its age, failing passes, a corrupt
    state not yet reported, alerting keys, failing notifiers, each repair kind's mode (live or dry
    run), whether account repair is latched off, an account repair in progress (shown as the file
    holds it: the next pass turns one a stopped process left into interrupted) and the speakers a
    repair still waits to judge; none of these four is a problem. While short is listed: how many
    speakers the passes saw holding a button, for how many a button lost from the speaker and its
    copy could be restored from the other speakers now and why not for the rest; never a problem.
    Settings changed while serve ran count as they do for serve, and what only such a change causes
    (a repair that pauses, every message switched off) is shown and is no problem.
    Run it as the user serve runs as.

    Exit codes: 0 all good, 1 problems found (each listed), 2 the state file is corrupt or the
    command itself failed, 75 the resolver could not answer for repair.speaker_service_url's name
    now and nothing it checks before its report is wrong (try again later; a corrupt state file is
    reported only once the name resolves), 78 configuration (including no state file, a state file
    another user owns or this user may not read, and a state directory this user may not reach).
    Under --json each problem has a kind: no state file is state-missing, any other
    refused state file state-refused, a failing notifier notifier-failing (naming it in notifier),
    and in a refusal's error.problems an unanswered lookup is lookup-unanswered; and
    data.stop_latency is the longest stop of serve under this configuration, sized for the
    speakers the state knows or --speakers, whichever is more (install-service sizes the unit's
    stop timeout from it).
    """
    cli_ctx = get_cli_context(ctx)
    # No notifier is a problem it reports, not one it refuses, unless account repair is on: then
    # unrouted_repair_problems refuses it with every config that leaves no one notifier carrying both
    # the account-short alert and the repair reports. An [email] section it cannot parse is refused,
    # judged with the settings. The state is what it reports on: what it would report
    # as configuration is judged only beside an unanswered lookup, which would hide it behind a 75.
    checks = SettingsChecks(
        refused=(
            service_url_problems,
            partial(notifier_problems, cli_ctx, required=False),
            partial(unrouted_repair_problems, cli_ctx),
        ),
        reported=(partial(_state_problems, cli_ctx),),
    )
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=checks)
    notifiers = configured_notifiers_or_exit(ctx, cli_ctx, settings, command=_COMMAND, as_json=as_json)
    services = cli_ctx.services
    store = services.open_state_store(settings, create=False)
    names = tuple(notifier.name for notifier in notifiers)
    config = _self_check_config(settings, names=names, stored=_stored_settings(cli_ctx, settings))
    try:
        with lib_log_rich.runtime.bind(job_id="cli-self-check", extra={"command": _COMMAND}):
            report = run_self_check(
                store, probe=services.probe_state_access, which=services.which, config=config, now=services.now()
            )
            _log(report)
    except Exit:
        raise
    except Exception as exc:
        refuse_crash(ctx, exc, command=_COMMAND, as_json=as_json, show_traceback=cli_ctx.traceback)
    for problem in report.problems:
        if problem.kind in _STATE_ERRORS:
            # The path comes from the configuration: stripped here as the same line is on stdout.
            safe_console.echo(safe_console.strip_control_characters(f"Error: {problem.message}"), err=True)
    if as_json:
        known = () if report.state is None else report.state.known_speakers
        stop = serve_stop_sizing(settings, speakers=speakers, streams=streams, known_speakers=known)
        safe_console.echo(render_self_check_json(report, stop=stop))
    else:
        safe_console.echo(render_self_check_text(report, tz=settings.alerts.zone()))
    ctx.exit(_EXIT[report.verdict])


def _self_check_config(
    settings: WatchdogSettings, *, names: tuple[str, ...], stored: StoredSettings | None
) -> SelfCheckConfig:
    """What to judge against: the files' settings with the stored changes over them, as ``serve`` runs."""
    live = live_settings(settings, {} if stored is None else stored.values, notifiers=names)
    routing = message_routing(live.settings, notifiers=names)
    configured_silent = message_routing(settings, notifiers=names).sends_nothing
    return SelfCheckConfig(
        notifiers=names,
        health_notifiers=routing.heard_from(),
        heartbeat=settings.heartbeat.enabled,
        site_pass_s=settings.intervals.site_pass_s,
        stale_after_site_intervals=settings.intervals.stale_after_site_intervals,
        no_notifier=NO_NOTIFIER,
        # A problem only when the files say so too: a change alone must not make the exit code that undoes an update.
        sends_nothing=routing.sends_nothing and configured_silent,
        sends_nothing_message=SENDS_NOTHING,
        changes_send_nothing=routing.sends_nothing and not configured_silent,
        ssh=_ssh_use(settings),
        repair_modes=live.settings.repair.repair_modes,
        paused_repairs=live.paused_repairs,
        account_ending_chars=settings.alerts.account_ending_chars,
        # The configured kinds, paused ones too: a latch set before the pause still holds them.
        latch_words=latch_words(settings.repair.kinds),
        # The pass's own rule for keeping presence (watch_pass._with_presence), so the two cannot differ.
        short_listed=account_repair_policy(live.settings).repairs_shorts,
        status_socket=settings.api.enabled,
        status_socket_path=api_socket_path(settings.api, runtime_directory=""),
        stored_settings=stored,
    )


def _stored_settings(cli_ctx: CLIContext, settings: WatchdogSettings) -> StoredSettings | None:
    """What was changed at run time; ``None`` when this user cannot read it."""
    try:
        return cli_ctx.services.open_settings(settings).store.read()
    except OSError:
        return None


def _ssh_use(settings: WatchdogSettings) -> SshUse | None:
    """The ssh ``serve`` runs under these settings and what runs it; ``None`` while nothing does.

    The clock repair runs it while it sets clocks (the rule that builds serve's clock setter,
    composition.clock_setter_for), the Wi-Fi sampler while it is enabled. The ``ssh-keygen`` looked
    up beside it is the one the speaker shell runs (:func:`~.speaker.ssh.keygen_beside`).
    """
    needs = tuple(
        need
        for need, on in (
            (SshNeed.CLOCK_REPAIR, settings.repair.sets_clocks),
            (SshNeed.WIFI_SAMPLING, settings.wifi.enabled),
        )
        if on
    )
    if not needs:
        return None
    return SshUse(binary=settings.ssh.binary, needed_by=needs, keygen=keygen_beside(settings.ssh.binary))


def _state_problems(cli_ctx: CLIContext, settings: WatchdogSettings) -> tuple[RefusalProblem, ...]:
    """What the report would call configuration about the state file, read as the report reads it, changing nothing.

    A state file missing, another user's, out of this user's reach, or there but unreadable to it:
    the report's state-missing and state-refused, each exit 78, with the kind and in the words the
    report would use (the same read, :func:`state_refusal`).
    """
    found = state_refusal(cli_ctx.services.open_state_store(settings, create=False))
    return () if found is None else (RefusalProblem(found.kind.value, found.message),)


def _log(report: SelfCheckReport) -> None:
    logger.log(
        logging.INFO if report.verdict is SelfCheckVerdict.OK else logging.WARNING,
        "self-check: %s",
        report.verdict.value,
        extra={"self_check_problems": [problem.kind.value for problem in report.problems]},
    )
