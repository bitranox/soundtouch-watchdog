"""Setting a speaker's clock over ssh, and reading it back.

The ssh adapter is driven through a recording command runner, except for one test that runs a
real stand-in ``ssh`` that never answers, to prove the timeout cuts it off.
"""

from __future__ import annotations

import errno
import os
import shlex
import time
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest
from ssh_stand_in import KEY_CHANGED, write_program

from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings, Timeouts
from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter, RecordingCommands
from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP, TIMED_OUT
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, SpeakerShell, known_hosts_problem
from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
from soundtouch_watchdog.application.install_ports import CommandResult
from soundtouch_watchdog.domain.clock_repair import ClockReading, ClockSetAttempt
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.shell import RunEnd

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.application.ports import ClockSetter, SpeakerReader

LIMITS = Timeouts()

FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
ROUTE = "default via 192.0.2.1 dev eth0 proto dhcp src 192.0.2.50 metric 100\n"


def _setter(
    tmp_path: Path,
    commands: RecordingCommands,
    settings: ClockRepairSettings | None = None,
    *,
    ssh: SshSettings | None = None,
) -> SshClockSetter:
    shell = SpeakerShell(ssh or SshSettings(), state_dir=tmp_path, run=commands)
    return SshClockSetter(settings or ClockRepairSettings(), speaker_shell=shell, run=commands)


def _real(settings: ClockRepairSettings, *, ssh: SshSettings, state_dir: Path) -> SshClockSetter:
    # The production runner on both paths: the shell's ssh and the gateway lookup start real programs.
    return SshClockSetter(settings, speaker_shell=SpeakerShell(ssh, state_dir=state_dir))


def _ssh_calls(commands: RecordingCommands) -> list[tuple[str, ...]]:
    return [call.argv for call in commands.calls if call.argv[0] == "ssh"]


# --- set_from -----------------------------------------------------------------------------------


def test_the_ssh_command_line_is_exactly_the_hardened_one(tmp_path: Path) -> None:
    commands = RecordingCommands()
    _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert _ssh_calls(commands) == [
        (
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
            "root@192.0.2.11",
            "ntpd -q -n -p 192.0.2.1",
        )
    ]


def test_the_ssh_call_is_bounded_by_the_configured_timeout_and_uses_the_configured_user(tmp_path: Path) -> None:
    commands = RecordingCommands()
    settings = ClockRepairSettings(ssh_timeout_s=17)
    setter = _setter(tmp_path, commands, settings, ssh=SshSettings(user="admin", binary="/opt/ssh"))
    setter.set_from("192.0.2.11", "pool.ntp.org")
    # The first call is the known_hosts lookup (tests/test_first_contact.py); ssh's is the second.
    _lookup, call = commands.calls
    assert call.timeout_s == pytest.approx(17, abs=0.5)
    assert call.timeout_s <= 17
    assert setter.call_budget_s == 17
    assert call.argv[0] == "/opt/ssh"
    assert call.argv[-2:] == ("admin@192.0.2.11", "ntpd -q -n -p pool.ntp.org")


def test_the_ssh_child_keeps_this_process_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # ssh needs HOME and PATH; a fresh dict would drop them.
    monkeypatch.setenv("STW_SSH_PROBE", "kept")
    commands = RecordingCommands()
    _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert commands.calls[-1].argv[0] == "ssh"
    assert commands.calls[-1].env["STW_SSH_PROBE"] == "kept"


def test_exit_code_zero_is_a_successful_attempt(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ssh": CommandResult(returncode=0)})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert attempt == ClockSetAttempt(source="192.0.2.1", returncode=0, detail="")
    assert attempt.ok


def test_exit_code_255_is_a_failed_attempt_carrying_the_tail_of_stderr(tmp_path: Path) -> None:
    stderr = "first line\nsecond line\nssh: connect to host 192.0.2.11 port 22: Connection refused\n"
    commands = RecordingCommands(answers={"ssh": CommandResult(returncode=255, stderr=stderr)})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert (attempt.source, attempt.returncode, attempt.ok) == ("192.0.2.1", 255, False)
    assert attempt.detail.endswith("ssh: connect to host 192.0.2.11 port 22: Connection refused")
    assert "\n" not in attempt.detail


def test_a_long_stderr_is_cut_to_its_tail(tmp_path: Path) -> None:
    stderr = "x" * 5000 + " the end"
    commands = RecordingCommands(answers={"ssh": CommandResult(returncode=1, stderr=stderr)})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert len(attempt.detail) <= 200
    assert attempt.detail.endswith("the end")


def test_a_call_the_runner_timed_out_keeps_its_end_its_exit_code_and_its_line(tmp_path: Path) -> None:
    # The end, not the 124, says this host cut the call off: a remote command may exit 124 itself.
    timed_out = CommandResult(returncode=TIMED_OUT, stderr="ssh: no answer within 30 s", end=RunEnd.TIMED_OUT)
    commands = RecordingCommands(answers={"ssh": timed_out})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert (attempt.end, attempt.returncode, attempt.ok) == (RunEnd.TIMED_OUT, 124, False)
    assert attempt.detail == "ssh: no answer within 30 s"


def test_a_changed_host_key_names_the_command_that_forgets_the_old_one(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ssh": CommandResult(returncode=255, stderr=KEY_CHANGED)})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert attempt.returncode == 255
    # The fix rides apart from what failed, so a report can show it whole however many sources failed.
    assert attempt.detail == "ssh host key changed"
    # tmp_path holds no character either platform's shell needs quoted, so the path stands bare.
    forget = f"ssh-keygen -R 192.0.2.11 -f {tmp_path / 'known_hosts'}"
    assert attempt.fix == f"the speaker's ssh host key changed; if it was reset, run: {forget}"


def test_a_state_directory_with_a_space_reaches_ssh_as_one_quoted_known_hosts_path(tmp_path: Path) -> None:
    # Unquoted, ssh splits the option at the blank and accept-new writes the key to a stray file
    # (measured on OpenSSH 10.2): the path must reach ssh quoted, whole.
    state_dir = tmp_path / "state dir"
    commands = RecordingCommands()
    _setter(state_dir, commands).set_from("192.0.2.11", "192.0.2.1")
    (argv,) = _ssh_calls(commands)
    assert argv[-6:] == (
        "-o",
        f'UserKnownHostsFile="{state_dir / "known_hosts"}"',
        "-o",
        "LogLevel=ERROR",
        "root@192.0.2.11",
        "ntpd -q -n -p 192.0.2.1",
    )
    assert argv[:-6] == _ssh_calls(_ran_in(tmp_path))[0][:-6]


def _ran_in(state_dir: Path) -> RecordingCommands:
    commands = RecordingCommands()
    _setter(state_dir, commands).set_from("192.0.2.11", "192.0.2.1")
    return commands


def test_the_fix_command_names_the_real_known_hosts_however_the_path_is_spelt(tmp_path: Path) -> None:
    state_dir = tmp_path / "it's a state dir"
    commands = RecordingCommands(answers={"ssh": CommandResult(returncode=255, stderr=KEY_CHANGED)})
    attempt = _setter(state_dir, commands).set_from("192.0.2.11", "192.0.2.1")
    assert attempt.fix is not None
    _sentence, command = attempt.fix.split("run: ", 1)
    # Pasted into a shell, the command forgets the key in the file ssh keeps it in.
    assert _split_as_pasted(command) == ["ssh-keygen", "-R", "192.0.2.11", "-f", str(state_dir / "known_hosts")]


def _split_as_pasted(command: str) -> list[str]:
    """The words a program gets when ``command`` is pasted into a POSIX shell."""
    return shlex.split(command)


@pytest.mark.parametrize(
    ("spelling", "what"),
    [
        ('a"b', "a double quote"),
        ("a%b", "a percent sign"),
        ("a${HOME}b", "${"),
        ("a\\\\b", "a backslash before a backslash or a quote"),
        ("a\\'b", "a backslash before a backslash or a quote"),
    ],
    ids=["double-quote", "percent", "environment-variable", "two-backslashes", "backslash-quote"],
)
def test_a_state_directory_ssh_would_read_differently_is_refused(tmp_path: Path, spelling: str, what: str) -> None:
    state_dir = tmp_path / spelling
    assert what in known_hosts_problem(state_dir)
    commands = RecordingCommands()
    attempt = _setter(state_dir, commands).set_from("192.0.2.11", "192.0.2.1")
    assert _ssh_calls(commands) == []
    assert (attempt.end, attempt.returncode, attempt.ok) == (RunEnd.NOT_STARTABLE, CANNOT_EXECUTE, False)
    assert "UserKnownHostsFile" in attempt.detail


@pytest.mark.parametrize("spelling", ["plain", "a b", "a$b", "a~b", "a'b", "a\\b"], ids=repr)
def test_a_state_directory_ssh_reads_as_written_is_taken(tmp_path: Path, spelling: str) -> None:
    assert known_hosts_problem(tmp_path / spelling) == ""


def test_any_other_failure_carries_no_fix(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ssh": CommandResult(returncode=255, stderr="ssh: connect timed out")})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert attempt.detail == "ssh: connect timed out"
    assert attempt.fix is None


@pytest.mark.parametrize(
    "address",
    ["-oProxyCommand=x", "192.0.2.11\n", " 192.0.2.11", "", "fe80::1%eth0", "2001:DB8::5"],
    ids=["option", "newline", "blank", "empty", "scope-id", "not-canonical"],
)
def test_an_address_ssh_may_not_be_given_never_reaches_ssh(tmp_path: Path, address: str) -> None:
    commands = RecordingCommands()
    attempt = _setter(tmp_path, commands).set_from(address, "192.0.2.1")
    assert commands.calls == []
    assert (attempt.source, attempt.end, attempt.returncode) == ("192.0.2.1", RunEnd.NOT_STARTABLE, CANNOT_EXECUTE)
    assert attempt.detail == "the speaker's address is not an IP address in canonical form, so ssh is not given it"
    assert attempt.fix is None


@pytest.mark.parametrize(
    "answer",
    [
        CommandResult(returncode=TIMED_OUT, stderr="ssh: no answer within 30 s", end=RunEnd.TIMED_OUT),
        CommandResult(returncode=127, stderr="sh: ntpd: not found"),
        CommandResult(returncode=NOT_FOUND, stderr="ssh: command not found", end=RunEnd.NOT_FOUND),
    ],
    ids=["timed-out", "remote-127", "not-found"],
)
def test_the_attempt_keeps_how_the_call_ended(tmp_path: Path, answer: CommandResult) -> None:
    commands = RecordingCommands(answers={"ssh": answer})
    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
    assert (attempt.end, attempt.returncode, attempt.detail) == (answer.end, answer.returncode, answer.stderr)


@pytest.mark.os_linux
def test_the_setter_runs_ssh_through_the_shell_it_is_given(tmp_path: Path) -> None:
    # The shell's own login and known_hosts: the setter builds no shell of its own.
    words = tmp_path / "words"
    stand_in = tmp_path / "given-ssh"
    write_program(stand_in, f'echo "$@" > {words}')
    shell = SpeakerShell(SshSettings(user="admin", binary=str(stand_in)), state_dir=tmp_path / "given")
    attempt = SshClockSetter(ClockRepairSettings(), speaker_shell=shell, run=RecordingCommands()).set_from(
        "192.0.2.11", "192.0.2.1"
    )
    assert attempt.ok
    said = words.read_text(encoding="utf-8")
    assert f'UserKnownHostsFile="{tmp_path / "given" / "known_hosts"}"' in said
    assert said.endswith("admin@192.0.2.11 ntpd -q -n -p 192.0.2.1\n")


def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
    # A speaker on flaky Wi-Fi once held ssh past ConnectTimeout; only the subprocess timeout ends it.
    stand_in = tmp_path / "ssh"
    write_program(stand_in, "exec sleep 60")
    settings = ClockRepairSettings.model_construct(ssh_timeout_s=1)
    started = time.monotonic()
    ssh = SshSettings(binary=str(stand_in))
    attempt = _real(settings, ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
    assert (attempt.end, attempt.returncode) == (RunEnd.TIMED_OUT, TIMED_OUT)
    assert time.monotonic() - started < 10


def test_an_ssh_that_floods_its_output_is_a_failed_attempt_stopped_at_the_cap(tmp_path: Path) -> None:
    # 16 MiB, far past the cap: finite, so a setter running ssh uncapped would see exit 0.
    stand_in = tmp_path / "ssh"
    write_program(stand_in, "head -c 16777216 /dev/zero")
    ssh = SshSettings(binary=str(stand_in))
    attempt = _real(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
    assert (attempt.end, attempt.returncode, attempt.ok) == (RunEnd.OVER_CAP, OVER_CAP, False)
    assert attempt.detail.endswith("output over the cap (stdout, 65536 bytes)")


def _not_executable(path: Path) -> Path:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o644)
    return path


def _a_directory(path: Path) -> Path:
    path.mkdir()
    return path


def _no_shebang(path: Path) -> Path:
    # execve refuses a file with no #! line and no binary format (ENOEXEC); only a shell falls back.
    path.write_text("exit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


#: Real files a configured program path can name that exist and still cannot be started.
UNSTARTABLE: tuple[tuple[Callable[[Path], Path], int], ...] = (
    (_not_executable, errno.EACCES),
    (_a_directory, errno.EACCES),
    (_no_shebang, errno.ENOEXEC),
)
UNSTARTABLE_IDS = ("not-executable", "directory", "no-shebang")


@pytest.mark.parametrize(("make", "code"), UNSTARTABLE, ids=UNSTARTABLE_IDS)
def test_a_watchdog_ssh_binary_that_cannot_be_started_is_a_failed_attempt(
    tmp_path: Path, make: Callable[[Path], Path], code: int
) -> None:
    stand_in = make(tmp_path / "ssh")
    ssh = SshSettings(binary=str(stand_in))
    attempt = _real(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
    assert (attempt.source, attempt.returncode, attempt.ok) == ("192.0.2.1", CANNOT_EXECUTE, False)
    assert attempt.end is RunEnd.NOT_STARTABLE
    assert attempt.detail == f"{stand_in}: cannot be started: {os.strerror(code)}"


def test_the_detail_of_an_unstartable_ssh_stays_one_bounded_line(tmp_path: Path) -> None:
    # The settings refuse a control character in the binary; the shell still keeps its own line
    # to one line, so the path is built past them with a line break in it.
    stand_in = _a_directory(tmp_path / ("d" * 120))
    stand_in = _a_directory(stand_in / ("e" * 60 + "\n" + "e" * 59))
    ssh = SshSettings.model_construct(binary=str(stand_in))
    attempt = _real(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
    assert attempt.returncode == CANNOT_EXECUTE
    assert len(attempt.detail) <= 200
    assert "\n" not in attempt.detail
    assert attempt.detail.endswith(f"{'e' * 60} {'e' * 59}: cannot be started: {os.strerror(errno.EACCES)}")


# --- sources ------------------------------------------------------------------------------------


def test_the_sources_are_the_servers_then_the_gateway_then_the_pool(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ip": CommandResult(returncode=0, stdout=ROUTE)})
    settings = ClockRepairSettings(ntp_servers=("192.0.2.5", "time.example.org"))
    assert _setter(tmp_path, commands, settings).sources() == (
        "192.0.2.5",
        "time.example.org",
        "192.0.2.1",
        "pool.ntp.org",
    )
    (call,) = commands.calls
    assert (call.argv, call.timeout_s) == (("ip", "route", "show", "default"), 5)
    # The repair step reserves this before a speaker's first call: it is the lookup's own bound.
    assert _setter(tmp_path, commands, settings).sources_budget_s == call.timeout_s


def test_a_gateway_already_configured_is_tried_once(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ip": CommandResult(returncode=0, stdout=ROUTE)})
    settings = ClockRepairSettings(ntp_servers=("pool.ntp.org", "192.0.2.1"))
    assert _setter(tmp_path, commands, settings).sources() == ("pool.ntp.org", "192.0.2.1")


def test_a_source_named_again_in_another_case_is_tried_once(tmp_path: Path) -> None:
    # A host name is the same name in any case: the first spelling is the one tried.
    commands = RecordingCommands(answers={"ip": CommandResult(returncode=1)})
    settings = ClockRepairSettings(
        ntp_servers=("time.example.org", "TIME.Example.ORG"), fallback_server="Time.example.org"
    )
    assert _setter(tmp_path, commands, settings).sources() == ("time.example.org",)


def test_no_command_the_clock_repair_starts_sees_the_watchdog_s_own_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The settings variables carry the SMTP password and the ntfy token; ip, ssh-keygen and ssh need
    # none of them, while every other variable (HOME and PATH among them) is kept.
    monkeypatch.setenv("SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_PASSWORD", "example-secret")
    monkeypatch.setenv("STW_SSH_PROBE", "kept")
    commands = RecordingCommands(answers={"ip": CommandResult(returncode=0, stdout=ROUTE)})
    setter = _setter(tmp_path, commands)
    setter.set_from("192.0.2.11", setter.sources()[0])
    assert [call.argv[0] for call in commands.calls] == ["ip", "ssh-keygen", "ssh"]
    # Names only: a failing assert must not print the environment into a log.
    assert [[name for name in call.env if name.startswith("SOUNDTOUCH_WATCHDOG___")] for call in commands.calls] == [
        [],
        [],
        [],
    ]
    assert [call.env.get("STW_SSH_PROBE") for call in commands.calls] == ["kept", "kept", "kept"]


def test_no_ip_binary_skips_the_gateway(tmp_path: Path) -> None:
    missing = CommandResult(returncode=NOT_FOUND, stderr="ip: command not found")
    commands = RecordingCommands(answers={"ip": missing})
    settings = ClockRepairSettings(ntp_servers=("192.0.2.5",))
    assert _setter(tmp_path, commands, settings).sources() == ("192.0.2.5", "pool.ntp.org")


def test_a_failed_ip_call_is_no_gateway_whatever_it_printed(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ip": CommandResult(returncode=2, stdout=ROUTE)})
    assert _setter(tmp_path, commands).sources() == ("pool.ntp.org",)


def test_no_default_route_is_no_gateway(tmp_path: Path) -> None:
    commands = RecordingCommands(answers={"ip": CommandResult(returncode=0, stdout="")})
    assert _setter(tmp_path, commands).sources() == ("pool.ntp.org",)


@pytest.mark.parametrize("make", [make for make, _ in UNSTARTABLE], ids=UNSTARTABLE_IDS)
def test_an_ip_on_the_path_that_cannot_be_started_is_no_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[[Path], Path]
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make(bin_dir / "ip")
    # The only ip on PATH is unusable, so execvp reports this errno rather than a missing file.
    monkeypatch.setenv("PATH", str(bin_dir))
    settings = ClockRepairSettings(ntp_servers=("192.0.2.5",))
    assert _real(settings, ssh=SshSettings(), state_dir=tmp_path).sources() == ("192.0.2.5", "pool.ntp.org")


def test_the_fallback_server_follows_the_settings_and_empty_means_none(tmp_path: Path) -> None:
    no_gateway = CommandResult(returncode=0, stdout="")
    own = ClockRepairSettings(ntp_servers=("192.0.2.123",), fallback_server="time.example.com")
    none = ClockRepairSettings(ntp_servers=("192.0.2.123",), fallback_server="")
    commands = RecordingCommands(answers={"ip": no_gateway})
    assert _setter(tmp_path, commands, own).sources() == ("192.0.2.123", "time.example.com")
    assert _setter(tmp_path, commands, none).sources() == ("192.0.2.123",)


# --- the ports ----------------------------------------------------------------------------------


def test_both_setters_are_clock_setters(tmp_path: Path) -> None:
    setters: tuple[ClockSetter, ...] = (_setter(tmp_path, RecordingCommands()), RecordingClockSetter())
    assert all(setter.call_budget_s > 0 for setter in setters)


def test_the_recording_setter_answers_as_scripted_and_records_each_call() -> None:
    setter = RecordingClockSetter(source_list=("a.example", "b.example"), returncodes={"a.example": 255})
    assert setter.sources() == ("a.example", "b.example")
    assert not setter.set_from("192.0.2.11", "a.example").ok
    assert setter.set_from("192.0.2.11", "b.example").ok
    assert setter.calls == [("192.0.2.11", "a.example"), ("192.0.2.11", "b.example")]


# --- read_clock ---------------------------------------------------------------------------------


def test_read_clock_reads_only_the_clock_and_stamps_its_own_read_time() -> None:
    paths: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        return httpx2.Response(200, content=(FIXTURES / "clock_time_ok.xml").read_bytes())

    reader: SpeakerReader = HttpSpeakerReader(
        httpx2.Client(transport=httpx2.MockTransport(handle)), budget_s=LIMITS.speaker_budget_s, now=lambda: 42
    )
    assert reader.read_clock(DEVICE) == ClockReading(epoch=1_790_519_117, read_at=42)
    assert paths == ["/clockTime"]


def test_an_unreadable_clock_reads_as_no_epoch_at_the_time_it_was_tried() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    reader = HttpSpeakerReader(
        httpx2.Client(transport=httpx2.MockTransport(handle)), budget_s=LIMITS.speaker_budget_s, now=lambda: 42
    )
    assert reader.read_clock(DEVICE) == ClockReading(epoch=None, read_at=42)


def test_read_clock_sends_nothing_once_its_own_deadline_passed_and_reads_no_epoch() -> None:
    paths: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        return httpx2.Response(200, content=(FIXTURES / "clock_time_ok.xml").read_bytes())

    readings: list[float] = []

    def monotonic() -> float:
        # The deadline is taken at 0 s; every later reading is past it, as after a stalled host.
        readings.append(0.0 if not readings else LIMITS.speaker_budget_s + 1)
        return readings[-1]

    reader = HttpSpeakerReader(
        httpx2.Client(transport=httpx2.MockTransport(handle)),
        budget_s=LIMITS.speaker_budget_s,
        clock=monotonic,
        now=lambda: 42,
    )
    assert reader.read_clock(DEVICE) == ClockReading(epoch=None, read_at=42)
    assert paths == []
