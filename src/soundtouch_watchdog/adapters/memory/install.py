"""In-memory doubles for every port ``install-service`` acts through.

None of them touches the host: no systemctl, no systemd-run, no user database, no file under
/etc. The ``self-check`` double hands the real envelope parser (:func:`~..systemd.parse_self_check`)
the output a test scripted, so what the use case judges is what the real adapter would hand it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from soundtouch_watchdog.application.install_ports import (
    Account,
    CommandResult,
    ExecutableAccess,
    ExecutableTarget,
    HostFacts,
    InstallPorts,
    SelfCheckRun,
)

from ..systemd.host import parse_self_check
from .site import ManualMonotonic

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from soundtouch_watchdog.application.systemd_unit import UnitProperty

__all__ = [
    "CONFIG_DIRECTORY",
    "HOME_DIRECTORIES",
    "RUNNING",
    "SYSTEMD_VERSION",
    "WALL_CLOCK_START",
    "FakeAccounts",
    "FakeExecutables",
    "FakeTargets",
    "InstallDoubles",
    "MemoryFiles",
    "RecordingSystemctl",
    "ScriptedSelfCheck",
    "SteppedSleep",
    "install_ports_in_memory",
]

#: The app layer's ``config.d`` the doubles report (a Linux host's, without a profile).
CONFIG_DIRECTORY = PurePosixPath("/etc/xdg/soundtouch-watchdog/config.d")
#: What ``systemctl show -p`` says about a unit that runs.
RUNNING = "ActiveState=active\nSubState=running\nResult=success\nNRestarts=0\nExecMainStatus=0\n"
#: What ``systemctl --version`` says: a systemd new enough for ``systemd-run --service-type=exec``.
SYSTEMD_VERSION = "systemd 255 (255.4-1)\n+PAM +AUDIT +SELINUX -APPARMOR +SECCOMP\n"
#: Where home directories are on the doubles' host: what ``ProtectHome=`` hides, nothing else.
HOME_DIRECTORIES = (PurePosixPath("/home"), PurePosixPath("/root"), PurePosixPath("/run/user"))
#: The wall clock's reading (epoch seconds) while the doubles' monotonic clock reads 0.
WALL_CLOCK_START = 1_790_519_120.0


@dataclass
class FakeAccounts:
    """A user and group database holding what the test put in it."""

    users: dict[str, Account] = field(default_factory=dict[str, Account])
    groups: dict[str, int] = field(default_factory=dict[str, int])

    def user(self, name: str) -> Account | None:
        """The user called ``name``; ``None`` when there is none."""
        return self.users.get(name)

    def group(self, name: str) -> int | None:
        """The id of the group called ``name``; ``None`` when there is none."""
        return self.groups.get(name)


@dataclass
class FakeExecutables:
    """Whether each path can be run; a path the test did not name is missing."""

    access: dict[PurePosixPath, ExecutableAccess] = field(default_factory=dict[PurePosixPath, ExecutableAccess])
    asked: list[tuple[PurePosixPath, str, int]] = field(default_factory=list[tuple[PurePosixPath, str, int]])

    def __call__(self, path: PurePosixPath, *, account: Account, gid: int) -> ExecutableAccess:
        """What the test said about ``path``; records who asked."""
        self.asked.append((path, account.name, gid))
        return self.access.get(path, ExecutableAccess.MISSING)


@dataclass
class FakeTargets:
    """What each executable resolves to and runs; a path the test did not name is a binary that is itself."""

    targets: dict[PurePosixPath, ExecutableTarget] = field(default_factory=dict[PurePosixPath, ExecutableTarget])

    def __call__(self, path: PurePosixPath) -> ExecutableTarget:
        """What the test said about ``path``."""
        return self.targets.get(path, ExecutableTarget(resolved=path))


@dataclass
class MemoryFiles:
    """Files kept in a dict; every write is recorded. ``links`` says which paths are symbolic links, and to what."""

    files: dict[PurePosixPath, bytes] = field(default_factory=dict[PurePosixPath, bytes])
    writes: list[PurePosixPath] = field(default_factory=list[PurePosixPath])
    links: dict[PurePosixPath, str] = field(default_factory=dict[PurePosixPath, str])

    def read(self, path: PurePosixPath) -> bytes | None:
        """The file's bytes; ``None`` when there is no file."""
        return self.files.get(path)

    def link_target(self, path: PurePosixPath) -> str | None:
        """What the test said ``path`` links to; ``None`` when it is no link."""
        return self.links.get(path)

    def write(self, path: PurePosixPath, data: bytes) -> None:
        """Keep ``data`` as the file's bytes."""
        self.writes.append(path)
        self.files[path] = data


@dataclass
class RecordingSystemctl:
    """Records every systemctl call; a call the test scripted answers as scripted, any other succeeds.

    ``show`` answers :attr:`shown` (a running unit unless the test says otherwise), ``--version``
    answers :attr:`version`.
    """

    calls: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])
    #: The ``timeout_s`` of each call, in the order of :attr:`calls`.
    timeouts: list[int] = field(default_factory=list[int])
    failing: dict[tuple[str, ...], CommandResult] = field(default_factory=dict[tuple[str, ...], CommandResult])
    shown: str = RUNNING
    version: str = SYSTEMD_VERSION
    #: Run after recording each call, before it answers; a test uses it to move the wall clock
    #: (:attr:`SteppedSleep.wall`) to prove something reads it only after a given call returns.
    on_call: Callable[[tuple[str, ...]], None] | None = None

    def __call__(self, *arguments: str, timeout_s: int) -> CommandResult:
        """Record ``arguments`` and ``timeout_s``, run :attr:`on_call`, and answer."""
        self.calls.append(arguments)
        self.timeouts.append(timeout_s)
        if self.on_call is not None:
            self.on_call(arguments)
        if arguments in self.failing:
            return self.failing[arguments]
        answers = {"show": self.shown, "--version": self.version}
        return CommandResult(returncode=0, stdout=answers.get(arguments[0], "") if arguments else "")


@dataclass
class ScriptedSelfCheck:
    """Answers each ``self-check`` run with the next scripted output, parsed by the real parser.

    The last output answers every run after it, as a service that settled keeps answering alike.
    """

    outputs: list[CommandResult] = field(default_factory=list[CommandResult])
    runs: list[tuple[tuple[UnitProperty, ...], tuple[str, ...]]] = field(
        default_factory=list[tuple[tuple["UnitProperty", ...], tuple[str, ...]]]
    )
    #: The ``timeout_s`` of each run, in the order of :attr:`runs`.
    timeouts: list[int] = field(default_factory=list[int])

    def __call__(self, sandbox: Sequence[UnitProperty], argv: Sequence[str], *, timeout_s: int) -> SelfCheckRun:
        """The next scripted output, parsed; records the sandbox, what ran in it and its timeout."""
        self.runs.append((tuple(sandbox), tuple(argv)))
        self.timeouts.append(timeout_s)
        index = min(len(self.runs), len(self.outputs)) - 1
        return parse_self_check(self.outputs[index])


@dataclass
class SteppedSleep:
    """A sleep that moves a manual monotonic clock instead of waiting; the wall clock moves with it."""

    clock: ManualMonotonic = field(default_factory=ManualMonotonic)
    slept: list[float] = field(default_factory=list[float])
    wall_start: float = WALL_CLOCK_START

    def __call__(self, seconds: float) -> None:
        """Record the wait and move the clock by it."""
        self.slept.append(seconds)
        self.clock.advance(seconds)

    def wall(self) -> float:
        """The wall clock: :attr:`wall_start` plus every second slept."""
        return self.wall_start + self.clock()


#: The doubles' host by default: a caller that is not root, so no test reaches systemctl by accident.
_NOT_ROOT = HostFacts(root=False)


def _self_check_that_could_not_tell() -> ScriptedSelfCheck:
    return ScriptedSelfCheck([CommandResult(returncode=2)])


@dataclass(frozen=True, slots=True, kw_only=True)
class InstallDoubles:
    """The doubles one install acts through; by default a caller that is not root.

    Attributes:
        host: The platform and whether the command runs as root.
        accounts: The user and group database.
        targets: What the kernel runs for the executable.
        executables: Whether the run user can run the executable.
        files: The unit and the drop-in.
        systemctl: Records every ``systemctl`` call and answers as scripted.
        self_check: Answers every ``self-check`` run; by default with exit 2 and no report.
        sleep: Moves the clocks instead of waiting; the wall and monotonic clocks read from it.
        homes: Where home directories are.
    """

    host: HostFacts = _NOT_ROOT
    accounts: FakeAccounts = field(default_factory=FakeAccounts)
    targets: FakeTargets = field(default_factory=FakeTargets)
    executables: FakeExecutables = field(default_factory=FakeExecutables)
    files: MemoryFiles = field(default_factory=MemoryFiles)
    systemctl: RecordingSystemctl = field(default_factory=RecordingSystemctl)
    self_check: ScriptedSelfCheck = field(default_factory=_self_check_that_could_not_tell)
    sleep: SteppedSleep = field(default_factory=SteppedSleep)
    homes: tuple[PurePosixPath, ...] = HOME_DIRECTORIES


def install_ports_in_memory(doubles: InstallDoubles | None = None) -> InstallPorts:
    """Every ``install-service`` port as a double; by default (no ``doubles``) a caller that is not root.

    Args:
        doubles: The doubles to act through; None takes a fresh :class:`InstallDoubles`.

    Returns:
        The ports, each one of ``doubles``.
    """
    used = doubles if doubles is not None else InstallDoubles()
    return InstallPorts(
        host=used.host,
        running_executable=_no_executable,
        config_directory=_config_directory,
        accounts=used.accounts,
        home_directories=lambda: used.homes,
        resolve_executable=used.targets,
        inspect_executable=used.executables,
        files=used.files,
        systemctl=used.systemctl,
        self_check=used.self_check,
        clock=used.sleep.wall,
        monotonic=used.sleep.clock,
        sleep=used.sleep,
    )


def _no_executable() -> str | None:
    return None


def _config_directory(profile: str | None) -> PurePosixPath:
    return CONFIG_DIRECTORY if profile is None else CONFIG_DIRECTORY.parent / "profile" / profile / "config.d"
