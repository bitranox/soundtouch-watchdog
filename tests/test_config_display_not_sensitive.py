"""``config`` shows every setting whose name only looks secret, and still masks every real secret.

lib_layered_config masks a value by its key's NAME, and ``pass`` is one of its stems, so the
pass timings (``site_pass_s``, ``station_pass_s``, ``pass_deadline_s``) came out as the
placeholder and an operator checking them could not read them. The application declares the
settings it knows are not secret; every ``SecretStr`` setting stays masked.

The tests drive the real ``config`` command over the real loader with a real ``.env`` file, so a
declaration lost on one of the display's paths (a ``--section``, a ``--set`` override, a URL whose
login is hidden) shows up as a masked value here. One more test logs a real event: lib_log_rich's
scrubber is a separate mechanism (exact key names), and these keys must read there as here.
"""

from __future__ import annotations

import logging
import tomllib
import types
import typing
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import lib_log_rich.runtime
import pydantic_core
import pytest
from lib_layered_config import REDACTED_PLACEHOLDER
from pydantic import BaseModel, SecretStr

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.email.config import EmailConfig
from soundtouch_watchdog.adapters.logging.setup import init_logging
from soundtouch_watchdog.composition import build_production

if TYPE_CHECKING:
    from collections.abc import Iterator

    from click.testing import CliRunner, Result

_DEFAULTS_DIR = (
    Path(__file__).resolve().parent.parent / "src" / "soundtouch_watchdog" / "adapters" / "config" / "defaultconfig.d"
)

#: Every setting the shipped defaults hold whose name looks secret to the library but is not.
_NOT_SECRET = {
    "watchdog.intervals.site_pass_s": 1201,
    "watchdog.intervals.station_pass_s": 1203,
    "watchdog.intervals.pass_deadline_s": 1207,
}

#: One planted value per secret setting; the heartbeat URL carries a query so the display also
#: takes its hide-the-URL-credentials path, which rebuilds the configuration.
_PLANTED_SECRETS = {
    "email.smtp_password": "PLANTED-smtp-2c9",
    "watchdog.admin.password": "PLANTED-admin-5b7",
    "watchdog.ntfy.token": "PLANTED-ntfy-8a1",
    "watchdog.heartbeat.secret_url": "https://hc.example/ping/PLANTED-hb-4d2?x=1",
}


def _secret_paths(model: type[BaseModel], prefix: str) -> Iterator[str]:
    """Every dotted path below ``prefix`` whose setting is a ``SecretStr``, nested models walked."""
    for name, field in model.model_fields.items():
        annotation = field.annotation
        members = typing.get_args(annotation) if isinstance(annotation, types.UnionType) else (annotation,)
        path = f"{prefix}.{name}"
        if SecretStr in members:
            yield path
        for member in members:
            if isinstance(member, type) and issubclass(member, BaseModel):
                yield from _secret_paths(member, path)


#: The secret settings, read from the settings models rather than listed by hand.
_SECRET_PATHS = frozenset([*_secret_paths(WatchdogSettings, "watchdog"), *_secret_paths(EmailConfig, "email")])


def _env_line(path: str, value: object) -> str:
    return f"{path.replace('.', '__').upper()}={value}"


def _write_env(directory: Path, *, with_url: bool = True) -> Path:
    planted = {**_PLANTED_SECRETS, **_NOT_SECRET}
    if not with_url:
        planted["watchdog.heartbeat.secret_url"] = ""
    dotenv = directory / ".env"
    dotenv.write_text("".join(f"{_env_line(path, value)}\n" for path, value in planted.items()), encoding="utf-8")
    return dotenv


def _leaf(document: dict[str, Any], path: str) -> object:
    node: object = document
    for part in path.split("."):
        node = cast("dict[str, object]", node)[part]
    return node


def _masked_paths(node: object, prefix: str = "") -> Iterator[str]:
    if node == REDACTED_PLACEHOLDER:
        yield prefix
    elif isinstance(node, dict):
        for key, value in cast("dict[str, object]", node).items():
            yield from _masked_paths(value, f"{prefix}.{key}" if prefix else key)


def _config_json(cli_runner: CliRunner, dotenv: Path, *args: str) -> dict[str, Any]:
    result: Result = cli_runner.invoke(
        cli_mod.cli, ["--env-file", str(dotenv), *args, "config", "--format", "json"], obj=build_production
    )
    assert result.exit_code == 0, result.output
    return cast("dict[str, Any]", pydantic_core.from_json(result.stdout))


@pytest.mark.os_agnostic
def test_the_secret_settings_are_read_from_the_models_and_exist_in_the_shipped_defaults() -> None:
    """Premise: the walker finds the four secrets, so the masking tests below ask about each."""
    shipped: dict[str, Any] = {}
    for toml in sorted(_DEFAULTS_DIR.glob("*.toml")):
        for section, table in tomllib.loads(toml.read_text(encoding="utf-8")).items():
            shipped.setdefault(section, {}).update(table)

    assert set(_PLANTED_SECRETS) == _SECRET_PATHS
    for path in _SECRET_PATHS:
        _leaf(shipped, path)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("with_url", [True, False], ids=["url-login-hidden", "no-url-to-hide"])
def test_config_json_shows_the_pass_timings(
    cli_runner: CliRunner, user_layer_in_tmp_path: Path, clear_config_cache: None, with_url: bool
) -> None:
    shown = _config_json(cli_runner, _write_env(user_layer_in_tmp_path, with_url=with_url))

    assert {path: _leaf(shown, path) for path in _NOT_SECRET} == _NOT_SECRET


@pytest.mark.os_agnostic
def test_config_json_masks_exactly_the_secret_settings(
    cli_runner: CliRunner, user_layer_in_tmp_path: Path, clear_config_cache: None
) -> None:
    """The whole shipped configuration: a masked value is a SecretStr setting, and every one is masked.

    A new setting whose name merely looks secret (``bypass``, ``passes``, ``max_keys``) fails here
    by name until it is declared, and a new secret fails here if anything shows it.
    """
    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(_write_env(user_layer_in_tmp_path)), "config", "--format", "json"],
        obj=build_production,
    )

    assert result.exit_code == 0, result.output
    assert set(_masked_paths(pydantic_core.from_json(result.stdout))) == _SECRET_PATHS
    for value in _PLANTED_SECRETS.values():
        assert value not in result.stdout


@pytest.mark.os_agnostic
def test_config_human_shows_the_pass_timings_and_masks_the_secrets(
    cli_runner: CliRunner, user_layer_in_tmp_path: Path, clear_config_cache: None
) -> None:
    result: Result = cli_runner.invoke(
        cli_mod.cli, ["--env-file", str(_write_env(user_layer_in_tmp_path)), "config"], obj=build_production
    )

    assert result.exit_code == 0, result.output
    for path, value in _NOT_SECRET.items():
        assert f"{path.rsplit('.', 1)[1]} = {value}" in result.stdout
    for value in _PLANTED_SECRETS.values():
        assert value not in result.stdout
    assert result.stdout.count(REDACTED_PLACEHOLDER) >= len(_SECRET_PATHS)


@pytest.mark.os_agnostic
def test_config_section_shows_the_pass_timings_and_masks_the_secrets(
    cli_runner: CliRunner, user_layer_in_tmp_path: Path, clear_config_cache: None
) -> None:
    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(_write_env(user_layer_in_tmp_path)), "config", "--format", "json", "--section", "watchdog"],
        obj=build_production,
    )

    assert result.exit_code == 0, result.output
    shown = cast("dict[str, Any]", pydantic_core.from_json(result.stdout))
    assert {path: _leaf(shown, path) for path in _NOT_SECRET} == _NOT_SECRET
    assert set(_masked_paths(shown)) == {path for path in _SECRET_PATHS if path.startswith("watchdog.")}


@pytest.mark.os_agnostic
def test_config_with_a_set_override_still_shows_the_pass_timings(
    cli_runner: CliRunner, user_layer_in_tmp_path: Path, clear_config_cache: None
) -> None:
    # No URL to hide: the display's own rebuild would otherwise restore what the override lost.
    shown = _config_json(
        cli_runner, _write_env(user_layer_in_tmp_path, with_url=False), "--set", "watchdog.intervals.site_pass_s=1301"
    )

    assert _leaf(shown, "watchdog.intervals.site_pass_s") == 1301
    assert _leaf(shown, "watchdog.intervals.pass_deadline_s") == 1207
    assert set(_masked_paths(shown)) == _SECRET_PATHS


@pytest.mark.os_agnostic
def test_a_logged_event_shows_the_pass_timings_and_masks_the_secret_keys(
    user_layer_in_tmp_path: Path, clear_config_cache: None
) -> None:
    """A real event through lib_log_rich initialised from the loaded configuration.

    Its scrubber matches exact key names (the shipped ``scrub_patterns``), so ``pass`` inside a
    key name never masks it there; the secret key names the application logs stay masked.
    """
    config = build_production().get_config(dotenv_path=str(_write_env(user_layer_in_tmp_path)))
    secrets = {"smtp_password": "PLANTED-log-smtp-1a", "password": "PLANTED-log-pw-2b", "token": "PLANTED-log-tok-3c"}
    secrets["secret"] = "PLANTED-log-sec-4d"
    timings = {"site_pass_s": "VISIBLE-1201", "pass_deadline_s": "VISIBLE-1207", "pass_duration_s": "VISIBLE-9"}

    init_logging(config)
    logging.getLogger("soundtouch_watchdog.test").warning("scrub probe", extra={**secrets, **timings})
    dumped = lib_log_rich.runtime.dump(dump_format="json")

    for value in timings.values():
        assert value in dumped
    for value in secrets.values():
        assert value not in dumped
