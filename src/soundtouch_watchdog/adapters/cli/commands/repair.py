"""The repair command: repair one speaker's account (presets) now, bound like a serve pass."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NoReturn

import rich_click as click

from soundtouch_watchdog.adapters.config.watchdog import account_repair_policy
from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.application.repair_command import RepairCommandRequest, RepairEnd, SpeakerQuery
from soundtouch_watchdog.domain.baseline import shortened_account
from soundtouch_watchdog.domain.digest import shown_not_before
from soundtouch_watchdog.domain.errors import StateLockWaitStoppedError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RefusalReason, RepairResult
from soundtouch_watchdog.domain.text import describe_exception

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..json_records import device_json
from ..notifier_config import unrouted_repair_problems
from ..refusal import refuse
from ..served_repair import ServedRepair
from ..state_file import StateFileCheck, logged_and_stoppable, run_or_refuse_state, say_waiting
from ..typed_click import option
from ..watchdog_settings import ERROR_KIND_CONFIG, SettingsChecks, service_url_problems, settings_or_exit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from datetime import tzinfo

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.application.repair_command import RepairCommandOutcome
    from soundtouch_watchdog.domain.readings import DeviceRef
    from soundtouch_watchdog.domain.repair_types import Refusal

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["REPAIR_EXIT_CODES", "REPAIR_OFF", "cli_repair", "repair_envelope", "repair_not_live"]

_COMMAND = "repair"

#: The refusal (exit 78) when account repair is off, ``--dry-run`` or not.
REPAIR_OFF = (
    "repair needs account repair on: [watchdog.repair] enabled = true with account-short in kinds (a dry run included)"
)
#: Each preset writer by the name the refusal gives it, with its own switch beside
#: ``[watchdog.repair] dry_run``: each goes live on its own.
_WRITERS: Mapping[FindingKind, tuple[str, str]] = MappingProxyType(
    {
        FindingKind.ACCOUNT_SHORT: ("account", "[watchdog.repair.account] dry_run = false"),
        FindingKind.SHORT: ("short", "[watchdog.repair.short] dry_run = false"),
    }
)
#: What the output says of a speaker that was not found, and of one found that names no account.
_UNKNOWN = (
    "not found: no speaker the service lists, the read reached or the last-known-good holds has that device id or "
    "address (name a speaker by its device id or its IP address)"
)
_NO_ACCOUNT = "it reports no account and its last-known-good records none: no account to repair"
#: What the output says of a speaker whose account the read under the lock saw whole and found no
#: fault in, naming the kinds it judged: ``account-short``, and ``short`` while it is listed.
_NOTHING = "nothing to repair: this read saw the account whole and found no {kinds} fault on it"
#: What it says when that read found no fault but did not see the account whole; the unread follow.
_UNTOLD = "could not tell: the read under the lock did not see the account whole"
#: What it says of a speaker the read under the lock found in another account than the first read did.
_MOVED = "the speaker moved to another account during the wait; run repair again"
#: What the output adds to a fault not confirmed: the command waits only when waiting can confirm
#: it, and a fault only a pass can confirm is refused at once.
_SERVE_CONFIRMS_FIRST = "a serve pass confirms it, and repair can be run after that"
#: What it adds to a fault back inside its alert cooldown: no hold is armed while the key cools down.
_SERVE_CONFIRMS_AFTER_COOLDOWN = (
    "a serve pass after the cooldown ends confirms the fault, and repair can be run after that pass"
)
#: The envelope's results for them: no attempt was made, so no repair result names them.
_NOTHING_RESULT = "nothing-to-repair"
_UNTOLD_RESULT = "could-not-tell"

#: The exit code of each end. A repair ends not-verified (live) or dry-run (planned) unless it was
#: refused: the next regular pass judges it, never the run that made it. An account seen whole with
#: no fault was refused nothing, so the owner has nothing to act on. A stop before the lock, and a
#: read under it that did not see the account whole, could not tell. A speaker whose account moved
#: during the wait was not repaired.
REPAIR_EXIT_CODES: Mapping[RepairEnd, int] = MappingProxyType(
    {
        RepairEnd.STOPPED: CheckVerdict.UNKNOWN,
        RepairEnd.UNKNOWN: CheckVerdict.FINDINGS,
        RepairEnd.AMBIGUOUS: CheckVerdict.FINDINGS,
        RepairEnd.NO_ACCOUNT: CheckVerdict.FINDINGS,
        RepairEnd.NOTHING: ExitCode.SUCCESS,
        RepairEnd.MOVED: CheckVerdict.FINDINGS,
        RepairEnd.UNTOLD: CheckVerdict.UNKNOWN,
        RepairEnd.REFUSED: CheckVerdict.FINDINGS,
        RepairEnd.REPAIRED: ExitCode.SUCCESS,
        RepairEnd.NOT_LIVE: ExitCode.CONFIG_ERROR,
    }
)


def repair_not_live(kinds: Iterable[FindingKind]) -> str:
    """The refusal (exit 78) of a repair without ``--dry-run`` for want of a live writer of ``kinds``.

    Each preset writer goes live on its own switch, so the refusal names the switches of the kinds
    it is about: every kind listed when no writer is live, the planned one when that one runs dry.

    Args:
        kinds: The preset faults (``account-short``, ``short``) whose writer would have to be live.

    Returns:
        The refusal's text.

    Examples:
        >>> said = repair_not_live((FindingKind.SHORT,))
        >>> said.split(": ", 1)[1]
        '[watchdog.repair] dry_run = false and [watchdog.repair.short] dry_run = false; or run it with --dry-run'
    """
    needs = ", or ".join(
        f"a live {name} repair: [watchdog.repair] dry_run = false and {switch}"
        for name, switch in (_WRITERS[kind] for kind in kinds)
    )
    return f"repair without --dry-run needs {needs}; or run it with --dry-run"


@click.command(_COMMAND, context_settings=CLICK_CONTEXT_SETTINGS)
@option(
    "--speaker", required=True, help="The speaker whose account to repair: its device id (any case) or its address."
)
@option("--dry-run", "dry_run", is_flag=True, default=False, help="Judge and plan the repair; write and save nothing.")
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the lines.")
@click.pass_context
def cli_repair(ctx: click.Context, speaker: str, dry_run: bool, as_json: bool) -> None:
    """Repair the account (presets) of one speaker now, as a serve pass would.

    It reads the site first and, only when waiting can let the repair be made, waits without the
    state lock for the quiet period and every faulty button's confirm hold; a fault only a serve
    pass can confirm (none has found it, or none has armed its confirm hold) is refused
    not-confirmed at once: run repair after a serve pass confirms it. A fault back inside its alert
    cooldown is refused in-cooldown at once: the refusal says when the cooldown ends, a serve pass
    after that confirms the fault, and repair can be run after that pass. It then takes the state
    lock (waiting for another process that holds it), and under the pass deadline re-reads, judges
    the latch and the account's window, and repairs with the step a pass repairs with; a speaker
    that moved to another account during the wait is refused: run repair again. A live repair
    leaves its record for the next regular pass to judge and report. A setting changed at run time
    (settings list) counts as it does for serve: a preset repair serve has paused because of one is
    refused, --dry-run included, also when the change is made while the command waits, naming the
    setting and how to undo it. --dry-run judges the same
    and writes and saves nothing; while account repair runs dry, serve's own dry-run record of the
    account refuses it as a pass's would (in-window inside its window, report-owed until its
    report is sent). It uses the state file serve created: run it as the user serve runs as.

    The speaker is named by its device id (any case) or its address. An address more than one
    speaker answers to is refused, naming each: name it by its device id then. No repair is
    verified inside the run that made it: the next regular pass at or after the time printed
    judges it and reports it.

    Exit codes: 0 repaired (the next regular pass judges it) or, with --dry-run, planned, or
    nothing to repair (the read under the state lock saw the account whole and found no
    account-short fault on it, nor a short one while short is listed), 1 not repaired (refused,
    the speaker not found, not told apart, naming no account or moved to another account during
    the wait; the reason is printed), 2
    could not tell (the read under the state lock found no fault but did not see the account whole,
    naming the speakers it could not judge; the state file is corrupt, the state lock stayed held,
    the settings changed at run time could not be read, a stop, or the command itself failed), 70
    the run under the state lock ran past the pass deadline (no --json envelope is printed then),
    75 the resolver could not answer for
    repair.speaker_service_url's name now and nothing it checks before it runs is wrong; it did
    not run (try again later), 78 configuration (account repair off,
    a live repair asked for while neither preset writer is live, or while the writer of the kind
    it planned runs dry: it names that writer's switch and writes and saves nothing; a changed
    setting that pauses the repair; no state
    file, a state file another user owns or this user may not read, a state directory this user
    may not reach).
    """
    cli_ctx = get_cli_context(ctx)
    state = StateFileCheck(cli_ctx, command=_COMMAND)
    served = ServedRepair(
        cli_ctx,
        files=(
            partial(_mode_problems, dry_run=dry_run),
            service_url_problems,
            partial(unrouted_repair_problems, cli_ctx),
            state,
        ),
    )
    checks = SettingsChecks(refused=(served,))
    files = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=checks)
    guard = _PauseGuard(ctx=ctx, served=served, files=files, as_json=as_json)
    settings = guard.served_settings()
    store = state.opened()
    query = SpeakerQuery.parse(speaker)
    request = RepairCommandRequest(speaker=query, dry_run=dry_run, on_wait=say_waiting)
    run = partial(_run, cli_ctx, settings, store=store, request=request, paused=guard.paused)
    outcome = run_or_refuse_state(ctx, partial(guard.run, run), command=_COMMAND, as_json=as_json, log=logger)
    if as_json:
        safe_console.echo(terminal_json(repair_envelope(outcome, speaker=query, dry_run=dry_run)))
    else:
        safe_console.echo(_text(outcome, speaker=query, tz=settings.alerts.zone()))
    ctx.exit(REPAIR_EXIT_CODES[outcome.end])


def _mode_problems(settings: WatchdogSettings, *, dry_run: bool) -> tuple[str, ...]:
    # Live once either preset writer is: a plan of the other kind is refused when it is chosen.
    repair = settings.repair
    if not repair.repairs_accounts:
        return (REPAIR_OFF,)
    if dry_run or repair.writes_accounts or repair.stores_presets:
        return ()
    return (repair_not_live(account_repair_policy(settings).judged_kinds),)


@dataclass(frozen=True, slots=True, kw_only=True)
class _PauseGuard:
    """Refuses a repair serve has paused because of a changed setting, before the run and while it waits."""

    ctx: click.Context
    served: ServedRepair
    files: WatchdogSettings
    as_json: bool

    def served_settings(self) -> WatchdogSettings:
        """What serve runs on, or the refusal of a repair it does not make or may not make."""
        try:
            live, paused = self.served.live(self.files)
        except OSError as exc:
            self._refuse(
                "the settings changed at run time could not be read, so whether serve makes this repair is not known; "
                f"nothing was changed: {describe_exception(exc)}",
                kind="store",
                code=CheckVerdict.UNKNOWN,
            )
        # Read again since the checks: a change made in between counts.
        self._refuse_for(paused)
        return live.settings

    def paused(self) -> bool:
        """Whether a change pauses the repair at this moment."""
        return bool(self.served.paused_now(self.files))

    def run(self, run: Callable[[], RepairCommandOutcome]) -> RepairCommandOutcome:
        """``run``'s outcome; one a change stopped is refused for the change.

        The waits before the lock take minutes, in which serve takes the change up.
        """
        try:
            outcome = run()
        except StateLockWaitStoppedError:
            self._refuse_for(self.served.paused_now(self.files))
            raise
        if outcome.stopped:
            self._refuse_for(self.served.paused_now(self.files))
        return outcome

    def _refuse_for(self, paused: tuple[str, ...]) -> None:
        if paused:
            self._refuse("; ".join(paused), kind=ERROR_KIND_CONFIG, code=ExitCode.CONFIG_ERROR)

    def _refuse(self, problem: str, *, kind: str, code: int) -> NoReturn:
        logger.error("%s refused", _COMMAND, extra={"error": problem})
        refuse(self.ctx, problem, kind=kind, code=code, as_json=self.as_json, command=_COMMAND)


def _run(
    cli_ctx: CLIContext,
    settings: WatchdogSettings,
    *,
    store: StateStore,
    request: RepairCommandRequest,
    paused: Callable[[], bool],
) -> RepairCommandOutcome:
    speaker, dry_run = request.speaker, request.dry_run
    with logged_and_stoppable(_COMMAND) as stop:
        request = replace(request, stopping=lambda: stop.is_set() or paused())
        outcome = cli_ctx.services.run_repair(settings, store=store, request=request)
        logger.info(
            "repair of speaker %s: %s",
            speaker.text,
            _verdict(outcome),
            extra={
                "speaker": speaker.text,
                "device_id": None if outcome.speaker is None else outcome.speaker.device_id,
                "found": outcome.found.value,
                "dry_run": dry_run,
                "result": _result(outcome),
                "refused": [refusal.reason.value for refusal in outcome.refused],
                "saved": outcome.saved,
            },
        )
    return outcome


#: What the result line says of every end but an ambiguous address and a repair made, which name more.
_VERDICTS: Mapping[RepairEnd, str] = MappingProxyType(
    {
        RepairEnd.STOPPED: "stopped before the state lock; nothing was changed",
        RepairEnd.UNKNOWN: _UNKNOWN,
        RepairEnd.NO_ACCOUNT: _NO_ACCOUNT,
        RepairEnd.MOVED: _MOVED,
        RepairEnd.REFUSED: "refused",
    }
)


def _verdict(outcome: RepairCommandOutcome) -> str:
    end = outcome.end
    attempt = outcome.attempt
    if end is RepairEnd.REPAIRED and attempt is not None:
        return f"{attempt.outcome.result.value}: {attempt.outcome.detail}"
    if end is RepairEnd.AMBIGUOUS:
        named = ", ".join(_named(device) for device in outcome.candidates)
        return f"refused: the address is more than one speaker's ({named}); name it by its device id"
    if end is RepairEnd.UNTOLD:
        return f"{_UNTOLD} ({', '.join(_named(device) for device in outcome.unseen)})"
    if end is RepairEnd.NOTHING:
        return _NOTHING.format(kinds=" or ".join(kind.value for kind in outcome.kinds))
    if outcome.not_live is not None:
        return f"refused: {_not_live(outcome.not_live)}"
    return _VERDICTS[end]


def _not_live(kind: FindingKind) -> str:
    return f"the {kind.value} repair it planned runs dry: {repair_not_live((kind,))}"


def _named(device: DeviceRef) -> str:
    return f"{device.name} ({device.device_id})"


def _subject(outcome: RepairCommandOutcome, device_id: str) -> str:
    # A refusal names its speaker by device id; the output names it as it names the speaker found.
    device = outcome.device(device_id)
    return device_id if device is None else _named(device)


def _detail(refusal: Refusal) -> str:
    # The pass's own refusal line, and for a fault not confirmed what the owner can do about it.
    if refusal.reason is RefusalReason.NOT_CONFIRMED:
        return f"{refusal.detail}; {_SERVE_CONFIRMS_FIRST}"
    if refusal.reason is RefusalReason.IN_COOLDOWN:
        return f"{refusal.detail}; {_SERVE_CONFIRMS_AFTER_COOLDOWN}"
    return refusal.detail


def _text(outcome: RepairCommandOutcome, *, speaker: SpeakerQuery, tz: tzinfo | None) -> str:
    lines = [f"state file: {outcome.state_path}"]
    found = outcome.speaker
    lines.append(f"speaker: {speaker.text}" if found is None else f"speaker: {_named(found)}, named as {speaker.text}")
    if outcome.account is not None:
        lines.append(f"account: {shortened_account(outcome.account, width=outcome.ending_width)}")
        lines.append(f"waited {outcome.waited_s:g} s before the state lock")
    lines.append(f"result: {_verdict(outcome)}")
    lines.extend(_refused_line(outcome, refusal) for refusal in outcome.refused)
    if outcome.judged_from is not None:
        judged = shown_not_before(outcome.judged_from, tz)
        lines.append(f"state file saved: the next regular pass at or after {judged} judges this repair and reports it")
    elif outcome.saved:
        lines.append("state file saved")
    elif outcome.attempt is not None and outcome.attempt.outcome.result is RepairResult.DRY_RUN:
        lines.append("dry run: nothing was written or saved")
    # Per line: the stripper takes the line breaks too.
    return "\n".join(safe_console.strip_control_characters(line) for line in lines)


def _refused_line(outcome: RepairCommandOutcome, refusal: Refusal) -> str:
    # A refusal that names its kind (a short's) says so; an account-short one reads as it always did.
    fault = "" if refusal.kind is None else f", {refusal.kind.value} fault"
    return f"refused ({refusal.reason.value}) for {_subject(outcome, refusal.subject)}{fault}: {_detail(refusal)}"


def repair_envelope(outcome: RepairCommandOutcome, *, speaker: SpeakerQuery, dry_run: bool) -> dict[str, Any]:
    """The ``--json`` envelope of one ``repair``: ``ok`` exactly when it exits 0.

    Args:
        outcome: What the command found and did.
        speaker: The speaker as the owner named it.
        dry_run: Whether ``--dry-run`` was given.

    Returns:
        The envelope ``{ok, command, data, skipped}``.
    """
    found = outcome.speaker
    data: dict[str, Any] = {
        "state_file": str(outcome.state_path),
        "speaker": speaker.text,
        "found": outcome.found.value,
        "device": None if found is None else device_json(found),
        "candidates": [device_json(device) for device in outcome.candidates],
        "account": None if outcome.account is None else shortened_account(outcome.account, width=outcome.ending_width),
        "dry_run": dry_run,
        "waited_s": outcome.waited_s,
        "planned": None if outcome.plan is None else [write.slot for write in outcome.plan.writes],
        "result": _result(outcome),
        "detail": _envelope_detail(outcome),
        "refused": [
            {"reason": refusal.reason.value, "subject": refusal.subject, "detail": _detail(refusal)}
            for refusal in outcome.refused
        ],
        "unseen": [device_json(device) for device in outcome.unseen],
        "judged_from": outcome.judged_from,
        "stopped": outcome.stopped,
        "saved": outcome.saved,
    }
    ok = REPAIR_EXIT_CODES[outcome.end] == ExitCode.SUCCESS
    return {"ok": ok, "command": _COMMAND, "data": data, "skipped": []}


def _envelope_detail(outcome: RepairCommandOutcome) -> str | None:
    if outcome.not_live is not None:
        return _not_live(outcome.not_live)
    return None if outcome.attempt is None else outcome.attempt.outcome.detail


def _result(outcome: RepairCommandOutcome) -> str | None:
    # A repair result names an attempt; nothing-to-repair, could-not-tell and not-live have their
    # own word, every other end none.
    end = outcome.end
    if end is RepairEnd.NOTHING:
        return _NOTHING_RESULT
    if end is RepairEnd.UNTOLD:
        return _UNTOLD_RESULT
    if end is RepairEnd.NOT_LIVE:
        return end.value
    if end in (RepairEnd.REFUSED, RepairEnd.REPAIRED) and outcome.attempt is not None:
        return outcome.attempt.outcome.result.value
    return None
