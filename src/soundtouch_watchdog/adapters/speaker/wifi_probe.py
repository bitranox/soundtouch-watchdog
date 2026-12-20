"""One Wi-Fi probe of one speaker: a TCP connect to its port, then one ssh ``iw`` call, as one sample.

The TCP test is the one the old sampler and the preset guard make: a connect to port 8090 within
``tcp_timeout_s``, closed at once. The ssh call runs whatever the TCP test said: a speaker whose
port did not answer while ssh got in is a slow minute, and a speaker whose host key changed keeps
its ``reachable`` recorded. The ssh call is one :meth:`SpeakerShell.run
<soundtouch_watchdog.adapters.speaker.ssh.SpeakerShell.run>` of
:func:`~soundtouch_watchdog.domain.wifi.probe_command`; the shell serialises a first contact and
bounds the call in time and output, so the probe adds nothing of its own to either. A call whose
time went waiting for another speaker's first contact never starts ssh: its sample is ``unusable``,
never ``lost``, as nothing reached the speaker. One whose wait left ssh too little time and ended
in a timeout is ``unusable`` too: this host cut its time short, not the speaker's link.

A sample's ``error`` is taken from ssh's stderr tail only, never from stdout or the shell's
``detail`` (which falls back to stdout): stdout carries the SSID and the BSSID. For a changed host
key it is the shell's fix instead: the sentence with the pasteable ``ssh-keygen -R`` naming the
address and the ``known_hosts`` path, kept whole (a cut command would not paste), which the
sampler's daily warning shows. When the call waited for another speaker's first contact and ssh
then ran, the error names that wait first, and the end of ssh's line is cut so the whole stays within
:data:`~soundtouch_watchdog.domain.wifi.ERROR_CHARS`.

Memory: one probe holds at most the shell's output caps (64 KiB of stdout, 16 KiB of stderr) and
the one sample built from them; nothing grows with the number of probes.
"""

from __future__ import annotations

import socket
import time
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.shell import RunEnd
from soundtouch_watchdog.domain.wifi import (
    ERROR_CHARS,
    ProbeResult,
    build_sample,
    classify,
    got_in,
    probe_command,
)

from .reader import SPEAKER_PORT

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.shell import SpeakerAddress
    from soundtouch_watchdog.domain.wifi import Sample, WifiSpeaker

    from .ssh import ShellResult, SpeakerShell

__all__ = ["WifiProbe"]

_WAITED_NOTE = "after waiting for another speaker's first ssh contact: "


class WifiProbe:
    """Probes one speaker's Wi-Fi link: its port, then ``iw`` over ssh."""

    def __init__(
        self,
        speaker_shell: SpeakerShell,
        *,
        tcp_timeout_s: float,
        ssh_timeout_s: float,
        port: int = SPEAKER_PORT,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the shell ssh runs through, the two bounds, the port and the clock ``took_ms`` runs on.

        A probe takes at most ``tcp_timeout_s + ssh_timeout_s``: the two run one after the other.
        """
        self._speaker_shell = speaker_shell
        self._tcp_timeout_s = tcp_timeout_s
        self._ssh_timeout_s = ssh_timeout_s
        self._port = port
        self._monotonic = monotonic

    def probe(self, speaker: WifiSpeaker, *, ts: int) -> Sample:
        """Probe ``speaker`` once and build its sample for the grid minute ``ts``.

        Args:
            speaker: The speaker, its address and its Wi-Fi interface.
            ts: The grid minute the round belongs to, epoch seconds.

        Returns:
            The sample: ``reachable`` from the TCP test, the outcome and the link fields from the
            ssh call, ``took_ms`` the whole probe's wall time, both steps included. Never raises
            for a speaker's failure: a refused or timed-out connect is ``reachable=False``, and the
            shell reports every failure of the ssh call in its result.
        """
        started = self._monotonic()
        reachable = self._port_open(speaker.address)
        result = self._speaker_shell.run(
            speaker.address, probe_command(speaker.interface), timeout_s=self._ssh_timeout_s
        )
        took_ms = round((self._monotonic() - started) * 1000)
        outcome = classify(
            result.end,
            result.returncode,
            host_key_changed=result.host_key_changed,
            got_in=got_in(result.stdout),
            waited_for_first_contact=result.waited_for_first_contact,
        )
        found = ProbeResult(
            reachable=reachable,
            outcome=outcome,
            stdout=result.stdout,
            stderr_tail=_error_line(result),
            took_ms=took_ms,
        )
        return build_sample(speaker, ts=ts, probe=found)

    def _port_open(self, address: SpeakerAddress) -> bool:
        try:
            with socket.create_connection((address.text, self._port), timeout=self._tcp_timeout_s):
                return True
        except OSError:
            # Refused, unreachable and timed out alike: the port did not answer within the bound.
            return False


def _error_line(result: ShellResult) -> str:
    # A changed key's stderr is ssh's banner; the owner needs the command that forgets the key.
    if result.host_key is not None:
        return result.host_key.fix
    # A NOT_STARTED line already says why ssh never ran; any other end of a call that waited names
    # the wait first, as what follows (a timeout above all) came after this host cut its time short.
    if result.waited_for_first_contact and result.end is not RunEnd.NOT_STARTED:
        return _noted(result.stderr_tail)
    return result.stderr_tail


def _noted(tail: str) -> str:
    # The note goes first and stays whole; the cut takes the START of ssh's line, as the shell's own
    # tail does, since ssh and the remote command put the reason at its end.
    line = f"{_WAITED_NOTE}{tail}"
    if len(line) <= ERROR_CHARS:
        return line
    return f"{_WAITED_NOTE}...{tail[-(ERROR_CHARS - len(_WAITED_NOTE) - 3) :]}"
