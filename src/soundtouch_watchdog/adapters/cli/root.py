"""Root CLI command group and global option handling.

Defines the top-level Click command group that serves as the entry point for
all subcommands. Handles global flags like --traceback, --profile, and --set.

Contents:
    * :func:`cli` - Root command group with global options.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

import rich_click as click
from lib_layered_config import Config

from soundtouch_watchdog import __init__conf__

from . import safe_console
from .config_load import LoggingUnavailableError, load_config, start_logging
from .constants import CLICK_CONTEXT_SETTINGS
from .context import CLIContext, StartupFailure, apply_traceback_preferences, get_cli_context, store_cli_context
from .env_file import EnvFilePath
from .exit_codes import ExitCode
from .refusal import error_line
from .typed_click import get_current_context, option, version_option
from .watchdog_settings import refuse_startup_failure

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.composition import AppServices

#: The envelope kinds of the failures the root hands to the subcommand (a ``--json`` one reports them).
_KIND_USAGE = "usage"
_KIND_CONFIG = "config"
#: click's own exit code for a usage error.
_USAGE_EXIT = 2


@click.group(
    help=__init__conf__.title,
    context_settings=CLICK_CONTEXT_SETTINGS,
    invoke_without_command=True,
)
@version_option(
    version=__init__conf__.version,
    prog_name=__init__conf__.shell_command,
    message=f"{__init__conf__.shell_command} version {__init__conf__.version}",
)
@option(
    "--traceback/--no-traceback",
    is_flag=True,
    default=False,
    help="Show full Python traceback on errors",
)
@option(
    "--profile",
    type=str,
    default=None,
    help="Load configuration from a named profile (e.g., 'production', 'test')",
)
@option(
    "--set",
    "set_overrides",
    multiple=True,
    default=(),
    metavar="SECTION.KEY=VALUE",
    help="Override a configuration setting (repeatable).",
)
@option(
    "--env-file",
    "env_file",
    type=EnvFilePath(),
    default=None,
    help="Explicit .env file path (skips upward directory search); a regular file, not a FIFO or device.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    traceback: bool,
    profile: str | None,
    set_overrides: tuple[str, ...],
    env_file: str | None,
) -> None:
    """Root command storing global flags and syncing shared traceback state.

    Loads configuration once with the profile, applies any ``--set`` overrides,
    and stores it in the Click context for all subcommands to access. A load
    failure is stored rather than raised, so a command that does not read the
    configuration still runs. Mirrors
    the traceback flag into ``lib_cli_exit_tools.config`` so downstream helpers
    observe the preference.

    Example:
        >>> from click.testing import CliRunner
        >>> runner = CliRunner()
        >>> result = runner.invoke(cli, ["info"])
        >>> result.exit_code
        0
        >>> "Info for soundtouch_watchdog" in result.output
        True
    """
    # ctx.obj is always the services factory (production or test). click types it as Any, which
    # callable() would narrow to a callable returning object; declared first, it keeps its type.
    factory: Callable[[], AppServices] | None = ctx.obj
    if not callable(factory):
        raise RuntimeError("Services factory not provided. This is a bug.")
    services = factory()
    # A load failure is recorded, not reported: see config_load for who reports it and why. A
    # failure that would end the root (a malformed --set, logging that cannot start) is handed to
    # the subcommand too, which refuses it before its body runs (_refusing_root_failures): its
    # --help, parsed after this, still answers, and its --json, if it has one, is known by then.
    deferred = ctx.invoked_subcommand is not None
    config, config_error, startup = _loaded(
        services, profile=profile, env_file=env_file, set_overrides=set_overrides, deferred=deferred
    )
    try:
        # A refused [lib_log_rich] table is a configuration failure too, recorded the same way.
        logging_error = start_logging(services, config, env_file=env_file)
    except LoggingUnavailableError as exc:
        if not deferred:
            safe_console.echo(error_line(exc.refused), err=True)
            ctx.exit(ExitCode.CONFIG_ERROR)
        startup = startup or StartupFailure(message=exc.refused, code=ExitCode.CONFIG_ERROR, kind=_KIND_CONFIG)
        logging_error = ""
    if logging_error:
        # Said here, once, for every command: one that never reads the configuration (info,
        # config-deploy) would otherwise run on the fallback without a word about it.
        warning = f"Warning: logging runs on its defaults: {logging_error}"
        safe_console.echo(safe_console.strip_control_characters(warning), err=True)
    config_error = config_error or logging_error
    state = CLIContext(
        traceback=traceback,
        config=config,
        services=services,
        profile=profile,
        set_overrides=set_overrides,
        env_file=env_file,
        config_error=config_error,
        startup_failure=startup,
    )
    store_cli_context(ctx, state)
    apply_traceback_preferences(traceback)

    if ctx.invoked_subcommand is None:
        safe_console.echo_own_styling(ctx.get_help(), color=ctx.color)


def _refusing_root_failures(command: click.Command) -> click.Command:
    """``command``, refusing what the root failed on (with its code) before its own body runs.

    Applied to every command as it is registered, so none can run on a configuration that
    ignored its ``--set``. ``--help`` is eager and answers during option parsing, before this
    runs, so help works for every command whatever the root met. A command with ``--json``
    gets its refusal as the envelope when ``--json`` was given. A group is judged by its commands:
    each of them is wrapped, and is named as it was typed after the program's name.
    """
    if isinstance(command, click.Group):
        for grouped in command.commands.values():
            _refusing_root_failures(grouped)
        return command
    body = command.callback
    if body is None:
        return command
    json_flag = next((param.name for param in command.params if "--json" in param.opts), None)

    @functools.wraps(body)
    def refusing_first(*args: object, **kwargs: object) -> object:
        ctx = get_current_context()
        as_json = json_flag is not None and bool(ctx.params.get(json_flag))
        name = _typed_name(ctx)
        refuse_startup_failure(ctx, get_cli_context(ctx), command=name, as_json=as_json)
        return body(*args, **kwargs)

    command.callback = refusing_first
    return command


def _typed_name(ctx: click.Context) -> str:
    # "check", or "wifi report" for a command of a group: every name below the program's own.
    names: list[str] = []
    while ctx.parent is not None:
        names.append(ctx.info_name or "")
        ctx = ctx.parent
    return " ".join(reversed(names))


def _loaded(
    services: AppServices,
    *,
    profile: str | None,
    env_file: str | None,
    set_overrides: tuple[str, ...],
    deferred: bool,
) -> tuple[Config, str, StartupFailure | None]:
    """The configuration and why it could not load, or the malformed ``--set`` for the subcommand to report.

    Raises:
        click.UsageError: A malformed ``--set`` with no subcommand to report it (``deferred`` off).
    """
    try:
        config, config_error = load_config(services, profile=profile, env_file=env_file, set_overrides=set_overrides)
    except click.UsageError as exc:
        if not deferred:
            raise
        return Config({}, {}), "", StartupFailure(message=exc.format_message(), code=_USAGE_EXIT, kind=_KIND_USAGE)
    return config, config_error, None


# Deferred import required to break a circular dependency: this module defines
# the ``cli`` group, commands register themselves onto it, and those command
# modules import from package ancestors. This is the standard Click pattern.
def _register_commands() -> None:
    from .commands import (  # noqa: PLC0415 - deferred: breaks the root<->commands circular import (see above)
        cli_accept,
        cli_check,
        cli_config,
        cli_config_deploy,
        cli_config_generate_examples,
        cli_fail,
        cli_info,
        cli_install_service,
        cli_mail_preview,
        cli_release_speaker,
        cli_repair,
        cli_repair_reset,
        cli_self_check,
        cli_send_email,
        cli_send_notification,
        cli_serve,
        cli_settings,
        cli_test_alert,
        cli_wifi,
    )

    for cmd in (
        cli_info,
        cli_fail,
        cli_config,
        cli_config_deploy,
        cli_config_generate_examples,
        cli_check,
        cli_serve,
        cli_accept,
        cli_test_alert,
        cli_mail_preview,
        cli_self_check,
        cli_repair,
        cli_repair_reset,
        cli_release_speaker,
        cli_wifi,
        cli_settings,
        cli_install_service,
        cli_send_email,
        cli_send_notification,
    ):
        cli.add_command(_refusing_root_failures(cmd))


_register_commands()


__all__ = ["cli"]
