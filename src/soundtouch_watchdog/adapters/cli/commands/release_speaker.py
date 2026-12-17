"""The release-speaker command: release the hold a POWER press that did not clear it keeps on one speaker."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.application.release_speaker import ReleaseRequest
from soundtouch_watchdog.domain.digest import shown_at

from ...signals import SignalStop, stopped_by_signals
from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..json_records import held_speaker_json
from ..state_file import StateFileCheck, refuse_state, say_waiting
from ..typed_click import argument, option
from ..watchdog_settings import settings_or_exit

if TYPE_CHECKING:
    from datetime import tzinfo

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.application.release_speaker import ReleaseOutcome
    from soundtouch_watchdog.domain.account_repair import WedgeEntry

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_release_speaker"]

_COMMAND = "release-speaker"
#: Who ran it, as the output names them: a name anyone can set, never a proof.
_WHO_NOTE = "named by SUDO_USER, else the login, else the user id: not proof of identity"
#: A device id as the speakers report it: letters and digits only, so the id the output echoes
#: back carries nothing a terminal or a log reader would act on.
_DEVICE_ID = re.compile(r"[0-9A-Za-z]{1,64}")


def _device_id(_ctx: click.Context, _param: click.Parameter, value: str) -> str:
    if not _DEVICE_ID.fullmatch(value):
        raise click.BadParameter("a device id is 1 to 64 letters and digits, as self-check lists it")
    return value


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@argument("device_id", callback=_device_id)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_release_speaker(ctx: click.Context, device_id: str, as_json: bool) -> None:
    """Release a speaker a POWER press did not clear, so the wedge repair may press it again.

    A press that did not clear its speaker holds it: the watchdog never presses it again, since
    POWER is a toggle. Restart the speaker first (pull its power plug, then plug it back in),
    then name it here by the device id self-check lists under "repair held". Only that speaker
    is released; its press's record stays, so it is not pressed again before that press's
    window ends. It waits for another process to let go of the state lock, and uses the state
    file serve created: run it as the user serve runs as. Who ran it (SUDO_USER, else the login
    name, else the numeric user id; a name, not proof of identity) and when go into its log line
    and its output.

    Exit codes: 0 released, 1 that speaker is not held (the output lists the held ones), 2 could
    not tell (the state file is corrupt, the state lock stayed held, a stop, a malformed device
    id, or the command itself failed), 70 the run under the state lock ran past the pass deadline
    (no --json envelope is printed then), 78 configuration (including no state file, a state file
    another user owns, and a state directory this user may not reach).
    """
    cli_ctx = get_cli_context(ctx)
    state = StateFileCheck(cli_ctx, command=_COMMAND)
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=(state,))
    store = state.opened()
    try:
        outcome = _run(cli_ctx, settings, store=store, device_id=device_id)
    except Exit:
        raise
    except Exception as exc:
        refuse_state(
            ctx,
            exc,
            command=_COMMAND,
            unchanged="nothing was changed",
            as_json=as_json,
            show_traceback=cli_ctx.traceback,
            log=logger,
        )
    if as_json:
        safe_console.echo(terminal_json(_envelope(outcome)))
    else:
        safe_console.echo(_text(outcome, tz=settings.alerts.zone()))
    ctx.exit(ExitCode.SUCCESS if outcome.released is not None else CheckVerdict.FINDINGS)


def _run(cli_ctx: CLIContext, settings: WatchdogSettings, *, store: StateStore, device_id: str) -> ReleaseOutcome:
    with (
        lib_log_rich.runtime.bind(job_id="cli-release-speaker", extra={"command": _COMMAND}),
        SignalStop() as stop,
        stopped_by_signals(stop),
    ):
        request = ReleaseRequest(
            device_id=device_id,
            by=cli_ctx.services.who_runs(),
            clock=cli_ctx.services.now,
            on_wait=say_waiting,
            stopping=stop.is_set,
        )
        outcome = cli_ctx.services.run_release_speaker(settings, store=store, request=request)
        logger.info(
            "release-speaker by %s: %s %s",
            outcome.by,
            "released" if outcome.released is not None else "not held:",
            outcome.device_id,
            extra={
                "released_by": outcome.by,
                "released_at": outcome.at,
                "device_id": outcome.device_id,
                "released": outcome.released is not None,
                "held": [entry.device_id for entry in outcome.held],
                "saved": outcome.saved,
            },
        )
    return outcome


def _text(outcome: ReleaseOutcome, *, tz: tzinfo | None) -> str:
    lines = [f"state file: {outcome.state_path}"]
    released = outcome.released
    if released is not None:
        lines.append(f"released: {_held(released, tz=tz)}; it may be pressed again once that press's window ends")
    else:
        held = "; ".join(_held(entry, tz=tz) for entry in outcome.held) or "none"
        lines.append(f"not held: {outcome.device_id} is not held by a POWER press; held now: {held}")
    lines.append(f"released by {outcome.by} at {shown_at(outcome.at, tz)} ({_WHO_NOTE})")
    # Per line: the stripper takes the line breaks too.
    return "\n".join(safe_console.strip_control_characters(line) for line in lines)


def _held(entry: WedgeEntry, *, tz: tzinfo | None) -> str:
    record = entry.record
    pressed = shown_at(record.at, tz)
    return f"{record.name} ({entry.device_id}), held since its POWER press at {pressed} ended {record.result.value}"


def _envelope(outcome: ReleaseOutcome) -> dict[str, Any]:
    released = outcome.released
    data: dict[str, Any] = {
        "state_file": str(outcome.state_path),
        "device_id": outcome.device_id,
        "released": None if released is None else held_speaker_json(released),
        "held": [held_speaker_json(entry) for entry in outcome.held],
        "released_by": outcome.by,
        "released_at": outcome.at,
        "saved": outcome.saved,
    }
    return {"ok": released is not None, "command": _COMMAND, "data": data, "skipped": []}
