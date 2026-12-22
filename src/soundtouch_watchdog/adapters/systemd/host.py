"""The real adapters ``install-service`` acts through; every command is run argv-only, never by a shell.

* ``systemctl`` runs with ``LC_ALL=C`` (its output is quoted to the owner, and ``show`` parsed).
* ``self-check`` runs as a transient service: ``systemd-run --wait --pipe --quiet --collect`` with
  the unit's own user, group and sandbox (:func:`~...application.systemd_unit.service_sandbox`,
  one ``--property`` each). So it meets what ``serve`` will meet: the service manager's
  environment (nothing of root's shell: a ``SOUNDTOUCH_WATCHDOG___`` variable, ``XDG_CONFIG_HOME``
  or ``LIB_LAYERED_CONFIG_ETC`` there would otherwise let it pass where the service fails), ``/``
  as its directory, and ``ProtectHome=`` / ``ProtectSystem=strict``, under which an executable or
  an interpreter in a home directory is not found. ``systemd-run --wait`` hands back the
  service's exit code. Its JSON envelope is parsed with a pydantic model; output that is no
  envelope is reported as such, with what it said on stderr.
* The unit and the drop-in are written atomically (a temporary file in the same directory,
  fsynced, given mode 0644 and root ownership, then renamed over the target, and the directory
  fsynced), so systemd and the configuration loader never read half a file. A directory made on
  the way gets mode 0755 explicitly, whatever root's umask: the run user must reach the drop-in.
* What the unit's executable runs is read from the file system: its symlinks resolved, and the
  interpreter its ``#!`` line names (directly, through ``env``, or through the ``/bin/sh``
  trampoline uv and pip write for a long path), as named and as resolved. Home directories are
  what the unit's ``ProtectHome=tmpfs`` hides: ``/home``, ``/root`` and ``/run/user``, each as named and as
  resolved (``/home`` is ``/var/home`` on Fedora Atomic); a user's home elsewhere is not hidden,
  so it is none. Whether the run user
  may run both is judged from the mode bits of the files and of every directory above them, on
  the named path and on the resolved one (owner, group, other; ACLs are not read): the early,
  named refusal. The ``self-check`` run in the unit's sandbox is the proof.
"""

from __future__ import annotations

import grp
import os
import pwd
import re
import shutil
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from lib_layered_config import Layer
from lib_layered_config.adapters.path_resolvers import DefaultPathResolver
from pydantic import BaseModel, ValidationError

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.process import NOT_FOUND, TIMED_OUT, run_command
from soundtouch_watchdog.application.install_ports import (
    NO_ENVELOPE,
    Account,
    CheckedProblem,
    CommandResult,
    ExecutableAccess,
    ExecutableTarget,
    HostFacts,
    InstallPorts,
    SelfCheckRun,
)
from soundtouch_watchdog.application.pass_guard import SiteWaves, StopSizing

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from soundtouch_watchdog.application.systemd_unit import UnitProperty

__all__ = [
    "NOT_FOUND",
    "PROTECTED_HOMES",
    "SERVICE_PATH",
    "TIMED_OUT",
    "CommandRunner",
    "Reader",
    "RootOwnedFiles",
    "SandboxedSelfCheck",
    "SystemAccounts",
    "SystemctlCommand",
    "app_config_directory",
    "check_runtime_max_s",
    "home_directories",
    "host_facts",
    "inspect_executable",
    "interpreter_named",
    "may_access",
    "parse_self_check",
    "production_install_ports",
    "resolve_executable",
    "run_command",
    "running_executable",
]

#: What ``ProtectHome=`` hides from a service, ``tmpfs`` as ``yes`` (and what each resolves to).
PROTECTED_HOMES = ("/home", "/root", "/run/user")
#: The PATH a systemd service starts with: where ``env`` in a ``#!`` line finds its interpreter.
SERVICE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
#: What a refusal-to-read means: the reader may read the file.
READ = 0o4
#: The reader may execute the file, or search the directory.
EXECUTE = 0o1
#: How much sooner than the runner gives up on systemd-run the transient ``self-check`` service is
#: stopped (:func:`check_runtime_max_s`), so no check outlives the command that started it.
_CHECK_HEADROOM_S = 10
#: systemctl and systemd-run print in the C locale, so what they say parses on any host.
_C_LOCALE: Mapping[str, str] = MappingProxyType({"LC_ALL": "C"})
_UNIT_FILE_MODE = 0o644
_DIRECTORY_MODE = 0o755
_ROOT = (0, 0)
_STDERR_LINES_KEPT = 5
# Enough for the interpreter line, which the kernel reads only 256 bytes of, and the trampoline's
# second line after it.
_HEAD_BYTES = 4096
# uv's and pip's /bin/sh trampoline for an interpreter path too long for a #! line: the line after
# "#!/bin/sh" execs the quoted interpreter (see interpreter_named's example).
_TRAMPOLINE = re.compile(r"'''exec' '([^']+)'")


class _Problem(BaseModel, frozen=True, extra="ignore"):
    kind: str
    message: str
    notifier: str | None = None


class _Stop(BaseModel, frozen=True, extra="ignore"):
    seconds: float
    speaker_waves: int
    stream_waves: int
    speakers_in_state: int


class _Failing(BaseModel, frozen=True, extra="ignore"):
    since: int | None = None


class _CorruptNotice(BaseModel, frozen=True, extra="ignore"):
    moved_to: str


class _State(BaseModel, frozen=True, extra="ignore"):
    last_pass_at: int | None = None
    failing_passes: _Failing | None = None
    corrupt_notice: _CorruptNotice | None = None


class _Report(BaseModel, frozen=True, extra="ignore"):
    state_file: str
    problems: tuple[_Problem, ...]
    stop_latency: _Stop | None = None
    state: _State | None = None


class _Refusal(BaseModel, frozen=True, extra="ignore"):
    kind: str
    message: str
    # One per problem, each with its own kind; absent from a self-check older than the list.
    problems: tuple[_Problem, ...] = ()


class _Envelope(BaseModel, frozen=True, extra="ignore"):
    ok: bool
    data: _Report | None = None
    error: _Refusal | None = None


class CommandRunner(Protocol):
    """Runs one command: :func:`run_command`, or a test's recorder."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = ...,
        drop_env_prefixes: Sequence[str] = ...,
        cwd: str | None = None,
        timeout_s: float,
    ) -> CommandResult: ...


def check_runtime_max_s(command_timeout_s: int) -> int:
    """The transient ``self-check`` service's ``RuntimeMaxSec=``: it ends before its call times out.

    Examples:
        >>> check_runtime_max_s(120)
        110
    """
    return command_timeout_s - _CHECK_HEADROOM_S


class SystemctlCommand:
    """Runs ``systemctl`` in the C locale, otherwise in the environment every command gets.

    That is this process's without the watchdog's own settings variables
    (:func:`~soundtouch_watchdog.adapters.process.child_environment`).
    """

    def __init__(self, *, run: CommandRunner = run_command) -> None:
        """``run`` runs the command; a test passes a recorder."""
        self._run = run

    def __call__(self, *arguments: str, timeout_s: int) -> CommandResult:
        """Run ``systemctl`` with ``arguments``, for at most ``timeout_s`` seconds."""
        return self._run([_tool("systemctl"), *arguments], env_overrides=_C_LOCALE, timeout_s=timeout_s)


class SandboxedSelfCheck:
    """Runs a ``self-check --json`` as a transient service in the unit's sandbox, and parses it.

    ``systemd-run --wait --pipe --quiet --collect --service-type=exec``: wait for the service and
    hand back its exit code, its output on our pipes, no chatter of systemd-run's own, the unit
    unloaded even when it failed, and an executable that cannot be started failing the start
    itself. Every sandbox property is one ``--property``; the service's own run time is bounded
    by :func:`check_runtime_max_s` of the call's own timeout.
    """

    def __init__(self, *, run: CommandRunner = run_command) -> None:
        """``run`` runs the command; a test passes a recorder."""
        self._run = run

    def __call__(self, sandbox: Sequence[UnitProperty], argv: Sequence[str], *, timeout_s: int) -> SelfCheckRun:
        """Run ``argv`` in a service with ``sandbox``, the call bounded by ``timeout_s``, and parse what it printed."""
        command = [
            _tool("systemd-run"),
            "--wait",
            "--pipe",
            "--quiet",
            "--collect",
            "--service-type=exec",
            f"--property=RuntimeMaxSec={check_runtime_max_s(timeout_s)}",
            *(f"--property={prop.line()}" for prop in sandbox),
            "--",
            *argv,
        ]
        # systemd-run's own environment never reaches the service: the manager starts it.
        return parse_self_check(self._run(command, env_overrides=_C_LOCALE, timeout_s=timeout_s))


def parse_self_check(result: CommandResult) -> SelfCheckRun:
    """What one ``self-check --json`` said, from its envelope: a report, a refusal, or nothing usable.

    Args:
        result: The finished command.

    Returns:
        Its exit code, the state file it looked at, every problem it reported (a failing
        notifier's with its name), the stop latency it computed, when the last completed pass
        started, when the failing streak began, and where an unreported corrupt state file lies. An
        ``ok:false`` refusal envelope (a configuration it could not load) gives each problem it
        lists with that problem's own kind (a missing state file beside an unanswered lookup), or,
        from a self-check that lists none, one problem of the refusal's kind; output that is no
        envelope is one ``no-envelope`` problem quoting its stderr.
    """
    try:
        envelope = _Envelope.model_validate_json(result.stdout)
    except ValidationError:
        envelope = None
    if envelope is not None and envelope.data is not None:
        report = envelope.data
        problems = tuple(
            CheckedProblem(kind=problem.kind, message=problem.message, notifier=problem.notifier)
            for problem in report.problems
        )
        state = report.state
        failing = None if state is None else state.failing_passes
        notice = None if state is None else state.corrupt_notice
        return SelfCheckRun(
            exit_code=result.returncode,
            state_file=report.state_file,
            problems=problems,
            stop=_stop(report.stop_latency),
            last_pass_at=None if state is None else state.last_pass_at,
            failing_since=None if failing is None else failing.since,
            corrupt_moved_to=None if notice is None else notice.moved_to,
        )
    if envelope is not None and envelope.error is not None:
        refusal = envelope.error
        listed = refusal.problems or (_Problem(kind=refusal.kind, message=refusal.message),)
        refused = tuple(CheckedProblem(kind=problem.kind, message=problem.message) for problem in listed)
        return SelfCheckRun(exit_code=result.returncode, state_file=None, problems=refused)
    said = " | ".join(line for line in result.stderr.splitlines()[-_STDERR_LINES_KEPT:] if line.strip())
    message = f"self-check printed no JSON envelope (exit {result.returncode})" + (f": {said}" if said else "")
    return SelfCheckRun(
        exit_code=result.returncode, state_file=None, problems=(CheckedProblem(kind=NO_ENVELOPE, message=message),)
    )


def _stop(stop: _Stop | None) -> StopSizing | None:
    if stop is None:
        return None
    site = SiteWaves(speakers=stop.speaker_waves, streams=stop.stream_waves)
    return StopSizing(latency_s=stop.seconds, site=site, speakers_in_state=stop.speakers_in_state)


class SystemAccounts:
    """The host's user and group database (``pwd``, ``grp``)."""

    def user(self, name: str) -> Account | None:
        """The user called ``name``; ``None`` when there is none."""
        try:
            entry = pwd.getpwnam(name)
        except KeyError:
            return None
        return Account(name=entry.pw_name, uid=entry.pw_uid, gid=entry.pw_gid)

    def group(self, name: str) -> int | None:
        """The id of the group called ``name``; ``None`` when there is none."""
        try:
            return grp.getgrnam(name).gr_gid
        except KeyError:
            return None


@dataclass(frozen=True, slots=True, kw_only=True)
class Reader:
    """Who reads: a user id and every group id it runs with.

    Attributes:
        uid: The user id.
        gids: The primary group, and every supplementary group.
    """

    uid: int
    gids: frozenset[int]


def may_access(held: os.stat_result, *, reader: Reader, need: int) -> bool:
    """Whether ``reader`` may do ``need`` (:data:`READ` and :data:`EXECUTE` bits) to what ``held`` describes.

    One class decides, as POSIX does: the owner's bits for the owner, else the group's for a
    member, else the other bits; a member who is not the owner never falls back to "other".

    Examples:
        >>> held = os.stat_result((0o100750, 0, 0, 1, 0, 10, 0, 0, 0, 0))
        >>> may_access(held, reader=Reader(uid=1000, gids=frozenset({10})), need=READ | EXECUTE)
        True
        >>> may_access(held, reader=Reader(uid=1000, gids=frozenset({20})), need=EXECUTE)
        False
    """
    if reader.uid == held.st_uid:
        shift = 6
    elif held.st_gid in reader.gids:
        shift = 3
    else:
        shift = 0
    granted = (held.st_mode >> shift) & 0o7
    return granted & need == need


def interpreter_named(head: bytes) -> str | None:
    """The interpreter a script's first bytes name: its ``#!`` word, through ``env`` and uv's trampoline.

    Args:
        head: The file's first bytes.

    Returns:
        The interpreter as written (an absolute path, or a name ``env`` looks up); ``None`` for a
        file that is no script.

    Examples:
        >>> interpreter_named(b"#!/opt/venv/bin/python\\n")
        '/opt/venv/bin/python'
        >>> interpreter_named(b"#!/usr/bin/env -S python3 -u\\n")
        'python3'
        >>> interpreter_named(b"#!/bin/sh\\n'''exec' '/opt/v/bin/python' \\"$0\\" \\"$@\\"\\n' '''\\n")
        '/opt/v/bin/python'
        >>> interpreter_named(b"\\x7fELF") is None
        True
    """
    if not head.startswith(b"#!"):
        return None
    lines = head.decode("utf-8", errors="replace").splitlines()
    words = lines[0][2:].split()
    if not words:
        return None
    if PurePosixPath(words[0]).name == "env":
        # env's options and VAR=value assignments come before the command it runs.
        return next((word for word in words[1:] if not word.startswith("-") and "=" not in word), None)
    trampoline = _TRAMPOLINE.match(lines[1]) if words[0] == "/bin/sh" and len(lines) > 1 else None
    return trampoline.group(1) if trampoline is not None else words[0]


def resolve_executable(path: PurePosixPath) -> ExecutableTarget:
    """What the kernel runs for ``path``: its symlinks resolved, and the interpreter it names, as named and resolved."""
    resolved = Path(os.path.realpath(path))
    named = _interpreter(resolved)
    return ExecutableTarget(
        resolved=PurePosixPath(resolved.as_posix()),
        interpreter=None if named is None else PurePosixPath(Path(os.path.realpath(named)).as_posix()),
        interpreter_named=named,
    )


def _interpreter(path: Path) -> PurePosixPath | None:
    try:
        with path.open("rb") as file:
            head = file.read(_HEAD_BYTES)
    except OSError:
        return None
    named = interpreter_named(head)
    found = named if named is None or named.startswith("/") else shutil.which(named, path=SERVICE_PATH)
    return None if found is None else PurePosixPath(found)


def home_directories(*, protected: Sequence[str] = PROTECTED_HOMES) -> tuple[PurePosixPath, ...]:
    """Where home directories are, as the unit's ``ProtectHome=`` hides them: each as named and resolved.

    systemd hides exactly ``/home``, ``/root`` and ``/run/user``; a path that resolves into one is
    hidden too (``/home`` is a link to ``/var/home`` on Fedora Atomic). A user's home anywhere else
    (``/opt/soundtouch``) is not hidden, so it is no home directory here.

    Args:
        protected: The paths ``ProtectHome=`` hides; a test passes its own.

    Returns:
        Each directory once, as named and with its symlinks resolved, ``/`` never among them.

    Examples:
        >>> homes = home_directories(protected=["/srv/no-such-home", "/"])
        >>> PurePosixPath("/srv/no-such-home") in homes, PurePosixPath("/") in homes
        (True, False)
    """
    found = {PurePosixPath(home) for home in protected} | {PurePosixPath(os.path.realpath(home)) for home in protected}
    return tuple(sorted(found - {PurePosixPath("/")}))


def inspect_executable(path: PurePosixPath, *, account: Account, gid: int) -> ExecutableAccess:
    """Whether ``account``, running with group ``gid``, may read and execute ``path`` and run its interpreter.

    Every directory above the named path and above its resolved target must be searchable by the
    user; the file itself readable and executable (a console script is read by its interpreter);
    the interpreter its ``#!`` line names executable, and its directories searchable.
    """
    target = Path(path)
    try:
        found = target.stat()
    except FileNotFoundError, NotADirectoryError:
        return ExecutableAccess.MISSING
    if not stat.S_ISREG(found.st_mode):
        return ExecutableAccess.MISSING
    reader = Reader(uid=account.uid, gids=frozenset(os.getgrouplist(account.name, gid)) | {gid})
    return ExecutableAccess.OK if _may_run_script(target, found, reader=reader) else ExecutableAccess.DENIED


def _may_run_script(target: Path, found: os.stat_result, *, reader: Reader) -> bool:
    directories = {*target.parents, *Path(os.path.realpath(target)).parents}
    if not all(may_access(directory.stat(), reader=reader, need=EXECUTE) for directory in directories):
        return False
    if not may_access(found, reader=reader, need=READ | EXECUTE):
        return False
    interpreter = resolve_executable(PurePosixPath(target.as_posix())).interpreter
    return interpreter is None or _may_run(Path(interpreter), reader=reader)


def _may_run(path: Path, *, reader: Reader) -> bool:
    try:
        held = path.stat()
        directories = [directory.stat() for directory in path.parents]
    except OSError:
        return False
    searchable = all(may_access(directory, reader=reader, need=EXECUTE) for directory in directories)
    return searchable and stat.S_ISREG(held.st_mode) and may_access(held, reader=reader, need=EXECUTE)


class RootOwnedFiles:
    """Reads and atomically writes the unit and the drop-in, mode 0644, owned by ``owner``."""

    def __init__(self, *, owner: tuple[int, int] | None = _ROOT) -> None:
        """``owner`` is root in production; a test that is not root passes ``None`` (no chown)."""
        self._owner = owner

    def read(self, path: PurePosixPath) -> bytes | None:
        """The file's bytes; ``None`` when there is no file."""
        try:
            return Path(path).read_bytes()
        except FileNotFoundError:
            return None

    def link_target(self, path: PurePosixPath) -> str | None:
        """Where ``path`` points when it is a symbolic link; ``None`` when it is none (or missing)."""
        try:
            return str(Path(path).readlink())
        except OSError:
            # Missing, or no link (EINVAL): either way nothing points elsewhere.
            return None

    def write(self, path: PurePosixPath, data: bytes) -> None:
        """Write ``data`` atomically: a temporary file beside ``path``, fsynced, moded, owned, renamed."""
        target = Path(path)
        self._make_directories(target.parent)
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            Path(temporary).chmod(_UNIT_FILE_MODE)
            self._chown(temporary)
            Path(temporary).replace(target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        _fsync_directory(target.parent)

    def _make_directories(self, directory: Path) -> None:
        missing: list[Path] = []
        while not directory.exists():
            missing.append(directory)
            directory = directory.parent
        for made in reversed(missing):
            made.mkdir(exist_ok=True)
            # mkdir's mode is masked by root's umask (077 on a hardened host): the run user must
            # still reach the drop-in, so a directory made here is set to 0755 explicitly.
            made.chmod(_DIRECTORY_MODE)
            self._chown(str(made))

    def _chown(self, path: str) -> None:
        if self._owner is None:
            return
        os.chown(path, *self._owner)


def running_executable(argv0: str | None = None) -> str | None:
    """The absolute, resolved path of the running ``soundtouch-watchdog`` executable.

    Args:
        argv0: The command as started; ``sys.argv[0]`` when ``None``.

    Returns:
        The path; ``None`` when the command was not started through an executable file
        (``python -m soundtouch_watchdog`` starts ``__main__.py``).
    """
    named = sys.argv[0] if argv0 is None else argv0
    found = named if os.sep in named else shutil.which(named)
    if not found:
        return None
    resolved = os.path.realpath(found)
    if resolved.endswith(".py") or not Path(resolved).is_file() or not os.access(resolved, os.X_OK):
        return None
    return resolved


def app_config_directory(profile: str | None) -> PurePosixPath:
    """The ``config.d`` of the configuration's app layer on Linux: where ``config-deploy --target app`` writes.

    The same resolution lib_layered_config's deploy uses (``/etc/xdg/<slug>``, honouring a profile
    and ``LIB_LAYERED_CONFIG_ETC``), with the ``.d`` companion its loader reads.

    Examples:
        >>> str(app_config_directory(None)).endswith("/xdg/soundtouch-watchdog/config.d")
        True
    """
    resolver = DefaultPathResolver(
        vendor=__init__conf__.LAYEREDCONF_VENDOR,
        app=__init__conf__.LAYEREDCONF_APP,
        slug=__init__conf__.LAYEREDCONF_SLUG,
        profile=profile,
        platform="linux",
    )
    destination = resolver.destination_for(Layer.APP)
    return PurePosixPath(destination.as_posix()).with_suffix(".d")


def host_facts() -> HostFacts:
    """This host: root or not, and the caller's ``LIB_LAYERED_CONFIG_ETC``."""
    config_etc = os.environ.get("LIB_LAYERED_CONFIG_ETC") or None
    return HostFacts(root=os.geteuid() == 0, config_etc=config_etc)


def production_install_ports() -> InstallPorts:
    """The real host: systemctl, systemd-run, the user database, root-owned files, the real clocks."""
    return InstallPorts(
        host=host_facts(),
        running_executable=running_executable,
        config_directory=app_config_directory,
        accounts=SystemAccounts(),
        home_directories=home_directories,
        resolve_executable=resolve_executable,
        inspect_executable=inspect_executable,
        files=RootOwnedFiles(),
        systemctl=SystemctlCommand(),
        self_check=SandboxedSelfCheck(),
        clock=_clock,
        monotonic=_monotonic,
        sleep=_sleep,
    )


def _tool(name: str) -> str:
    # sudo's secure_path finds both; a caller whose PATH lacks /usr/bin still gets them.
    return shutil.which(name) or shutil.which(name, path=SERVICE_PATH) or name


def _clock() -> float:
    # time.time, as serve's own clock stamps last_pass_at (int(time.time())).
    return time.time()


def _monotonic() -> float:
    return time.monotonic()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _fsync_directory(directory: Path) -> None:
    # The rename is durable only once the directory entry is.
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
