"""The ports ``install-service`` acts through, and the values that cross them.

Every side effect of :func:`~.install_service.install_service`, and every fact it asks the host,
goes through one of these: the user database, where home directories are, the executable's
access, the unit's files, ``systemctl``, the ``self-check`` run as the service's user, the wall
clock, a monotonic clock and a sleep. The
real adapters live in ``adapters/systemd``, the doubles in ``adapters/memory/install.py``.

The plan the install renders (:class:`InstallPlan`, its :class:`PlannedFile` and
:class:`StopSource`) is a value here too: the use case, its refusals, its verdicts and the
renderer all read it, so it belongs to none of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from ..domain.shell import RunEnd

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import PurePosixPath

    from .pass_guard import StopSizing
    from .systemd_unit import RunIdentity, UnitProperty

__all__ = [
    "NO_ENVELOPE",
    "Account",
    "Accounts",
    "CheckedProblem",
    "CommandResult",
    "ExecutableAccess",
    "ExecutableTarget",
    "HostFacts",
    "InspectExecutable",
    "InstallFiles",
    "InstallPlan",
    "InstallPorts",
    "PlannedFile",
    "ResolveExecutable",
    "SelfCheckAsUser",
    "SelfCheckRun",
    "Sleep",
    "StopSource",
    "Systemctl",
]


#: The problem kind of a ``self-check`` run that printed no JSON envelope at all: the runner
#: failed (could not start it, was refused, timed out) or ``self-check`` crashed before printing.
NO_ENVELOPE = "no-envelope"


class ExecutableAccess(StrEnum):
    """Whether the run user can run the executable."""

    OK = "ok"
    MISSING = "missing"
    DENIED = "denied"


class StopSource(StrEnum):
    """Whose reading of the configuration the unit's stop timeout was sized from."""

    #: This command's own (``--print``, or a check that reported no figure).
    THIS_COMMAND = "this-command"
    #: ``self-check`` run as the service: the configuration ``serve`` sees.
    SELF_CHECK = "self-check"


@dataclass(frozen=True, slots=True, kw_only=True)
class PlannedFile:
    """A file the install writes.

    Attributes:
        path: Where it goes.
        text: What it holds.
    """

    path: PurePosixPath
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class InstallPlan:
    """What the install would write, and the facts it was rendered from.

    Attributes:
        unit_name: The unit's file name.
        identity: The user and group.
        executable: The unit's executable.
        global_arguments: Options before the subcommand (a ``--profile``).
        state_directory: ``/var/lib/<StateDirectory>``.
        stop: The longest stop of ``serve`` and the site it was sized for.
        stop_source: Whose reading of the configuration ``stop`` comes from.
        timeout_stop_s: ``TimeoutStopSec=``.
        unit: The unit file.
        dropin: The configuration drop-in.
    """

    unit_name: str
    identity: RunIdentity
    executable: PurePosixPath
    global_arguments: tuple[str, ...]
    state_directory: PurePosixPath
    stop: StopSizing
    stop_source: StopSource
    timeout_stop_s: int
    unit: PlannedFile
    dropin: PlannedFile


@dataclass(frozen=True, slots=True, kw_only=True)
class Account:
    """A user account as the system's user database has it.

    Attributes:
        name: The user name.
        uid: Its user id.
        gid: Its primary group id.
    """

    name: str
    uid: int
    gid: int


@dataclass(frozen=True, slots=True, kw_only=True)
class HostFacts:
    """What the host is, for the refusals that depend on it.

    Attributes:
        root: The command runs as root.
        config_etc: ``LIB_LAYERED_CONFIG_ETC`` as this command sees it; ``None`` when unset. It
            moves where the app layer (and so the drop-in) is looked for, and a service started
            by systemd never has it.
    """

    root: bool
    config_etc: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutableTarget:
    """What the kernel runs when the unit starts the executable.

    Attributes:
        resolved: The executable with every symlink resolved.
        interpreter: The resolved interpreter its ``#!`` line names (through ``env``, or the
            ``/bin/sh`` trampoline uv and pip write for a long path); ``None`` for a binary, or
            when the file cannot be read.
        interpreter_named: That interpreter as the kernel opens it: the ``#!`` line's path, or
            where ``env`` finds the name on the service's PATH, before its symlinks are resolved.
            The kernel walks this path, so a home directory on it hides the interpreter even
            when it links out of there.
    """

    resolved: PurePosixPath
    interpreter: PurePosixPath | None = None
    interpreter_named: PurePosixPath | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandResult:
    """What a command run through a port did.

    Attributes:
        returncode: Its exit code: its own when ``end`` is ``EXITED``, else the runner's code for
            how it ended (124 timed out, 125 over the cap, 127 not found).
        stdout: What it printed.
        stderr: What it said on stderr; for a run the runner ended, the runner's one line naming why.
        end: How the run ended, which the exit code alone cannot say: a program may exit 124 or
            127 itself.
    """

    returncode: int
    stdout: str = ""
    stderr: str = ""
    end: RunEnd = RunEnd.EXITED


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckedProblem:
    """One problem ``self-check`` reported, by the kind its JSON names.

    Attributes:
        kind: The problem's kind (``state-missing``, ``no-pass-yet``, ... or an error envelope's kind).
        message: Its line.
        notifier: The notifier a ``notifier-failing`` problem names; ``None`` for every other kind.
    """

    kind: str
    message: str
    notifier: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SelfCheckRun:
    """What one ``self-check --json`` run as the run user said.

    Attributes:
        exit_code: Its exit code.
        state_file: The state file it looked at; ``None`` when it printed no report (a refused
            configuration's error envelope, or no JSON at all).
        problems: Every problem it reported.
        stop: The longest stop of ``serve`` under the configuration the run user sees, and the
            site it was sized for; ``None`` when it printed no report.
        last_pass_at: When the last completed pass started (epoch seconds, ``data.state.last_pass_at``);
            ``None`` before the first pass, and when it printed no report or no state.
        failing_since: When the current streak of failing passes began (epoch seconds,
            ``data.state.failing_passes.since``); ``None`` while no pass fails, and when it printed
            no report or no state.
        corrupt_moved_to: Where the corrupt state file no message has reported yet was moved
            (``data.state.corrupt_notice.moved_to``); ``None`` when there is none, and when it
            printed no report or no state.
    """

    exit_code: int
    state_file: str | None
    problems: tuple[CheckedProblem, ...]
    stop: StopSizing | None = None
    last_pass_at: int | None = None
    failing_since: int | None = None
    corrupt_moved_to: str | None = None


class Accounts(Protocol):
    """The system's user and group database."""

    def user(self, name: str) -> Account | None:
        """The user called ``name``; ``None`` when there is none."""
        ...

    def group(self, name: str) -> int | None:
        """The id of the group called ``name``; ``None`` when there is none."""
        ...


class ResolveExecutable(Protocol):
    """What the kernel runs for ``path``: its target and its interpreter, resolved."""

    def __call__(self, path: PurePosixPath) -> ExecutableTarget: ...


class InspectExecutable(Protocol):
    """Can ``account``, running with group ``gid``, read and execute ``path``?"""

    def __call__(self, path: PurePosixPath, *, account: Account, gid: int) -> ExecutableAccess: ...


class Systemctl(Protocol):
    """Run ``systemctl`` with these arguments, for at most ``timeout_s`` seconds."""

    def __call__(self, *arguments: str, timeout_s: int) -> CommandResult: ...


class SelfCheckAsUser(Protocol):
    """Run ``argv`` (a ``self-check --json``) as a service in the unit's ``sandbox``: its user, group, hardening.

    The call is bounded by ``timeout_s``, and the check inside it ends before that.
    """

    def __call__(self, sandbox: Sequence[UnitProperty], argv: Sequence[str], *, timeout_s: int) -> SelfCheckRun: ...


class InstallFiles(Protocol):
    """Reads and writes the unit and the drop-in."""

    def read(self, path: PurePosixPath) -> bytes | None:
        """The file's bytes; ``None`` when there is no file."""
        ...

    def link_target(self, path: PurePosixPath) -> str | None:
        """Where ``path`` points when it is a symbolic link (a masked unit: ``/dev/null``); ``None`` otherwise."""
        ...

    def write(self, path: PurePosixPath, data: bytes) -> None:
        """Write ``data`` atomically, mode 0644, owned by root."""
        ...


class Sleep(Protocol):
    """Wait ``seconds``."""

    def __call__(self, seconds: float) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class InstallPorts:
    """Every side effect ``install-service`` has, and every fact it asks the host.

    Attributes:
        host: The platform and whether the command runs as root.
        running_executable: The absolute, resolved path of the running ``soundtouch-watchdog``
            executable; ``None`` when it was not started through one (``python -m``) or not on Linux.
        config_directory: The ``config.d`` of the configuration's app layer for a profile (or
            none), where ``config-deploy`` puts the app layer: the drop-in goes there.
        accounts: The user and group database.
        home_directories: Where home directories are, each as named and resolved: ``/home``,
            ``/root`` and ``/run/user``, exactly what ``ProtectHome=`` hides.
        resolve_executable: What the kernel runs for the executable (symlinks, ``#!``).
        inspect_executable: Whether the run user can run the executable.
        files: Reads and writes the unit and the drop-in.
        systemctl: Runs ``systemctl``.
        self_check: Runs ``self-check --json`` in the unit's sandbox, as the run user.
        clock: The wall clock (epoch seconds), the one ``serve`` stamps its passes with: when the
            unit was started, against which a pass is "since the start".
        monotonic: A monotonic clock, for ``--wait``.
        sleep: Waits between two ``self-check`` runs of ``--wait``.
    """

    host: HostFacts
    running_executable: Callable[[], str | None]
    config_directory: Callable[[str | None], PurePosixPath]
    accounts: Accounts
    home_directories: Callable[[], tuple[PurePosixPath, ...]]
    resolve_executable: ResolveExecutable
    inspect_executable: InspectExecutable
    files: InstallFiles
    systemctl: Systemctl
    self_check: SelfCheckAsUser
    clock: Callable[[], float]
    monotonic: Callable[[], float]
    sleep: Sleep
