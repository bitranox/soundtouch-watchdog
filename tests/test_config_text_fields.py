"""Credential and name fields keep exactly the text that was written, from every layer.

lib_layered_config turns an unquoted ``.env`` or environment value that looks like a number into a
number, and only for those two layers is that lossless (``str(number)`` reads back as what was
written). A TOML file and ``--set`` hand over a real number (``1e3``, ``0x1F``, ``1_000``, ``1.50``)
whose text is gone. So a number is turned back into its digits only where the winning layer is
``.env`` or the environment, and refused everywhere else, as are a boolean, a list, a table and an
unquoted ``null``/``none``.

Everything here goes through the real loader (``load_config``, which applies ``--set`` and the
restore) and the real section loaders, with every layer root moved into a scratch directory.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from pydantic import BaseModel, SecretStr, ValidationError

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.cli import root as cli_mod
from soundtouch_watchdog.adapters.cli.config_load import describe_rejection, load_config
from soundtouch_watchdog.adapters.config.text_fields import TEXT_FIELD_KEYS
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, load_watchdog_settings
from soundtouch_watchdog.adapters.email.config import EmailConfig, load_email_config_from_dict
from soundtouch_watchdog.composition import AppServices, build_production

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner

_PREFIX = "SOUNDTOUCH_WATCHDOG___"
_APP_ROOT_VARIABLES = ("LIB_LAYERED_CONFIG_ETC",)
_USER_ROOT_VARIABLES = ("XDG_CONFIG_HOME",)
_BASE_TOML = '[watchdog]\nservice_url = "http://192.0.2.10:8000"\n'

#: Every field that must stay text, as (dotted key, TOML table, leaf, .env name).
_TEXT_FIELDS = (
    ("watchdog.admin.username", "watchdog.admin", "username", "WATCHDOG__ADMIN__USERNAME"),
    ("watchdog.admin.password", "watchdog.admin", "password", "WATCHDOG__ADMIN__PASSWORD"),
    ("watchdog.ntfy.token", "watchdog.ntfy", "token", "WATCHDOG__NTFY__TOKEN"),
    ("watchdog.ntfy.topic", "watchdog.ntfy", "topic", "WATCHDOG__NTFY__TOPIC"),
    ("watchdog.alerts.site", "watchdog.alerts", "site", "WATCHDOG__ALERTS__SITE"),
    ("email.smtp_username", "email", "smtp_username", "EMAIL__SMTP_USERNAME"),
    ("email.smtp_password", "email", "smtp_password", "EMAIL__SMTP_PASSWORD"),
)
_FIELD_IDS = [field[0] for field in _TEXT_FIELDS]


@pytest.fixture
def layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clear_config_cache: None) -> Path:
    """Move every layer root into ``tmp_path``, drop this process's prefixed variables, write the base app file."""
    del clear_config_cache
    for name in [name for name in os.environ if name.startswith(_PREFIX)]:
        monkeypatch.delenv(name)
    app_root = tmp_path / "app-root"
    for variable in _APP_ROOT_VARIABLES:
        monkeypatch.setenv(variable, str(app_root))
    for variable in _USER_ROOT_VARIABLES:
        monkeypatch.setenv(variable, str(tmp_path / "user-root"))
    _write_app_file(app_root, _BASE_TOML)
    (tmp_path / "test.env").write_text("", encoding="utf-8")
    return tmp_path


def _write_app_file(app_root: Path, text: str) -> None:
    directory = app_root / "xdg" / __init__conf__.LAYEREDCONF_SLUG
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.toml").write_text(text, encoding="utf-8")


def _toml(layers: Path, table: str, leaf: str, literal: str) -> None:
    _write_app_file(layers / "app-root", f"{_BASE_TOML}\n[{table}]\n{leaf} = {literal}\n")


def _dotenv(layers: Path, line: str) -> None:
    (layers / "test.env").write_text(line + "\n", encoding="utf-8")


def _loaded(layers: Path, *set_overrides: str) -> tuple[WatchdogSettings | None, EmailConfig | None, str]:
    """What a command sees: the settings, the email config, or the one-line refusal."""
    config, refused = load_config(
        build_production(), profile=None, env_file=str(layers / "test.env"), set_overrides=set_overrides
    )
    if refused:
        return None, None, refused
    try:
        settings = load_watchdog_settings(config.as_dict())
    except ValidationError as exc:
        return None, None, describe_rejection(exc, section="watchdog")
    try:
        email = load_email_config_from_dict(config.as_dict())
    except ValidationError as exc:
        return None, None, describe_rejection(exc, section="email")
    return settings, email, ""


def _value(settings: WatchdogSettings, email: EmailConfig, dotted: str) -> object:
    values: dict[str, object] = {
        "watchdog.admin.username": settings.admin.username,
        "watchdog.admin.password": settings.admin.password,
        "watchdog.ntfy.token": settings.ntfy.token,
        "watchdog.ntfy.topic": settings.ntfy.topic,
        "watchdog.alerts.site": settings.alerts.site,
        "email.smtp_username": email.smtp_username,
        "email.smtp_password": email.smtp_password,
    }
    value = values[dotted]
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _refusal(layers: Path, *set_overrides: str) -> str:
    settings, _email, refused = _loaded(layers, *set_overrides)
    assert settings is None, "the value must be refused, not read"
    return refused


# --- a TOML number is refused, never rewritten ------------------------------------------------


@pytest.mark.parametrize(("dotted", "table", "leaf", "_env"), _TEXT_FIELDS, ids=_FIELD_IDS)
@pytest.mark.parametrize("literal", ["1e3", "1_000", "0x1F", "+5", "0o17", "1.50", "4711"])
def test_a_number_in_a_toml_file_is_refused_naming_the_key(
    layers: Path, dotted: str, table: str, leaf: str, _env: str, literal: str
) -> None:
    _toml(layers, table, leaf, literal)
    refused = _refusal(layers)
    assert dotted.split(".", 1)[1] in refused
    assert "write it quoted" in refused


@pytest.mark.parametrize(("dotted", "table", "leaf", "_env"), _TEXT_FIELDS, ids=_FIELD_IDS)
@pytest.mark.parametrize("literal", ["true", "[1, 2]", "{ a = 1 }"])
def test_a_boolean_list_or_table_in_a_toml_file_is_refused_with_the_quote_hint(
    layers: Path, dotted: str, table: str, leaf: str, _env: str, literal: str
) -> None:
    _toml(layers, table, leaf, literal)
    refused = _refusal(layers)
    assert dotted.split(".", 1)[1] in refused
    assert "write it quoted" in refused


# --- a --set number is refused, a quoted --set value is text ----------------------------------


@pytest.mark.parametrize(("dotted", "_table", "_leaf", "_env"), _TEXT_FIELDS, ids=_FIELD_IDS)
@pytest.mark.parametrize("raw", ["1.50", "1e3", "-0", "123456", "true"])
def test_a_number_or_boolean_from_set_is_refused(
    layers: Path, dotted: str, _table: str, _leaf: str, _env: str, raw: str
) -> None:
    refused = _refusal(layers, f"{dotted}={raw}")
    assert dotted.split(".", 1)[1] in refused
    assert "write it quoted" in refused


@pytest.mark.parametrize(("dotted", "_table", "_leaf", "_env"), _TEXT_FIELDS, ids=_FIELD_IDS)
def test_a_quoted_set_value_is_read_as_the_text_written(
    layers: Path, dotted: str, _table: str, _leaf: str, _env: str
) -> None:
    settings, email, refused = _loaded(layers, f'{dotted}="123456"')
    assert refused == ""
    assert settings is not None and email is not None
    assert _value(settings, email, dotted) == "123456"


# --- .env and the environment keep their digits exactly ----------------------------------------


@pytest.mark.parametrize(("dotted", "_table", "_leaf", "env_name"), _TEXT_FIELDS, ids=_FIELD_IDS)
@pytest.mark.parametrize("written", ["123456", "0123", "4711", "1234567890123456789"])
def test_an_unquoted_all_digit_dotenv_value_is_read_as_the_digits_written(
    layers: Path, dotted: str, _table: str, _leaf: str, env_name: str, written: str
) -> None:
    _dotenv(layers, f"{env_name}={written}")
    settings, email, refused = _loaded(layers)
    assert refused == ""
    assert settings is not None and email is not None
    assert _value(settings, email, dotted) == written


@pytest.mark.parametrize(("dotted", "_table", "_leaf", "env_name"), _TEXT_FIELDS, ids=_FIELD_IDS)
def test_an_unquoted_all_digit_environment_value_is_read_as_the_digits_written(
    layers: Path, monkeypatch: pytest.MonkeyPatch, dotted: str, _table: str, _leaf: str, env_name: str
) -> None:
    monkeypatch.setenv(f"{_PREFIX}{env_name}", "987654")
    settings, email, refused = _loaded(layers)
    assert refused == ""
    assert settings is not None and email is not None
    assert _value(settings, email, dotted) == "987654"


def test_a_dotenv_password_overridden_by_a_set_number_is_refused(layers: Path) -> None:
    # The winning layer decides: the .env digits would be lossless, the --set number is not.
    _dotenv(layers, "WATCHDOG__ADMIN__PASSWORD=123456")
    refused = _refusal(layers, "watchdog.admin.password=1.50")
    assert "admin.password" in refused


def test_a_restored_dotenv_value_keeps_its_provenance(layers: Path) -> None:
    _dotenv(layers, "WATCHDOG__ADMIN__PASSWORD=123456")
    config, refused = load_config(build_production(), profile=None, env_file=str(layers / "test.env"), set_overrides=())
    assert refused == ""
    origin = config.origin("watchdog.admin.password")
    assert origin is not None
    assert origin["layer"] == "dotenv"
    assert origin["path"] is not None


# --- the conversions .env cannot undo: refused with the quote hint, never silently empty -------


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("WATCHDOG__ADMIN__PASSWORD=[1,2]", "admin.password"),
        ("WATCHDOG__ADMIN__USERNAME=none", "admin.username"),
        ("WATCHDOG__ADMIN__PASSWORD=true", "admin.password"),
        ("WATCHDOG__NTFY__TOKEN=false", "ntfy.token"),
        ("EMAIL__SMTP_USERNAME=none", "smtp_username"),
        ("EMAIL__SMTP_USERNAME=null", "smtp_username"),
        ("WATCHDOG__NTFY__TOPIC=none", "ntfy.topic"),
    ],
)
def test_an_irreversible_dotenv_conversion_is_refused_with_the_quote_hint(layers: Path, line: str, key: str) -> None:
    _dotenv(layers, line)
    refused = _refusal(layers)
    assert key in refused
    assert "write it quoted" in refused


def test_the_hint_does_not_send_an_environment_variable_user_to_dotenv_only(
    layers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(f"{_PREFIX}WATCHDOG__ADMIN__PASSWORD", "true")
    refused = _refusal(layers)
    assert "admin.password" in refused
    assert "quote the value in .env" not in refused
    assert "TOML" in refused


def test_a_secret_none_stays_the_text_written(layers: Path) -> None:
    # lib_layered_config keeps an unquoted null/none as text for a secret key.
    _dotenv(layers, "EMAIL__SMTP_PASSWORD=none")
    _settings, email, refused = _loaded(layers)
    assert refused == ""
    assert email is not None and email.smtp_password is not None
    assert email.smtp_password.get_secret_value() == "none"


def test_an_unset_email_credential_is_still_not_configured(layers: Path) -> None:
    _settings, email, refused = _loaded(layers)
    assert refused == ""
    assert email is not None
    assert email.smtp_username is None
    assert email.smtp_password is None


# --- the real command: a TOML number is a configuration error (78), named, value not shown -----


def test_check_refuses_a_numeric_toml_password_with_78_naming_the_key(
    cli_runner: CliRunner, layers: Path, production_factory: Callable[[], AppServices]
) -> None:
    _toml(layers, "watchdog.admin", "password", "1e3")
    result = cli_runner.invoke(
        cli_mod.cli, ["--env-file", str(layers / "test.env"), "check", "--json"], obj=production_factory
    )
    assert result.exit_code == 78
    envelope: dict[str, Any] = pydantic_core.from_json(result.stdout)
    assert envelope["ok"] is False
    assert "admin.password" in result.stdout
    assert "1000" not in result.stdout


# --- only a scalar integer is restored; a JSON member or a float is refused -------------------


@pytest.mark.parametrize(
    "line",
    [
        'WATCHDOG__ADMIN={"username":"u","password":1e3}',
        'WATCHDOG__ADMIN={"username":"u","password":1.50}',
        'WATCHDOG__ADMIN={"username":"u","password":-0.0}',
        "WATCHDOG__ADMIN__PASSWORD=3.5",
    ],
    ids=["json-1e3", "json-1.50", "json-minus-zero", "scalar-float"],
)
def test_a_number_that_is_not_a_plain_integer_is_refused_even_from_dotenv(layers: Path, line: str) -> None:
    _dotenv(layers, line)
    refused = _refusal(layers)
    assert "admin.password" in refused
    assert "write it quoted" in refused


def test_a_float_in_a_json_object_from_the_environment_is_refused(
    layers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(f"{_PREFIX}WATCHDOG__ADMIN", '{"username": "u", "password": 1E2}')
    refused = _refusal(layers)
    assert "admin.password" in refused
    assert "write it quoted" in refused


def test_a_json_integer_written_minus_zero_reads_as_zero_a_documented_limit(layers: Path) -> None:
    # JSON parses -0 to the integer 0, whose text is "0": the one integer the restore cannot tell
    # apart. CONFIG.md names it; this pins that the limit is what the docs say, nothing wider.
    _dotenv(layers, 'WATCHDOG__ADMIN={"username":"u","password":-0}')
    settings, _email, refused = _loaded(layers)
    assert refused == ""
    assert settings is not None
    assert settings.admin.password.get_secret_value() == "0"


# --- a table given to --set names the command line for every leaf it replaces ----------------


@pytest.mark.parametrize(
    "table",
    ['watchdog.admin={"username":"u","password":1e3}', 'watchdog.admin={"username":"u","password":123456}'],
    ids=["float-member", "int-member"],
)
def test_a_set_table_over_a_dotenv_value_is_refused_not_restored(layers: Path, table: str) -> None:
    _dotenv(layers, "WATCHDOG__ADMIN__PASSWORD=123456")
    refused = _refusal(layers, table)
    assert "admin.password" in refused


def test_a_set_table_names_the_command_line_as_the_source_of_each_leaf(layers: Path) -> None:
    _dotenv(layers, "WATCHDOG__ADMIN__PASSWORD=123456")
    config, _refused = load_config(
        build_production(),
        profile=None,
        env_file=str(layers / "test.env"),
        set_overrides=('watchdog.admin={"username":"u","password":"pw"}',),
    )
    origin = config.origin("watchdog.admin.password")
    assert origin is not None
    assert origin["layer"] != "dotenv"


# --- a refused text field stops only the section that holds it --------------------------------


def test_an_email_null_does_not_stop_the_watchdog_section_from_loading(layers: Path) -> None:
    _dotenv(layers, "EMAIL__SMTP_USERNAME=none")
    config, refused = load_config(build_production(), profile=None, env_file=str(layers / "test.env"), set_overrides=())
    assert refused == ""
    assert load_watchdog_settings(config.as_dict()).service_url
    with pytest.raises(ValidationError) as excinfo:
        load_email_config_from_dict(config.as_dict())
    assert "write it quoted" in str(excinfo.value)


def test_config_display_still_runs_with_a_refused_text_field(
    cli_runner: CliRunner, layers: Path, production_factory: Callable[[], AppServices]
) -> None:
    _dotenv(layers, "WATCHDOG__ALERTS__SITE=null")
    result = cli_runner.invoke(
        cli_mod.cli,
        ["--env-file", str(layers / "test.env"), "config", "--format", "json", "--section", "email"],
        obj=production_factory,
    )
    assert result.exit_code == 0


@pytest.mark.parametrize(
    ("override", "key"),
    [("email.smtp_username=null", "smtp_username"), ("watchdog.admin.username=null", "admin.username")],
)
def test_a_null_from_set_for_a_text_field_is_refused_with_the_hint(layers: Path, override: str, key: str) -> None:
    refused = _refusal(layers, override, 'email.smtp_password="pw"')
    assert key in refused
    assert "write it quoted" in refused


def test_the_tested_fields_are_exactly_the_restored_fields() -> None:
    assert {field[0] for field in _TEXT_FIELDS} == set(TEXT_FIELD_KEYS)


def _text_typed_leaves(model: type[BaseModel], prefix: str) -> list[str]:
    leaves: list[str] = []
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            leaves.extend(_text_typed_leaves(annotation, f"{prefix}{name}."))
        elif annotation in (str, SecretStr, str | None, SecretStr | None):
            leaves.append(f"{prefix}{name}")
    return leaves


def _refuses_a_number_with_the_hint(dotted: str) -> bool:
    section, *path = dotted.split(".")
    node: dict[str, Any] = {path[-1]: 4711}
    for part in reversed(path[:-1]):
        node = {part: node}
    tree: dict[str, Any] = {"watchdog": {"service_url": "http://192.0.2.10:8000"}}
    tree.setdefault(section, {}).update(node)
    try:
        load_watchdog_settings(tree) if section == "watchdog" else load_email_config_from_dict(tree)
    except ValidationError as exc:
        return "write it quoted" in str(exc)
    return False


def test_every_field_that_refuses_a_number_with_the_hint_is_one_the_loader_restores() -> None:
    # The restore list and the validators are kept by hand in two places; this pins them together
    # from the models themselves, in both directions.
    candidates = _text_typed_leaves(WatchdogSettings, "watchdog.") + _text_typed_leaves(EmailConfig, "email.")
    assert len(candidates) > len(TEXT_FIELD_KEYS), "the walk must also see text fields that are not restored"
    hinted = {dotted for dotted in candidates if _refuses_a_number_with_the_hint(dotted)}
    assert hinted == set(TEXT_FIELD_KEYS)


# --- a partial table given to --set changes only the leaves it names --------------------------


@pytest.mark.parametrize("table", ['watchdog.admin={"username":"u"}', "watchdog.admin={}"], ids=["partial", "empty"])
def test_a_partial_set_table_keeps_the_dotenv_value_it_does_not_name(layers: Path, table: str) -> None:
    _dotenv(layers, "WATCHDOG__ADMIN__USERNAME=x\nWATCHDOG__ADMIN__PASSWORD=123456")
    config, refused = load_config(
        build_production(), profile=None, env_file=str(layers / "test.env"), set_overrides=(table,)
    )
    assert refused == ""
    origin = config.origin("watchdog.admin.password")
    assert origin is not None
    assert origin["layer"] == "dotenv"
    settings = load_watchdog_settings(config.as_dict())
    assert settings.admin.password.get_secret_value() == "123456"


def test_a_later_set_table_that_drops_an_earlier_leaf_leaves_its_dotenv_source(layers: Path) -> None:
    # The second --set gives the same key a table again and replaces the first one's, so the
    # password leaf the first named is dropped and the .env value is what is merged. A leaf set
    # beside a table over it (watchdog.admin.password= then watchdog.admin=) is refused as a
    # usage error instead: test_cli_config_errors.py::test_conflicting_set_overrides_are_a_usage_error.
    _dotenv(layers, "WATCHDOG__ADMIN__PASSWORD=123456")
    config, refused = load_config(
        build_production(),
        profile=None,
        env_file=str(layers / "test.env"),
        set_overrides=('watchdog.admin={"password":1.50}', "watchdog.admin={}"),
    )
    assert refused == ""
    origin = config.origin("watchdog.admin.password")
    assert origin is not None
    assert origin["layer"] == "dotenv"
    assert load_watchdog_settings(config.as_dict()).admin.password.get_secret_value() == "123456"
