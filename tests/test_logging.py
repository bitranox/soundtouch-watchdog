"""Tests for the logging configuration model.

LoggingConfigModel validation is tested here. The init_logging function
is tested via CLI integration tests in test_cli_core.py.
"""

from __future__ import annotations

import logging
import re
import tomllib
from pathlib import Path

import lib_log_rich.runtime
import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters.logging.setup import LoggingConfigModel, init_logging
from soundtouch_watchdog.composition import build_production

_DEFAULT_LOGGING_TOML = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "90-logging.toml"
)


@pytest.mark.os_agnostic
def test_logging_config_model_allows_extra_fields() -> None:
    """Extra fields pass through for lib_log_rich RuntimeConfig."""
    parsed = LoggingConfigModel.model_validate({"service": "test", "environment": "dev", "custom_field": "value"})

    assert parsed.service == "test"
    assert parsed.environment == "dev"
    extra = parsed.model_dump(exclude={"service", "environment"}, exclude_none=True)
    assert extra == {"custom_field": "value"}


@pytest.mark.os_agnostic
def test_logging_config_model_defaults() -> None:
    """Empty input produces sensible defaults."""
    parsed = LoggingConfigModel.model_validate({})

    assert parsed.service is None
    assert parsed.environment == "prod"


# ======================== scrub configuration ========================


@pytest.mark.os_agnostic
def test_the_shipped_default_config_scrubs_smtp_password() -> None:
    """lib_log_rich's scrubber matches an EXACT field key, not a substring: its built-in
    "password" pattern never matches a field literally named smtp_password, so this project's
    own default config lists it explicitly rather than relying on a call-site keyword scan."""
    parsed = tomllib.loads(_DEFAULT_LOGGING_TOML.read_text(encoding="utf-8"))

    assert parsed["lib_log_rich"]["scrub_patterns"]["smtp_password"] == ".+"


@pytest.mark.os_agnostic
def test_the_scrub_patterns_table_passes_through_as_an_extra_field() -> None:
    """LoggingConfigModel(extra="allow") is what carries scrub_patterns from config into
    lib_log_rich.runtime.RuntimeConfig (adapters.logging.setup._build_runtime_config passes
    every extra field through unchanged): pin that smtp_password survives that pass-through."""
    section = tomllib.loads(_DEFAULT_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]

    parsed = LoggingConfigModel.model_validate(section)
    extra = parsed.model_dump(exclude={"service", "environment"}, exclude_none=True)

    assert extra["scrub_patterns"]["smtp_password"] == ".+"


@pytest.mark.os_agnostic
def test_the_documented_scrub_default_names_every_field_the_shipped_table_masks() -> None:
    """The comment above scrub_patterns is what an owner reads before overriding it: a field it
    leaves out reads as unprotected, or tempts an override that drops it."""
    text = _DEFAULT_LOGGING_TOML.read_text(encoding="utf-8")
    comment = text[text.index("# Purpose: Regex patterns to redact") : text.index("\nscrub_patterns =")]
    default_line = next(line for line in comment.splitlines() if line.startswith("# Default:"))
    shipped = tomllib.loads(_DEFAULT_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]["scrub_patterns"]

    assert [field for field in shipped if field not in default_line] == []


# ======================== scrubbing a real event ========================

_ENV_EXAMPLE = re.compile(
    r"^# Environment Variable: (SOUNDTOUCH_WATCHDOG___LIB_LOG_RICH__SCRUB_PATTERNS\w*)=(.+)$", re.MULTILINE
)
_DOTENV_EXAMPLE = re.compile(r"^# \.env: (LIB_LOG_RICH__SCRUB_PATTERNS\w*=.+)$", re.MULTILINE)
#: The commented-out line of .env.example an owner uncomments to apply the override.
_DOTENV_LINE = re.compile(r"^# (LIB_LOG_RICH__SCRUB_PATTERNS\w*=.+)$", re.MULTILINE)
_ENV_EXAMPLE_FILE = Path(__file__).resolve().parent.parent / ".env.example"
#: Both files that document the override; each must teach a form that works.
_DOCUMENTING_FILES = pytest.mark.parametrize(
    "source", [_DEFAULT_LOGGING_TOML, _ENV_EXAMPLE_FILE], ids=["90-logging.toml", ".env.example"]
)


def _logged_json_after(config: Config, extra: dict[str, str]) -> str:
    """Initialise logging from ``config``, log one event carrying ``extra``, return the JSON dump."""
    init_logging(config)
    logging.getLogger("soundtouch_watchdog.test").warning("scrub probe", extra=extra)
    return lib_log_rich.runtime.dump(dump_format="json")


@pytest.mark.os_agnostic
def test_a_logged_smtp_password_is_masked_by_the_shipped_scrub_patterns() -> None:
    """Drives a real event through lib_log_rich initialised from the shipped [lib_log_rich]
    table. The unlisted key is the control: it proves the dump would show a leaked value."""
    section = tomllib.loads(_DEFAULT_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]

    dumped = _logged_json_after(
        Config({"lib_log_rich": section}, {}),
        {"smtp_password": "PLANTED-smtp-pw-7c1", "smtp_unlisted": "CONTROL-value-3e9"},
    )

    assert "smtp_password" in dumped
    assert "PLANTED-smtp-pw-7c1" not in dumped
    assert "CONTROL-value-3e9" in dumped, "control: an unlisted key must reach the dump unmasked"


def _documented(pattern: re.Pattern[str], source: Path) -> re.Match[str]:
    match = pattern.search(source.read_text(encoding="utf-8"))
    assert match is not None, f"{source.name} must document how to override scrub_patterns"
    return match


def _assert_override_masks_both(dumped: str) -> None:
    assert "CONTROL-value-3e9" in dumped, "control: the event must reach the dump, unlisted key unmasked"
    assert "PLANTED-smtp-pw-7c1" not in dumped, "the override must not drop the shipped smtp_password"
    assert "PLANTED-api-key-5d2" not in dumped, "the override must add the field it names"


#: Two keys the override must mask, and an unlisted one that proves the event reached the dump.
_BOTH_SECRETS = {
    "smtp_password": "PLANTED-smtp-pw-7c1",
    "api_key": "PLANTED-api-key-5d2",
    "smtp_unlisted": "CONTROL-value-3e9",
}


@pytest.mark.os_agnostic
@_DOCUMENTING_FILES
def test_the_documented_environment_override_for_scrub_patterns_adds_to_the_table(
    monkeypatch: pytest.MonkeyPatch, clear_config_cache: None, source: Path
) -> None:
    """The documented example must load, add its field, and keep smtp_password."""
    match = _documented(_ENV_EXAMPLE, source)
    monkeypatch.setenv(match.group(1), match.group(2))

    _assert_override_masks_both(_logged_json_after(build_production().get_config(), _BOTH_SECRETS))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("source", "pattern"),
    [
        (_DEFAULT_LOGGING_TOML, _DOTENV_EXAMPLE),
        (_ENV_EXAMPLE_FILE, _DOTENV_EXAMPLE),
        (_ENV_EXAMPLE_FILE, _DOTENV_LINE),
    ],
    ids=["90-logging.toml", ".env.example", ".env.example-uncommented-line"],
)
def test_the_documented_dotenv_override_for_scrub_patterns_adds_to_the_table(
    tmp_path: Path, clear_config_cache: None, source: Path, pattern: re.Pattern[str]
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(_documented(pattern, source).group(1) + "\n", encoding="utf-8")

    config = build_production().get_config(dotenv_path=str(dotenv))

    _assert_override_masks_both(_logged_json_after(config, _BOTH_SECRETS))


# ======================== httpx2 / httpcore2 logger floors ========================

#: The shipped floor: an INFO line from httpx/httpx2 names the full
#: request URL, which can carry a token in its query string or path; httpcore's/httpcore2's DEBUG
#: trace logs response headers. Both stay at WARNING or above however loud the rest of logging is.
_HTTP_LOGGER_NAMES = ("httpx", "httpx2", "httpcore", "httpcore2")


def _debug_console_level_config() -> Config:
    """The shipped [lib_log_rich] table with console_level raised to DEBUG.

    Mirrors what an owner debugging a stuck pass would set (CONFIG.md's
    ``--set lib_log_rich.console_level=DEBUG`` example): the floor on the HTTP client loggers
    must hold even then, not just at the shipped default.
    """
    section = dict(tomllib.loads(_DEFAULT_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"])
    section["console_level"] = "DEBUG"
    return Config({"lib_log_rich": section}, {})


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("logger_name", "level", "marker"),
    [
        ("httpx2", logging.INFO, "PLANTED-httpx2-info-marker"),
        ("httpx", logging.INFO, "PLANTED-httpx-info-marker"),
        ("httpcore2.http11", logging.DEBUG, "PLANTED-httpcore2-debug-marker"),
        ("httpcore.http11", logging.DEBUG, "PLANTED-httpcore-debug-marker"),
    ],
    ids=["httpx2-info", "httpx-info", "httpcore2-debug", "httpcore-debug"],
)
def test_the_shipped_http_client_loggers_stay_at_warning_with_console_level_debug(
    logger_name: str, level: int, marker: str
) -> None:
    """With everything else turned up to DEBUG, an INFO line from httpx/httpx2 (it names the full
    request URL) and a DEBUG line from httpcore/httpcore2 (it logs response headers) must still
    never reach the dump: both can carry a secret token."""
    init_logging(_debug_console_level_config())

    logging.getLogger(logger_name).log(level, marker)
    logging.getLogger("soundtouch_watchdog.test").warning("control event reaches the dump")
    dumped = lib_log_rich.runtime.dump(dump_format="json")

    assert marker not in dumped
    assert "control event reaches the dump" in dumped, "control: the probe itself must have logged something"
