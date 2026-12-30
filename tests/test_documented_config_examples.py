"""Every configuration example the docs show loads through the real loader, lands where it says, and validates.

An owner copies these examples verbatim, so a form a dependency stops accepting (btx_lib_mail 3.0.0
refusing a comma-separated ``smtp_hosts``) or a form the loader silently files somewhere else (a
``SOUNDTOUCH_WATCHDOG___`` name inside a ``.env`` file) must fail the suite, not the owner's
install. Each example is taken from the file as written:

* Markdown (CONFIG.md, INSTALL.md): a ```` ```toml ```` block is an app-layer file, a
  ```` ```dotenv ```` block is a ``.env`` file, and every ``SOUNDTOUCH_WATCHDOG___<NAME>=value``
  assignment in a ```` ```bash ```` block is an environment variable.
* ``.env.example``: each ``# Environment Variable:``, ``# .env:``, ``# .env, one key per ...:``
  line and each commented-out ``# KEY=value`` line an owner uncomments.
* ``docs/examples/soundtouch-watchdog.env.example``: every line, set the way Compose's
  ``env_file:`` sets it.

Each is loaded by ``build_production().get_config()`` with every layer root moved into a scratch
directory, so nothing from this machine leaks in. Then every key it names must come from the
layer the example writes (its provenance; for a value that loads as a table, every leaf), and
the ``[email]`` and ``[watchdog]`` sections must pass the models ``serve`` parses them with.
Native ``LOG_*`` variables are lib_log_rich's own mechanism, not this loader's, and are not
examples here.
"""

from __future__ import annotations

import os
import re
import shlex
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.config.overrides import apply_overrides, parse_override
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings
from soundtouch_watchdog.adapters.email.config import load_email_config_from_dict
from soundtouch_watchdog.composition import build_production

_ROOT = Path(__file__).resolve().parent.parent
_PREFIX = "SOUNDTOUCH_WATCHDOG___"
_MARKDOWN_SOURCES = ("CONFIG.md", "INSTALL.md")
_SET_SOURCES = ("README.md", "CONFIG.md", "docs/usage.md")
_DOTENV_EXAMPLE = ".env.example"
_COMPOSE_ENV_EXAMPLE = "docs/examples/soundtouch-watchdog.env.example"
_COMPOSE_YAML = "docs/examples/compose.yaml"

#: The environment variables that move the app layer's and the user layer's root.
_APP_ROOT_VARIABLE = "LIB_LAYERED_CONFIG_ETC"
_USER_ROOT_VARIABLE = "XDG_CONFIG_HOME"

_FENCE = re.compile(r"^```(?P<info>[^`\s]*)[^\n]*\n(?P<body>.*?)^```\s*$", re.MULTILINE | re.DOTALL)
_ASSIGNMENT = re.compile(r"^(?P<name>[A-Z][A-Z0-9_]*)=(?P<value>.*)$", re.DOTALL)
_ENV_LINE = re.compile(r"^# Environment Variable: (?P<name>SOUNDTOUCH_WATCHDOG___\w+)=(?P<value>.*)$", re.MULTILINE)
_DOTENV_LINE = re.compile(r"^# \.env: (?P<line>[A-Z][A-Z0-9_]*=.*)$", re.MULTILINE)
_DOTENV_PAIR = re.compile(r"^# \.env, one key per \w+: (?P<first>\S+=\S+) and (?P<second>\S+=\S+)$", re.MULTILINE)
_UNCOMMENT_LINE = re.compile(r"^# (?P<line>[A-Z][A-Z0-9_]*__[A-Z0-9_]+=.*)$", re.MULTILINE)
_COMPOSE_STATE_VAR = re.compile(r"^\s*(?P<name>SOUNDTOUCH_WATCHDOG___\w+):\s*(?P<value>\S+)\s*$", re.MULTILINE)
_SET_OPTION = re.compile(r"--set\s+(?P<option>(?:'[^']*'|\"[^\"]*\"|\S)+)")


class Form(StrEnum):
    """How an example reaches the loader, named by the provenance layer it must come from."""

    ENV = "env"
    DOTENV = "dotenv"
    TOML = "app"


@dataclass(frozen=True, kw_only=True)
class Example:
    """One configuration example as the docs show it.

    Attributes:
        where: ``<file>:<line>``, the id a failure names.
        form: How it is loaded.
        text: The TOML document or the ``.env`` lines (``TOML``/``DOTENV``).
        variables: The environment variables it sets (``ENV``).
    """

    where: str
    form: Form
    text: str = ""
    variables: tuple[tuple[str, str], ...] = ()


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _shell_value(raw: str) -> str:
    """A shell-quoted value as the shell hands it over; an unquoted one as written."""
    return shlex.split(raw)[0] if raw[:1] in {"'", '"'} else raw


def _without_leading_runners(words: list[str]) -> list[str]:
    """Drop ``export``, ``sudo``, ``sudo -E`` and ``env`` before the assignments they run."""
    while words:
        if words[0] in {"export", "env"}:
            words = words[1:]
            continue
        if words[0] == "sudo":
            words = words[1:]
            if words[:1] == ["-E"]:
                words = words[1:]
            continue
        break
    return words


def _prefixed_assignments(body: str) -> tuple[tuple[str, str], ...]:
    """Every ``SOUNDTOUCH_WATCHDOG___<NAME>=value`` a shell block assigns, before its command.

    INSTALL.md runs some assignments through ``sudo``, ``sudo -E`` or ``env`` (none
    ``SOUNDTOUCH_WATCHDOG___``-prefixed today, but a future one must still be collected): strip
    those before scanning words, so the first assignment is not mistaken for the command itself.
    """
    found: list[tuple[str, str]] = []
    for line in body.replace("\\\n", " ").splitlines():
        words = _without_leading_runners(shlex.split(line, comments=True))
        for word in words:
            match = _ASSIGNMENT.match(word)
            if match is None:
                break
            if match["name"].startswith(_PREFIX):
                found.append((match["name"], match["value"]))
    return tuple(found)


def _markdown_example(name: str, *, line: int, info: str, body: str) -> Example | None:
    where = f"{name}:{line}"
    if info == "toml":
        return Example(where=where, form=Form.TOML, text=body)
    if info == "dotenv":
        return Example(where=where, form=Form.DOTENV, text=body)
    variables = _prefixed_assignments(body) if info in {"bash", "sh", "shell"} else ()
    return Example(where=where, form=Form.ENV, variables=variables) if variables else None


def _markdown_examples(name: str) -> Iterator[Example]:
    text = (_ROOT / name).read_text(encoding="utf-8")
    for fence in _FENCE.finditer(text):
        line = _line_of(text, fence.start())
        example = _markdown_example(name, line=line, info=fence["info"], body=fence["body"])
        if example is not None:
            yield example


def _dotenv_example_file_examples() -> Iterator[Example]:
    text = (_ROOT / _DOTENV_EXAMPLE).read_text(encoding="utf-8")
    for match in _ENV_LINE.finditer(text):
        variables = ((match["name"], _shell_value(match["value"])),)
        yield Example(where=f"{_DOTENV_EXAMPLE}:{_line_of(text, match.start())}", form=Form.ENV, variables=variables)
    for pattern, groups in (
        (_DOTENV_LINE, ("line",)),
        (_DOTENV_PAIR, ("first", "second")),
        (_UNCOMMENT_LINE, ("line",)),
    ):
        for match in pattern.finditer(text):
            body = "\n".join(match[group] for group in groups) + "\n"
            yield Example(where=f"{_DOTENV_EXAMPLE}:{_line_of(text, match.start())}", form=Form.DOTENV, text=body)


def _compose_env_example() -> Example:
    """Compose's ``env_file:`` sets each ``NAME=value`` line as written, an empty value included."""
    text = (_ROOT / _COMPOSE_ENV_EXAMPLE).read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    variables = tuple(cast("tuple[str, str]", tuple(line.split("=", 1))) for line in lines)
    return Example(where=_COMPOSE_ENV_EXAMPLE, form=Form.ENV, variables=variables)


def _compose_state_directory_examples() -> Iterator[Example]:
    """Compose's own ``environment:`` entries that are ``SOUNDTOUCH_WATCHDOG___`` variables.

    A renamed setting (``watchdog.state.directory`` included) must fail here: this goes through
    the same real loader and model validation as every other example, unlike
    ``test_the_state_directory_setting_matches_the_state_volume_mount``, which only compares
    strings and never loads the setting.
    """
    text = (_ROOT / _COMPOSE_YAML).read_text(encoding="utf-8")
    for match in _COMPOSE_STATE_VAR.finditer(text):
        variables = ((match["name"], match["value"]),)
        yield Example(
            where=f"{_COMPOSE_YAML}:{_line_of(text, match.start())}",
            form=Form.ENV,
            variables=variables,
        )


def _set_options() -> Iterator[tuple[str, str]]:
    """Every documented ``--set SECTION.KEY=VALUE`` CLI override, from a ``bash`` fence.

    Returns ``(where, raw_option)`` pairs; ``raw_option`` is what ``--set`` itself takes, shell
    quoting resolved the way the shell would hand it to the process.
    """
    for name in _SET_SOURCES:
        text = (_ROOT / name).read_text(encoding="utf-8")
        for fence in _FENCE.finditer(text):
            if fence["info"] not in {"bash", "sh", "shell"}:
                continue
            for match in _SET_OPTION.finditer(fence["body"]):
                where = f"{name}:{_line_of(text, fence.start() + match.start())}"
                yield where, shlex.split(match["option"])[0]


def _all_examples() -> list[Example]:
    examples = [example for name in _MARKDOWN_SOURCES for example in _markdown_examples(name)]
    examples.extend(_dotenv_example_file_examples())
    examples.append(_compose_env_example())
    examples.extend(_compose_state_directory_examples())
    return examples


_EXAMPLES = _all_examples()


def _dotted_key(name: str) -> str:
    """``EMAIL__SMTP_HOSTS__0`` (or the prefixed form) as the loader's provenance key."""
    return name.removeprefix(_PREFIX).lower().replace("__", ".")


def _leaf_keys(table: Mapping[str, Any], prefix: str = "") -> Iterator[str]:
    for key, value in table.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, Mapping):
            yield from _leaf_keys(cast("Mapping[str, Any]", value), f"{dotted}.")
        else:
            yield dotted


def _named_keys(example: Example) -> list[str]:
    if example.form is Form.TOML:
        return list(_leaf_keys(cast("Mapping[str, Any]", tomllib.loads(example.text))))
    if example.form is Form.DOTENV:
        return [_dotted_key(line.split("=", 1)[0]) for line in example.text.splitlines() if "=" in line]
    return [_dotted_key(name) for name, _value in example.variables]


def _landed_keys(loaded: Mapping[str, Any], key: str) -> list[str]:
    """The keys whose provenance tells where a named key landed.

    A JSON object written as a ``.env`` or environment value loads as a table, and provenance is
    kept per leaf: the table's own key can still carry the entry of the empty table a default
    file declares (``console_styles = {}``), although every value in it came from the example.

    Args:
        loaded: The loaded configuration as a mapping.
        key: A dotted key the example names.

    Returns:
        The table's dotted leaves when ``key`` loaded as a non-empty table, else ``[key]``.
    """
    node: object = loaded
    for part in key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return [key]
        node = cast("Mapping[str, object]", node)[part]
    if isinstance(node, Mapping) and node:
        return list(_leaf_keys(cast("Mapping[str, Any]", node), f"{key}."))
    return [key]


@pytest.fixture
def scratch_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Move every layer root into ``tmp_path`` and drop this process's own prefixed variables.

    Returns:
        The app layer's root; :func:`_write_app_file` places a file where the loader reads it.
    """
    for name in [name for name in os.environ if name.startswith(_PREFIX)]:
        monkeypatch.delenv(name)
    app_root = tmp_path / "app-root"
    monkeypatch.setenv(_APP_ROOT_VARIABLE, str(app_root))
    monkeypatch.setenv(_USER_ROOT_VARIABLE, str(tmp_path / "user-root"))
    return app_root


def _write_app_file(app_root: Path, text: str) -> None:
    """The app layer's ``config.toml`` at ``xdg/<slug>`` under the app layer's root."""
    directory = app_root / "xdg" / __init__conf__.LAYEREDCONF_SLUG
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.toml").write_text(text, encoding="utf-8")


def _load(example: Example, *, app_root: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    dotenv = app_root.parent / "example.env"
    dotenv.write_text(example.text if example.form is Form.DOTENV else "", encoding="utf-8")
    if example.form is Form.TOML:
        _write_app_file(app_root, example.text)
    for name, value in example.variables:
        monkeypatch.setenv(name, value)
    return build_production().get_config(dotenv_path=str(dotenv))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "line",
    [
        "SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=/var/lib/soundtouch-watchdog serve",
        "export SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=/var/lib/soundtouch-watchdog",
        "sudo SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=/var/lib/soundtouch-watchdog serve",
        "sudo -E SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=/var/lib/soundtouch-watchdog serve",
        "env SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=/var/lib/soundtouch-watchdog serve",
        "sudo env SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY=/var/lib/soundtouch-watchdog serve",
    ],
    ids=["bare", "export", "sudo", "sudo -E", "env", "sudo env"],
)
def test_a_prefixed_assignment_is_collected_behind_sudo_sudo_e_and_env(line: str) -> None:
    """INSTALL.md runs some assignments through sudo/sudo -E/env; none should hide them."""
    assert _prefixed_assignments(line) == (
        ("SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY", "/var/lib/soundtouch-watchdog"),
    )


@pytest.mark.os_agnostic
def test_the_docs_show_examples_of_every_form() -> None:
    """Control: the extraction finds what the docs hold, so an empty list cannot pass the test below."""
    by_form = {form: [example.where for example in _EXAMPLES if example.form is form] for form in Form}

    assert all(by_form.values()), by_form
    assert any(example.where.startswith("CONFIG.md") and example.form is Form.ENV for example in _EXAMPLES)
    assert any(example.where == _COMPOSE_ENV_EXAMPLE for example in _EXAMPLES)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("source", [*_MARKDOWN_SOURCES, _DOTENV_EXAMPLE, _COMPOSE_YAML])
def test_every_source_contributes_at_least_one_example(source: str) -> None:
    """The control above only checks each FORM has an example somewhere: a fence-regex regression
    (CRLF so ``^```\\s*$`` never closes, an indented fence) that drops every example in ONE file
    still passes it, since another file's example of the same form stands in. Pin a per-source
    minimum instead."""
    assert any(example.where.startswith(f"{source}:") for example in _EXAMPLES), source


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "example",
    [pytest.param(example, id=example.where) for example in _EXAMPLES],
)
def test_a_documented_configuration_example_loads_lands_and_validates(
    example: Example, scratch_layers: Path, monkeypatch: pytest.MonkeyPatch, clear_config_cache: None
) -> None:
    config = _load(example, app_root=scratch_layers, monkeypatch=monkeypatch)

    loaded = config.as_dict()
    landed = [leaf for key in _named_keys(example) for leaf in _landed_keys(loaded, key)]
    misfiled = {key: config.origin(key) for key in landed}
    misfiled = {
        key: origin for key, origin in misfiled.items() if origin is None or origin["layer"] != example.form.value
    }
    assert misfiled == {}, f"keys not loaded from the {example.form.value} layer the example writes"

    load_email_config_from_dict(config.as_dict())
    load_watchdog_settings(config.as_dict())


_SET_OPTIONS = list(_set_options())


@pytest.mark.os_agnostic
def test_the_set_option_extraction_finds_something() -> None:
    """Control: an empty ``_SET_OPTIONS`` makes the parametrized test below collect zero cases and
    pytest skip it with "got empty parameter set" rather than fail, which would hide a changed
    ``--set`` spelling or the examples moving to an unscanned fence language."""
    assert _SET_OPTIONS


@pytest.mark.os_agnostic
@pytest.mark.parametrize("where_option", _SET_OPTIONS, ids=[where for where, _option in _SET_OPTIONS])
def test_a_documented_set_override_applies_through_the_real_loader(
    where_option: tuple[str, str], scratch_layers: Path, monkeypatch: pytest.MonkeyPatch, clear_config_cache: None
) -> None:
    """``--set SECTION.KEY=VALUE`` (``_SET_SOURCES``) parses, applies through
    :func:`apply_overrides` (``Config.with_overrides``) and lands at the dotted key it names; a
    renamed setting in any section fails here, since the override itself would be the only thing
    creating that key.

    ``base.origin(dotted)`` before the override is the catch: the override's own
    ``with_overrides`` layer always satisfies ``merged.origin(dotted) is not None``, since it
    creates whatever key it names, even one the bundled defaults never had. Requiring the
    unmodified base to already carry that key (from the bundled defaults) closes that gap for
    every documented ``--set``, including the ``lib_log_rich.*`` ones no model here validates.
    """
    _where, raw_option = where_option
    override = parse_override(raw_option)
    base = build_production().get_config()

    dotted = ".".join((override.section, *override.key_path))
    assert base.origin(dotted) is not None, f"{dotted} is not a key the bundled defaults declare"

    merged = apply_overrides(base, (raw_option,))
    origin = merged.origin(dotted)
    assert origin is not None and origin["layer"] == "cli", (dotted, origin)

    config_dict = merged.as_dict()
    if override.section == "email":
        load_email_config_from_dict(config_dict)
    elif override.section == "watchdog":
        load_watchdog_settings(config_dict)
