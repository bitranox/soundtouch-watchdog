"""The install-service command end to end: real CLI, real unit rendering, doubles at every host seam.

The doubles stand where the host is (systemctl, systemd-run, the user database, the files under /etc,
the clock): nothing here touches the real system. What ``self-check`` prints is rendered by the
real ``render_self_check_json`` from a real report and parsed by the real adapter's parser, so the
use case judges exactly the envelope a real ``self-check --json`` prints.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pytest
import tomlkit
from lib_layered_config import Config
from message_levels import every_message

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.exit_codes import ExitCode
from soundtouch_watchdog.adapters.cli.render_self_check import render_self_check_json
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    StateSettings,
    WatchdogSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.clock import KnownPrograms
from soundtouch_watchdog.adapters.memory.install import (
    CONFIG_DIRECTORY,
    HOME_DIRECTORIES,
    RUNNING,
    WALL_CLOCK_START,
    FakeAccounts,
    FakeExecutables,
    FakeTargets,
    InstallDoubles,
    MemoryFiles,
    RecordingSystemctl,
    ScriptedSelfCheck,
    SteppedSleep,
    install_ports_in_memory,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeStream, ManualMonotonic
from soundtouch_watchdog.adapters.process import TIMED_OUT
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.access import probe_state_access
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.adapters.systemd.host import home_directories, parse_self_check
from soundtouch_watchdog.application.install_ports import (
    Account,
    CommandResult,
    ExecutableAccess,
    ExecutableTarget,
    HostFacts,
    InstallPorts,
    SelfCheckRun,
)
from soundtouch_watchdog.application.install_service import InstallRequest, check_installable, install_checked
from soundtouch_watchdog.application.install_verdict import (
    EXIT_CODES,
    HISTORY_KINDS,
    NEVER_BLOCKING_KINDS,
    NOT_YET_RUN_SUMMARY,
    PENDING_AFTER_AN_EARLIER_SERVE,
    PENDING_SINCE_START,
    VERIFIED_SUMMARY,
)
from soundtouch_watchdog.application.pass_guard import ProcessDeadline, SiteWaves, StopSizing
from soundtouch_watchdog.application.self_check import (
    Problem,
    ProblemKind,
    SelfCheckConfig,
    SelfCheckReport,
    SelfCheckVerdict,
    StateSummary,
    run_self_check,
)
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses
from soundtouch_watchdog.application.systemd_unit import DROPIN_NAME, RunIdentity, UnitTimings, service_sandbox
from soundtouch_watchdog.application.unit_status import SHOWN
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.account_repair import latch_words

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.application.systemd_unit import UnitProperty

NOW = 1_790_519_120
USER = "soundtouch-watchdog"
EXE = "/opt/soundtouch-watchdog/bin/soundtouch-watchdog"
UNIT_PATH = PurePosixPath("/etc/systemd/system/soundtouch-watchdog.service")
DROPIN_PATH = CONFIG_DIRECTORY / DROPIN_NAME
STATE_DIRECTORY = PurePosixPath("/var/lib/soundtouch-watchdog")
AS_ROOT = HostFacts(root=True)
SENTINELS = ("SENTINEL-SMTP-PASSWORD-4711", "SENTINEL-NTFY-TOKEN-4711", "SENTINEL-HEARTBEAT-4711")
#: self-check's exit code per verdict, as its command maps them.
_SELF_CHECK_EXIT = {
    SelfCheckVerdict.OK: 0,
    SelfCheckVerdict.PROBLEMS: 1,
    SelfCheckVerdict.STATE_UNREADABLE: 2,
    SelfCheckVerdict.CONFIG: 78,
}


@dataclasses.dataclass
class Host:
    """Every double one install acts through, for the assertions."""

    accounts: FakeAccounts
    targets: FakeTargets
    executables: FakeExecutables
    files: MemoryFiles
    systemctl: RecordingSystemctl
    self_check: ScriptedSelfCheck
    sleep: SteppedSleep
    host: HostFacts = AS_ROOT
    homes: tuple[PurePosixPath, ...] = HOME_DIRECTORIES

    def ports(self) -> InstallPorts:
        return dataclasses.replace(
            install_ports_in_memory(
                InstallDoubles(
                    host=self.host,
                    accounts=self.accounts,
                    targets=self.targets,
                    executables=self.executables,
                    files=self.files,
                    systemctl=self.systemctl,
                    self_check=self.self_check,
                    sleep=self.sleep,
                    homes=self.homes,
                )
            ),
            running_executable=lambda: EXE,
        )


#: What self-check reports for the defaults and a one-wave site: serve's docstring figure.
ONE_WAVE = StopSizing(latency_s=381.0, site=SiteWaves())


#: When the unit is started, on the doubles' wall clock (no wait slept yet).
STARTED_AT = int(WALL_CLOCK_START)
#: A pass that started an hour before the unit's start: one of the passes before it.
EARLIER_PASS = STARTED_AT - 3600


def _as_the_unit_names_it(stdout: str, state_file: PurePosixPath) -> str:
    """The real renderer's JSON with the state file as the unit names it.

    The fake report carries the string the service's own self-check would print for that path.
    """
    document = json.loads(stdout)
    document["data"]["state_file"] = str(state_file)
    return json.dumps(document)


def _report(
    *problems: tuple[ProblemKind, str] | Problem,
    state: PurePosixPath = STATE_DIRECTORY,
    stop: StopSizing | None = ONE_WAVE,
    last_pass_at: int | None = None,
    failing_since: int | None = None,
    corrupt_moved_to: str | None = None,
) -> CommandResult:
    """``self-check --json``'s output for these problems, rendered by the real renderer.

    ``last_pass_at`` gives the report a state whose last completed pass started then;
    ``failing_since`` one whose streak of failing passes began then; ``corrupt_moved_to`` one whose
    unreported corrupt notice names that path. A problem given as a :class:`Problem` keeps what
    else it names (the notifier of a ``notifier-failing``).
    """
    failing = FailingPasses() if failing_since is None else FailingPasses(consecutive=1, since=failing_since)
    notice = None if corrupt_moved_to is None else CorruptNotice(moved_to=Path(corrupt_moved_to), found_at=EARLIER_PASS)
    summary = (
        None
        if last_pass_at is None and failing_since is None and notice is None
        else StateSummary(
            last_pass_at=last_pass_at,
            last_pass_age_s=None if last_pass_at is None else 0,
            stale=False,
            failing_passes=failing,
            corrupt_notice=notice,
            alerting=0,
            notifier_streaks={},
        )
    )
    report = SelfCheckReport(
        state_path=Path(state / "state.json"),
        checked_at=NOW,
        config=SelfCheckConfig(
            notifiers=("ntfy",),
            health_notifiers=("ntfy",),
            heartbeat=False,
            site_pass_s=600,
            stale_after_site_intervals=2,
            no_notifier="none",
            sends_nothing=False,
            sends_nothing_message="",
            latch_words=latch_words(()),
        ),
        state=summary,
        problems=tuple(problem if isinstance(problem, Problem) else Problem(*problem) for problem in problems),
    )
    stdout = _as_the_unit_names_it(render_self_check_json(report, stop=stop), state / "state.json")
    return CommandResult(returncode=_SELF_CHECK_EXIT[report.verdict], stdout=stdout)


MISSING = _report((ProblemKind.STATE_MISSING, "no state file at /var/lib/soundtouch-watchdog/state.json"))
NO_PASS = _report((ProblemKind.NONE_COMPLETED, "no pass has completed yet"))
#: A report with nothing to say, from a state whose last pass began in the second of the unit's start.
ALL_GOOD = _report(last_pass_at=STARTED_AT)


def _host(
    *outputs: CommandResult, host: HostFacts = AS_ROOT, homes: tuple[PurePosixPath, ...] = HOME_DIRECTORIES
) -> Host:
    return Host(
        accounts=FakeAccounts(users={USER: Account(name=USER, uid=990, gid=990)}, groups={USER: 990}),
        targets=FakeTargets(),
        executables=FakeExecutables(access={PurePosixPath(EXE): ExecutableAccess.OK}),
        files=MemoryFiles(),
        systemctl=RecordingSystemctl(),
        self_check=ScriptedSelfCheck(list(outputs) or [MISSING, NO_PASS]),
        sleep=SteppedSleep(),
        host=host,
        homes=homes,
    )


def _data(**watchdog: Any) -> dict[str, Any]:
    return {"watchdog": {"service_url": "http://192.0.2.10:8000", "ntfy": {"topic": "watchdog-home"}, **watchdog}}


def _factory(
    host: Host,
    data: dict[str, Any] | None = None,
    *,
    host_addresses: dict[str, tuple[str, ...] | None] | None = None,
) -> Callable[[], AppServices]:
    config = Config(data if data is not None else _data(), {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = build_testing(now=NOW, host_addresses=host_addresses)
        return dataclasses.replace(services, get_config=get_config, install_ports=host.ports)

    return build


def _run(
    cli_runner: CliRunner,
    host: Host,
    *args: str,
    data: dict[str, Any] | None = None,
    host_addresses: dict[str, tuple[str, ...] | None] | None = None,
) -> Result:
    factory = _factory(host, data, host_addresses=host_addresses)
    return cli_runner.invoke(cli_mod.cli, ["install-service", *args], obj=factory)


def _run_root(cli_runner: CliRunner, host: Host, root: tuple[str, ...], *args: str) -> Result:
    """``root`` (``--profile``, ``--set``) goes before the command, ``args`` after it."""
    return cli_runner.invoke(cli_mod.cli, [*root, "install-service", *args], obj=_factory(host))


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _errors(result: Result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.startswith("Error:")]


def _nothing_done(host: Host) -> bool:
    return not host.files.writes and not host.systemctl.calls and not host.self_check.runs


#: The unit's sandbox, as the check gets it.
SANDBOX = service_sandbox(RunIdentity(user=USER, group=USER), state_directory_name=STATE_DIRECTORY.name)
#: systemctl's question after the start: does the unit run?
SHOW = ("show", "-p", SHOWN, "soundtouch-watchdog.service")
#: systemctl's first question: is systemd new enough for systemd-run --service-type=exec?
VERSION = ("--version",)
ENABLE = ("enable", "soundtouch-watchdog.service")
#: The start: a restart, so a unit that already ran runs what was just written (a stopped one starts).
RESTART = ("restart", "soundtouch-watchdog.service")


# --- the doubles --------------------------------------------------------------------------------


def test_each_double_reaches_its_port_and_by_default_the_caller_is_not_root() -> None:
    doubles = InstallDoubles(host=AS_ROOT, homes=(PurePosixPath("/opt/homes"),))

    ports = install_ports_in_memory(doubles)

    pairs = [
        (ports.host, doubles.host),
        (ports.accounts, doubles.accounts),
        (ports.resolve_executable, doubles.targets),
        (ports.inspect_executable, doubles.executables),
        (ports.files, doubles.files),
        (ports.systemctl, doubles.systemctl),
        (ports.self_check, doubles.self_check),
        (ports.sleep, doubles.sleep),
    ]
    assert all(port is double for port, double in pairs)
    assert ports.home_directories() == (PurePosixPath("/opt/homes"),)
    doubles.sleep(5.0)
    assert (ports.monotonic(), ports.clock()) == (5.0, WALL_CLOCK_START + 5.0)
    assert install_ports_in_memory().host == HostFacts(root=False)


# --- --print ------------------------------------------------------------------------------------


def test_print_shows_the_unit_and_the_dropin_under_their_paths_and_changes_nothing(cli_runner: CliRunner) -> None:
    # Not root: --print needs no root.
    host = _host(host=HostFacts(root=False))
    result = _run(cli_runner, host, "--print", "--exec", EXE)
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == f"# {UNIT_PATH}"
    assert f'ExecStart="{EXE}" serve' in lines
    assert "User=soundtouch-watchdog" in lines
    assert "TimeoutStopSec=441" in lines
    assert f"# {DROPIN_PATH}" in lines
    assert lines[-1] == 'directory = "/var/lib/soundtouch-watchdog"'
    assert _nothing_done(host)
    assert not host.executables.asked


def test_print_escapes_percent_dollar_blanks_and_non_ascii_in_the_executable(cli_runner: CliRunner) -> None:
    host = _host()
    result = _run(cli_runner, host, "--print", "--exec", "/opt/w %n $HOME ü/soundtouch-watchdog")
    assert result.exit_code == 0, result.output
    assert 'ExecStart="/opt/w %%n $HOME ü/soundtouch-watchdog" serve' in result.stdout.splitlines()


def test_print_json_is_one_envelope_with_the_paths_and_texts(cli_runner: CliRunner) -> None:
    host = _host()
    result = _run(cli_runner, host, "--print", "--json", "--exec", EXE)
    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    data = envelope["data"]
    assert (envelope["ok"], envelope["command"], data["printed_only"]) == (True, "install-service", True)
    assert (data["unit_path"], data["dropin_path"]) == (str(UNIT_PATH), str(DROPIN_PATH))
    assert f'ExecStart="{EXE}" serve' in data["unit"]
    assert tomlkit.parse(data["dropin"]).unwrap() == {"watchdog": {"state": {"directory": str(STATE_DIRECTORY)}}}
    assert (data["timeout_stop_s"], data["stop_latency_s"]) == (441, 381.0)
    assert data["stop"] == {"from": "this-command", "speaker_waves": 1, "stream_waves": 1, "speakers_in_state": 0}
    assert data["verification"] == {
        "outcome": "not-checked",
        "exit_code": 0,
        "problems": [],
        "before_start": [],
        "stood_before": [],
        "never_blocking": [],
        "summary": "",
    }
    assert (data["written"], data["started"]) == ([], False)
    assert _nothing_done(host)


def test_print_uses_the_running_executable_when_none_is_named(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(), "--print")
    assert result.exit_code == 0, result.output
    assert f'ExecStart="{EXE}" serve' in result.stdout.splitlines()


# --- the stop timeout ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "data", "timeout"),
    [
        ((), _data(), 441),
        (("--speakers", "8"), _data(), 441),
        (("--speakers", "17"), _data(), 441 + 120),
        (("--streams", "10"), _data(), 441 + 15),
        ((), _data(intervals={"site_pass_s": 900, "pass_deadline_s": 400}), 541),
    ],
    ids=["defaults", "one-speaker-wave", "three-speaker-waves", "two-stream-waves", "longer-deadline"],
)
def test_the_stop_timeout_is_derived_from_the_settings_and_the_site(
    cli_runner: CliRunner, args: tuple[str, ...], data: dict[str, Any], timeout: int
) -> None:
    result = _run(cli_runner, _host(), "--print", "--json", "--exec", EXE, *args, data=data)
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["timeout_stop_s"] == timeout
    assert f"TimeoutStopSec={timeout}" in _envelope(result)["data"]["unit"]


def test_the_unit_takes_its_restart_delay_and_stop_margin_from_the_settings(cli_runner: CliRunner) -> None:
    data = _data(service_manager={"restart_sec_s": 90, "stop_margin_s": 120})
    result = _run(cli_runner, _host(), "--print", "--json", "--exec", EXE, data=data)
    assert result.exit_code == 0, result.output
    unit = _envelope(result)["data"]["unit"].splitlines()
    assert "RestartSec=90" in unit
    assert "TimeoutStopSec=501" in unit


def test_every_systemctl_and_self_check_call_is_bounded_by_the_configured_command_timeout(
    cli_runner: CliRunner,
) -> None:
    host = _host(MISSING, NO_PASS)
    result = _run(cli_runner, host, data=_data(service_manager={"command_timeout_s": 200}))
    assert result.exit_code == 0, result.output
    assert len(host.systemctl.calls) == 6, "control: the install made its systemctl calls"
    # The restart alone waits for the old serve to stop: TimeoutStopSec (441 s) on top.
    expected = [441 + 200 if call == RESTART else 200 for call in host.systemctl.calls]
    assert RESTART in host.systemctl.calls, "control: the install restarted the unit"
    assert host.systemctl.timeouts == expected
    assert host.self_check.timeouts == [200, 200]


# --- the restart waits for the old serve's stop -------------------------------------------------


class _StopsSlowly(RecordingSystemctl):
    """systemctl whose ``restart`` takes ``stop_s`` seconds, the old serve's stop.

    A restart given less time answers as the real port does when its call times out.
    """

    def __init__(self, stop_s: int) -> None:
        super().__init__()
        self.stop_s = stop_s

    def __call__(self, *arguments: str, timeout_s: int) -> CommandResult:
        answer = super().__call__(*arguments, timeout_s=timeout_s)
        if arguments[:1] == ("restart",) and timeout_s < self.stop_s:
            return CommandResult(returncode=TIMED_OUT, stderr=f"systemctl: no answer within {timeout_s} s")
        return answer


#: What self-check reports for the defaults and a site of two speaker waves (9 to 16 speakers).
TWO_SPEAKER_WAVES = StopSizing(latency_s=441.0, site=SiteWaves(speakers=2))


@pytest.mark.parametrize(
    ("stop", "stop_s", "restart_timeout"),
    [(ONE_WAVE, 400, 441 + 120), (TWO_SPEAKER_WAVES, 480, 501 + 120)],
    ids=["one-wave", "two-speaker-waves"],
)
def test_a_restart_waiting_for_a_slow_stop_within_the_stop_timeout_succeeds(
    cli_runner: CliRunner, stop: StopSizing, stop_s: int, restart_timeout: int
) -> None:
    # The old serve takes longer to stop than the command timeout (120 s) but less than the unit's
    # TimeoutStopSec, within which systemd itself waits for it.
    host = _host(_report((ProblemKind.NONE_COMPLETED, "no pass has completed yet"), stop=stop), NO_PASS)
    host.systemctl = _StopsSlowly(stop_s)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["verification"]["summary"] == NOT_YET_RUN_SUMMARY
    assert host.systemctl.timeouts[host.systemctl.calls.index(RESTART)] == restart_timeout
    assert _envelope(result)["data"]["timeout_stop_s"] + 120 == restart_timeout


def test_a_restart_slower_than_the_stop_timeout_still_fails_with_2(cli_runner: CliRunner) -> None:
    # Control: the stand-in does fail a restart given too little time.
    host = _host(MISSING, NO_PASS)
    host.systemctl = _StopsSlowly(441 + 120 + 1)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    summary = _envelope(result)["data"]["verification"]["summary"]
    assert summary.startswith("failed: systemctl restart soundtouch-watchdog.service"), summary


def test_the_text_output_says_how_long_the_restart_may_wait_before_the_report(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(MISSING, NO_PASS))
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == "stopping the old serve (up to 561 s)"
    assert lines[1].startswith("unit:"), lines


def test_json_keeps_its_one_envelope_and_says_the_restart_wait_on_stderr(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(MISSING, NO_PASS), "--json")
    assert result.exit_code == 0, result.output
    assert "stopping the old serve" not in result.stdout
    assert _envelope(result)["data"]["started"] is True
    assert result.stderr.splitlines() == ["stopping the old serve (up to 561 s)"]


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_no_restart_says_nothing_of_a_stop(cli_runner: CliRunner, as_json: bool) -> None:
    flags = ["--json"] if as_json else []
    no_start = _run(cli_runner, _host(MISSING), "--no-start", *flags)
    assert no_start.exit_code == 0, no_start.output
    failing_enable = _host(MISSING, NO_PASS)
    failing_enable.systemctl.failing[ENABLE] = CommandResult(returncode=1, stderr="enable refused")
    refused = _run(cli_runner, failing_enable, *flags)
    assert refused.exit_code == 2, refused.output
    assert RESTART not in failing_enable.systemctl.calls, "control: the install stopped before the restart"
    for result in (no_start, refused):
        assert "stopping the old serve" not in result.output


def test_the_install_says_the_restart_wait_before_it_restarts() -> None:
    events: list[object] = []

    class Progress:
        def restarting(self, *, timeout_s: int) -> None:
            events.append(("progress", timeout_s))

    host = _host(MISSING, NO_PASS)
    host.systemctl.on_call = events.append
    request = InstallRequest(
        identity=RunIdentity(user=USER, group=USER),
        unit_name=UNIT_PATH.name,
        executable=EXE,
        profile=None,
        stop=ONE_WAVE,
        timings=UnitTimings(restart_sec_s=60, stop_margin_s=60),
        command_timeout_s=120,
    )
    ports = host.ports()
    outcome = install_checked(check_installable(request, ports=ports), ports=ports, progress=Progress())
    assert outcome.started
    restart = events.index(RESTART)
    assert events[restart - 1] == ("progress", 561)
    assert events.count(("progress", 561)) == 1


# --- refusals (78), nothing written -------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_a_caller_that_is_not_root_is_refused(cli_runner: CliRunner, as_json: bool) -> None:
    host = _host(host=HostFacts(root=False))
    result = _run(cli_runner, host, *(["--json"] if as_json else []))
    assert result.exit_code == 78, result.output
    assert "run it as root (sudo), or with --print" in _errors(result)[0]
    if as_json:
        assert (_envelope(result)["ok"], _envelope(result)["error"]["kind"]) == (False, "config")
    assert _nothing_done(host)


def test_a_missing_user_and_group_are_refused_with_the_commands_that_create_them(cli_runner: CliRunner) -> None:
    host = _host()
    host.accounts.users.clear()
    host.accounts.groups.clear()
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    assert _errors(result) == [
        "Error: the group soundtouch-watchdog does not exist; install-service never creates it: "
        "groupadd --system soundtouch-watchdog",
        "Error: the user soundtouch-watchdog does not exist; install-service never creates it: "
        "useradd --system --no-create-home --shell /usr/sbin/nologin --gid soundtouch-watchdog soundtouch-watchdog",
    ]
    assert _nothing_done(host)


def test_a_missing_group_alone_is_refused(cli_runner: CliRunner) -> None:
    host = _host()
    host.accounts.groups.clear()
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    assert _errors(result) == [
        "Error: the group soundtouch-watchdog does not exist; install-service never creates it: "
        "groupadd --system soundtouch-watchdog"
    ]
    assert _nothing_done(host)


def test_a_missing_user_alone_is_refused(cli_runner: CliRunner) -> None:
    host = _host()
    host.accounts.users.clear()
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 78, result.output
    assert _envelope(result)["error"]["message"].startswith("the user soundtouch-watchdog does not exist")
    assert _nothing_done(host)


@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_root_as_the_run_user_is_refused_by_name(cli_runner: CliRunner, print_only: bool) -> None:
    host = _host()
    result = _run(cli_runner, host, "--user", "root", *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    assert "serve never runs as root" in result.stderr
    assert _nothing_done(host)


def test_a_run_user_with_uid_0_under_another_name_is_refused(cli_runner: CliRunner) -> None:
    host = _host()
    host.accounts.users["toor"] = Account(name="toor", uid=0, gid=0)
    result = _run(cli_runner, host, "--user", "toor")
    assert result.exit_code == 78, result.output
    assert _errors(result) == ["Error: the user toor has uid 0 (root): serve never runs as root"]
    assert _nothing_done(host)


@pytest.mark.parametrize(
    "executable",
    ["/home/owner/.local/bin/soundtouch-watchdog", "/root/.local/bin/soundtouch-watchdog", "/run/user/0/bin/x"],
    ids=["home", "root", "run-user"],
)
@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_an_executable_under_a_home_directory_is_refused(
    cli_runner: CliRunner, executable: str, print_only: bool
) -> None:
    host = _host()
    host.executables.access[PurePosixPath(executable)] = ExecutableAccess.OK
    result = _run(cli_runner, host, "--exec", executable, *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    assert "which the unit's ProtectHome= hides from the service" in _errors(result)[0]
    assert _nothing_done(host)


def test_a_path_that_only_starts_like_a_home_directory_is_not_refused(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(), "--print", "--exec", "/homeless/bin/soundtouch-watchdog")
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("access", "says"),
    [(ExecutableAccess.MISSING, "does not exist"), (ExecutableAccess.DENIED, "may not read and execute")],
    ids=["missing", "denied"],
)
def test_an_executable_the_run_user_cannot_run_is_refused(
    cli_runner: CliRunner, access: ExecutableAccess, says: str
) -> None:
    host = _host()
    host.executables.access[PurePosixPath(EXE)] = access
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    assert says in _errors(result)[0]
    # Asked for the run user, with the group the unit runs with.
    assert host.executables.asked == [(PurePosixPath(EXE), USER, 990)]
    assert _nothing_done(host)


def test_an_executable_path_systemd_refuses_is_refused(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(), "--print", "--exec", '/opt/a"b/soundtouch-watchdog')
    assert result.exit_code == 78, result.output
    assert "which systemd refuses in an executable's path" in _errors(result)[0]


def test_a_relative_executable_is_refused(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(), "--print", "--exec", "bin/soundtouch-watchdog")
    assert result.exit_code == 78, result.output
    assert "is not an absolute path" in _errors(result)[0]


def test_no_running_executable_and_no_exec_is_refused(cli_runner: CliRunner) -> None:
    # build_testing's own doubles: a host whose running command no unit could start (python -m).
    config = Config(_data(), {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        return dataclasses.replace(build_testing(now=NOW), get_config=get_config)

    result = cli_runner.invoke(cli_mod.cli, ["install-service", "--print"], obj=build)
    assert result.exit_code == 78, result.output
    assert "name the one the service runs with --exec PATH" in _errors(result)[0]


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (("--user", "-rf"), "--user '-rf' is not a name"),
        (("--group", "Wheel Group"), "--group 'Wheel Group' is not a name"),
        (("--unit-name", "../evil.service"), "--unit-name '../evil.service' is not a plain systemd service name"),
        (("--unit-name", "watchdog@.service"), "is not a plain systemd service name"),
        (("--unit-name", "watchdog.timer"), "is not a plain systemd service name"),
    ],
    ids=["option-like-user", "blank-in-group", "path-in-unit", "template-unit", "not-a-service"],
)
def test_a_name_systemd_or_useradd_would_refuse_is_refused(
    cli_runner: CliRunner, args: tuple[str, ...], says: str
) -> None:
    host = _host()
    result = _run(cli_runner, host, *args)
    assert result.exit_code == 78, result.output
    assert says in result.stderr
    assert _nothing_done(host)


def test_an_existing_dropin_with_other_content_is_refused_and_kept(cli_runner: CliRunner) -> None:
    host = _host()
    foreign = b'[watchdog.state]\ndirectory = "/srv/elsewhere"\n'
    host.files.files[DROPIN_PATH] = foreign
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 78, result.output
    assert "is already there with other content: install-service does not replace it" in _errors(result)[0]
    assert host.files.files[DROPIN_PATH] == foreign
    assert _nothing_done(host)


@pytest.mark.parametrize(
    "option", [("--set", "watchdog.ntfy.topic=other"), ("--env-file", __file__)], ids=["set", "env"]
)
@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_a_command_line_override_is_refused_since_serve_never_sees_it(
    cli_runner: CliRunner, option: tuple[str, str], print_only: bool
) -> None:
    host = _host()
    result = _run_root(cli_runner, host, option, *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    assert "writes a unit that runs serve without --set or --env-file" in _errors(result)[0]
    # The one file to put them in: the app layer's config.toml, where config-deploy's companions
    # in config.d only show every key commented out.
    assert f"{CONFIG_DIRECTORY.parent / 'config.toml'}" in _errors(result)[0]
    assert _nothing_done(host)


def test_the_override_refusal_names_the_profile_s_config_toml(cli_runner: CliRunner) -> None:
    host = _host()
    result = _run_root(cli_runner, host, ("--profile", "haus1", "--set", "watchdog.ntfy.topic=other"))
    assert result.exit_code == 78, result.output
    assert f"{CONFIG_DIRECTORY.parent / 'profile' / 'haus1' / 'config.toml'}" in _errors(result)[0]


def test_wait_with_no_start_is_refused_as_a_usage_error_with_2(cli_runner: CliRunner) -> None:
    host = _host()
    result = _run(cli_runner, host, "--no-start", "--wait", "30", "--json")
    assert result.exit_code == 2, result.output
    assert _envelope(result)["error"]["kind"] == "usage"
    assert _nothing_done(host)


# --- installing ---------------------------------------------------------------------------------


def test_an_install_writes_checks_reloads_starts_and_says_not_yet_run(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    result = _run(cli_runner, host)
    assert result.exit_code == 0, result.output
    # The drop-in first: the check before the start reads it; the unit after it, sized from it.
    assert host.files.writes == [DROPIN_PATH, UNIT_PATH]
    assert 'ExecStart="/opt/soundtouch-watchdog/bin/soundtouch-watchdog" serve' in host.files.files[UNIT_PATH].decode()
    assert tomlkit.parse(host.files.files[DROPIN_PATH].decode()).unwrap() == {
        "watchdog": {"state": {"directory": str(STATE_DIRECTORY)}}
    }
    # The unit's status right after the start, and again after the check.
    assert host.systemctl.calls == [VERSION, ("daemon-reload",), ENABLE, RESTART, SHOW, SHOW]
    # Twice in the unit's sandbox through the unit's executable: before the start and after it.
    assert host.self_check.runs == [(SANDBOX, (EXE, "self-check", "--json"))] * 2
    lines = result.stdout.splitlines()
    assert "pending:        no pass has completed yet" in lines
    assert lines[-1] == NOT_YET_RUN_SUMMARY


def test_an_install_whose_self_check_reports_nothing_is_verified(cli_runner: CliRunner) -> None:
    host = _host(MISSING, ALL_GOOD)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification == {
        "outcome": "verified",
        "exit_code": 0,
        "problems": [],
        "before_start": [],
        "stood_before": [],
        "never_blocking": [],
        "summary": VERIFIED_SUMMARY,
    }
    assert _envelope(result)["data"]["started"] is True


def test_the_missing_state_file_after_the_start_is_still_not_yet_run(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(MISSING, MISSING))
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == NOT_YET_RUN_SUMMARY


def test_a_problem_before_the_start_fails_the_install_with_self_checks_code_and_starts_nothing(
    cli_runner: CliRunner,
) -> None:
    no_notifier = _report(
        (ProblemKind.NO_NOTIFIER, "no notifier is configured"),
        (ProblemKind.STATE_MISSING, "no state file at /var/lib/soundtouch-watchdog/state.json"),
    )
    host = _host(no_notifier)
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]
    lines = result.stdout.splitlines()
    assert "problem:        no notifier is configured" in lines
    assert lines[-1] == "failed: self-check as soundtouch-watchdog exited 78; the unit was written but not started"
    assert "started:        no" in lines


_LOCK_LINE = "this user cannot make or open the state lock file"
_NOTIFIER_LINE = "the ntfy notifier failed 3 delivery(ies) in a row; last: 403"


@pytest.mark.parametrize(
    ("after", "line"),
    [
        (_report((ProblemKind.LOCK_UNAVAILABLE, _LOCK_LINE)), _LOCK_LINE),
        (
            _report(
                (ProblemKind.NONE_COMPLETED, "no pass has completed yet"), (ProblemKind.LOCK_UNAVAILABLE, _LOCK_LINE)
            ),
            _LOCK_LINE,
        ),
        (_report((ProblemKind.NOTIFIER_FAILING, _NOTIFIER_LINE), last_pass_at=STARTED_AT), _NOTIFIER_LINE),
    ],
    ids=["another-problem", "not-yet-run-plus-another", "history-after-a-pass-since-the-start"],
)
def test_any_other_problem_after_the_start_fails_with_its_exit_code(
    cli_runner: CliRunner, after: CommandResult, line: str
) -> None:
    host = _host(MISSING, after)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 1, result.output
    envelope = _envelope(result)
    assert envelope["ok"] is False
    verification = envelope["data"]["verification"]
    assert (verification["outcome"], verification["exit_code"]) == ("failed", 1)
    assert line in verification["problems"]
    assert verification["summary"] == "failed: self-check as soundtouch-watchdog exited 1"


def test_a_corrupt_state_fails_with_self_checks_exit_2(cli_runner: CliRunner) -> None:
    corrupt = _report((ProblemKind.STATE_CORRUPT, "the state file is corrupt"))
    result = _run(cli_runner, _host(MISSING, corrupt))
    assert result.exit_code == 2, result.output


def test_a_state_file_outside_the_units_state_directory_fails_with_78(cli_runner: CliRunner) -> None:
    elsewhere = _report((ProblemKind.STATE_MISSING, "no state file"), state=PurePosixPath("/srv/watchdog-state"))
    host = _host(elsewhere)
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    assert any(
        "a configuration layer above" in line and str(DROPIN_PATH) in line for line in result.stdout.splitlines()
    )
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]


def test_a_refused_configuration_envelope_from_self_check_fails_with_its_code(cli_runner: CliRunner) -> None:
    refused = CommandResult(
        returncode=78,
        stdout=json.dumps({"ok": False, "command": "self-check", "error": {"kind": "config", "message": "bad url"}}),
    )
    result = _run(cli_runner, _host(refused), "--json")
    assert result.exit_code == 78, result.output
    assert _envelope(result)["data"]["verification"]["problems"] == ["bad url"]


@pytest.mark.parametrize(
    ("code", "said"),
    [
        (1, "Failed to start transient service unit: Access denied"),
        (124, "systemd-run: no answer within 120 s"),
        (126, "soundtouch-watchdog: Permission denied"),
        (127, "systemd-run: command not found"),
        (203, "Main process exited, status=203/EXEC"),
    ],
    ids=["runner-refused", "timed-out", "denied", "not-found", "exec"],
)
def test_a_self_check_that_prints_no_envelope_could_not_tell_exit_2_naming_the_runners_code(
    cli_runner: CliRunner, code: int, said: str
) -> None:
    host = _host(CommandResult(returncode=code, stdout="", stderr=f"{said}\n"))
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["problems"] == [f"self-check printed no JSON envelope (exit {code}): {said}"]
    assert verification["summary"].startswith("failed: self-check as soundtouch-watchdog printed no report")
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]


def test_a_report_with_an_exit_code_self_check_never_gives_could_not_tell(cli_runner: CliRunner) -> None:
    odd = dataclasses.replace(_report((ProblemKind.NO_NOTIFIER, "none")), returncode=137)
    result = _run(cli_runner, _host(odd))
    assert result.exit_code == 2, result.output


def test_a_failing_systemctl_call_fails_the_install_with_exit_2_quoting_it(cli_runner: CliRunner) -> None:
    host = _host()
    host.systemctl.failing[ENABLE] = CommandResult(returncode=1, stderr="Failed to enable unit: Unit file is masked.\n")
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["problems"] == [
        "systemctl enable soundtouch-watchdog.service exited 1",
        "Failed to enable unit: Unit file is masked.",
    ]
    assert _envelope(result)["data"]["started"] is False


class UnwritableFiles(MemoryFiles):
    """A file system that refuses every write, as a read-only /etc does."""

    def write(self, path: PurePosixPath, data: bytes) -> None:
        raise PermissionError(13, "Permission denied", str(path))


def test_a_write_the_system_refuses_ends_the_command_with_exit_2_as_one_envelope(cli_runner: CliRunner) -> None:
    host = _host()
    host.files = UnwritableFiles()
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    error = _envelope(result)["error"]
    assert error["kind"] == "internal"
    assert error["message"] == f"PermissionError: [Errno 13] Permission denied: '{DROPIN_PATH}'"
    assert host.systemctl.calls == [VERSION]
    assert not host.self_check.runs


def test_a_failing_daemon_reload_starts_nothing(cli_runner: CliRunner) -> None:
    host = _host()
    host.systemctl.failing[("daemon-reload",)] = CommandResult(returncode=1, stderr="Access denied\n")
    result = _run(cli_runner, host)
    assert result.exit_code == 2, result.output
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]
    assert len(host.self_check.runs) == 1


def test_a_failing_daemon_reload_still_reports_what_the_check_before_it_found(cli_runner: CliRunner) -> None:
    # The check ran before the reload: what it said of earlier passes is reported, never lost.
    history = _HISTORY_REPORTS[ProblemKind.NOTIFIER_FAILING]

    def failing_reload() -> Host:
        host = _host(_report((ProblemKind.NOTIFIER_FAILING, history), last_pass_at=EARLIER_PASS))
        host.systemctl.failing[("daemon-reload",)] = CommandResult(returncode=1, stderr="Access denied\n")
        return host

    result = _run(cli_runner, failing_reload(), "--json")
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["before_start"] == [history]
    assert verification["summary"] == "failed: systemctl daemon-reload exited 1"
    assert f"earlier passes: {history}" in _run(cli_runner, failing_reload()).stdout.splitlines()


def test_no_start_writes_and_reloads_only(cli_runner: CliRunner) -> None:
    host = _host(MISSING)
    result = _run(cli_runner, host, "--no-start")
    assert result.exit_code == 0, result.output
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]
    assert len(host.self_check.runs) == 1
    lines = result.stdout.splitlines()
    assert "started:        no" in lines
    assert lines[-1] == NOT_YET_RUN_SUMMARY


def test_a_profile_reaches_the_unit_the_dropin_and_the_self_check(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    result = _run_root(cli_runner, host, ("--profile", "production"))
    assert result.exit_code == 0, result.output
    profile_dropin = CONFIG_DIRECTORY.parent / "profile" / "production" / "config.d" / DROPIN_NAME
    assert host.files.writes == [profile_dropin, UNIT_PATH]
    assert f'ExecStart="{EXE}" "--profile" "production" serve' in host.files.files[UNIT_PATH].decode()
    assert host.self_check.runs[0][1] == (EXE, "--profile", "production", "self-check", "--json")


def test_two_sites_on_one_host_get_a_state_directory_each_named_after_their_unit(cli_runner: CliRunner) -> None:
    # Owner decision: the state directory follows the unit name's stem, not the profile, so a
    # second site's serve never reads (and accept never retires) the first site's last-known-goods.
    seen = {}
    for site in ("haus1", "haus2"):
        result = _run_root(
            cli_runner,
            _host(),
            ("--profile", site),
            "--print",
            "--json",
            "--exec",
            EXE,
            "--unit-name",
            f"sw-{site}.service",
        )
        assert result.exit_code == 0, result.output
        data = _envelope(result)["data"]
        assert f"StateDirectory=sw-{site}" in data["unit"].splitlines()
        assert data["state_directory"] == f"/var/lib/sw-{site}"
        assert tomlkit.parse(data["dropin"]).unwrap() == {"watchdog": {"state": {"directory": f"/var/lib/sw-{site}"}}}
        seen[site] = data["state_directory"]
    assert seen["haus1"] != seen["haus2"]


def test_the_default_unit_keeps_its_state_directory(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(), "--print", "--json", "--exec", EXE)
    assert _envelope(result)["data"]["state_directory"] == str(STATE_DIRECTORY)
    assert "StateDirectory=soundtouch-watchdog" in _envelope(result)["data"]["unit"].splitlines()


def test_a_second_unit_name_on_one_profile_is_refused_by_the_drop_in_it_would_overwrite(cli_runner: CliRunner) -> None:
    # One profile has one drop-in: a second unit on it would need a second state directory there.
    first = PurePosixPath("/var/lib/sw-haus1")
    missing = _report((ProblemKind.STATE_MISSING, f"no state file at {first}/state.json"), state=first)
    host = _host(missing, missing)
    assert _run_root(cli_runner, host, ("--profile", "haus1"), "--unit-name", "sw-haus1.service").exit_code == 0
    result = _run_root(cli_runner, host, ("--profile", "haus1"), "--unit-name", "sw-haus1b.service")
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert str(CONFIG_DIRECTORY.parent / "profile" / "haus1" / "config.d" / DROPIN_NAME) in error
    assert "already there with other content" in error
    assert UNIT_PATH.with_name("sw-haus1b.service") not in host.files.files


def test_reusing_a_unit_name_for_a_second_profile_is_refused(cli_runner: CliRunner) -> None:
    # Owner decision: the state directory follows the unit name's stem, not the profile, so
    # re-pointing a profile's unit at another site would silently retire the first profile's
    # speakers and seed the second from its last-known-goods, with the output saying only
    # "replaced". install-service refuses it instead.
    state = PurePosixPath("/var/lib/sw-haus1")
    missing = _report((ProblemKind.STATE_MISSING, f"no state file at {state}/state.json"), state=state)
    no_pass = _report((ProblemKind.NONE_COMPLETED, "no pass has completed yet"), state=state)
    host = _host(missing, no_pass)
    unit_path = UNIT_PATH.with_name("sw-haus1.service")
    assert _run_root(cli_runner, host, ("--profile", "haus1"), "--unit-name", "sw-haus1.service").exit_code == 0
    written = host.files.files[unit_path]
    result = _run_root(cli_runner, host, ("--profile", "haus2"), "--unit-name", "sw-haus1.service")
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "haus1" in error
    assert "haus2" in error
    assert "--unit-name" in error
    assert "systemctl disable --now sw-haus1.service" in error
    # Removing the unit alone leaves its state directory (systemd keeps it on disable and on
    # delete), and the new site's serve would load the old site's speakers from it: the remedy
    # names that directory too.
    assert f"remove or move aside {state}" in error
    # Nothing about the first site's unit changed.
    assert host.files.files[unit_path] == written


def test_reusing_a_unit_name_that_had_no_profile_for_one_now_is_refused(cli_runner: CliRunner) -> None:
    state = PurePosixPath("/var/lib/sw-default")
    missing = _report((ProblemKind.STATE_MISSING, f"no state file at {state}/state.json"), state=state)
    no_pass = _report((ProblemKind.NONE_COMPLETED, "no pass has completed yet"), state=state)
    host = _host(missing, no_pass)
    assert _run_root(cli_runner, host, (), "--unit-name", "sw-default.service").exit_code == 0
    result = _run_root(cli_runner, host, ("--profile", "haus1"), "--unit-name", "sw-default.service")
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "no profile" in error
    assert "haus1" in error


def test_reinstalling_the_same_profile_on_its_own_unit_still_replaces_it(cli_runner: CliRunner) -> None:
    state = PurePosixPath("/var/lib/sw-haus1")
    missing = _report((ProblemKind.STATE_MISSING, f"no state file at {state}/state.json"), state=state)
    all_good = _report(state=state, last_pass_at=STARTED_AT)
    host = _host(missing, all_good)
    assert _run_root(cli_runner, host, ("--profile", "haus1"), "--unit-name", "sw-haus1.service").exit_code == 0
    result = _run_root(cli_runner, host, ("--profile", "haus1"), "--unit-name", "sw-haus1.service")
    assert result.exit_code == 0, result.output


def test_a_unit_name_whose_stem_systemd_would_read_as_a_link_is_refused(cli_runner: CliRunner) -> None:
    # StateDirectory=a:b makes a symbolic link b to a: such a stem names no plain state directory.
    result = _run(cli_runner, _host(), "--print", "--unit-name", "sw:haus1.service")
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "':'" in error


def test_a_malformed_unit_name_that_also_holds_a_colon_is_not_told_colon_is_allowed(cli_runner: CliRunner) -> None:
    # A name systemd would refuse outright (here, a '/') must not be shown an allowed-character
    # list that lists ':', since a name that otherwise matches is refused for it by the next
    # check.
    result = _run(cli_runner, _host(), "--print", "--unit-name", "a/b:c.service")
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "is not a plain systemd service name" in error
    assert "':'" not in error


# --- the unit file: only install-service's own is replaced --------------------------------------


def test_a_masked_unit_is_refused_with_78_and_nothing_is_written(cli_runner: CliRunner) -> None:
    # A mask is a link to /dev/null: read, it is empty, and a real file in its place would unmask it.
    host = _host(MISSING, NO_PASS)
    host.files.links[UNIT_PATH] = "/dev/null"
    host.files.files[UNIT_PATH] = b""
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "is masked" in error
    assert "systemctl unmask soundtouch-watchdog.service" in error
    assert not host.files.writes
    assert not host.self_check.runs


def test_a_unit_install_service_did_not_write_is_refused_with_78_and_nothing_is_written(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    host.files.files[UNIT_PATH] = b"[Unit]\nDescription=written by hand\n\n[Service]\nExecStart=/bin/true\n"
    result = _run(cli_runner, host)
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert str(UNIT_PATH) in error
    assert "Move it aside" in error
    assert not host.files.writes
    assert host.files.files[UNIT_PATH].startswith(b"[Unit]")


def test_a_unit_an_earlier_install_wrote_is_replaced(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    assert _run(cli_runner, host).exit_code == 0
    text = host.files.files[UNIT_PATH].decode()
    host.files.files[UNIT_PATH] = text.replace("TimeoutStopSec=441", "TimeoutStopSec=10").encode()
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["written"][0]["replaced"] is True
    assert host.files.files[UNIT_PATH].decode() == text


# --- re-running ---------------------------------------------------------------------------------


def test_a_second_install_writes_nothing_new_and_duplicates_nothing(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    assert _run(cli_runner, host).exit_code == 0
    first = dict(host.files.files)
    result = _run(cli_runner, host)
    assert result.exit_code == 0, result.output
    assert host.files.writes == [DROPIN_PATH, UNIT_PATH]
    assert host.files.files == first
    lines = result.stdout.splitlines()
    assert f"unit:           {UNIT_PATH} (unchanged)" in lines
    assert f"config drop-in: {DROPIN_PATH} (unchanged)" in lines


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_a_changed_unit_is_rewritten_and_the_unit_restarted_on_it(cli_runner: CliRunner, as_json: bool) -> None:
    other = "/usr/local/bin/soundtouch-watchdog"
    host = _host(MISSING, NO_PASS)
    host.executables.access[PurePosixPath(other)] = ExecutableAccess.OK
    assert _run(cli_runner, host).exit_code == 0
    result = _run(cli_runner, host, "--exec", other, *(["--json"] if as_json else []))
    assert result.exit_code == 0, result.output
    if as_json:
        assert _envelope(result)["data"]["written"] == [
            {"path": str(UNIT_PATH), "changed": True, "replaced": True, "settings_changed": True},
            {"path": str(DROPIN_PATH), "changed": False, "replaced": False, "settings_changed": False},
        ]
    else:
        # Restarted, so nothing keeps the old settings: no note asks the owner to restart it.
        assert "until restarted" not in result.stdout
    assert host.systemctl.calls[-3:] == [RESTART, SHOW, SHOW]


def test_a_first_install_names_no_restart(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(MISSING, NO_PASS))
    assert "until restarted" not in result.stdout


# --- verified only by a pass since the start, of the process this install started ---------------


def test_a_report_whose_last_pass_ran_before_the_start_is_not_yet_run(cli_runner: CliRunner) -> None:
    # Nothing wrong in the state, but its last pass is an earlier serve's: the configuration just
    # installed has not run a pass, so nothing says it can (an SMTP password self-check cannot test).
    host = _host(MISSING, _report(last_pass_at=EARLIER_PASS))
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["summary"]) == ("not-yet-run", NOT_YET_RUN_SUMMARY)
    assert verification["problems"] == [PENDING_AFTER_AN_EARLIER_SERVE]


def test_a_pass_the_old_process_logged_in_the_restart_s_own_second_is_not_yet_run(cli_runner: CliRunner) -> None:
    # Read BEFORE systemctl restart, started_at would let a pass the OLD process completed and
    # saved while systemd was still stopping it land in that same floored second and pass as
    # verified, exactly the pass "since the start" exists to exclude. Reading started_at AFTER
    # restart returns excludes it: the clock here only moves when "restart" is called, so a
    # last_pass_at equal to the ORIGINAL (pre-restart) reading is now from before the floor.
    host = _host(MISSING, _report(last_pass_at=STARTED_AT))
    host.systemctl.on_call = lambda arguments: host.sleep.clock.advance(1.0) if arguments[:1] == ("restart",) else None
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["summary"]) == ("not-yet-run", NOT_YET_RUN_SUMMARY)
    assert verification["problems"] == [PENDING_AFTER_AN_EARLIER_SERVE]


def test_wait_keeps_checking_until_a_pass_has_run_since_the_start(cli_runner: CliRunner) -> None:
    earlier = _report(last_pass_at=EARLIER_PASS)
    host = _host(MISSING, earlier, earlier, _report(last_pass_at=STARTED_AT + 10))
    result = _run(cli_runner, host, "--wait", "600")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == VERIFIED_SUMMARY
    assert host.sleep.slept == [5.0, 5.0]


def test_a_re_install_restarts_the_unit_so_what_it_runs_is_what_was_written(cli_runner: CliRunner) -> None:
    host = _host(MISSING, ALL_GOOD)
    assert _run(cli_runner, host).exit_code == 0
    host.systemctl.calls.clear()
    assert _run(cli_runner, host).exit_code == 0
    assert host.systemctl.calls[:4] == [VERSION, ("daemon-reload",), ENABLE, RESTART]


# --- --wait -------------------------------------------------------------------------------------


def test_wait_runs_self_check_until_it_reports_nothing(cli_runner: CliRunner) -> None:
    host = _host(MISSING, MISSING, NO_PASS, ALL_GOOD)
    result = _run(cli_runner, host, "--wait", "60")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == VERIFIED_SUMMARY
    assert len(host.self_check.runs) == 4
    assert host.sleep.slept == [5.0, 5.0]


def test_wait_that_runs_out_fails_with_1_naming_what_is_still_pending(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    result = _run(cli_runner, host, "--wait", "12", "--json")
    assert result.exit_code == 1, result.output
    assert host.sleep.slept == [5.0, 5.0, 2.0]
    verification = _envelope(result)["data"]["verification"]
    assert verification["outcome"] == "failed"
    assert (
        verification["summary"] == "failed: not verified within --wait 12 s; still pending: no pass has completed yet"
    )


def test_wait_stops_at_once_on_a_real_problem(cli_runner: CliRunner) -> None:
    failing = _report((ProblemKind.DIRECTORY_NOT_WRITABLE, "this user may not create files in the state directory"))
    host = _host(MISSING, NO_PASS, failing)
    result = _run(cli_runner, host, "--wait", "600")
    assert result.exit_code == 1, result.output
    assert host.sleep.slept == [5.0]


# --- no secret, ever ----------------------------------------------------------------------------


def test_no_secret_of_the_configuration_reaches_the_unit_the_dropin_or_the_output(cli_runner: CliRunner) -> None:
    data = _data(
        ntfy={"topic": "watchdog-home", "token": SENTINELS[1]},
        heartbeat={"secret_url": f"https://hc.example.org/{SENTINELS[2]}"},
    )
    data["email"] = {"smtp_password": SENTINELS[0]}
    host = _host(MISSING, NO_PASS)
    result = _run(cli_runner, host, "--json", data=data)
    assert result.exit_code == 0, result.output
    written = b"".join(host.files.files.values()).decode()
    for secret in SENTINELS:
        assert secret not in written
        assert secret not in result.output
    assert "Environment" not in host.files.files[UNIT_PATH].decode()


# --- --json on every path -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "outputs", "host_facts", "code"),
    [
        (("--print",), (), AS_ROOT, 0),
        ((), (MISSING, NO_PASS), AS_ROOT, 0),
        ((), (MISSING, ALL_GOOD), AS_ROOT, 0),
        ((), (_report((ProblemKind.NO_NOTIFIER, "none")),), AS_ROOT, 1),
        ((), (), HostFacts(root=False), 78),
        (("--no-start", "--wait", "1"), (), AS_ROOT, 2),
        (("--wait", "3"), (MISSING, NO_PASS), AS_ROOT, 1),
    ],
    ids=["print", "not-yet-run", "verified", "pre-start-failure", "refused", "usage", "wait-timeout"],
)
def test_json_prints_one_envelope_on_every_path(
    cli_runner: CliRunner, args: tuple[str, ...], outputs: tuple[CommandResult, ...], host_facts: HostFacts, code: int
) -> None:
    host = _host(*outputs, host=host_facts)
    result = _run(cli_runner, host, "--json", *args)
    envelope = _envelope(result)
    assert (envelope["command"], envelope["ok"]) == ("install-service", result.exit_code == 0)
    assert result.exit_code == code, result.output


# --- the check runs in the unit's own sandbox ---------------------------------------------------

#: The [Service] lines that run the service rather than confine it; a check that had the runtime
#: directory too would take it from the running service when it ends.
_LIFECYCLE = {
    "Type",
    "ExecStart",
    "Restart",
    "RestartSec",
    "RestartPreventExitStatus",
    "TimeoutStopSec",
    "KillSignal",
    "RuntimeDirectory",
    "RuntimeDirectoryMode",
}


def test_the_check_gets_every_sandbox_line_of_the_unit_it_installs(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    assert _run(cli_runner, host).exit_code == 0
    unit = [line for line in host.files.files[UNIT_PATH].decode().splitlines() if line and not line.startswith("#")]
    service = unit[unit.index("[Service]") + 1 : unit.index("[Install]")]
    confining = [line for line in service if line.partition("=")[0] not in _LIFECYCLE]
    for sandbox, argv in host.self_check.runs:
        assert [prop.line() for prop in sandbox] == confining
        assert "ProtectHome=tmpfs" in confining
        # The unit's own ExecStart executable runs the check.
        assert f'ExecStart="{argv[0]}" serve' in service


@pytest.mark.parametrize(
    ("target", "says"),
    [
        (
            ExecutableTarget(resolved=PurePosixPath("/home/owner/.local/bin/soundtouch-watchdog")),
            "resolves to /home/owner/.local/bin/soundtouch-watchdog, under /home",
        ),
        (
            ExecutableTarget(
                resolved=PurePosixPath(EXE),
                interpreter=PurePosixPath("/root/.local/share/uv/python/cpython-3.14/bin/python3.14"),
            ),
            "runs /root/.local/share/uv/python/cpython-3.14/bin/python3.14 (its #! line), under /root",
        ),
    ],
    ids=["symlink-into-home", "interpreter-in-root-home"],
)
@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_an_executable_whose_target_or_interpreter_is_under_a_home_directory_is_refused(
    cli_runner: CliRunner, target: ExecutableTarget, says: str, print_only: bool
) -> None:
    host = _host()
    host.targets.targets[PurePosixPath(EXE)] = target
    result = _run(cli_runner, host, *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert says in error
    assert "which the unit's ProtectHome= hides from the service" in error
    assert "UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 uv tool install" in error
    assert _nothing_done(host)


def test_an_interpreter_outside_every_home_directory_is_accepted(cli_runner: CliRunner) -> None:
    host = _host()
    host.targets.targets[PurePosixPath(EXE)] = ExecutableTarget(
        resolved=PurePosixPath(EXE), interpreter=PurePosixPath("/opt/uv-python/cpython-3.14/bin/python3.14")
    )
    assert _run(cli_runner, host, "--print").exit_code == 0


# --- history problems before the start ----------------------------------------------------------

_HISTORY_REPORTS = {
    ProblemKind.LAST_COMPLETED_STALE: "the last completed pass started 9000 s ago",
    ProblemKind.PASSES_FAILING: "3 pass(es) failed in a row (reported to you)",
    ProblemKind.NOTIFIER_FAILING: "the ntfy notifier failed 3 delivery(ies) in a row; last: 403",
    ProblemKind.CORRUPT_NOT_REPORTED: "the state file was corrupt and was moved aside to x; no message has reported it",
}


def test_the_history_kinds_are_exactly_the_ones_about_earlier_passes() -> None:
    assert {ProblemKind(kind) for kind in HISTORY_KINDS} == set(_HISTORY_REPORTS)


@pytest.mark.parametrize("kind", list(_HISTORY_REPORTS), ids=[kind.value for kind in _HISTORY_REPORTS])
def test_a_history_problem_before_the_start_is_reported_and_does_not_block(
    cli_runner: CliRunner, kind: ProblemKind
) -> None:
    host = _host(_report((kind, _HISTORY_REPORTS[kind])), ALL_GOOD)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert host.systemctl.calls[:3] == [VERSION, ("daemon-reload",), ENABLE]
    verification = _envelope(result)["data"]["verification"]
    assert verification["before_start"] == [_HISTORY_REPORTS[kind]]
    assert verification["outcome"] == "verified"
    text = _run(cli_runner, _host(_report((kind, _HISTORY_REPORTS[kind])), ALL_GOOD))
    assert f"earlier passes: {_HISTORY_REPORTS[kind]}" in text.stdout.splitlines()


_HISTORY_IDS = [kind.value for kind in _HISTORY_REPORTS]


def _history(kind: ProblemKind, *, last_pass_at: int | None) -> CommandResult:
    return _report((kind, _HISTORY_REPORTS[kind]), last_pass_at=last_pass_at)


@pytest.mark.parametrize("kind", list(_HISTORY_REPORTS), ids=_HISTORY_IDS)
def test_history_after_the_start_is_pending_until_a_pass_since_the_start(
    cli_runner: CliRunner, kind: ProblemKind
) -> None:
    earlier = _history(kind, last_pass_at=EARLIER_PASS)
    host = _host(earlier, earlier)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["summary"]) == ("not-yet-run", NOT_YET_RUN_SUMMARY)
    assert verification["problems"] == [PENDING_SINCE_START, _HISTORY_REPORTS[kind]]
    assert verification["before_start"] == [_HISTORY_REPORTS[kind]]
    lines = _run(cli_runner, _host(earlier, earlier)).stdout.splitlines()
    assert f"pending:        {_HISTORY_REPORTS[kind]}" in lines
    assert lines[-1] == NOT_YET_RUN_SUMMARY


@pytest.mark.parametrize(
    "last_pass_at",
    [None, EARLIER_PASS, STARTED_AT - 1, STARTED_AT + 3600],
    ids=["no-pass", "an-hour-before", "a-second-before", "clock-ran-ahead"],
)
def test_a_pass_that_is_not_since_the_start_leaves_history_pending(
    cli_runner: CliRunner, last_pass_at: int | None
) -> None:
    after = _history(ProblemKind.NOTIFIER_FAILING, last_pass_at=last_pass_at)
    result = _run(cli_runner, _host(MISSING, after), "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["verification"]["outcome"] == "not-yet-run"


@pytest.mark.parametrize("kind", list(_HISTORY_REPORTS), ids=_HISTORY_IDS)
def test_wait_keeps_waiting_for_a_pass_since_the_start_while_history_is_pending(
    cli_runner: CliRunner, kind: ProblemKind
) -> None:
    earlier = _history(kind, last_pass_at=EARLIER_PASS)
    host = _host(earlier, earlier)
    result = _run(cli_runner, host, "--wait", "12", "--json")
    assert result.exit_code == 1, result.output
    assert host.sleep.slept == [5.0, 5.0, 2.0]
    verification = _envelope(result)["data"]["verification"]
    assert verification["summary"] == (
        f"failed: not verified within --wait 12 s; still pending: {PENDING_SINCE_START}; {_HISTORY_REPORTS[kind]}"
    )


# --- a pass since the start: what stood before the install, and what is new --------------------

_FAILING_LINE = "1 pass(es) failed in a row (not reported yet)"
_NTFY_AFTER = "the ntfy notifier failed 4 delivery(ies) in a row; last: 403"
_EMAIL_AFTER = "the email notifier failed 1 delivery(ies) in a row; last: 535"
_MOVED = "/var/lib/soundtouch-watchdog/state.json.corrupt-1"
_MOVED_LATER = "/var/lib/soundtouch-watchdog/state.json.corrupt-2"
_STOOD_SUMMARY = "verified; 1 problem(s) that stood before the install still stand"
_FAILED_SUMMARY = "failed: self-check as soundtouch-watchdog exited 1"
_STALE_LINE = _HISTORY_REPORTS[ProblemKind.LAST_COMPLETED_STALE]


def _notifier(name: str, line: str) -> Problem:
    return Problem(ProblemKind.NOTIFIER_FAILING, line, notifier=name)


def _corrupt(moved_to: str) -> str:
    return f"the state file was corrupt and was moved aside to {moved_to}; no message has reported it yet"


#: A problem self-check reported before the start and reports again after a pass since it, about
#: the same thing: a notifier that keeps failing (beside another that delivers, or with its start
#: message off, or serve would not run), and a corrupt state file no message has reported yet.
_STOOD_BEFORE = {
    "notifier-failing": (
        _report(_notifier("ntfy", _NOTIFIER_LINE), last_pass_at=EARLIER_PASS),
        _report(_notifier("ntfy", _NTFY_AFTER), last_pass_at=STARTED_AT),
        _NTFY_AFTER,
    ),
    "corrupt-not-reported": (
        _report(
            (ProblemKind.CORRUPT_NOT_REPORTED, _corrupt(_MOVED)), last_pass_at=EARLIER_PASS, corrupt_moved_to=_MOVED
        ),
        _report((ProblemKind.CORRUPT_NOT_REPORTED, _corrupt(_MOVED)), last_pass_at=STARTED_AT, corrupt_moved_to=_MOVED),
        _corrupt(_MOVED),
    ),
}


@pytest.mark.parametrize(("before", "after", "line"), list(_STOOD_BEFORE.values()), ids=list(_STOOD_BEFORE))
def test_history_that_stood_before_the_start_does_not_fail_a_pass_since_it(
    cli_runner: CliRunner, before: CommandResult, after: CommandResult, line: str
) -> None:
    result = _run(cli_runner, _host(before, after), "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["problems"]) == ("verified", [])
    assert verification.get("stood_before") == [line]
    assert verification["summary"] == _STOOD_SUMMARY
    lines = _run(cli_runner, _host(before, after)).stdout.splitlines()
    assert f"stood before:   {line}" in lines
    assert lines[-1] == _STOOD_SUMMARY


def test_wait_keeps_waiting_for_a_pass_since_the_start_then_lets_what_stood_before_stand(
    cli_runner: CliRunner,
) -> None:
    earlier = _report(_notifier("ntfy", _NOTIFIER_LINE), last_pass_at=EARLIER_PASS)
    fresh = _report(_notifier("ntfy", _NTFY_AFTER), last_pass_at=STARTED_AT + 5)
    host = _host(earlier, earlier, fresh)
    result = _run(cli_runner, host, "--wait", "60", "--json")
    assert result.exit_code == 0, result.output
    assert host.sleep.slept == [5.0]
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["problems"], verification.get("stood_before")) == (
        "verified",
        [],
        [_NTFY_AFTER],
    )


#: A history problem that does not stand before the install: reported after a pass since the
#: start, but not before it about the same thing (another notifier, another corrupt file), or of a
#: kind that never stands (a failing streak, a stale last pass: a completed pass since the start
#: ends the one and freshens the other, and a streak that began since the start fails on its
#: own). Each fails the install as any problem does.
_NEW_SINCE_THE_START: dict[str, tuple[CommandResult, CommandResult, list[str], list[str]]] = {
    "another-notifier": (
        _report(_notifier("ntfy", _NOTIFIER_LINE), last_pass_at=EARLIER_PASS),
        _report(_notifier("ntfy", _NTFY_AFTER), _notifier("email", _EMAIL_AFTER), last_pass_at=STARTED_AT),
        [_EMAIL_AFTER],
        [_NTFY_AFTER],
    ),
    "first-install": (
        MISSING,
        _report(_notifier("ntfy", _NTFY_AFTER), last_pass_at=STARTED_AT),
        [_NTFY_AFTER],
        [],
    ),
    "a-streak-since-the-start": (
        _report((ProblemKind.PASSES_FAILING, _FAILING_LINE), failing_since=EARLIER_PASS),
        _report((ProblemKind.PASSES_FAILING, _FAILING_LINE), last_pass_at=EARLIER_PASS, failing_since=STARTED_AT),
        [_FAILING_LINE],
        [],
    ),
    "another-corrupt-file": (
        _report(
            (ProblemKind.CORRUPT_NOT_REPORTED, _corrupt(_MOVED)), last_pass_at=EARLIER_PASS, corrupt_moved_to=_MOVED
        ),
        _report(
            (ProblemKind.CORRUPT_NOT_REPORTED, _corrupt(_MOVED_LATER)),
            last_pass_at=STARTED_AT,
            corrupt_moved_to=_MOVED_LATER,
        ),
        [_corrupt(_MOVED_LATER)],
        [],
    ),
    "stale-beside-a-streak-since-the-start": (
        _report((ProblemKind.LAST_COMPLETED_STALE, _STALE_LINE), last_pass_at=EARLIER_PASS),
        _report(
            (ProblemKind.LAST_COMPLETED_STALE, _STALE_LINE),
            (ProblemKind.PASSES_FAILING, _FAILING_LINE),
            last_pass_at=EARLIER_PASS,
            failing_since=STARTED_AT,
        ),
        [_STALE_LINE, _FAILING_LINE],
        [],
    ),
    # An older self-check names no notifier: nothing tells its failing notifiers apart, so none stands.
    "a-notifier-not-named": (
        _report((ProblemKind.NOTIFIER_FAILING, _NOTIFIER_LINE), last_pass_at=EARLIER_PASS),
        _report(
            (ProblemKind.NOTIFIER_FAILING, _NTFY_AFTER),
            (ProblemKind.NOTIFIER_FAILING, _EMAIL_AFTER),
            last_pass_at=STARTED_AT,
        ),
        [_NTFY_AFTER, _EMAIL_AFTER],
        [],
    ),
    "a-corrupt-file-not-named": (
        _report((ProblemKind.CORRUPT_NOT_REPORTED, _corrupt(_MOVED)), last_pass_at=EARLIER_PASS),
        _report((ProblemKind.CORRUPT_NOT_REPORTED, _corrupt(_MOVED)), last_pass_at=STARTED_AT),
        [_corrupt(_MOVED)],
        [],
    ),
    "a-named-and-an-unnamed-notifier": (
        _report(
            _notifier("ntfy", _NOTIFIER_LINE),
            (ProblemKind.NOTIFIER_FAILING, _NOTIFIER_LINE),
            last_pass_at=EARLIER_PASS,
        ),
        _report(
            _notifier("ntfy", _NTFY_AFTER),
            (ProblemKind.NOTIFIER_FAILING, _EMAIL_AFTER),
            last_pass_at=STARTED_AT,
        ),
        [_EMAIL_AFTER],
        [_NTFY_AFTER],
    ),
}


@pytest.mark.parametrize(
    ("before", "after", "problems", "stood"), list(_NEW_SINCE_THE_START.values()), ids=list(_NEW_SINCE_THE_START)
)
def test_history_new_since_the_start_fails_a_pass_since_it(
    cli_runner: CliRunner, before: CommandResult, after: CommandResult, problems: list[str], stood: list[str]
) -> None:
    result = _run(cli_runner, _host(before, after), "--json")
    assert result.exit_code == 1, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["summary"]) == ("failed", _FAILED_SUMMARY)
    assert (verification["problems"], verification.get("stood_before")) == (problems, stood)
    lines = _run(cli_runner, _host(before, after)).stdout.splitlines()
    assert [line for line in lines if line.startswith("problem:")] == [f"problem:        {line}" for line in problems]
    assert [line for line in lines if line.startswith("stood before:")] == [f"stood before:   {line}" for line in stood]


def test_a_check_before_the_start_that_could_not_tell_starts_nothing_and_sets_nothing_apart(
    cli_runner: CliRunner,
) -> None:
    # Nothing it said can stand before the install: the install is not started, so no check after
    # the start is judged against it.
    host = _host(CommandResult(returncode=124, stdout="", stderr="timed out\n"))
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]
    verification = _envelope(result)["data"]["verification"]
    assert (verification["before_start"], verification.get("stood_before")) == ([], [])


def test_a_check_after_the_start_that_says_more_than_problems_fails_with_its_code_whatever_stood_before(
    cli_runner: CliRunner,
) -> None:
    # Only "problems found" (1) is verified once what stood before is set apart: a run whose code
    # says the state is unreadable is no verdict on history, though every line it names stood before.
    before = _report(_notifier("ntfy", _NOTIFIER_LINE), last_pass_at=EARLIER_PASS)
    after = dataclasses.replace(_report(_notifier("ntfy", _NTFY_AFTER), last_pass_at=STARTED_AT), returncode=2)
    result = _run(cli_runner, _host(before, after), "--json")
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification.get("stood_before")) == ("failed", [_NTFY_AFTER])


def test_what_stood_before_stays_reported_when_systemd_cannot_say_whether_the_unit_runs(
    cli_runner: CliRunner,
) -> None:
    before = _report(_notifier("ntfy", _NOTIFIER_LINE), last_pass_at=EARLIER_PASS)
    after = _report(_notifier("ntfy", _NTFY_AFTER), last_pass_at=STARTED_AT)
    host = _host(before, after)
    host.systemctl.failing[SHOW] = CommandResult(returncode=1, stderr="Failed to connect to bus\n")
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["stood_before"]) == ("failed", [_NTFY_AFTER])
    text_host = _host(before, after)
    text_host.systemctl.failing[SHOW] = CommandResult(returncode=1, stderr="Failed to connect to bus\n")
    assert f"stood before:   {_NTFY_AFTER}" in _run(cli_runner, text_host).stdout.splitlines()


def test_a_first_install_whose_first_pass_since_the_start_fails_fails_at_once(cli_runner: CliRunner) -> None:
    # A streak that began after the start is this install's own passes failing, not history: the
    # round that sees it (after the first 5 s wait, the pass having started 3 s after the start)
    # fails, the rest of --wait unspent.
    failing = _report(
        (ProblemKind.NONE_COMPLETED, "no pass has completed yet"),
        (ProblemKind.PASSES_FAILING, _FAILING_LINE),
        failing_since=STARTED_AT + 3,
    )
    host = _host(MISSING, NO_PASS, failing)
    result = _run(cli_runner, host, "--wait", "300", "--json")
    assert result.exit_code == 1, result.output
    assert host.sleep.slept == [5.0]
    verification = _envelope(result)["data"]["verification"]
    assert verification["problems"] == ["no pass has completed yet", _FAILING_LINE]
    assert verification["summary"] == "failed: self-check as soundtouch-watchdog exited 1"


@pytest.mark.parametrize(
    "since", [EARLIER_PASS, STARTED_AT - 1, STARTED_AT + 3600], ids=["an-hour-before", "a-second-before", "ahead"]
)
def test_a_failing_streak_that_is_not_since_the_start_stays_pending(cli_runner: CliRunner, since: int) -> None:
    earlier = _report((ProblemKind.PASSES_FAILING, _FAILING_LINE), failing_since=since)
    result = _run(cli_runner, _host(earlier, earlier), "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["problems"]) == ("not-yet-run", [PENDING_SINCE_START, _FAILING_LINE])


def test_a_clean_pass_since_the_start_is_verified(cli_runner: CliRunner) -> None:
    earlier = _history(ProblemKind.NOTIFIER_FAILING, last_pass_at=EARLIER_PASS)
    host = _host(earlier, earlier, _report(last_pass_at=STARTED_AT + 5))
    result = _run(cli_runner, host, "--wait", "60")
    assert result.exit_code == 0, result.output
    assert host.sleep.slept == [5.0]
    assert result.stdout.splitlines()[-1] == VERIFIED_SUMMARY


# --- a re-install after fixing a notifier, with serve's real loop behind the doubles ------------

_FORBIDDEN = "HTTP 403"


def _serve_settings(directory: Path, *, start_message: bool) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        # The fixtures' clocks are one captured instant.
        clock_tolerance_s=30 * 86_400,
        alerts=AlertSettings(site="home"),
        messages=every_message({name: {"start": start_message} for name in ("email", "ntfy")}),
        state=StateSettings(directory=str(directory)),
    )


def _serve(site: FakeSite, settings: WatchdogSettings, *notifiers: SpyNotifier, at: int) -> None:
    """One serve process at ``at``: its start, its first pass, then a stop (the real loop, state file and site)."""
    clock = FakeClock(at)
    opener = site_opener(transport=site.transport(), clock=clock)
    ports = ServePorts(
        open_site=lambda: opener(settings),
        store=FileStateStore(state_file(settings.state), clock=clock, create=True),
        notifiers=notifiers,
        clock=clock,
    )
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
    ServeLoop(
        ports, serve_config(settings, notifiers=[n.name for n in notifiers]), seams=ServeSeams(deadline=deadline)
    ).run(ClockedStop(clock, waits=0))


def _no_exit(code: int) -> None:
    raise AssertionError(f"a pass deadline ended serve with {code}")


def _healthy_streams(site: FakeSite, settings: WatchdogSettings) -> None:
    """Answer every preset's stream as a playing station, so a pass finds nothing to send."""
    opener = site_opener(transport=site.transport(), clock=FakeClock(NOW))
    with opener(settings) as access:
        for device in access.service.devices().devices:
            for preset in access.speakers.read(device).presets:
                if preset.stream:
                    site.streams[preset.stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)


@dataclasses.dataclass
class _StateSelfCheck:
    """``self-check --json`` as the service runs it, over the state file serve wrote.

    The real use case, renderer and parser. The test's state directory stands for the unit's, so
    the report names the state file where the unit has it.
    """

    path: Path
    wall: Callable[[], float]
    notifiers: tuple[str, ...]

    def __call__(self, sandbox: Sequence[UnitProperty], argv: Sequence[str], *, timeout_s: int) -> SelfCheckRun:
        now = int(self.wall())
        store = FileStateStore(self.path, clock=FakeClock(now), create=False)
        config = SelfCheckConfig(
            notifiers=self.notifiers,
            health_notifiers=self.notifiers,
            heartbeat=False,
            site_pass_s=600,
            stale_after_site_intervals=2,
            no_notifier="none",
            sends_nothing=False,
            sends_nothing_message="",
            latch_words=latch_words(()),
        )
        report = run_self_check(store, probe=probe_state_access, which=KnownPrograms(), config=config, now=now)
        stdout = _as_the_unit_names_it(render_self_check_json(report, stop=ONE_WAVE), STATE_DIRECTORY / "state.json")
        return parse_self_check(CommandResult(returncode=_SELF_CHECK_EXIT[report.verdict], stdout=stdout))


@dataclasses.dataclass
class _StartsServe(RecordingSystemctl):
    """systemctl whose start (the restart) runs one serve process to its first pass before it answers."""

    serve: Callable[[], None] | None = None

    def __call__(self, *arguments: str, timeout_s: int) -> CommandResult:
        if arguments == RESTART and self.serve is not None:
            self.serve()
        return super().__call__(*arguments, timeout_s=timeout_s)


def test_a_re_install_after_fixing_a_notifier_is_verified_once_serve_started(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    earlier = _serve_settings(tmp_path / "state", start_message=False)
    settings = _serve_settings(tmp_path / "state", start_message=True)
    _healthy_streams(home_site, settings)
    # The earlier serve: its first pass's summary reached email while ntfy answered 403.
    _serve(home_site, earlier, SpyNotifier("email"), SpyNotifier("ntfy", fails_with=_FORBIDDEN), at=NOW - 7200)
    # The token fixed, the owner re-installs; the start runs serve again, whose pass sends nothing.
    ntfy = SpyNotifier("ntfy")
    host = _host()
    host.systemctl = _StartsServe(serve=lambda: _serve(home_site, settings, SpyNotifier("email"), ntfy, at=NOW))
    check = _StateSelfCheck(path=state_file(settings.state), wall=host.sleep.wall, notifiers=("email", "ntfy"))

    doubles = _factory(host)

    def build() -> AppServices:
        return dataclasses.replace(doubles(), install_ports=lambda: dataclasses.replace(host.ports(), self_check=check))

    result = cli_runner.invoke(cli_mod.cli, ["install-service", "--wait", "60", "--json"], obj=build)
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["before_start"] == [
        "the last completed pass started 7200 s ago, more than 2 site intervals of 600 s: serve is not running, "
        "or its passes fail",
        f"the ntfy notifier failed 1 delivery(ies) in a row; last: {_FORBIDDEN}",
    ]
    assert (verification["outcome"], verification["problems"]) == ("verified", [])
    assert host.sleep.slept == []
    assert [message.subject for message in ntfy.sent] == ["[home] soundtouch-watchdog: started"]


def test_a_blocking_problem_beside_pending_history_fails_at_once(cli_runner: CliRunner) -> None:
    earlier = _history(ProblemKind.NOTIFIER_FAILING, last_pass_at=EARLIER_PASS)
    blocking = _report(
        (ProblemKind.LOCK_UNAVAILABLE, _LOCK_LINE),
        (ProblemKind.NOTIFIER_FAILING, _NOTIFIER_LINE),
        last_pass_at=EARLIER_PASS,
    )
    host = _host(earlier, blocking)
    result = _run(cli_runner, host, "--wait", "60", "--json")
    assert result.exit_code == 1, result.output
    assert host.sleep.slept == []
    verification = _envelope(result)["data"]["verification"]
    assert verification["problems"] == [_LOCK_LINE, _NOTIFIER_LINE]


def test_history_beside_no_completed_pass_before_the_start_is_not_yet_run_with_no_start(cli_runner: CliRunner) -> None:
    before = _report(
        (ProblemKind.NONE_COMPLETED, "no pass has completed yet"),
        (ProblemKind.PASSES_FAILING, _HISTORY_REPORTS[ProblemKind.PASSES_FAILING]),
    )
    host = _host(before)
    result = _run(cli_runner, host, "--no-start")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert f"earlier passes: {_HISTORY_REPORTS[ProblemKind.PASSES_FAILING]}" in lines
    assert lines[-1] == NOT_YET_RUN_SUMMARY


@pytest.mark.parametrize(
    ("blocking", "code"),
    [
        ((ProblemKind.NO_NOTIFIER, "no notifier is configured"), 1),
        ((ProblemKind.LOCK_UNAVAILABLE, "this user cannot make or open the state lock file"), 1),
        ((ProblemKind.DIRECTORY_NOT_WRITABLE, "this user may not create files in the state directory"), 1),
        ((ProblemKind.STATE_CORRUPT, "the state file is corrupt"), 2),
    ],
    ids=["no-notifier", "lock", "permission", "corrupt"],
)
def test_history_beside_a_blocking_problem_still_blocks_before_the_start(
    cli_runner: CliRunner, blocking: tuple[ProblemKind, str], code: int
) -> None:
    history = _HISTORY_REPORTS[ProblemKind.NOTIFIER_FAILING]
    before = _report(blocking, (ProblemKind.NOTIFIER_FAILING, history))
    host = _host(before)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == code, result.output
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]
    verification = _envelope(result)["data"]["verification"]
    # Only what blocked is a problem; what earlier passes left is reported as such.
    assert verification["problems"] == [blocking[1]]
    assert verification["before_start"] == [history]
    lines = _run(cli_runner, _host(before)).stdout.splitlines()
    assert f"earlier passes: {history}" in lines
    assert f"problem:        {blocking[1]}" in lines
    assert f"problem:        {history}" not in lines


# --- the unit as systemd reports it after the start ---------------------------------------------

_RESTARTING = "ActiveState=activating\nSubState=auto-restart\nResult=exit-code\nNRestarts=2\nExecMainStatus=203\n"
_FAILED = "ActiveState=failed\nSubState=failed\nResult=exit-code\nNRestarts=5\nExecMainStatus=75\n"


@pytest.mark.parametrize(
    ("shown", "says"),
    [
        (_RESTARTING, "is not running: activating/auto-restart (result exit-code, exit status 203, 2 restart(s))"),
        (_FAILED, "is not running: failed/failed (result exit-code, exit status 75, 5 restart(s))"),
    ],
    ids=["restarting", "failed"],
)
@pytest.mark.parametrize("wait", [(), ("--wait", "60")], ids=["no-wait", "wait"])
def test_a_unit_systemd_reports_failed_or_restarting_is_a_named_failure(
    cli_runner: CliRunner, shown: str, says: str, wait: tuple[str, ...]
) -> None:
    host = _host(MISSING, MISSING)
    host.systemctl.shown = shown
    result = _run(cli_runner, host, "--json", *wait)
    assert result.exit_code == 1, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["outcome"] == "failed"
    assert (
        verification["summary"]
        == f"failed: soundtouch-watchdog.service {says}; see journalctl -u soundtouch-watchdog.service"
    )
    # Never waited for: a unit that does not run will not start passing.
    assert host.sleep.slept == []


def test_a_unit_that_stops_running_during_wait_ends_the_wait(cli_runner: CliRunner) -> None:
    class Flapping(RecordingSystemctl):
        def __call__(self, *arguments: str, timeout_s: int) -> CommandResult:
            # The status right after the start and after the first check say running; then not.
            if arguments == SHOW and self.calls.count(SHOW) >= 2:
                self.shown = _RESTARTING
            return super().__call__(*arguments, timeout_s=timeout_s)

    host = _host(MISSING, MISSING)
    host.systemctl = Flapping()
    result = _run(cli_runner, host, "--wait", "60")
    assert result.exit_code == 1, result.output
    assert host.sleep.slept == [5.0]
    assert "is not running: activating/auto-restart" in result.stdout.splitlines()[-1]


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (CommandResult(returncode=1, stderr="Failed to connect to bus\n"), "systemctl show -p"),
        (CommandResult(returncode=0, stdout="ActiveState=active\n"), "did not report"),
    ],
    ids=["show-failed", "show-said-too-little"],
)
def test_a_unit_status_systemd_cannot_give_could_not_tell(
    cli_runner: CliRunner, answer: CommandResult, says: str
) -> None:
    host = _host(MISSING, NO_PASS)
    host.systemctl.failing[SHOW] = answer
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    assert any(says in problem for problem in _envelope(result)["data"]["verification"]["problems"])


# --- the exit codes the help names are the ones the command returns -----------------------------


def test_the_help_names_exactly_the_exit_codes_the_command_returns(cli_runner: CliRunner) -> None:
    help_text = " ".join(_run(cli_runner, _host(), "--help").stdout.split())
    listed = help_text.split("Exit codes:", 1)[1]
    named = {int(code) for code in re.findall(r"(?:^|;) ?(\d+) ", listed)}
    paths = [
        ((), (MISSING, ALL_GOOD), AS_ROOT),
        ((), (MISSING, _report((ProblemKind.LOCK_UNAVAILABLE, "x"))), AS_ROOT),
        ((), (CommandResult(returncode=126),), AS_ROOT),
        (("--no-start", "--wait", "1"), (), AS_ROOT),
        ((), (), HostFacts(root=False)),
    ]
    returned = {_run(cli_runner, _host(*outputs, host=facts), *args).exit_code for args, outputs, facts in paths}
    # Before any install: the settings' one name lookup could not be answered now, nothing else wrong.
    repair = {"enabled": True, "speaker_service_url": "http://aftertouch.lan:8000"}
    unanswered = _data(intervals={"pass_deadline_s": 360}, repair=repair)
    returned.add(_run(cli_runner, _host(), data=unanswered, host_addresses={"aftertouch.lan": None}).exit_code)
    assert named == returned == {*EXIT_CODES, ExitCode.TEMPORARY_FAILURE}


_UNANSWERED_REPAIR = {"enabled": True, "speaker_service_url": "http://aftertouch.lan:8000"}


@pytest.mark.parametrize("answered", [False, True], ids=["lookup-unanswered", "lookup-answered"])
def test_a_host_it_cannot_install_on_beside_an_unanswered_lookup_exits_78(
    cli_runner: CliRunner, answered: bool
) -> None:
    # The owner's rule: a real problem beside the unanswered lookup still exits 78, and the
    # message names both; a later start does not make this user root.
    host = _host(host=HostFacts(root=False))
    data = _data(intervals={"pass_deadline_s": 360}, repair=_UNANSWERED_REPAIR)
    lookups: dict[str, tuple[str, ...] | None] = {"aftertouch.lan": ("192.0.2.10",) if answered else None}
    result = _run(cli_runner, host, "--json", data=data, host_addresses=lookups)
    assert result.exit_code == 78, result.output
    error = _envelope(result)["error"]
    assert error["kind"] == "config"
    assert "run it as root" in error["message"]
    assert ("aftertouch.lan could not be resolved now" in error["message"]) is not answered
    assert _nothing_done(host)


def test_an_unanswered_lookup_that_is_the_only_problem_exits_75(cli_runner: CliRunner) -> None:
    # On a host it can install on, a later start may find the resolver up: 75, nothing written.
    host = _host()
    data = _data(intervals={"pass_deadline_s": 360}, repair=_UNANSWERED_REPAIR)
    result = _run(cli_runner, host, "--json", data=data, host_addresses={"aftertouch.lan": None})
    assert result.exit_code == 75, result.output
    error = _envelope(result)["error"]
    assert error["kind"] == "temporary"
    assert "aftertouch.lan could not be resolved now" in error["message"]
    # Its checks ran (systemd's version asked, nothing else), so a problem they found would be 78.
    assert (host.files.writes, host.systemctl.calls, host.self_check.runs) == ([], [VERSION], [])


# --- the sandboxed self-check's own lookup unanswered (install-service's answered) --------------

#: install-service's own lookup answers; only the sandboxed self-check's goes unanswered.
_ANSWERED_HERE: dict[str, tuple[str, ...] | None] = {"aftertouch.lan": ("192.0.2.10",)}
_UNANSWERED_THERE: dict[str, tuple[str, ...] | None] = {"aftertouch.lan": None}


def _real_self_check(
    cli_runner: CliRunner,
    state: Path,
    *,
    host_addresses: dict[str, tuple[str, ...] | None],
    open_state_store: Callable[..., Any] | None = None,
) -> CommandResult:
    """What the real ``self-check --json`` prints and exits with, its state in ``state``.

    Not a hand-written envelope: the pair of kinds install-service judges is the one the command
    itself prints.
    """
    config = Config(
        _data(repair=_UNANSWERED_REPAIR, intervals={"pass_deadline_s": 360}, state={"directory": str(state)}), {}
    )

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(now=NOW, host_addresses=host_addresses), get_config=get_config)
        return (
            services if open_state_store is None else dataclasses.replace(services, open_state_store=open_state_store)
        )

    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=build)
    return CommandResult(returncode=result.exit_code, stdout=result.stdout)


def _install_beside(cli_runner: CliRunner, *outputs: CommandResult) -> Result:
    data = _data(intervals={"pass_deadline_s": 360}, repair=_UNANSWERED_REPAIR)
    return _run(cli_runner, _host(*outputs), "--json", data=data, host_addresses=_ANSWERED_HERE)


def test_a_fresh_install_whose_self_check_lookup_went_unanswered_could_not_tell(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # The missing state file is the not-yet-run rule's, not a problem of the install; the lookup
    # says nothing about it: could not tell (2), never a failure (78) to fix.
    (tmp_path / "state").mkdir()
    checked = _real_self_check(cli_runner, tmp_path / "state", host_addresses=_UNANSWERED_THERE)
    assert checked.returncode == 78, checked.stdout
    kinds = [problem["kind"] for problem in json.loads(checked.stdout)["error"]["problems"]]
    assert kinds == ["lookup-unanswered", "state-missing"]
    result = _install_beside(cli_runner, checked)
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["outcome"] == "failed"
    assert "could not tell" in verification["summary"]
    assert any("aftertouch.lan could not be resolved now" in problem for problem in verification["problems"])


def test_a_real_state_problem_beside_an_unanswered_self_check_lookup_fails_with_78(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FakeClock(NOW), create=True)
    with store.lock():
        store.load()
    foreign = store.path.stat().st_uid + 1

    def as_another_user(settings: WatchdogSettings, *, create: bool) -> FileStateStore:
        return FileStateStore(state_file(settings.state), clock=FakeClock(NOW), create=create, user=foreign)

    checked = _real_self_check(
        cli_runner, tmp_path / "state", host_addresses=_UNANSWERED_THERE, open_state_store=as_another_user
    )
    kinds = [problem["kind"] for problem in json.loads(checked.stdout)["error"]["problems"]]
    assert kinds == ["lookup-unanswered", "state-refused"]
    result = _install_beside(cli_runner, checked)
    assert result.exit_code == 78, result.output
    assert _envelope(result)["data"]["verification"]["outcome"] == "failed"


def test_a_fresh_install_whose_self_check_lookup_answered_is_not_yet_run(cli_runner: CliRunner, tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    checked = _real_self_check(cli_runner, tmp_path / "state", host_addresses=_ANSWERED_HERE)
    assert checked.returncode == 78, checked.stdout
    before = dataclasses.replace(checked, stdout=_as_the_unit_names_it(checked.stdout, STATE_DIRECTORY / "state.json"))
    result = _install_beside(cli_runner, before, NO_PASS)
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["verification"]["outcome"] == "not-yet-run"


class UnreadableFiles(MemoryFiles):
    """A file system that refuses every read, as a unit directory this user may not read does."""

    def read(self, path: PurePosixPath) -> bytes | None:
        raise PermissionError(13, "Permission denied", str(path))


@pytest.mark.parametrize("answered", [False, True], ids=["lookup-unanswered", "lookup-answered"])
def test_a_crash_in_the_checks_before_the_install_prints_its_traceback_under_traceback(
    cli_runner: CliRunner, answered: bool
) -> None:
    # A failure of the check itself is no refusal: "could not tell" (2), with the traceback the
    # owner asked for, as before the checks were judged with the settings.
    host = _host()
    host.files = UnreadableFiles()
    data = _data(intervals={"pass_deadline_s": 360}, repair=_UNANSWERED_REPAIR)
    lookups: dict[str, tuple[str, ...] | None] = {"aftertouch.lan": ("192.0.2.10",) if answered else None}
    factory = _factory(host, data, host_addresses=lookups)
    result = cli_runner.invoke(cli_mod.cli, ["--traceback", "install-service", "--json"], obj=factory)
    assert result.exit_code == 2, result.output
    assert "Traceback (most recent call last)" in result.stderr
    assert _envelope(result)["error"]["message"].startswith("PermissionError: [Errno 13] Permission denied")
    assert _nothing_done(host)


# --- the caller's environment and the state file ------------------------------------------------


@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_lib_layered_config_etc_in_the_callers_environment_is_refused(cli_runner: CliRunner, print_only: bool) -> None:
    host = _host(host=HostFacts(root=True, config_etc="/srv/etc"))
    result = _run(cli_runner, host, *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "LIB_LAYERED_CONFIG_ETC is set (/srv/etc)" in error
    assert "serve, started by systemd without it, never looks" in error
    assert _nothing_done(host)


def test_the_state_file_mismatch_names_both_causes(cli_runner: CliRunner) -> None:
    elsewhere = _report((ProblemKind.STATE_MISSING, "no state file"), state=PurePosixPath("/srv/watchdog-state"))
    result = _run(cli_runner, _host(elsewhere), "--json")
    assert result.exit_code == 78, result.output
    (problem,) = _envelope(result)["data"]["verification"]["problems"]
    assert f"a configuration layer above {DROPIN_PATH} sets watchdog.state.directory" in problem
    assert f"the drop-in is not read: {CONFIG_DIRECTORY} unreadable to {USER}" in problem
    assert "LIB_LAYERED_CONFIG_ETC" in problem


# --- root's group -------------------------------------------------------------------------------


@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_root_as_the_run_group_is_refused_by_name(cli_runner: CliRunner, print_only: bool) -> None:
    host = _host()
    result = _run(cli_runner, host, "--group", "root", *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    assert "--group root: serve never runs with root's group" in result.stderr
    assert _nothing_done(host)


def test_a_run_group_with_gid_0_under_another_name_is_refused(cli_runner: CliRunner) -> None:
    host = _host()
    host.accounts.groups["wheel0"] = 0
    result = _run(cli_runner, host, "--group", "wheel0")
    assert result.exit_code == 78, result.output
    assert _errors(result) == ["Error: the group wheel0 has gid 0 (root's): serve never runs with root's group"]
    assert _nothing_done(host)


# --- an earlier install's drop-in ---------------------------------------------------------------


def test_a_dropin_an_earlier_version_wrote_with_other_comments_is_ours_and_rewritten(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    earlier = (
        b"# Written by an earlier install-service, other words.\n"
        b'[watchdog.state]\ndirectory = "/var/lib/soundtouch-watchdog"\n'
    )
    host.files.files[DROPIN_PATH] = earlier
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert {"path": str(DROPIN_PATH), "changed": True, "replaced": True, "settings_changed": False} in _envelope(
        result
    )["data"]["written"]
    assert tomlkit.parse(host.files.files[DROPIN_PATH].decode()).unwrap() == tomlkit.parse(earlier.decode()).unwrap()


# --- the stop timeout serve's configuration and site call for -----------------------------------


def test_the_unit_is_sized_from_the_stop_latency_self_check_reports_as_the_run_user(cli_runner: CliRunner) -> None:
    # The state knows 17 speakers: three waves at max_parallel 8; the run user's configuration
    # (not root's) gave 501 s.
    stop = StopSizing(latency_s=501.0, site=SiteWaves(speakers=3), speakers_in_state=17)
    host = _host(_report((ProblemKind.NONE_COMPLETED, "no pass has completed yet"), stop=stop), ALL_GOOD)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    data = _envelope(result)["data"]
    assert (data["stop_latency_s"], data["timeout_stop_s"]) == (501.0, 561)
    assert data["stop"] == {"from": "self-check", "speaker_waves": 3, "stream_waves": 1, "speakers_in_state": 17}
    unit = host.files.files[UNIT_PATH].decode()
    assert "TimeoutStopSec=561" in unit.splitlines()
    assert "3 waves of speaker reads (the state knows 17 speakers)" in unit
    text = _run(cli_runner, _host(_report(stop=stop), ALL_GOOD))
    (line,) = [line for line in text.stdout.splitlines() if line.startswith("stop timeout:")]
    assert "561 s: the longest stop of serve is 501 s" in line
    assert "(the state knows 17 speakers)" in line
    assert "(from self-check as soundtouch-watchdog)" in line


def test_the_site_named_on_the_command_line_reaches_the_check(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    assert _run(cli_runner, host, "--speakers", "17", "--streams", "10").exit_code == 0
    assert host.self_check.runs[0][1] == (EXE, "self-check", "--json", "--speakers", "17", "--streams", "10")


def test_a_check_that_reports_no_figure_leaves_this_commands_own(cli_runner: CliRunner) -> None:
    host = _host(_report((ProblemKind.STATE_MISSING, "no state file"), stop=None), NO_PASS)
    result = _run(cli_runner, host, "--json", "--speakers", "17")
    assert result.exit_code == 0, result.output
    data = _envelope(result)["data"]
    assert (data["timeout_stop_s"], data["stop"]["from"]) == (561, "this-command")


def test_print_says_its_figure_is_this_commands_reading_and_the_site_it_assumed(cli_runner: CliRunner) -> None:
    result = _run(cli_runner, _host(), "--print", "--exec", EXE)
    assert result.exit_code == 0, result.output
    assert "sized for 1 wave of speaker reads and 1 wave of stream probes" in result.stdout


def test_the_help_says_what_site_the_stop_timeout_is_sized_for(cli_runner: CliRunner) -> None:
    help_text = " ".join(_run(cli_runner, _host(), "--help").stdout.split())
    assert "the speakers serve's state knows" in help_text
    assert "one wave" in help_text


def test_a_report_of_0_that_lists_history_could_not_tell(cli_runner: CliRunner) -> None:
    # Exit 0 is "nothing found": a report of 0 listing anything is no verdict of self-check's.
    odd = dataclasses.replace(_report((ProblemKind.NOTIFIER_FAILING, _NOTIFIER_LINE)), returncode=0)
    host = _host(odd)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 2, result.output
    # The check before the start says so: nothing is started on it.
    assert host.systemctl.calls == [VERSION, ("daemon-reload",)]
    assert _envelope(result)["data"]["verification"]["summary"].endswith("the unit was written but not started")


# --- home directories as the kernel and systemd meet them ---------------------------------------

#: Fedora Atomic / CoreOS: /home is a link to /var/home, and the login users' homes are there.
_ATOMIC_HOMES = (*HOME_DIRECTORIES, PurePosixPath("/var/home"))


def test_a_venv_under_opt_is_accepted_even_for_a_login_user(cli_runner: CliRunner) -> None:
    # A login user (uid 1000) runs the service from a venv under /opt: ProtectHome= hides only the
    # home directories (/home, /root, /run/user), never /opt, so the real port's list leaves it alone.
    exe = "/opt/soundtouch/.venv/bin/soundtouch-watchdog"
    host = _host(homes=home_directories())
    host.accounts.users[USER] = Account(name=USER, uid=1000, gid=990)
    result = _run(cli_runner, host, "--print", "--exec", exe)
    assert result.exit_code == 0, result.output
    assert f'ExecStart="{exe}" serve' in result.stdout.splitlines()


def test_a_venv_under_the_target_of_a_linked_home_is_refused_by_the_real_home_directories(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    # /home -> var/home: the executable named under var/home is under a home as the kernel resolves it.
    (tmp_path / "var" / "home" / "owner").mkdir(parents=True)
    (tmp_path / "home").symlink_to(tmp_path / "var" / "home")
    exe = tmp_path / "var" / "home" / "owner" / ".venv" / "bin" / "soundtouch-watchdog"
    host = _host(homes=home_directories(protected=(str(tmp_path / "home"), "/root", "/run/user")))
    result = _run(cli_runner, host, "--print", "--exec", str(exe))
    assert result.exit_code == 78, result.output
    assert f"the executable {exe} is under {tmp_path / 'var' / 'home'}" in _errors(result)[0]


@pytest.mark.parametrize("print_only", [False, True], ids=["install", "print"])
def test_an_interpreter_named_under_a_home_is_refused_though_it_links_out_of_it(
    cli_runner: CliRunner, print_only: bool
) -> None:
    # The kernel opens the #! path, which ProtectHome= hides, whatever it links to.
    host = _host()
    host.targets.targets[PurePosixPath(EXE)] = ExecutableTarget(
        resolved=PurePosixPath(EXE),
        interpreter=PurePosixPath("/usr/bin/python3.14"),
        interpreter_named=PurePosixPath("/home/owner/.venv/bin/python3.14"),
    )
    result = _run(cli_runner, host, *(["--print"] if print_only else []))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "runs /home/owner/.venv/bin/python3.14 (its #! line), under /home" in error
    assert _nothing_done(host)


def test_an_interpreter_named_outside_a_home_that_resolves_into_one_is_refused(cli_runner: CliRunner) -> None:
    host = _host()
    host.targets.targets[PurePosixPath(EXE)] = ExecutableTarget(
        resolved=PurePosixPath(EXE),
        interpreter=PurePosixPath("/home/owner/.local/share/uv/python/cpython-3.14/bin/python3.14"),
        interpreter_named=PurePosixPath("/usr/local/bin/python3.14"),
    )
    result = _run(cli_runner, host, "--print")
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "runs /usr/local/bin/python3.14 (its #! line), resolving to /home/owner/" in error


@pytest.mark.parametrize(
    ("args", "target", "says"),
    [
        (
            ("--exec", "/var/home/owner/.local/bin/soundtouch-watchdog"),
            None,
            "the executable /var/home/owner/.local/bin/soundtouch-watchdog is under /var/home",
        ),
        (
            (),
            ExecutableTarget(
                resolved=PurePosixPath(EXE),
                interpreter=PurePosixPath("/var/home/owner/.local/share/uv/python/cpython-3.14/bin/python3.14"),
            ),
            "(its #! line), under /var/home",
        ),
    ],
    ids=["executable", "interpreter"],
)
def test_a_home_that_resolves_elsewhere_counts_where_it_resolves(
    cli_runner: CliRunner, args: tuple[str, ...], target: ExecutableTarget | None, says: str
) -> None:
    host = _host(homes=_ATOMIC_HOMES)
    if target is not None:
        host.targets.targets[PurePosixPath(EXE)] = target
    result = _run(cli_runner, host, "--print", *args)
    assert result.exit_code == 78, result.output
    assert says in _errors(result)[0]


def test_a_path_outside_every_home_passes_with_a_home_elsewhere(cli_runner: CliRunner) -> None:
    # The control: the same host, an executable and interpreter outside every home.
    host = _host(homes=_ATOMIC_HOMES)
    host.targets.targets[PurePosixPath(EXE)] = ExecutableTarget(
        resolved=PurePosixPath(EXE),
        interpreter=PurePosixPath("/usr/bin/python3.14"),
        interpreter_named=PurePosixPath("/opt/soundtouch-watchdog/bin/python3"),
    )
    assert _run(cli_runner, host, "--print").exit_code == 0


# --- a failing systemctl show keeps self-check's finding ----------------------------------------


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            CommandResult(returncode=1, stderr="Failed to connect to bus\n"),
            [f"systemctl show -p {SHOWN} soundtouch-watchdog.service exited 1", "Failed to connect to bus"],
        ),
        (
            CommandResult(returncode=0, stdout="ActiveState=active\n"),
            [f"systemctl show soundtouch-watchdog.service did not report {SHOWN}: ActiveState=active"],
        ),
    ],
    ids=["show-failed", "show-said-too-little"],
)
def test_a_failing_show_after_the_start_keeps_self_checks_finding(
    cli_runner: CliRunner, answer: CommandResult, said: list[str]
) -> None:
    unwritable = "this user may not create files in the state directory"
    host = _host(MISSING, _report((ProblemKind.DIRECTORY_NOT_WRITABLE, unwritable)))
    host.systemctl.failing[SHOW] = answer
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 1, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["problems"] == [unwritable, *said]
    assert verification["summary"] == "failed: self-check as soundtouch-watchdog exited 1"


# --- systemd read right after the start and again after the check -------------------------------


class ScriptedShow(RecordingSystemctl):
    """Answers each ``show`` with the next scripted status; the last one answers every later show."""

    def __init__(self, *statuses: str) -> None:
        super().__init__()
        self.statuses = list(statuses)

    def __call__(self, *arguments: str, timeout_s: int) -> CommandResult:
        if arguments == SHOW:
            self.shown = self.statuses[min(self.calls.count(SHOW), len(self.statuses) - 1)]
        return super().__call__(*arguments, timeout_s=timeout_s)


_RUNNING_AFTER_A_RESTART = "ActiveState=active\nSubState=running\nResult=success\nNRestarts=1\nExecMainStatus=75\n"


@pytest.mark.parametrize("wait", [(), ("--wait", "60")], ids=["no-wait", "wait"])
def test_a_unit_that_restarted_during_the_check_is_a_named_failure(
    cli_runner: CliRunner, wait: tuple[str, ...]
) -> None:
    # serve exited 75 after the start and is running again by the time the check ended.
    host = _host(MISSING, NO_PASS)
    host.systemctl = ScriptedShow(RUNNING, _RUNNING_AFTER_A_RESTART)
    result = _run(cli_runner, host, "--json", *wait)
    assert result.exit_code == 1, result.output
    assert host.systemctl.calls == [VERSION, ("daemon-reload",), ENABLE, RESTART, SHOW, SHOW]
    summary = _envelope(result)["data"]["verification"]["summary"]
    assert summary == (
        "failed: soundtouch-watchdog.service restarted 1 time(s) since the install started it "
        "(last exit status 75); see journalctl -u soundtouch-watchdog.service"
    )
    assert host.sleep.slept == []


def test_restarts_from_before_the_install_are_no_failure(cli_runner: CliRunner) -> None:
    # A unit that restarted before this install: the same count right after the start and after the check.
    host = _host(MISSING, NO_PASS)
    host.systemctl = ScriptedShow(_RUNNING_AFTER_A_RESTART)
    result = _run(cli_runner, host)
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == NOT_YET_RUN_SUMMARY


def test_a_failing_read_right_after_the_start_only_leaves_the_comparison_out(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    host.systemctl = ScriptedShow("", _RUNNING_AFTER_A_RESTART)
    result = _run(cli_runner, host)
    assert result.exit_code == 0, result.output


def test_the_help_says_a_failure_after_the_last_read_is_seen_with_wait_only(cli_runner: CliRunner) -> None:
    help_text = " ".join(_run(cli_runner, _host(), "--help").stdout.split())
    assert (
        "a serve that fails after it ended (a start message no notifier took, minutes later) is not seen" in help_text
    )


# --- the restart note follows the settings, not the bytes ---------------------------------------


def test_a_unit_rewritten_for_its_comments_only_names_no_restart(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    assert _run(cli_runner, host).exit_code == 0
    text = host.files.files[UNIT_PATH].decode()
    header, rest = text.split("\n", 1)
    host.files.files[UNIT_PATH] = (f"{header}\n# written by an earlier install-service\n{rest}").encode()
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["written"][0] == {
        "path": str(UNIT_PATH),
        "changed": True,
        "replaced": True,
        "settings_changed": False,
    }
    host.files.files[UNIT_PATH] = (f"{header}\n; other words\n{rest}").encode()
    lines = _run(cli_runner, host).stdout.splitlines()
    assert f"unit:           {UNIT_PATH} (written)" in lines
    assert not any("until restarted" in line for line in lines)


@pytest.mark.parametrize(
    "earlier_lines",
    [("ProtectHome=yes\n",), ("ProtectHome=yes\n", "Environment=XDG_CONFIG_HOME=/\n")],
    ids=["protecthome-yes", "protecthome-yes-with-the-xdg-line"],
)
def test_a_unit_from_before_protecthome_tmpfs_is_a_settings_change_and_gets_it(
    cli_runner: CliRunner, earlier_lines: tuple[str, ...]
) -> None:
    # Installs made before the unit hid the homes with tmpfs: ProtectHome=yes, and the short-lived
    # form that also set XDG_CONFIG_HOME. Both differ in a setting, so a re-run must replace the
    # unit and say it changed.
    host = _host(MISSING, NO_PASS)
    assert _run(cli_runner, host).exit_code == 0
    text = host.files.files[UNIT_PATH].decode()
    kept = [line for line in text.splitlines(keepends=True) if line != "ProtectHome=tmpfs\n"]
    assert len(kept) == len(text.splitlines()) - 1
    at = next(i for i, line in enumerate(kept) if line.startswith("PrivateTmp="))
    host.files.files[UNIT_PATH] = "".join([*kept[:at], *earlier_lines, *kept[at:]]).encode()
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"]["written"][0] == {
        "path": str(UNIT_PATH),
        "changed": True,
        "replaced": True,
        "settings_changed": True,
    }
    assert host.files.files[UNIT_PATH].decode() == text


def test_a_dropin_rewritten_for_its_comments_only_names_no_restart(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    host.files.files[DROPIN_PATH] = (
        b'# an earlier wording\n[watchdog.state]\ndirectory = "/var/lib/soundtouch-watchdog"\n'
    )
    assert _run(cli_runner, host).exit_code == 0
    host.files.files[DROPIN_PATH] = (
        b'# yet another wording\n[watchdog.state]\ndirectory = "/var/lib/soundtouch-watchdog"\n'
    )
    result = _run(cli_runner, host)
    assert result.exit_code == 0, result.output
    assert f"config drop-in: {DROPIN_PATH} (written)" in result.stdout.splitlines()
    assert "until restarted" not in result.stdout


# --- systemd 242 or newer: RestrictSUIDSGID= in the sandbox -------------------------------------


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (CommandResult(returncode=0, stdout="systemd 237 (237-3ubuntu10)\n+PAM\n"), "this host has systemd 237"),
        (CommandResult(returncode=0, stdout="systemd 239\n"), "this host has systemd 239"),
        # systemd-run --service-type=exec came in 240, but the sandbox's RestrictSUIDSGID= in 242.
        (CommandResult(returncode=0, stdout="systemd 241 (241-7~deb10u10)\n"), "this host has systemd 241"),
        (
            CommandResult(returncode=127, stderr="systemctl: command not found\n"),
            "systemctl --version (exit 127) named none: systemctl: command not found",
        ),
        (
            CommandResult(returncode=0, stdout="something else\n"),
            "systemctl --version (exit 0) named none: something else",
        ),
    ],
    ids=["237", "239", "241", "no-systemctl", "unreadable"],
)
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_a_systemd_older_than_242_is_refused_with_78_naming_the_minimum(
    cli_runner: CliRunner, answer: CommandResult, says: str, as_json: bool
) -> None:
    host = _host()
    host.systemctl.failing[VERSION] = answer
    result = _run(cli_runner, host, *(["--json"] if as_json else []))
    assert result.exit_code == 78, result.output
    (error,) = _errors(result)
    assert "install-service needs systemd 242 or newer" in error
    assert says in error
    if as_json:
        assert (_envelope(result)["ok"], _envelope(result)["error"]["kind"]) == (False, "config")
    # Asked before anything was written or run.
    assert host.systemctl.calls == [VERSION]
    assert not host.files.writes
    assert not host.self_check.runs


def test_systemd_242_itself_is_enough(cli_runner: CliRunner) -> None:
    host = _host(MISSING, NO_PASS)
    host.systemctl.version = "systemd 242\n"
    assert _run(cli_runner, host).exit_code == 0


def test_print_never_asks_systemd_for_its_version(cli_runner: CliRunner) -> None:
    host = _host()
    host.systemctl.failing[VERSION] = CommandResult(returncode=0, stdout="systemd 219\n")
    assert _run(cli_runner, host, "--print").exit_code == 0
    assert not host.systemctl.calls


def test_the_help_names_the_systemd_it_needs(cli_runner: CliRunner) -> None:
    help_text = " ".join(_run(cli_runner, _host(), "--help").stdout.split())
    assert "systemd 242 or newer" in help_text
    assert "systemd older than 242" in help_text


# --- a damaged Wi-Fi sample database: reported, never failing an install ------------------------

_DB_LINE = (
    "the Wi-Fi sample database was corrupt and was moved aside to "
    "/var/lib/soundtouch-watchdog/watchdog.sqlite.corrupt-1 with its -wal and -shm files; "
    "no message has reported it yet"
)
_DB = (ProblemKind.DB_CORRUPT_NOT_REPORTED, _DB_LINE)


def test_a_database_notice_is_never_blocking_and_no_history_kind() -> None:
    assert {ProblemKind.DB_CORRUPT_NOT_REPORTED.value} == NEVER_BLOCKING_KINDS
    assert not NEVER_BLOCKING_KINDS & HISTORY_KINDS


#: The database found damaged at the first start after an upgrade, its notice undelivered (the
#: notifier that carries corrupt_state fails): the check after a pass since the start reports it,
#: alone or beside what stood before; a re-install while it still waits reports it before the start too.
#: The line is shown once, under never_blocking, from the last check: never as what earlier passes
#: left or what stood before the install, which it is not.
_DB_NEVER_FAILS: dict[str, tuple[CommandResult, CommandResult, list[str], list[str]]] = {
    "first-start-after-an-upgrade": (
        _report(last_pass_at=EARLIER_PASS),
        _report(_DB, last_pass_at=STARTED_AT),
        [],
        [],
    ),
    "a-re-install-while-it-waits": (
        _report(_DB, last_pass_at=EARLIER_PASS),
        _report(_DB, last_pass_at=STARTED_AT),
        [],
        [],
    ),
    "beside-a-notifier-that-stood-before": (
        _report(_notifier("ntfy", _NOTIFIER_LINE), _DB, last_pass_at=EARLIER_PASS),
        _report(_notifier("ntfy", _NTFY_AFTER), _DB, last_pass_at=STARTED_AT),
        [_NOTIFIER_LINE],
        [_NTFY_AFTER],
    ),
}


def _never_blocks(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("never blocks:")]


@pytest.mark.parametrize(
    ("before", "after", "earlier", "stood"), list(_DB_NEVER_FAILS.values()), ids=list(_DB_NEVER_FAILS)
)
def test_a_database_notice_waiting_after_the_start_verifies_the_install(
    cli_runner: CliRunner, before: CommandResult, after: CommandResult, earlier: list[str], stood: list[str]
) -> None:
    host = _host(before, after)
    result = _run(cli_runner, host, "--json")
    assert result.exit_code == 0, result.output
    assert host.systemctl.calls[:3] == [VERSION, ("daemon-reload",), ENABLE]
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["problems"]) == ("verified", [])
    assert verification["before_start"] == earlier
    assert verification["stood_before"] == stood
    assert verification["never_blocking"] == [_DB_LINE]
    lines = _run(cli_runner, _host(before, after)).stdout.splitlines()
    assert _never_blocks(lines) == [f"never blocks:   {_DB_LINE}"]
    assert [line for line in lines if _DB_LINE in line] == [f"never blocks:   {_DB_LINE}"]
    # After what stood before, ahead of the outcome's last line.
    assert lines.index(f"never blocks:   {_DB_LINE}") == len(lines) - 2


def test_a_database_notice_waiting_before_a_pass_since_the_start_is_not_yet_run(cli_runner: CliRunner) -> None:
    waiting = _report(_DB, last_pass_at=EARLIER_PASS)
    result = _run(cli_runner, _host(waiting, waiting), "--json")
    assert result.exit_code == 0, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["summary"]) == ("not-yet-run", NOT_YET_RUN_SUMMARY)
    assert verification["problems"] == [PENDING_AFTER_AN_EARLIER_SERVE]
    assert (verification["before_start"], verification["stood_before"]) == ([], [])
    assert verification["never_blocking"] == [_DB_LINE]
    lines = _run(cli_runner, _host(waiting, waiting)).stdout.splitlines()
    pending = f"pending:        {PENDING_AFTER_AN_EARLIER_SERVE}"
    assert lines.index(f"never blocks:   {_DB_LINE}") + 1 == lines.index(pending)


def test_a_database_notice_stays_shown_when_wait_runs_out_or_systemd_cannot_say(cli_runner: CliRunner) -> None:
    waiting = _report(_DB, last_pass_at=EARLIER_PASS)
    ran_out = _run(cli_runner, _host(waiting, waiting), "--wait", "12", "--json")
    assert ran_out.exit_code == 1, ran_out.output
    verification = _envelope(ran_out)["data"]["verification"]
    assert (verification["outcome"], verification["never_blocking"]) == ("failed", [_DB_LINE])
    unanswered = _host(_report(last_pass_at=EARLIER_PASS), _report(_DB, last_pass_at=STARTED_AT))
    unanswered.systemctl.failing[SHOW] = CommandResult(returncode=1, stderr="Failed to connect to bus\n")
    result = _run(cli_runner, unanswered, "--json")
    assert result.exit_code == 2, result.output
    verification = _envelope(result)["data"]["verification"]
    assert (verification["outcome"], verification["never_blocking"]) == ("failed", [_DB_LINE])


def test_beside_a_blocking_problem_the_blocking_one_still_fails_and_the_database_line_is_only_noted(
    cli_runner: CliRunner,
) -> None:
    after = _report(_DB, _notifier("email", _EMAIL_AFTER), last_pass_at=STARTED_AT)
    result = _run(cli_runner, _host(_report(last_pass_at=EARLIER_PASS), after), "--json")
    assert result.exit_code == 1, result.output
    verification = _envelope(result)["data"]["verification"]
    assert verification["outcome"] == "failed"
    assert verification["problems"] == [_EMAIL_AFTER]
    assert (verification["stood_before"], verification["never_blocking"]) == ([], [_DB_LINE])
    lines = _run(cli_runner, _host(_report(last_pass_at=EARLIER_PASS), after)).stdout.splitlines()
    assert lines.index(f"never blocks:   {_DB_LINE}") + 1 == lines.index(f"problem:        {_EMAIL_AFTER}")
    history = _HISTORY_REPORTS[ProblemKind.PASSES_FAILING]
    blocking = _report(_DB, (ProblemKind.PASSES_FAILING, history), (ProblemKind.NO_NOTIFIER, "no notifier"))
    blocked = _run(cli_runner, _host(blocking, after), "--json")
    assert blocked.exit_code == 1, blocked.output
    before = _envelope(blocked)["data"]["verification"]
    assert (before["outcome"], before["problems"]) == ("failed", ["no notifier"])
    assert (before["before_start"], before["stood_before"], before["never_blocking"]) == ([history], [], [_DB_LINE])
    text = _run(cli_runner, _host(blocking, after)).stdout.splitlines()
    assert (f"earlier passes: {history}" in text, _never_blocks(text)) == (True, [f"never blocks:   {_DB_LINE}"])
