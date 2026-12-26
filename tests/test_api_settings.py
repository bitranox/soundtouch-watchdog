"""``[watchdog.api]``: whether another program may ask for the status, where, and who."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.config.api_settings import ApiSettings, api_socket_path
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings

if TYPE_CHECKING:
    from collections.abc import Mapping

SHIPPED = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "69-watchdog-api.toml"
)
DEFAULTS = {
    "enabled": True,
    "socket_path": "",
    "group": "",
    "max_connections": 8,
    "request_timeout_s": 5,
    "change_settings": True,
}


def test_the_shipped_file_says_what_the_model_defaults_to() -> None:
    assert tomllib.loads(SHIPPED.read_text(encoding="utf-8")) == {"watchdog": {"api": DEFAULTS}}
    assert ApiSettings().model_dump() == DEFAULTS
    assert WatchdogSettings().api == ApiSettings()


@pytest.mark.parametrize(
    ("values", "path"),
    [
        ({}, "/run/x/api.sock"),
        ({"socket_path": "/srv-run/own.sock"}, "/srv-run/own.sock"),
        ({"enabled": False}, None),
        ({"enabled": False, "socket_path": "/srv-run/own.sock"}, None),
    ],
)
def test_the_socket_is_where_the_settings_say_else_in_the_runtime_directory(
    values: Mapping[str, object], path: str | None
) -> None:
    found = api_socket_path(ApiSettings.model_validate(values), runtime_directory="/run/x")
    assert found == (None if path is None else Path(path))


def test_without_a_runtime_directory_only_a_path_of_its_own_gives_a_socket() -> None:
    assert api_socket_path(ApiSettings(), runtime_directory="") is None
    assert api_socket_path(ApiSettings(socket_path="/a/b.sock"), runtime_directory="") == Path("/a/b.sock")


def test_of_several_runtime_directories_the_first_one_counts() -> None:
    # systemd joins the names of one RuntimeDirectory= line with colons.
    assert api_socket_path(ApiSettings(), runtime_directory="/run/a:/run/b") == Path("/run/a/api.sock")


@pytest.mark.parametrize("length", [107, 108])
def test_a_path_longer_than_the_system_takes_is_refused(length: int) -> None:
    path = "/" + "x" * (length - 1)
    if length == 107:
        assert ApiSettings(socket_path=path).socket_path == path
        return
    with pytest.raises(ValidationError, match="107 bytes"):
        ApiSettings(socket_path=path)


def test_the_length_counts_bytes_not_characters() -> None:
    with pytest.raises(ValidationError, match="107 bytes"):
        ApiSettings(socket_path="/" + chr(0xE4) * 54)


@pytest.mark.parametrize(
    ("values", "why"),
    [
        ({"socket_path": "run/api.sock"}, "absolute"),
        ({"socket_path": "/run/x/"}, "names a directory"),
        ({"socket_path": "/run/a\nb"}, "control character"),
        ({"group": "a b"}, "group name"),
        ({"group": "x" * 33}, "group name"),
        ({"max_connections": 0}, "greater than or equal to 1"),
        ({"max_connections": 65}, "less than or equal to 64"),
        ({"request_timeout_s": 0}, "greater than or equal to 1"),
        ({"request_timeout_s": 61}, "less than or equal to 60"),
        ({"port": 80}, "Extra inputs"),
    ],
)
def test_a_value_that_cannot_work_is_refused(values: Mapping[str, object], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        ApiSettings.model_validate(values)


def test_blanks_around_the_names_do_not_count() -> None:
    settings = ApiSettings(socket_path=" /a/b.sock ", group=" staff ")
    assert (settings.socket_path, settings.group) == ("/a/b.sock", "staff")
