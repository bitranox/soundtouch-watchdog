"""Load the layered configuration for the CLI, and refuse a command that needs a broken one.

The root group loads the configuration before any subcommand's options are parsed, so it cannot
report a failure in the form the subcommand promises, and it must not block a command that never
reads the configuration (``config-deploy`` is how a broken file is replaced; ``--help`` has to
work meanwhile). It therefore records the failure, and each command that reads the configuration
asks for it through :func:`require_config` or reports it itself (``check`` prints an envelope).

What the command line itself gets wrong is not a configuration failure: a malformed or
conflicting ``--set`` or an invalid ``--profile`` name is a usage error (exit 2), checked BEFORE
loading so that a broken file cannot hide it from a command that does not read the
configuration.

Contents:
    * :func:`load_config` - load with profile, ``.env`` and ``--set``, or say why not.
    * :func:`start_logging` - start logging, recording a refused ``[lib_log_rich]`` table.
    * :class:`LoggingUnavailableError` - not even the defaults start (a bad ``LOG_*`` variable).
    * :func:`describe_rejection` - one line naming each refused key, never its value.
    * :func:`rejection_problems` - the same, one entry per refused key.
    * :func:`require_config` - the configuration, or exit 78 naming the failure.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import rich_click as click
from lib_layered_config import Config, ConfigError
from pydantic import ValidationError

from soundtouch_watchdog.adapters.config.loader import validate_profile
from soundtouch_watchdog.adapters.config.overrides import apply_overrides, nest_overrides
from soundtouch_watchdog.adapters.config.text_fields import restore_written_text
from soundtouch_watchdog.domain.text import exception_text

from . import safe_console
from .exit_codes import ExitCode
from .refusal import error_line

if TYPE_CHECKING:
    from pydantic_core import ErrorDetails

    from soundtouch_watchdog.composition import AppServices

    from .context import CLIContext

#: The ``scrub_patterns`` the shipped ``defaultconfig.d/90-logging.toml`` sets, kept by the fallback
#: :func:`start_logging` starts when the ``[lib_log_rich]`` table is refused: lib_log_rich's own
#: defaults lack ``smtp_password``, and its scrubber matches field names exactly. A test compares
#: this with the shipped file. The values are regular expressions keyed by field name, not
#: credentials; bandit's B105 cannot tell the two apart, so that one rule is waived on this line.
_SHIPPED_SCRUB_PATTERNS = {"password": ".+", "secret": ".+", "token": ".+", "smtp_password": ".+"}  # nosec: B105

__all__ = [
    "LoggingUnavailableError",
    "check_logging",
    "describe_rejection",
    "load_config",
    "rejection_problems",
    "require_config",
    "start_logging",
]


class LoggingUnavailableError(Exception):
    """Logging cannot start at all: lib_log_rich's ``LOG_*`` environment refuses even the defaults.

    Attributes:
        refused: Why the ``[lib_log_rich]`` table was refused, in one line.
    """

    def __init__(self, refused: str) -> None:
        """Keep the reason as the message."""
        super().__init__(refused)
        self.refused = refused


#: Every way loading a configuration can fail: a broken or invalid file (ConfigError, which
#: lib_layered_config's own validation error subclasses, and which since 6.0.0 also covers a
#: TOML or ``.env`` file that is not UTF-8) and a file the running user cannot read (OSError).
#: Anything else the loader raises is a bug and propagates as one.
_LOAD_ERRORS = (ConfigError, OSError)


def _check_command_line(profile: str | None, set_overrides: tuple[str, ...]) -> None:
    """Refuse a malformed or conflicting ``--set`` or an invalid ``--profile`` name (exit 2)."""
    try:
        if profile is not None:
            validate_profile(profile)
        nest_overrides(set_overrides)
    except ValueError as exc:
        raise click.UsageError(exception_text(exc)) from exc


def load_config(
    services: AppServices, *, profile: str | None, env_file: str | None, set_overrides: tuple[str, ...]
) -> tuple[Config, str]:
    """Load the layered configuration, or say why it could not be loaded.

    Args:
        services: The composition's services; ``get_config`` is the only one used.
        profile: The profile to load, or ``None`` for none.
        env_file: An explicit ``.env`` file, or ``None`` to search for one.
        set_overrides: The ``--set`` values, applied only to a configuration that loaded.

    Returns:
        The configuration and ``""``, or an empty configuration and the reason it failed.

    Raises:
        click.UsageError: A ``--set`` value is malformed, two of them conflict, or the
            profile name is invalid; that is a command-line error (exit 2), not a configuration
            one, and it is raised whether or not the configuration would load.

    Example:
        >>> from soundtouch_watchdog.composition import build_testing
        >>> config, error = load_config(build_testing(), profile=None, env_file=None, set_overrides=("a.b=1",))
        >>> config.get("a"), error
        ({'b': 1}, '')
    """
    _check_command_line(profile, set_overrides)
    try:
        config = services.get_config(profile=profile, dotenv_path=env_file)
    except _LOAD_ERRORS as exc:
        return Config({}, {}), exception_text(exc)
    return restore_written_text(apply_overrides(config, set_overrides)), ""


def describe_rejection(exc: ValueError, *, section: str) -> str:
    """Say in one line why a configuration section was refused, naming each key and never a value.

    Args:
        exc: What the section's validation raised: a pydantic ``ValidationError``, or a plain
            ``ValueError`` from a library that checks a value itself.
        section: The section's name, prefixed to each key.

    Returns:
        ``<section>.<key>: <reason>`` for each problem, joined by ``"; "``.

    Examples:
        >>> describe_rejection(ValueError("Unknown log level: 'LOUD'"), section="lib_log_rich")
        "lib_log_rich: Unknown log level: 'LOUD'"
    """
    if not isinstance(exc, ValidationError):
        return f"{section}: {' '.join(exception_text(exc).split())}"
    return "; ".join(rejection_problems(exc, section=section))


def rejection_problems(exc: ValidationError, *, section: str) -> tuple[str, ...]:
    """Each reason a configuration section was refused, one per key, never naming a value.

    Args:
        exc: What the section's pydantic validation raised.
        section: The section's name, prefixed to each key.

    Returns:
        One ``<section>.<key>: <reason>`` line per problem, in pydantic's order.
    """
    return tuple(_problem(error, section=section) for error in exc.errors(include_input=False, include_url=False))


def _problem(error: ErrorDetails, *, section: str) -> str:
    key = ".".join(str(part) for part in (section, *error["loc"]))
    # A validator's own message, without pydantic's "Value error, " in front of it.
    raised = error.get("ctx", {}).get("error") if error["type"] == "value_error" else None
    return f"{key}: {raised if raised is not None else error['msg']}"


def start_logging(services: AppServices, config: Config, *, env_file: str | None) -> str:
    """Start logging from ``config``, or from the defaults when its ``[lib_log_rich]`` is refused.

    A refused table is recorded like a configuration that failed to load, so a command that reads
    the configuration exits 78 (``check --json`` in its envelope) while one that does not, such as
    ``config-deploy``, still runs and can log. The fallback is lib_log_rich's defaults plus the
    shipped ``scrub_patterns``, so the scrubbing does not rest on the reasoning that every command
    handling a secret reads the configuration first and stops before it logs anything. Every other
    table is kept, since logging masks the secrets the configuration holds.

    Args:
        services: The composition's services; ``init_logging`` is the only one used.
        config: The loaded configuration.
        env_file: The ``--env-file`` path, or None; logging reads its ``LOG_*`` lines from it.

    Returns:
        ``""``, or the reason the ``[lib_log_rich]`` table was refused, in one line.

    Raises:
        LoggingUnavailableError: Not even the defaults start: lib_log_rich's ``LOG_*`` environment
            variables override every table, so a bad one leaves no logging to run a command under.
    """
    try:
        services.init_logging(config, dotenv_path=env_file)
    except ValueError as exc:
        refused = describe_rejection(exc, section="lib_log_rich")
    else:
        return ""
    fallback = Config({**config.as_dict(), "lib_log_rich": {"scrub_patterns": dict(_SHIPPED_SCRUB_PATTERNS)}}, {})
    try:
        services.init_logging(fallback, dotenv_path=env_file)
    except ValueError:
        raise LoggingUnavailableError(refused) from None
    return refused


def check_logging(services: AppServices, config: Config) -> str:
    """Why ``config``'s ``[lib_log_rich]`` table would be refused, judged without restarting logging.

    For a configuration loaded after logging started (``config --profile``'s reload): it refuses
    what :func:`start_logging` refuses, in the same words, and the command keeps logging with the
    settings logging started with.

    Args:
        services: The composition's services; ``check_logging_config`` is the only one used.
        config: A loaded configuration.

    Returns:
        ``""``, or the reason the table is refused, in one line.
    """
    try:
        services.check_logging_config(config)
    except ValueError as exc:
        return describe_rejection(exc, section="lib_log_rich")
    return ""


def require_config(ctx: click.Context, cli_ctx: CLIContext) -> Config:
    """Return the loaded configuration, or end the command with exit 78 naming the failure.

    Args:
        ctx: The running command's click context.
        cli_ctx: The state the root group stored.

    Returns:
        The configuration the root group loaded.
    """
    if cli_ctx.config_error:
        safe_console.echo(error_line(cli_ctx.config_error), err=True)
        ctx.exit(ExitCode.CONFIG_ERROR)
    return cli_ctx.config
