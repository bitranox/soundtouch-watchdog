"""Set a speaker's clock over ssh: ``ntpd -q -n -p <source>`` run on the speaker.

The ssh call itself, its hardened command line, its ``known_hosts`` and its bounds, is the speaker
shell's (:class:`~.ssh.SpeakerShell`); this module adds the ntpd command and where its time sources
come from. Every word of that command is a validated setting
(:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings`), this host's default
gateway (digits and dots only) or the configured ``fallback_server``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TimedCommandRunner, run_bounded
from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt

from .ssh import SpeakerShell

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings

__all__ = ["GATEWAY_TIMEOUT_S", "SshClockSetter"]

#: How long ``ip route show default`` may take.
GATEWAY_TIMEOUT_S = 5.0
_GATEWAY = re.compile(r"default via (\d+\.\d+\.\d+\.\d+)", re.ASCII)


class SshClockSetter:
    """Sets a speaker's clock by running ntpd on it over ssh, one source per call."""

    def __init__(
        self,
        settings: ClockRepairSettings,
        *,
        ssh: SshSettings,
        state_dir: Path,
        run: TimedCommandRunner = run_bounded,
    ) -> None:
        """Keep the settings, a speaker shell logging in as ``ssh`` says, and ``run``, which a test replaces.

        Raises:
            ValueError: ssh would read the ``known_hosts`` in ``state_dir`` as another path
                (:func:`~.ssh.known_hosts_problem`); the settings refuse such a state directory first.
        """
        self._settings = settings
        self._shell = SpeakerShell(ssh, state_dir=state_dir, run=run)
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
            time, 125 when it printed past its cap, 126 when it could not be started, 127 when no
            such program exists; otherwise the remote command's own) and one line
            of what it said; for a changed host key, that it changed, and as its ``fix`` the
            sentence naming the command that forgets the old one.
        """
        done = self._shell.run(ip, f"ntpd -q -n -p {source}", timeout_s=self.call_budget_s)
        return ClockSetAttempt(source=source, returncode=done.returncode, detail=done.detail, fix=done.fix)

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
