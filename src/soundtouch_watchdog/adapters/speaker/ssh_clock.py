"""Set a speaker's clock over ssh: ``ntpd -q -n -p <source>`` run on the speaker.

The ssh call itself, its hardened command line, its ``known_hosts`` and its bounds, is the speaker
shell's (:class:`~.ssh.SpeakerShell`), handed in by the composition root, which builds one shell
for every ssh ``serve`` runs; this module adds the ntpd command and where its time sources come
from. The speaker's address reaches ssh only once it parses as a
:class:`~soundtouch_watchdog.domain.shell.SpeakerAddress`. Every word of the command is a validated setting
(:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings`), this host's default
gateway (digits and dots only) or the configured ``fallback_server``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TimedCommandRunner, run_bounded
from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt
from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress

from .ssh import CANNOT_EXECUTE

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings

    from .ssh import SpeakerShell

__all__ = ["GATEWAY_TIMEOUT_S", "SshClockSetter"]

#: How long ``ip route show default`` may take.
GATEWAY_TIMEOUT_S = 5.0
_GATEWAY = re.compile(r"default via (\d+\.\d+\.\d+\.\d+)", re.ASCII)
_REFUSED_ADDRESS = "the speaker's address is not an IP address in canonical form, so ssh is not given it"


class SshClockSetter:
    """Sets a speaker's clock by running ntpd on it over ssh, one source per call."""

    def __init__(
        self, settings: ClockRepairSettings, *, speaker_shell: SpeakerShell, run: TimedCommandRunner = run_bounded
    ) -> None:
        """Keep the settings, the speaker shell every ssh runs through, and ``run`` for the gateway lookup.

        Args:
            settings: ``[watchdog.repair.clock]``: the servers and the ssh timeout.
            speaker_shell: The speaker shell ``serve`` holds; its login and ``known_hosts`` are its own.
            run: Runs ``ip route show default``; a test replaces it.
        """
        self._settings = settings
        self._shell = speaker_shell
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
        """The configured servers, then this host's default gateway, then ``fallback_server`` if set, each once.

        A name given again in another case is the same host: the first spelling is the one tried.
        """
        gateway = self._gateway()
        fallback = self._settings.fallback_server
        candidates = (*self._settings.ntp_servers, *((gateway,) if gateway else ()), *((fallback,) if fallback else ()))
        first: dict[str, str] = {}
        for candidate in candidates:
            first.setdefault(candidate.casefold(), candidate)
        return tuple(first.values())

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Run ntpd on the speaker at ``ip`` against ``source``, within the ssh timeout.

        Args:
            ip: The speaker's address.
            source: The time server, one of :meth:`sources`.

        Returns:
            The attempt: how the call ended and its exit status, as
            :attr:`~.ssh.ShellResult.end` and :attr:`~.ssh.ShellResult.returncode` say, and one
            line of what it said; for a changed host key, that it changed, and as its ``fix`` the
            sentence naming the command that forgets the old one. An ``ip`` that is no
            :class:`~soundtouch_watchdog.domain.shell.SpeakerAddress` never reaches ssh: it ends
            ``NOT_STARTABLE`` with exit 126.
        """
        try:
            address = SpeakerAddress(ip)
        except ValueError:
            # The value itself stays out of the detail: it went into no command, and it may be anything.
            return ClockSetAttempt(
                source=source, returncode=CANNOT_EXECUTE, detail=_REFUSED_ADDRESS, end=RunEnd.NOT_STARTABLE
            )
        done = self._shell.run(address, f"ntpd -q -n -p {source}", timeout_s=self.call_budget_s)
        fix = None if done.host_key is None else done.host_key.fix
        return ClockSetAttempt(source=source, returncode=done.returncode, detail=done.detail, fix=fix, end=done.end)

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
