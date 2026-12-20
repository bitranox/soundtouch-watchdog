"""How a command run on this host ended, and the speaker address ssh may be given.

Pure values shared by the runners that start programs (``adapters/process.py``), the speaker shell
that runs ssh (``adapters/speaker/ssh.py``) and the rules that judge what such a call means (the
clock repair's "did ssh get in"). A runner's exit code alone cannot say how a call ended: ssh
passes the remote command's own status through, so a remote 127 has the same number as "no ssh
program here". :class:`RunEnd` says it apart from that number, defined once, here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv6Address, ip_address

__all__ = ["SSH_FAILED", "RunEnd", "SpeakerAddress"]

#: ssh's own exit status when it could not connect or log in. A remote command's own 255 reads the
#: same, since ssh passes the remote status through: a caller that must tell them apart needs a
#: sign that the session got in (the Wi-Fi probe's marker line).
SSH_FAILED = 255


class RunEnd(StrEnum):
    """How one run of a program ended, as the runner that started it saw it.

    Attributes:
        EXITED: The program ran to its end; its exit code is its own (for ssh: ssh's own 255, or the
            remote command's status, which ssh passes through).
        TIMED_OUT: The runner cut it off at its time bound.
        OVER_CAP: The runner killed it for printing past a cap on its output.
        NOT_STARTABLE: The program exists but could not be started (no execute bit, a directory,
            an ``execve`` refusal), or the caller refused to start it.
        NOT_FOUND: No such program.
        NOT_STARTED: ssh was never started: the call's time went before it could (a wait for
            another speaker's first ssh contact, or a ``known_hosts`` lookup that used it up). A
            local end of its own, never a timeout of ssh: nothing reached the speaker.
    """

    EXITED = "exited"
    TIMED_OUT = "timed-out"
    OVER_CAP = "over-cap"
    NOT_STARTABLE = "not-startable"
    NOT_FOUND = "not-found"
    NOT_STARTED = "not-started"


@dataclass(frozen=True, slots=True)
class SpeakerAddress:
    """A speaker's IP address as ssh may be given it: ``user@<text>`` and ``ssh-keygen -R <text>``.

    The only constructor parses: the text must be an IP address ``ipaddress`` accepts, written in
    its canonical form, with no IPv6 scope id. A value starting with ``-`` would reach ssh as an
    option, a blank or a newline as a second word, and a scope id is free text after the ``%``;
    the canonical form makes one address one spelling, as ``known_hosts`` keys it.

    Attributes:
        text: The address, exactly as ssh is given it.

    Raises:
        ValueError: ``text`` is no IP address, carries a scope id or is not in canonical form;
            the message shows the value only as its ``repr``.

    Examples:
        >>> SpeakerAddress("192.0.2.5").text
        '192.0.2.5'
        >>> SpeakerAddress("2001:db8::5").text
        '2001:db8::5'
        >>> SpeakerAddress("-oProxyCommand=x")
        Traceback (most recent call last):
        ...
        ValueError: not an IP address: '-oProxyCommand=x'
        >>> SpeakerAddress("2001:DB8::5")
        Traceback (most recent call last):
        ...
        ValueError: not an IP address in canonical form: '2001:DB8::5'
    """

    text: str

    def __post_init__(self) -> None:
        """Refuse any text ssh must not be given as a speaker's address."""
        try:
            parsed = ip_address(self.text)
        except ValueError:
            # ipaddress's own message repeats the value with str(), not repr(): a newline would show.
            msg = f"not an IP address: {self.text!r}"
            raise ValueError(msg) from None
        if isinstance(parsed, IPv6Address) and parsed.scope_id is not None:
            msg = f"an IPv6 scope id is not taken: {self.text!r}"
            raise ValueError(msg)
        if str(parsed) != self.text:
            msg = f"not an IP address in canonical form: {self.text!r}"
            raise ValueError(msg)
