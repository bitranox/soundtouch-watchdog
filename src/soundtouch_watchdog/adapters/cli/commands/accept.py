"""The accept command: after a deliberate change, the current state becomes the last-known-good."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.application.accept import AcceptRequest
from soundtouch_watchdog.application.check import CheckVerdict

from ...signals import SignalStop, stopped_by_signals
from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..render_accept import render_accept_json, render_accept_text, succeeded
from ..state_file import StateFileCheck, refuse_state, say_waiting
from ..typed_click import option
from ..watchdog_settings import service_url_problems, settings_or_exit

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.accept import AcceptOutcome
    from soundtouch_watchdog.application.ports import StateStore

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_accept"]


@click.command("accept", context_settings=CLICK_CONTEXT_SETTINGS)
@option(
    "--dry-run", "dry_run", is_flag=True, default=False, help="Read and decide, print what would change, save nothing."
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_accept(ctx: click.Context, dry_run: bool, as_json: bool) -> None:
    """Make the current state the last-known-good, after a deliberate change (a preset, an account, a retired speaker).

    Every speaker read completely is taken as it is now, and the alerts that difference raised
    are cleared without a recovery message; a speaker the service no longer lists is retired, with
    its alerts. Other faults (unreachable, disagrees with the service, a clock) stay. It waits for
    a running serve pass to let go of the state lock, and uses the state file serve created: run
    it as the user serve runs as. Try --dry-run first: the old last-known-good is not kept.

    Exit codes: 0 saved (or would save, with --dry-run), 2 could not tell (nothing could be
    accepted or retired, the state file is corrupt, the state lock stayed held, a stop, or the
    command itself failed), 70 the read under the state lock ran past the pass deadline (the
    process ends from the deadline's timer thread, so no --json envelope is printed), 75 the
    resolver could not answer for repair.speaker_service_url's name now and nothing else is wrong
    (try again later), 78 configuration (including no state file, a state file another user owns, and a state
    directory this user may not reach: run it as the user serve runs as, never through sudo).
    """
    cli_ctx = get_cli_context(ctx)
    state = StateFileCheck(cli_ctx, command="accept")
    settings = settings_or_exit(ctx, cli_ctx, command="accept", as_json=as_json, checks=(service_url_problems, state))
    store = state.opened()
    if not as_json:
        # A configured path, so a terminal sees it stripped of control characters.
        safe_console.echo(safe_console.strip_control_characters(f"state file: {store.path}"))
    try:
        outcome = _run(cli_ctx, settings, store=store, dry_run=dry_run)
    except Exit:
        # click's Exit subclasses RuntimeError, so the handler below would swallow a ctx.exit()
        # from anything this calls and re-report it as a crash.
        raise
    except Exception as exc:
        # A refused accept read nothing either, and says so.
        refuse_state(
            ctx,
            exc,
            command="accept",
            unchanged="nothing was read or changed",
            as_json=as_json,
            show_traceback=cli_ctx.traceback,
            log=logger,
        )
    ending = settings.alerts.account_ending_chars
    rendered = (
        render_accept_json(outcome, account_ending_chars=ending)
        if as_json
        else render_accept_text(outcome, account_ending_chars=ending)
    )
    safe_console.echo(rendered)
    ctx.exit(ExitCode.SUCCESS if succeeded(outcome) else CheckVerdict.UNKNOWN)


def _run(cli_ctx: CLIContext, settings: WatchdogSettings, *, store: StateStore, dry_run: bool) -> AcceptOutcome:
    with (
        lib_log_rich.runtime.bind(job_id="cli-accept", extra={"command": "accept"}),
        SignalStop() as stop,
        stopped_by_signals(stop),
    ):
        request = AcceptRequest(dry_run=dry_run, on_wait=say_waiting, stopping=stop.is_set)
        outcome = cli_ctx.services.run_accept(settings, store=store, request=request)
        acceptance = outcome.acceptance
        logger.info(
            "accept finished",
            extra={
                "accepted": len(acceptance.accepted),
                "retired": len(acceptance.retired),
                "cleared": len(acceptance.cleared),
                "saved": outcome.saved,
            },
        )
    return outcome
