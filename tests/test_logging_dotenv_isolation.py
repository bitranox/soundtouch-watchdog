"""What the logging setup takes from a ``.env``, and what an invalid logging section does.

Logging reads lib_log_rich's own ``LOG_*`` variables from a ``.env``. Nothing else in that file may
reach the process environment: a later configuration load (``config --profile``, the deploy's
permission read) would take an app-prefixed line for the environment layer. With ``--env-file``,
that file is the only ``.env`` read, so a ``LOG_*`` value it holds is judged like one from the
environment: a refused one stops every command with exit 78. An invalid ``[lib_log_rich]``
section is a configuration failure like a broken file: the commands that read the
configuration refuse with exit 78 and one ``Error:`` line naming every refused key, the others
still run, logging with its defaults and every valid ``LOG_*`` variable.

The end-to-end tests run the real CLI in a subprocess with every configuration location under
``tmp_path``: the homes, and the app and host layers through ``LIB_LAYERED_CONFIG_ETC``, so
this host's own deployment stays out.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import lib_log_rich.runtime
import pytest
from lib_layered_config import Config
from lib_layered_config.adapters.file_loaders.structured import MAX_CONFIG_FILE_BYTES

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.logging.setup import init_logging

if TYPE_CHECKING:
    from collections.abc import Iterator

PREFIX = __init__conf__.LAYEREDCONF_SLUG.upper().replace("-", "_")
_HOMES = ("HOME", "XDG_CONFIG_HOME")
#: Where lib_layered_config looks for the app and host layers.
_APP_ROOTS = ("LIB_LAYERED_CONFIG_ETC",)


#: Long enough for a cold interpreter start on a slow CI runner; a hang fails with TimeoutExpired.
_TIMEOUT_S = 60


def _clean_env(root: Path) -> dict[str, str]:
    """This process's environment without the app's, logging's or the loader's variables.

    Every configuration location points under ``root``.
    """
    clean = {k: v for k, v in os.environ.items() if not k.startswith((PREFIX, "LOG_", "LIB_LAYERED_CONFIG"))}
    clean.update(dict.fromkeys(_HOMES, str(root)))
    clean.update(dict.fromkeys(_APP_ROOTS, str(root / "etc")))
    return clean


def _run(cwd: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter running this package
        [sys.executable, "-m", "soundtouch_watchdog", *args],
        cwd=cwd,
        env={**_clean_env(cwd), **(env or {})},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=_TIMEOUT_S,
    )


@pytest.fixture
def log_variables() -> Iterator[list[str]]:
    """Names a test lets ``init_logging`` set; each is removed from the environment afterwards."""
    names: list[str] = []
    yield names
    for name in names:
        os.environ.pop(name, None)


# ------------------------------------------------------------------ only LOG_* reaches the environment


@pytest.mark.os_agnostic
def test_only_log_variables_from_the_dotenv_reach_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_variables: list[str]
) -> None:
    app_key = f"{PREFIX}___EMAIL__FROM_ADDRESS"
    log_variables.extend(["LOG_DOTENV_PROBE", app_key])
    (tmp_path / ".env").write_text(f"{app_key}=leaked@example.com\nLOG_DOTENV_PROBE=from-dotenv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(app_key, raising=False)

    init_logging(Config({}, {}))

    assert os.environ.get("LOG_DOTENV_PROBE") == "from-dotenv"
    assert app_key not in os.environ


@pytest.mark.os_agnostic
def test_an_explicit_env_file_is_the_only_dotenv_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_variables: list[str]
) -> None:
    log_variables.extend(["LOG_FROM_CWD", "LOG_FROM_EXPLICIT"])
    (tmp_path / ".env").write_text("LOG_FROM_CWD=cwd\n", encoding="utf-8")
    explicit = tmp_path / "explicit.env"
    explicit.write_text("LOG_FROM_EXPLICIT=explicit\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    init_logging(Config({}, {}), dotenv_path=str(explicit))

    assert os.environ.get("LOG_FROM_EXPLICIT") == "explicit"
    assert "LOG_FROM_CWD" not in os.environ


@pytest.mark.os_agnostic
def test_a_dotenv_never_replaces_a_variable_already_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_variables: list[str]
) -> None:
    log_variables.append("LOG_ALREADY_SET")
    monkeypatch.setenv("LOG_ALREADY_SET", "from-environment")
    (tmp_path / ".env").write_text("LOG_ALREADY_SET=from-dotenv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    init_logging(Config({}, {}))

    assert os.environ["LOG_ALREADY_SET"] == "from-environment"


@pytest.mark.os_agnostic
def test_a_dotenv_that_is_not_utf8_does_not_stop_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_variables: list[str]
) -> None:
    """The loader already reports such a file as a configuration failure; logging must still start."""
    log_variables.append("LOG_AFTER_BAD_BYTES")
    (tmp_path / ".env").write_bytes(b"LOG_AFTER_BAD_BYTES=x\nNAME=\xff\xfe\n")
    monkeypatch.chdir(tmp_path)

    init_logging(Config({}, {}))

    assert lib_log_rich.runtime.is_initialised()


@pytest.mark.os_agnostic
def test_a_dotenv_value_is_taken_literally_as_the_configuration_loader_takes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_variables: list[str]
) -> None:
    """No ``${VAR}`` expansion: it would let the file's own ``VAR`` win over the environment's."""
    log_variables.append("LOG_EXPANSION_PROBE")
    monkeypatch.setenv("DOTENV_EXPANSION_SOURCE", "from-environment")
    (tmp_path / ".env").write_text(
        "DOTENV_EXPANSION_SOURCE=from-dotenv\nLOG_EXPANSION_PROBE=${DOTENV_EXPANSION_SOURCE}\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    init_logging(Config({}, {}))

    assert os.environ.get("LOG_EXPANSION_PROBE") == "${DOTENV_EXPANSION_SOURCE}"


@pytest.mark.os_agnostic
def test_a_dotenv_over_the_configuration_loaders_size_cap_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_variables: list[str]
) -> None:
    """The loader refuses such a file before reading it; logging must not read it whole either."""
    log_variables.append("LOG_OVERSIZED_PROBE")
    dotenv = tmp_path / ".env"
    dotenv.write_text("LOG_OVERSIZED_PROBE=read\n", encoding="utf-8")
    with dotenv.open("r+b") as handle:  # sparse: the size is what counts, not the bytes written
        handle.truncate(MAX_CONFIG_FILE_BYTES + 1)
    monkeypatch.chdir(tmp_path)

    init_logging(Config({}, {}))

    assert "LOG_OVERSIZED_PROBE" not in os.environ


def test_an_env_file_that_is_a_fifo_is_refused_before_anything_reads_it(tmp_path: Path) -> None:
    """A FIFO is refused as a usage error, naming its kind, before either reader opens it.

    The configuration loader reads an explicit FIFO and waits for its writer, and the logging setup
    reads ``--env-file`` a second time, which a FIFO cannot serve: so neither may open it. With no
    writer on the FIFO, a read would hang until the subprocess timeout.
    """
    fifo = tmp_path / "pipe.env"
    os.mkfifo(fifo)

    result = _run(tmp_path, "--env-file", str(fifo), "info")

    assert result.returncode == 2, result.stderr
    assert f"'{fifo}' is a FIFO, not a .env file" in result.stderr


def test_an_env_file_that_is_a_character_device_is_refused(tmp_path: Path) -> None:
    """A device is refused like a FIFO: ``/dev/zero`` would otherwise be read up to the size cap."""
    result = _run(tmp_path, "--env-file", "/dev/zero", "info")

    assert result.returncode == 2, result.stderr
    assert "'/dev/zero' is a character device, not a .env file" in result.stderr


# ------------------------------------------------------------------ end to end: a .env cannot reach a reload


@pytest.mark.os_agnostic
def test_a_prefixed_line_in_the_cwd_dotenv_does_not_reach_a_profile_reload(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(f"{PREFIX}___EMAIL__FROM_ADDRESS=leaked@example.com\n", encoding="utf-8")

    result = _run(tmp_path, "config", "--profile", "production", "--format", "json", "--section", "email")

    assert result.returncode == 0, result.stderr
    assert "leaked@example.com" not in result.stdout


@pytest.mark.os_agnostic
def test_a_prefixed_permission_line_in_the_cwd_dotenv_does_not_block_a_deploy(tmp_path: Path) -> None:
    key = f"{PREFIX}___LIB_LAYERED_CONFIG__DEFAULT_PERMISSIONS__USER_FILE"
    (tmp_path / ".env").write_text(f"{key}=400\n", encoding="utf-8")

    result = _run(tmp_path, "config-deploy", "--target", "user", "--force")

    assert result.returncode == 0, result.stderr


# ------------------------------------------------------------------ a refused LOG_* line in the --env-file


@pytest.mark.os_agnostic
def test_a_refused_log_variable_in_the_env_file_stops_every_command_with_78(tmp_path: Path) -> None:
    """The --env-file's LOG_* lines are read, so a refused one is refused like the environment's."""
    env_file = tmp_path / "explicit.env"
    env_file.write_text("LOG_CONSOLE_LEVEL=bogus\n", encoding="utf-8")

    result = _run(tmp_path, "--env-file", str(env_file), "info")

    assert result.returncode == 78, result.stderr
    assert [line for line in result.stderr.splitlines() if line.startswith("Error: lib_log_rich: ")], result.stderr


@pytest.mark.os_agnostic
def test_a_valid_log_variable_in_the_env_file_is_honoured(tmp_path: Path) -> None:
    """Control for the test above: the same file with a valid level lets the command run."""
    env_file = tmp_path / "explicit.env"
    env_file.write_text("LOG_CONSOLE_LEVEL=error\n", encoding="utf-8")

    result = _run(tmp_path, "--env-file", str(env_file), "info")

    assert result.returncode == 0, result.stderr


@pytest.mark.os_agnostic
def test_a_refused_log_variable_in_the_env_file_is_a_configuration_error(tmp_path: Path) -> None:
    env_file = tmp_path / "service.env"
    env_file.write_text("LOG_CONSOLE_LEVEL=bogus\n", encoding="utf-8")

    result = _run(tmp_path, "--env-file", str(env_file), "config")

    assert result.returncode == 78, result.stderr
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert len(errors) == 1, result.stderr
    assert errors[0].startswith("Error: lib_log_rich")


# ------------------------------------------------------------------ an invalid [lib_log_rich] section


@pytest.mark.os_agnostic
def test_an_invalid_logging_section_leaves_commands_that_do_not_read_the_config_running(tmp_path: Path) -> None:
    result = _run(tmp_path, "info", env={f"{PREFIX}___LIB_LOG_RICH__RATE_LIMIT": "100:60"})

    assert result.returncode == 0, result.stderr
    assert "Info for" in result.stdout


@pytest.mark.os_agnostic
def test_an_invalid_logging_section_is_a_configuration_error_naming_the_key(tmp_path: Path) -> None:
    result = _run(tmp_path, "config", env={f"{PREFIX}___LIB_LOG_RICH__RATE_LIMIT": "100:60"})

    assert result.returncode == 78
    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert len(errors) == 1, result.stderr
    assert "lib_log_rich.rate_limit" in errors[0]
    assert "pydantic.dev" not in result.stderr
    assert "100:60" not in result.stderr


@pytest.mark.os_agnostic
def test_every_refused_logging_setting_is_named_in_the_one_error_line(tmp_path: Path) -> None:
    """The watchdog tells a refused section in one joined line, every refused key in it."""
    env = {f"{PREFIX}___LIB_LOG_RICH__RATE_LIMIT": "100:60", f"{PREFIX}___LIB_LOG_RICH__RING_BUFFER_SIZE": "abc"}

    result = _run(tmp_path, "config", env=env)

    errors = [line for line in result.stderr.splitlines() if line.startswith("Error:")]
    assert result.returncode == 78
    assert len(errors) == 1, result.stderr
    assert "lib_log_rich.rate_limit" in errors[0]
    assert "lib_log_rich.ring_buffer_size" in errors[0]


@pytest.mark.os_agnostic
def test_a_value_only_lib_log_rich_itself_refuses_is_a_configuration_error_too(tmp_path: Path) -> None:
    """``queue_maxsize = 0`` passes the type check and is refused by lib_log_rich's own range check."""
    env = {f"{PREFIX}___LIB_LOG_RICH__QUEUE_MAXSIZE": "0"}

    refused = _run(tmp_path, "config", env=env)
    running = _run(tmp_path, "info", env=env)

    assert refused.returncode == 78
    assert "lib_log_rich" in refused.stderr
    assert "pydantic.dev" not in refused.stderr
    assert running.returncode == 0, running.stderr


@pytest.mark.os_agnostic
def test_an_invalid_logging_section_does_not_block_the_deploy_that_replaces_it(tmp_path: Path) -> None:
    result = _run(
        tmp_path, "config-deploy", "--target", "user", "--force", env={f"{PREFIX}___LIB_LOG_RICH__RATE_LIMIT": "100:60"}
    )

    assert result.returncode == 0, result.stderr


# ------------------------------------------------------------------ config --profile checks logging like config

#: One setting per kind of logging refusal: a wrong type, a value out of range, a refused
#: settings variable, a section level, a LOG_* level, a scrub pattern that does not compile, a
#: console format preset and a console style key.
_REFUSED_LOGGING = {
    "type": {f"{PREFIX}___LIB_LOG_RICH__RATE_LIMIT": "100:60"},
    "range": {f"{PREFIX}___LIB_LOG_RICH__QUEUE_MAXSIZE": "0"},
    "settings-variable": {"LOG_RATE_LIMIT": "bogus"},
    "section-level": {f"{PREFIX}___LIB_LOG_RICH__CONSOLE_LEVEL": "bogus"},
    "log-variable": {"LOG_CONSOLE_LEVEL": "bogus"},
    "scrub-pattern": {"LOG_SCRUB_PATTERNS": "token=("},
    "console-preset": {"LOG_CONSOLE_FORMAT_PRESET": "bogus"},
    "console-style": {"LOG_CONSOLE_STYLES": "bogus=red"},
}


def _error_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.startswith("Error:")]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("env", _REFUSED_LOGGING.values(), ids=_REFUSED_LOGGING.keys())
def test_config_with_a_profile_refuses_a_logging_setting_like_config_without_one(
    tmp_path: Path, env: dict[str, str]
) -> None:
    plain = _run(tmp_path, "config", env=env)
    reloaded = _run(tmp_path, "config", "--profile", "production", env=env)

    # Premise: plain config refuses this setting with one line per problem.
    assert plain.returncode == 78, plain.stderr
    assert _error_lines(plain), plain.stderr
    assert reloaded.returncode == 78, reloaded.stderr
    assert _error_lines(reloaded) == _error_lines(plain)


@pytest.mark.os_agnostic
def test_a_logging_section_refused_only_in_the_profile_file_refuses_config_with_that_profile(tmp_path: Path) -> None:
    # The user layer lives in a different place on each OS; the deploy writes it there and says where.
    deployed = _run(tmp_path, "config-deploy", "--target", "user", "--profile", "broken")
    assert deployed.returncode == 0, deployed.stderr
    written = [line.strip()[2:] for line in deployed.stdout.splitlines() if line.strip().startswith("+ ")]
    profile_files = [Path(path) for path in written if Path(path).name == "config.toml"]
    assert len(profile_files) == 1, deployed.stdout
    # config.d merges after config.toml, and the deployed 90-logging.toml sets rate_limit itself.
    (profile_files[0].parent / "config.d" / "99-refused.toml").write_text(
        '[lib_log_rich]\nrate_limit = "100:60"\n', encoding="utf-8"
    )

    plain = _run(tmp_path, "config")
    reloaded = _run(tmp_path, "config", "--profile", "broken")

    assert plain.returncode == 0, plain.stderr
    assert reloaded.returncode == 78, reloaded.stderr
    errors = _error_lines(reloaded)
    assert len(errors) == 1, reloaded.stderr
    assert "lib_log_rich.rate_limit" in errors[0]
    assert "100:60" not in reloaded.stderr


# ------------------------------------------------------------------ a refused section keeps the valid LOG_* variables

_INFO_LINE = "Displaying package information"
_REFUSED_SECTION = ("--set", "lib_log_rich.rate_limit=100:60")


@pytest.mark.os_agnostic
def test_a_valid_log_variable_is_still_honoured_when_the_logging_section_is_refused(tmp_path: Path) -> None:
    """Only a refused ``LOG_*`` variable is a reason to stop; a refused section is not."""
    shown = _run(tmp_path, *_REFUSED_SECTION, "info")
    quieted = _run(tmp_path, *_REFUSED_SECTION, "info", env={"LOG_CONSOLE_LEVEL": "error"})

    # Premise: at the default console level the fallback shows info's INFO line.
    assert shown.returncode == 0, shown.stderr
    assert _INFO_LINE in shown.stderr, shown.stderr
    assert quieted.returncode == 0, quieted.stderr
    assert _INFO_LINE not in quieted.stderr, quieted.stderr


# ------------------------------------------------------------------ a working directory nobody can enter


@pytest.mark.skipif(
    os.geteuid() == 0,
    reason="POSIX directory permissions, which root bypasses",
)
@pytest.mark.parametrize(
    "command",
    [
        pytest.param(("info",), id="reads-no-config"),
        pytest.param(("config", "--section", "email"), id="reads-config"),
    ],
)
def test_a_command_runs_from_a_working_directory_it_cannot_enter(tmp_path: Path, command: tuple[str, ...]) -> None:
    """A service account run from an admin's home: the ``.env`` searches pass it over.

    The shell enters the directory, then takes every permission away from it, so the command
    starts inside a directory it can neither read nor enter again (``chdir`` into it fails).
    """
    locked = tmp_path / "locked"
    locked.mkdir()
    script = 'cd "$1" && chmod 0 "$1" && shift && exec "$@"'
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv: /bin/sh running this interpreter and package
            ["/bin/sh", "-c", script, "sh", str(locked), sys.executable, "-m", "soundtouch_watchdog", *command],
            env=_clean_env(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=_TIMEOUT_S,
        )
    finally:
        locked.chmod(0o700)

    assert result.returncode == 0, result.stderr
    assert "Permission denied" not in result.stderr
