"""The serve command end to end: real CLI, real state file, in-process site, spy notifiers.

The testing composition's deadline timer never fires by itself and its exit function fails the
test, so no run here can reach ``os._exit``. A clean stop is driven by the real signal: a notifier
double raises SIGTERM (or SIGINT) in the process while the first pass is delivering.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import logging
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from conftest import runs_as_root
from filelock import FileLock
from lib_layered_config import Config
from message_levels import EVERY_MESSAGE_DATA

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.memory.serve import SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.signals import STOP_SIGNALS
from soundtouch_watchdog.adapters.state.store import FileStateStore, serve_instance_lock
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.errors import ServeAlreadyRunsError

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.ports import Notifier
    from soundtouch_watchdog.application.serve import ServeLoop

NOW = 1_790_519_120


def _data(tmp_path: Path, **watchdog: Any) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "clock_tolerance_s": 30 * 86_400,
            "state": {"directory": str(tmp_path / "state")},
            # These runs stop on the second message (the start, then the first pass's), so the
            # hourly floor, which would hold the second one back, is off.
            "alerts": {"min_interval_s": 0},
            "messages": EVERY_MESSAGE_DATA,
            **watchdog,
        }
    }


def _factory(
    site: FakeSite, data: dict[str, Any], *, notifiers: tuple[Notifier, ...] | None = None
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(site=site, now=NOW), get_config=get_config)
        if notifiers is None:
            return services
        picked = notifiers

        def chosen(**_kwargs: Any) -> tuple[Notifier, ...]:
            return picked

        return dataclasses.replace(services, configured_notifiers=chosen)

    return build


def test_serve_without_a_notifier_refuses_with_78_and_creates_no_state(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)

    def no_loop(*_args: Any, **_kwargs: Any) -> ServeLoop:
        # A serve that went on without a notifier would build its loop here, and run for ever.
        raise AssertionError("serve built its loop with no notifier configured")

    def services() -> AppServices:
        return dataclasses.replace(_factory(home_site, data)(), serve_loop=no_loop)

    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=services)
    assert result.exit_code == 78, result.output
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert len(errors) == 1
    assert "no notifier is configured" in errors[0]
    assert not state_file(load_watchdog_settings(data).state).exists()
    assert home_site.requests == []


def test_serve_refuses_a_directory_at_the_state_path_with_78_before_anything_runs(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # Every pass would fail on it (IsADirectoryError) and the failing streak grow for ever.
    data = _data(tmp_path)
    path = state_file(load_watchdog_settings(data).state)
    path.mkdir(parents=True)
    # A serve that went on would send its start message: stop it there, so the mistake fails
    # this test instead of hanging it.
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: signal.raise_signal(signal.SIGTERM))
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 78, result.output
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert errors == [
        f"Error: the state file {path} is a directory, not a file: move it out of the way, and serve "
        "creates the state file there"
    ]
    assert ntfy.sent == []
    assert home_site.requests == []
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]


def test_serve_without_a_service_url_refuses_with_78(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, {"watchdog": {"ntfy": {"topic": "x"}}}))
    assert result.exit_code == 78
    assert "watchdog.service_url is not set" in result.stderr


@pytest.mark.parametrize("signum", STOP_SIGNALS)
def test_serve_stops_cleanly_on_a_stop_signal_after_the_running_pass(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, signum: signal.Signals
) -> None:
    data = _data(tmp_path)
    # The first message is the start message; the signal comes while the first pass delivers.
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: signal.raise_signal(signum) if len(ntfy.sent) == 2 else None)
    before = signal.getsignal(signum)
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 0, result.output
    assert len(ntfy.sent) == 2
    assert "started" in ntfy.sent[0].subject
    path = state_file(load_watchdog_settings(data).state)
    # The running pass finished: its delivery was recorded, and the lock was let go.
    with FileLock(path.with_name(f"{path.name}.lock"), fallback_to_soft=False).acquire(timeout=0):
        pass
    store = FileStateStore(path, clock=FixedClock(NOW), create=False)
    with store.lock(timeout_s=0):
        assert store.load().first_pass_summary.delivered
    assert signal.getsignal(signum) is before


def test_the_testing_composition_makes_the_notifiers_the_configuration_names(tmp_path: Path) -> None:
    services = build_testing()
    settings = load_watchdog_settings(_data(tmp_path, ntfy={"topic": "watchdog-home"}))
    email = services.load_email_config_from_dict({})
    assert [n.name for n in services.configured_notifiers(email=email, settings=settings)] == ["ntfy"]


def test_serve_exits_75_when_no_notifier_takes_the_start_message(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    # A serve that went on past its undelivered start message would send the first pass's
    # message next: stop it there, so that mistake fails this test instead of hanging it.
    ntfy = SpyNotifier(
        "ntfy",
        fails_with="the ntfy server answered HTTP 503",
        on_send=lambda _m: signal.raise_signal(signal.SIGTERM) if len(ntfy.sent) == 2 else None,
    )
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 75, result.output
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert errors == [
        "Error: the start message was delivered by no notifier (ntfy: the ntfy server answered HTTP 503); "
        "serve does not run without a way to alert"
    ]
    assert len(ntfy.sent) == 1
    # Nothing was read and nothing recorded: no pass ran.
    assert home_site.requests == []
    store = FileStateStore(state_file(load_watchdog_settings(data).state), clock=FixedClock(NOW), create=False)
    with store.lock(timeout_s=0):
        assert store.load().watch.last_pass_at is None


_SECRET = "Fake-Pw-3c7a19e5d0b8"


def _errors(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("Error:")]


def test_a_start_message_no_notifier_takes_ends_serve_with_75_and_shows_no_configured_secret(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # Under systemd stderr is the journal, which the log's own masking never sees.
    data = {**_data(tmp_path), "email": {"smtp_password": _SECRET}}
    reason = f"smtp.example: 535 no user {_SECRET[:6]}\x00{_SECRET[6:]}\nError: forged"
    ntfy = SpyNotifier("ntfy", fails_with=reason)
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 75, result.output
    [error] = _errors(result.stderr)
    assert "(ntfy: smtp.example: 535 no user *** Error: forged)" in error


@pytest.mark.parametrize("at_the_loop", [False, True], ids=["the check before the start", "the start itself"])
def test_a_refused_state_shows_no_configured_secret(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, *, at_the_loop: bool
) -> None:
    data = {**_data(tmp_path, state={"directory": str(tmp_path / _SECRET)}), "email": {"smtp_password": _SECRET}}
    path = state_file(load_watchdog_settings(data).state)
    first = contextlib.ExitStack()

    class LateLoop:
        """serve's loop, before which another serve takes the lock once the check has passed."""

        def __init__(self, loop: ServeLoop) -> None:
            self._loop = loop
            self.check_instance = loop.check_instance

        def run(self, stop: Any) -> None:
            first.enter_context(serve_instance_lock(path))
            self._loop.run(stop)

    def services() -> AppServices:
        built = _factory(home_site, data, notifiers=(SpyNotifier("ntfy"),))()

        def late_loop(*args: Any, **kwargs: Any) -> Any:
            return LateLoop(built.serve_loop(*args, **kwargs))

        return dataclasses.replace(built, serve_loop=late_loop) if at_the_loop else built

    with first:
        if not at_the_loop:
            first.enter_context(serve_instance_lock(path))
        result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=services)
    assert result.exit_code == 78, result.output
    [error] = _errors(result.stderr)
    assert error.startswith("Error: serve already runs for ")
    assert "***" in error
    assert _SECRET not in result.output


def _started_logged(caplog: pytest.LogCaptureFixture) -> bool:
    return any(record.getMessage() == "serve started" for record in caplog.records)


def test_a_second_serve_on_the_same_state_file_refuses_with_78_and_sends_nothing(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Two serves on one state would both send the start message and every alert, and each would
    # write the failing passes over the other's. The first holds the instance lock for its life.
    caplog.set_level(logging.INFO)
    data = _data(tmp_path)
    path = state_file(load_watchdog_settings(data).state)
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: signal.raise_signal(signal.SIGTERM))
    with serve_instance_lock(path):
        result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 78, result.output
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert errors == [
        f"Error: serve already runs for {path}: stop it before starting another (accept and self-check need no stop)"
    ]
    assert ntfy.sent == []
    assert home_site.requests == []
    # A serve refused at its start never says it started.
    assert not _started_logged(caplog)
    # Once the first one exited, the next one starts, and says so.
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 0, result.output
    assert "started" in ntfy.sent[0].subject
    assert _started_logged(caplog)


def test_a_running_serve_holds_its_instance_lock_until_it_exits(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    path = state_file(load_watchdog_settings(data).state)
    refused: list[str] = []

    def try_a_second_serve(_message: object) -> None:
        try:
            with serve_instance_lock(path):
                refused.append("no: a second serve got the lock")
        except ServeAlreadyRunsError as exc:
            refused.append(str(exc))
        signal.raise_signal(signal.SIGTERM)

    ntfy = SpyNotifier("ntfy", on_send=try_a_second_serve)
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 0, result.output
    assert refused == [
        f"serve already runs for {path}: stop it before starting another (accept and self-check need no stop)"
    ]
    with serve_instance_lock(path):
        pass


def _blocked(tmp_path: Path) -> dict[str, Any]:
    # A file where the state directory belongs: the state file can never exist there.
    (tmp_path / "state").write_bytes(b"not a directory")
    return _data(tmp_path)


def _too_long(tmp_path: Path) -> dict[str, Any]:
    return _data(tmp_path, state={"directory": str(tmp_path / ("a" * 300))})


def _dangling(tmp_path: Path) -> dict[str, Any]:
    # Unrefused, this reaches `serve_instance_lock`'s `mkdir`, which fails with the bare errno
    # (FileExistsError) as the process's exit code, with no refusal line and no start message
    # attempted.
    directory = tmp_path / "state"
    directory.symlink_to(tmp_path / "nowhere")
    return _data(tmp_path, state={"directory": str(directory)})


@pytest.mark.parametrize(
    ("make", "says"),
    [
        (_blocked, "can never exist"),
        pytest.param(
            _too_long,
            "longer than this system allows",
        ),
        pytest.param(
            _dangling,
            "on its path is a symbolic link that leads nowhere",
        ),
    ],
    ids=["file-in-the-way", "name-too-long", "dangling-symlink"],
)
def test_serve_refuses_a_state_path_that_can_never_exist_with_78_before_anything_runs(
    cli_runner: CliRunner,
    home_site: FakeSite,
    tmp_path: Path,
    make: Callable[[Path], dict[str, Any]],
    says: str,
) -> None:
    data = make(tmp_path)
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: signal.raise_signal(signal.SIGTERM))
    result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    assert result.exit_code == 78, result.output
    (error,) = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert says in error
    assert "loop" not in error
    assert ntfy.sent == []
    assert home_site.requests == []


# --- a state path serve's own user may not set up: refused with 78, never a crash ---------------
#
# The unit restarts serve on any exit but 78 (RestartPreventExitStatus=78): a state path serve
# cannot set up, refused with any other code, restarts it in a loop with no notifier ever tried.


def _unwritable_parent(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o500)
    return _data(tmp_path, state={"directory": str(parent / "state")}), parent


def _unwritable_directory(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    directory = tmp_path / "state"
    directory.mkdir(mode=0o500)
    return _data(tmp_path), directory


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not write into, and root writes past any mode",
)
@pytest.mark.parametrize("make", [_unwritable_parent, _unwritable_directory], ids=["parent", "state-directory"])
def test_serve_refuses_a_state_directory_it_may_not_write_with_78_naming_it(
    cli_runner: CliRunner,
    home_site: FakeSite,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    make: Callable[[Path], tuple[dict[str, Any], Path]],
) -> None:
    caplog.set_level(logging.INFO)
    data, unwritable = make(tmp_path)
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: signal.raise_signal(signal.SIGTERM))
    try:
        result = cli_runner.invoke(cli_mod.cli, ["serve"], obj=_factory(home_site, data, notifiers=(ntfy,)))
    finally:
        unwritable.chmod(0o700)
    assert result.exit_code == 78, result.output
    (error,) = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert f"may not write to {unwritable} (permission denied)" in error
    assert "may not read" not in error
    assert ntfy.sent == []
    assert home_site.requests == []
    assert not _started_logged(caplog)


#: A file real root owns and this user may not write: bound over the lock file inside a user
#: namespace, where it reads as owned by an unmapped user that the namespace's root cannot write.
_ROOT_OWNED = next((Path(p) for p in ("/etc/hostname", "/etc/passwd") if Path(p).exists()), None)


@functools.cache
def _private_mounts() -> bool:
    """Whether this user may bind-mount inside its own user and mount namespace (``unshare -rm``)."""
    if not Path("/usr/bin/unshare").exists():
        return False
    with tempfile.TemporaryDirectory() as scratch:
        tried = subprocess.run(
            ["/usr/bin/unshare", "-rm", "sh", "-c", 'mount --bind "$PROBE" "$PROBE"'],
            env={**os.environ, "PROBE": scratch},
            capture_output=True,
            check=False,
        )
    return tried.returncode == 0


NAMESPACED = pytest.mark.skipif(
    not _private_mounts(), reason="needs a user and mount namespace (unshare -rm) to bind-mount without root"
)


def _serve_in_a_namespace(tmp_path: Path, directory: Path, **mounts: str) -> subprocess.CompletedProcess[str]:
    """The real CLI's ``serve``, run as a process in a private namespace after ``mounts`` were made.

    The namespace's shell binds ``READ_ONLY`` read-only onto itself, and ``BIND_FROM`` onto
    ``BIND_TO``, each when ``mounts`` sets it, then runs the real CLI's serve. Every path arrives
    through the environment, so the command line is fixed text.
    The notifier and the service point at a closed port: a serve that got past its start would end
    with 75 (the start message reached no notifier), never hang.
    """
    source = Path(cli_mod.__file__).resolve().parents[3]
    env = {key: value for key, value in os.environ.items() if not key.startswith("SOUNDTOUCH_WATCHDOG")}
    env.update(
        mounts,
        WATCHDOG_PYTHON=sys.executable,
        HOME=str(tmp_path / "home"),
        XDG_CONFIG_HOME=str(tmp_path / "home" / ".config"),
        PYTHONPATH=str(source),
        SOUNDTOUCH_WATCHDOG___WATCHDOG__SERVICE_URL="http://127.0.0.1:9",
        SOUNDTOUCH_WATCHDOG___WATCHDOG__NTFY__SERVER="http://127.0.0.1:9",
        SOUNDTOUCH_WATCHDOG___WATCHDOG__NTFY__TOPIC="watchdog-home",
        SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=str(directory),
    )
    return subprocess.run(
        [
            "/usr/bin/unshare",
            "-rm",
            "sh",
            "-c",
            'if [ -n "$READ_ONLY" ]; then mount --bind "$READ_ONLY" "$READ_ONLY" '
            '&& mount -o remount,ro,bind "$READ_ONLY" || exit 97; fi; '
            'if [ -n "$BIND_FROM" ]; then mount --bind "$BIND_FROM" "$BIND_TO" || exit 97; fi; '
            'exec "$WATCHDOG_PYTHON" -m soundtouch_watchdog serve',
        ],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _refusal(done: subprocess.CompletedProcess[str]) -> str:
    assert done.returncode == 78, done.stderr
    (error,) = [line for line in done.stderr.splitlines() if line.startswith("Error:")]
    assert "serve started" not in done.stderr
    assert "may not read" not in error
    return error


@NAMESPACED
@pytest.mark.parametrize("existing", [False, True], ids=["directory-to-make", "directory-there"])
def test_serve_refuses_a_state_directory_on_a_read_only_file_system_with_78(tmp_path: Path, existing: bool) -> None:
    mounted = tmp_path / "ro"
    mounted.mkdir()
    directory = mounted / "state"
    if existing:
        directory.mkdir(mode=0o700)
    error = _refusal(_serve_in_a_namespace(tmp_path, directory, READ_ONLY=str(mounted)))
    assert "is on a read-only file system" in error
    assert str(mounted) in error


@NAMESPACED
@pytest.mark.skipif(_ROOT_OWNED is None or runs_as_root(), reason="needs a root-owned file and a user other than root")
def test_serve_refuses_a_lock_file_another_user_left_with_78_naming_that_user(tmp_path: Path) -> None:
    directory = tmp_path / "state"
    directory.mkdir(mode=0o700)
    lock = directory / "state.json.serve.lock"
    lock.touch(mode=0o600)
    error = _refusal(_serve_in_a_namespace(tmp_path, directory, BIND_FROM=str(_ROOT_OWNED), BIND_TO=str(lock)))
    assert f"the lock file {lock} of the state file" in error
    assert "is owned by" in error
    assert "remove it" in error
