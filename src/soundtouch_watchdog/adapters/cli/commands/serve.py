"""The serve command: watch the site on a schedule and tell the owner what goes wrong."""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING, NoReturn

import lib_log_rich.runtime
import rich_click as click

from soundtouch_watchdog.domain.errors import (
    ServeAlreadyRunsError,
    StartMessageUndeliveredError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
)
from soundtouch_watchdog.domain.text import exception_text

from ...signals import SignalStop, stopped_by_signals
from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..notifier_config import configured_notifiers_or_exit, notifier_problems, unrouted_repair_problems
from ..refusal import refuse
from ..watchdog_settings import ERROR_KIND_CONFIG, service_url_problems, settings_or_exit

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_serve"]

#: Every refusal of the state path, or of the state's one serve, that can leave serve: from the
#: check before the loop and from the loop's own start (its instance lock). Each is for the owner
#: to fix, never a crash a restart cures, so each exits 78, the one code the unit does not restart
#: on; any other code would restart serve in a loop with no notifier ever tried.
_STATE_REFUSALS = (ServeAlreadyRunsError, StateFileUnreadableError, StateFileForeignOwnerError, StateFileMissingError)


@click.command("serve", context_settings=CLICK_CONTEXT_SETTINGS)
@click.pass_context
def cli_serve(ctx: click.Context) -> None:
    """Watch the site until stopped: a pass every site interval, the streams daily, alerts as they fall due.

    Only serve creates the state file. SIGTERM or SIGINT stops it once the running pass is done.

    Exit codes: 0 stopped cleanly, 78 configuration (including no notifier, a state path no pass
    could use, such as a directory there, one serve may not set up, such as a directory it may not
    write to, and another serve already running on the same state file), 75 a later start may
    succeed (the service manager restarts it): the start message reached no notifier (a watchdog
    that cannot alert does not run) or the resolver could not answer for
    repair.speaker_service_url's name now and nothing else is wrong, 70 a pass ran past its
    deadline (the service manager restarts it).
    """
    cli_ctx = get_cli_context(ctx)
    checks = (service_url_problems, partial(_start_problems, cli_ctx))
    settings = settings_or_exit(ctx, cli_ctx, command="serve", as_json=False, checks=checks)
    # Cannot refuse now: _start_problems parsed the same [email] section and found a notifier.
    notifiers = configured_notifiers_or_exit(ctx, cli_ctx, settings, command="serve", as_json=False)
    loop = cli_ctx.services.serve_loop(settings, notifiers=notifiers)
    try:
        # The loop logs "serve started" once it holds the instance lock, so a serve refused at
        # its start never says it started.
        with (
            lib_log_rich.runtime.bind(job_id="cli-serve", extra={"command": "serve"}),
            SignalStop() as stop,
            stopped_by_signals(stop),
        ):
            loop.run(stop)
    except _STATE_REFUSALS as exc:
        _refuse_state(ctx, exc)
    except StartMessageUndeliveredError as exc:
        safe_console.echo(f"Error: {exception_text(exc)}", err=True)
        ctx.exit(ExitCode.TEMPORARY_FAILURE)
    ctx.exit(ExitCode.SUCCESS)


def _start_problems(cli_ctx: CLIContext, settings: WatchdogSettings) -> tuple[str, ...]:
    """serve's own settings check: no notifier, or a state path or instance lock it could not use.

    Each is refused with 78 before serve starts, and judged with the settings, so it is named
    beside a name lookup that could not be answered rather than hidden behind a 75.
    """
    problems = (*notifier_problems(cli_ctx, settings, required=True), *unrouted_repair_problems(cli_ctx, settings))
    try:
        cli_ctx.services.open_state_store(settings, create=True).check_path()
        if not problems:
            # A serve with no notifier never builds its loop, not even for this check. The check
            # makes nothing on disk, so a serve refused for any reason (this one, the settings',
            # the lookup's) leaves no state directory or lock file: only its start makes them.
            cli_ctx.services.serve_loop(settings, notifiers=()).check_instance()
    except _STATE_REFUSALS as exc:
        return (*problems, exception_text(exc))
    return problems


def _refuse_state(ctx: click.Context, exc: Exception) -> NoReturn:
    """One ``Error:`` line naming the refusal, and exit 78: every refusal in ``_STATE_REFUSALS``."""
    refuse(ctx, exception_text(exc), kind=ERROR_KIND_CONFIG, code=ExitCode.CONFIG_ERROR, as_json=False, command="serve")
