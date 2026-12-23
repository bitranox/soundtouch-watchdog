"""POSIX-conventional exit codes for CLI error paths.

Provides a single :class:`ExitCode` enum so every ``ctx.exit()`` call in a CLI
command carries a meaningful, grep-friendly integer instead of a bare ``1``.
Commands exit through click's ``Exit`` (what ``ctx.exit()`` raises), never a bare
``SystemExit``; ``adapters/cli/main.py`` turns it into the process exit code.

Signal codes (130, 141, 143) are informational constants only - the application
never exits with these values itself; ``lib_cli_exit_tools`` handles
signal-to-exit-code translation automatically.

Contents:
    * :class:`ExitCode` - IntEnum of all exit codes used by this application.
    * :func:`code_for_an_unhandled_exception` - the code for an exception no command handled.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Final

import lib_cli_exit_tools

from soundtouch_watchdog.application.pass_guard import EXIT_PAST_DEADLINE


class ExitCode(IntEnum):
    """POSIX-conventional exit codes for CLI error paths.

    Values follow sysexits.h and errno conventions where applicable:

    * 0-1: generic success / failure
    * 2-13: errno-derived codes (ENOENT, EACCES)
    * 22: EINVAL
    * 69: EX_UNAVAILABLE (sysexits.h)
    * 70: EX_SOFTWARE (sysexits.h): a pass (``serve``'s, or ``accept``'s while it holds the state
      lock) ran past its deadline. The deadline's timer thread ends the process with
      ``os._exit(70)`` after dumping every thread's traceback to stderr, since the thread that
      would exit cleanly is the hung one: no ``finally`` runs and no ``--json`` envelope is printed.
    * 75: EX_TEMPFAIL (sysexits.h): something the command needs is down for now and a later
      start may find it up, so a service manager restarting it is right: ``serve``'s start message
      reached no notifier (a watchdog that cannot alert must not run quietly; a mail relay or an
      ntfy server down, the network not up yet), or the resolver could not answer for
      ``watchdog.repair.speaker_service_url`` (no answer in time, or a temporary failure) and
      nothing the command checks before it runs is wrong (any other such problem beside it makes
      the exit 78, naming both). The command did not run, so a problem only its run finds (a
      service that does not answer, a corrupt state file) waits for the retry.
      Distinct from 1 (findings), 2 (could not tell), 70 (a pass past its deadline) and 78
      (configuration), and outside the signal range.
    * 77: EX_NOPERM (sysexits.h): refused by policy, such as an email attachment
      btx_lib_mail's security checks reject
    * 78: EX_CONFIG (sysexits.h)
    * 110: ETIMEDOUT
    * 128+N: signal N (informational only)

    Example:
        >>> ExitCode.SUCCESS
        <ExitCode.SUCCESS: 0>
        >>> int(ExitCode.SMTP_FAILURE)
        69
    """

    SUCCESS = 0
    GENERAL_ERROR = 1
    FILE_NOT_FOUND = 2
    PERMISSION_DENIED = 13
    INVALID_ARGUMENT = 22
    SMTP_FAILURE = 69
    PAST_DEADLINE = EXIT_PAST_DEADLINE
    TEMPORARY_FAILURE = 75
    ATTACHMENT_REFUSED = 77
    CONFIG_ERROR = 78
    TIMEOUT = 110
    SIGNAL_INT = 130
    BROKEN_PIPE = 141
    SIGNAL_TERM = 143


#: What a crash leaves: the commands' "could not run". Not an ``ExitCode`` member, because an IntEnum
#: would make a second name for 2 an alias that prints as ``FILE_NOT_FOUND``.
_COULD_NOT_RUN: Final = 2


def code_for_an_unhandled_exception(exc: BaseException) -> int:
    """Return the exit code for an exception that escaped every command.

    ``lib_cli_exit_tools`` falls back to 1 for an exception it has no code for, and 1 is this
    tool's answer "findings" or "no", so a caller reading only the code would take a crash for a result.
    The same holds where the 1 comes from the exception itself (``EPERM`` is errno 1).

    Args:
        exc: The exception that reached the last-resort handler.

    Returns:
        The code the library maps ``exc`` to, or 2 where that would be 1. A ``SystemExit`` keeps
        its code, because that code was stated on purpose.

    Examples:
        >>> code_for_an_unhandled_exception(RuntimeError("a defect"))
        2
        >>> code_for_an_unhandled_exception(KeyboardInterrupt())
        130
    """
    code = lib_cli_exit_tools.get_system_exit_code(exc)
    if code == ExitCode.GENERAL_ERROR and not isinstance(exc, SystemExit):
        return _COULD_NOT_RUN
    return code


__all__ = ["ExitCode", "code_for_an_unhandled_exception"]
