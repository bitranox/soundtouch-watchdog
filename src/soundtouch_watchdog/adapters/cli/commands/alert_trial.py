"""The test-alert command: prove that each configured notifier reaches the owner."""

from __future__ import annotations

import logging
import socket
import traceback
from functools import partial
from typing import TYPE_CHECKING, Any, NoReturn

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.adapters.languages import words_or_english
from soundtouch_watchdog.application.alert_trial import AlertTrial, run_alert_trial
from soundtouch_watchdog.application.check import CheckVerdict

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..language_now import language_now
from ..notifier_config import NO_NOTIFIER, configured_notifiers_or_exit, notifiers_or_problems
from ..refusal import refuse
from ..typed_click import option
from ..watchdog_settings import ERROR_KIND_INTERNAL, SettingsChecks, settings_or_exit

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.alert_trial import AlertTrialOutcome
    from soundtouch_watchdog.application.ports import Notifier
    from soundtouch_watchdog.domain.notify import SendOutcome

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_test_alert"]

_COMMAND = "test-alert"
_NO_HEARTBEAT = "--heartbeat: no heartbeat is configured (watchdog.heartbeat.secret_url is empty)"
_LABEL_WIDTH = 10


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@option("--notifier", "notifier", default=None, help="Send through this notifier only (email or ntfy).")
@option("--heartbeat", "heartbeat", is_flag=True, default=False, help="Also ping the dead-man heartbeat URL once.")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_test_alert(ctx: click.Context, notifier: str | None, heartbeat: bool, as_json: bool) -> None:
    """Send one clearly labelled test message through each configured notifier, and say what each did.

    Each notifier gets its own message (site, host, time, notifier), and every one is tried even
    after one failed. It is in the language of [watchdog.messages] language, or in the one that was
    changed to while serve ran; a user who cannot read those changes gets the configured one and a
    line on stderr. The state file is neither read nor written, so it runs as any user; notifier
    health is learnt by serve alone. A failure's reason names no token, password or URL.

    Exit codes: 0 every notifier tried (and the heartbeat, with --heartbeat) took it, 1 any
    failed, 2 the command itself failed, 75 the resolver could not answer for
    repair.speaker_service_url's name now and nothing it checks before it sends is wrong; it
    sent nothing (try again later), 78
    configuration (no notifier, an unknown --notifier, --heartbeat with no heartbeat URL, or an
    invalid configuration).
    """
    cli_ctx = get_cli_context(ctx)
    # It never reads the site, so an unset service_url is no problem of its own.
    checks = SettingsChecks(refused=(partial(_trial_problems, cli_ctx, name=notifier, heartbeat=heartbeat),))
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=checks)
    # Cannot refuse now: _trial_problems parsed the same [email] section and found the notifier.
    configured = configured_notifiers_or_exit(ctx, cli_ctx, settings, command=_COMMAND, as_json=as_json)
    notifiers = configured if notifier is None else _chosen(configured, notifier)
    pinged = cli_ctx.services.make_heartbeat(settings.heartbeat) if heartbeat else None
    trial = AlertTrial(site=settings.alerts.site_name(), host=socket.gethostname(), tz=settings.alerts.zone())
    try:
        with lib_log_rich.runtime.bind(job_id="cli-test-alert", extra={"command": _COMMAND}):
            outcome = run_alert_trial(
                notifiers,
                trial=trial,
                now=cli_ctx.services.now,
                heartbeat=pinged,
                words=words_or_english(language_now(cli_ctx, settings)),
            )
    except Exit:
        raise
    except Exception as exc:
        # Notifier and heartbeat failures are outcomes; only the command itself can land here.
        _crashed(ctx, exc, as_json=as_json, show_traceback=cli_ctx.traceback)
    safe_console.echo(_render_json(outcome) if as_json else _render_text(outcome))
    ctx.exit(ExitCode.SUCCESS if outcome.all_delivered else CheckVerdict.FINDINGS)


def _trial_problems(
    cli_ctx: CLIContext, settings: WatchdogSettings, *, name: str | None, heartbeat: bool
) -> tuple[str, ...]:
    """test-alert's own settings check: no notifier to send through, or none by that name, or no heartbeat URL.

    Each is refused with 78, and judged with the settings, so it is named beside a name lookup
    that could not be answered rather than hidden behind a 75.
    """
    configured, problems = notifiers_or_problems(cli_ctx, settings)
    found = list(problems)
    if not problems and not configured:
        found.append(NO_NOTIFIER)
    elif configured and name is not None and not _chosen(configured, name):
        names = ", ".join(notifier.name for notifier in configured)
        found.append(f"--notifier: no {name!r} notifier is configured (configured: {names})")
    if heartbeat and not settings.heartbeat.enabled:
        found.append(_NO_HEARTBEAT)
    return tuple(found)


def _chosen(configured: tuple[Notifier, ...], name: str) -> tuple[Notifier, ...]:
    return tuple(notifier for notifier in configured if notifier.name == name)


def _crashed(ctx: click.Context, exc: Exception, *, as_json: bool, show_traceback: bool) -> NoReturn:
    # The exception's text may quote a secret (a heartbeat URL, a token): only its type is said and
    # logged, and --traceback shows the frames that led to it, never the text.
    name = type(exc).__name__
    logger.error("test-alert failed", extra={"error": name})
    if show_traceback:
        frames = "".join(traceback.format_tb(exc.__traceback__))
        safe_console.echo(f"Traceback (most recent call last):\n{frames}{name}", err=True)
    refuse(ctx, name, kind=ERROR_KIND_INTERNAL, code=CheckVerdict.UNKNOWN, as_json=as_json, command=_COMMAND)


def _render_text(outcome: AlertTrialOutcome) -> str:
    lines = [_line(name, sent) for name, sent in outcome.outcomes.items()]
    if outcome.heartbeat is not None:
        lines.append(_line("heartbeat", outcome.heartbeat))
    failed = sum(not sent.ok for sent in outcome.outcomes.values())
    lines.append(f"{len(outcome.outcomes) - failed} of {len(outcome.outcomes)} notifier(s) took the test message")
    return "\n".join(lines)


def _line(name: str, sent: SendOutcome) -> str:
    what = "sent" if sent.ok else f"failed: {sent.reason}"
    return safe_console.strip_control_characters(f"{name:<{_LABEL_WIDTH}} {what}")


def _render_json(outcome: AlertTrialOutcome) -> str:
    heartbeat = outcome.heartbeat
    data: dict[str, Any] = {
        "notifiers": [_outcome_json(sent, name=name) for name, sent in outcome.outcomes.items()],
        "heartbeat": None if heartbeat is None else _outcome_json(heartbeat),
    }
    envelope: dict[str, Any] = {"ok": outcome.all_delivered, "command": _COMMAND, "data": data, "skipped": []}
    return terminal_json(envelope)


def _outcome_json(sent: SendOutcome, *, name: str | None = None) -> dict[str, Any]:
    named: dict[str, Any] = {} if name is None else {"name": name}
    return {**named, "ok": sent.ok, "reason": sent.reason}
