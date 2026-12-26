"""The settings commands: see and change on this host what the status socket can change too."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

import lib_log_rich.runtime
import rich_click as click

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.application.settings_store import SettingsProblem
from soundtouch_watchdog.domain.changeable import CHANGEABLE, SettingType, ValueRefusedError
from soundtouch_watchdog.domain.errors import SettingsFromNewerVersionError, SettingsNotStoredError
from soundtouch_watchdog.domain.text import exception_text

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..refusal import refuse, refuse_crash
from ..state_file import CONFIG_REFUSALS, StateFileCheck
from ..typed_click import argument, option
from ..watchdog_settings import ERROR_KIND_CONFIG, SettingsChecks, settings_or_exit

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.application.change_settings import SettingsDesk, SettingState
    from soundtouch_watchdog.application.settings_store import StoredSettings
    from soundtouch_watchdog.domain.changeable import SettingValue

logger = logging.getLogger(__name__)

__all__ = ["cli_settings"]

_HOLDS = "holds from the next pass of serve"
_OWN_ZONE = "this host's own time zone"
#: Why nothing in the settings file holds, as the text and the envelope say it.
_PROBLEMS: Final = {
    SettingsProblem.DAMAGED: ("damaged", "the settings file is damaged: the configuration holds; a change replaces it"),
    SettingsProblem.NEWER: (
        "newer",
        "a newer version wrote the settings file: the configuration holds, no change is taken",
    ),
}


@click.group("settings", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_settings() -> None:
    """See and change settings without editing a configuration file.

    A change is kept beside the state file, wins over the configuration files until it is reset,
    and holds from the next pass of serve. The status socket changes the same settings.
    """


@cli_settings.command("list", context_settings=CLICK_CONTEXT_SETTINGS)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_settings_list(ctx: click.Context, as_json: bool) -> None:
    """List every setting that can be changed, with its value and where the value comes from.

    Run it as the user serve runs as.

    Exit codes: 0 listed, 2 the command failed, 75 the resolver could not answer for
    repair.speaker_service_url's name now (try again later), 78 configuration (including no state
    file, or one another user owns).
    """
    command = "settings list"

    def told(desk: SettingsDesk) -> tuple[StoredSettings, tuple[SettingState, ...], str]:
        stored = desk.store.read()
        return stored, desk.states(stored), desk.time_zone

    stored, states, zone = _with_desk(ctx, told, command=command, as_json=as_json)
    if as_json:
        problem = None if stored.problem is None else _PROBLEMS[stored.problem][0]
        data = {"problem": problem, "time_zone": zone or None, "settings": [_json(state) for state in states]}
        safe_console.echo(terminal_json({"ok": True, "command": command, "data": data, "skipped": []}))
    else:
        if stored.problem is not None:
            safe_console.echo(_PROBLEMS[stored.problem][1], err=True)
        safe_console.echo("\n".join(_line(state, zone) for state in states))
    ctx.exit(ExitCode.SUCCESS)


@cli_settings.command("set", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("setting_id", metavar="SETTING", type=click.Choice(list(CHANGEABLE)))
@argument("value", metavar="VALUE")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the line.")
@click.pass_context
def cli_settings_set(ctx: click.Context, setting_id: str, value: str, as_json: bool) -> None:
    """Change one setting; it wins over the configuration files until it is reset.

    SETTING is an id `settings list` prints. VALUE is always, on_error or never for a mail's
    level, a comma-separated list of finding kinds for muted_kinds (empty quotes for none), and
    HH:MM for a time of day. Run it as the user serve runs as.

    Exit codes: 0 changed, or it had that value already, 2 not changed (a value the setting does
    not accept, a full disk, another change being stored, or the command itself failed), 75 the
    resolver could not answer for repair.speaker_service_url's name now (try again later), 78
    configuration (including no state file, or one another user owns).
    """
    sent = _parts(value) if CHANGEABLE[setting_id].type is SettingType.FINDING_KINDS else value
    _change(ctx, setting_id, sent, command="settings set", as_json=as_json)


@cli_settings.command("reset", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("setting_id", metavar="SETTING", type=click.Choice(list(CHANGEABLE)))
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the line.")
@click.pass_context
def cli_settings_reset(ctx: click.Context, setting_id: str, as_json: bool) -> None:
    """Forget the change of one setting, so the configuration files decide it again.

    SETTING is an id `settings list` prints. Run it as the user serve runs as.

    Exit codes: 0 reset, or it was not changed, 2 not reset (a full disk, another change being
    stored, or the command itself failed), 75 the resolver could not answer for
    repair.speaker_service_url's name now (try again later), 78 configuration (including no state
    file, or one another user owns).
    """
    _change(ctx, setting_id, None, command="settings reset", as_json=as_json)


def _change(ctx: click.Context, setting_id: str, value: object, *, command: str, as_json: bool) -> None:
    def changed(desk: SettingsDesk) -> tuple[SettingState, str]:
        return desk.change(setting_id, value), desk.time_zone

    state, zone = _with_desk(ctx, changed, command=command, as_json=as_json)
    logger.info("%s: %s is %s now", command, setting_id, _shown(state.value))
    if as_json:
        data = {"holds_from": "next_pass", "time_zone": zone or None, "setting": _json(state)}
        safe_console.echo(terminal_json({"ok": True, "command": command, "data": data, "skipped": []}))
    else:
        safe_console.echo(f"{_line(state, zone)}\n{_HOLDS}")
    ctx.exit(ExitCode.SUCCESS)


def _with_desk[T](ctx: click.Context, run: Callable[[SettingsDesk], T], *, command: str, as_json: bool) -> T:
    """What ``run`` gives for this host's settings, or the refusal and its exit code."""
    cli_ctx = get_cli_context(ctx)
    checks = SettingsChecks(refused=(StateFileCheck(cli_ctx, command=command),))
    settings = settings_or_exit(ctx, cli_ctx, command=command, as_json=as_json, checks=checks)
    try:
        with lib_log_rich.runtime.bind(job_id=f"cli-{command.replace(' ', '-')}", extra={"command": command}):
            return run(cli_ctx.services.open_settings(settings))
    except ValueRefusedError as exc:
        kind, code, problem = "usage", CheckVerdict.UNKNOWN, f"VALUE {exception_text(exc)}"
    except (SettingsFromNewerVersionError, SettingsNotStoredError) as exc:
        kind, code, problem = "store", CheckVerdict.UNKNOWN, exception_text(exc)
    except CONFIG_REFUSALS as exc:
        kind, code, problem = ERROR_KIND_CONFIG, ExitCode.CONFIG_ERROR, exception_text(exc)
    except Exception as exc:
        refuse_crash(ctx, exc, command=command, as_json=as_json, show_traceback=cli_ctx.traceback)
    logger.error("%s refused", command, extra={"error": problem})
    refuse(ctx, problem, kind=kind, code=code, as_json=as_json, command=command)


def _parts(text: str) -> list[str]:
    return [part.strip() for part in text.split(",")] if text.strip() else []


def _json(state: SettingState) -> dict[str, Any]:
    return {
        "id": state.setting_id,
        "type": state.setting.type.value,
        "allowed": list(state.setting.allowed) or None,
        "value": state.value,
        "configured": state.configured,
        "default": state.default,
        "source": "changed" if state.changed else "configuration",
    }


def _line(state: SettingState, zone: str) -> str:
    line = f"{state.setting_id} = {_shown(state.value)}"
    if state.setting.type is SettingType.TIME_OF_DAY:
        line += f" ({zone or _OWN_ZONE})"
    return f"{line} (changed; the configuration says {_shown(state.configured)})" if state.changed else line


def _shown(value: SettingValue) -> str:
    return value if isinstance(value, str) else ",".join(value) or '""'
