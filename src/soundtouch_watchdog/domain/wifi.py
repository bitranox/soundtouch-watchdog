"""The pure Wi-Fi rules: how one probe of a speaker ended, what its ``iw`` output says, and the set.

A probe is one ssh login running :func:`probe_command`: ``iw dev <if> link``, a marker line, then
``iw dev <if> station dump``. This module judges such a call (:func:`classify`), reads its output
(:func:`parse_iw_link`, :func:`parse_station_dump`) and builds the stored row (:func:`build_sample`).
It also holds the types the Wi-Fi set is made of: the interface name (:class:`Interface`), one probed
speaker (:class:`WifiSpeaker`) and the judgement of a speaker's ``/networkInfo`` answer
(:func:`judge_network`). The two answers a store of samples and of the set gives
(:class:`RoundWritten`, :class:`StoredWifiSet`) are here too, shared by every store and its fakes.

Pure: no I/O, no logging. Every function holds at most one probe's output and copies of it (the
speaker shell caps stdout at 64 KiB), so its memory is bounded by that cap, not by the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .shell import SSH_FAILED, RunEnd, SpeakerAddress, SshRefusal

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

__all__ = [
    "ERROR_CHARS",
    "HOUR_S",
    "SET_RETIRE_AFTER_PASSES",
    "SET_RETIRE_AFTER_S",
    "STATION_MARKER",
    "Interface",
    "IwLink",
    "NetworkInfo",
    "NetworkInterface",
    "NetworkJudgement",
    "NetworkState",
    "ProbeResult",
    "RoundWritten",
    "Sample",
    "SshOutcome",
    "StationDump",
    "StoredWifiSet",
    "UnstoredReading",
    "WifiSetEntry",
    "WifiSpeaker",
    "build_sample",
    "classify",
    "excludes",
    "got_in",
    "judge_network",
    "link_key",
    "parse_iw_link",
    "parse_station_dump",
    "probe_command",
    "split_probe_output",
]

#: How long a row of the Wi-Fi set outlives the last pass that saw its speaker, in seconds. A pass
#: sees a speaker the service's device list names, and one that answered; neither for an hour means
#: a speaker that left the site (sold, replaced, a new device id), or one switched off through a
#: service outage, which the first pass it answers in, or is listed again in, adds back. At the
#: default ``site_pass_s`` an hour keeps the sampler probing a departed speaker for about an hour
#: and spans several site passes, so a list missing a speaker for one pass never drops a speaker
#: that answers.
SET_RETIRE_AFTER_S = 3600

#: How many passes in a row must miss a speaker, beside :data:`SET_RETIRE_AFTER_S`, before its row
#: of the set is retired: whichever of the two ends later decides. The hour is wall-clock time, and
#: a wall clock stepped forward past it between two passes (an NTP step, a resumed host) would
#: otherwise retire every speaker that the one pass after the step missed. The count also decides
#: whenever ``site_pass_s`` is over an hour, as two passes then last longer than the hour; at the
#: default ``site_pass_s`` the hour spans six passes, and the count decides only after such a step.
SET_RETIRE_AFTER_PASSES = 2

#: The wall-clock hour Wi-Fi sampling counts in, in seconds: the report's hourly cells and the
#: sampler's hourly retention and warning caps. ``sample_interval_s`` must divide it, so the
#: sampling grid and the hourly cells line up.
HOUR_S = 3600

#: The longest a sample's ``error`` is, in characters, a wait note before ssh's text included. Only
#: a changed host key's fix sentence may be longer: it is kept whole, as a cut command would not paste.
ERROR_CHARS = 200

#: The line the probe echoes between the two ``iw`` calls. Only a session that got in prints it.
STATION_MARKER = "===STATION==="

#: The one accepted shape of an interface name. ``fullmatch``: ``match`` would accept
#: ``wlan0;reboot``, and a ``$`` anchor ``wlan0\n``. ``re.ASCII`` keeps any later ``\d`` ASCII too.
_INTERFACE_NAME = re.compile(r"wlan[0-9]", re.ASCII)

# The iw parsers. ``[ \t]`` instead of ``\s``: ``\s`` crosses a line end, so an empty ``SSID:`` would
# take the next line as its value. Numbers are spelled out, so a ``.`` alone never reaches float().
_LINK_BSSID = re.compile(r"^Connected to ((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})", re.MULTILINE | re.ASCII)
_LINK_SSID = re.compile(r"^[ \t]*SSID:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)
_LINK_FREQ = re.compile(r"^[ \t]*freq:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_SIGNAL = re.compile(r"^[ \t]*signal:[ \t]*(-?[0-9]+)[ \t]*dBm", re.MULTILINE | re.ASCII)
_TX_BITRATE = re.compile(r"^[ \t]*tx bitrate:[ \t]*([0-9]+(?:\.[0-9]+)?)[ \t]*MBit/s", re.MULTILINE | re.ASCII)
_STATION = re.compile(r"^Station ", re.MULTILINE)
_SIGNAL_AVG = re.compile(r"^[ \t]*signal avg:[ \t]*(-?[0-9]+)[ \t]*dBm", re.MULTILINE | re.ASCII)
_RX_BITRATE = re.compile(r"^[ \t]*rx bitrate:[ \t]*([0-9]+(?:\.[0-9]+)?)[ \t]*MBit/s", re.MULTILINE | re.ASCII)
_TX_RETRIES = re.compile(r"^[ \t]*tx retries:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_TX_FAILED = re.compile(r"^[ \t]*tx failed:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_TX_PACKETS = re.compile(r"^[ \t]*tx packets:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_RX_PACKETS = re.compile(r"^[ \t]*rx packets:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_INACTIVE = re.compile(r"^[ \t]*inactive time:[ \t]*([0-9]+)[ \t]*ms", re.MULTILINE | re.ASCII)

_WIFI_CONNECTED = "NETWORK_WIFI_CONNECTED"
_ETHERNET_CONNECTED = "NETWORK_ETHERNET_CONNECTED"


class SshOutcome(StrEnum):
    """How one probe's ssh call ended, as the Wi-Fi rules count it.

    Attributes:
        OK: ssh got in and ``iw`` exited 0: the output describes the link.
        LOST: ssh could not get in or ran out of time: the link is in doubt.
        HOSTKEY: ssh refused because the speaker's host key changed; says nothing about the link.
        REFUSED: the speaker refused ssh's connection (no ssh server listening) or its login (a key
            it does not take); says nothing about the link, as nothing was asked of it.
        UNUSABLE: anything else (no ssh program, output over the cap, a remote ``iw`` that failed);
            says nothing about the link.
    """

    OK = "ok"
    LOST = "lost"
    HOSTKEY = "hostkey"
    REFUSED = "refused"
    UNUSABLE = "unusable"


def _lines(text: str) -> list[str]:
    """Split ``text`` into lines, taking ``\\r\\n``, a lone ``\\r`` and ``\\n`` as line ends."""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _is_marker(line: str) -> bool:
    return line.rstrip(" \t") == STATION_MARKER


def got_in(stdout: str) -> bool:
    """Tell whether the probe's ssh session got in: a line of its stdout is the marker.

    Args:
        stdout: The probe's stdout, as capped by the speaker shell.

    Returns:
        True when one line, its trailing blanks and ``\\r`` dropped, equals :data:`STATION_MARKER`.

    Examples:
        >>> got_in("Not connected.\\r\\n===STATION===\\r\\n")
        True
        >>> got_in("echo ===STATION===")
        False
    """
    return any(_is_marker(line) for line in _lines(stdout))


#: What ssh's own 255 means when it says why; without a reason the speaker did not answer.
_SSH_FAILED_AS: Final[Mapping[SshRefusal, SshOutcome]] = MappingProxyType(
    {SshRefusal.LOGIN: SshOutcome.REFUSED, SshRefusal.THIS_HOST: SshOutcome.UNUSABLE}
)


def classify(
    end: RunEnd,
    returncode: int,
    *,
    got_in: bool,
    refusal: SshRefusal | None = None,
    waited_for_first_contact: bool = False,
) -> SshOutcome:
    """Judge one probe's ssh call.

    ssh passes the remote command's exit status through, so a remote ``iw`` exiting 255 has ssh's
    own number; whether the session got in is therefore read from the marker, not from the status.
    ``lost`` means the link: only an ssh that was started and could not get in counts. A call whose
    ssh never started (``NOT_STARTED``: its time went waiting for another speaker's first contact)
    says nothing about this speaker, so it is ``unusable`` whatever the status beside it. Nor does
    a timeout of a call that first waited for another speaker's first contact: this host cut its
    time short, not the speaker, so it is ``unusable`` too; a quick answer after such a wait (ssh's
    255, any other exit) came from the speaker and keeps its reading. A speaker that refused ssh's
    connection or login answered, so its link carried the answer, but nothing was asked of it: that
    is ``refused``, never ``lost``, so a speaker without ssh does not read as a lost link every minute.

    ========  =======  ===============================================  ==========
    refusal   got in   end and status                                   outcome
    ========  =======  ===============================================  ==========
    HOST_KEY  any      any                                              hostkey
    other     yes      EXITED 0                                         ok
    other     yes      anything else                                    unusable
    LOGIN     no       EXITED 255                                       refused
    THIS_HOST no       EXITED 255                                       unusable
    none      no       EXITED 255                                       lost
    other     no       TIMED_OUT without a wait for another speaker's   lost
                       first contact
    other     no       anything else (TIMED_OUT after such a wait,      unusable
                       OVER_CAP, NOT_STARTABLE, NOT_FOUND,
                       NOT_STARTED, EXITED with another status, 0 too)
    ========  =======  ===============================================  ==========

    Args:
        end: How the runner saw the call end.
        returncode: The call's exit status.
        got_in: Whether stdout holds the marker line (:func:`got_in`).
        refusal: Why ssh's own words say it did not get in; ``None`` when they say none of it.
        waited_for_first_contact: Whether the call waited for another speaker's first ssh contact
            before its ssh started, so ssh had less than the call's timeout.

    Returns:
        The outcome.

    Examples:
        >>> classify(RunEnd.EXITED, 0, got_in=True)
        <SshOutcome.OK: 'ok'>
        >>> classify(RunEnd.EXITED, 255, got_in=True)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.EXITED, 255, got_in=False)
        <SshOutcome.LOST: 'lost'>
        >>> classify(RunEnd.TIMED_OUT, 124, got_in=False)
        <SshOutcome.LOST: 'lost'>
        >>> classify(RunEnd.TIMED_OUT, 124, got_in=False, waited_for_first_contact=True)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.NOT_FOUND, 127, got_in=False)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.NOT_STARTED, 124, got_in=False)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.EXITED, 255, got_in=False, refusal=SshRefusal.HOST_KEY)
        <SshOutcome.HOSTKEY: 'hostkey'>
        >>> classify(RunEnd.EXITED, 255, got_in=False, refusal=SshRefusal.LOGIN)
        <SshOutcome.REFUSED: 'refused'>
        >>> classify(RunEnd.EXITED, 255, got_in=False, refusal=SshRefusal.THIS_HOST)
        <SshOutcome.UNUSABLE: 'unusable'>
    """
    if refusal is SshRefusal.HOST_KEY:
        return SshOutcome.HOSTKEY
    if got_in:
        return SshOutcome.OK if end is RunEnd.EXITED and returncode == 0 else SshOutcome.UNUSABLE
    if end is RunEnd.EXITED and returncode == SSH_FAILED:
        return SshOutcome.LOST if refusal is None else _SSH_FAILED_AS[refusal]
    if end is RunEnd.TIMED_OUT and not waited_for_first_contact:
        return SshOutcome.LOST
    return SshOutcome.UNUSABLE


@dataclass(frozen=True, slots=True)
class Interface:
    """A speaker's Wi-Fi interface name, as the probe may put it in a remote shell command.

    The only constructor parses: the whole value must be ``wlan`` and one ASCII digit. The name
    comes from the speaker's own ``/networkInfo`` answer and ends up in a command a root shell on the
    speaker runs, so anything else is refused, and the refusal names the value's length only.

    Attributes:
        name: The interface name, e.g. ``wlan0``.

    Raises:
        ValueError: ``name`` is not ``wlan`` and one digit 0 to 9.

    Examples:
        >>> Interface("wlan0").name
        'wlan0'
        >>> Interface("wlan0;reboot")
        Traceback (most recent call last):
        ...
        ValueError: Interface refused: not 'wlan' and one digit 0 to 9; the value has 12 characters
    """

    name: str

    def __post_init__(self) -> None:
        """Refuse any name but ``wlan0`` to ``wlan9``."""
        if _INTERFACE_NAME.fullmatch(self.name) is None:
            msg = f"Interface refused: not 'wlan' and one digit 0 to 9; the value has {len(self.name)} characters"
            raise ValueError(msg)


def probe_command(interface: Interface) -> str:
    """Build the one remote command a probe runs.

    Args:
        interface: The speaker's Wi-Fi interface.

    Returns:
        The link view, the marker line, then the station dump.

    Examples:
        >>> probe_command(Interface("wlan0"))
        'iw dev wlan0 link; echo ===STATION===; iw dev wlan0 station dump'
    """
    name = interface.name
    return f"iw dev {name} link; echo {STATION_MARKER}; iw dev {name} station dump"


@dataclass(frozen=True, slots=True, kw_only=True)
class IwLink:
    """What ``iw dev <if> link`` says; a field is None where the output does not carry it.

    Attributes:
        connected: Whether the interface is associated (``Not connected.`` reads False).
        bssid: The access point's BSSID.
        ssid: The network name.
        freq_mhz: The channel's frequency.
        signal_dbm: The signal level.
        tx_bitrate_mbit: The transmit bitrate.
    """

    connected: bool
    bssid: str | None = None
    ssid: str | None = None
    freq_mhz: int | None = None
    signal_dbm: int | None = None
    tx_bitrate_mbit: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StationDump:
    """What ``iw dev <if> station dump`` says of the first station; None where it is absent.

    Attributes:
        signal_dbm: The signal level.
        signal_avg_dbm: The signal level averaged by the driver.
        tx_bitrate_mbit: The transmit bitrate.
        rx_bitrate_mbit: The receive bitrate.
        tx_retries: Transmit retries since association.
        tx_failed: Failed transmits since association.
        tx_packets: Packets sent since association.
        rx_packets: Packets received since association.
        inactive_ms: Milliseconds since the station was last active.
    """

    signal_dbm: int | None = None
    signal_avg_dbm: int | None = None
    tx_bitrate_mbit: float | None = None
    rx_bitrate_mbit: float | None = None
    tx_retries: int | None = None
    tx_failed: int | None = None
    tx_packets: int | None = None
    rx_packets: int | None = None
    inactive_ms: int | None = None


def _text(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(1) if found else None


def _int(pattern: re.Pattern[str], text: str) -> int | None:
    found = _text(pattern, text)
    return int(found) if found is not None else None


def _float(pattern: re.Pattern[str], text: str) -> float | None:
    found = _text(pattern, text)
    return float(found) if found is not None else None


def _normalised(text: str) -> str:
    return "\n".join(_lines(text))


def parse_iw_link(text: str) -> IwLink:
    """Read the output of ``iw dev <if> link``.

    A speaker that is not associated answers ``Not connected.`` and exits 0, so that is a reading,
    not a failure.

    Args:
        text: The link view; ``\\r\\n`` and a lone ``\\r`` are taken as line ends.

    Returns:
        The association, or ``IwLink(connected=False)`` when there is none.

    Examples:
        >>> parse_iw_link("Not connected.")
        IwLink(connected=False, bssid=None, ssid=None, freq_mhz=None, signal_dbm=None, tx_bitrate_mbit=None)
        >>> parse_iw_link("Connected to f0:f0:00:00:00:01 (on wlan0)\\r\\n\\tfreq: 2437\\r\\n").freq_mhz
        2437
    """
    text = _normalised(text)
    bssid = _text(_LINK_BSSID, text)
    if bssid is None:
        return IwLink(connected=False)
    return IwLink(
        connected=True,
        bssid=bssid,
        ssid=_text(_LINK_SSID, text),
        freq_mhz=_int(_LINK_FREQ, text),
        signal_dbm=_int(_SIGNAL, text),
        tx_bitrate_mbit=_float(_TX_BITRATE, text),
    )


def parse_station_dump(text: str) -> StationDump:
    """Read the output of ``iw dev <if> station dump``: the counters the link view lacks.

    A key and its value are parted by a tab, except ``signal:``, which the firmware writes with two
    spaces and a tab; the patterns take any run of blanks. On a station interface the dump lists the
    one access point; with more stations, the first one's values are read.

    Args:
        text: The station dump; ``\\r\\n`` and a lone ``\\r`` are taken as line ends.

    Returns:
        The readings, all None when the dump lists no station.

    Examples:
        >>> parse_station_dump("Station f0:f0:00:00:00:01 (on wlan0)\\n\\ttx failed:\\t2\\n").tx_failed
        2
        >>> parse_station_dump("") == StationDump()
        True
    """
    text = _normalised(text)
    if _STATION.search(text) is None:
        return StationDump()
    return StationDump(
        signal_dbm=_int(_SIGNAL, text),
        signal_avg_dbm=_int(_SIGNAL_AVG, text),
        tx_bitrate_mbit=_float(_TX_BITRATE, text),
        rx_bitrate_mbit=_float(_RX_BITRATE, text),
        tx_retries=_int(_TX_RETRIES, text),
        tx_failed=_int(_TX_FAILED, text),
        tx_packets=_int(_TX_PACKETS, text),
        rx_packets=_int(_RX_PACKETS, text),
        inactive_ms=_int(_INACTIVE, text),
    )


def split_probe_output(stdout: str) -> tuple[str, str]:
    """Cut a probe's stdout at the first marker line.

    Args:
        stdout: The probe's stdout; ``\\r\\n`` and a lone ``\\r`` are taken as line ends.

    Returns:
        The link view (before the marker line) and the station dump (after it), with ``\\n`` line
        ends; the whole output and ``""`` when there is no marker line.

    Examples:
        >>> split_probe_output("Not connected.\\r\\n===STATION===\\r\\n")
        ('Not connected.', '')
    """
    lines = _lines(stdout)
    for index, line in enumerate(lines):
        if _is_marker(line):
            return "\n".join(lines[:index]), "\n".join(lines[index + 1 :])
    return "\n".join(lines), ""


def link_key(bssid: str | None, freq_mhz: int | None) -> str | None:
    """Name the radio a speaker is linked to: the BSSID's last octet and the channel's frequency.

    Args:
        bssid: The access point's BSSID.
        freq_mhz: The frequency.

    Returns:
        ``<last octet>@<MHz>``, or None when either is missing.

    Examples:
        >>> link_key("f0:f0:00:00:00:5f", 5300)
        '5f@5300'
        >>> link_key("f0:f0:00:00:00:5f", None) is None
        True
    """
    if bssid is None or freq_mhz is None:
        return None
    return f"{bssid[-2:]}@{freq_mhz}"


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSpeaker:
    """One speaker the sampler probes.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name, as read on the last site pass.
        address: The address ssh is given.
        interface: The Wi-Fi interface the probe reads.
    """

    device_id: str
    name: str
    address: SpeakerAddress
    interface: Interface


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeResult:
    """What one probe of one speaker found, before it becomes a :class:`Sample`.

    Attributes:
        reachable: Whether port 8090 took a TCP connect within the bound.
        outcome: How the ssh call ended (:func:`classify`).
        stdout: The ssh call's stdout (holds the SSID and the BSSID).
        stderr_tail: The text a sample's ``error`` is taken from: the end of ssh's stderr as one
            line, after a note naming this host's wait for another speaker's first contact when
            the call waited, at most :data:`ERROR_CHARS` in all; for a changed host key the
            shell's fix sentence instead, kept whole.
        took_ms: The probe's wall time.
    """

    reachable: bool
    outcome: SshOutcome
    stdout: str
    stderr_tail: str
    took_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Sample:
    """One speaker at one grid minute: the stored row (design table 4.3, in its order).

    The link and station fields are None unless ``ssh_outcome`` is ``ok``; ``error`` is None when it
    is ``ok``.

    Attributes:
        device_id: The speaker's device id.
        ts: The grid minute, epoch seconds.
        name: The speaker's name.
        ip: The address probed.
        reachable: Whether port 8090 took a TCP connect within the bound.
        ssh_outcome: How the ssh call ended.
        connected: Whether the interface was associated.
        bssid: The access point's BSSID.
        ssid: The network name.
        freq_mhz: The channel's frequency.
        signal_dbm: The signal level, the station dump's or else the link view's.
        signal_avg_dbm: The averaged signal level.
        tx_bitrate_mbit: The transmit bitrate, the station dump's or else the link view's.
        rx_bitrate_mbit: The receive bitrate.
        tx_retries: Transmit retries since association.
        tx_failed: Failed transmits since association.
        tx_packets: Packets sent since association.
        rx_packets: Packets received since association.
        inactive_ms: Milliseconds since the station was last active.
        error: When the outcome is not ``ok``, the end of ssh's stderr as one line, after a note
            naming this host's wait for another speaker's first contact when the call waited, at
            most :data:`ERROR_CHARS` in all; for ``hostkey`` the fix sentence naming the pasteable
            ``ssh-keygen -R`` instead, kept whole.
        took_ms: The probe's wall time.
    """

    device_id: str
    ts: int
    name: str
    ip: str
    reachable: bool
    ssh_outcome: SshOutcome
    connected: bool | None
    bssid: str | None
    ssid: str | None
    freq_mhz: int | None
    signal_dbm: int | None
    signal_avg_dbm: int | None
    tx_bitrate_mbit: float | None
    rx_bitrate_mbit: float | None
    tx_retries: int | None
    tx_failed: int | None
    tx_packets: int | None
    rx_packets: int | None
    inactive_ms: int | None
    error: str | None
    took_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class UnstoredReading:
    """One reading of a stored sample that the store could not hold, so the row has it absent.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name.
        ip: The address probed.
        column: The reading's column (its :class:`Sample` field).
    """

    device_id: str
    name: str
    ip: str
    column: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundWritten:
    """What one round's write stored.

    Attributes:
        inserted: The samples stored.
        ignored: The samples whose speaker and minute were stored already (a clock stepped back):
            the row measured first is kept.
        unstored: The readings of the stored samples that are absent from their row because the
            store cannot hold them (a number past its integer range), in the round's order.
    """

    inserted: int
    ignored: int
    unstored: tuple[UnstoredReading, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredWifiSet:
    """The Wi-Fi speakers the set holds, as the sampler probes them.

    Attributes:
        speakers: The rows marked Wi-Fi whose address and interface parse, by device id.
        skipped: The rows marked Wi-Fi that do not parse (a file changed by hand); the caller
            warns about them, at the rate it chooses.
    """

    speakers: tuple[WifiSpeaker, ...]
    skipped: int


def _prefer[T](first: T | None, fallback: T | None) -> T | None:
    """Take ``first`` unless it is absent.

    The station dump's signal and bitrate win over the link view's: they carry the driver's
    averaging window, and the dump is the only source of the counters anyway.
    """
    return first if first is not None else fallback


def _readings(probe: ProbeResult) -> tuple[IwLink | None, StationDump]:
    """Parse the probe's output, or read nothing when the call says nothing about the link."""
    if probe.outcome is not SshOutcome.OK:
        return None, StationDump()
    link_text, station_text = split_probe_output(probe.stdout)
    return parse_iw_link(link_text), parse_station_dump(station_text)


def build_sample(speaker: WifiSpeaker, *, ts: int, probe: ProbeResult) -> Sample:
    """Build the stored row of one probe.

    Args:
        speaker: The speaker probed.
        ts: The grid minute the round belongs to.
        probe: What the probe found.

    Returns:
        The sample: link and station fields only for an ``ok`` outcome, ``error`` (ssh's stderr
        tail, never stdout) only for any other.
    """
    link, station = _readings(probe)
    seen = link or IwLink(connected=False)
    return Sample(
        device_id=speaker.device_id,
        ts=ts,
        name=speaker.name,
        ip=speaker.address.text,
        reachable=probe.reachable,
        ssh_outcome=probe.outcome,
        connected=None if link is None else link.connected,
        bssid=seen.bssid,
        ssid=seen.ssid,
        freq_mhz=seen.freq_mhz,
        signal_dbm=_prefer(station.signal_dbm, seen.signal_dbm),
        signal_avg_dbm=station.signal_avg_dbm,
        tx_bitrate_mbit=_prefer(station.tx_bitrate_mbit, seen.tx_bitrate_mbit),
        rx_bitrate_mbit=station.rx_bitrate_mbit,
        tx_retries=station.tx_retries,
        tx_failed=station.tx_failed,
        tx_packets=station.tx_packets,
        rx_packets=station.rx_packets,
        inactive_ms=station.inactive_ms,
        error=None if probe.outcome is SshOutcome.OK else probe.stderr_tail,
        took_ms=probe.took_ms,
    )


class NetworkState(StrEnum):
    """What a speaker's ``/networkInfo`` answer says about how it is connected.

    Attributes:
        WIFI: A Wi-Fi interface is connected and its name is accepted: the speaker is sampled.
        WIRED: No Wi-Fi interface is connected, an Ethernet one is: the speaker is not sampled.
        UNANSWERED: No answer: the speaker's row in the set is kept as the last good read left it.
        UNCLEAR: An answer, but neither a usable Wi-Fi link nor a wired one, or a connected Wi-Fi
            interface whose name :class:`Interface` refuses: the speaker is left out, and a row the
            set holds for it is kept as the last good read left it.
    """

    WIFI = "wifi"
    WIRED = "wired"
    UNANSWERED = "unanswered"
    UNCLEAR = "unclear"


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkInterface:
    """One ``<interface>`` of a ``/networkInfo`` answer.

    Attributes:
        kind: The XML ``type`` attribute.
        name: The interface name, as the speaker wrote it (not yet an :class:`Interface`).
        state: The XML ``state`` attribute, e.g. ``NETWORK_WIFI_CONNECTED``.
        ip: The XML ``ipAddress`` attribute.
    """

    kind: str
    name: str
    state: str
    ip: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkInfo:
    """A speaker's ``/networkInfo`` answer, reduced to its interfaces.

    Attributes:
        interfaces: The interfaces, in the answer's order.
    """

    interfaces: tuple[NetworkInterface, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkJudgement:
    """What :func:`judge_network` decided for one speaker.

    Attributes:
        state: How the speaker is connected.
        interface: The Wi-Fi interface to probe: set for ``WIFI``, and for ``WIFI`` only.
        refused_name_length: The length of a connected Wi-Fi interface's refused name, for the
            warning that must not show the name itself; ``UNCLEAR`` only.

    Raises:
        ValueError: ``interface`` does not match ``state`` (:func:`_require_interface_matches`), or
            ``refused_name_length`` is given with a state other than ``UNCLEAR``.
    """

    state: NetworkState
    interface: Interface | None = None
    refused_name_length: int | None = None

    def __post_init__(self) -> None:
        """Refuse a judgement whose fields do not belong to its state."""
        _require_interface_matches(self.state, self.interface)
        if self.refused_name_length is not None and self.state is not NetworkState.UNCLEAR:
            msg = f"a refused name length belongs to an unclear judgement only, not to {self.state.value}"
            raise ValueError(msg)


def _require_interface_matches(state: NetworkState, interface: Interface | None) -> None:
    """Refuse a Wi-Fi state without an interface, and any other state with one.

    Raises:
        ValueError: The interface does not match the state.
    """
    if (state is NetworkState.WIFI) != (interface is not None):
        needs = "needs an interface" if state is NetworkState.WIFI else "takes no interface"
        msg = f"the state {state.value} {needs}"
        raise ValueError(msg)


def _accepted(name: str) -> Interface | None:
    """Parse ``name`` with :class:`Interface`, its only constructor, or None when it refuses."""
    try:
        return Interface(name)
    except ValueError:
        return None


def _wifi_judgement(info: NetworkInfo) -> NetworkJudgement | None:
    """Judge the connected Wi-Fi interfaces: the first accepted name wins over a refused one."""
    names = [item.name for item in info.interfaces if item.state == _WIFI_CONNECTED]
    accepted = [interface for interface in map(_accepted, names) if interface is not None]
    if accepted:
        return NetworkJudgement(state=NetworkState.WIFI, interface=accepted[0])
    if names:
        return NetworkJudgement(state=NetworkState.UNCLEAR, refused_name_length=len(names[0]))
    return None


def judge_network(info: NetworkInfo | None) -> NetworkJudgement:
    """Decide from a speaker's ``/networkInfo`` answer whether the sampler probes it.

    Args:
        info: The parsed answer, or None when the speaker did not answer.

    Returns:
        ``UNANSWERED`` for no answer; ``WIFI`` with the interface for a connected Wi-Fi interface
        whose name is accepted; ``UNCLEAR`` with the name's length for one whose name is refused;
        else ``WIRED`` for a connected Ethernet interface; else ``UNCLEAR``.

    Examples:
        >>> judge_network(None).state
        <NetworkState.UNANSWERED: 'unanswered'>
        >>> wifi = NetworkInterface(kind="WIFI_INTERFACE", name="wlan0", state="NETWORK_WIFI_CONNECTED", ip="")
        >>> judge_network(NetworkInfo(interfaces=(wifi,))).interface
        Interface(name='wlan0')
    """
    if info is None:
        return NetworkJudgement(state=NetworkState.UNANSWERED)
    wifi = _wifi_judgement(info)
    if wifi is not None:
        return wifi
    if any(item.state == _ETHERNET_CONNECTED for item in info.interfaces):
        return NetworkJudgement(state=NetworkState.WIRED)
    return NetworkJudgement(state=NetworkState.UNCLEAR)


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSetEntry:
    """One speaker's line for the Wi-Fi set, as a site pass writes it: one per speaker the pass saw.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name.
        address: The speaker's address, in canonical form, so one address is one value to the set.
        state: How the speaker is connected.
        interface: The Wi-Fi interface to probe: set for ``WIFI``, and for ``WIFI`` only.

    Raises:
        ValueError: ``interface`` does not match ``state``.
    """

    device_id: str
    name: str
    address: SpeakerAddress
    state: NetworkState
    interface: Interface | None

    def __post_init__(self) -> None:
        """Refuse an entry whose interface does not belong to its state."""
        _require_interface_matches(self.state, self.interface)


def excludes(exclude: Collection[str], *, device_id: str, name: str) -> bool:
    """Whether ``[watchdog.wifi] exclude`` names a speaker: its name exactly, its device id in any case.

    A device id is hex, typed by the owner in either case, and the repair command takes it so too;
    a name is the owner's own text, matched as written.

    Args:
        exclude: The exclude list, speaker names and device ids.
        device_id: The speaker's device id.
        name: The speaker's name.

    Returns:
        Whether the speaker is excluded from the Wi-Fi set and from sampling.

    Examples:
        >>> excludes(["f0f000000001"], device_id="F0F000000001", name="Kitchen")
        True
        >>> excludes(["kitchen", "F0F00000000"], device_id="F0F000000001", name="Kitchen")
        False
    """
    folded = device_id.casefold()
    return name in exclude or any(entry.casefold() == folded for entry in exclude)
