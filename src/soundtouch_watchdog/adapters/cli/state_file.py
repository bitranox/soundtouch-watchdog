"""What a command that writes the state file shares: the check that it may use the file, the lock-wait line,
the log and signal scope its run takes (serve's loop included), and what a refused run exits with and says."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, NoReturn

import lib_log_rich.runtime
from click.exceptions import Exit

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.domain.errors import (
    StateFileCorruptError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
    StateLockBusyError,
    StateLockWaitStoppedError,
)
from soundtouch_watchdog.domain.text import describe_exception, exception_text

from ..signals import SignalStop, stopped_by_signals
from . import safe_console
from .context import get_cli_context
from .exit_codes import ExitCode
from .refusal import ERROR_KIND_INTERNAL, refuse, refuse_crash
from .watchdog_settings import ERROR_KIND_CONFIG

if TYPE_CHECKING:
    import logging
    from collections.abc import Callable, Generator
    from pathlib import Path

    import rich_click as click

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import StateStore

    from .context import CLIContext

__all__ = [
    "CONFIG_REFUSALS",
    "ErrorKind",
    "StateCommand",
    "StateFileCheck",
    "StateRefusal",
    "logged_and_stoppable",
    "refuse_state",
    "run_or_refuse_state",
    "say_waiting",
    "state_error_refusal",
]

#: The state refusals that are a configuration to fix (run as serve's user, or point at serve's
#: state directory): exit 78, the same whether found before the run or under the state lock.
CONFIG_REFUSALS = (StateFileMissingError, StateFileForeignOwnerError, StateFileUnreadableError)


class ErrorKind(StrEnum):
    """The ``error.kind`` of a refused run of a command that writes the state file; the value is the envelope's word.

    ``CONFIG``: a configuration to fix (exit 78). ``STATE``: a state file that is there but cannot
    be read. ``LOCK``: a state lock that was not taken (held past the bound, or stopped).
    ``INTERNAL``: a failure of the command itself, reported as a crash.
    """

    CONFIG = ERROR_KIND_CONFIG
    STATE = "state"
    LOCK = "lock"
    INTERNAL = ERROR_KIND_INTERNAL


class StateFileCheck:
    """A command's own settings check: a state file it could never use (missing, another user's, out of reach).

    Looked at without the lock, touching nothing, and judged with the settings, so it is named
    beside a name lookup that could not be answered rather than hidden behind a 75. The store it
    opened is the one the run uses (one store per run), which checks again under the lock.

    Args:
        cli_ctx: The command's context, whose services open the store.
        command: The command's name, for the error when the check never ran.
    """

    def __init__(self, cli_ctx: CLIContext, *, command: str) -> None:
        self._cli_ctx = cli_ctx
        self._command = command
        self._store: StateStore | None = None

    def __call__(self, settings: WatchdogSettings) -> tuple[str, ...]:
        """One line naming the refusal, or none."""
        self._store = self._cli_ctx.services.open_state_store(settings, create=False)
        try:
            self._store.check_path()
        except CONFIG_REFUSALS as exc:
            return (exception_text(exc),)
        return ()

    def opened(self) -> StateStore:
        """The store the check opened.

        Raises:
            RuntimeError: The check never ran, so the settings were never checked for this run.
        """
        if self._store is None:
            raise RuntimeError(f"{self._command}'s state check never ran")
        return self._store


def say_waiting(lock_path: Path) -> None:
    """Tell the caller on stderr, once, that the command waits for the state lock another process holds.

    Every writer of the state file takes the lock (a serve pass, ``accept``, ``repair``,
    ``repair-reset``, ``release-speaker``), and the lock file does not say which one holds it.
    """
    said = (
        f"waiting for the state lock {lock_path}: another process holds it (a serve pass or another watchdog command)"
    )
    safe_console.echo(safe_console.strip_control_characters(said), err=True)


@contextmanager
def logged_and_stoppable(command: str) -> Generator[SignalStop]:
    """Bind the command's log context and let SIGTERM and SIGINT stop it, for the block.

    Every log line inside carries ``job_id`` ``cli-<command>`` and ``command``; the stop it yields
    is what the run polls (its ``stopping``), and the previous signal handlers are back after the
    block, however it ends.

    Args:
        command: The command's name, as the log context names it.

    Yields:
        The stop signal the handlers set.
    """
    with (
        lib_log_rich.runtime.bind(job_id=f"cli-{command}", extra={"command": command}),
        SignalStop() as stop,
        stopped_by_signals(stop),
    ):
        yield stop


@dataclass(frozen=True, slots=True)
class StateRefusal:
    """Why a run that writes the state file changed nothing: its exit code, envelope kind and message.

    Attributes:
        code: The exit code: 78 for a configuration to fix, else 2 (could not tell).
        kind: The envelope's ``error.kind``; :attr:`ErrorKind.INTERNAL` for a failure of the command itself.
        message: The sentence printed on stderr and carried by the envelope.
    """

    code: int
    kind: ErrorKind
    message: str


def state_error_refusal(exc: Exception, *, unchanged: str) -> StateRefusal:
    """What a run of a command that writes the state file exits with and says, refused by ``exc``.

    A missing state file, one another user owns, or one this user may not reach is a configuration
    to fix (run as serve's user, or point at serve's state directory); everything else that stopped
    the run is "could not tell".

    Args:
        exc: What stopped the run.
        unchanged: What the lock refusals add after "; ": what the command left as it was.

    Returns:
        The refusal.

    Examples:
        >>> state_error_refusal(RuntimeError("boom"), unchanged="nothing was changed").kind.value
        'internal'
    """
    if isinstance(exc, CONFIG_REFUSALS):
        return StateRefusal(ExitCode.CONFIG_ERROR, ErrorKind.CONFIG, exception_text(exc))
    if isinstance(exc, StateFileCorruptError):
        return StateRefusal(CheckVerdict.UNKNOWN, ErrorKind.STATE, exception_text(exc))
    if isinstance(exc, StateLockBusyError):
        held = f"the state lock {exc.lock_path} stayed held for {exc.timeout_s:g} s"
        return StateRefusal(CheckVerdict.UNKNOWN, ErrorKind.LOCK, f"{held}; {unchanged}")
    if isinstance(exc, StateLockWaitStoppedError):
        stopped = f"stopped while waiting for the state lock {exc.lock_path}"
        return StateRefusal(CheckVerdict.UNKNOWN, ErrorKind.LOCK, f"{stopped}; {unchanged}")
    return StateRefusal(CheckVerdict.UNKNOWN, ErrorKind.INTERNAL, describe_exception(exc))


@dataclass(frozen=True, slots=True, kw_only=True)
class StateCommand:
    """A command that writes the state file, as :func:`refuse_state` reports its refusal.

    Attributes:
        name: The command's name, for the log line and the envelope.
        unchanged: What the lock refusals add after "; ": what the command left as it was.
        as_json: Also print the ok:false envelope on stdout.
        show_traceback: Print a crash's traceback on stderr.
        log: The command's own logger, which writes the refusal's log line.
    """

    name: str
    unchanged: str
    as_json: bool
    show_traceback: bool
    log: logging.Logger


def refuse_state(ctx: click.Context, exc: Exception, *, command: StateCommand) -> NoReturn:
    """Say why a command that writes the state file changed nothing, on stderr (and as an ok:false envelope), and exit.

    A failure of the command itself is a crash (:func:`~.refusal.refuse_crash`, exit 2); every
    other refusal is logged as ``<command> refused`` and reported with its own kind and exit code.

    Args:
        ctx: The command's click context.
        exc: What stopped the run.
        command: The refused command: its name, what it left unchanged, and how it reports.

    Raises:
        click.exceptions.Exit: Always; it carries the refusal's exit code.
    """
    refusal = state_error_refusal(exc, unchanged=command.unchanged)
    name, as_json = command.name, command.as_json
    if refusal.kind is ErrorKind.INTERNAL:
        refuse_crash(ctx, exc, command=name, as_json=as_json, show_traceback=command.show_traceback)
    command.log.error("%s refused", name, extra={"error": refusal.message})
    refuse(ctx, refusal.message, kind=refusal.kind.value, code=refusal.code, as_json=as_json, command=name)


def run_or_refuse_state[T](
    ctx: click.Context, run: Callable[[], T], *, command: str, as_json: bool, log: logging.Logger
) -> T:
    """Run a command's work under the state lock and return its outcome, or refuse it as :func:`refuse_state` does.

    The shared body of the commands that change the state file and leave it as it was when they
    are refused (``repair``, ``repair-reset``, ``release-speaker``): a refused run adds "nothing
    was changed" to a lock refusal. A ``ctx.exit()`` from inside ``run`` (the pass deadline's 70)
    passes through as it is.

    Args:
        ctx: The command's click context.
        run: The command's work; what it returns is the outcome the command prints.
        command: The command's name, for the log line and the envelope.
        as_json: Also print the ok:false envelope on stdout when refused.
        log: The command's own logger, which writes the refusal's log line.

    Returns:
        What ``run`` returned.

    Raises:
        click.exceptions.Exit: When ``run`` exits, or when it is refused (with the refusal's exit code).
    """
    try:
        return run()
    except Exit:
        # click's Exit subclasses RuntimeError, so the handler below would swallow a ctx.exit()
        # from anything run calls and re-report it as a crash.
        raise
    except Exception as exc:
        refused = StateCommand(
            name=command,
            unchanged="nothing was changed",
            as_json=as_json,
            show_traceback=get_cli_context(ctx).traceback,
            log=log,
        )
        refuse_state(ctx, exc, command=refused)
