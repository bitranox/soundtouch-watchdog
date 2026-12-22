"""Centralized logging initialization for all entry points.

Provides a single source of truth for lib_log_rich runtime configuration,
eliminating duplication between module entry (__main__.py) and console script
(cli.py) while ensuring initialization happens exactly once.

Contents:
    * :func:`init_logging` - idempotent logging initialization from the ``[lib_log_rich]``
      section and the ``LOG_*`` variables (the environment, plus the ``LOG_*`` lines of a ``.env``).
    * :func:`_build_runtime_config` - constructs RuntimeConfig from layered sources.
    * :func:`_filter_records` - puts the filters for control characters, the configured secrets
      and line breaks in front of every sink.

System Role:
    Lives in the adapters/platform layer. All entry points (module execution,
    console scripts, tests) delegate to this module for logging setup, ensuring
    consistent runtime behavior across invocation paths.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

import lib_log_rich.runtime
from dotenv import dotenv_values
from lib_layered_config.adapters.file_loaders.structured import MAX_CONFIG_FILE_BYTES
from pydantic import BaseModel, ConfigDict

from soundtouch_watchdog import __init__conf__

from .control_filter import ControlCharacterFilter, LineBreakFilter
from .secret_filter import SecretFilter, secret_forms

if TYPE_CHECKING:
    from lib_layered_config import Config

#: Third-party HTTP client loggers this project never wants below WARNING, whatever
#: [lib_log_rich] console_level/backend_level are set to. lib_log_rich's RuntimeConfig has no
#: per-named-logger level (only console_level, backend_level, graylog_level, each a single floor
#: applied to everything); attach_std_logging() in turn only sets a level on the ROOT logger (or
#: the one logger it is given). So a floor per third-party logger name has to be set here, on the
#: stdlib loggers themselves, after attach_std_logging() has raised the root logger's level -
#: otherwise these loggers inherit that raised level and log below WARNING:
#: * httpx/httpx2 log each request at INFO with its full URL, which can carry a token in the
#:   query string or path (ntfy's publish URL, the heartbeat's secret ping URL).
#: * httpcore/httpcore2 log the response at DEBUG, headers included.
_HTTP_CLIENT_LOGGER_FLOOR = logging.WARNING
_HTTP_CLIENT_LOGGER_NAMES = ("httpx", "httpx2", "httpcore", "httpcore2")


class LoggingConfigModel(BaseModel):
    """Pydantic model for [lib_log_rich] config section validation.

    Used at the boundary to parse configuration dictionaries into typed fields.
    Extra fields are allowed to pass through to lib_log_rich.RuntimeConfig.

    Example:
        >>> model = LoggingConfigModel(service="myapp", environment="staging")
        >>> model.service
        'myapp'
        >>> model.environment
        'staging'

        >>> default = LoggingConfigModel()
        >>> default.environment
        'prod'
    """

    service: str | None = None
    environment: str = "prod"

    # lib_layered_config reads an unquoted all-digit .env value (LIB_LOG_RICH__SERVICE=4711) as an int;
    # the conversion is lossless, so turning it back into text restores what the operator wrote.
    # These are labels, not credentials, so they skip the provenance-aware restore of text_fields.
    model_config = ConfigDict(extra="allow", coerce_numbers_to_str=True)


def _build_runtime_config(config: Config) -> lib_log_rich.runtime.RuntimeConfig:
    """Build RuntimeConfig from a Config object.

    Centralizes the mapping from lib_layered_config to lib_log_rich
    RuntimeConfig. Uses Pydantic for single-parse validation at the boundary.

    Args:
        config: Already-loaded layered configuration object.

    Returns:
        Fully configured runtime settings ready for lib_log_rich.init().

    Note:
        Configuration is read from the [lib_log_rich] section. All parameters
        documented in defaultconfig.toml can be specified. Unspecified values
        use lib_log_rich's built-in defaults. The service and environment
        parameters default to package metadata when not configured.
    """
    log_raw: object = config.get("lib_log_rich", default={})
    parsed = LoggingConfigModel.model_validate(cast("dict[str, object]", log_raw) if log_raw else {})

    # Apply defaults for required fields
    service = parsed.service or __init__conf__.name
    environment = parsed.environment

    # Get extra fields passed through by Pydantic
    extra_config = parsed.model_dump(exclude={"service", "environment"}, exclude_none=True)

    return lib_log_rich.runtime.RuntimeConfig(
        service=service,
        environment=environment,
        **extra_config,
    )


#: The variables lib_log_rich reads itself; the only lines of a ``.env`` logging takes.
_LOG_VARIABLE_PREFIX = "LOG_"
#: A directory holding one of these is a project root: the upward ``.env`` search stops there.
_PROJECT_MARKERS = ("pyproject.toml", ".git")


def _nearest_dotenv() -> Path | None:
    """The ``.env`` in the working directory or the nearest parent, up to the project root.

    Walks by path only: no ``chdir``, and a directory that cannot be read is passed over.
    """
    try:
        start = Path.cwd()
    except OSError:
        return None
    for directory in (start, *start.parents):
        found, stop = _dotenv_in(directory)
        if found is not None or stop:
            return found
    return None


def _dotenv_in(directory: Path) -> tuple[Path | None, bool]:
    """The ``.env`` in ``directory``, and whether the search stops there (a project root).

    A directory that cannot be read is passed over: Python before 3.14 raises for a path
    behind a directory without search permission instead of answering False.
    """
    try:
        candidate = directory / ".env"
        if candidate.is_file():
            return candidate, True
        return None, any((directory / marker).exists() for marker in _PROJECT_MARKERS)
    except OSError:
        return None, False


def _load_log_variables(dotenv_path: str | None) -> None:
    """Copy the ``LOG_*`` lines of a ``.env`` into the environment, never replacing a set variable.

    Only ``LOG_*``: any other line would be read as the environment layer by a later
    configuration load (``config --profile``, the deploy's permission read). There is no
    ``${VAR}`` expansion, as that loader has none: it would let the file's own ``VAR`` win over
    the environment's. A file that is not a regular file (a FIFO with no writer would
    block the read forever), is over the loader's size cap, or cannot be read or decoded is
    skipped, as the loader skips or refuses it.
    """
    path = Path(dotenv_path) if dotenv_path is not None else _nearest_dotenv()
    if path is None:
        return
    try:
        if not path.is_file() or path.stat().st_size > MAX_CONFIG_FILE_BYTES:
            return
        values = dotenv_values(path, encoding="utf-8", interpolate=False)
    except OSError, UnicodeDecodeError:
        return
    for name, value in values.items():
        if name.startswith(_LOG_VARIABLE_PREFIX) and value is not None:
            os.environ.setdefault(name, value)


def init_logging(config: Config, *, dotenv_path: str | None = None) -> None:
    """Initialize lib_log_rich runtime with the provided configuration.

    All entry points need logging configured, but the runtime should only
    be initialized once regardless of how many times this function is called.
    Loads .env files (to make LOG_* variables available), checks if lib_log_rich
    is already initialized, and configures it with settings from the provided
    Config object. Bridges standard Python logging to lib_log_rich for domain
    code compatibility.

    Args:
        config: Already-loaded layered configuration object containing logging
            settings in the [lib_log_rich] section.
        dotenv_path: The ``.env`` the configuration was loaded with (``--env-file``), or None
            to use the nearest ``.env`` from the working directory up to the project root.

    Raises:
        ValueError: The ``[lib_log_rich]`` section or a ``LOG_*`` variable holds a value
            lib_log_rich refuses; logging is not started (the caller retries with the defaults).

    Side Effects:
        Copies the ``LOG_*`` lines of that ``.env`` into the process environment on first
        invocation; no other line, and no variable that is already set.
        May initialize the global lib_log_rich runtime on first invocation.
        Subsequent calls have no effect.
        Takes control characters out of each record on its way to the runtime
        (:mod:`.control_filter`) and masks every secret ``config`` holds (:mod:`.secret_filter`).

    Note:
        This function is safe to call multiple times. The first call loads .env
        and initializes the runtime; subsequent calls check the initialization
        state and return immediately if already initialized.

        Only ``LOG_*`` lines are taken from the ``.env``: any other line would be read as the
        environment layer by a later configuration load (``config --profile``, the deploy's
        permission read).

    Example:
        >>> from lib_layered_config import Config
        >>> config = Config({"lib_log_rich": {"environment": "test"}}, {})
        >>> init_logging(config)  # doctest: +SKIP
    """
    if lib_log_rich.runtime.is_initialised():
        return
    _load_log_variables(dotenv_path)
    runtime_config = _build_runtime_config(config)
    lib_log_rich.runtime.init(runtime_config)
    _filter_records(lib_log_rich.runtime.attach_std_logging(), config)
    _floor_http_client_loggers()


def check_logging_config(config: Config) -> None:
    """Refuse ``config``'s logging settings as :func:`init_logging` would, without touching the runtime.

    :func:`init_logging` returns at once while a runtime is running, so a configuration loaded
    after logging started (``config --profile``'s reload) would never have its logging settings
    judged. lib_log_rich's ``validate_config`` refuses what its ``init`` refuses, with the same
    message and the same ``LOG_*`` overrides, and neither reads nor replaces the running runtime,
    so logging keeps running with the settings it started with.

    Args:
        config: Already-loaded layered configuration object.

    Raises:
        ValueError: As for :func:`init_logging`: a ``[lib_log_rich]`` value or a ``LOG_*``
            variable lib_log_rich refuses.

    Example:
        >>> from lib_layered_config import Config
        >>> check_logging_config(Config({"lib_log_rich": {"console_level": "info"}}, {}))
        >>> try:
        ...     check_logging_config(Config({"lib_log_rich": {"rate_limit": "100:60"}}, {}))
        ... except ValueError:
        ...     print("refused")
        refused
    """
    lib_log_rich.runtime.validate_config(_build_runtime_config(config))


def _filter_records(handler: logging.Handler, config: Config) -> None:
    """Give ``handler`` the filters for control characters, ``config``'s secrets and line breaks, in that order.

    The handler outlives the runtime: after a shutdown, ``attach_std_logging`` returns the one it
    attached before, still carrying the filter of the configuration logging was started with then.
    """
    for entry in list(handler.filters):
        if isinstance(entry, ControlCharacterFilter | SecretFilter | LineBreakFilter):
            handler.removeFilter(entry)
    # First, since a control character inside an echoed secret would hide it from the secret filter.
    handler.addFilter(ControlCharacterFilter())
    forms = secret_forms(config)
    if forms:
        handler.addFilter(SecretFilter(forms))
    # Last, since the secret filter has to see where a secret was broken over two lines.
    handler.addFilter(LineBreakFilter())


def _floor_http_client_loggers() -> None:
    """Keep httpx/httpx2/httpcore/httpcore2 at :data:`_HTTP_CLIENT_LOGGER_FLOOR` or above.

    Run after :func:`lib_log_rich.runtime.attach_std_logging`, which may have just raised the
    root logger's level to this project's minimum configured level (down to DEBUG). Each of these
    loggers otherwise has no level of its own, so it would inherit that raised root level and let
    a request's full URL (httpx/httpx2, at INFO) or a response's headers (httpcore/httpcore2, at
    DEBUG) through, either of which can carry a secret token (see the module-level comment).
    """
    for name in _HTTP_CLIENT_LOGGER_NAMES:
        logging.getLogger(name).setLevel(_HTTP_CLIENT_LOGGER_FLOOR)


__all__ = [
    "LoggingConfigModel",
    "check_logging_config",
    "init_logging",
]
