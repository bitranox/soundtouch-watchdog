"""The pure Wi-Fi rules: how a probe ended, the interface name, the ``iw`` parsers and the sample.

The ``iw`` fixtures under ``tests/fixtures/wifi/`` are re-typed in the exact format of a capture of
``iw dev wlan0 link`` and ``iw dev wlan0 station dump`` taken on a SoundTouch speaker (tabs kept,
including the station dump's ``signal:`` key, which carries two spaces and a tab where every other key
has one tab), with the BSSID moved into the ``f0:f0`` namespace and the SSID replaced by the
placeholder. Two numbers differ from the capture on purpose: the station dump's ``signal`` and ``tx
bitrate`` are not the link view's, so a test can tell which source a sample's value came from.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress, SshRefusal
from soundtouch_watchdog.domain.wifi import (
    STATION_MARKER,
    Interface,
    IwLink,
    NetworkInfo,
    NetworkInterface,
    NetworkJudgement,
    NetworkState,
    ProbeResult,
    SshOutcome,
    StationDump,
    WifiSetEntry,
    WifiSpeaker,
    build_sample,
    classify,
    got_in,
    judge_network,
    link_key,
    parse_iw_link,
    parse_station_dump,
    probe_command,
    split_probe_output,
)

FIXTURES = Path(__file__).parent / "fixtures" / "wifi"
LINK = (FIXTURES / "iw_link_connected.txt").read_text(encoding="utf-8")
NOT_CONNECTED = (FIXTURES / "iw_link_not_connected.txt").read_text(encoding="utf-8")
STATION = (FIXTURES / "iw_station_dump.txt").read_text(encoding="utf-8")
PROBE_STDOUT = f"{LINK}{STATION_MARKER}\n{STATION}"

SPEAKER = WifiSpeaker(
    device_id="F0F000000001", name="Speaker 1", address=SpeakerAddress("192.0.2.5"), interface=Interface("wlan0")
)

# ---------------------------------------------------------------------------------------------- classify

#: The local ends other than a timeout, each with the code reported beside it.
_OTHER_LOCAL_ENDS = [
    (RunEnd.OVER_CAP, 125),
    (RunEnd.NOT_STARTABLE, 126),
    (RunEnd.NOT_FOUND, 127),
    (RunEnd.NOT_STARTED, 124),
]


@pytest.mark.parametrize(
    ("end", "returncode", "expected"),
    [
        (RunEnd.EXITED, 0, SshOutcome.OK),
        (RunEnd.EXITED, 1, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 124, SshOutcome.UNUSABLE),
        # ssh passes the remote command's status through: a remote 255 is not ssh's own 255.
        (RunEnd.EXITED, 255, SshOutcome.UNUSABLE),
        (RunEnd.TIMED_OUT, 124, SshOutcome.UNUSABLE),
        *[(end, code, SshOutcome.UNUSABLE) for end, code in _OTHER_LOCAL_ENDS],
    ],
)
def test_classify_after_getting_in(end: RunEnd, returncode: int, expected: SshOutcome) -> None:
    assert classify(end, returncode, got_in=True) is expected


@pytest.mark.parametrize(
    ("end", "returncode", "expected"),
    [
        (RunEnd.TIMED_OUT, 124, SshOutcome.LOST),
        (RunEnd.EXITED, 255, SshOutcome.LOST),
        (RunEnd.EXITED, 0, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 1, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 124, SshOutcome.UNUSABLE),
        *[(end, code, SshOutcome.UNUSABLE) for end, code in _OTHER_LOCAL_ENDS],
        (RunEnd.NOT_FOUND, 255, SshOutcome.UNUSABLE),
    ],
)
def test_classify_without_getting_in(end: RunEnd, returncode: int, expected: SshOutcome) -> None:
    assert classify(end, returncode, got_in=False) is expected


@pytest.mark.parametrize("returncode", [0, 124, 255])
def test_a_call_whose_ssh_never_started_is_unusable_never_lost(returncode: int) -> None:
    # Its time went waiting for another speaker's first contact: nothing reached this speaker, so
    # nothing is known about its link (lost must mean the link).
    assert classify(RunEnd.NOT_STARTED, returncode, got_in=False) is SshOutcome.UNUSABLE


@pytest.mark.parametrize(
    ("end", "returncode", "was_in", "waited", "expected"),
    [
        # This host cut the call's time short: a timeout after the wait says nothing about the link.
        (RunEnd.TIMED_OUT, 124, False, True, SshOutcome.UNUSABLE),
        # A quick answer after the wait came from the speaker: it keeps its reading.
        (RunEnd.EXITED, 255, False, True, SshOutcome.LOST),
        (RunEnd.EXITED, 0, True, True, SshOutcome.OK),
        (RunEnd.NOT_STARTED, 124, False, True, SshOutcome.UNUSABLE),
        # No wait: a timeout is the link's.
        (RunEnd.TIMED_OUT, 124, False, False, SshOutcome.LOST),
    ],
)
def test_a_call_that_waited_for_another_speaker_s_first_contact(
    end: RunEnd, returncode: int, was_in: bool, waited: bool, expected: SshOutcome
) -> None:
    outcome = classify(end, returncode, got_in=was_in, waited_for_first_contact=waited)
    assert outcome is expected


@pytest.mark.parametrize("end", list(RunEnd))
@pytest.mark.parametrize("returncode", [0, 255])
@pytest.mark.parametrize("was_in", [True, False])
def test_a_changed_host_key_wins_over_everything(end: RunEnd, returncode: int, was_in: bool) -> None:
    assert classify(end, returncode, got_in=was_in, refusal=SshRefusal.HOST_KEY) is SshOutcome.HOSTKEY


def test_a_remote_255_after_the_marker_is_unusable_not_lost() -> None:
    stdout = f"{NOT_CONNECTED}{STATION_MARKER}\n"
    assert classify(RunEnd.EXITED, 255, got_in=got_in(stdout)) is SshOutcome.UNUSABLE


def test_ssh_s_own_255_without_the_marker_is_lost() -> None:
    assert classify(RunEnd.EXITED, 255, got_in=got_in("")) is SshOutcome.LOST


@pytest.mark.parametrize(
    ("end", "returncode", "was_in", "waited", "expected"),
    [
        # ssh's own 255 with its refusal line: the speaker answered and would not let ssh in.
        (RunEnd.EXITED, 255, False, False, SshOutcome.REFUSED),
        (RunEnd.EXITED, 255, False, True, SshOutcome.REFUSED),
        # In, the line came from the remote command: what got in decides.
        (RunEnd.EXITED, 255, True, False, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 0, True, False, SshOutcome.OK),
        # Not ssh's own number: the line cannot be ssh's verdict.
        (RunEnd.EXITED, 1, False, False, SshOutcome.UNUSABLE),
        # A timeout stays the link's, whatever was printed before it.
        (RunEnd.TIMED_OUT, 124, False, False, SshOutcome.LOST),
        (RunEnd.NOT_FOUND, 127, False, False, SshOutcome.UNUSABLE),
    ],
)
def test_a_refused_connection_or_login_is_refused_only_as_ssh_s_own_255(
    end: RunEnd, returncode: int, was_in: bool, waited: bool, expected: SshOutcome
) -> None:
    outcome = classify(end, returncode, got_in=was_in, refusal=SshRefusal.LOGIN, waited_for_first_contact=waited)
    assert outcome is expected


@pytest.mark.parametrize(
    ("end", "returncode", "was_in", "expected"),
    [
        # ssh gave up on this host: that says nothing about the speaker's link.
        (RunEnd.EXITED, 255, False, SshOutcome.UNUSABLE),
        # In, the line came from the remote command: what got in decides.
        (RunEnd.EXITED, 0, True, SshOutcome.OK),
        (RunEnd.EXITED, 255, True, SshOutcome.UNUSABLE),
        (RunEnd.TIMED_OUT, 124, False, SshOutcome.LOST),
    ],
)
def test_an_ssh_that_gave_up_on_this_host_is_no_dropout(
    end: RunEnd, returncode: int, was_in: bool, expected: SshOutcome
) -> None:
    assert classify(end, returncode, got_in=was_in, refusal=SshRefusal.THIS_HOST) is expected


# ------------------------------------------------------------------------------------------------ got_in


@pytest.mark.parametrize(
    "stdout",
    [
        PROBE_STDOUT,
        PROBE_STDOUT.replace("\n", "\r\n"),
        PROBE_STDOUT.replace("\n", "\r"),
        f"{STATION_MARKER}  \t\r\n",
        STATION_MARKER,
    ],
)
def test_got_in_finds_the_marker_line(stdout: str) -> None:
    assert got_in(stdout)


@pytest.mark.parametrize(
    "stdout",
    ["", LINK, f"x{STATION_MARKER}\n", f"{STATION_MARKER} done\n", f"echo {STATION_MARKER}\n", "===STATION==\n"],
)
def test_got_in_refuses_anything_but_the_whole_line(stdout: str) -> None:
    assert not got_in(stdout)


# --------------------------------------------------------------------------------------------- Interface


@pytest.mark.parametrize("name", ["wlan0", "wlan9"])
def test_interface_accepts_wlan_and_one_digit(name: str) -> None:
    assert Interface(name).name == name


_REFUSED_NAMES = ["wlan0;reboot", "wlan0\n", "wlan10", "eth0", "WLAN0", "", "wlan" + chr(0x0662), " wlan0"]


@pytest.mark.parametrize("name", _REFUSED_NAMES, ids=repr)
def test_interface_refuses_anything_else(name: str) -> None:
    with pytest.raises(ValueError, match="Interface") as caught:
        Interface(name)
    # The refusal names the length only: the value would reach a root shell on the speaker.
    assert str(caught.value) == (
        f"Interface refused: not 'wlan' and one digit 0 to 9; the value has {len(name)} characters"
    )


def test_the_probe_command_names_the_interface_and_the_marker() -> None:
    assert probe_command(Interface("wlan1")) == ("iw dev wlan1 link; echo ===STATION===; iw dev wlan1 station dump")


# --------------------------------------------------------------------------------------------- parsers


def test_parse_iw_link_reads_the_association() -> None:
    assert parse_iw_link(LINK) == IwLink(
        connected=True,
        bssid="f0:f0:00:00:00:01",
        ssid="Example-SSID",
        freq_mhz=5520,
        signal_dbm=-19,
        tx_bitrate_mbit=150.0,
    )


@pytest.mark.parametrize("ending", ["\r\n", "\r"], ids=["crlf", "cr"])
def test_parse_iw_link_tolerates_other_line_endings(ending: str) -> None:
    assert parse_iw_link(LINK.replace("\n", ending)) == parse_iw_link(LINK)


@pytest.mark.parametrize("text", [NOT_CONNECTED, NOT_CONNECTED.replace("\n", "\r\n"), ""])
def test_parse_iw_link_not_connected(text: str) -> None:
    assert parse_iw_link(text) == IwLink(connected=False)


def test_parse_iw_link_keeps_absent_fields_none() -> None:
    # An empty SSID line must not swallow the next line as the SSID.
    text = "Connected to f0:f0:00:00:00:02 (on wlan0)\n\tSSID: \n\tfreq: 2437\n"
    assert parse_iw_link(text) == IwLink(connected=True, bssid="f0:f0:00:00:00:02", freq_mhz=2437)


def test_parse_iw_link_ignores_a_malformed_bitrate() -> None:
    text = "Connected to f0:f0:00:00:00:02 (on wlan0)\n\ttx bitrate: . MBit/s\n"
    assert parse_iw_link(text).tx_bitrate_mbit is None


def test_parse_station_dump_reads_the_counters() -> None:
    assert parse_station_dump(STATION) == StationDump(
        signal_dbm=-21,
        signal_avg_dbm=-24,
        tx_bitrate_mbit=135.0,
        rx_bitrate_mbit=65.0,
        tx_retries=3,
        tx_failed=2,
        tx_packets=6507,
        rx_packets=20620,
        inactive_ms=10,
    )


@pytest.mark.parametrize("ending", ["\r\n", "\r"], ids=["crlf", "cr"])
def test_parse_station_dump_tolerates_other_line_endings(ending: str) -> None:
    assert parse_station_dump(STATION.replace("\n", ending)) == parse_station_dump(STATION)


@pytest.mark.parametrize("text", ["", "\n", "\tsignal:  \t-21 dBm\n"])
def test_an_empty_station_dump_reads_nothing(text: str) -> None:
    assert parse_station_dump(text) == StationDump()


def test_split_probe_output_cuts_at_the_marker_line() -> None:
    # The newline that ends the last link line belongs to the marker line, so it is not kept.
    assert split_probe_output(PROBE_STDOUT) == (LINK.removesuffix("\n"), STATION)
    assert split_probe_output(PROBE_STDOUT.replace("\n", "\r\n")) == (LINK.removesuffix("\n"), STATION)


def test_split_probe_output_without_the_marker_keeps_everything_before() -> None:
    assert split_probe_output("Not connected.\r\n") == ("Not connected.\n", "")


@pytest.mark.parametrize(
    ("bssid", "freq_mhz", "expected"),
    [("f0:f0:00:00:00:5f", 5300, "5f@5300"), (None, 5300, None), ("f0:f0:00:00:00:5f", None, None), (None, None, None)],
)
def test_link_key(bssid: str | None, freq_mhz: int | None, expected: str | None) -> None:
    assert link_key(bssid, freq_mhz) == expected


# ---------------------------------------------------------------------------------------------- sample


def _probe(outcome: SshOutcome, stdout: str = PROBE_STDOUT, stderr_tail: str = "") -> ProbeResult:
    return ProbeResult(reachable=True, outcome=outcome, stdout=stdout, stderr_tail=stderr_tail, took_ms=812)


def test_an_ok_sample_takes_station_values_first() -> None:
    sample = build_sample(SPEAKER, ts=1_700_000_040, probe=_probe(SshOutcome.OK))
    assert (sample.device_id, sample.name, sample.ip, sample.ts, sample.took_ms) == (
        "F0F000000001",
        "Speaker 1",
        "192.0.2.5",
        1_700_000_040,
        812,
    )
    assert (sample.reachable, sample.ssh_outcome, sample.connected) == (True, SshOutcome.OK, True)
    assert (sample.bssid, sample.ssid, sample.freq_mhz) == ("f0:f0:00:00:00:01", "Example-SSID", 5520)
    # The station dump carries the averaging window, so its signal and bitrate win over the link view's.
    assert (sample.signal_dbm, sample.tx_bitrate_mbit) == (-21, 135.0)
    assert (sample.signal_avg_dbm, sample.rx_bitrate_mbit, sample.tx_retries, sample.tx_failed) == (-24, 65.0, 3, 2)
    assert (sample.tx_packets, sample.rx_packets, sample.inactive_ms, sample.error) == (6507, 20620, 10, None)


def test_an_ok_sample_falls_back_to_the_link_view() -> None:
    sample = build_sample(SPEAKER, ts=60, probe=_probe(SshOutcome.OK, stdout=f"{LINK}{STATION_MARKER}\n"))
    assert (sample.signal_dbm, sample.tx_bitrate_mbit, sample.signal_avg_dbm) == (-19, 150.0, None)


def test_an_ok_sample_of_a_speaker_not_connected() -> None:
    sample = build_sample(SPEAKER, ts=60, probe=_probe(SshOutcome.OK, stdout=f"{NOT_CONNECTED}{STATION_MARKER}\n"))
    assert (sample.connected, sample.bssid, sample.signal_dbm) == (False, None, None)


@pytest.mark.parametrize("outcome", [SshOutcome.LOST, SshOutcome.HOSTKEY, SshOutcome.UNUSABLE])
def test_a_sample_that_is_not_ok_reads_no_link(outcome: SshOutcome) -> None:
    sample = build_sample(SPEAKER, ts=60, probe=_probe(outcome, stderr_tail="Connection timed out"))
    assert sample.ssh_outcome is outcome
    assert sample.error == "Connection timed out"
    link_fields = (sample.connected, sample.bssid, sample.ssid, sample.freq_mhz, sample.signal_dbm)
    assert link_fields == (None, None, None, None, None)
    station_fields = (sample.tx_bitrate_mbit, sample.tx_failed, sample.rx_packets, sample.inactive_ms)
    assert station_fields == (None, None, None, None)


def test_the_error_is_never_taken_from_stdout() -> None:
    # stdout holds the SSID and the BSSID; only ssh's stderr may become the stored error.
    sample = build_sample(SPEAKER, ts=60, probe=_probe(SshOutcome.UNUSABLE, stdout=PROBE_STDOUT))
    assert sample.error in {"", None}
    assert "Example-SSID" not in (sample.error or "")
    assert sample.ssid is None


# ----------------------------------------------------------------------------------------- the set


def _iface(name: str, state: str, kind: str = "WIFI_INTERFACE") -> NetworkInterface:
    return NetworkInterface(kind=kind, name=name, state=state, ip="192.0.2.5")


_ETH_DOWN = _iface("eth0", "NETWORK_ETHERNET_DISCONNECTED", "ETHERNET_INTERFACE")
_ETH_UP = _iface("eth0", "NETWORK_ETHERNET_CONNECTED", "ETHERNET_INTERFACE")
_WLAN0_UP = _iface("wlan0", "NETWORK_WIFI_CONNECTED")
_WLAN0_DOWN = _iface("wlan0", "NETWORK_WIFI_DISCONNECTED")
_WLAN1_DOWN = _iface("wlan1", "NETWORK_WIFI_DISCONNECTED")


def test_no_answer_is_unanswered() -> None:
    judgement = judge_network(None)
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (
        NetworkState.UNANSWERED,
        None,
        None,
    )


def test_a_connected_wifi_interface_is_wifi() -> None:
    judgement = judge_network(NetworkInfo(interfaces=(_ETH_DOWN, _WLAN0_UP, _WLAN1_DOWN)))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (
        NetworkState.WIFI,
        Interface("wlan0"),
        None,
    )


def test_a_connected_wifi_interface_with_a_refused_name_is_unclear() -> None:
    judgement = judge_network(NetworkInfo(interfaces=(_iface("wlan0;reboot", "NETWORK_WIFI_CONNECTED"),)))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (NetworkState.UNCLEAR, None, 12)


def test_a_connected_ethernet_interface_is_wired() -> None:
    judgement = judge_network(NetworkInfo(interfaces=(_ETH_UP, _WLAN0_DOWN)))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (NetworkState.WIRED, None, None)


@pytest.mark.parametrize("interfaces", [(), (_ETH_DOWN, _WLAN0_DOWN, _WLAN1_DOWN)], ids=["none", "all-down"])
def test_an_answer_with_nothing_connected_is_unclear(interfaces: tuple[NetworkInterface, ...]) -> None:
    judgement = judge_network(NetworkInfo(interfaces=interfaces))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (NetworkState.UNCLEAR, None, None)


# --- a state and its interface: only the pairs that mean something can be built -----------------

#: Every state with the interface it may not carry: Wi-Fi without one, any other state with one.
_MISMATCHED = [
    pytest.param(NetworkState.WIFI, None, id="wifi-without-an-interface"),
    pytest.param(NetworkState.WIRED, Interface("wlan0"), id="wired-with-an-interface"),
    pytest.param(NetworkState.UNANSWERED, Interface("wlan0"), id="unanswered-with-an-interface"),
    pytest.param(NetworkState.UNCLEAR, Interface("wlan0"), id="unclear-with-an-interface"),
]


@pytest.mark.parametrize(("state", "interface"), _MISMATCHED)
def test_a_set_entry_refuses_an_interface_its_state_does_not_match(
    state: NetworkState, interface: Interface | None
) -> None:
    with pytest.raises(ValueError, match="interface"):
        WifiSetEntry(
            device_id="F0F000000001",
            name="Speaker 1",
            address=SpeakerAddress("192.0.2.11"),
            state=state,
            interface=interface,
        )


@pytest.mark.parametrize(("state", "interface"), _MISMATCHED)
def test_a_judgement_refuses_an_interface_its_state_does_not_match(
    state: NetworkState, interface: Interface | None
) -> None:
    with pytest.raises(ValueError, match="interface"):
        NetworkJudgement(state=state, interface=interface)


@pytest.mark.parametrize("state", [NetworkState.WIFI, NetworkState.WIRED, NetworkState.UNANSWERED])
def test_a_judgement_refuses_a_refused_name_length_unless_unclear(state: NetworkState) -> None:
    interface = Interface("wlan0") if state is NetworkState.WIFI else None
    with pytest.raises(ValueError, match="refused name"):
        NetworkJudgement(state=state, interface=interface, refused_name_length=12)
