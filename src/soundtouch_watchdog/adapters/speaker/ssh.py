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

A speaker's first contact runs alone in the whole process: with ``StrictHostKeyChecking=accept-new``
it appends the learnt key to the one ``known_hosts``, and the Wi-Fi sampler's threads and the clock
repair may each make one at the same time. Concurrent appends of one short line are probably safe,
but that is argued, not measured; the lock costs one serial login per new speaker. Whether an
address is in the file is asked of ``ssh-keygen -F`` (the one beside ``[watchdog.ssh] binary`` when
that names a path), once per process: an address found runs without the lock from then on, one not
found (or an ``ssh-keygen`` that cannot answer) runs under it. A changed host key forgets the
address, so the first contact after the owner ran the printed ``ssh-keygen -R`` is alone again.
The lock is module-level, not per shell: every shell over one ``known_hosts`` must wait for it.
A call that had to wait for another call's first contact says so in its result
(``waited_for_first_contact``): its ssh got less than the call's timeout, cut by this host, so a
timeout that follows is no statement about the speaker.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TIMED_OUT, TimedCommandRunner, pasteable_command, run_bounded
from soundtouch_watchdog.domain.shell import RunEnd, SshRefusal
from soundtouch_watchdog.domain.text import strip_control_characters

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.adapters.config.watchdog import SshSettings
    from soundtouch_watchdog.application.install_ports import CommandResult
    from soundtouch_watchdog.domain.shell import SpeakerAddress

__all__ = [
    "CANNOT_EXECUTE",
    "KNOWN_HOSTS_CHECK_TIMEOUT_S",
    "HostKeyChanged",
    "ShellResult",
    "SpeakerShell",
    "keygen_beside",
    "known_hosts_problem",
]

#: The exit status reported beside ``RunEnd.NOT_STARTABLE``: a call whose ssh could not be started
#: at all (as a shell reports a file it cannot execute).
CANNOT_EXECUTE = 126
#: How long ``ssh-keygen -F`` may take to say whether a speaker's address is in ``known_hosts``;
#: never longer than what is left of the call's own timeout.
KNOWN_HOSTS_CHECK_TIMEOUT_S = 5.0
_WAITED = "ssh not started: waited the whole timeout for another speaker's first ssh contact"
_NO_TIME_LEFT = "ssh not started: nothing was left of the call's timeout"
# One lock for the process, never one per shell: a sampler's shell and the clock repair's must
# wait for each other's first contact, as they append to one known_hosts.
_FIRST_CONTACT = threading.Lock()
# The (known_hosts, address) pairs ssh-keygen found in the file: one per speaker address seen,
# so bounded by the speakers configured. Written from several threads, hence its own lock.
_KNOWN: set[tuple[str, str]] = set()
_KNOWN_GUARD = threading.Lock()
#: What ssh prints when the speaker's host key is not the one it learnt.
_SSH_SAYS_HOST_KEY_CHANGED = "REMOTE HOST IDENTIFICATION HAS CHANGED"
#: The detail a call shows for it: brief, as the fix rides apart.
_HOST_KEY_CHANGED_DETAIL = "ssh host key changed"
# The lines this host's ssh client prints when the speaker refused the connection or the login
# (OpenSSH 10.2 measured), each matched as a whole line, so the words inside a longer line of the
# remote command's stderr do not match. A remote line that is exactly ssh's line still matches; what
# keeps it from counting is classify in domain/wifi.py: only ssh's exit 255 with no marker line in
# stdout reads a match as a refusal, and the probe command prints the marker once it got in.
_LOGIN_REFUSED = re.compile(
    r"^(?:ssh: connect to host \S+ port [0-9]+: Connection refused"
    r"|[^\s@]+@\S+: Permission denied \([^()\s]*\)\.)\r?$",
    re.MULTILINE | re.ASCII,
)
# The lines this host's ssh client prints when it gives up before it calls the speaker (OpenSSH 10.2
# measured): the account serve runs as has no passwd entry, or it does not know an option of the
# command line, as an ssh older than the option does. It exits 255 for these too, the number of a
# speaker that does not answer. ``-F /dev/null`` keeps every configuration file out of it.
_GAVE_UP_HERE = re.compile(
    r"^(?:No user exists for uid [0-9]+"
    r"|command-line:? line [0-9]+: [^\r\n]+)\r?$",
    re.MULTILINE | re.ASCII,
)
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
            ``NOT_STARTED``: ssh was never started, as the call's time went before it could.
        returncode: ssh's exit status for ``EXITED``; otherwise the code reported beside the end
            (124, 125, :data:`CANNOT_EXECUTE`, 127; 124 for ``NOT_STARTED`` too, as the call's own
            time bound is what ran out), kept for reports. Only ``end`` tells ``NOT_STARTED`` from
            ``TIMED_OUT``.
        stdout: What the remote command printed, at most the cap; empty unless ``end`` is
            ``EXITED``, and empty for a changed host key.
        stderr_tail: One line of stderr, at most 200 characters, its end kept; never taken from
            stdout, which may hold what the remote command reads (an SSID). For a call this host
            ended, the runner's own line naming why.
        detail: One line of what went wrong, at most 200 characters: the end of stderr (or of
            stdout when stderr is empty); for a changed host key, that it changed.
        host_key: Set when ssh refused because the speaker's host key changed; ``None`` otherwise.
        login_refused: True when stderr holds ssh's own line saying the speaker refused the
            connection (``Connection refused``) or the login (``Permission denied``).
        gave_up_here: True when stderr holds ssh's own line saying it gave up on this host before
            it called the speaker.
        waited_for_first_contact: True when the call waited for another call's first contact
            before ssh started, so ssh had less than the call's timeout (or none: ``NOT_STARTED``).
            False for a call that took the first-contact lock at once and for every call to an
            address known to be in ``known_hosts``.
    """

    end: RunEnd
    returncode: int
    stdout: str = ""
    stderr_tail: str = ""
    detail: str = ""
    host_key: HostKeyChanged | None = None
    login_refused: bool = False
    gave_up_here: bool = False
    waited_for_first_contact: bool = False

    @property
    def ok(self) -> bool:
        """ssh ran to its end and the remote command exited 0."""
        return self.end is RunEnd.EXITED and self.returncode == 0

    @property
    def host_key_changed(self) -> bool:
        """ssh refused because the speaker's host key is not the one it learnt."""
        return self.host_key is not None

    @property
    def refusal(self) -> SshRefusal | None:
        """Why ssh's own words say it did not get in; ``None`` when they say none of it."""
        if self.host_key is not None:
            return SshRefusal.HOST_KEY
        if self.login_refused:
            return SshRefusal.LOGIN
        return SshRefusal.THIS_HOST if self.gave_up_here else None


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
        self._keygen = keygen_beside(ssh.binary)

    @property
    def known_hosts(self) -> Path:
        """The file the speakers' host keys are learnt into and checked against."""
        return self._known_hosts

    def run(self, address: SpeakerAddress, command: str, *, timeout_s: float) -> ShellResult:
        """Run ``command`` on the speaker at ``address``, within ``timeout_s``.

        A speaker whose address is not known to be in ``known_hosts`` is contacted under the
        process-wide first-contact lock, so no two first contacts append to the file at once (argued
        safe without it, not measured; it costs one serial login per new speaker). The lookup in
        ``known_hosts`` and the wait for the lock both count against ``timeout_s``; ssh gets what is
        left.

        Args:
            address: The speaker's address.
            command: The command the speaker's shell runs; the caller has validated its words.
            timeout_s: The longest the whole call may take.

        Returns:
            What the call did. Never raises for a failure: an ssh that cannot be started, or a
            ``known_hosts`` path ssh would misread, ends ``NOT_STARTABLE`` with exit 126 and the
            reason in ``detail``. A call that waited its whole timeout for another speaker's first
            contact, or had none left, ends ``NOT_STARTED`` with exit 124: ssh never started, so
            nothing about the speaker or its link is known. Every result of a call that had to
            wait for another call's first contact has ``waited_for_first_contact`` set.
        """
        if self._problem:
            return _not_started(self._problem)
        deadline = time.monotonic() + timeout_s
        if self._known(address, deadline=deadline):
            return self._call(address, command, deadline=deadline)
        # Only a lock another call holds is a wait: it is what cuts ssh's time short.
        waited = not _FIRST_CONTACT.acquire(blocking=False)
        if waited and not _FIRST_CONTACT.acquire(timeout=_left(deadline)):
            result = _ended_before_ssh(_WAITED)
        else:
            try:
                result = self._call(address, command, deadline=deadline)
            finally:
                _FIRST_CONTACT.release()
        return replace(result, waited_for_first_contact=waited)

    def _known(self, address: SpeakerAddress, *, deadline: float) -> bool:
        # Only a found address is kept: one not found yet is asked again, as its first contact adds it.
        pair = (str(self._known_hosts), address.text)
        with _KNOWN_GUARD:
            if pair in _KNOWN:
                return True
        if not self._listed(address, deadline=deadline):
            return False
        with _KNOWN_GUARD:
            _KNOWN.add(pair)
        return True

    def _listed(self, address: SpeakerAddress, *, deadline: float) -> bool:
        argv = [self._keygen, "-F", address.text, "-f", str(self._known_hosts)]
        try:
            found = self._run(argv, timeout_s=min(KNOWN_HOSTS_CHECK_TIMEOUT_S, _left(deadline)))
        except OSError:
            # An ssh-keygen that cannot start says nothing about the file: the call runs under the lock.
            return False
        return found.end is RunEnd.EXITED and found.returncode == 0

    def _call(self, address: SpeakerAddress, command: str, *, deadline: float) -> ShellResult:
        left = _left(deadline)
        if left <= 0:
            # run_bounded would start ssh only to kill it at once.
            return _ended_before_ssh(_NO_TIME_LEFT)
        argv = self._argv(address.text, command)
        try:
            result = self._run(argv, timeout_s=left)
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
        if _SSH_SAYS_HOST_KEY_CHANGED in result.stderr:
            # The fix rides apart from what failed, so whoever shows the call can keep it whole.
            # Quoted for this platform's shell, so the command pasted forgets the key in the file ssh
            # keeps it in.
            # The ssh-keygen this shell itself runs, beside the configured ssh: the one on PATH may
            # be another installation's, or none.
            forget = pasteable_command([self._keygen, "-R", ip, "-f", str(self._known_hosts)])
            host_key = HostKeyChanged(fix=f"the speaker's ssh host key changed; if it was reset, run: {forget}")
            # Once the owner forgets the key, the next contact is a first contact again.
            with _KNOWN_GUARD:
                _KNOWN.discard((str(self._known_hosts), ip))
            return ShellResult(
                end=result.end,
                returncode=result.returncode,
                stderr_tail=_tail(result.stderr),
                detail=_HOST_KEY_CHANGED_DETAIL,
                host_key=host_key,
            )
        return ShellResult(
            end=result.end,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr_tail=_tail(result.stderr),
            detail=_tail(result.stderr or result.stdout),
            login_refused=_LOGIN_REFUSED.search(result.stderr) is not None,
            gave_up_here=_GAVE_UP_HERE.search(result.stderr) is not None,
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


def keygen_beside(binary: str) -> str:
    """The ``ssh-keygen`` that goes with ``[watchdog.ssh] binary``.

    The one in the same directory when ``binary`` names a path, else ``ssh-keygen`` on ``PATH``, as
    ssh itself is found. Cut at the last ``/`` as text: a path library would drop a leading ``./``
    and so turn ``./ssh`` into a ``PATH`` lookup.

    Args:
        binary: ``[watchdog.ssh] binary``, a name or a path.

    Returns:
        The program asked whether an address is in ``known_hosts``.

    Examples:
        >>> keygen_beside("ssh")
        'ssh-keygen'
        >>> keygen_beside("/opt/openssh/bin/ssh")
        '/opt/openssh/bin/ssh-keygen'
        >>> keygen_beside("./ssh")
        './ssh-keygen'
    """
    directory, slash, _name = binary.rpartition("/")
    return f"{directory}{slash}ssh-keygen"


def _left(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _ended_before_ssh(line: str) -> ShellResult:
    # Its own end, never TIMED_OUT: that reads as ssh cut off mid-login, which a caller may count
    # against the speaker's link, while here nothing reached the speaker. 124 rides beside it as
    # timeout(1) reports a spent bound, so a report showing the number still reads right.
    return ShellResult(end=RunEnd.NOT_STARTED, returncode=TIMED_OUT, stderr_tail=line, detail=line)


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
