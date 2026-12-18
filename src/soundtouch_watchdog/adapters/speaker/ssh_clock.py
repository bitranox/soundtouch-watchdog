"""Set a speaker's clock over ssh: ``ntpd -q -n -p <source>`` run as the speaker's root.

The speakers run OpenSSH 6.6, which offers only ``ssh-rsa`` host keys and lets root in with no
password, so the command line re-enables ``ssh-rsa``, never prompts (``BatchMode``) and reads no
user ssh configuration (``-F /dev/null``). A speaker's host key is learnt on first contact into a
``known_hosts`` beside the state file and checked from then on; ssh reads that path in a quoted
option value, so a state directory ssh would read as something else is refused
(:func:`known_hosts_problem`). ``ConnectTimeout`` covers only the connect and the banner, so a
speaker that stalls later is cut off by the keep-alives and, at the latest, by the subprocess
timeout.

Every word on the command line is a validated setting
(:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings` and
:class:`~soundtouch_watchdog.adapters.config.watchdog.SshSettings`), the speaker's address, this
host's default gateway (digits and dots only) or the configured ``fallback_server``; the last word
is run by the speaker's shell.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_command
from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt
from soundtouch_watchdog.domain.text import strip_control_characters

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings
    from soundtouch_watchdog.application.install_ports import CommandResult

__all__ = ["CANNOT_EXECUTE", "GATEWAY_TIMEOUT_S", "SshClockSetter", "known_hosts_problem"]

#: How long ``ip route show default`` may take.
GATEWAY_TIMEOUT_S = 5.0
#: The exit status of an attempt whose ssh could not be started at all (as a shell reports a file
#: it cannot execute).
CANNOT_EXECUTE = 126
_GATEWAY = re.compile(r"default via (\d+\.\d+\.\d+\.\d+)", re.ASCII)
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


class SshClockSetter:
    """Sets a speaker's clock by running ntpd on it over ssh, one source per call."""

    def __init__(
        self,
        settings: ClockRepairSettings,
        *,
        ssh: SshSettings,
        state_dir: Path,
        run: TimedCommandRunner = run_command,
    ) -> None:
        """Keep the settings, the ssh login, the ``known_hosts`` in ``state_dir``, and ``run``, which a test replaces.

        Raises:
            ValueError: ssh would read the ``known_hosts`` path as another one
                (:func:`known_hosts_problem`); the settings refuse such a state directory first.
        """
        problem = known_hosts_problem(state_dir)
        if problem:
            raise ValueError(problem)
        self._settings = settings
        self._ssh = ssh
        self._known_hosts = state_dir / "known_hosts"
        self._run = run

    @property
    def call_budget_s(self) -> float:
        """The ssh timeout: the longest one :meth:`set_from` takes."""
        return float(self._settings.ssh_timeout_s)

    @property
    def sources_budget_s(self) -> float:
        """The gateway lookup's timeout: the longest :meth:`sources` takes."""
        return GATEWAY_TIMEOUT_S

    def sources(self) -> tuple[str, ...]:
        """The configured servers, then this host's default gateway, then ``fallback_server`` if set, each once."""
        gateway = self._gateway()
        fallback = self._settings.fallback_server
        candidates = (*self._settings.ntp_servers, *((gateway,) if gateway else ()), *((fallback,) if fallback else ()))
        return tuple(dict.fromkeys(candidates))

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Run ntpd on the speaker at ``ip`` against ``source``, within the ssh timeout.

        Args:
            ip: The speaker's address.
            source: The time server, one of :meth:`sources`.

        Returns:
            The attempt: ssh's exit status (255 when it could not get in, 124 when it ran out of
            time, 126 when it could not be started) and one line of what it said; for a changed
            host key, that it changed, and as its ``fix`` the sentence naming the command that
            forgets the old one.
        """
        argv = self._argv(ip, source)
        try:
            result = self._run(argv, timeout_s=self.call_budget_s)
        except OSError as error:
            # [watchdog.ssh] binary is free-form: a directory, a file without the execute bit or one execve
            # cannot run raises here, and a set_from never raises for a failure.
            detail = _tail(f"{argv[0]}: cannot be started: {_reason(error)}")
            return ClockSetAttempt(source=source, returncode=CANNOT_EXECUTE, detail=detail)
        return self._attempt(ip, source, result)

    def _argv(self, ip: str, source: str) -> list[str]:
        # Quoted: ssh splits an unquoted value at a blank, and accept-new then writes the key to a
        # file named by the path's first word.
        options = (*_SSH_OPTIONS, f'UserKnownHostsFile="{self._known_hosts}"', "LogLevel=ERROR")
        return [
            self._ssh.binary,
            "-F",
            "/dev/null",
            *(word for option in options for word in ("-o", option)),
            f"{self._ssh.user}@{ip}",
            f"ntpd -q -n -p {source}",
        ]

    def _attempt(self, ip: str, source: str, result: CommandResult) -> ClockSetAttempt:
        if _HOST_KEY_CHANGED in result.stderr:
            # The fix rides apart from what failed, so whoever shows the attempt can keep it whole.
            # Quoted for this platform's shell, so the command pasted forgets the key in the file ssh
            # keeps it in.
            forget = pasteable_command(["ssh-keygen", "-R", ip, "-f", str(self._known_hosts)])
            fix = f"the speaker's ssh host key changed; if it was reset, run: {forget}"
            return ClockSetAttempt(source=source, returncode=result.returncode, detail=_KEY_CHANGED, fix=fix)
        return ClockSetAttempt(
            source=source, returncode=result.returncode, detail=_tail(result.stderr or result.stdout)
        )

    def _gateway(self) -> str | None:
        try:
            result = self._run(["ip", "route", "show", "default"], timeout_s=GATEWAY_TIMEOUT_S)
        except OSError:
            # An ip on PATH that cannot be started tells no more about the gateway than a missing one.
            return None
        if result.returncode != 0:
            return None
        found = _GATEWAY.search(result.stdout)
        return found.group(1) if found else None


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


def _reason(error: OSError) -> str:
    # The errno's text alone: str(error) would repeat the path, which the detail already names.
    return error.strerror or type(error).__name__


def _tail(text: str) -> str:
    # One line: whitespace runs (newlines included) collapse to one blank, and the END is kept,
    # where ssh and ntpd put the reason.
    line = strip_control_characters(" ".join(text.split()))
    return line if len(line) <= _DETAIL_LIMIT else "..." + line[-(_DETAIL_LIMIT - 3) :]
