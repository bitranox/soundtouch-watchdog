"""Run one command argv-only, never by a shell, bounded in time, and say what it did.

The one place the watchdog starts a process: ``install-service`` runs ``systemctl`` and
``systemd-run`` through :func:`run_command`, and the clock repair ``ip route`` and ``ssh``
through :func:`run_bounded`, which also caps what a command may print. It also writes the
command line a person is told to paste (:func:`pasteable_command`), in POSIX shell quoting.

A command always runs in this process's environment (:func:`child_environment`): a caller names
only the variables it sets or replaces and the name prefixes it drops, never a whole environment.
ssh needs ``HOME`` and ``PATH``; a caller handing over an environment built from scratch would
lose them silently, so no caller can hand one over. The watchdog's own settings variables
(:data:`SETTINGS_ENV_PREFIX`: the SMTP password and the ntfy token among them) are dropped for
every command, besides the prefixes its caller names: no command it starts needs them, and a
wrapper named as ``[watchdog.ssh] binary`` would otherwise read them.
"""

from __future__ import annotations

import os
import selectors
import shlex

# Both runners (run_command, run_bounded) need it: systemctl, systemd-run, ip and ssh are commands, run argv-only.
import subprocess  # nosec B404
import time
from dataclasses import dataclass
from types import MappingProxyType
from typing import IO, TYPE_CHECKING, Protocol

from lib_layered_config import default_env_prefix

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.application.install_ports import CommandResult
from soundtouch_watchdog.domain.shell import RunEnd

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "NOT_FOUND",
    "NO_ENV_OVERRIDES",
    "OVER_CAP",
    "SETTINGS_ENV_PREFIX",
    "TIMED_OUT",
    "OutputCaps",
    "TimedCommandRunner",
    "child_environment",
    "pasteable_command",
    "run_bounded",
    "run_command",
]

#: The exit code reported for a command that could not be found (as a shell reports it).
NOT_FOUND = 127
#: The exit code reported for a command that ran past its ``timeout_s`` (as timeout(1)).
TIMED_OUT = 124
#: The exit code reported for a command :func:`run_bounded` stopped because it printed past a cap.
OVER_CAP = 125
#: The name prefix of the watchdog's own settings variables, as the configuration loader reads them.
SETTINGS_ENV_PREFIX = default_env_prefix(__init__conf__.LAYEREDCONF_SLUG)
#: The ``env_overrides`` of a command that sets no variable; :func:`child_environment` still drops some.
NO_ENV_OVERRIDES: Mapping[str, str] = MappingProxyType({})
# One read from a pipe: small against both caps, so a stream stops within one read of its cap.
_CHUNK = 4096


@dataclass(frozen=True, slots=True)
class OutputCaps:
    """The most bytes :func:`run_bounded` keeps of a command's output; one byte more stops the command.

    Attributes:
        stdout: The cap on stdout, far above what today's callers print: ntpd's answer and
            ``ip route show default`` are a few lines.
        stderr: The cap on stderr. ssh's warnings and the remote side's error are a few lines.
    """

    stdout: int = 64 * 1024
    stderr: int = 16 * 1024


class TimedCommandRunner(Protocol):
    """Runs one command within ``timeout_s``: :func:`run_bounded`, or a test's recorder."""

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

    The watchdog's own settings variables (:data:`SETTINGS_ENV_PREFIX`) are always dropped.

    Args:
        env_overrides: Variables to set, or to replace where this process has them.
        drop_env_prefixes: Every variable whose name starts with one of these is left out too (the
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
    dropped = (*drop_env_prefixes, SETTINGS_ENV_PREFIX)
    kept = {name: value for name, value in os.environ.items() if not name.startswith(dropped)}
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
        Its exit code, its output and how it ended: ``NOT_FOUND`` with 127 when it could not be
        found, ``TIMED_OUT`` with 124 when it ran too long, else ``EXITED`` with its own code.
    """
    try:
        # Every word is a validated account name, a unit name, a fixed property or a path
        # install-service checked; the list goes to execve as it is, never through a shell.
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
        return _not_found(argv)
    except subprocess.TimeoutExpired:
        return _timed_out(argv, timeout_s)
    return CommandResult(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)


def run_bounded(
    argv: Sequence[str],
    *,
    env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
    drop_env_prefixes: Sequence[str] = (),
    timeout_s: float,
    caps: OutputCaps = OutputCaps(),
) -> CommandResult:
    """Run ``argv`` as :func:`run_command` does, keeping at most ``caps`` bytes of each output stream.

    A command that prints past either cap is killed at once, so a speaker flooding its answer costs
    no more memory than the caps, and ``timeout_s`` bounds the whole run: a command that closes its
    output and keeps running is killed at the bound too.

    Args:
        argv: The command and its arguments.
        env_overrides: Variables to set or replace for the command.
        drop_env_prefixes: Name prefixes of variables the command must not see.
        timeout_s: How long it may run, its output read included.
        caps: The most bytes of stdout and of stderr kept; one more stops the command.

    Returns:
        Its exit code, its output and how it ended: ``NOT_FOUND`` with 127 when it could not be
        found, ``TIMED_OUT`` with 124 when it ran too long, ``OVER_CAP`` with 125 when it printed
        past a cap, else ``EXITED`` with its own code. The runner's own ends carry only a line
        naming the reason on stderr.

    Raises:
        OSError: The program exists but cannot be started (no execute bit, a directory, no ``#!``
            line), as :func:`run_command` raises it.
    """
    try:
        # The same argv-only call as run_command's; each caller validates its words.
        child = subprocess.Popen(  # noqa: S603  # nosec B603
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes),
            # Unbuffered: _drain reads the descriptors with os.read, so a buffered reader's buffer
            # (io.DEFAULT_BUFFER_SIZE, 128 KiB on 3.15) per pipe would be held unused, more than
            # either cap, for every child running at once.
            bufsize=0,
        )
    except FileNotFoundError:
        return _not_found(argv)
    deadline = time.monotonic() + timeout_s
    try:
        drained = _drain(_pipe(child.stdout), _pipe(child.stderr), caps=caps, deadline=deadline)
        exited = None if drained.stopped else _exit_code(child, deadline=deadline)
    finally:
        _end(child)
    if drained.over:
        over = f"{argv[0]}: output over the cap ({drained.over})"
        return CommandResult(returncode=OVER_CAP, stderr=over, end=RunEnd.OVER_CAP)
    if exited is None:
        return _timed_out(argv, timeout_s)
    return CommandResult(returncode=exited, stdout=_text(drained.stdout), stderr=_text(drained.stderr))


def _not_found(argv: Sequence[str]) -> CommandResult:
    # One text for both runners: install-service and the speaker shell name a missing program alike.
    return CommandResult(returncode=NOT_FOUND, stderr=f"{argv[0]}: command not found", end=RunEnd.NOT_FOUND)


def _timed_out(argv: Sequence[str], timeout_s: float) -> CommandResult:
    stderr = f"{argv[0]}: no answer within {timeout_s:g} s"
    return CommandResult(returncode=TIMED_OUT, stderr=stderr, end=RunEnd.TIMED_OUT)


@dataclass(frozen=True, slots=True)
class _Drained:
    stdout: bytes
    stderr: bytes
    # True when the reading stopped before both streams ended: past a cap, or at the deadline.
    stopped: bool
    # Which cap was passed, as the refusal names it; empty when none was.
    over: str = ""


def _drain(stdout: IO[bytes], stderr: IO[bytes], *, caps: OutputCaps, deadline: float) -> _Drained:
    # Both streams are read together: a command that fills one pipe while this waits on the other
    # would block for ever (the deadlock subprocess.run avoids the same way).
    streams = {stdout.fileno(): ("stdout", caps.stdout), stderr.fileno(): ("stderr", caps.stderr)}
    kept = {fd: bytearray() for fd in streams}

    def drained(*, stopped: bool, over: str = "") -> _Drained:
        return _Drained(bytes(kept[stdout.fileno()]), bytes(kept[stderr.fileno()]), stopped=stopped, over=over)

    with selectors.DefaultSelector() as selector:
        for fd in streams:
            selector.register(fd, selectors.EVENT_READ)
        while selector.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                return drained(stopped=True)
            for key, _events in selector.select(left):
                chunk = os.read(key.fd, _CHUNK)
                name, cap = streams[key.fd]
                if not chunk:
                    selector.unregister(key.fd)
                elif len(kept[key.fd]) + len(chunk) > cap:
                    return drained(stopped=True, over=f"{name}, {cap} bytes")
                else:
                    kept[key.fd] += chunk
    return drained(stopped=False)


def _pipe(stream: IO[bytes] | None) -> IO[bytes]:
    if stream is None:
        # Popen was asked for a pipe on this stream; without one there is nothing to read or bound.
        raise RuntimeError("the command was started without the pipe it was asked for")
    return stream


def _exit_code(child: subprocess.Popen[bytes], *, deadline: float) -> int | None:
    # Both streams ended, but a command may close them and keep running: the wait is bounded too.
    try:
        return child.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        return None


def _end(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is None:
        # SIGKILL cannot be caught, so the wait after it returns once the kernel has reaped it.
        child.kill()
        child.wait()
    for stream in (child.stdout, child.stderr):
        if stream is not None:
            stream.close()


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")
