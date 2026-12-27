"""The mail-preview command: every kind of message as an HTML page to look at, or the worst case as a real mail."""

from __future__ import annotations

import dataclasses
import logging
import socket
import traceback
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.adapters.notifiers.email import html_renderer
from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.application.delivery import send_in_language
from soundtouch_watchdog.application.mail_preview import PreviewContext, sample_messages, worst_case
from soundtouch_watchdog.domain.spoken import Language
from soundtouch_watchdog.domain.spoken_message import spoken_document

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..language_now import language_now
from ..notifier_config import configured_notifiers_or_exit, notifiers_or_problems
from ..refusal import ERROR_KIND_INTERNAL, refuse
from ..typed_click import option
from ..watchdog_settings import SettingsChecks, settings_or_exit

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import Notifier
    from soundtouch_watchdog.domain.digest import Message
    from soundtouch_watchdog.domain.notify import SendOutcome
    from soundtouch_watchdog.domain.spoken import Words

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_mail_preview"]

_COMMAND = "mail-preview"
_EMAIL = "email"
#: Starts the subject of the mail --send sends, the way test-alert labels its own: every configured
#: recipient gets it, and none should take it for a real alert storm. Only the subject is marked; the
#: page is the real one, because the page is what the owner checks.
_PREVIEW_LABEL = "[PREVIEW] "
_ONE_OF = "give exactly one of --out DIR (write the pages) and --send (mail the worst case)"
_NO_EMAIL = "--send: no email notifier is configured (set [email] smtp_hosts, from_address and recipients)"


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@option("--out", "out", type=click.Path(path_type=Path), default=None, help="Write the pages here.")
@option("--send", "send", is_flag=True, default=False, help="Mail the worst case through the email notifier.")
@option(
    "--language",
    "language",
    type=click.Choice([language.value for language in Language]),
    default=None,
    help="Write or mail them in this language instead of the one that is set.",
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_mail_preview(ctx: click.Context, out: Path | None, send: bool, language: str | None, as_json: bool) -> None:
    """Write one HTML page per kind of message from sample data, or mail the worst case to the configured recipients.

    The samples are composed by the same code serve uses, from made-up speakers and faults: alerts,
    recoveries, the first-pass summary, the start, failing-passes and passes-complete-again notes, a
    corrupt state file, clock repairs, preset repairs, a dry-run repair, the site-wide unreachable alert, the note of
    messages the hourly limit held back, the test message, the Wi-Fi report (a usual week, the worst
    one, and riding on alerts), and a worst case holding all of them but the site-wide alert on eight
    speakers. With --out each becomes <name>.html in that directory
    (created if missing), to open in a browser. With --send the worst case goes to the configured
    email recipients instead, to open in a real mail app; its subject starts with "[PREVIEW] ".
    Both are in the language --language names, else in the one of [watchdog.messages] language or the
    one that was changed to while serve ran; a user who cannot read those changes gets the configured
    one and a line on stderr. The state file is neither read nor written.

    Exit codes: 0 the pages were written or the mail was taken, 1 the email notifier failed to
    send, 2 the pages could not be written, the options were wrong (neither or both of --out and
    --send) or the command itself failed, 75 the resolver could not answer for
    repair.speaker_service_url's name now and nothing it checks before it runs is wrong; it
    wrote and sent nothing (try again later), 78
    configuration: an invalid configuration, or with --send no email notifier.
    """
    if (out is None) == (not send):
        refuse(ctx, _ONE_OF, kind="usage", code=CheckVerdict.UNKNOWN, as_json=as_json, command=_COMMAND)
    cli_ctx = get_cli_context(ctx)
    # It never reads the speakers' service, so an unset service_url is no problem of its own.
    checks = SettingsChecks(refused=(partial(_send_problems, cli_ctx, send=send),))
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=checks)
    try:
        with lib_log_rich.runtime.bind(job_id="cli-mail-preview", extra={"command": _COMMAND}):
            words = words_of(language_now(cli_ctx, settings) if language is None else Language(language))
            preview = _context(cli_ctx, settings)
            files: list[str] = []
            sent: SendOutcome | None = None
            if out is not None:
                files = _write_pages(ctx, preview, words, out=out, as_json=as_json)
            else:
                configured = configured_notifiers_or_exit(ctx, cli_ctx, settings, command=_COMMAND, as_json=as_json)
                sent = _send_worst_case(preview, words, _email(configured))
    except Exit:
        raise
    except Exception as exc:
        # Pages that cannot be written and a send that fails are outcomes; only the command itself lands here.
        _crashed(ctx, exc, as_json=as_json, show_traceback=cli_ctx.traceback)
    safe_console.echo(_render_json(files=files, sent=sent) if as_json else _render_text(files=files, sent=sent))
    ctx.exit(ExitCode.SUCCESS if sent is None or sent.ok else CheckVerdict.FINDINGS)


def _send_problems(cli_ctx: CLIContext, settings: WatchdogSettings, *, send: bool) -> tuple[str, ...]:
    """mail-preview's own settings check: with --send, an email notifier to send through."""
    if not send:
        return ()
    configured, problems = notifiers_or_problems(cli_ctx, settings)
    if problems:
        return problems
    return () if any(notifier.name == _EMAIL for notifier in configured) else (_NO_EMAIL,)


def _context(cli_ctx: CLIContext, settings: WatchdogSettings) -> PreviewContext:
    return PreviewContext(
        site=settings.alerts.site_name(),
        host=socket.gethostname(),
        now=cli_ctx.services.now(),
        tz=settings.alerts.zone(),
        account_ending_chars=settings.alerts.account_ending_chars,
    )


def _email(configured: tuple[Notifier, ...]) -> Notifier:
    # _send_problems refused the run when no email notifier is configured.
    [email] = [notifier for notifier in configured if notifier.name == _EMAIL]
    return email


def _write_pages(ctx: click.Context, preview: PreviewContext, words: Words, *, out: Path, as_json: bool) -> list[str]:
    render = html_renderer(host=preview.host)
    written: list[str] = []
    try:
        out.mkdir(parents=True, exist_ok=True)
        for sample in sample_messages(preview):
            # A sample without a document raises SampleWithoutDocumentError: a crash, never a page left out.
            path = out / f"{sample.name}.html"
            path.write_text(render(spoken_document(sample.document, words)), encoding="utf-8")
            written.append(str(path))
    except OSError as exc:
        problem = f"--out: could not write the pages to {out}: {exc.strerror or type(exc).__name__}"
        refuse(ctx, problem, kind="io", code=CheckVerdict.UNKNOWN, as_json=as_json, command=_COMMAND)
    return written


def _send_worst_case(preview: PreviewContext, words: Words, email: Notifier) -> SendOutcome:
    def send(message: Message) -> SendOutcome:
        return email.send(dataclasses.replace(message, subject=_PREVIEW_LABEL + message.subject))

    return send_in_language(send, worst_case(preview), words, notifier=email.name)


def _crashed(ctx: click.Context, exc: Exception, *, as_json: bool, show_traceback: bool) -> NoReturn:
    # test-alert's guard, for the same reason: the exception may come from the email notifier and
    # its text may quote a secret, so only its type is said and logged, and --traceback shows the
    # frames that led to it, never the text. The shared refuse_crash names the text, so it is not used.
    name = type(exc).__name__
    logger.error("mail-preview failed", extra={"error": name})
    if show_traceback:
        frames = "".join(traceback.format_tb(exc.__traceback__))
        safe_console.echo(f"Traceback (most recent call last):\n{frames}{name}", err=True)
    refuse(ctx, name, kind=ERROR_KIND_INTERNAL, code=CheckVerdict.UNKNOWN, as_json=as_json, command=_COMMAND)


def _render_text(*, files: list[str], sent: SendOutcome | None) -> str:
    if sent is None:
        return "\n".join(files)
    line = "sent" if sent.ok else f"failed: {sent.reason}"
    return safe_console.strip_control_characters(f"{_EMAIL} {line}")


def _render_json(*, files: list[str], sent: SendOutcome | None) -> str:
    outcome = None if sent is None else {"ok": sent.ok, "reason": sent.reason}
    envelope: dict[str, Any] = {
        "ok": sent is None or sent.ok,
        "command": _COMMAND,
        "data": {"files": files, "sent": outcome},
        "skipped": [],
    }
    return terminal_json(envelope)
