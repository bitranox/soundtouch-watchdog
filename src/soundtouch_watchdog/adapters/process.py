"""Run one command argv-only, never by a shell, bounded in time, and say what it did.

The one place the watchdog starts a process: ``install-service`` runs ``systemctl`` and
``systemd-run`` through it, and the clock repair ``ip route`` and ``ssh``. It also writes the
command line a person is told to paste (:func:`pasteable_command`), in POSIX shell quoting.

A command always runs in this process's environment (:func:`child_environment`): a caller names
only the variables it sets or replaces and the name prefixes it drops, never a whole environment.
ssh needs ``HOME`` and ``PATH``; a caller handing over an environment built from scratch would
lose them silently, so no caller can hand one over.
"""

from __future__ import annotations

import os
import shlex

# One command runner (run_command) needs it: systemctl, systemd-run, ip and ssh are commands, run argv-only.
import subprocess  # nosec B404
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from soundtouch_watchdog.application.install_ports import CommandResult

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "NOT_FOUND",
    "NO_ENV_OVERRIDES",
    "TIMED_OUT",
    "TimedCommandRunner",
    "child_environment",
    "pasteable_command",
    "run_command",
]

#: The exit code reported for a command that could not be started (as a shell reports it).
NOT_FOUND = 127
#: The exit code reported for a command that ran past its ``timeout_s`` (as timeout(1)).
TIMED_OUT = 124
#: The ``env_overrides`` of a command that runs in this process's environment unchanged.
NO_ENV_OVERRIDES: Mapping[str, str] = MappingProxyType({})


class TimedCommandRunner(Protocol):
    """Runs one command within ``timeout_s``: :func:`run_command`, or a test's recorder."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = ...,
        drop_env_prefixes: Sequence[str] = ...,
        timeout_s: float,
    ) -> CommandResult: ...


def child_environment(
    *, env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES, drop_env_prefixes: Sequence[str] = ()
) -> dict[str, str]:
    """The environment a command runs in: this process's, less the dropped names, plus the overrides.

    Args:
        env_overrides: Variables to set, or to replace where this process has them.
        drop_env_prefixes: Every variable whose name starts with one of these is left out (the
            match is case-sensitive, as POSIX names are).
            An override is applied after the drop, so it is set even when its name matches.

    Returns:
        A fresh mapping; this process's environment is not changed.

    Examples:
        >>> child_environment(env_overrides={"LC_ALL": "C"})["LC_ALL"]
        'C'
        >>> any(name.startswith("GIT_") for name in child_environment(drop_env_prefixes=("GIT_",)))
        False
    """
    dropped = tuple(drop_env_prefixes)
    kept = {name: value for name, value in os.environ.items() if not (dropped and name.startswith(dropped))}
    return {**kept, **env_overrides}


def pasteable_command(argv: Sequence[str]) -> str:
    """The command line that runs ``argv`` when a person pastes it into a POSIX shell.

    Each word is quoted only where it needs to be, by POSIX shell rules (``shlex.join``).

    Args:
        argv: The command and its arguments.

    Returns:
        The command line, one string.

    Examples:
        >>> pasteable_command(["ssh-keygen", "-R", "192.0.2.11"])
        'ssh-keygen -R 192.0.2.11'
    """
    return shlex.join(argv)


def run_command(
    argv: Sequence[str],
    *,
    env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
    drop_env_prefixes: Sequence[str] = (),
    cwd: str | None = None,
    timeout_s: float,
) -> CommandResult:
    """Run ``argv`` (no shell, nothing on stdin), bounded by ``timeout_s``, and say what it did.

    The command runs in this process's environment as :func:`child_environment` builds it from
    ``env_overrides`` and ``drop_env_prefixes``.

    Args:
        argv: The command and its arguments.
        env_overrides: Variables to set or replace for the command, e.g. ``{"LC_ALL": "C"}``.
        drop_env_prefixes: Name prefixes of variables the command must not see, e.g. ``("GIT_",)``.
        cwd: The directory it runs in; ``None`` for this one.
        timeout_s: How long it may run; every caller names its own bound.

    Returns:
        Its exit code and output; 127 when it could not be started, 124 when it ran too long.
    """
    try:
        # Every word is a validated account name, a unit name, a fixed property, a path
        # install-service checked, or a validated host name or address of the clock repair; the
        # list goes to execve as it is, never through a shell.
        done = subprocess.run(  # noqa: S603  # nosec B603
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            env=child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes),
            cwd=cwd,
            timeout=timeout_s,
        )
    except FileNotFoundError:
        return CommandResult(returncode=NOT_FOUND, stderr=f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return CommandResult(returncode=TIMED_OUT, stderr=f"{argv[0]}: no answer within {timeout_s:g} s")
    return CommandResult(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)
