"""Run one command on a speaker over ssh, bounded in time and in output, and say what happened.

The speakers run OpenSSH 6.6, which offers only ``ssh-rsa`` host keys and lets root in with no
password, so the command line re-enables ``ssh-rsa``, never prompts (``BatchMode``) and reads no
user ssh configuration (``-F /dev/null``). A speaker's host key is learnt on first contact into a
``known_hosts`` beside the state file and checked from then on; ssh reads that path in a quoted
option value, so a state directory ssh would read as something else is refused
(:func:`known_hosts_problem`): every call through such a shell ends ``NOT_STARTABLE`` without
starting ssh. ``ConnectTimeout`` covers only the connect and the banner, so a
speaker that stalls later is cut off by the keep-alives and, at the latest, by the caller's
timeout; what ssh prints is capped (:func:`~soundtouch_watchdog.adapters.process.run_bounded`).

The command line runs argv-only, never through a shell on this host. Its words are the program,
``[watchdog.ssh] binary``, which is free-form; fixed options; the ``known_hosts`` path; the
validated ``user`` of :class:`~soundtouch_watchdog.adapters.config.watchdog.SshSettings` joined to
the speaker's address, a parsed :class:`~soundtouch_watchdog.domain.shell.SpeakerAddress`; and the
caller's command, which the speaker's shell runs, so each caller validates the words it puts in it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_bounded
from soundtouch_watchdog.domain.shell import RunEnd
from soundtouch_watchdog.domain.text import strip_control_characters

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.adapters.config.watchdog import SshSettings
    from soundtouch_watchdog.application.install_ports import CommandResult
    from soundtouch_watchdog.domain.shell import SpeakerAddress

__all__ = ["CANNOT_EXECUTE", "HostKeyChanged", "ShellResult", "SpeakerShell", "known_hosts_problem"]

#: The exit status reported beside ``RunEnd.NOT_STARTABLE``: a call whose ssh could not be started
#: at all (as a shell reports a file it cannot execute).
CANNOT_EXECUTE = 126
_HOST_KEY_CHANGED = "REMOTE HOST IDENTIFICATION HAS CHANGED"
_KEY_CHANGED = "ssh host key changed"
_DETAIL_LIMIT = 200
#: What ssh reads in a double-quoted option value as something other than the path (OpenSSH 10.2
#: measured): a quote ends the value, ``%`` starts a token, ``${`` an environment variable, and a
#: backslash before a backslash or a quote is an escape that drops it.
_SSH_READS_IN_A_PATH = (
    ('"', "a double quote"),
    ("%", "a percent sign"),
    ("${", "'${'"),
    ("\\\\", "a backslash before a backslash or a quote"),
    ("\\'", "a backslash before a backslash or a quote"),
)
_SSH_OPTIONS = (
    "HostKeyAlgorithms=+ssh-rsa",
    "PubkeyAcceptedAlgorithms=+ssh-rsa",
    "BatchMode=yes",
    "ConnectTimeout=8",
    "ServerAliveInterval=5",
    "ServerAliveCountMax=2",
    "StrictHostKeyChecking=accept-new",
)


@dataclass(frozen=True, slots=True)
class HostKeyChanged:
    """ssh refused because the speaker's host key is not the one it learnt.

    Attributes:
        fix: The sentence naming the command that forgets the old key.
    """

    fix: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ShellResult:
    """What one ssh call to a speaker did.

    Attributes:
        end: How the call ended. ``EXITED``: ssh ran to its end, and ``returncode`` is ssh's own
            (255 when it could not get in) or the remote command's, which ssh passes through.
            ``TIMED_OUT``, ``OVER_CAP``, ``NOT_STARTABLE`` and ``NOT_FOUND``: this host ended it.
        returncode: ssh's exit status for ``EXITED``; otherwise the code reported beside the end
            (124, 125, :data:`CANNOT_EXECUTE`, 127), kept for reports.
        stdout: What the remote command printed, at most the cap; empty unless ``end`` is
            ``EXITED``, and empty for a changed host key.
        stderr_tail: One line of stderr, at most 200 characters, its end kept; never taken from
            stdout, which may hold what the remote command reads (an SSID). For a call this host
            ended, the runner's own line naming why.
        detail: One line of what went wrong, at most 200 characters: the end of stderr (or of
            stdout when stderr is empty); for a changed host key, that it changed.
        host_key: Set when ssh refused because the speaker's host key changed; ``None`` otherwise.
    """

    end: RunEnd
    returncode: int
    stdout: str = ""
    stderr_tail: str = ""
    detail: str = ""
    host_key: HostKeyChanged | None = None

    @property
    def ok(self) -> bool:
        """ssh ran to its end and the remote command exited 0."""
        return self.end is RunEnd.EXITED and self.returncode == 0

    @property
    def host_key_changed(self) -> bool:
        """ssh refused because the speaker's host key is not the one it learnt."""
        return self.host_key is not None


class SpeakerShell:
    """Runs one command on a speaker over ssh, as ``[watchdog.ssh]`` logs in."""

    def __init__(self, ssh: SshSettings, *, state_dir: Path, run: TimedCommandRunner = run_bounded) -> None:
        """Keep the ssh login, the ``known_hosts`` in ``state_dir``, and ``run``, which a test replaces.

        A state directory ssh would read as another path (:func:`known_hosts_problem`) is not
        refused here but on every call: ``serve`` holds one shell while nothing may run ssh, and
        the settings refuse such a directory only while something that runs ssh is live.
        """
        self._ssh = ssh
        self._known_hosts = state_dir / "known_hosts"
        self._problem = known_hosts_problem(state_dir)
        self._run = run

    @property
    def known_hosts(self) -> Path:
        """The file the speakers' host keys are learnt into and checked against."""
        return self._known_hosts

    def run(self, address: SpeakerAddress, command: str, *, timeout_s: float) -> ShellResult:
        """Run ``command`` on the speaker at ``address``, within ``timeout_s``.

        Args:
            address: The speaker's address.
            command: The command the speaker's shell runs; the caller has validated its words.
            timeout_s: The longest the whole call may take.

        Returns:
            What the call did. Never raises for a failure: an ssh that cannot be started, or a
            ``known_hosts`` path ssh would misread, ends ``NOT_STARTABLE`` with exit 126 and the
            reason in ``detail``.
        """
        if self._problem:
            return _not_started(self._problem)
        argv = self._argv(address.text, command)
        try:
            result = self._run(argv, timeout_s=timeout_s)
        except OSError as error:
            # [watchdog.ssh] binary is free-form: a directory, a file without the execute bit or one
            # execve cannot run raises here, and a call never raises for a failure.
            return _not_started(f"{argv[0]}: cannot be started: {_reason(error)}")
        return self._result(address.text, result)

    def _argv(self, ip: str, command: str) -> list[str]:
        # Quoted: ssh splits an unquoted value at a blank, and accept-new then writes the key to a
        # file named by the path's first word.
        options = (*_SSH_OPTIONS, f'UserKnownHostsFile="{self._known_hosts}"', "LogLevel=ERROR")
        return [
            self._ssh.binary,
            "-F",
            "/dev/null",
            *(word for option in options for word in ("-o", option)),
            f"{self._ssh.user}@{ip}",
            command,
        ]

    def _result(self, ip: str, result: CommandResult) -> ShellResult:
        if _HOST_KEY_CHANGED in result.stderr:
            # The fix rides apart from what failed, so whoever shows the call can keep it whole.
            # Quoted for this platform's shell, so the command pasted forgets the key in the file ssh
            # keeps it in.
            forget = pasteable_command(["ssh-keygen", "-R", ip, "-f", str(self._known_hosts)])
            host_key = HostKeyChanged(fix=f"the speaker's ssh host key changed; if it was reset, run: {forget}")
            return ShellResult(
                end=result.end,
                returncode=result.returncode,
                stderr_tail=_tail(result.stderr),
                detail=_KEY_CHANGED,
                host_key=host_key,
            )
        return ShellResult(
            end=result.end,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr_tail=_tail(result.stderr),
            detail=_tail(result.stderr or result.stdout),
        )


def known_hosts_problem(state_dir: Path) -> str:
    """Why ssh would not read ``<state_dir>/known_hosts`` as that path; empty when it would.

    The path reaches ssh in its ``UserKnownHostsFile`` option, double-quoted, where ssh reads a
    quote, ``%``, ``${`` and a backslash before a backslash or a quote as something else.

    Args:
        state_dir: The directory the state file and ``known_hosts`` live in.

    Returns:
        The refusal, naming what ssh would read; empty when the path reaches ssh as written.

    Examples:
        >>> from pathlib import Path
        >>> known_hosts_problem(Path("/var/lib/soundtouch-watchdog"))
        ''
        >>> "percent sign" in known_hosts_problem(Path("/var/lib/100%"))
        True
    """
    path = str(state_dir / "known_hosts")
    found = [what for text, what in _SSH_READS_IN_A_PATH if text in path]
    if not found:
        return ""
    return (
        f"{path} holds {found[0]}, which ssh reads in its UserKnownHostsFile option as something other than "
        "the path: choose a state directory without it"
    )


def _not_started(reason: str) -> ShellResult:
    # This host's own line, so it is both what went wrong and the stderr tail: ssh printed nothing.
    line = _tail(reason)
    return ShellResult(end=RunEnd.NOT_STARTABLE, returncode=CANNOT_EXECUTE, stderr_tail=line, detail=line)


def _reason(error: OSError) -> str:
    # The errno's text alone: str(error) would repeat the path, which the detail already names.
    return error.strerror or type(error).__name__


def _tail(text: str) -> str:
    # One line: whitespace runs (newlines included) collapse to one blank, and the END is kept,
    # where ssh and the remote command put the reason.
    line = strip_control_characters(" ".join(text.split()))
    return line if len(line) <= _DETAIL_LIMIT else "..." + line[-(_DETAIL_LIMIT - 3) :]
