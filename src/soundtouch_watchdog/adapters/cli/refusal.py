"""End a command that cannot go on, the one way every command says so.

One ``Error:`` line per problem on stderr, its line breaks turned into spaces and stripped of
control characters (a problem may name a configured path, or quote text the watchdog did not
write), one ok:false envelope on stdout under ``--json`` (``{"ok": false, "command", "error":
{"kind", "message", "problems"}}``, the problems joined with ``"; "`` in ``message`` and listed one
by one, each with its own kind, in ``problems``), then the exit code. The envelope's shape is
decided here alone. A failure the root group meets before a ``--json`` command's options
are parsed (a malformed ``--set``, logging that cannot start) is handed to that command, which
reports it here too; what still gets no envelope is click's own usage error for a subcommand's
OWN options, which click reports before the command runs.
"""

from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING, NoReturn

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.domain.text import describe_exception

from . import safe_console
from .render_check import RefusalProblem, render_error_json

if TYPE_CHECKING:
    import rich_click as click

__all__ = ["ERROR_KIND_INTERNAL", "RefusalProblem", "error_line", "refuse", "refuse_crash"]

logger = logging.getLogger(__name__)

#: The ``error.kind`` of an envelope for an unexpected failure of the command itself.
ERROR_KIND_INTERNAL = "internal"


def error_line(problem: str) -> str:
    """``Error: <problem>`` as one terminal line: line breaks become spaces, control characters go.

    Examples:
        >>> error_line("first line\\nsecond line")
        'Error: first line second line'
    """
    return safe_console.strip_control_characters(f"Error: {' '.join(problem.splitlines())}")


def refuse(
    ctx: click.Context, *problems: str | RefusalProblem, kind: str, code: int, as_json: bool, command: str
) -> NoReturn:
    """Report ``problems`` and exit with ``code``.

    Exits through ``ctx.exit`` rather than a bare ``SystemExit``: under ``standalone_mode=False``
    rich_click's own ``main()`` returns the ``click.exceptions.Exit`` code as a value, while a bare
    ``SystemExit`` would reach ``adapters/cli/main.py``'s catch-all and print ``SystemExit: N``.

    Args:
        ctx: The command's click context.
        problems: One line each, as the owner reads them; a plain line is of the refusal's ``kind``.
        kind: The envelope's ``error.kind`` (``config``, ``internal``, ...).
        code: The exit code.
        as_json: Also print the ok:false envelope on stdout.
        command: The command name the envelope reports.

    Raises:
        click.exceptions.Exit: Always; it carries ``code``.
    """
    kinded = tuple(RefusalProblem(kind, problem) if isinstance(problem, str) else problem for problem in problems)
    for problem in kinded:
        # A problem may name a configured path; stderr is a terminal, so it gets no control characters.
        safe_console.echo(error_line(problem.message), err=True)
    if as_json:
        safe_console.echo(render_error_json(command=command, kind=kind, problems=kinded))
    ctx.exit(code)


def refuse_crash(ctx: click.Context, exc: Exception, *, command: str, as_json: bool, show_traceback: bool) -> NoReturn:
    """Report an unexpected failure of the command itself and exit 2, "could not tell" (C1 decision 6).

    The line names the exception's type and text; the traceback goes to stderr only under
    ``--traceback``; the failure is logged at ERROR.

    Args:
        ctx: The command's click context.
        exc: What the command raised.
        command: The command name the log line and the envelope report.
        as_json: Also print the ok:false envelope on stdout.
        show_traceback: Print the traceback on stderr.

    Raises:
        click.exceptions.Exit: Always; it carries exit code 2.
    """
    message = describe_exception(exc)
    logger.error("%s failed", command, extra={"command": command, "error": message})
    if show_traceback:
        safe_console.echo("".join(traceback.format_exception(exc)), err=True)
    refuse(ctx, message, kind=ERROR_KIND_INTERNAL, code=CheckVerdict.UNKNOWN, as_json=as_json, command=command)
