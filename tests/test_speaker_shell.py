"""The speaker shell: one ssh call to a speaker, hardened, bounded in time and output, and classified.

The command line is read from a recording runner; everything ssh does with it (its output, its
exit status, a stall, a flood, a program that cannot start) comes from a real stand-in ``ssh``
program in ``tmp_path``, run by the shell's default runner.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.clock import RecordingCommands
from soundtouch_watchdog.adapters.process import OVER_CAP, TIMED_OUT
from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, ShellResult, SpeakerShell

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_linux

#: The host-key-changed stderr, as OpenSSH prints it.
KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key verification failed.\n"
)


def _stand_in(tmp_path: Path, body: str) -> SshSettings:
    program = tmp_path / "ssh"
    program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    program.chmod(0o755)
    return SshSettings(binary=str(program))


def _run(tmp_path: Path, body: str, *, timeout_s: float = 10) -> ShellResult:
    shell = SpeakerShell(_stand_in(tmp_path, body), state_dir=tmp_path)
    return shell.run("192.0.2.11", "iw dev wlan0 link", timeout_s=timeout_s)


def test_the_command_line_is_the_hardened_one_with_the_callers_command_last(tmp_path: Path) -> None:
    commands = RecordingCommands()
    SpeakerShell(SshSettings(user="admin"), state_dir=tmp_path, run=commands).run(
        "192.0.2.11", "iw dev wlan0 link", timeout_s=7
    )
    (call,) = commands.calls
    assert call.timeout_s == 7
    assert call.argv == (
        "ssh",
        "-F",
        "/dev/null",
        "-o",
        "HostKeyAlgorithms=+ssh-rsa",
        "-o",
        "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f'UserKnownHostsFile="{tmp_path / "known_hosts"}"',
        "-o",
        "LogLevel=ERROR",
        "admin@192.0.2.11",
        "iw dev wlan0 link",
    )


def test_what_the_remote_command_printed_comes_back_with_exit_code_zero(tmp_path: Path) -> None:
    line = "Connected to f0:f0:00:00:00:01 (on wlan0)"
    result = _run(tmp_path, f"echo '{line}'")
    # With nothing on stderr, the one-line detail is the end of stdout, as for any other exit code.
    assert result == ShellResult(returncode=0, stdout=f"{line}\n", detail=line)
    assert result.ok


def test_a_refused_login_is_exit_255_with_the_end_of_stderr_and_no_fix(tmp_path: Path) -> None:
    result = _run(tmp_path, "echo 'ssh: connect to host 192.0.2.11 port 22: Connection refused' >&2; exit 255")
    assert (result.returncode, result.host_key_changed, result.fix) == (255, False, None)
    assert result.detail == "ssh: connect to host 192.0.2.11 port 22: Connection refused"
    assert not result.ok


def test_a_changed_host_key_is_named_with_the_command_that_forgets_the_old_one(tmp_path: Path) -> None:
    (tmp_path / "key-changed").write_text(KEY_CHANGED, encoding="utf-8")
    result = _run(tmp_path, f"cat {tmp_path / 'key-changed'} >&2; exit 255")
    assert (result.returncode, result.host_key_changed, result.detail) == (255, True, "ssh host key changed")
    forget = f"ssh-keygen -R 192.0.2.11 -f {tmp_path / 'known_hosts'}"
    assert result.fix == f"the speaker's ssh host key changed; if it was reset, run: {forget}"


def test_an_ssh_that_floods_its_output_is_stopped_at_the_cap(tmp_path: Path) -> None:
    started = time.monotonic()
    # 16 MiB, far past the cap: finite, so a shell that ignored the cap would exit 0, not buffer forever.
    result = _run(tmp_path, "head -c 16777216 /dev/zero", timeout_s=30)
    assert (result.returncode, result.stdout) == (OVER_CAP, "")
    assert result.detail.endswith("output over the cap (stdout, 65536 bytes)")
    assert time.monotonic() - started < 5


def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
    started = time.monotonic()
    result = _run(tmp_path, "exec sleep 60", timeout_s=1)
    assert result.returncode == TIMED_OUT
    assert time.monotonic() - started < 10


def test_an_ssh_that_cannot_be_started_is_exit_126_with_the_reason(tmp_path: Path) -> None:
    directory = tmp_path / "ssh-dir"
    directory.mkdir()
    shell = SpeakerShell(SshSettings(binary=str(directory)), state_dir=tmp_path)
    result = shell.run("192.0.2.11", "iw dev wlan0 link", timeout_s=5)
    assert result.returncode == CANNOT_EXECUTE
    assert result.detail.startswith(f"{directory}: cannot be started: ")


def test_the_known_hosts_is_kept_beside_the_state_file(tmp_path: Path) -> None:
    assert SpeakerShell(SshSettings(), state_dir=tmp_path).known_hosts == tmp_path / "known_hosts"


def test_a_state_directory_ssh_would_read_as_another_path_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="percent sign"):
        SpeakerShell(SshSettings(), state_dir=tmp_path / "100%")
