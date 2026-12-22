"""The check command: one read-only pass over the site."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.application.check import run_check

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..refusal import refuse_crash
from ..render_check import render_json, render_table
from ..typed_click import option
from ..watchdog_settings import settings_or_exit

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.check import CheckResult

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_check"]


@click.command("check", context_settings=CLICK_CONTEXT_SETTINGS)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the table.")
@option("--stations/--no-stations", default=False, help="Also probe every preset's stream (slow; serve does it daily).")
@click.pass_context
def cli_check(ctx: click.Context, as_json: bool, stations: bool) -> None:
    """Read the service and every speaker once, report what is wrong, never write anything.

    Exit codes: 0 fine, 1 findings, 2 could not tell (the service did not answer or lists no
    speakers, or the check itself failed), 75 the resolver could not answer for
    repair.speaker_service_url's name now and nothing it checks before it runs is wrong; it did
    not run (try again later), 78
    configuration.
    """
    cli_ctx = get_cli_context(ctx)
    settings = settings_or_exit(ctx, cli_ctx, command="check", as_json=as_json)
    try:
        result = _run(cli_ctx, settings, stations=stations)
    except Exit:
        # click's Exit subclasses RuntimeError, so the handler below would swallow a ctx.exit()
        # from anything this calls and re-report it as a crash.
        raise
    except Exception as exc:
        # C1 decision 6: a failure of the check itself is "could not tell" (2), never borrowing
        # 1, which means findings; a crashed watchdog must not read as a speaker problem.
        refuse_crash(ctx, exc, command="check", as_json=as_json, show_traceback=cli_ctx.traceback)
    safe_console.echo(render_json(result, stations_probed=stations) if as_json else render_table(result))
    ctx.exit(int(result.verdict))


def _run(cli_ctx: CLIContext, settings: WatchdogSettings, *, stations: bool) -> CheckResult:
    with lib_log_rich.runtime.bind(job_id="cli-check", extra={"command": "check"}):
        with cli_ctx.services.open_site(settings) as access:
            result = run_check(
                access,
                max_parallel=settings.timeouts.max_parallel,
                probe_stations=stations,
                clock_tolerance_s=settings.clock_tolerance_s,
            )
        logger.info("check finished", extra={"verdict": int(result.verdict), "findings": len(result.findings)})
    return result
