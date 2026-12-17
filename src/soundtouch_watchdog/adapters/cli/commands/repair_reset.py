"""The repair-reset command: turn automatic repair back on after it latched off, and release held speakers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import lib_log_rich.runtime
import rich_click as click
from click.exceptions import Exit

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.application.repair_reset import ResetRequest
from soundtouch_watchdog.domain.account_repair import LATCHED_REPAIRS
from soundtouch_watchdog.domain.baseline import shortened_account
from soundtouch_watchdog.domain.digest import shown_at

from ...signals import SignalStop, stopped_by_signals
from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..json_records import latch_json, open_press_json, open_repair_json
from ..state_file import StateFileCheck, refuse_state, say_waiting
from ..typed_click import option
from ..watchdog_settings import settings_or_exit

if TYPE_CHECKING:
    from datetime import tzinfo

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.application.repair_reset import ResetOutcome
    from soundtouch_watchdog.domain.account_repair import OpenPress, RepairLatch
    from soundtouch_watchdog.domain.wedge_repair import WedgeRecord

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_repair_reset"]

_COMMAND = "repair-reset"
#: Who ran it, as the output names them: a name anyone can set, never a proof.
_WHO_NOTE = "named by SUDO_USER, else the login, else the user id: not proof of identity"
_AGAIN = "run `soundtouch-watchdog repair-reset` again"


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_repair_reset(ctx: click.Context, as_json: bool) -> None:
    """Turn automatic account (preset) repair back on after a repair latched it off.

    It clears only the latch that stood when it started and removes no repair record, so the
    account a repair touched is not repaired again before that repair's window ends, and a
    speaker still waiting to be judged is judged by the next pass. A repair the state file
    holds as in progress, which no running process can hold while this has the state lock, is
    turned interrupted and named; it keeps its window, and it latches account repair off again,
    as when a pass finds it: it may have written and was never judged. Read its report (the next
    pass sends it), then run repair-reset again. It waits for another process to let go of the
    state lock, and uses the state file serve created: run it as the user serve runs as. Who ran
    it (SUDO_USER, else the login name, else the numeric user id; a name, not proof of identity)
    and when go into its log line and its output. Every speaker a POWER press did not clear is
    released and named: it may be pressed again once its press's window ends.

    Exit codes: 0 reset, or nothing was latched off, 1 a repair found in progress latched
    account repair off again (read its report, then reset again), 2 could not tell (the state
    file is corrupt, the state lock stayed held, a stop, or the command itself failed), 70 the
    run under the state lock ran past the pass deadline (no --json envelope is printed then), 78
    configuration (including no state file, a state file another user owns, and a state
    directory this user may not reach).
    """
    cli_ctx = get_cli_context(ctx)
    state = StateFileCheck(cli_ctx, command=_COMMAND)
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=(state,))
    store = state.opened()
    try:
        outcome = _run(cli_ctx, settings, store=store)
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
    ctx.exit(ExitCode.SUCCESS if outcome.latched is None else CheckVerdict.FINDINGS)


def _run(cli_ctx: CLIContext, settings: WatchdogSettings, *, store: StateStore) -> ResetOutcome:
    with (
        lib_log_rich.runtime.bind(job_id="cli-repair-reset", extra={"command": _COMMAND}),
        SignalStop() as stop,
        stopped_by_signals(stop),
    ):
        request = ResetRequest(
            by=cli_ctx.services.who_runs(), clock=cli_ctx.services.now, on_wait=say_waiting, stopping=stop.is_set
        )
        outcome = cli_ctx.services.run_repair_reset(settings, store=store, request=request)
        logger.info(
            "repair-reset by %s: %s",
            outcome.by,
            "latch cleared" if outcome.cleared is not None else "account repair was not latched off",
            extra={
                "reset_by": outcome.by,
                "reset_at": outcome.at,
                "latch_cleared": None if outcome.cleared is None else outcome.cleared.detail,
                "interrupted": [repair.account for repair in outcome.interrupted],
                "interrupted_presses": [press.device_id for press in outcome.interrupted_presses],
                "released": [device_id for device_id, _ in outcome.released],
                "latched": None if outcome.latched is None else outcome.latched.detail,
                "saved": outcome.saved,
            },
        )
    return outcome


def _text(outcome: ResetOutcome, *, tz: tzinfo | None) -> str:
    lines = [f"state file: {outcome.state_path}"]
    for repair in outcome.interrupted:
        shown = shortened_account(repair.account, width=outcome.ending_width)
        started = shown_at(repair.at, tz)
        lines.append(
            f"interrupted: the repair of account {shown} started at {started}; it keeps its record and its window"
        )
    lines.extend(_interrupted_press(press, tz=tz) for press in outcome.interrupted_presses)
    cleared = outcome.cleared
    if cleared is None:
        nothing = "" if outcome.released else "; nothing to reset"
        lines.append(f"latch: {LATCHED_REPAIRS} was not latched off{nothing}")
    else:
        lines.append(f"latch: cleared; it was latched off since {shown_at(cleared.since, tz)}: {cleared.detail}")
    lines.extend(_released(device_id, record, tz=tz) for device_id, record in outcome.released)
    if outcome.latched is not None:
        lines.append(_latched_again(outcome.latched, tz=tz))
    lines.append(f"reset by {outcome.by} at {shown_at(outcome.at, tz)} ({_WHO_NOTE})")
    # Per line: the stripper takes the line breaks too.
    return "\n".join(safe_console.strip_control_characters(line) for line in lines)


def _latched_again(latch: RepairLatch, *, tz: tzinfo | None) -> str:
    since = shown_at(latch.since, tz)
    return (
        f"latched again: {LATCHED_REPAIRS} is latched off since {since}: {latch.detail}. It may have written and was "
        f"never judged: read its report (the next pass sends it), then {_AGAIN}."
    )


def _interrupted_press(press: OpenPress, *, tz: tzinfo | None) -> str:
    started = shown_at(press.at, tz)
    return (
        f"interrupted: the POWER press on {press.name} ({press.device_id}) started at {started}; it keeps its record "
        "and its window"
    )


def _released(device_id: str, record: WedgeRecord, *, tz: tzinfo | None) -> str:
    pressed = shown_at(record.at, tz)
    return (
        f"released: {record.name} ({device_id}), held since its POWER press at {pressed} ended "
        f"{record.result.value}; it may be pressed again once that press's window ends"
    )


def _released_json(device_id: str, record: WedgeRecord) -> dict[str, Any]:
    return {"device_id": device_id, "name": record.name, "at": record.at, "result": record.result.value}


def _envelope(outcome: ResetOutcome) -> dict[str, Any]:
    width = outcome.ending_width
    data: dict[str, Any] = {
        "state_file": str(outcome.state_path),
        "cleared": None if outcome.cleared is None else latch_json(outcome.cleared),
        "interrupted": [open_repair_json(repair, width=width) for repair in outcome.interrupted],
        "latched": None if outcome.latched is None else latch_json(outcome.latched),
        "reset_by": outcome.by,
        "reset_at": outcome.at,
        "saved": outcome.saved,
    }
    # Only while there is one: a reset that met no press prints the envelope 0.2.0 printed, byte for byte.
    if outcome.interrupted_presses:
        data["interrupted_presses"] = [open_press_json(press) for press in outcome.interrupted_presses]
    if outcome.released:
        data["released"] = [_released_json(device_id, record) for device_id, record in outcome.released]
    return {"ok": outcome.latched is None, "command": _COMMAND, "data": data, "skipped": []}
