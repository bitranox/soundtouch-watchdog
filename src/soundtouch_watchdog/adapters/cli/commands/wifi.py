"""The wifi commands: ``wifi report`` prints the Wi-Fi report of any stored days."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import lib_log_rich.runtime
import rich_click as click

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    WifiStoreError,
)
from soundtouch_watchdog.domain.text import exception_text
from soundtouch_watchdog.domain.wifi_report import day_windows
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines
from soundtouch_watchdog.domain.wifi_report_window import (
    REPORT_DAYS_MAX,
    SinceRefusedError,
    windows_since,
    yesterday,
)

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..refusal import refuse, refuse_crash
from ..state_file import StateFileCheck
from ..typed_click import option
from ..watchdog_settings import SettingsChecks, settings_or_exit
from ..wifi_report_json import wifi_report_json

if TYPE_CHECKING:
    from collections.abc import Sequence

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.domain.wifi_report import DayWindow, WifiReport

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_wifi"]

_COMMAND = "wifi report"
_ONE_START = "give --since or --days, not both"
_STORE_REFUSALS = (DatabaseMissingError, DatabaseNewerError, DatabaseOlderError, SqliteTooOldError, WifiStoreError)


@click.group("wifi", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_wifi() -> None:
    """Look at the Wi-Fi samples serve stores while [watchdog.wifi] enabled is on."""


@cli_wifi.command("report", context_settings=CLICK_CONTEXT_SETTINGS)
@option("--since", "since", default=None, metavar="DATE", help="Start here: an ISO date, or a date and time.")
@option(
    "--days",
    "days",
    type=click.IntRange(1, REPORT_DAYS_MAX),
    default=None,
    help="Cover this many complete days (default: report_days of the settings).",
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the text.")
@click.pass_context
def cli_wifi_report(ctx: click.Context, since: str | None, days: int | None, as_json: bool) -> None:
    """Print the Wi-Fi report serve mails every day, for the days you name.

    It covers complete local days (alerts.timezone) and ends at today's midnight: the last
    report_days days, the last --days days, or everything from --since on. A time in --since cuts
    the first day at the full hour. Days older than retention_days are deleted and show as days
    without samples. It reads the samples and changes nothing; names of access points come from
    the settings and the network, as in the mail. Run it as the user serve runs as.

    Exit codes: 0 printed, with samples, 1 no sample in these days, 2 could not tell (no database
    yet, one it cannot read or a newer release wrote, a --since that gives no days, or the command
    itself failed), 75 the resolver could not answer for repair.speaker_service_url's name now (try
    again later), 78 configuration (including no state file, or one another user owns).
    """
    cli_ctx = get_cli_context(ctx)
    checks = SettingsChecks(refused=(StateFileCheck(cli_ctx, command=_COMMAND),))
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=checks)
    try:
        windows = _windows(settings, since=since, days=days, now=cli_ctx.services.now())
    except SinceRefusedError as exc:
        refuse(
            ctx,
            f"--since: {exception_text(exc)}",
            kind="usage",
            code=CheckVerdict.UNKNOWN,
            as_json=as_json,
            command=_COMMAND,
        )
    report = _report_or_exit(ctx, cli_ctx, settings, windows, as_json=as_json)
    safe_console.echo(terminal_json(_envelope(report)) if as_json else _text(report))
    ctx.exit(ExitCode.SUCCESS if report.speakers else CheckVerdict.FINDINGS)


def _windows(settings: WatchdogSettings, *, since: str | None, days: int | None, now: int) -> Sequence[DayWindow]:
    tz = settings.alerts.zone()
    if since is None:
        return day_windows(yesterday(now, tz=tz), days=days or settings.wifi.report_days, tz=tz)
    if days is not None:
        raise SinceRefusedError(_ONE_START)
    return windows_since(since, now=now, tz=tz)


def _report_or_exit(
    ctx: click.Context, cli_ctx: CLIContext, settings: WatchdogSettings, windows: Sequence[DayWindow], *, as_json: bool
) -> WifiReport:
    try:
        with lib_log_rich.runtime.bind(job_id="cli-wifi-report", extra={"command": _COMMAND}):
            return cli_ctx.services.build_wifi_report(settings, windows=windows)
    except _STORE_REFUSALS as exc:
        logger.error("%s refused", _COMMAND, extra={"error": exception_text(exc)})
        refuse(ctx, exception_text(exc), kind="store", code=CheckVerdict.UNKNOWN, as_json=as_json, command=_COMMAND)
    except Exception as exc:
        refuse_crash(ctx, exc, command=_COMMAND, as_json=as_json, show_traceback=cli_ctx.traceback)


def _text(report: WifiReport) -> str:
    # Per line: the stripper takes the line breaks too.
    return "\n".join(safe_console.strip_control_characters(line) for line in wifi_report_lines(report))


def _envelope(report: WifiReport) -> dict[str, Any]:
    return {"ok": bool(report.speakers), "command": _COMMAND, "data": wifi_report_json(report), "skipped": []}
