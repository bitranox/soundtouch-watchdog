"""A speaker's first ssh contact runs alone, process-wide; a speaker already in known_hosts does not wait.

Every test runs real ``#!/bin/sh`` stand-ins named ``ssh`` and ``ssh-keygen`` in one directory; the
shell is given that ``ssh`` by absolute path, so it asks the ``ssh-keygen`` beside it. Each stand-in
appends a line to a log, and the order of the lines tells which runs overlapped: no timestamps.

The registry of addresses found in ``known_hosts`` lives for the whole process, keyed by the
``known_hosts`` path; every test has its own ``tmp_path``, so no test sees another's entries.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings
from soundtouch_watchdog.adapters.memory.clock import RecordingCommands
from soundtouch_watchdog.adapters.process import NO_ENV_OVERRIDES, TIMED_OUT, run_bounded
from soundtouch_watchdog.adapters.speaker.ssh import KNOWN_HOSTS_CHECK_TIMEOUT_S, ShellResult, SpeakerShell
from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from soundtouch_watchdog.application.install_ports import CommandResult

pytestmark = pytest.mark.os_linux

FIRST = SpeakerAddress("192.0.2.11")
SECOND = SpeakerAddress("192.0.2.12")
#: The host-key-changed stderr, as OpenSSH prints it.
KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key verification failed.\n"
)


def _program(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _ssh(tmp_path: Path, *, sleep_s: int = 1) -> None:
    # The address is the word before the command: "<user>@<address>".
    _program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {tmp_path / "ssh.log"}\n'
        f"sleep {sleep_s}\n"
        f'echo "end ${{target#*@}}" >> {tmp_path / "ssh.log"}',
    )


def _keygen(tmp_path: Path, *, code: int, body: str = "") -> None:
    # ssh-keygen -F <address> -f <known_hosts>: the address is the second word.
    _program(tmp_path / "ssh-keygen", f'echo "keygen $2" >> {tmp_path / "keygen.log"}\n{body}\nexit {code}')


def _shell(tmp_path: Path) -> SpeakerShell:
    return SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)


def _lines(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _overlapped(lines: list[str]) -> bool:
    running = 0
    for line in lines:
        running += 1 if line.startswith("start ") else -1
        if running > 1:
            return True
    return False


def _at_once(*calls: Callable[[], object]) -> None:
    # Released together, so the calls race for the first-contact lock as a sampler's threads do.
    gate = threading.Barrier(len(calls))

    def go(call: Callable[[], object]) -> None:
        gate.wait()
        call()

    threads = [threading.Thread(target=go, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)


def _probe(shell: SpeakerShell, address: SpeakerAddress) -> Callable[[], ShellResult]:
    return lambda: shell.run(address, "iw dev wlan0 link", timeout_s=10)


def test_two_first_contacts_never_run_at_once(tmp_path: Path) -> None:
    _ssh(tmp_path)
    _keygen(tmp_path, code=1)
    shell = _shell(tmp_path)
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    lines = _lines(tmp_path / "ssh.log")
    assert len(lines) == 4
    assert not _overlapped(lines)


def test_speakers_in_known_hosts_run_at_once_and_are_looked_up_once(tmp_path: Path) -> None:
    _ssh(tmp_path)
    _keygen(tmp_path, code=0)
    shell = _shell(tmp_path)
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    assert _overlapped(_lines(tmp_path / "ssh.log"))
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    assert sorted(_lines(tmp_path / "keygen.log")) == ["keygen 192.0.2.11", "keygen 192.0.2.12"]
    assert len(_lines(tmp_path / "ssh.log")) == 8


def test_a_changed_host_key_sends_the_speaker_back_under_the_lock(tmp_path: Path) -> None:
    (tmp_path / "key-changed").write_text(KEY_CHANGED, encoding="utf-8")
    _program(tmp_path / "ssh", f"cat {tmp_path / 'key-changed'} >&2; exit 255")
    _keygen(tmp_path, code=0)
    shell = _shell(tmp_path)
    assert _probe(shell, FIRST)().host_key is not None
    # The owner ran the printed ssh-keygen -R: the address is no longer in the file.
    _ssh(tmp_path)
    _keygen(tmp_path, code=1)
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    assert _lines(tmp_path / "keygen.log").count("keygen 192.0.2.11") == 2
    lines = _lines(tmp_path / "ssh.log")
    assert len(lines) == 4
    assert not _overlapped(lines)


def test_a_call_that_waits_out_another_speaker_s_first_contact_never_starts_ssh(tmp_path: Path) -> None:
    # Two shells over one known_hosts, each on its own thread, as a sampler's probes run: A's first
    # contact stalls past B's whole timeout, so B never gets the lock and its ssh never starts.
    _ssh(tmp_path, sleep_s=3)
    _keygen(tmp_path, code=1)
    holder = threading.Thread(target=_probe(_shell(tmp_path), FIRST))
    holder.start()
    for _ in range(100):
        if "start 192.0.2.11" in _lines(tmp_path / "ssh.log"):
            break
        time.sleep(0.05)
    waited: list[tuple[ShellResult, float]] = []

    def second() -> None:
        started = time.monotonic()
        result = _shell(tmp_path).run(SECOND, "iw dev wlan0 link", timeout_s=1)
        waited.append((result, time.monotonic() - started))

    waiter = threading.Thread(target=second)
    waiter.start()
    waiter.join(timeout=30)
    holder.join(timeout=30)
    [(result, elapsed)] = waited
    assert (result.end, result.returncode, result.ok) == (RunEnd.NOT_STARTED, TIMED_OUT, False)
    assert result.waited_for_first_contact
    assert result.detail == "ssh not started: waited the whole timeout for another speaker's first ssh contact"
    assert result.stderr_tail == result.detail
    assert 1.0 <= elapsed < 1.5
    assert _lines(tmp_path / "ssh.log") == ["start 192.0.2.11", "end 192.0.2.11"]


def test_the_known_hosts_lookup_counts_against_the_call_s_timeout(tmp_path: Path) -> None:
    _ssh(tmp_path)
    _keygen(tmp_path, code=0, body="exec sleep 3")
    started = time.monotonic()
    result = _shell(tmp_path).run(FIRST, "iw dev wlan0 link", timeout_s=1)
    elapsed = time.monotonic() - started
    assert (result.end, result.returncode) == (RunEnd.NOT_STARTED, TIMED_OUT)
    assert result.detail == "ssh not started: nothing was left of the call's timeout"
    # The lookup used the time, not a wait for another call: the lock was never contended.
    assert not result.waited_for_first_contact
    assert elapsed < 1.5
    assert _lines(tmp_path / "ssh.log") == []


def _stalls(tmp_path: Path, *, first_s: int, second_s: int) -> None:
    # A stand-in ssh that stalls first_s for FIRST and second_s for SECOND, logging each start
    # and each end it reaches; a call cut off at its bound logs no end.
    _program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {tmp_path / "ssh.log"}\n'
        f'case "$target" in *@{FIRST.text}) sleep {first_s};; *) exec sleep {second_s};; esac\n'
        f'echo "end ${{target#*@}}" >> {tmp_path / "ssh.log"}',
    )


def _second_while_first_holds(tmp_path: Path, *, timeout_s: float) -> tuple[ShellResult, ShellResult, float]:
    # A's first contact on its own thread and shell; B on another shell once A's ssh has started.
    held: list[ShellResult] = []
    holder = threading.Thread(target=lambda: held.append(_probe(_shell(tmp_path), FIRST)()))
    holder.start()
    for _ in range(100):
        if "start 192.0.2.11" in _lines(tmp_path / "ssh.log"):
            break
        time.sleep(0.05)
    started = time.monotonic()
    second = _shell(tmp_path).run(SECOND, "iw dev wlan0 link", timeout_s=timeout_s)
    elapsed = time.monotonic() - started
    holder.join(timeout=30)
    [first] = held
    return first, second, elapsed


def test_a_call_that_waited_and_then_ran_out_of_time_in_ssh_says_it_waited(tmp_path: Path) -> None:
    # A's first contact holds the lock about 2 s; B, another address not in known_hosts, waits for it
    # and gets the second left of its 3 s, too little for its stalling login. ssh started and was
    # cut off, a timeout like any other, but this host took most of B's time: the flag says so.
    _stalls(tmp_path, first_s=2, second_s=5)
    _keygen(tmp_path, code=1)
    first, second, elapsed = _second_while_first_holds(tmp_path, timeout_s=3)
    assert (first.ok, first.waited_for_first_contact) == (True, False)
    assert (second.end, second.returncode, second.waited_for_first_contact) == (RunEnd.TIMED_OUT, TIMED_OUT, True)
    assert 3.0 <= elapsed < 3.5
    assert _lines(tmp_path / "ssh.log") == ["start 192.0.2.11", "end 192.0.2.11", "start 192.0.2.12"]


def test_a_call_to_a_known_address_never_waits_for_another_s_first_contact(tmp_path: Path) -> None:
    # B's address is in known_hosts: it runs at once while A's first contact holds the lock.
    _stalls(tmp_path, first_s=2, second_s=0)
    _keygen(tmp_path, code=1, body=f'[ "$2" = "{SECOND.text}" ] && exit 0')
    first, second, elapsed = _second_while_first_holds(tmp_path, timeout_s=3)
    assert (first.ok, first.waited_for_first_contact) == (True, False)
    assert (second.ok, second.waited_for_first_contact) == (True, False)
    assert elapsed < 1.0
    assert _lines(tmp_path / "ssh.log") == ["start 192.0.2.11", "start 192.0.2.12", "end 192.0.2.11"]


@pytest.mark.parametrize(
    ("binary", "keygen"),
    [("ssh", "ssh-keygen"), ("/opt/openssh/bin/ssh", "/opt/openssh/bin/ssh-keygen"), ("./ssh", "./ssh-keygen")],
)
def test_the_lookup_asks_the_ssh_keygen_beside_the_configured_ssh(tmp_path: Path, binary: str, keygen: str) -> None:
    commands = RecordingCommands()
    SpeakerShell(SshSettings(binary=binary), state_dir=tmp_path, run=commands).run(
        FIRST, "iw dev wlan0 link", timeout_s=10
    )
    lookup, call = commands.calls
    assert lookup.argv == (keygen, "-F", "192.0.2.11", "-f", str(tmp_path / "known_hosts"))
    assert lookup.timeout_s == pytest.approx(KNOWN_HOSTS_CHECK_TIMEOUT_S, abs=0.5)
    assert call.argv[0] == binary


def test_an_ssh_keygen_that_cannot_be_started_leaves_each_call_to_run_alone(tmp_path: Path) -> None:
    # A directory where ssh-keygen should be: starting it raises, which says nothing about the file.
    _ssh(tmp_path)
    (tmp_path / "ssh-keygen").mkdir()
    shell = _shell(tmp_path)
    results: list[ShellResult] = []
    _at_once(lambda: results.append(_probe(shell, FIRST)()), lambda: results.append(_probe(shell, SECOND)()))
    assert [result.ok for result in results] == [True, True]
    lines = _lines(tmp_path / "ssh.log")
    assert len(lines) == 4
    assert not _overlapped(lines)


def test_the_clock_repair_on_another_shell_waits_for_the_same_first_contact(tmp_path: Path) -> None:
    # Two shells over one known_hosts, as a sampler and the clock repair could hold: one lock between them.
    _ssh(tmp_path)
    _keygen(tmp_path, code=1)
    setter = SshClockSetter(ClockRepairSettings(), speaker_shell=_shell(tmp_path), run=RecordingCommands())
    _at_once(_probe(_shell(tmp_path), FIRST), lambda: setter.set_from(SECOND.text, "192.0.2.1"))
    lines = _lines(tmp_path / "ssh.log")
    assert sorted(lines) == ["end 192.0.2.11", "end 192.0.2.12", "start 192.0.2.11", "start 192.0.2.12"]
    assert not _overlapped(lines)


class _Timed:
    """:func:`run_bounded` itself, recording each program's name and the timeout it was given."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
        drop_env_prefixes: Sequence[str] = (),
        timeout_s: float,
    ) -> CommandResult:
        self.calls.append((argv[0].rsplit("/", 1)[-1], timeout_s))
        return run_bounded(argv, env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes, timeout_s=timeout_s)


def test_without_ssh_keygen_the_clock_repair_alone_runs_each_ssh_with_its_whole_timeout(tmp_path: Path) -> None:
    # Sampling off, the clock repair is serve's only ssh. With no ssh-keygen beside ssh every address
    # is a first contact, but the repair sets one speaker at a time, so the lock is always free: no
    # call waits, none is cut short, each runs ssh as the release before the lock did.
    _ssh(tmp_path, sleep_s=0)
    run = _Timed()
    shell = SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path, run=run)
    setter = SshClockSetter(ClockRepairSettings(), speaker_shell=shell, run=RecordingCommands())
    attempts = [setter.set_from(address.text, "192.0.2.1") for address in (FIRST, SECOND, FIRST)]
    assert not (tmp_path / "ssh-keygen").exists()
    assert [(attempt.end, attempt.returncode) for attempt in attempts] == [(RunEnd.EXITED, 0)] * 3
    assert [name for name, _ in run.calls] == ["ssh-keygen", "ssh"] * 3
    ssh_timeouts = [timeout_s for name, timeout_s in run.calls if name == "ssh"]
    assert ssh_timeouts == pytest.approx([setter.call_budget_s] * 3, abs=0.5)
    assert _lines(tmp_path / "ssh.log") == [
        f"{word} {address.text}" for address in (FIRST, SECOND, FIRST) for word in ("start", "end")
    ]
