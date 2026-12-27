"""The language ``serve`` writes in now, for the commands that send or show a message themselves."""

from __future__ import annotations

from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.config.stored_settings import with_changes

from . import safe_console

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.domain.spoken import Language

    from .context import CLIContext

__all__ = ["language_now"]


def language_now(cli_ctx: CLIContext, settings: WatchdogSettings) -> Language:
    """The configured language, or the one it was changed to at run time.

    Another user may not read the changes, which lie beside the state file. The command must work
    all the same, so the configured language holds then and one line on stderr says so.

    Args:
        cli_ctx: The command's context, whose services open the changes.
        settings: The settings the files give.
    """
    configured = settings.messages.language
    try:
        changes = cli_ctx.services.open_settings(settings).store.read().values
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
        said = (
            f"Warning: the settings changed at run time could not be read ({why}); the language is the "
            f"configured one, {configured.value}. Run the command as the user serve runs as to use a changed one."
        )
        safe_console.echo(safe_console.strip_control_characters(said), err=True)
        return configured
    return with_changes(settings, changes).messages.language
