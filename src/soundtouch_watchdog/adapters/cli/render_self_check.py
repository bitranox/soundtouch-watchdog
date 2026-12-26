"""Render what ``self-check`` found: lines for the owner, or one JSON envelope for machines.

Every line goes through the control-character stripper: a path or a notifier's failure reason is
text the watchdog did not write, and this is a real terminal. Times are shown as the watchdog's
messages show them (the configured zone), epoch seconds in JSON. An account is shown by its ending,
as the messages show it, and a speaker by the name its last-known-good recorded, else its id.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from soundtouch_watchdog.application.self_check import LockProbe, SelfCheckVerdict
from soundtouch_watchdog.application.settings_store import SettingsProblem, StoredSettings
from soundtouch_watchdog.domain.account_report import latch_line, spread_hint
from soundtouch_watchdog.domain.baseline import shortened_account
from soundtouch_watchdog.domain.digest import shown_at
from soundtouch_watchdog.domain.presence import PeerRestore
from soundtouch_watchdog.domain.repair_types import repair_modes_text
from soundtouch_watchdog.domain.wedge_repair import release_step

from . import safe_console
from .json_output import terminal_json
from .json_records import held_speaker_json, latch_json, open_press_json, open_repair_json

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import tzinfo
    from pathlib import Path

    from soundtouch_watchdog.application.pass_guard import StopSizing
    from soundtouch_watchdog.application.self_check import (
        AccountRepairState,
        Problem,
        SelfCheckConfig,
        SelfCheckReport,
        ShortPresence,
        StateAccess,
        StateSummary,
    )
    from soundtouch_watchdog.application.state import FailingPasses
    from soundtouch_watchdog.domain.account_repair import LatchWords, OpenPress, OpenRepair, RepairLatch, WedgeEntry

__all__ = ["render_self_check_json", "render_self_check_text"]

_LABEL_WIDTH = 17
_LOCK = {
    LockProbe.FREE: "free",
    LockProbe.HELD: "held by another process (a serve pass or another watchdog command); not waited for",
    LockProbe.UNAVAILABLE: "this user cannot take it",
    LockProbe.NOT_PROBED: "not probed: the state file changed during the check; run self-check again",
}

_NOT_HOLDING = {
    SettingsProblem.DAMAGED: "the settings file is damaged: the configuration holds",
    SettingsProblem.NEWER: "a newer version wrote the settings file: the configuration holds",
}


def render_self_check_text(report: SelfCheckReport, *, tz: tzinfo | None) -> str:
    """One line per fact checked, one per problem, then the verdict."""
    config = report.config
    lines = [
        _line("state file", str(report.state_path)),
        _line("notifiers", ", ".join(config.notifiers) or "none"),
        _line("heartbeat", "configured" if config.heartbeat else "not configured"),
        _line("status socket", _socket(config)),
        _line("repair", _modes(config)),
    ]
    # Only while there is something to say: every other host prints the lines it printed before.
    stored = config.stored_settings
    if stored is None or stored.values or stored.ignored or stored.problem is not None:
        lines.append(_line("changed settings", _changed(stored, silent=config.changes_send_nothing)))
    if report.lock is not None:
        lines.append(_line("state lock", _LOCK[report.lock]))
    if report.access is not None:
        lines.extend(_access_lines(report.access))
    if report.state is not None:
        lines.extend(_state_lines(report.state, site_pass_s=config.site_pass_s, tz=tz))
        lines.extend(_repair_lines(report.state, tz=tz, words=config.latch_words))
        # Only while short is listed: any other configuration prints the lines 0.3.0 printed.
        if report.state.short_presence is not None:
            lines.extend(_presence_lines(report.state.short_presence, tz=tz))
    lines.extend(_line("problem", problem.message) for problem in report.problems)
    lines.append(_verdict(report))
    return "\n".join(lines)


def render_self_check_json(report: SelfCheckReport, *, stop: StopSizing | None = None) -> str:
    """The envelope ``{ok, command, data, skipped}``; ``ok`` only when nothing was found.

    ``stop`` is the longest stop of ``serve`` under this configuration (``data.stop_latency``):
    ``install-service`` sizes the unit's stop timeout from it, as the service's user computes it.
    """
    config = report.config
    access = report.access
    data: dict[str, Any] = {
        "verdict": report.verdict.value,
        "state_file": str(report.state_path),
        "checked_at": report.checked_at,
        "notifiers": list(config.notifiers),
        "heartbeat": config.heartbeat,
        "status_socket": {
            "enabled": config.status_socket,
            "path": None if config.status_socket_path is None else str(config.status_socket_path),
        },
        "changed_settings": _changed_json(config),
        "site_pass_s": config.site_pass_s,
        "repair_modes": {kind.value: mode.value for kind, mode in config.repair_modes},
        "state_lock": None if report.lock is None else report.lock.value,
        "state_directory_writable": None if access is None else access.directory_writable,
        "state_file_writable": None if access is None else access.file_writable,
        "state": None if report.state is None else _state_json(report.state),
        "problems": [_problem_json(problem) for problem in report.problems],
        "stop_latency": None if stop is None else _stop_json(stop),
    }
    envelope: dict[str, Any] = {
        "ok": report.verdict is SelfCheckVerdict.OK,
        "command": "self-check",
        "data": data,
        "skipped": [],
    }
    return terminal_json(envelope)


def _stop_json(stop: StopSizing) -> dict[str, Any]:
    return {
        "seconds": stop.latency_s,
        "speaker_waves": stop.site.speakers,
        "stream_waves": stop.site.streams,
        "speakers_in_state": stop.speakers_in_state,
    }


def _line(label: str, what: str) -> str:
    return safe_console.strip_control_characters(f"{label + ':':<{_LABEL_WIDTH}} {what}")


def _socket(config: SelfCheckConfig) -> str:
    if not config.status_socket:
        return "off"
    return "in the service's runtime directory" if config.status_socket_path is None else str(config.status_socket_path)


def _changed(stored: StoredSettings | None, *, silent: bool) -> str:
    if stored is None:
        return "this user cannot read them"
    if stored.problem is not None:
        return _NOT_HOLDING[stored.problem]
    ignored = f"{len(stored.ignored)} ignored, which this version does not know or accept"
    nothing = "every message is switched off, so serve sends nothing"
    parts = (", ".join(stored.values), ignored if stored.ignored else "", nothing if silent else "")
    return "; ".join(part for part in parts if part)


def _changed_json(config: SelfCheckConfig) -> dict[str, Any]:
    stored = config.stored_settings
    problem = "unreadable" if stored is None else stored.problem and stored.problem.value
    return {
        "ids": [] if stored is None else list(stored.values),
        "ignored": 0 if stored is None else len(stored.ignored),
        "problem": problem,
        "repairs_paused": [kind.value for kind in config.paused_repairs],
        "sends_nothing": config.changes_send_nothing,
    }


def _access_lines(access: StateAccess) -> list[str]:
    return [
        _line("state directory", "this user may create files" if access.directory_writable else "NOT writable"),
        _line("state file write", _file_write(access)),
    ]


def _file_write(access: StateAccess) -> str:
    if access.file_writable:
        return "this user may write it"
    return "read-only, which a save does not mind here (serve replaces it through the directory)"


def _state_lines(state: StateSummary, *, site_pass_s: int, tz: tzinfo | None) -> list[str]:
    streaks = state.notifier_streaks
    health = "; ".join(f"{name}: {streak.failures} failed in a row" for name, streak in streaks.items())
    notice = state.corrupt_notice
    db_notice = state.db_corrupt_notice
    # The database line only while its notice waits: every other state prints the lines it printed before.
    db_line = [] if db_notice is None else [_line("Wi-Fi database", _not_yet_reported(db_notice.moved_to))]
    set_notice = state.settings_corrupt_notice
    set_line = [] if set_notice is None else [_line("settings file", _not_yet_reported(set_notice.moved_to))]
    return [
        _line("last pass", _last_pass(state, site_pass_s=site_pass_s, tz=tz)),
        _line("failing passes", _failing(state.failing_passes)),
        _line("corrupt notice", "none" if notice is None else _not_yet_reported(notice.moved_to)),
        *db_line,
        *set_line,
        _line("alerting keys", str(state.alerting)),
        _line("notifier health", health or "no notifier failing"),
    ]


def _not_yet_reported(moved_to: Path) -> str:
    return f"moved aside to {moved_to}, not yet reported"


def _last_pass(state: StateSummary, *, site_pass_s: int, tz: tzinfo | None) -> str:
    if state.last_pass_at is None:
        return "none completed yet"
    stale = ", STALE" if state.stale else ""
    return f"{shown_at(state.last_pass_at, tz)}, {state.last_pass_age_s} s ago (site interval {site_pass_s} s){stale}"


def _failing(failing: FailingPasses) -> str:
    if not failing.consecutive:
        return "0"
    told = "reported" if failing.streak_reported else "not reported yet"
    return f"{failing.consecutive} in a row ({told})"


def _modes(config: SelfCheckConfig) -> str:
    paused = ", ".join(kind.value for kind in config.paused_repairs)
    parts = (repair_modes_text(config.repair_modes), f"paused by a changed setting: {paused}" if paused else "")
    return "; ".join(part for part in parts if part) or "off"


def _repair_lines(state: StateSummary, *, tz: tzinfo | None, words: LatchWords) -> list[str]:
    repair = state.account_repair
    width = repair.ending_width
    names = {device.device_id: device.name for device in state.known_speakers}
    running = "; ".join(
        [
            *(_running(open_repair, names=names, width=width, tz=tz) for open_repair in repair.in_progress),
            *(_press_running(press, tz=tz) for press in repair.presses),
        ]
    )
    pending = "; ".join(_pending(open_repair, names=names, width=width, tz=tz) for open_repair in repair.pending)
    lines = [
        _line("repair latch", "none" if repair.latch is None else _latched(repair.latch, tz=tz, words=words)),
        _line("repair running", running or "none"),
        _line("repair pending", pending or "none"),
    ]
    # Only while a speaker is held: a state without one prints the lines 0.2.0 printed.
    if repair.held:
        lines.append(_line("repair held", "; ".join(_held(entry, tz=tz) for entry in repair.held)))
    return lines


def _latched(latch: RepairLatch, *, tz: tzinfo | None, words: LatchWords) -> str:
    # A spread is also what a person's own preset edit in the window reads as: say so, as the report does.
    line = latch_line(latch, tz=tz, words=words)
    hint = spread_hint(latch)
    return line if hint is None else f"{line} {hint}"


def _running(repair: OpenRepair, *, names: Mapping[str, str], width: int, tz: tzinfo | None) -> str:
    # The lock line above says which: a held lock may be this repair; a free one means it was stopped.
    return (
        f"account {shortened_account(repair.account, width=width)} since {shown_at(repair.at, tz)} "
        f"({_named(repair.speakers, names)}): running while another process holds the state lock, else "
        "stopped, and the next pass latches it interrupted"
    )


def _press_running(press: OpenPress, *, tz: tzinfo | None) -> str:
    return (
        f"POWER press on {press.name} ({press.device_id}) since {shown_at(press.at, tz)}: running while another "
        "process holds the state lock, else stopped, and the next pass latches it interrupted"
    )


def _held(entry: WedgeEntry, *, tz: tzinfo | None) -> str:
    record = entry.record
    return (
        f"{record.name} ({entry.device_id}) since its POWER press at {shown_at(record.at, tz)} ended "
        f"{record.result.value}: not pressed again; {release_step(entry.device_id)}"
    )


def _pending(repair: OpenRepair, *, names: Mapping[str, str], width: int, tz: tzinfo | None) -> str:
    return (
        f"account {shortened_account(repair.account, width=width)}, repaired {shown_at(repair.at, tz)}: "
        f"{_named(repair.speakers, names)} not judged yet"
    )


def _named(device_ids: tuple[str, ...], names: Mapping[str, str]) -> str:
    return ", ".join(names.get(device_id, device_id) for device_id in device_ids)


#: Why a restore from the peers is not possible for a speaker, in the order the repair checks it.
_HELD_BACK = tuple(verdict for verdict in PeerRestore if verdict is not PeerRestore.POSSIBLE)


def _presence_lines(presence: ShortPresence, *, tz: tzinfo | None) -> list[str]:
    if not presence.kept:
        return [
            _line("short presence", "none kept yet: serve keeps it from its first pass after a start with short listed")
        ]
    seen = f"{presence.seen_holding} of {presence.speakers} speakers seen holding a button"
    if presence.last_held_at is not None:
        seen += f", last {shown_at(presence.last_held_at, tz)}"
    if presence.answering_since is None:
        seen += "; none answering"
    else:
        seen += f"; {presence.answering} answering since {shown_at(presence.answering_since, tz)}"
    # The restore from peers handles only a loss on both sides; a button the speaker's own copy
    # still holds is restored from that copy, which presence does not decide.
    restore = (
        f"possible for {presence.count(PeerRestore.POSSIBLE)} of {presence.speakers} speakers now "
        "(a button lost from the speaker and its copy)"
    )
    for verdict in _HELD_BACK:
        if count := presence.count(verdict):
            restore += f"; not for {count}: {_held_back(verdict)}"
    return [_line("short presence", seen), _line("peer restore", restore)]


def _held_back(verdict: PeerRestore) -> str:
    match verdict:
        case PeerRestore.NO_PEER:
            return "no other speaker known on its account"
        case PeerRestore.NEVER_HELD:
            return (
                "never seen holding a button: not answering as itself, radio source not READY, wedged, "
                "or no preset held"
            )
        case PeerRestore.SET_DIFFERED:
            return "last held its buttons in a set unlike the other speakers'"
        case PeerRestore.PEER_MISSED_PASS:
            return "another speaker of its account missed a pass since it last held a button"
        case PeerRestore.POSSIBLE:
            return "possible now"


def _problem_json(problem: Problem) -> dict[str, Any]:
    # The notifier key only where the problem names one: every other problem prints as before.
    document: dict[str, Any] = {"kind": problem.kind.value, "message": problem.message}
    if problem.notifier is not None:
        document["notifier"] = problem.notifier
    return document


def _verdict(report: SelfCheckReport) -> str:
    count = len(report.problems)
    return "all good" if not count else f"{count} problem(s) found"


def _state_json(state: StateSummary) -> dict[str, Any]:
    failing = state.failing_passes
    notice = state.corrupt_notice
    document: dict[str, Any] = {
        "last_pass_at": state.last_pass_at,
        "last_pass_age_s": state.last_pass_age_s,
        "last_pass_stale": state.stale,
        "failing_passes": {
            "consecutive": failing.consecutive,
            "since": failing.since,
            "reported": failing.streak_reported,
        },
        "corrupt_notice": None if notice is None else {"moved_to": str(notice.moved_to), "found_at": notice.found_at},
        "alerting_keys": state.alerting,
        "notifier_streaks": {
            name: {"failures": streak.failures, "last_reason": streak.last_reason}
            for name, streak in state.notifier_streaks.items()
        },
        "account_repair": _account_repair_json(state.account_repair),
    }
    # Only while short is listed: any other configuration prints the object 0.3.0 printed, byte for byte.
    if state.short_presence is not None:
        document["short_presence"] = _presence_json(state.short_presence)
    # Only while a damaged database waits to be reported, for the same reason.
    db_notice = state.db_corrupt_notice
    if db_notice is not None:
        document["db_corrupt_notice"] = {"moved_to": str(db_notice.moved_to), "found_at": db_notice.found_at}
    set_notice = state.settings_corrupt_notice
    if set_notice is not None:
        document["settings_corrupt_notice"] = {"moved_to": str(set_notice.moved_to), "found_at": set_notice.found_at}
    return document


def _presence_json(presence: ShortPresence) -> dict[str, Any]:
    return {
        "kept": presence.kept,
        "speakers": presence.speakers,
        "seen_holding": presence.seen_holding,
        "restorable": presence.count(PeerRestore.POSSIBLE),
        "not_restorable": {verdict.value: presence.count(verdict) for verdict in _HELD_BACK},
        "answering": presence.answering,
        "answering_since": presence.answering_since,
        "last_held_at": presence.last_held_at,
    }


def _account_repair_json(repair: AccountRepairState) -> dict[str, Any]:
    width = repair.ending_width
    document: dict[str, Any] = {
        "latch": None if repair.latch is None else latch_json(repair.latch),
        "in_progress": [open_repair_json(open_repair, width=width) for open_repair in repair.in_progress],
        "pending": [open_repair_json(open_repair, width=width) for open_repair in repair.pending],
    }
    # Only while a press is open: a state without one prints the object 0.2.0 printed, byte for byte.
    if repair.presses:
        document["presses_in_progress"] = [open_press_json(press) for press in repair.presses]
    # Only while a speaker is held, for the same reason.
    if repair.held:
        document["held_speakers"] = [held_speaker_json(entry) for entry in repair.held]
    return document
