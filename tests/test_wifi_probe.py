"""One Wi-Fi probe of one speaker: a TCP connect to its port, then one ssh ``iw`` call, as one sample.

Everything the probe meets is real: a listening socket and a closed port on 127.0.0.1, and
``#!/bin/sh`` stand-ins named ``ssh`` and ``ssh-keygen`` in one ``tmp_path``, run by the speaker
shell's own runner. The stand-in ``ssh-keygen`` exits 0, so every address reads as known and no
first-contact lock is taken, except in the two tests of two first contacts on one shell. One test
steps the probe's clock from inside the shell's runner, the seam the shell offers for it, so the
probe's wall time is exact rather than measured.
"""

from __future__ import annotations

import shlex
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from ssh_stand_in import KEY_CHANGED, write_program

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.serve import SteppedMonotonic
from soundtouch_watchdog.adapters.process import NO_ENV_OVERRIDES, TimedCommandRunner, run_bounded
from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
from soundtouch_watchdog.adapters.speaker.wifi_probe import WifiProbe
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import STATION_MARKER, Interface, SshOutcome, WifiSpeaker

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from soundtouch_watchdog.application.install_ports import CommandResult
    from soundtouch_watchdog.application.ports import WifiProber
    from soundtouch_watchdog.domain.wifi import Sample

pytestmark = pytest.mark.os_linux

FIXTURES = Path(__file__).parent / "fixtures" / "wifi"
LINK = (FIXTURES / "iw_link_connected.txt").read_text(encoding="utf-8").rstrip("\n") + "\n"
STATION = (FIXTURES / "iw_station_dump.txt").read_text(encoding="utf-8")
LOOPBACK = SpeakerAddress("127.0.0.1")
#: A TEST-NET-1 address: no host answers there, so a connect waits out its bound (or fails at once).
NOWHERE = SpeakerAddress("192.0.2.1")
TS = 1_765_000_020


def _speaker(address: SpeakerAddress = LOOPBACK) -> WifiSpeaker:
    return WifiSpeaker(device_id="F0F0000000A1", name="Speaker 1", address=address, interface=Interface("wlan0"))


@pytest.fixture
def listening() -> Iterator[int]:
    """A port on 127.0.0.1 that takes a TCP connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        yield int(server.getsockname()[1])


@pytest.fixture
def closed() -> int:
    """A port on 127.0.0.1 that was just free: a connect to it is refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _ssh(tmp_path: Path, body: str) -> SshSettings:
    # The keygen beside the ssh says every address is in known_hosts: no first-contact lock.
    write_program(tmp_path / "ssh", body)
    write_program(tmp_path / "ssh-keygen", "exit 0")
    return SshSettings(binary=str(tmp_path / "ssh"))


def _prints(tmp_path: Path, stdout: str, *, code: int = 0, stderr: str = "") -> SshSettings:
    # The output is cat from files: the stand-in prints it byte for byte, whatever it holds.
    (tmp_path / "stdout.txt").write_text(stdout, encoding="utf-8")
    (tmp_path / "stderr.txt").write_text(stderr, encoding="utf-8")
    out, err = shlex.quote(str(tmp_path / "stdout.txt")), shlex.quote(str(tmp_path / "stderr.txt"))
    return _ssh(tmp_path, f"cat {out}\ncat {err} >&2\nexit {code}")


def _probe(
    tmp_path: Path,
    ssh: SshSettings,
    *,
    port: int,
    speaker: WifiSpeaker | None = None,
    tcp_timeout_s: float = 3.0,
    ssh_timeout_s: float = 10.0,
) -> Sample:
    probe = WifiProbe(
        SpeakerShell(ssh, state_dir=tmp_path), tcp_timeout_s=tcp_timeout_s, ssh_timeout_s=ssh_timeout_s, port=port
    )
    return probe.probe(speaker or _speaker(), ts=TS)


def test_a_probe_that_got_in_reads_every_link_and_station_field(tmp_path: Path, listening: int) -> None:
    sample = _probe(tmp_path, _prints(tmp_path, f"{LINK}{STATION_MARKER}\n{STATION}"), port=listening)
    assert (sample.device_id, sample.ts, sample.name, sample.ip) == ("F0F0000000A1", TS, "Speaker 1", "127.0.0.1")
    assert (sample.reachable, sample.ssh_outcome, sample.error) == (True, SshOutcome.OK, None)
    assert (sample.connected, sample.bssid, sample.ssid, sample.freq_mhz) == (
        True,
        "f0:f0:00:00:00:01",
        "Example-SSID",
        5520,
    )
    # Signal and bitrate are the station dump's, which wins over the link view's -19 and 150.0.
    assert (sample.signal_dbm, sample.signal_avg_dbm, sample.tx_bitrate_mbit, sample.rx_bitrate_mbit) == (
        -21,
        -24,
        135.0,
        65.0,
    )
    assert (sample.tx_retries, sample.tx_failed, sample.tx_packets, sample.rx_packets, sample.inactive_ms) == (
        3,
        2,
        6507,
        20620,
        10,
    )
    assert sample.took_ms >= 0


def test_ssh_still_runs_when_the_port_is_closed_and_the_minute_is_slow(tmp_path: Path, closed: int) -> None:
    # Slow is ssh in while port 8090 did not answer: the TCP result must not decide whether ssh runs.
    sample = _probe(tmp_path, _prints(tmp_path, f"{LINK}{STATION_MARKER}\n{STATION}"), port=closed)
    assert (sample.reachable, sample.ssh_outcome, sample.ssid, sample.tx_failed) == (
        False,
        SshOutcome.OK,
        "Example-SSID",
        2,
    )


@pytest.mark.parametrize(
    ("stdout", "outcome"),
    [
        # In, then the remote iw failed with the number ssh uses for itself: the link is unknown (D-5).
        (f"{STATION_MARKER}\n", SshOutcome.UNUSABLE),
        # Never in: the link is in doubt.
        ("", SshOutcome.LOST),
    ],
)
def test_exit_255_is_lost_only_when_ssh_never_got_in(
    tmp_path: Path, listening: int, stdout: str, outcome: SshOutcome
) -> None:
    timed_out = "ssh: connect to host 127.0.0.1 port 22: Connection timed out"
    sample = _probe(tmp_path, _prints(tmp_path, stdout, code=255, stderr=f"{timed_out}\n"), port=listening)
    assert (sample.ssh_outcome, sample.error, sample.reachable) == (outcome, timed_out, True)
    assert (sample.connected, sample.bssid, sample.tx_failed) == (None, None, None)


@pytest.mark.parametrize(
    "line",
    [
        "ssh: connect to host 127.0.0.1 port 22: Connection refused",
        "root@127.0.0.1: Permission denied (publickey).",
    ],
)
def test_a_refused_connection_or_login_is_refused_never_lost(tmp_path: Path, listening: int, line: str) -> None:
    sample = _probe(tmp_path, _prints(tmp_path, "", code=255, stderr=f"{line}\n"), port=listening)
    assert (sample.ssh_outcome, sample.error, sample.reachable) == (SshOutcome.REFUSED, line, True)
    assert (sample.connected, sample.bssid, sample.tx_failed) == (None, None, None)


def _real_ssh(tmp_path: Path, *options: str) -> SshSettings:
    # This host's OpenSSH client, given the extra options first (ssh keeps the first value it reads
    # for an option, so these win over the shell's own), and the keygen stand-in: no first contact.
    ssh = shutil.which("ssh")
    if ssh is None:
        pytest.skip("no ssh client on this host")
    words = " ".join(shlex.quote(word) for word in options)
    return _ssh(tmp_path, f'exec {shlex.quote(ssh)} {words} "$@"')


@pytest.fixture
def refusing_sshd(tmp_path: Path) -> Iterator[int]:
    """A real sshd on 127.0.0.1, run as this user, that takes no login: every key is refused."""
    sshd, keygen = Path("/usr/sbin/sshd"), shutil.which("ssh-keygen")
    if not sshd.exists() or keygen is None:
        pytest.skip("no OpenSSH server or ssh-keygen on this host")
    home = tmp_path / "sshd"
    home.mkdir()
    subprocess.run(  # noqa: S603 - fixed argv: ssh-keygen, a temp path, no shell
        [keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(home / "host_key")], check=True, timeout=30
    )
    config = home / "sshd_config"
    config.write_text(
        f"ListenAddress 127.0.0.1\nHostKey {home / 'host_key'}\nPidFile none\nUsePAM no\n"
        "AuthorizedKeysFile none\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n",
        encoding="utf-8",
    )
    port = _free_port()
    server = subprocess.Popen(  # noqa: S603 - fixed argv: sshd, a temp config, no shell
        [str(sshd), "-D", "-e", "-f", str(config), "-p", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_banner(port)
        yield port
    finally:
        server.terminate()
        server.wait(timeout=10)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_for_banner(port: int) -> None:
    # Up when it answers with its version line; a bound socket alone could still be starting.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as client:
                if client.recv(4).startswith(b"SSH-"):
                    return
        except OSError:
            pass
        time.sleep(0.05)
    pytest.fail("the test sshd did not answer within 10 s")


def test_real_ssh_to_a_closed_port_is_refused(tmp_path: Path, listening: int, closed: int) -> None:
    sample = _probe(tmp_path, _real_ssh(tmp_path, "-p", str(closed)), port=listening)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.REFUSED, True)
    assert sample.error == f"ssh: connect to host 127.0.0.1 port {closed}: Connection refused"


def test_real_ssh_whose_login_a_real_sshd_refuses_is_refused(
    tmp_path: Path, listening: int, refusing_sshd: int
) -> None:
    sample = _probe(tmp_path, _real_ssh(tmp_path, "-p", str(refusing_sshd)), port=listening)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.REFUSED, True)
    assert (sample.error or "").endswith(": Permission denied (publickey).")


def test_real_ssh_to_a_host_that_does_not_answer_stays_lost(tmp_path: Path) -> None:
    # TEST-NET-1: ssh's own connect timeout (or an unreachable network at once), exit 255: the link.
    ssh = _real_ssh(tmp_path, "-o", "ConnectTimeout=1")
    sample = _probe(tmp_path, ssh, port=8090, speaker=_speaker(NOWHERE), tcp_timeout_s=0.5)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.LOST, False)


def test_the_stored_error_never_holds_what_the_speaker_printed_on_stdout(tmp_path: Path, listening: int) -> None:
    stdout = "Connected to f0:f0:00:00:00:01 (on wlan0)\n\tSSID: Example-SSID\n"
    sample = _probe(tmp_path, _prints(tmp_path, stdout, code=1), port=listening)
    assert sample.ssh_outcome is SshOutcome.UNUSABLE
    assert "Example-SSID" not in (sample.error or "")
    assert "f0:f0" not in (sample.error or "")
    assert sample.error == ""


@pytest.mark.parametrize("port_open", [True, False])
def test_a_changed_host_key_is_hostkey_and_the_port_is_still_measured(
    tmp_path: Path, listening: int, closed: int, *, port_open: bool
) -> None:
    ssh = _prints(tmp_path, "", code=255, stderr=KEY_CHANGED)
    sample = _probe(tmp_path, ssh, port=listening if port_open else closed)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.HOSTKEY, port_open)
    # The error is the shell's fix, the pasteable command that forgets the old key, not ssh's banner.
    # It names the ssh-keygen the shell runs, the one beside the configured ssh.
    forget = shlex.join([str(tmp_path / "ssh-keygen"), "-R", "127.0.0.1", "-f", str(tmp_path / "known_hosts")])
    assert sample.error == f"the speaker's ssh host key changed; if it was reset, run: {forget}"


def test_a_stalled_ssh_is_lost_at_its_bound(tmp_path: Path, listening: int) -> None:
    started = time.monotonic()
    sample = _probe(tmp_path, _ssh(tmp_path, "exec sleep 60"), port=listening, tcp_timeout_s=1.0, ssh_timeout_s=1.0)
    elapsed = time.monotonic() - started
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.LOST, True)
    # The whole probe: a connect that answered at once plus the ssh bound, with room for the stand-ins.
    assert elapsed < 1.0 + 1.0 + 1.0
    # The probe's wall time takes in the ssh call, which ran its whole second.
    assert sample.took_ms >= 900


#: A second loopback address, so two speakers are two addresses for the first-contact lock.
LOOPBACK_2 = SpeakerAddress("127.0.0.2")


def _started(log: Path, line: str) -> None:
    for _ in range(100):
        if log.exists() and line in log.read_text(encoding="utf-8").splitlines():
            return
        time.sleep(0.05)


def _second_while_first_holds(
    tmp_path: Path, listening: int, *, second_timeout_s: float
) -> tuple[Sample, Sample, float, list[str]]:
    # Both speakers are unknown to known_hosts, so each first contact takes the process-wide lock on
    # the ONE shell both probes share. A's login stalls 2 s, then prints a link; B's never answers.
    log = tmp_path / "ssh.log"
    (tmp_path / "stdout.txt").write_text(f"{LINK}{STATION_MARKER}\n{STATION}", encoding="utf-8")
    write_program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {log}\n'
        f'case "$target" in *@{LOOPBACK.text}) sleep 2;; *) exec sleep 5;; esac\n'
        f"cat {shlex.quote(str(tmp_path / 'stdout.txt'))}\n"
        f'echo "end ${{target#*@}}" >> {log}',
    )
    write_program(tmp_path / "ssh-keygen", "exit 1")
    shell = SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)
    first = WifiProbe(shell, tcp_timeout_s=1.0, ssh_timeout_s=10.0, port=listening)
    second = WifiProbe(shell, tcp_timeout_s=1.0, ssh_timeout_s=second_timeout_s, port=listening)
    samples: dict[str, Sample] = {}
    holder = threading.Thread(target=lambda: samples.update(a=first.probe(_speaker(), ts=TS)))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind((LOOPBACK_2.text, listening))
        server.listen(8)
        holder.start()
        _started(log, "start 127.0.0.1")
        started = time.monotonic()
        samples["b"] = second.probe(_speaker(LOOPBACK_2), ts=TS)
        elapsed = time.monotonic() - started
    holder.join(timeout=30)
    return samples["a"], samples["b"], elapsed, log.read_text(encoding="utf-8").splitlines()


def test_a_probe_that_waited_out_another_speaker_s_first_contact_is_unusable_never_lost(
    tmp_path: Path, listening: int
) -> None:
    # A's login stalls past B's whole ssh bound: B never starts ssh, which says nothing about B's
    # link, so B's minute is unusable (lost must mean the link), and A's minute is A's own.
    a, b, elapsed, lines = _second_while_first_holds(tmp_path, listening, second_timeout_s=1.0)
    assert (b.ip, b.reachable, b.ssh_outcome, b.connected) == ("127.0.0.2", True, SshOutcome.UNUSABLE, None)
    assert b.error == "ssh not started: waited the whole timeout for another speaker's first ssh contact"
    assert elapsed < 1.0 + 1.0 + 0.5
    assert (a.ip, a.ssh_outcome, a.connected, a.ssid) == ("127.0.0.1", SshOutcome.OK, True, "Example-SSID")
    assert a.took_ms >= 2000
    assert lines == ["start 127.0.0.1", "end 127.0.0.1"]


def test_a_probe_left_too_little_time_by_another_speaker_s_first_contact_is_unusable_never_lost(
    tmp_path: Path, listening: int
) -> None:
    # B waits about 2 s of its 3 s for A's login, then its own ssh starts with about a second left
    # and is cut off: a timeout, but this host took B's time, not B's link, so B's minute is unusable.
    a, b, elapsed, lines = _second_while_first_holds(tmp_path, listening, second_timeout_s=3.0)
    assert (b.ip, b.reachable, b.ssh_outcome, b.connected) == ("127.0.0.2", True, SshOutcome.UNUSABLE, None)
    assert b.error is not None
    assert b.error.startswith("after waiting for another speaker's first ssh contact: ")
    assert f"{tmp_path / 'ssh'}: no answer within " in b.error
    assert 3.0 <= elapsed < 1.0 + 3.0 + 0.5
    assert (a.ip, a.ssh_outcome, a.connected, a.ssid) == ("127.0.0.1", SshOutcome.OK, True, "Example-SSID")
    assert lines == ["start 127.0.0.1", "end 127.0.0.1", "start 127.0.0.2"]


def test_the_error_of_a_call_that_waited_keeps_the_wait_first_and_stays_within_200_characters(
    tmp_path: Path, listening: int
) -> None:
    # A holds the first-contact lock 2 s; B waits for it, then its ssh fails at once with a long
    # stderr. The stored error names the wait first and keeps the end of ssh's line, 200 at most.
    log = tmp_path / "ssh.log"
    reason = "x" * 300 + " the end of ssh's own line"
    (tmp_path / "stderr.txt").write_text(reason, encoding="utf-8")
    write_program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {log}\n'
        f'case "$target" in *@{LOOPBACK.text}) sleep 2; exit 0;; esac\n'
        f"cat {shlex.quote(str(tmp_path / 'stderr.txt'))} >&2\n"
        "exit 255",
    )
    write_program(tmp_path / "ssh-keygen", "exit 1")
    shell = SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)
    first = WifiProbe(shell, tcp_timeout_s=1.0, ssh_timeout_s=10.0, port=listening)
    second = WifiProbe(shell, tcp_timeout_s=1.0, ssh_timeout_s=10.0, port=listening)
    holder = threading.Thread(target=lambda: first.probe(_speaker(), ts=TS))
    holder.start()
    _started(log, "start 127.0.0.1")
    waited = second.probe(_speaker(LOOPBACK_2), ts=TS)
    holder.join(timeout=30)
    assert waited.ssh_outcome is SshOutcome.LOST
    assert waited.error is not None
    assert waited.error.startswith("after waiting for another speaker's first ssh contact: ")
    assert waited.error.endswith(" the end of ssh's own line")
    assert len(waited.error) <= 200


def test_the_connect_is_bounded_by_tcp_timeout_s(tmp_path: Path) -> None:
    # Nothing answers on TEST-NET-1: the connect waits out its bound, or the host refuses the route
    # at once ("network unreachable"); both end within the bound and read as not reachable.
    ssh = _prints(tmp_path, f"{LINK}{STATION_MARKER}\n{STATION}")
    started = time.monotonic()
    sample = _probe(tmp_path, ssh, port=8090, speaker=_speaker(NOWHERE), tcp_timeout_s=0.5)
    elapsed = time.monotonic() - started
    assert (sample.reachable, sample.ssh_outcome, sample.ip) == (False, SshOutcome.OK, "192.0.2.1")
    assert elapsed < 0.5 + 1.5


def test_an_output_flood_is_unusable_and_stops_at_the_cap(tmp_path: Path, listening: int) -> None:
    started = time.monotonic()
    # 16 MiB, far past the cap: finite, so a shell that ignored the cap would exit 0, not buffer forever.
    sample = _probe(tmp_path, _ssh(tmp_path, "head -c 16777216 /dev/zero"), port=listening, ssh_timeout_s=30.0)
    assert sample.ssh_outcome is SshOutcome.UNUSABLE
    assert (sample.error or "").endswith("output over the cap (stdout, 65536 bytes)")
    assert time.monotonic() - started < 5


def test_a_missing_ssh_program_is_unusable(tmp_path: Path, listening: int) -> None:
    ssh = SshSettings(binary=str(tmp_path / "no-such-dir" / "ssh"))
    sample = _probe(tmp_path, ssh, port=listening)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.UNUSABLE, True)
    assert (sample.error or "").endswith("command not found")


class _ClockedRunner:
    """Runs each command for real and moves the probe's clock by ``ssh_s`` when the command is ssh."""

    def __init__(self, clock: SteppedMonotonic, *, ssh_s: float) -> None:
        self._clock = clock
        self._ssh_s = ssh_s

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
        drop_env_prefixes: Sequence[str] = (),
        timeout_s: float,
    ) -> CommandResult:
        if Path(argv[0]).name == "ssh":
            self._clock.advance(self._ssh_s)
        return run_bounded(argv, env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes, timeout_s=timeout_s)


def test_took_ms_is_the_whole_probe_on_the_injected_clock_ssh_included(tmp_path: Path, listening: int) -> None:
    clock = SteppedMonotonic(start=100.0)
    runner: TimedCommandRunner = _ClockedRunner(clock, ssh_s=2.5)
    shell = SpeakerShell(_prints(tmp_path, f"{STATION_MARKER}\n"), state_dir=tmp_path, run=runner)
    monotonic: Callable[[], float] = clock
    prober: WifiProber = WifiProbe(shell, tcp_timeout_s=3.0, ssh_timeout_s=10.0, port=listening, monotonic=monotonic)
    sample = prober.probe(_speaker(), ts=TS)
    assert (sample.ssh_outcome, sample.took_ms) == (SshOutcome.OK, 2500)
