"""The real adapters behind install-service, on what this host lets a test touch.

Nothing here runs systemctl or systemd-run against the system: the command classes are driven
through a recording runner, and the runner itself only with this interpreter. The file writer, the
executable's resolution and check, and the configuration resolution run for real on a temporary
directory.
"""

from __future__ import annotations

import grp
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pytest
from conftest import own_user, runs_as_root
from lib_layered_config import read_config

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.cli.render_self_check import render_self_check_json
from soundtouch_watchdog.adapters.config.watchdog import ServiceManagerSettings
from soundtouch_watchdog.adapters.process import NO_ENV_OVERRIDES, child_environment
from soundtouch_watchdog.adapters.systemd import (
    SERVICE_PATH,
    Reader,
    RootOwnedFiles,
    SandboxedSelfCheck,
    SystemAccounts,
    SystemctlCommand,
    app_config_directory,
    home_directories,
    host_facts,
    inspect_executable,
    interpreter_named,
    may_access,
    parse_self_check,
    production_install_ports,
    resolve_executable,
    run_command,
    running_executable,
)
from soundtouch_watchdog.adapters.systemd.host import (
    EXECUTE,
    NOT_FOUND,
    PROTECTED_HOMES,
    READ,
    TIMED_OUT,
    check_runtime_max_s,
)
from soundtouch_watchdog.application.install_ports import (
    Account,
    CheckedProblem,
    CommandResult,
    ExecutableAccess,
    ExecutableTarget,
)
from soundtouch_watchdog.application.pass_guard import SiteWaves, StopSizing
from soundtouch_watchdog.application.self_check import (
    Problem,
    ProblemKind,
    SelfCheckConfig,
    SelfCheckReport,
    StateSummary,
)
from soundtouch_watchdog.application.state import FailingPasses
from soundtouch_watchdog.application.systemd_unit import DROPIN_NAME, RunIdentity, render_dropin, service_sandbox
from soundtouch_watchdog.application.unit_status import MINIMUM_SYSTEMD, systemd_version
from soundtouch_watchdog.domain.account_repair import latch_words
from soundtouch_watchdog.domain.shell import RunEnd

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

#: How long one systemctl or systemd-run call may run, as configured by default.
COMMAND_TIMEOUT_S = ServiceManagerSettings().command_timeout_s


class RecordingRunner:
    """A command runner that answers ``result`` and records what it was asked to run."""

    def __init__(self, result: CommandResult) -> None:
        self.result = result
        self.calls: list[tuple[tuple[str, ...], dict[str, str], str | None]] = []
        self.timeouts: list[float] = []

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
        drop_env_prefixes: Sequence[str] = (),
        cwd: str | None = None,
        timeout_s: float,
    ) -> CommandResult:
        # The environment the real runner would start the command in, not just what was asked for.
        env = child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes)
        self.calls.append((tuple(argv), env, cwd))
        self.timeouts.append(timeout_s)
        return self.result


def _stat(mode: int, *, owner: int, group: int) -> os.stat_result:
    return os.stat_result((mode, 0, 0, 1, owner, group, 0, 0, 0, 0))


# --- the command runner -------------------------------------------------------------------------


def test_the_runner_returns_the_exit_code_and_both_streams() -> None:
    script = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    result = run_command([sys.executable, "-c", script], timeout_s=120)
    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\n")


def test_the_runner_reports_a_command_that_cannot_start_as_127(tmp_path: Path) -> None:
    result = run_command([str(tmp_path / "no-such-command")], timeout_s=120)
    assert result.returncode == NOT_FOUND
    assert "command not found" in result.stderr


def test_the_runner_ends_a_command_that_runs_too_long_as_124() -> None:
    result = run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.5)
    assert result.returncode == TIMED_OUT


def test_the_runner_says_how_each_command_ended(tmp_path: Path) -> None:
    exited = run_command([sys.executable, "-c", "import sys; sys.exit(127)"], timeout_s=120)
    missing = run_command([str(tmp_path / "no-such-command")], timeout_s=120)
    started = time.monotonic()
    slow = run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.5)
    assert time.monotonic() - started < 10
    # A command's own 127 is its exit status; only the runner's own 127 and 124 end otherwise.
    assert (exited.end, exited.returncode) == (RunEnd.EXITED, 127)
    assert (missing.end, missing.returncode) == (RunEnd.NOT_FOUND, NOT_FOUND)
    assert (slow.end, slow.returncode) == (RunEnd.TIMED_OUT, TIMED_OUT)


#: A child that prints the environment it was started in, as JSON.
_PRINT_ENVIRONMENT = "import json, os; print(json.dumps(dict(os.environ)))"


def _child_environment(**kwargs: Any) -> dict[str, str]:
    # A real child process: what it prints is what the operating system handed it.
    result = run_command([sys.executable, "-c", _PRINT_ENVIRONMENT], **kwargs, timeout_s=120)
    assert result.returncode == 0, result.stderr
    found: dict[str, str] = json.loads(result.stdout)
    return found


def test_a_command_given_only_overrides_still_runs_in_this_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A caller naming one variable must not cost the child the rest: ssh needs HOME and PATH.
    monkeypatch.setenv("STW_CALLER_ONLY", "kept")
    child = _child_environment(env_overrides={"STW_SET": "1"})
    assert (child.get("STW_CALLER_ONLY"), child.get("STW_SET")) == ("kept", "1")
    for name in ("PATH", "SYSTEMROOT", "HOME"):
        if name in os.environ:
            assert child.get(name) == os.environ[name], name
    assert "STW_SET" not in os.environ


def test_a_dropped_prefix_never_reaches_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STW_DROP_ME", "gone")
    monkeypatch.setenv("STW_DROPPED_TOO", "gone")
    monkeypatch.setenv("STW_KEEP", "kept")
    child = _child_environment(drop_env_prefixes=("STW_DROP",))
    assert sorted(name for name in child if name.startswith("STW_")) == ["STW_KEEP"]
    assert "PATH" in child
    assert os.environ["STW_DROP_ME"] == "gone"


def test_an_override_replaces_the_callers_value_and_is_set_even_under_a_dropped_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STW_REPLACED", "old")
    monkeypatch.setenv("STW_DROP_ME", "gone")
    child = _child_environment(
        env_overrides={"STW_REPLACED": "new", "STW_DROP_SET": "set"}, drop_env_prefixes=("STW_DROP",)
    )
    assert {name: value for name, value in child.items() if name.startswith("STW_")} == {
        "STW_REPLACED": "new",
        "STW_DROP_SET": "set",
    }


def test_the_runner_runs_the_command_in_the_directory_it_is_handed(tmp_path: Path) -> None:
    result = run_command([sys.executable, "-c", "import os; print(os.getcwd())"], cwd=str(tmp_path), timeout_s=120)
    assert result.stdout.splitlines() == [str(tmp_path)]


def test_the_runner_gives_the_command_nothing_on_stdin() -> None:
    # systemd-run --pipe hands its stdin to the service: never the caller's terminal.
    result = run_command([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], timeout_s=120)
    assert result.stdout == "''\n"


# --- systemctl and systemd-run, through a recording runner --------------------------------------


def test_systemctl_runs_in_the_c_locale_with_the_arguments_as_words() -> None:
    runner = RecordingRunner(CommandResult(returncode=0))
    SystemctlCommand(run=runner)("enable", "--now", "soundtouch-watchdog.service", timeout_s=200)
    ((argv, env, _cwd),) = runner.calls
    assert Path(argv[0]).name == "systemctl"
    assert argv[1:] == ("enable", "--now", "soundtouch-watchdog.service")
    assert env["LC_ALL"] == "C"
    assert runner.timeouts == [200]


def test_self_check_runs_as_a_transient_service_with_every_sandbox_property_of_the_unit() -> None:
    runner = RecordingRunner(CommandResult(returncode=78, stdout=_rendered((ProblemKind.STATE_MISSING, "none"))))
    sandbox = service_sandbox(RunIdentity(user="soundtouch-watchdog", group="watchers"), state_directory_name="stw")
    run = SandboxedSelfCheck(run=runner)(
        sandbox, ("/opt/x/soundtouch-watchdog", "self-check", "--json"), timeout_s=COMMAND_TIMEOUT_S
    )
    ((argv, env, cwd),) = runner.calls
    assert runner.timeouts == [COMMAND_TIMEOUT_S]
    assert Path(argv[0]).name == "systemd-run"
    separator = argv.index("--")
    assert argv[1:separator] == (
        "--wait",
        "--pipe",
        "--quiet",
        "--collect",
        "--service-type=exec",
        f"--property=RuntimeMaxSec={check_runtime_max_s(COMMAND_TIMEOUT_S)}",
        *(f"--property={prop.line()}" for prop in sandbox),
    )
    assert "--property=ProtectHome=tmpfs" in argv[:separator]
    assert not any(word.startswith("--property=Environment") for word in argv[:separator])
    assert "--property=User=soundtouch-watchdog" in argv[:separator]
    assert "--property=Group=watchers" in argv[:separator]
    assert argv[separator + 1 :] == ("/opt/x/soundtouch-watchdog", "self-check", "--json")
    # The client in the C locale; the service gets the manager's environment, whatever this one is.
    assert (env["LC_ALL"], cwd) == ("C", None)
    assert run.problems == (CheckedProblem(kind="state-missing", message="none"),)


@pytest.mark.parametrize("timeout_s", [90, 200, 3600])
def test_the_check_ends_before_the_runner_gives_up_on_it(timeout_s: int) -> None:
    assert check_runtime_max_s(timeout_s) == timeout_s - 10


def test_the_check_s_run_time_follows_the_configured_command_timeout() -> None:
    runner = RecordingRunner(CommandResult(returncode=0, stdout=_rendered()))
    sandbox = service_sandbox(RunIdentity(user="u", group="g"), state_directory_name="stw")
    SandboxedSelfCheck(run=runner)(sandbox, ("/opt/x/soundtouch-watchdog", "self-check", "--json"), timeout_s=200)
    ((argv, _env, _cwd),) = runner.calls
    assert "--property=RuntimeMaxSec=190" in argv
    assert runner.timeouts == [200]


# --- parsing self-check's envelope --------------------------------------------------------------


def _rendered(*problems: tuple[ProblemKind, str], stop: StopSizing | None = None) -> str:
    report = SelfCheckReport(
        state_path=Path("/var/lib/soundtouch-watchdog/state.json"),
        checked_at=0,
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
        problems=tuple(Problem(kind, message) for kind, message in problems),
    )
    return render_self_check_json(report, stop=stop)


def test_a_report_envelope_gives_the_state_file_and_every_problem_by_kind() -> None:
    stdout = _rendered((ProblemKind.NO_NOTIFIER, "no notifier"), (ProblemKind.STATE_MISSING, "no state file"))
    run = parse_self_check(CommandResult(returncode=78, stdout=stdout))
    assert (run.exit_code, run.state_file) == (78, str(Path("/var/lib/soundtouch-watchdog/state.json")))
    assert [problem.kind for problem in run.problems] == ["no-notifier", "state-missing"]


def test_a_report_envelope_gives_the_stop_latency_self_check_computed() -> None:
    stop = StopSizing(latency_s=501.0, site=SiteWaves(speakers=3, streams=2), speakers_in_state=17)
    run = parse_self_check(CommandResult(returncode=0, stdout=_rendered(stop=stop)))
    assert run.stop == stop


def test_a_report_envelope_gives_when_the_last_completed_pass_started() -> None:
    state = StateSummary(
        last_pass_at=1_790_515_520,
        last_pass_age_s=3600,
        stale=False,
        failing_passes=FailingPasses(),
        corrupt_notice=None,
        alerting=0,
        notifier_streaks={},
    )
    report = SelfCheckReport(
        state_path=Path("/var/lib/soundtouch-watchdog/state.json"),
        checked_at=1_790_519_120,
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
        state=state,
    )
    run = parse_self_check(CommandResult(returncode=0, stdout=render_self_check_json(report)))
    assert run.last_pass_at == 1_790_515_520


def test_a_report_envelope_gives_when_the_failing_streak_began() -> None:
    state = StateSummary(
        last_pass_at=None,
        last_pass_age_s=None,
        stale=False,
        failing_passes=FailingPasses(consecutive=2, since=1_790_519_130),
        corrupt_notice=None,
        alerting=0,
        notifier_streaks={},
    )
    report = SelfCheckReport(
        state_path=Path("/var/lib/soundtouch-watchdog/state.json"),
        checked_at=1_790_519_190,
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
        state=state,
    )
    run = parse_self_check(CommandResult(returncode=1, stdout=render_self_check_json(report)))
    assert (run.last_pass_at, run.failing_since) == (None, 1_790_519_130)


def test_a_report_envelope_without_a_state_or_a_pass_gives_no_last_pass() -> None:
    run = parse_self_check(CommandResult(returncode=0, stdout=_rendered()))
    assert (run.last_pass_at, run.failing_since) == (None, None)


def test_a_report_envelope_without_a_stop_latency_gives_none() -> None:
    assert parse_self_check(CommandResult(returncode=0, stdout=_rendered())).stop is None


def test_a_refusal_envelope_is_one_problem_of_its_kind() -> None:
    stdout = '{"ok": false, "command": "self-check", "error": {"kind": "config", "message": "bad"}}'
    run = parse_self_check(CommandResult(returncode=78, stdout=stdout))
    assert (run.state_file, run.problems) == (None, (CheckedProblem(kind="config", message="bad"),))


@pytest.mark.parametrize("stdout", ["", "not json", '{"ok": true}', "[]"], ids=["empty", "text", "no-data", "list"])
def test_output_that_is_no_envelope_is_one_problem_quoting_stderr(stdout: str) -> None:
    run = parse_self_check(CommandResult(returncode=1, stdout=stdout, stderr="a\n\nb\n"))
    assert run.problems == (
        CheckedProblem(kind="no-envelope", message="self-check printed no JSON envelope (exit 1): a | b"),
    )


def test_the_envelope_of_a_real_self_check_process_parses(tmp_path: Path) -> None:
    # The real command in a real process, so the parser meets the real envelope, not a copy of it.
    state = tmp_path / "state"
    argv = [
        sys.executable,
        "-m",
        "soundtouch_watchdog",
        "--set",
        f"watchdog.state.directory={state.as_posix()}",
        "--set",
        "watchdog.ntfy.topic=watchdog-test",
        "--set",
        "watchdog.service_url=http://192.0.2.10:8000",
        "self-check",
        "--json",
    ]
    source = Path(__file__).parents[1] / "src"
    environment = {
        "PYTHONPATH": os.pathsep.join([str(source), os.environ.get("PYTHONPATH", "")]),
        # This host's own configuration stays out: no app, host or user layer but the empty ones here.
        "LIB_LAYERED_CONFIG_ETC": str(tmp_path / "etc"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
    }
    run = parse_self_check(run_command(argv, env_overrides=environment, cwd=str(tmp_path), timeout_s=120))
    assert run.exit_code == 78, run
    assert [problem.kind for problem in run.problems] == ["state-missing"]
    assert run.state_file is not None
    assert Path(run.state_file) == state / "state.json"
    assert run.stop == StopSizing(latency_s=381.0, site=SiteWaves())


# --- the user database --------------------------------------------------------------------------


def test_the_user_database_knows_this_user_and_not_an_invented_one() -> None:
    accounts = SystemAccounts()
    uid, name = own_user()
    found = accounts.user(name)
    assert found is not None
    assert (found.name, found.uid) == (name, uid)
    assert accounts.user("stw-no-such-user-4711") is None
    assert accounts.group("stw-no-such-group-4711") is None
    gid, group = _own_group()
    assert accounts.group(group) == gid


def _own_group() -> tuple[int, str]:
    gid = os.getgid()
    return gid, grp.getgrgid(gid).gr_name


# --- who may run the executable -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "uid", "gids", "need", "allowed"),
    [
        (0o755, 1000, {1000}, READ | EXECUTE, True),
        (0o750, 1000, {10}, READ | EXECUTE, True),
        (0o750, 1000, {1000}, EXECUTE, False),
        (0o705, 1000, {10}, EXECUTE, False),
        (0o701, 1000, {1000}, READ | EXECUTE, False),
        (0o701, 1000, {1000}, EXECUTE, True),
        (0o077, 0, {0}, EXECUTE, False),
    ],
    ids=[
        "other-rx",
        "group-rx",
        "neither",
        "group-class-decides",
        "other-x-only",
        "search-only",
        "owner-class-decides",
    ],
)
def test_one_permission_class_decides(mode: int, uid: int, gids: set[int], need: int, allowed: bool) -> None:
    held = _stat(stat.S_IFREG | mode, owner=0, group=10)
    assert may_access(held, reader=Reader(uid=uid, gids=frozenset(gids)), need=need) is allowed


def _account() -> Account:
    # Somebody who is neither this file's owner nor in its group: the "other" bits decide.
    return Account(name="stw-nobody", uid=own_user()[0] + 4711, gid=4711)


@pytest.fixture
def open_tmp() -> Iterator[Path]:
    """A directory every user may search, as an executable's must be.

    pytest's ``tmp_path`` sits below ``pytest-of-<user>``, which only its owner may enter (0700),
    so nobody else could reach a file there whatever its own mode.
    """
    with tempfile.TemporaryDirectory(prefix="stw-exec-") as name:
        path = Path(name)
        path.chmod(0o755)
        blocked = [directory for directory in path.parents if not directory.stat().st_mode & stat.S_IXOTH]
        if blocked:
            pytest.skip(f"{blocked[0]} is not searchable by every user on this host, so no path below it is")
        yield path


def test_an_executable_everybody_may_run_is_ok(open_tmp: Path) -> None:
    executable = open_tmp / "bin" / "soundtouch-watchdog"
    executable.parent.mkdir()
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o755)
    assert inspect_executable(PurePosixPath(executable), account=_account(), gid=4711) is ExecutableAccess.OK


def test_a_missing_executable_or_a_directory_is_missing(tmp_path: Path) -> None:
    assert (
        inspect_executable(PurePosixPath(tmp_path / "absent"), account=_account(), gid=4711) is ExecutableAccess.MISSING
    )
    assert inspect_executable(PurePosixPath(tmp_path), account=_account(), gid=4711) is ExecutableAccess.MISSING


@pytest.mark.parametrize(
    ("file_mode", "directory_mode"),
    [(0o750, 0o755), (0o711, 0o755), (0o755, 0o750)],
    ids=["file-not-x", "file-not-r", "dir-not-x"],
)
def test_an_executable_the_user_may_not_read_execute_or_reach_is_denied(
    open_tmp: Path, file_mode: int, directory_mode: int
) -> None:
    directory = open_tmp / "bin"
    directory.mkdir()
    executable = directory / "soundtouch-watchdog"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(file_mode)
    directory.chmod(directory_mode)
    try:
        access = inspect_executable(PurePosixPath(executable), account=_account(), gid=4711)
    finally:
        directory.chmod(0o755)
    assert access is ExecutableAccess.DENIED


def test_a_symlink_into_a_directory_the_user_may_not_search_is_denied(open_tmp: Path) -> None:
    # The kernel searches the target's directories too: a link in an open directory does not help.
    hidden = open_tmp / "hidden"
    hidden.mkdir()
    real = hidden / "soundtouch-watchdog"
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    real.chmod(0o755)
    link = open_tmp / "soundtouch-watchdog"
    link.symlink_to(real)
    hidden.chmod(0o700)
    try:
        access = inspect_executable(PurePosixPath(link), account=_account(), gid=4711)
    finally:
        hidden.chmod(0o755)
    assert access is ExecutableAccess.DENIED


@pytest.mark.parametrize(
    ("interpreter_mode", "directory_mode", "expected"),
    [
        (0o755, 0o755, ExecutableAccess.OK),
        (0o754, 0o755, ExecutableAccess.DENIED),
        (0o755, 0o700, ExecutableAccess.DENIED),
    ],
    ids=["runnable", "interpreter-not-x", "interpreter-dir-not-searchable"],
)
def test_the_interpreter_of_a_script_must_be_runnable_by_the_user(
    open_tmp: Path, interpreter_mode: int, directory_mode: int, expected: ExecutableAccess
) -> None:
    python = open_tmp / "python" / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"\x7fELF")
    python.chmod(interpreter_mode)
    script = open_tmp / "soundtouch-watchdog"
    script.write_text(f"#!{python}\n", encoding="utf-8")
    script.chmod(0o755)
    python.parent.chmod(directory_mode)
    try:
        access = inspect_executable(PurePosixPath(script), account=_account(), gid=4711)
    finally:
        python.parent.chmod(0o755)
    assert access is expected


# --- what the executable runs -------------------------------------------------------------------

# The /bin/sh trampoline uv writes when the interpreter's path is too long for a #! line.
UV_TRAMPOLINE = b"#!/bin/sh\n" + b"'" * 3 + b"exec' '/opt/a b/python' \"$0\" \"$@\"\n' " + b"'" * 3 + b"\n"


@pytest.mark.parametrize(
    ("head", "named"),
    [
        (b"#!/opt/venv/bin/python\nimport x\n", "/opt/venv/bin/python"),
        (b"#! /opt/venv/bin/python -I\n", "/opt/venv/bin/python"),
        (b"#!/usr/bin/env python3\n", "python3"),
        (b"#!/usr/bin/env -S PYTHONUTF8=1 python3 -u\n", "python3"),
        (UV_TRAMPOLINE, "/opt/a b/python"),
        (b"#!/bin/sh\necho hi\n", "/bin/sh"),
        (b"\x7fELF\x02\x01", None),
        (b"#!\n", None),
        (b"#!/usr/bin/env\n", None),
    ],
    ids=[
        "absolute",
        "blank-and-option",
        "env",
        "env-split-and-assignment",
        "uv-trampoline",
        "plain-sh",
        "binary",
        "empty",
        "env-alone",
    ],
)
def test_the_interpreter_a_script_names_is_read_from_its_first_lines(head: bytes, named: str | None) -> None:
    assert interpreter_named(head) == named


def test_an_executable_resolves_through_its_symlinks_to_its_target_and_interpreter(tmp_path: Path) -> None:
    python = tmp_path / "python3.14"
    python.write_bytes(b"\x7fELF")
    python.chmod(0o755)
    venv_python = tmp_path / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(python)
    real = tmp_path / "venv" / "bin" / "soundtouch-watchdog"
    real.write_text(f"#!{venv_python}\n", encoding="utf-8")
    link = tmp_path / "soundtouch-watchdog"
    link.symlink_to(real)
    target = resolve_executable(PurePosixPath(link))
    # The interpreter as the #! line names it (the venv's link) and as it resolves.
    assert target == ExecutableTarget(
        resolved=PurePosixPath(real), interpreter=PurePosixPath(python), interpreter_named=PurePosixPath(venv_python)
    )


def test_an_env_interpreter_is_looked_up_on_the_services_path(tmp_path: Path) -> None:
    script = tmp_path / "soundtouch-watchdog"
    script.write_bytes(b"#!/usr/bin/env sh\n")
    found = shutil.which("sh", path=SERVICE_PATH)
    assert found is not None
    assert resolve_executable(PurePosixPath(script)).interpreter == PurePosixPath(os.path.realpath(found))


def test_an_interpreter_named_in_one_place_and_resolving_to_another_is_both(tmp_path: Path) -> None:
    # The re-review's shape: a #! naming a venv's python under a home, linking to the system one.
    system = tmp_path / "usr" / "bin" / "python3.14"
    system.parent.mkdir(parents=True)
    system.write_bytes(b"\x7fELF")
    named = tmp_path / "home" / "owner" / ".venv" / "bin" / "python3.14"
    named.parent.mkdir(parents=True)
    named.symlink_to(system)
    script = tmp_path / "usr" / "local" / "bin" / "soundtouch-watchdog"
    script.parent.mkdir(parents=True)
    script.write_text(f"#!{named}\n", encoding="utf-8")
    target = resolve_executable(PurePosixPath(script))
    assert (target.interpreter_named, target.interpreter) == (PurePosixPath(named), PurePosixPath(system))


def test_a_file_that_cannot_be_read_has_no_interpreter(tmp_path: Path) -> None:
    assert resolve_executable(PurePosixPath(tmp_path / "absent")).interpreter is None


# --- where home directories are ------------------------------------------------------------------


def _protected(root: Path) -> tuple[str, ...]:
    """``root``'s own /home, /root and /run/user, with /home a link to var/home as on Fedora Atomic."""
    (root / "var" / "home" / "ann").mkdir(parents=True)
    (root / "home").symlink_to(root / "var" / "home")
    (root / "root").mkdir()
    (root / "run" / "user").mkdir(parents=True)
    return (str(root / "home"), str(root / "root"), str(root / "run" / "user"))


def test_home_directories_are_what_protect_home_hides_each_as_named_and_resolved(tmp_path: Path) -> None:
    homes = home_directories(protected=_protected(tmp_path))
    named = {tmp_path / "home", tmp_path / "root", tmp_path / "run" / "user"}
    assert set(homes) == {PurePosixPath(path) for path in (*named, tmp_path / "var" / "home")}


def test_this_hosts_home_directories_are_exactly_protect_homes_set_and_no_users_home() -> None:
    # ProtectHome= (tmpfs as yes) hides /home, /root and /run/user (and what they resolve to), nothing else:
    # a login user's home elsewhere (/opt/soundtouch) is no home directory to the service.
    expected = {PurePosixPath(path) for path in PROTECTED_HOMES} | {
        PurePosixPath(os.path.realpath(path)) for path in PROTECTED_HOMES
    }
    assert set(home_directories()) == expected - {PurePosixPath("/")}


# --- systemd's version ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("systemctl") is None, reason="no systemctl on this host")
def test_this_hosts_systemctl_version_parses_through_the_systemctl_port() -> None:
    # The one systemctl call a test may make for real: --version changes nothing.
    result = SystemctlCommand()("--version", timeout_s=COMMAND_TIMEOUT_S)
    assert result.returncode == 0, result
    version = systemd_version(result.stdout)
    assert version is not None
    assert version > 200


def test_the_minimum_systemd_is_named_where_the_version_is_read() -> None:
    assert systemd_version(f"systemd {MINIMUM_SYSTEMD}\n") == MINIMUM_SYSTEMD


# --- the unit's files ---------------------------------------------------------------------------


def test_a_file_is_written_whole_with_mode_0644_and_no_temporary_file_left(tmp_path: Path) -> None:
    target = tmp_path / "etc" / "config.d" / DROPIN_NAME
    files = RootOwnedFiles(owner=None)
    assert files.read(PurePosixPath(target)) is None
    files.write(PurePosixPath(target), b"one")
    files.write(PurePosixPath(target), b"two")
    assert files.read(PurePosixPath(target)) == b"two"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert sorted(p.name for p in target.parent.iterdir()) == [DROPIN_NAME]


def test_directories_the_write_makes_get_0755_whatever_the_umask(tmp_path: Path) -> None:
    # Root's umask on a hardened host is 077: the run user must still reach the drop-in.
    existing = tmp_path / "etc"
    existing.mkdir()
    existing.chmod(0o750)
    target = existing / "xdg" / "soundtouch-watchdog" / "config.d" / DROPIN_NAME
    before = os.umask(0o077)
    try:
        RootOwnedFiles(owner=None).write(PurePosixPath(target), b"x")
    finally:
        os.umask(before)
    made = [existing / "xdg", existing / "xdg" / "soundtouch-watchdog", target.parent]
    assert [stat.S_IMODE(directory.stat().st_mode) for directory in made] == [0o755] * 3
    # A directory that was there is left as it was.
    assert stat.S_IMODE(existing.stat().st_mode) == 0o750
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_a_failed_write_leaves_the_target_and_no_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "unit.service"
    target.mkdir()
    with pytest.raises(OSError, match=r"unit\.service"):
        RootOwnedFiles(owner=None).write(PurePosixPath(target), b"x")
    assert target.is_dir()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["unit.service"]


@pytest.mark.skipif(not runs_as_root(), reason="only root can give a file to root")
def test_a_file_is_owned_by_root(tmp_path: Path) -> None:
    target = tmp_path / "unit.service"
    RootOwnedFiles().write(PurePosixPath(target), b"x")
    assert (target.stat().st_uid, target.stat().st_gid) == (0, 0)


# --- the running executable ---------------------------------------------------------------------


def test_the_running_executable_is_resolved_through_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "tool" / "soundtouch-watchdog"
    real.parent.mkdir()
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    real.chmod(0o755)
    link = tmp_path / "soundtouch-watchdog"
    link.symlink_to(real)
    assert running_executable(str(link)) == str(real)


def test_a_bare_command_name_is_found_on_the_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "soundtouch-watchdog"
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    real.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert running_executable("soundtouch-watchdog") == str(real)


@pytest.mark.parametrize("name", ["__main__.py", "not-executable"], ids=["python-m", "no-x-bit"])
def test_a_command_no_unit_can_start_is_none(tmp_path: Path, name: str) -> None:
    started = tmp_path / name
    started.write_text("", encoding="utf-8")
    started.chmod(0o755 if name.endswith(".py") else 0o644)
    assert running_executable(str(started)) is None


def test_a_bare_name_not_on_the_path_is_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert running_executable("soundtouch-watchdog") is None


# --- where the drop-in goes, and that the loader reads it ---------------------------------------


def test_the_dropin_goes_to_the_app_layers_config_d(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIB_LAYERED_CONFIG_ETC", raising=False)
    slug = __init__conf__.LAYEREDCONF_SLUG
    assert app_config_directory(None) == PurePosixPath(f"/etc/xdg/{slug}/config.d")
    assert app_config_directory("production") == PurePosixPath(f"/etc/xdg/{slug}/profile/production/config.d")


def test_the_loader_takes_the_dropins_directory_over_the_deployed_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # config-deploy copies 60-watchdog-site.toml (directory = "") into the same config.d: the drop-in
    # must sort after it, or the layer would keep the empty value.
    monkeypatch.setenv("LIB_LAYERED_CONFIG_ETC", str(tmp_path / "etc"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home-config"))
    directory = Path(str(app_config_directory(None)))
    assert directory.is_relative_to(tmp_path)
    directory.mkdir(parents=True)
    shipped = Path(__file__).parents[1] / "src" / "soundtouch_watchdog" / "adapters" / "config" / "defaultconfig.d"
    (directory / "60-watchdog-site.toml").write_bytes((shipped / "60-watchdog-site.toml").read_bytes())
    (directory / DROPIN_NAME).write_text(render_dropin(PurePosixPath("/var/lib/soundtouch-watchdog")), encoding="utf-8")
    loaded: dict[str, Any] = read_config(
        vendor=__init__conf__.LAYEREDCONF_VENDOR,
        app=__init__conf__.LAYEREDCONF_APP,
        slug=__init__conf__.LAYEREDCONF_SLUG,
        start_dir=str(tmp_path),
    ).as_dict()
    assert loaded["watchdog"]["state"]["directory"] == "/var/lib/soundtouch-watchdog"


# --- the production wiring ----------------------------------------------------------------------


def test_the_host_facts_say_what_this_host_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIB_LAYERED_CONFIG_ETC", raising=False)
    facts = host_facts()
    assert (facts.root, facts.config_etc) == (runs_as_root(), None)


@pytest.mark.parametrize(("value", "seen"), [("/srv/etc", "/srv/etc"), ("", None)], ids=["set", "empty"])
def test_the_host_facts_carry_the_callers_config_etc(
    monkeypatch: pytest.MonkeyPatch, value: str, seen: str | None
) -> None:
    monkeypatch.setenv("LIB_LAYERED_CONFIG_ETC", value)
    assert host_facts().config_etc == seen


def test_the_production_ports_are_the_real_adapters_and_change_nothing_when_built() -> None:
    ports = production_install_ports()
    assert ports.host == host_facts()
    assert isinstance(ports.systemctl, SystemctlCommand)
    assert isinstance(ports.self_check, SandboxedSelfCheck)
    assert ports.resolve_executable is resolve_executable
    assert ports.home_directories is home_directories
    # The wall clock serve stamps its passes with.
    assert abs(ports.clock() - time.time()) < 5
    assert isinstance(ports.files, RootOwnedFiles)
    assert isinstance(ports.accounts, SystemAccounts)
    before = ports.monotonic()
    # time.perf_counter(), an independent clock, measures how long ports.sleep() actually took.
    started = time.perf_counter()
    ports.sleep(0.2)
    elapsed = time.perf_counter() - started
    assert elapsed >= 0.15, f"ports.sleep(0.2) returned after {elapsed}s: not the real sleep"
    # The clock must itself advance, not merely not go backwards: a frozen monotonic() would pass
    # `>=` forever. Bounded by perf_counter, not by ports.monotonic() itself.
    give_up = time.perf_counter() + 5
    while ports.monotonic() == before and time.perf_counter() < give_up:
        ports.sleep(0.005)
    assert ports.monotonic() > before


def test_a_link_s_target_is_read_and_a_file_or_nothing_is_no_link(tmp_path: Path) -> None:
    # A masked unit is a link to /dev/null, which reads as an empty file: only its target tells.
    masked = tmp_path / "masked.service"
    masked.symlink_to("/dev/null")
    plain = tmp_path / "plain.service"
    plain.write_bytes(b"x")
    files = RootOwnedFiles(owner=None)
    assert files.link_target(PurePosixPath(masked)) == "/dev/null"
    assert files.read(PurePosixPath(masked)) == b""
    assert files.link_target(PurePosixPath(plain)) is None
    assert files.link_target(PurePosixPath(tmp_path / "missing.service")) is None
