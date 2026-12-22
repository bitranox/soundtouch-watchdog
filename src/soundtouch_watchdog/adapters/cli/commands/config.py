"""Configuration display and deployment CLI commands.

Provides commands to inspect, deploy, and generate example configuration.

Contents:
    * :func:`cli_config` - Display merged configuration.
    * :func:`cli_config_deploy` - Deploy configuration to target locations.
    * :func:`cli_config_generate_examples` - Generate example configuration files.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NoReturn, cast

import lib_log_rich.runtime
import rich_click as click
from lib_layered_config import (
    Config,
    DeployMode,
    DeployModeError,
    DeployPermissionsError,
    ModeKind,
    generate_examples,
)

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.config.loader import validate_profile
from soundtouch_watchdog.adapters.config.overrides import nest_overrides
from soundtouch_watchdog.domain.enums import DeployTarget, OutputFormat
from soundtouch_watchdog.domain.text import exception_text

from .. import safe_console
from ..config_load import check_logging, load_config, require_config
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import CLIContext, get_cli_context
from ..exit_codes import ExitCode
from ..refusal import error_line, refuse
from ..typed_click import option

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)


@click.command("config", context_settings=CLICK_CONTEXT_SETTINGS)
@option(
    "--format",
    "output_format",
    type=click.Choice([f.value for f in OutputFormat], case_sensitive=False),
    default=OutputFormat.HUMAN.value,
    help="Output format (human-readable or JSON)",
)
@option(
    "--section",
    type=str,
    default=None,
    help="Show only a specific configuration section (e.g., 'lib_log_rich')",
)
@option(
    "--profile",
    type=str,
    default=None,
    help="Override profile from root command (e.g., 'production', 'test')",
)
@click.pass_context
def cli_config(ctx: click.Context, output_format: str, section: str | None, profile: str | None) -> None:
    """Display the current merged configuration from all sources.

    Shows configuration loaded from defaults, application/user config files,
    .env files, and environment variables.

    Precedence: defaults -> app -> host -> user -> dotenv -> env

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from unittest.mock import MagicMock
        >>> runner = CliRunner()
        >>> # Real invocation tested in test_cli_config.py
    """
    cli_ctx = get_cli_context(ctx)
    effective_config, effective_profile = _resolve_config(ctx, cli_ctx, profile)
    fmt = OutputFormat(output_format.lower())

    extra = {"command": "config", "format": fmt.value, "profile": effective_profile}
    with lib_log_rich.runtime.bind(job_id="cli-config", extra=extra):
        logger.info(
            "Displaying configuration",
            extra={"format": fmt.value, "section": section, "profile": effective_profile},
        )
        safe_console.echo()
        try:
            cli_ctx.services.display_config(
                effective_config, output_format=fmt, section=section, profile=effective_profile
            )
        except ValueError as exc:
            safe_console.echo(f"\nError: {exception_text(exc)}", err=True)
            ctx.exit(ExitCode.INVALID_ARGUMENT)


def _get_effective_profile(cli_ctx: CLIContext, profile_override: str | None) -> str | None:
    """Get effective profile: override takes precedence over context."""
    return profile_override if profile_override else cli_ctx.profile


def _resolve_config(ctx: click.Context, cli_ctx: CLIContext, profile: str | None) -> tuple[Config, str | None]:
    """Resolve configuration from context or reload with profile override.

    When a subcommand-level profile override is specified, reloads config
    with that profile, the root's ``--env-file`` and any root-level ``--set``
    overrides stored in the CLI context.

    Args:
        ctx: The running command's click context, exited with 78 when loading failed.
        cli_ctx: CLI context containing stored config and services.
        profile: Optional profile override.

    Returns:
        Tuple of (config, effective_profile).
    """
    effective_profile = _get_effective_profile(cli_ctx, profile)
    if not profile:
        return require_config(ctx, cli_ctx), effective_profile
    config, error = load_config(
        cli_ctx.services, profile=profile, env_file=cli_ctx.env_file, set_overrides=cli_ctx.set_overrides
    )
    # The root started logging from the configuration without this profile, so the profile's
    # own [lib_log_rich] table is judged here, as plain config judges the root's.
    error = error or check_logging(cli_ctx.services, config)
    if error:
        safe_console.echo(f"Error: {error}", err=True)
        ctx.exit(ExitCode.CONFIG_ERROR)
    return config, effective_profile


def _parse_deploy_mode(value: str | None, *, kind: ModeKind) -> int | None:
    """Parse an octal mode string (``750`` or ``0o750``) and refuse an unsafe one.

    lib_layered_config's :class:`DeployMode` holds the one rule for a textual mode and for
    what is safe on configuration that can hold secrets, so this option and the library's
    own check can never disagree.

    Args:
        value: Octal mode string from the CLI, or None when the option was not given.
        kind: Whether the value is ``--dir-mode`` (a directory) or ``--file-mode`` (a file).

    Returns:
        The permission mode, or None if value was None.

    Raises:
        click.BadParameter: The value is not a plain octal literal, lies outside 0..0o7777,
            or is unsafe for configuration that can hold secrets.
    """
    if value is None:
        return None
    try:
        return DeployMode.from_text(value, kind).value
    except DeployModeError as exc:
        raise click.BadParameter(exception_text(exc)) from exc


def _parse_dir_mode(_ctx: click.Context, _param: click.Parameter, value: str | None) -> int | None:
    """The ``--dir-mode`` callback; see :func:`_parse_deploy_mode`."""
    return _parse_deploy_mode(value, kind=ModeKind.DIRECTORY)


def _parse_file_mode(_ctx: click.Context, _param: click.Parameter, value: str | None) -> int | None:
    """The ``--file-mode`` callback; see :func:`_parse_deploy_mode`."""
    return _parse_deploy_mode(value, kind=ModeKind.FILE)


def _check_profile_name(_ctx: click.Context, _param: click.Parameter, value: str | None) -> str | None:
    """The ``config-deploy --profile`` callback: an invalid name is a usage error (exit 2).

    The root's ``--profile`` and ``config --profile`` are checked when the configuration is
    loaded; this one only names the deploy directory, so without the check the name failed
    inside the deploy as "Failed to deploy configuration" (exit 1).

    Raises:
        click.BadParameter: The name is empty, too long or holds a path separator or a
            character outside the allowed set.
    """
    if value is None:
        return None
    try:
        validate_profile(value)
    except ValueError as exc:
        raise click.BadParameter(exception_text(exc)) from exc
    return value


@click.command("config-deploy", context_settings=CLICK_CONTEXT_SETTINGS)
@option(
    "--target",
    "targets",
    type=click.Choice([t.value for t in DeployTarget], case_sensitive=False),
    multiple=True,
    required=True,
    help="Target configuration layer(s) to deploy to (can specify multiple)",
)
@option(
    "--force",
    is_flag=True,
    default=False,
    help="Replace existing configuration files whose content differs (the old file is kept as <name>.bak)",
)
@option(
    "--profile",
    type=str,
    default=None,
    callback=_check_profile_name,
    help="Override profile from root command (e.g., 'production', 'test')",
)
@option(
    "--permissions/--no-permissions",
    "set_permissions",
    default=None,
    help=(
        "Set Unix permissions (the configured modes, else 755/644 for app/host, 700/600 for user). "
        "Default: the configured enabled (on when unset)."
    ),
)
@option(
    "--dir-mode",
    type=str,
    default=None,
    callback=_parse_dir_mode,
    help="Override directory mode (octal, e.g., 750 or 0o750)",
)
@option(
    "--file-mode",
    type=str,
    default=None,
    callback=_parse_file_mode,
    help="Override file mode (octal, e.g., 640 or 0o640)",
)
@click.pass_context
def cli_config_deploy(
    ctx: click.Context,
    *,
    targets: tuple[str, ...],
    force: bool,
    profile: str | None,
    set_permissions: bool | None,
    dir_mode: int | None,
    file_mode: int | None,
) -> None:
    """Deploy default configuration to system or user directories.

    Creates configuration files in platform-specific locations:

    - app:  System-wide application config (requires privileges)
    - host: System-wide host config (requires privileges)
    - user: User-specific config (~/.config on Linux)

    Every target gets config.toml plus config.d/40-layered-config.toml,
    config.d/50-mail.toml, config.d/60-watchdog-site.toml through
    config.d/67-watchdog-service-manager.toml (one file per group of [watchdog] settings) and
    config.d/90-logging.toml (host: hosts/<hostname>.toml plus hosts/<hostname>.d/).
    An old config.d/60-watchdog.toml an earlier release wrote is removed while it is
    unchanged; one that was edited stays and is named in a warning.

    By default, existing files are not overwritten. With --force, a file whose
    content differs is replaced and the old one is kept as <name>.bak (numbered,
    <name>.bak.1 and so on, when a backup already exists); a file whose content is
    unchanged is left as it is, mode included.

    Permission options:
    - --permissions/--no-permissions: Enable/disable permission setting
    - --dir-mode: Override directory mode (octal, e.g., 750)
    - --file-mode: Override file mode (octal, e.g., 640)

    Without them, lib_layered_config decides the modes from
    [lib_layered_config.default_permissions] in the configuration files this
    deploy does not target (with or without --force) and the environment,
    with any --set of that section laid over them; never from .env.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> runner = CliRunner()
        >>> # Real invocation tested in test_cli_config.py
    """
    if set_permissions is False and (dir_mode is not None or file_mode is not None):
        raise click.UsageError(
            "--no-permissions cannot be combined with --dir-mode or --file-mode: "
            "a mode cannot be applied while permission setting is off"
        )
    cli_ctx = get_cli_context(ctx)
    effective_profile = _get_effective_profile(cli_ctx, profile)
    deploy_targets = tuple(DeployTarget(t.lower()) for t in targets)
    target_values = tuple(t.value for t in deploy_targets)

    extra = {"command": "config-deploy", "targets": target_values, "force": force, "profile": effective_profile}
    with lib_log_rich.runtime.bind(job_id="cli-config-deploy", extra=extra):
        options = _DeployOptions(
            targets=deploy_targets,
            force=force,
            profile=effective_profile,
            set_permissions=set_permissions,
            dir_mode=dir_mode,
            file_mode=file_mode,
        )
        _execute_deploy(cli_ctx, ctx=ctx, options=options)


@dataclass(frozen=True, slots=True, kw_only=True)
class _DeployOptions:
    """What the ``config-deploy`` command line asks the deploy for.

    Attributes:
        targets: Deployment target layers.
        force: Whether to overwrite existing files.
        profile: Optional profile name.
        set_permissions: ``--permissions`` (True), ``--no-permissions`` (False), or neither
            (None: the configured ``enabled`` decides).
        dir_mode: Directory mode for every target; None leaves it to the configured setting.
        file_mode: File mode for every target; None leaves it to the configured setting.
    """

    targets: tuple[DeployTarget, ...]
    force: bool
    profile: str | None
    set_permissions: bool | None
    dir_mode: int | None
    file_mode: int | None


def _execute_deploy(cli_ctx: CLIContext, *, ctx: click.Context, options: _DeployOptions) -> None:
    """Execute configuration deployment with error handling.

    The command decides no permission itself: what the command line said goes to
    lib_layered_config's ``deploy_config`` unchanged, and the library reads the configured
    settings without ``.env`` and without the files this deploy would write, so neither can
    block or change a deploy, and ``--force`` replaces a destination that does not load. A file
    of another layer that does not load is refused by the library (78), like a bad value in it.

    Args:
        cli_ctx: CLI context containing services; only its ``--set`` strings are read.
        ctx: Click context, used to exit with the right code on failure.
        options: What the command line asks the deploy for.

    Raises:
        click.UsageError: A ``--set`` is malformed (exit 2).
        click.exceptions.Exit: On a refused permission setting (78), a permission error or
            any other failure, raised through ``ctx.exit`` so ``main()`` returns the code
            instead of printing a bare ``SystemExit``.
    """
    overrides = _permission_overrides(cli_ctx, ctx=ctx)
    try:
        deployed_paths = cli_ctx.services.deploy_configuration(
            targets=options.targets,
            force=options.force,
            profile=options.profile,
            set_permissions=options.set_permissions,
            dir_mode=options.dir_mode,
            file_mode=options.file_mode,
            permission_overrides=overrides,
        )
        # Logged after the call, so the line reports what happened rather than an attempt.
        logger.info(
            "Deployed configuration",
            extra={
                "targets": tuple(t.value for t in options.targets),
                "force": options.force,
                "profile": options.profile,
            },
        )
        _report_deployment_result(deployed_paths, options.profile, options.set_permissions, force=options.force)
    except DeployPermissionsError as exc:
        # A ValueError subclass, so it comes before the generic branch below: a refused setting
        # is a configuration error (78), not a failed deploy (1).
        _refuse_permission_settings(ctx, exc)
    except PermissionError as exc:
        logger.error("Permission denied when deploying configuration", extra={"error": exception_text(exc)})
        safe_console.echo(f"\nError: Permission denied. {exception_text(exc)}", err=True)
        safe_console.echo("Hint: System-wide deployment (--target app/host) may require sudo.", err=True)
        ctx.exit(ExitCode.PERMISSION_DENIED)
    except (OSError, ValueError) as exc:
        # OSError: deploy_configuration and lib_layered_config's deploy_config write files and
        # create directories (FileNotFoundError for a missing bundled source, FileExistsError or
        # NotADirectoryError for a destination that collides with an existing file, ELOOP for a
        # self-referential config symlink, or a plain OSError for a full disk).
        # ValueError: an invalid --profile name, caught either by our own validate_profile or by
        # lib_layered_config's own DefaultPathResolver. Anything else (click's own Exit, a
        # programming error such as NotImplementedError) propagates unrelabelled.
        logger.error(
            "Failed to deploy configuration", extra={"error": exception_text(exc), "error_type": type(exc).__name__}
        )
        safe_console.echo(f"\nError: Failed to deploy configuration: {exception_text(exc)}", err=True)
        ctx.exit(ExitCode.GENERAL_ERROR)


_LAYERED_CONFIG_SECTION: Final[str] = "lib_layered_config"
_PERMISSIONS_KEY: Final[str] = "default_permissions"

#: How to deploy when the configured permission settings cannot be used. Both modes come
#: first: --no-permissions leaves every mode to the umask, which can make a user file that
#: holds the SMTP password readable by other accounts.
_DEPLOY_ANYWAY_HINT: Final[str] = (
    "Hint: to deploy anyway, pass both --dir-mode and --file-mode (the built-in modes are 700 and 600 "
    "for user, 755 and 644 for app and host); --no-permissions also deploys, but leaves every mode to "
    "the umask, which can make a user file that holds secrets readable by other accounts."
)


def _permission_overrides(cli_ctx: CLIContext, *, ctx: click.Context) -> Mapping[str, object] | None:
    """Return the ``--set lib_layered_config.default_permissions...`` values, keyed by setting name.

    Read from the same nested ``--set`` tree the ``config`` command lays over its output, so
    both commands see one value for one key (the last ``--set`` of a key wins in both), and a
    key such as ``default_permissions_x`` is never taken for the section. A deeper key
    (``...user_file.x=1``) arrives as a table value, which the library refuses by name.

    The strings are parsed here rather than taken from the loaded configuration: a
    configuration that failed to load stops the root group before it parses them, and
    ``config-deploy`` is how such a configuration gets replaced.

    Args:
        cli_ctx: The state the root group stored; only its ``--set`` strings are read.
        ctx: Click context, used to exit 78.

    Returns:
        The section's overrides, or None when no ``--set`` names the section.

    Raises:
        click.UsageError: A ``--set`` is malformed, or two of them conflict (exit 2), as the
            root group reports them when the configuration loads.
        click.exceptions.Exit: The section itself is set to a value that is not a table
            (``--set lib_layered_config.default_permissions=5`` or ``=null``); one stderr
            line names it, exit 78, nothing is deployed.
    """
    try:
        tree, _ = nest_overrides(cli_ctx.set_overrides)
    except ValueError as exc:
        raise click.UsageError(exception_text(exc)) from exc
    section = tree.get(_LAYERED_CONFIG_SECTION, {})
    if _PERMISSIONS_KEY not in section:
        return None
    value = section[_PERMISSIONS_KEY]
    if isinstance(value, Mapping):
        return cast("Mapping[str, object]", value)
    refuse(
        ctx,
        f"{_LAYERED_CONFIG_SECTION}.{_PERMISSIONS_KEY}: must be a table, got {type(value).__name__} (source: override)",
        kind="config",
        code=ExitCode.CONFIG_ERROR,
        as_json=False,
        command="config-deploy",
    )


def _refuse_permission_settings(ctx: click.Context, exc: DeployPermissionsError) -> NoReturn:
    """Report lib_layered_config's refusal of the permission settings and exit 78.

    One ``Error:`` line per problem; a problem can quote a setting's name or value the
    command line or a configuration file typed, so each goes out through
    :func:`~soundtouch_watchdog.adapters.cli.refusal.error_line`. The library's own hint
    names its Python parameters, so the CLI spelling replaces it. It is shown only when the
    library offers one: it does for a configured setting (both modes on the command line
    then deploy anyway), not for a refused ``--set``, which no mode option gets past.

    Args:
        ctx: Click context, used to exit 78.
        exc: The library's refusal.

    Raises:
        click.exceptions.Exit: Always, with exit code 78.
    """
    problems = [str(problem) for problem in exc.problems]
    logger.error("Refused permission settings", extra={"problems": problems})
    for problem in problems:
        safe_console.echo(error_line(problem), err=True)
    if exc.hint is not None:
        safe_console.echo(_DEPLOY_ANYWAY_HINT, err=True)
    ctx.exit(ExitCode.CONFIG_ERROR)


def _report_deployment_result(
    deployed_paths: list[Path], profile: str | None, set_permissions: bool | None, *, force: bool
) -> None:
    """Report deployment results to the user.

    Args:
        deployed_paths: List of paths where configs were deployed.
        profile: Optional profile name for display.
        set_permissions: What the command line said: False for ``--no-permissions``. None
            means the configured ``enabled`` decided, which this command does not read, so
            the report claims nothing about it.
        force: Whether ``--force`` was given. With it, an empty result means every target
            file already holds the bundled content, so suggesting ``--force`` would be wrong.
    """
    if deployed_paths:
        profile_msg = f" (profile: {profile})" if profile else ""
        perm_msg = " (permissions not set)" if set_permissions is False else ""
        safe_console.echo(f"\nConfiguration deployed successfully{profile_msg}{perm_msg}:")
        for path in deployed_paths:
            # ASCII marker on purpose: the files are already written, so the line must reach any
            # console, whatever encoding it was given (PYTHONIOENCODING), never fail with exit 1.
            safe_console.echo(f"  + {path}")
    elif force:
        safe_console.echo("\nNo files were written: every target file is already identical to the bundled one.")
    else:
        safe_console.echo("\nNo files were created (all target files already exist).")
        safe_console.echo("Use --force to overwrite existing configuration files.")


@click.command("config-generate-examples", context_settings=CLICK_CONTEXT_SETTINGS)
@option("--destination", type=click.Path(file_okay=False), required=True, help="Directory to write example files")
@option("--force", is_flag=True, default=False, help="Overwrite existing files")
@click.pass_context
def cli_config_generate_examples(ctx: click.Context, destination: str, force: bool) -> None:
    """Generate example configuration files in a target directory.

    Creates example TOML configuration files showing all available options
    with their default values and documentation comments. Useful for learning
    the configuration structure, creating initial configuration files, or
    documenting available settings.

    By default, existing files are not overwritten. Use --force to overwrite.

    \f
    Example:
        >>> from click.testing import CliRunner
        >>> runner = CliRunner()
        >>> # Real invocation tested in test_cli_config.py
    """
    extra = {"command": "config-generate-examples", "destination": destination, "force": force}
    with lib_log_rich.runtime.bind(job_id="cli-config-generate-examples", extra=extra):
        logger.info("Generating example configuration files", extra={"destination": destination, "force": force})
        try:
            paths = generate_examples(
                destination=destination,
                slug=__init__conf__.LAYEREDCONF_SLUG,
                vendor=__init__conf__.LAYEREDCONF_VENDOR,
                app=__init__conf__.LAYEREDCONF_APP,
                force=force,
            )
            if paths:
                safe_console.echo(f"\nGenerated {len(paths)} example file(s):")
                for p in paths:
                    safe_console.echo(f"  {p}")
            else:
                safe_console.echo("\nNo files generated (all already exist). Use --force to overwrite.")
        except (OSError, ValueError) as exc:
            # OSError: generate_examples creates directories and writes example files under
            # `destination`; that can raise PermissionError, FileNotFoundError (an unwritable
            # parent), or a plain OSError (a full disk).
            # ValueError: lib_layered_config 8.0.0 refuses a destination it cannot create (its
            # nearest existing ancestor is a file), or an example path that is a link or not a
            # regular file, with GenerateDestinationError, a ValueError; 7.7.0 raised
            # NotADirectoryError there. Both reach the same message and exit code.
            logger.error("Failed to generate examples", extra={"error": exception_text(exc)})
            safe_console.echo(f"\nError: {exception_text(exc)}", err=True)
            ctx.exit(ExitCode.GENERAL_ERROR)


__all__ = ["cli_config", "cli_config_deploy", "cli_config_generate_examples"]
