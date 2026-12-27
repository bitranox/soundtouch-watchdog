"""The speaker shell: one ssh call to a speaker, hardened, bounded in time and output, and classified.

The command line is read from a recording runner; everything ssh does with it (its output, its
exit status, a stall, a flood, a program that cannot start) comes from a real stand-in ``ssh``
program in ``tmp_path``, run by the shell's default runner.
"""

from __future__ import annotations

import shutil
import time
from typing import TYPE_CHECKING

import pytest
from ssh_stand_in import KEY_CHANGED, write_program

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.clock import RecordingCommands
from soundtouch_watchdog.adapters.process import OVER_CAP, TIMED_OUT
from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, HostKeyChanged, ShellResult, SpeakerShell
from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress, SshRefusal

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_linux


SPEAKER = SpeakerAddress("192.0.2.11")


@pytest.mark.skipif(shutil.which("ssh") is None, reason="needs the OpenSSH client")
def test_an_option_the_installed_ssh_does_not_know_is_a_failure_of_this_host(tmp_path: Path) -> None:
    # What an older ssh does with an option of ours that came later, in the real client's own words.
    result = _run(tmp_path, f'exec {shutil.which("ssh")} -o NoSuchOption=1 "$@"')
    assert (result.returncode, result.refusal) == (255, SshRefusal.THIS_HOST)


def _stand_in(tmp_path: Path, body: str) -> SshSettings:
    return SshSettings(binary=str(write_program(tmp_path / "ssh", body)))


def _run(tmp_path: Path, body: str, *, timeout_s: float = 10) -> ShellResult:
    shell = SpeakerShell(_stand_in(tmp_path, body), state_dir=tmp_path)
    return shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=timeout_s)


def test_the_command_line_is_the_hardened_one_with_the_callers_command_last(tmp_path: Path) -> None:
    commands = RecordingCommands()
    SpeakerShell(SshSettings(user="admin"), state_dir=tmp_path, run=commands).run(
        SPEAKER, "iw dev wlan0 link", timeout_s=7
    )
    # The first call is the known_hosts lookup (tests/test_first_contact.py); ssh's is the second.
    _lookup, call = commands.calls
    # What is left of the 7 s after the lookup: the whole call stays within its timeout.
    assert call.timeout_s == pytest.approx(7, abs=0.5)
    assert call.timeout_s <= 7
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
    assert result == ShellResult(end=RunEnd.EXITED, returncode=0, stdout=f"{line}\n", detail=line)
    assert result.ok


def test_a_refused_login_is_exit_255_with_the_end_of_stderr_and_no_fix(tmp_path: Path) -> None:
    result = _run(tmp_path, "echo 'ssh: connect to host 192.0.2.11 port 22: Connection refused' >&2; exit 255")
    assert (result.returncode, result.host_key_changed, result.host_key) == (255, False, None)
    assert result.detail == "ssh: connect to host 192.0.2.11 port 22: Connection refused"
    assert result.stderr_tail == "ssh: connect to host 192.0.2.11 port 22: Connection refused"
    assert not result.ok


@pytest.mark.parametrize(
    ("stderr", "refusal"),
    [
        # ssh's own lines, as OpenSSH prints them, with or without a carriage return.
        ("ssh: connect to host 192.0.2.11 port 22: Connection refused", SshRefusal.LOGIN),
        ("root@192.0.2.11: Permission denied (publickey).", SshRefusal.LOGIN),
        ("root@192.0.2.11: Permission denied (publickey,password).\r", SshRefusal.LOGIN),
        ("Warning: something first\nroot@192.0.2.11: Permission denied (publickey).", SshRefusal.LOGIN),
        # ssh gave up on this host, before it called the speaker.
        ("No user exists for uid 10001", SshRefusal.THIS_HOST),
        ("No user exists for uid 10001\r", SshRefusal.THIS_HOST),
        ("command-line: line 0: Bad configuration option: bogus", SshRefusal.THIS_HOST),
        ("command-line line 0: invalid time value.", SshRefusal.THIS_HOST),
        # The link's own failures: no refusal.
        ("ssh: connect to host 192.0.2.11 port 22: Connection timed out", None),
        ("ssh: connect to host 192.0.2.11 port 22: No route to host", None),
        ("kex_exchange_identification: read: Connection reset by peer", None),
        # The words, but not ssh's line: a remote command's stderr, or text around ssh's line.
        ("sh: /usr/sbin/iw: Permission denied", None),
        ("iw: Connection refused", None),
        ("note: ssh: connect to host 192.0.2.11 port 22: Connection refused", None),
        ("root@192.0.2.11: Permission denied (publickey). retrying", None),
        ("sh: No user exists for uid 10001", None),
        ("sh: command-line: line 0: Bad configuration option: bogus", None),
    ],
)
def test_only_ssh_s_own_whole_line_says_why_it_did_not_get_in(
    tmp_path: Path, stderr: str, refusal: SshRefusal | None
) -> None:
    (tmp_path / "stderr.txt").write_text(f"{stderr}\n", encoding="utf-8")
    result = _run(tmp_path, f"cat {tmp_path / 'stderr.txt'} >&2; exit 255")
    assert (result.returncode, result.refusal, result.host_key) == (255, refusal, None)


def test_a_changed_host_key_is_the_refusal_even_beside_a_refused_login_line(tmp_path: Path) -> None:
    (tmp_path / "stderr.txt").write_text(
        f"{KEY_CHANGED}root@192.0.2.11: Permission denied (publickey).\n", encoding="utf-8"
    )
    result = _run(tmp_path, f"cat {tmp_path / 'stderr.txt'} >&2; exit 255")
    assert result.refusal is SshRefusal.HOST_KEY


def test_a_changed_host_key_is_named_with_the_command_that_forgets_the_old_one(tmp_path: Path) -> None:
    (tmp_path / "key-changed").write_text(KEY_CHANGED, encoding="utf-8")
    result = _run(tmp_path, f"cat {tmp_path / 'key-changed'} >&2; exit 255")
    assert (result.returncode, result.host_key_changed, result.detail) == (255, True, "ssh host key changed")
    # The ssh-keygen the shell itself runs, beside the configured ssh, not the one on PATH.
    forget = f"{tmp_path / 'ssh-keygen'} -R 192.0.2.11 -f {tmp_path / 'known_hosts'}"
    assert result.host_key == HostKeyChanged(fix=f"the speaker's ssh host key changed; if it was reset, run: {forget}")
    assert (result.end, result.stdout) == (RunEnd.EXITED, "")
    assert result.stderr_tail.endswith("@ Host key verification failed.")


def test_an_ssh_that_floods_its_output_is_stopped_at_the_cap(tmp_path: Path) -> None:
    started = time.monotonic()
    # 16 MiB, far past the cap: finite, so a shell that ignored the cap would exit 0, not buffer forever.
    result = _run(tmp_path, "head -c 16777216 /dev/zero", timeout_s=30)
    assert (result.end, result.returncode, result.stdout) == (RunEnd.OVER_CAP, OVER_CAP, "")
    assert result.detail.endswith("output over the cap (stdout, 65536 bytes)")
    assert time.monotonic() - started < 5


def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
    started = time.monotonic()
    result = _run(tmp_path, "exec sleep 60", timeout_s=1)
    assert (result.end, result.returncode) == (RunEnd.TIMED_OUT, TIMED_OUT)
    assert time.monotonic() - started < 10


def test_an_ssh_that_cannot_be_started_is_exit_126_with_the_reason(tmp_path: Path) -> None:
    directory = tmp_path / "ssh-dir"
    directory.mkdir()
    shell = SpeakerShell(SshSettings(binary=str(directory)), state_dir=tmp_path)
    result = shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=5)
    assert (result.end, result.returncode, result.stdout) == (RunEnd.NOT_STARTABLE, CANNOT_EXECUTE, "")
    assert result.detail.startswith(f"{directory}: cannot be started: ")


def test_the_known_hosts_is_kept_beside_the_state_file(tmp_path: Path) -> None:
    assert SpeakerShell(SshSettings(), state_dir=tmp_path).known_hosts == tmp_path / "known_hosts"


def test_a_state_directory_ssh_would_read_as_another_path_never_reaches_ssh(tmp_path: Path) -> None:
    # Built without raising, so serve can hold one shell while nothing runs ssh; the settings refuse
    # such a state directory while anything that runs ssh is live, and each call refuses it here.
    commands = RecordingCommands()
    shell = SpeakerShell(SshSettings(), state_dir=tmp_path / "100%", run=commands)
    result = shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=5)
    assert commands.calls == []
    assert (result.end, result.returncode, result.ok) == (RunEnd.NOT_STARTABLE, CANNOT_EXECUTE, False)
    assert "percent sign" in result.detail
    assert result.stderr_tail == result.detail


def test_a_missing_ssh_program_ends_as_not_found(tmp_path: Path) -> None:
    shell = SpeakerShell(SshSettings(binary=str(tmp_path / "no-ssh")), state_dir=tmp_path)
    result = shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=5)
    assert (result.end, result.returncode, result.stdout, result.ok) == (RunEnd.NOT_FOUND, 127, "", False)


@pytest.mark.parametrize("code", [124, 125, 126, 127, 255])
def test_a_remote_command_s_own_exit_status_ends_as_exited(tmp_path: Path, code: int) -> None:
    # The remote side's status rides through ssh unchanged: only end tells it from a local outcome.
    result = _run(tmp_path, f"echo 'sh: ntpd: not found' >&2; exit {code}")
    assert (result.end, result.returncode, result.host_key_changed) == (RunEnd.EXITED, code, False)


def test_the_stderr_tail_is_taken_from_stderr_never_from_stdout(tmp_path: Path) -> None:
    # A Wi-Fi probe prints the SSID on stdout: what a sample stores as its error must not hold it.
    result = _run(tmp_path, "echo 'SSID: Example-SSID'; exit 1")
    assert result.stderr_tail == ""
    # The detail keeps its rule: the end of stderr, or of stdout when stderr is empty.
    assert result.detail == "SSID: Example-SSID"


def test_the_stderr_tail_is_one_line_of_at_most_200_characters_ending_where_stderr_ends(tmp_path: Path) -> None:
    noisy = "printf 'x%.0s' $(seq 1 500) >&2; echo 'the end' >&2"
    result = _run(tmp_path, f"echo 'SSID: Example-SSID'; {noisy}; exit 1")
    assert len(result.stderr_tail) <= 200
    assert "\n" not in result.stderr_tail
    assert result.stderr_tail.endswith("the end")
    assert "Example-SSID" not in result.stderr_tail


@pytest.mark.parametrize("end", [end for end in RunEnd if end is not RunEnd.EXITED])
def test_only_a_call_that_ran_to_its_end_with_status_0_is_ok(end: RunEnd) -> None:
    assert ShellResult(end=RunEnd.EXITED, returncode=0).ok
    assert not ShellResult(end=end, returncode=0).ok
    assert not ShellResult(end=RunEnd.EXITED, returncode=1).ok
